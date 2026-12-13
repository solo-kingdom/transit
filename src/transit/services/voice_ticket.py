"""
语音分享 L2 短效播放票据与请求防盗链校验

采用纯 stdlib HMAC-SHA256 签发短效播放票据并绑定 HttpOnly 会话 Cookie；
未配置 VOICE_SIGNING_SECRET 时仅在进程内存中随机生成密钥，绝不落盘到 data_dir。
"""

import base64
import hashlib
import hmac
import json
import math
import secrets
import time
from datetime import datetime
from urllib.parse import urlparse

from fastapi import Request

from ..config import settings
from ..stats.lan import normalize_host_name

VOICE_COOKIE_NAME = "transit_vplay"

# 进程级随机签名密钥；重启仅令既有短票据失效，刷新播放页即无感续期
_PROCESS_EPHEMERAL_SECRET: bytes = secrets.token_bytes(32)


def _get_signing_key() -> bytes:
    """获取当前生效的 HMAC 签名密钥（优先配置项，其次内存随机密钥）"""
    configured = settings.voice_signing_secret.strip()
    if configured:
        return configured.encode("utf-8")
    return _PROCESS_EPHEMERAL_SECRET


def generate_session_id() -> str:
    """生成用于绑定播放 Cookie 的随机会话 ID"""
    return secrets.token_urlsafe(16)


def _token_fingerprint(token: str) -> str:
    """提取分享凭据的短指纹，避免在票据载荷中重复暴露完整 token"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes | None:
    if not text:
        return None
    padding = "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(text.encode("ascii") + padding.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return None


def _sign_payload(payload_b64: str) -> str:
    digest = hmac.new(_get_signing_key(), payload_b64.encode("ascii"), hashlib.sha256).digest()
    return _b64url_encode(digest)


def issue_ticket(
    token: str,
    sid: str,
    expires_at: datetime | None = None,
    ttl_seconds: int | None = None,
    now_ts: int | None = None,
) -> tuple[str, int]:
    """
    签发短效播放票据，有效期强制截断不超过分享本身过期时间

    Returns:
        (ticket_str, exp_epoch_seconds)
    """
    now = int(time.time()) if now_ts is None else int(now_ts)
    ttl = settings.voice_ticket_ttl_seconds if ttl_seconds is None else int(ttl_seconds)
    ttl = max(1, ttl)
    exp = now + ttl
    if expires_at is not None:
        exp = min(exp, math.floor(expires_at.timestamp()))

    payload_obj = {
        "exp": exp,
        "sid": sid,
        "tf": _token_fingerprint(token),
    }
    payload_bytes = json.dumps(payload_obj, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_b64 = _b64url_encode(payload_bytes)
    sig_b64 = _sign_payload(payload_b64)
    return f"{payload_b64}.{sig_b64}", exp


def verify_ticket(
    ticket: str | None,
    token: str,
    sid: str | None,
    require_cookie: bool | None = None,
    now_ts: int | None = None,
) -> bool:
    """常量时间校验短效播放票据与会话 Cookie 绑定关系"""
    if not ticket or not token or "." not in ticket:
        return False

    parts = ticket.split(".")
    if len(parts) != 2:
        return False
    payload_b64, sig_b64 = parts
    if not payload_b64 or not sig_b64:
        return False

    try:
        payload_b64.encode("ascii")
    except UnicodeEncodeError:
        return False

    expected_sig = _sign_payload(payload_b64)
    if not hmac.compare_digest(sig_b64, expected_sig):
        return False

    payload_bytes = _b64url_decode(payload_b64)
    if payload_bytes is None:
        return False

    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return False

    if not isinstance(payload, dict):
        return False

    exp = payload.get("exp")
    if not isinstance(exp, int) or isinstance(exp, bool):
        return False

    now = int(time.time()) if now_ts is None else int(now_ts)
    if now >= exp:
        return False

    tf = payload.get("tf")
    if not isinstance(tf, str) or not hmac.compare_digest(tf, _token_fingerprint(token)):
        return False

    enforce_cookie = settings.voice_require_cookie if require_cookie is None else require_cookie
    if enforce_cookie:
        payload_sid = payload.get("sid")
        if (
            not isinstance(sid, str)
            or not sid
            or not isinstance(payload_sid, str)
            or not payload_sid
            or not hmac.compare_digest(sid, payload_sid)
        ):
            return False

    return True


def is_https_request(request: Request) -> bool:
    """判定外部请求是否经 HTTPS 访问（含反代 X-Forwarded-Proto）"""
    if (request.url.scheme or "").lower() == "https":
        return True
    forwarded_proto = request.headers.get("x-forwarded-proto") or ""
    first_proto = forwarded_proto.split(",")[0].strip().lower()
    return first_proto == "https"


def _allowed_request_hosts(request: Request) -> set[str]:
    hosts: set[str] = set()
    host_hdr = normalize_host_name(request.headers.get("host") or "")
    if host_hdr:
        hosts.add(host_hdr)
    for raw in request.headers.getlist("x-forwarded-host"):
        for part in raw.split(","):
            norm = normalize_host_name(part)
            if norm:
                hosts.add(norm)
    url_host = normalize_host_name(request.url.hostname or "")
    if url_host:
        hosts.add(url_host)
    return hosts


def _extract_url_host(raw_url: str) -> str:
    parsed = urlparse(raw_url.strip())
    if not parsed.scheme or not parsed.netloc:
        return ""
    return normalize_host_name(parsed.netloc)


def check_voice_request_headers(request: Request) -> str | None:
    """
    校验流/续期请求的 Fetch Metadata 与同源头

    对 Sec-Fetch-* 采用黑名单拒绝（document/navigate/cross-site），避免误杀省略这些头的
    iOS Safari AppleCoreMedia 原生媒体请求；同时严格拦截跨站 Origin 与 Referer。
    """
    sec_dest = (request.headers.get("sec-fetch-dest") or "").strip().lower()
    if sec_dest == "document":
        return "Direct document navigation is not permitted"

    sec_mode = (request.headers.get("sec-fetch-mode") or "").strip().lower()
    if sec_mode == "navigate":
        return "Navigation requests are not permitted"

    sec_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_site == "cross-site":
        return "Cross-site requests are not permitted"

    allowed_hosts = _allowed_request_hosts(request)

    origin = (request.headers.get("origin") or "").strip()
    if origin:
        if origin.lower() == "null":
            return "Null origin is not permitted"
        origin_host = _extract_url_host(origin)
        if not origin_host or origin_host not in allowed_hosts:
            return "Cross-origin requests are not permitted"

    referer = (request.headers.get("referer") or "").strip()
    if referer:
        referer_host = _extract_url_host(referer)
        if not referer_host or referer_host not in allowed_hosts:
            return "Cross-site referer is not permitted"

    return None
