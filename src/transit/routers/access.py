"""
文件访问与撤销删除路由

- GET /public/{encoded}/{original} — 公开文件，无需凭据
- GET /protect/{token}/{original} — 受保护文件，路径内 token 即凭据
- GET /f/{token}/{original} — 兼容旧链接，语义同 /protect
- DELETE /protect/{token}[/{original}]、/f/{token}[/{original}] — 按凭据撤销文件分享（需写凭据）
- DELETE /public/{encoded}[/{original}] — 按编码名撤销公开文件（需写凭据）
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, JSONResponse

from ..auth import verify_write_token
from ..content import content_disposition, detect_content_type, is_inline
from ..services.file_service import DeleteResult, file_service

router = APIRouter()


def _file_response(encoded_filename: str, original_filename: str) -> FileResponse:
    """按编码文件名取文件并构造响应；先判过期 410 墓碑，再查磁盘文件是否存在"""
    meta = file_service.get_meta(encoded_filename)
    if file_service.is_expired(meta):
        raise HTTPException(status_code=410, detail="File has expired")

    file_path = file_service.get_file_path(encoded_filename)
    if file_path is None:
        raise HTTPException(status_code=404, detail="File not found")

    filename = meta.original_filename if meta and meta.original_filename else original_filename
    content_type = (
        meta.content_type if meta and meta.content_type else detect_content_type(filename)
    )

    return FileResponse(
        file_path,
        media_type=content_type,
        headers={
            "Content-Disposition": content_disposition(filename, inline=is_inline(content_type)),
            "X-Content-Type-Options": "nosniff",
        },
    )


def _delete_response(result: DeleteResult | None) -> JSONResponse:
    """构造删除接口统一响应（404 或 200 + Cache-Control: no-store）"""
    if result is None:
        raise HTTPException(status_code=404, detail="File not found")
    return JSONResponse(
        content=result.to_payload(),
        status_code=200,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/public/{encoded_filename}/{original_filename}")
async def access_public_file(
    encoded_filename: str = PathParam(..., description="编码文件名"),
    original_filename: str = PathParam(..., description="原始文件名（仅用于美化 URL）"),
):
    """
    公开文件访问

    仅当元信息标记为未保护且允许下载时可取；受保护文件或语音分享不能借编码名绕过。
    """
    meta = file_service.get_meta(encoded_filename)
    if meta is None or meta.protected or meta.share_mode == "voice" or not meta.allow_download:
        raise HTTPException(status_code=404, detail="File not found")

    return _file_response(encoded_filename, original_filename)


@router.get("/protect/{token}/{original_filename}")
@router.get("/f/{token}/{original_filename}")
async def access_protected_file(
    token: str = PathParam(..., description="文件访问凭据"),
    original_filename: str = PathParam(..., description="原始文件名（仅用于美化 URL）"),
):
    """
    受保护文件访问（/f 为兼容别名）

    只校验路径里的凭据，不校验全局读 token——链接自足。
    """
    encoded_filename = file_service.find_by_token(token)
    if not encoded_filename:
        raise HTTPException(status_code=404, detail="File not found")

    meta = file_service.get_meta(encoded_filename)
    # 公开文件也可凭 token 访问；语音分享与禁止下载资源屏蔽；缺失 meta 按不存在处理
    if meta is None or meta.share_mode == "voice" or not meta.allow_download:
        raise HTTPException(status_code=404, detail="File not found")

    return _file_response(encoded_filename, original_filename)


def _perform_token_delete(token: str) -> JSONResponse:
    try:
        result = file_service.delete_by_token(token, expected_share_mode="file")
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Failed to delete file: {e!s}") from e
    return _delete_response(result)


def _perform_public_delete(encoded_filename: str) -> JSONResponse:
    try:
        result = file_service.delete_by_encoded(
            encoded_filename,
            expected_share_mode="file",
            require_public=True,
        )
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Failed to delete file: {e!s}") from e
    return _delete_response(result)


@router.delete("/protect/{token}")
@router.delete("/f/{token}")
async def delete_file_by_token(
    token: Annotated[str, PathParam(description="文件访问凭据")],
    write_token: Annotated[str | None, Depends(verify_write_token)] = None,
):
    """按文件凭据撤销普通文件分享（兼容受保护与公开文件的 token；拒绝语音分享）"""
    return _perform_token_delete(token)


@router.delete("/protect/{token}/{original_filename}")
@router.delete("/f/{token}/{original_filename}")
async def delete_file_by_token_with_filename(
    token: Annotated[str, PathParam(description="文件访问凭据")],
    original_filename: Annotated[str, PathParam(description="原始文件名（仅用于匹配分享链接）")],
    write_token: Annotated[str | None, Depends(verify_write_token)] = None,
):
    """按完整分享路径撤销普通文件分享（兼容受保护与公开文件的 token；拒绝语音分享）"""
    return _perform_token_delete(token)


@router.delete("/public/{encoded_filename}")
async def delete_public_file(
    encoded_filename: Annotated[str, PathParam(description="编码文件名")],
    write_token: Annotated[str | None, Depends(verify_write_token)] = None,
):
    """按编码文件名撤销公开文件分享（受保护文件与语音分享返回 404）"""
    return _perform_public_delete(encoded_filename)


@router.delete("/public/{encoded_filename}/{original_filename}")
async def delete_public_file_with_filename(
    encoded_filename: Annotated[str, PathParam(description="编码文件名")],
    original_filename: Annotated[str, PathParam(description="原始文件名（仅用于匹配分享链接）")],
    write_token: Annotated[str | None, Depends(verify_write_token)] = None,
):
    """按完整公开分享路径撤销公开文件分享（受保护文件与语音分享返回 404）"""
    return _perform_public_delete(encoded_filename)
