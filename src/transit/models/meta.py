"""
文件元信息数据模型
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class FileMeta(BaseModel):
    """文件元信息"""

    # 编码后的文件名
    encoded_filename: str

    # 原始文件名
    original_filename: str

    # 上传时间
    upload_time: datetime

    # 上传者的 IP 地址
    remote_address: str

    # 文件大小（字节）
    file_size: int

    # 访问凭据：受保护文件用它组成 /protect/{token}/... 链接
    # 本次变更前写入的元信息文件没有这个字段，默认空串
    token: str = ""

    # 是否走受保护命名空间；缺省 True（兼容旧文件，等同原 /f/ 语义）
    protected: bool = True

    # 上传时判定的内容类型，决定内联展示还是下载
    # 本次变更前写入的元信息文件没有这个字段，默认空串
    content_type: str = ""

    # 文件过期时间；为空表示永不过期
    # 本次变更前写入的元信息文件没有这个字段，默认 None（即不过期）
    expires_at: datetime | None = None

    # 到期清盘时间（仅删除磁盘内容文件，保留元信息作为 410 墓碑）；None 表示尚未清盘
    content_purged_at: datetime | None = None

    # 分享类型：file（普通文件中转）或 voice（语音网页播放）
    share_mode: Literal["file", "voice"] = "file"

    # 是否允许下载；语音分享固定 False，用于封堵直链下载入口
    allow_download: bool = True

    # 可选展示标题（主要用于语音分享页展示）
    title: str = ""

    # （已移除 username 和按用户名分目录的概念）
