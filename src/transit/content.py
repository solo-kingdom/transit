"""
内容类型判定与响应处置

决定一个文件以什么 Content-Type 返回、是内联展示还是触发下载。
判定以文件名扩展名为准：内联与否是安全决策，不能让上传方单方面指定。
"""

import mimetypes
from pathlib import Path
from typing import Optional
from urllib.parse import quote

# 视为「上传方未指定」的声明类型
UNSPECIFIED_TYPES = {"", "application/octet-stream"}

# 可以内联展示的类型前缀
INLINE_PREFIXES = ("text/", "video/", "audio/")

# 可以内联展示的完整类型
INLINE_EXACT_TYPES = {"application/pdf"}

# 可内联的图片类型中需要排除的：SVG 能内嵌脚本，内联即 XSS 入口
INLINE_EXCLUDED_TYPES = {"image/svg+xml"}

FALLBACK_TYPE = "application/octet-stream"

# 显式补全 Python 标准库 mimetypes 在容器精简镜像（python:3.13-slim）缺失的常见音频 MIME
# 注：.webm 不放入此通用表，以保留普通文件默认 video/webm 语义；
# 语音分享模式下由 validate_voice_format 转为 audio/webm
AUDIO_EXTENSION_TYPES: dict[str, str] = {
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/opus",
    ".flac": "audio/flac",
}

# 跨端原生兼容最佳的推荐音频格式
VOICE_PREFERRED_EXTENSIONS: frozenset[str] = frozenset({".mp3", ".m4a", ".aac", ".wav"})

# 允许上传但存在特定 iOS Safari / 移动端兼容差异的音频格式与提示
_OGG_IOS_WARNING = (
    "Ogg 容器仅在 iOS 18.4+ Safari 原生支持，较低版本 iOS 设备可能无法播放，"
    "建议优先使用 .m4a 或 .mp3"
)
VOICE_WARN_EXTENSIONS: dict[str, str] = {
    ".webm": (
        "WebM 音频在 iOS 17.5 以下版本的 Safari 中可能无法稳定播放，"
        "跨端推荐优先使用 .m4a 或 .mp3"
    ),
    ".ogg": _OGG_IOS_WARNING,
    ".oga": _OGG_IOS_WARNING,
    ".opus": "Opus 文件在旧版 iOS Safari 上兼容性有限，若需兼容全端请优先使用 .m4a 或 .mp3",
    ".flac": (
        "FLAC 无损音频体积较大，在部分旧版 iOS / 移动端环境兼容性或加载性能一般，"
        "跨端语音分享推荐 .m4a 或 .mp3"
    ),
}

# 浏览器普遍无法原生解码播放的常见语音编码格式
VOICE_UNSUPPORTED_AUDIO_EXTENSIONS: frozenset[str] = frozenset({".amr", ".silk"})


def detect_content_type(original_filename: str, declared: Optional[str] = None) -> str:
    """
    判定文件内容类型

    优先级：显式音频扩展名映射 > 标准库扩展名推导 > 上传请求声明的类型 > 通用二进制。
    上传方声明的类型不会覆盖扩展名推导出的结果。

    Args:
        original_filename: 原始文件名
        declared: 上传请求声明的内容类型

    Returns:
        内容类型字符串
    """
    ext = Path(original_filename).suffix.lower()
    if ext in AUDIO_EXTENSION_TYPES:
        return AUDIO_EXTENSION_TYPES[ext]

    guessed = mimetypes.guess_type(original_filename)[0]
    if guessed:
        return guessed

    if declared and declared not in UNSPECIFIED_TYPES:
        return declared

    return FALLBACK_TYPE


def validate_voice_format(original_filename: str) -> tuple[str, str | None]:
    """
    校验语音分享允许上传的音频扩展名，返回规范 MIME 与可选兼容提示

    Args:
        original_filename: 原始文件名

    Returns:
        (content_type, compatibility_warning)

    Raises:
        ValueError: 不支持的扩展名或浏览器无法原生播放的编码格式
    """
    ext = Path(original_filename).suffix.lower()
    if ext in VOICE_UNSUPPORTED_AUDIO_EXTENSIONS:
        raise ValueError(
            f"Unsupported audio format {ext}: browsers cannot play {ext} natively; "
            "please convert to .m4a or .mp3 first"
        )

    if ext in VOICE_PREFERRED_EXTENSIONS:
        return AUDIO_EXTENSION_TYPES[ext], None

    if ext == ".webm":
        return "audio/webm", VOICE_WARN_EXTENSIONS[".webm"]

    if ext in VOICE_WARN_EXTENSIONS:
        return AUDIO_EXTENSION_TYPES[ext], VOICE_WARN_EXTENSIONS[ext]

    allowed = ", ".join(sorted(VOICE_PREFERRED_EXTENSIONS | set(VOICE_WARN_EXTENSIONS)))
    raise ValueError(f"Unsupported audio format; allowed extensions: {allowed}")


def is_inline(content_type: str) -> bool:
    """
    判断该内容类型是否应内联展示（而非触发下载）

    Args:
        content_type: 内容类型

    Returns:
        True 表示内联展示，False 表示作为附件下载
    """
    if content_type in INLINE_EXCLUDED_TYPES:
        return False

    if content_type.startswith(INLINE_PREFIXES):
        return True

    if content_type in INLINE_EXACT_TYPES:
        return True

    return content_type.startswith("image/")


def content_disposition(original_filename: str, inline: bool) -> str:
    """
    构造 RFC 5987 的 Content-Disposition 头值

    同时给出 ASCII 降级文件名与 UTF-8 编码的完整文件名，兼容非 ASCII 文件名。

    Args:
        original_filename: 原始文件名
        inline: 是否内联展示

    Returns:
        Content-Disposition 头值
    """
    disposition = "inline" if inline else "attachment"
    quoted = quote(original_filename, safe="")
    ascii_filename = original_filename.encode("ascii", "replace").decode("ascii")

    return f"{disposition}; filename=\"{ascii_filename}\"; filename*=UTF-8''{quoted}"
