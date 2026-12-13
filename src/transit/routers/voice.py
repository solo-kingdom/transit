"""
语音分享路由（L2 增强防直链播放）

- POST /voice — 上传语音文件并返回独立播放页链接（需写凭据）
- PUT /voice/{filename} — 裸流上传语音文件（需写凭据）
- GET /v/{token} — 渲染网页播放页并种下 HttpOnly 会话 Cookie + 短效票据
- GET /v/{token}/ticket — 纯 GET 续期短效播放票据（兼容 Caddy 9201 读端口）
- GET|HEAD /v/{token}/stream — 校验短效票据、Cookie 与 Fetch Metadata 后流式输出音频（Range 206）
"""

from pathlib import Path
from typing import Annotated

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
from fastapi import (
    Path as PathParam,
)
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from ..auth import verify_write_token
from ..config import settings
from ..content import detect_content_type, validate_voice_format
from ..services.file_service import file_service
from ..services.voice_ticket import (
    VOICE_COOKIE_NAME,
    check_voice_request_headers,
    generate_session_id,
    is_https_request,
    issue_ticket,
    verify_ticket,
)
from ..voice_render import (
    render_voice_expired_page,
    render_voice_not_found_page,
    render_voice_player_page,
)
from .files import _parse_expires_in, get_client_ip, get_download_base_url

router = APIRouter()

VOICE_PAGE_CSP = (
    "default-src 'self'; "
    "media-src 'self'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'none'"
)


def _no_store_headers() -> dict[str, str]:
    return {
        "Cache-Control": "no-store, no-cache, private",
        "Pragma": "no-cache",
        "X-Content-Type-Options": "nosniff",
        "X-Robots-Tag": "noindex, nofollow",
    }


def _page_headers() -> dict[str, str]:
    headers = _no_store_headers()
    headers["Referrer-Policy"] = "same-origin"
    headers["Content-Security-Policy"] = VOICE_PAGE_CSP
    return headers


def _clean_audio_filename(raw_name: str | None) -> str:
    name = Path((raw_name or "").strip()).name
    if not name or name in {".", ".."}:
        raise HTTPException(status_code=400, detail="Invalid audio filename")
    return name


def _save_voice_payload(
    request: Request,
    *,
    content: bytes,
    raw_filename: str | None,
    expires_in: int | None,
    title: str | None,
) -> dict[str, str]:
    original_filename = _clean_audio_filename(raw_filename)
    if not content:
        raise HTTPException(status_code=400, detail="Audio file cannot be empty")

    try:
        content_type, compat_warning = validate_voice_format(original_filename)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    clean_title = (title or "").strip()[:200]
    remote_address = get_client_ip(request)

    try:
        _, meta = file_service.save_file(
            file_content=content,
            original_filename=original_filename,
            remote_address=remote_address,
            expires_in=expires_in,
            protected=True,
            share_mode="voice",
            allow_download=False,
            title=clean_title,
            content_type_override=content_type,
        )
    except ValueError as e:
        raise HTTPException(status_code=413, detail=str(e))
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Failed to upload voice: {e!s}")

    base = get_download_base_url(request)
    payload: dict[str, str] = {
        "play_url": f"{base}/v/{meta.token}",
        "content_type": meta.content_type,
    }
    if meta.expires_at is not None:
        payload["expires_at"] = meta.expires_at.isoformat()
    if compat_warning:
        payload["compatibility_warning"] = compat_warning
    return payload


def _resolve_voice_meta(token: str):
    """按分享 token 反查并校验确为语音分享资源（内容已清盘时仍返回 meta 以便判 410）"""
    encoded_filename = file_service.find_by_token(token)
    if not encoded_filename:
        return None, None

    meta = file_service.get_meta(encoded_filename)
    if meta is None or meta.share_mode != "voice":
        return None, None

    file_path = file_service.get_file_path(encoded_filename)
    return meta, file_path


def _display_title_of(meta) -> str:
    clean = (meta.title or "").strip()
    if clean:
        return clean
    return Path(meta.original_filename).name or "语音分享"


def _valid_cookie_sid(raw_sid: str | None) -> str | None:
    if not raw_sid:
        return None
    candidate = raw_sid.strip()
    if 16 <= len(candidate) <= 128 and all(ch.isascii() and ch.isprintable() for ch in candidate):
        return candidate
    return None


@router.post("/voice")
async def upload_voice_post(
    request: Request,
    file: Annotated[UploadFile, File(description="要分享的音频文件")],
    expires_in: Annotated[
        str | None, Form(description="有效期（秒，正整数）；不填表示永不过期")
    ] = None,
    title: Annotated[str | None, Form(description="可选展示标题")] = None,
    token: Annotated[str | None, Depends(verify_write_token)] = None,
):
    """上传语音文件（multipart），返回网页播放链接（不可直接下载）"""
    parsed_expires = _parse_expires_in(expires_in)
    content = await file.read()
    return _save_voice_payload(
        request,
        content=content,
        raw_filename=file.filename,
        expires_in=parsed_expires,
        title=title,
    )


@router.put("/voice/{filename}")
async def upload_voice_put(
    request: Request,
    filename: Annotated[str, PathParam(description="音频文件名（需带合法音频扩展名）")],
    expires_in: Annotated[
        str | None, Query(description="有效期（秒，正整数）；不填表示永不过期")
    ] = None,
    title: Annotated[str | None, Query(description="可选展示标题")] = None,
    token: Annotated[str | None, Depends(verify_write_token)] = None,
):
    """使用 PUT 裸流上传语音文件（不声明表单参数，避免鉴权误消费流）"""
    parsed_expires = _parse_expires_in(expires_in)
    content = await request.body()
    return _save_voice_payload(
        request,
        content=content,
        raw_filename=filename,
        expires_in=parsed_expires,
        title=title,
    )


@router.delete("/v/{token}")
async def delete_voice_share(
    token: Annotated[str, PathParam(description="语音分享凭据")],
    write_token: Annotated[str | None, Depends(verify_write_token)] = None,
):
    """撤销并硬删语音分享资源（需写凭据）"""
    try:
        result = file_service.delete_by_token(token, expected_share_mode="voice")
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Failed to delete voice share: {e!s}") from e
    if result is None:
        raise HTTPException(status_code=404, detail="Voice share not found")
    return JSONResponse(
        content=result.to_payload(),
        status_code=200,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/v/{token}", response_class=HTMLResponse)
async def voice_player_page(
    request: Request,
    token: Annotated[str, PathParam(description="语音分享凭据")],
):
    """语音分享播放页：种下 HttpOnly 会话 Cookie 并内嵌短效播放票据"""
    meta, file_path = _resolve_voice_meta(token)
    if meta is None:
        return HTMLResponse(
            render_voice_not_found_page(),
            status_code=404,
            headers=_page_headers(),
        )

    display_title = _display_title_of(meta)
    if file_service.is_expired(meta):
        return HTMLResponse(
            render_voice_expired_page(display_title, meta.expires_at),
            status_code=410,
            headers=_page_headers(),
        )

    if file_path is None:
        return HTMLResponse(
            render_voice_not_found_page(),
            status_code=404,
            headers=_page_headers(),
        )

    sid = _valid_cookie_sid(request.cookies.get(VOICE_COOKIE_NAME)) or generate_session_id()
    ticket, ticket_exp = issue_ticket(token, sid, expires_at=meta.expires_at)

    try:
        _, compat_warning = validate_voice_format(meta.original_filename)
    except ValueError:
        compat_warning = None

    content_type = meta.content_type or detect_content_type(meta.original_filename)
    html_body = render_voice_player_page(
        display_title=display_title,
        content_type=content_type,
        file_size=meta.file_size,
        stream_url=f"/v/{token}/stream?t={ticket}",
        ticket_url=f"/v/{token}/ticket",
        ticket_expires_at=ticket_exp,
        expires_at=meta.expires_at,
        compatibility_warning=compat_warning,
    )

    response = HTMLResponse(html_body, status_code=200, headers=_page_headers())
    response.set_cookie(
        key=VOICE_COOKIE_NAME,
        value=sid,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
        path=f"/v/{token}",
    )
    return response


@router.get("/v/{token}/ticket")
async def refresh_voice_ticket(
    request: Request,
    token: Annotated[str, PathParam(description="语音分享凭据")],
):
    """纯 GET 续期短效播放票据（兼容 Caddy 9201 只读端口）"""
    deny_reason = check_voice_request_headers(request)
    if deny_reason:
        raise HTTPException(status_code=403, detail=deny_reason)

    meta, file_path = _resolve_voice_meta(token)
    if meta is None:
        raise HTTPException(status_code=404, detail="Voice share not found")

    if file_service.is_expired(meta):
        raise HTTPException(status_code=410, detail="Voice share has expired")

    if file_path is None:
        raise HTTPException(status_code=404, detail="Voice share not found")

    sid = _valid_cookie_sid(request.cookies.get(VOICE_COOKIE_NAME))
    if settings.voice_require_cookie and not sid:
        raise HTTPException(status_code=403, detail="Missing playback session cookie")
    if not sid:
        sid = generate_session_id()

    ticket, ticket_exp = issue_ticket(token, sid, expires_at=meta.expires_at)
    payload: dict[str, object] = {
        "stream_url": f"/v/{token}/stream?t={ticket}",
        "ticket_expires_at": ticket_exp,
    }
    if meta.expires_at is not None:
        payload["expires_at"] = meta.expires_at.isoformat()

    return JSONResponse(content=payload, headers=_no_store_headers())


@router.api_route("/v/{token}/stream", methods=["GET", "HEAD"])
async def stream_voice_audio(
    request: Request,
    token: Annotated[str, PathParam(description="语音分享凭据")],
    t: Annotated[str | None, Query(description="短效播放票据")] = None,
):
    """校验 L2 短效票据、会话 Cookie 与请求来源后返回支持 Range 206 的内联音频流"""
    deny_reason = check_voice_request_headers(request)
    if deny_reason:
        raise HTTPException(status_code=403, detail=deny_reason)

    meta, file_path = _resolve_voice_meta(token)
    if meta is None:
        raise HTTPException(status_code=404, detail="Voice share not found")

    if file_service.is_expired(meta):
        raise HTTPException(status_code=410, detail="Voice share has expired")

    if file_path is None:
        raise HTTPException(status_code=404, detail="Voice share not found")

    sid = _valid_cookie_sid(request.cookies.get(VOICE_COOKIE_NAME))
    if not verify_ticket(t, token, sid):
        raise HTTPException(status_code=403, detail="Invalid or expired playback ticket")

    content_type = meta.content_type or detect_content_type(meta.original_filename)
    headers = _no_store_headers()
    headers["Content-Disposition"] = "inline"
    return FileResponse(file_path, media_type=content_type, headers=headers)
