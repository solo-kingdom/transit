"""
LANOnly 访问控制门禁

对 /stats 与 /stats/api/* 实施双重 fail-closed 校验：
1. IP 链路（RemoteAddr + X-Real-IP + X-Forwarded-For 全链路私网/回环 IP）
2. Host 校验（Host + X-Forwarded-Host 仅限内网域名/单标签容器名/回环或私网 IP）
3. 禁止携带 API Token 访问（携带读写 Token 或任意 Bearer/Auth Token 一律返回 403）
"""

import ipaddress
from typing import Iterable, Optional

from fastapi import HTTPException, Request

from ..auth import has_presented_token
from ..config import settings

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

DEFAULT_LAN_NETWORKS: tuple[IPNetwork, ...] = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)


def _unmap_ip(addr: IPAddress) -> IPAddress:
    """将 IPv4-mapped IPv6（如 ::ffff:127.0.0.1）还原为 IPv4"""
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def parse_addr_or_host_port(raw: str) -> Optional[IPAddress]:
    """解析纯 IP 或带端口的 IP（支持 [::1]:8000 / ::ffff:127.0.0.1）"""
    s = raw.strip()
    if not s:
        return None
    stripped = s.strip("[]")
    try:
        return _unmap_ip(ipaddress.ip_address(stripped))
    except ValueError:
        pass

    # [ipv6]:port
    if s.startswith("["):
        end = s.find("]")
        if end == -1:
            return None
        host_part = s[1:end]
        rest = s[end + 1 :]
        if rest and not rest.startswith(":"):
            return None
        if rest and not rest[1:].isdigit():
            return None
        try:
            return _unmap_ip(ipaddress.ip_address(host_part))
        except ValueError:
            return None

    # ipv4:port
    if s.count(":") == 1:
        host_part, port_part = s.split(":", 1)
        if not port_part.isdigit():
            return None
        try:
            return _unmap_ip(ipaddress.ip_address(host_part))
        except ValueError:
            return None

    return None


def normalize_host_name(raw: str) -> str:
    """归一化 Host 头（去除端口、方括号、末尾点，转小写）"""
    s = raw.strip()
    if not s:
        return ""
    if s.startswith("["):
        end = s.find("]")
        if end != -1:
            rest = s[end + 1 :]
            if not rest or (rest.startswith(":") and rest[1:].isdigit()):
                s = s[1:end]
            else:
                s = s.strip("[]")
        else:
            s = s.strip("[]")
    elif s.count(":") == 1:
        host_part, port_part = s.split(":", 1)
        if port_part.isdigit():
            s = host_part
    return s.strip().lower().rstrip(".")


def _is_single_label_host(host: str) -> bool:
    """判断是否为合法的单标签主机名（如容器服务名 transit、localhost）"""
    if not host or len(host) > 63:
        return False
    for ch in host:
        if ("a" <= ch <= "z") or ("0" <= ch <= "9") or ch == "-":
            continue
        return False
    return host[0] != "-" and host[-1] != "-"


class LANChecker:
    """内网请求校验器（fail-closed）"""

    def __init__(
        self,
        allowed_cidrs: Iterable[str] = (),
        allowed_hosts: Iterable[str] = (),
    ) -> None:
        networks: list[IPNetwork] = list(DEFAULT_LAN_NETWORKS)
        invalid = False
        for raw in allowed_cidrs:
            trimmed = raw.strip()
            if not trimmed:
                continue
            try:
                networks.append(ipaddress.ip_network(trimmed, strict=False))
            except ValueError:
                invalid = True

        hosts: set[str] = set()
        for raw in allowed_hosts:
            norm = normalize_host_name(raw)
            if norm:
                hosts.add(norm)

        self.networks: tuple[IPNetwork, ...] = tuple(networks)
        self.allowed_hosts: set[str] = hosts
        self.invalid: bool = invalid

    def ip_allowed(self, addr: IPAddress) -> bool:
        unmapped = _unmap_ip(addr)
        return any(unmapped in net for net in self.networks)

    def host_allowed(self, raw: str) -> bool:
        h = normalize_host_name(raw)
        if not h:
            return False
        try:
            addr = ipaddress.ip_address(h)
            return self.ip_allowed(addr)
        except ValueError:
            pass
        if h in self.allowed_hosts:
            return True
        if h == "localhost" or h.endswith(".localhost"):
            return True
        if h.endswith((".lan", ".local", ".internal")):
            return True
        if "." not in h and _is_single_label_host(h):
            return True
        return False

    def check_ip_chain(self, request: Request) -> bool:
        remote_host = request.client.host if request.client else ""
        remote_ip = parse_addr_or_host_port(remote_host)
        if remote_ip is None or not self.ip_allowed(remote_ip):
            return False

        x_real_ip = request.headers.get("x-real-ip")
        if x_real_ip is not None:
            xri = x_real_ip.strip()
            if xri:
                ip = parse_addr_or_host_port(xri)
                if ip is None or not self.ip_allowed(ip):
                    return False

        for header_val in request.headers.getlist("x-forwarded-for"):
            if not header_val.strip():
                return False
            for part in header_val.split(","):
                ip = parse_addr_or_host_port(part)
                if ip is None or not self.ip_allowed(ip):
                    return False

        return True

    def check_hosts(self, request: Request) -> bool:
        host_header = request.headers.get("host", "")
        if not self.host_allowed(host_header):
            return False

        for header_val in request.headers.getlist("x-forwarded-host"):
            if not header_val.strip():
                return False
            for part in header_val.split(","):
                if not self.host_allowed(part):
                    return False

        return True

    def is_lan_request(self, request: Request) -> bool:
        if self.invalid or request is None:
            return False
        return self.check_ip_chain(request) and self.check_hosts(request)


async def require_lan_only(request: Request) -> None:
    """FastAPI 依赖：Token 禁访 (403) + LANOnly 双重校验 (403)"""
    if has_presented_token(request):
        raise HTTPException(
            status_code=403,
            detail="API tokens are not permitted to access stats",
        )

    checker = LANChecker(
        allowed_cidrs=settings.api_stats_lan_cidr_list,
        allowed_hosts=settings.api_stats_lan_host_list,
    )
    if not checker.is_lan_request(request):
        raise HTTPException(
            status_code=403,
            detail="Stats access is restricted to LAN requests",
        )
