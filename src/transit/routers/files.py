"""
文件路由模块：处理文件上传、下载和元信息查询
"""

from typing import Annotated
from urllib.parse import quote, urlsplit

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi import Path as PathParam
from fastapi.responses import Response

from ..access_intent import parse_optional_bool, resolve_access_intent
from ..auth import verify_read_token, verify_write_token
from ..config import settings
from ..content import content_disposition
from ..services.file_service import file_service
from ..services.voice_ticket import is_https_request

router = APIRouter()


def _format_host_port(scheme: str, hostname: str, port: int | None) -> str:
    """格式化 scheme://host[:port]，标准端口不拼接"""
    host = f"[{hostname}]" if ":" in hostname and not hostname.startswith("[") else hostname
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        return f"{scheme}://{host}:{port}"
    return f"{scheme}://{host}"


def get_download_base_url(request: Request) -> str:
    """
    获取分享/下载的基础 URL（支持 HTTPS 反代头自适应与 DOWNLOAD_HOST 显式协议覆盖）

    优先级：
    1. 若配置了 DOWNLOAD_HOST：
       - 显式携带 http:// 或 https:// 时保留并小写化协议前缀；
       - 仅填主机名/IP（可选端口）时按请求是否经 HTTPS 拼接 https:// 或 http://。
    2. 否则回退请求本身：协议取 effective_scheme，主机优先 X-Forwarded-Host 首段，再回退 request.url。
    """
    effective_scheme = "https" if is_https_request(request) else "http"

    raw = settings.download_host.strip().rstrip("/")
    if raw:
        lower = raw.lower()
        if lower.startswith("https://"):
            return f"https://{raw[8:]}"
        if lower.startswith("http://"):
            return f"http://{raw[7:]}"
        return f"{effective_scheme}://{raw}"

    forwarded_host_header = request.headers.get("x-forwarded-host") or ""
    forwarded_host = forwarded_host_header.split(",")[0].strip().rstrip("/")
    if forwarded_host:
        try:
            parsed = urlsplit(f"{effective_scheme}://{forwarded_host}")
            if parsed.hostname:
                return _format_host_port(effective_scheme, parsed.hostname, parsed.port)
        except ValueError:
            pass
        return f"{effective_scheme}://{forwarded_host}"

    hostname = request.url.hostname or "localhost"
    port = request.url.port
    return _format_host_port(effective_scheme, hostname, port)


def get_client_ip(request: Request) -> str:
    """
    获取客户端真实 IP 地址

    Args:
        request: FastAPI 请求对象

    Returns:
        客户端 IP 地址
    """
    # 检查常见的代理头
    forwarded_for = request.headers.get("x-forwarded-for")
    if forwarded_for:
        # X-Forwarded-For 可能包含多个 IP，取第一个
        return forwarded_for.split(",")[0].strip()

    real_ip = request.headers.get("x-real-ip")
    if real_ip:
        return real_ip

    # 如果没有代理头，使用直接连接的客户端地址
    if request.client:
        return request.client.host

    return "unknown"


def _parse_expires_in(raw) -> int | None:
    """
    校验有效期参数

    Args:
        raw: 客户端给的值（表单字段或 query 参数），None 表示不设置

    Returns:
        正整数秒数；未设置时返回 None

    Raises:
        HTTPException: 不是正整数时抛 400
    """
    if raw is None or raw == "":
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="expires_in must be a positive integer")
    if value <= 0:
        raise HTTPException(status_code=400, detail="expires_in must be a positive integer")
    return value


def _build_upload_response(
    request: Request,
    encoded_filename: str,
    meta,
    *,
    add_hint: bool = False,
) -> dict:
    """
    构造统一的上传成功响应结构

    受保护：/protect/{token}/{original}
    公开：/public/{encoded}/{original}
    """
    original_for_path = quote(meta.original_filename, safe="")
    base = get_download_base_url(request)
    if meta.protected:
        download_url = f"{base}/protect/{meta.token}/{original_for_path}"
    else:
        encoded_for_path = quote(encoded_filename, safe="")
        download_url = f"{base}/public/{encoded_for_path}/{original_for_path}"

    # 最小化响应体：仅返回下载 URL；设置有效期时附带过期时间
    payload = {"download_url": download_url}
    if meta.expires_at is not None:
        payload["expires_at"] = meta.expires_at.isoformat()
    return payload


async def _upload_file_post(
    request: Request,
    file: UploadFile,
    token: str | None,
    expires_in: int | None = None,
    access_path: str | None = None,
    protected_raw=None,
):
    """
    POST 上传文件的实际处理逻辑

    Args:
        request: 请求对象
        file: 上传的文件
        token: 认证 token（如果启用认证）
        expires_in: 有效期（秒）；None 表示永不过期
        access_path: 访问命名空间路径（/public 或 /protect）
        protected_raw: 是否受保护（原始表单值）

    Returns:
        包含完整下载 URL 的响应
    """
    intent = resolve_access_intent(
        "file",
        path=access_path,
        protected=parse_optional_bool(protected_raw),
    )
    try:
        # 读取文件内容
        content = await file.read()

        # 获取客户端 IP
        remote_address = get_client_ip(request)

        # 保存文件（不再区分用户名）
        encoded_filename, meta = file_service.save_file(
            file_content=content,
            original_filename=file.filename or "unnamed",
            remote_address=remote_address,
            declared_content_type=file.content_type,
            expires_in=expires_in,
            protected=intent.protected,
        )

        # 构造统一的上传成功响应
        return _build_upload_response(request, encoded_filename, meta, add_hint=False)

    except ValueError as e:
        raise HTTPException(status_code=413, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to upload file: {e!s}") from e


@router.post("/")
async def upload_file_post(
    request: Request,
    file: Annotated[UploadFile, File(description="要上传的文件")],
    expires_in: str | None = Form(None, description="有效期（秒，正整数）；不填表示永不过期"),
    path: str | None = Form(None, description="访问路径：/public 或 /protect；可省略"),
    protected: str | None = Form(
        None, description="是否受保护；可省略。与 path 都省略时默认 /protect"
    ),
    token: str | None = Depends(verify_write_token),
):
    """
    使用 POST 方法上传文件（multipart/form-data 格式）

    已移除用户名逻辑，统一走单一命名空间。
    可选 path / protected 决定读链接走 /public 还是 /protect（默认受保护）。

    Args:
        request: 请求对象
        file: 上传的文件
        expires_in: 有效期（秒，正整数）；不填表示永不过期
        path: 访问命名空间
        protected: 是否受保护
        token: 认证 token（如果启用认证）

    Returns:
        包含完整下载 URL 的响应；设置有效期时含 expires_at
    """
    return await _upload_file_post(
        request,
        file,
        token,
        _parse_expires_in(expires_in),
        access_path=path,
        protected_raw=protected,
    )


async def _upload_file_put(
    request: Request,
    token: str | None,
    filename_from_path: str | None = None,
    expires_in: int | None = None,
    access_path: str | None = None,
    protected_raw=None,
):
    """
    PUT 上传文件的实际处理逻辑

    Args:
        request: 请求对象
        token: 认证 token（如果启用认证）
        filename_from_path: 从 URL 路径中提取的文件名（可选）
        expires_in: 有效期（秒）；None 表示永不过期
        access_path: 访问命名空间（query path）
        protected_raw: 是否受保护（原始 query 值）

    Returns:
        包含完整下载 URL 的响应
    """
    intent = resolve_access_intent(
        "file",
        path=access_path,
        protected=parse_optional_bool(protected_raw),
    )
    try:
        # 读取原始文件内容
        content = await request.body()

        # 确定原始文件名（优先级：路径 > Content-Disposition > URL 最后一段 > 基于时间戳）
        original_filename = None

        # 1. 优先使用 URL 路径中的文件名
        if filename_from_path:
            original_filename = filename_from_path
        else:
            # 2. 尝试从 Content-Disposition 头获取文件名
            content_disposition = request.headers.get("content-disposition", "")
            if "filename=" in content_disposition:
                parts = content_disposition.split("filename=")
                if len(parts) > 1:
                    original_filename = parts[1].strip("\"'")

            # 3. 如果仍然没有文件名，尝试从 URL 最后一段推断（例如：curl -T file http://server/file.log）
            if not original_filename or original_filename == "unnamed":
                # request.url.path 形如 "/apollo.log" 或 "/logs/apollo.log"
                path = request.url.path or ""
                last_segment = path.strip("/").split("/")[-1] if path.strip("/") else ""

                # 如果最后一段看起来像带扩展名的文件（包含 "."），则作为原始文件名
                if last_segment and "." in last_segment:
                    original_filename = last_segment

            # 4. 如果仍然没有文件名，使用基于时间戳的默认文件名
            if not original_filename or original_filename == "unnamed":
                from datetime import datetime

                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                original_filename = f"file_{timestamp}"

        # 获取客户端 IP
        remote_address = get_client_ip(request)

        # 保存文件（不再区分用户名）
        encoded_filename, meta = file_service.save_file(
            file_content=content,
            original_filename=original_filename,
            remote_address=remote_address,
            declared_content_type=request.headers.get("content-type"),
            expires_in=expires_in,
            protected=intent.protected,
        )

        # 构造响应（PUT 方式需要在使用默认文件名时附加 hint）
        return _build_upload_response(
            request,
            encoded_filename,
            meta,
            add_hint=original_filename.startswith("file_"),
        )

    except ValueError as e:
        raise HTTPException(status_code=413, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to upload file: {e!s}") from e


@router.put("/")
async def upload_file_put_root(
    request: Request,
    expires_in: str | None = Query(None, description="有效期（秒，正整数）；不填表示永不过期"),
    path: str | None = Query(None, description="访问路径：/public 或 /protect；可省略"),
    protected: str | None = Query(
        None, description="是否受保护；可省略。与 path 都省略时默认 /protect"
    ),
    token: str | None = Depends(verify_write_token),
):
    """
    使用 PUT 方法上传文件（原始文件内容）

    已移除用户名逻辑，统一走单一命名空间。
    当使用 `curl --upload-file` 时，可以写成：
        curl --upload-file file.log http://server/file.log

    Args:
        request: 请求对象
        expires_in: 有效期（秒，正整数）；不填表示永不过期
        path: 访问命名空间
        protected: 是否受保护
        token: 认证 token（如果启用认证）

    Returns:
        包含完整下载 URL 的响应；设置有效期时含 expires_at
    """
    return await _upload_file_put(
        request,
        token,
        expires_in=_parse_expires_in(expires_in),
        access_path=path,
        protected_raw=protected,
    )


@router.put("/{upload_path:path}")
async def upload_file_put(
    request: Request,
    upload_path: str = PathParam(..., description="URL 路径，仅用来推断原始文件名"),
    expires_in: str | None = Query(None, description="有效期（秒，正整数）；不填表示永不过期"),
    path: str | None = Query(None, description="访问路径：/public 或 /protect；可省略"),
    protected: str | None = Query(
        None, description="是否受保护；可省略。与 path 都省略时默认 /protect"
    ),
    token: str | None = Depends(verify_write_token),
):
    """
    使用 PUT 方法上传文件（原始文件内容）
    支持 curl --upload-file 命令，且移除了 username 的语义，只保留“文件名”语义。

    URL 路径只推断文件名；访问命名空间用 query 的 path / protected。

    Args:
        request: 请求对象
        upload_path: 请求路径（例如 apollo.log 或 logs/apollo.log）
        expires_in: 有效期（秒，正整数）；不填表示永不过期
        path: 访问命名空间
        protected: 是否受保护
        token: 认证 token（如果启用认证）

    Returns:
        包含完整下载 URL 的响应；设置有效期时含 expires_at
    """
    # 整个 upload_path 只用来推断原始文件名，与存储 / 访问命名空间无关
    # 例如:
    #   curl -T file.log http://server/file.log         -> original_filename: file.log
    #   curl -T file.log http://server/logs/file.log    -> original_filename: file.log
    #   curl -T file.log http://server/                 -> original_filename: 基于时间戳的默认名
    if upload_path:
        filename_from_path = upload_path.split("/")[-1]
    else:
        filename_from_path = None

    return await _upload_file_put(
        request,
        token,
        filename_from_path,
        _parse_expires_in(expires_in),
        access_path=path,
        protected_raw=protected,
    )


@router.get("/{encoded_filename}/{original_filename}")
async def download_file(
    encoded_filename: str = PathParam(..., description="编码后的文件名"),
    original_filename: str = PathParam(..., description="原始文件名（仅用于美化 URL）"),
    token: str | None = Depends(verify_read_token),
):
    """
    下载文件

    Args:
        encoded_filename: 编码后的文件名
        original_filename: 原始文件名（仅用于美化 URL，不参与查找）
        token: 认证 token（如果启用认证）

    Returns:
        文件内容
    """
    # 先校验元信息与过期墓碑，再校验盘上内容文件是否存在
    meta = file_service.get_meta(encoded_filename)
    if meta and file_service.is_expired(meta):
        raise HTTPException(status_code=410, detail="File has expired")

    if not file_service.file_exists(encoded_filename):
        raise HTTPException(status_code=404, detail="File not found")

    if meta and (meta.share_mode == "voice" or not meta.allow_download):
        raise HTTPException(
            status_code=403,
            detail="Direct download is disabled for this resource",
        )

    # 读取文件内容
    content = file_service.read_file(encoded_filename)

    if content is None:
        raise HTTPException(status_code=404, detail="File not found")

    # 确定要使用的文件名
    if meta and meta.original_filename:
        original_filename = meta.original_filename
    else:
        # 降级：使用编码后的文件名
        original_filename = encoded_filename

    # 返回文件内容
    return Response(
        content=content,
        media_type="application/octet-stream",
        headers={"Content-Disposition": content_disposition(original_filename, inline=False)},
    )


@router.get("/{encoded_filename}/{original_filename}/meta")
async def get_file_meta(
    encoded_filename: str = PathParam(..., description="编码后的文件名"),
    original_filename: str = PathParam(..., description="原始文件名（仅用于美化 URL）"),
    token: str | None = Depends(verify_read_token),
):
    """
    获取文件元信息

    Args:
        encoded_filename: 编码后的文件名
        token: 认证 token（如果启用认证）

    Returns:
        文件元信息（包括上传时间、原始文件名、上传者 IP 等）
    """
    # 先取元信息并判定过期（清盘墓碑仍返回 410），再校验盘上内容文件是否存在
    meta = file_service.get_meta(encoded_filename)

    if meta is None:
        raise HTTPException(status_code=404, detail="File metadata not found")

    if file_service.is_expired(meta):
        raise HTTPException(status_code=410, detail="File has expired")

    if not file_service.file_exists(encoded_filename):
        raise HTTPException(status_code=404, detail="File not found")

    # 返回元信息（剔除访问凭据：持全局读 token 即可读出它，会让 per-file 凭据失去意义）
    meta_payload = meta.model_dump(mode="json")
    meta_payload.pop("token", None)

    return {
        "message": "File metadata retrieved successfully",
        "meta": meta_payload,
    }
