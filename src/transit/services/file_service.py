"""
文件处理服务模块
实现文件上传、下载、编码、撤销删除与到期清盘核心功能
"""

import json
import logging
import os
import secrets
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from ..config import settings
from ..content import detect_content_type
from ..models.meta import FileMeta

logger = logging.getLogger(__name__)

# 元信息文件名形态：.meta.{编码文件名}.json，与文件同放在数据目录下
META_PREFIX = ".meta."
META_SUFFIX = ".json"


@dataclass(frozen=True, slots=True)
class DeleteResult:
    """文件/语音撤销删除结果（不含明文 token）"""

    share_mode: Literal["file", "voice"]
    title: str
    original_filename: str
    file_size: int
    upload_time: datetime
    content_removed: bool
    was_expired: bool

    def to_payload(self) -> dict[str, object]:
        """构造统一删除 JSON 回执（严禁回显明文 token）"""
        return {
            "deleted": True,
            "share_mode": self.share_mode,
            "title": self.title,
            "original_filename": self.original_filename,
            "file_size": self.file_size,
            "upload_time": self.upload_time.isoformat(),
            "content_removed": self.content_removed,
            "was_expired": self.was_expired,
        }


class FileService:
    """文件服务类"""

    def __init__(self):
        self.data_dir = settings.data_dir
        self.max_file_size = settings.max_file_size
        self.remove_exec_permission = settings.remove_exec_permission

        # 保护 _token_index 懒构建/写入/弹出、硬删及清盘写回的线程重入锁
        self._lock = threading.RLock()

        # 访问凭据 -> 编码文件名 的反查索引
        # 访问路径是热路径（一次播放会发多次分段请求），逐请求扫元信息文件不可接受；
        # 这里只缓存本进程写入的内容，首次访问时构建，进程重启后重建
        self._token_index: dict[str, str] | None = None

        # 确保数据目录存在
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def generate_encoded_filename(self, original_filename: str) -> str:
        """
        生成随机编码的文件名（使用 UUID）

        Args:
            original_filename: 原始文件名

        Returns:
            编码后的文件名（保留原始扩展名）
        """
        unique_id = str(uuid.uuid4())
        ext = Path(original_filename).suffix
        return f"{unique_id}{ext}"

    def generate_token(self) -> str:
        """
        生成文件的访问凭据

        128 位随机量，不做唯一性检查——碰撞概率可忽略，
        而为它逐次扫描全部元信息文件得不偿失。

        Returns:
            访问凭据字符串
        """
        return secrets.token_urlsafe(16)

    def _build_token_index(self) -> dict[str, str]:
        """扫描元信息文件构建访问凭据索引"""
        index: dict[str, str] = {}

        for meta_path in self.data_dir.glob(f"{META_PREFIX}*{META_SUFFIX}"):
            try:
                with open(meta_path, encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, json.JSONDecodeError):
                continue

            token = data.get("token")
            encoded_filename = data.get("encoded_filename")
            if token and encoded_filename:
                index[token] = encoded_filename

        return index

    def _ensure_token_index_locked(self) -> dict[str, str]:
        """懒加载访问凭据索引（调用方需持有 self._lock）"""
        if self._token_index is None:
            self._token_index = self._build_token_index()
        return self._token_index

    def find_by_token(self, token: str) -> str | None:
        """
        按访问凭据反查编码文件名（带磁盘元信息缺失时的索引自愈）

        Args:
            token: 访问凭据

        Returns:
            编码文件名，没有对应文件时返回 None
        """
        if not token:
            return None

        with self._lock:
            index = self._ensure_token_index_locked()
            encoded_filename = index.get(token)
            if not encoded_filename:
                return None

            name = self._safe_encoded_name(encoded_filename)
            if name is None or not self.get_meta_path(name).exists():
                index.pop(token, None)
                return None

            return name

    def _safe_encoded_name(self, encoded_filename: str) -> str | None:
        """
        校验编码文件名

        必须是单个普通路径段，且不是元信息文件、隐藏文件或统计数据库——元信息与文件同目录，
        且带 per-file 访问凭据，能按名取到它就等于拿到了该文件的凭据。

        Args:
            encoded_filename: 客户端给出的编码文件名

        Returns:
            通过校验的编码文件名；不合法时返回 None
        """
        if not encoded_filename or encoded_filename != Path(encoded_filename).name:
            return None

        if encoded_filename.startswith(".") or encoded_filename in {
            "stats.db",
            "stats.db-wal",
            "stats.db-shm",
        }:
            return None

        return encoded_filename

    def get_file_path(self, encoded_filename: str) -> Path | None:
        """
        把编码文件名解析为数据目录内的普通文件

        先拼接再 `resolve()`，然后用「是否仍在数据目录内」判定——`resolve()` 会展开
        符号链接与 `..`，绝对路径在拼接时会丢弃左边的根，三种逃逸方式因此收敛成同一句
        判定，不需要另外枚举禁止模式（与页面资源侧同一套做法）。

        Args:
            encoded_filename: 编码后的文件名

        Returns:
            文件路径；编码名不合法、解析结果越出数据目录、或不是普通文件时返回 None
        """
        name = self._safe_encoded_name(encoded_filename)
        if name is None:
            return None

        root = self.data_dir.resolve()
        try:
            candidate = (root / name).resolve()
        except (OSError, RuntimeError):
            return None

        if not candidate.is_relative_to(root):
            return None

        if not candidate.is_file():
            return None

        return candidate

    def get_meta_path(self, encoded_filename: str) -> Path:
        """
        获取元信息文件的完整路径（不再区分用户名）

        Args:
            encoded_filename: 编码后的文件名

        Returns:
            元信息文件完整路径
        """
        return self.data_dir / f"{META_PREFIX}{encoded_filename}{META_SUFFIX}"

    def _write_meta_atomic(self, meta_path: Path, meta: FileMeta) -> None:
        """同目录临时文件 + os.replace 原子写入元信息"""
        tmp_path = meta_path.parent / f".tmp.{os.getpid()}.{uuid.uuid4().hex}.meta"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(
                    meta.model_dump(mode="json"),
                    f,
                    ensure_ascii=False,
                    indent=2,
                    default=str,
                )
                f.flush()
            os.replace(tmp_path, meta_path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise

    def save_meta(
        self,
        encoded_filename: str,
        original_filename: str,
        file_size: int,
        remote_address: str,
        token: str,
        content_type: str,
        expires_in: int | None = None,
        protected: bool = True,
        share_mode: Literal["file", "voice"] = "file",
        allow_download: bool = True,
        title: str = "",
    ) -> FileMeta:
        """
        保存文件元信息

        Args:
            encoded_filename: 编码后的文件名
            original_filename: 原始文件名
            file_size: 文件大小
            remote_address: 上传者 IP 地址
            token: 访问凭据
            content_type: 内容类型
            expires_in: 有效期（秒）；None 表示永不过期
            protected: 是否受保护（/protect）；False 时走 /public
            share_mode: 分享类型（file | voice）
            allow_download: 是否允许直接下载（语音分享固定 False）
            title: 可选展示标题

        Returns:
            文件元信息对象
        """
        now = datetime.now()
        meta = FileMeta(
            encoded_filename=encoded_filename,
            original_filename=original_filename,
            upload_time=now,
            remote_address=remote_address,
            file_size=file_size,
            token=token,
            protected=protected,
            content_type=content_type,
            expires_at=now + timedelta(seconds=expires_in) if expires_in else None,
            share_mode=share_mode,
            allow_download=allow_download,
            title=title,
        )

        meta_path = self.get_meta_path(encoded_filename)
        self._write_meta_atomic(meta_path, meta)
        return meta

    def get_meta(self, encoded_filename: str) -> FileMeta | None:
        """
        读取文件元信息

        Args:
            encoded_filename: 编码后的文件名

        Returns:
            文件元信息对象，如果不存在则返回 None
        """
        name = self._safe_encoded_name(encoded_filename)
        if name is None:
            return None

        meta_path = self.get_meta_path(name)

        if not meta_path.exists():
            return None

        try:
            with open(meta_path, encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data.get("upload_time"), str):
                    data["upload_time"] = datetime.fromisoformat(data["upload_time"])
                return FileMeta(**data)
        except (OSError, json.JSONDecodeError, KeyError, ValueError):
            return None

    def _align_now(self, now: datetime | None, reference: datetime) -> datetime:
        """将当前时间与参考时间（如 expires_at）对齐时区"""
        if now is None:
            return datetime.now(tz=reference.tzinfo)
        if now.tzinfo is None and reference.tzinfo is not None:
            return now.replace(tzinfo=reference.tzinfo)
        if now.tzinfo is not None and reference.tzinfo is None:
            return now.replace(tzinfo=None)
        return now

    def is_expired(self, meta: FileMeta | None, now: datetime | None = None) -> bool:
        """
        判断元信息是否已过期

        没有元信息、或元信息里没有 expires_at 时都视为未过期：
        前者交给调用方按「文件不存在」处理，后者兼容升级前写入的旧文件。

        Args:
            meta: 文件元信息，可以为 None
            now: 可选参考当前时间

        Returns:
            是否已过期
        """
        if meta is None or meta.expires_at is None:
            return False

        current = self._align_now(now, meta.expires_at)
        return current >= meta.expires_at

    def save_file(
        self,
        file_content: bytes,
        original_filename: str,
        remote_address: str,
        declared_content_type: str | None = None,
        expires_in: int | None = None,
        protected: bool = True,
        share_mode: Literal["file", "voice"] = "file",
        allow_download: bool = True,
        title: str = "",
        content_type_override: str | None = None,
    ) -> tuple[str, FileMeta]:
        """
        保存上传的文件

        Args:
            file_content: 文件内容
            original_filename: 原始文件名
            remote_address: 上传者 IP 地址
            declared_content_type: 上传请求声明的内容类型（仅在扩展名推导不出时采用）
            expires_in: 有效期（秒）；None 表示永不过期
            protected: 是否受保护；默认 True（/protect）
            share_mode: 分享类型（file | voice）
            allow_download: 是否允许直接下载
            title: 可选展示标题
            content_type_override: 显式覆盖判定的 MIME 类型（供语音模式使用）

        Returns:
            元组：(编码后的文件名, 文件元信息)

        Raises:
            ValueError: 文件大小超过限制
        """
        if len(file_content) > self.max_file_size:
            raise ValueError(f"File size exceeds maximum limit of {self.max_file_size} bytes")

        encoded_filename = self.generate_encoded_filename(original_filename)
        file_path = self.data_dir / encoded_filename

        while file_path.exists():
            encoded_filename = self.generate_encoded_filename(original_filename)
            file_path = self.data_dir / encoded_filename

        with open(file_path, "wb") as f:
            f.write(file_content)

        if self.remove_exec_permission:
            self._remove_exec_permission(file_path)

        token = self.generate_token()
        content_type = content_type_override or detect_content_type(
            original_filename, declared_content_type
        )

        meta = self.save_meta(
            encoded_filename=encoded_filename,
            original_filename=original_filename,
            file_size=len(file_content),
            remote_address=remote_address,
            token=token,
            content_type=content_type,
            expires_in=expires_in,
            protected=protected,
            share_mode=share_mode,
            allow_download=allow_download,
            title=title,
        )

        with self._lock:
            if self._token_index is not None:
                self._token_index[token] = encoded_filename

        return encoded_filename, meta

    def _delete_locked(
        self,
        encoded_filename: str,
        *,
        expected_share_mode: Literal["file", "voice"],
        require_public: bool = False,
    ) -> DeleteResult | None:
        """
        持锁硬删：严格先删磁盘内容文件，再删 .meta，最后弹出 _token_index

        若磁盘内容文件 unlink 抛出非 FileNotFoundError 的 OSError，立即中止并向上抛出，
        保留 .meta 与索引以阻止降级读路径把无 meta 孤儿文件放出去。
        """
        name = self._safe_encoded_name(encoded_filename)
        if name is None:
            return None

        meta_path = self.get_meta_path(name)
        if not meta_path.exists():
            return None

        meta = self.get_meta(name)
        if meta is None:
            return None

        if meta.share_mode != expected_share_mode:
            return None

        if require_public and meta.protected:
            return None

        was_expired = self.is_expired(meta)

        content_path = self.get_file_path(name)
        content_removed = False
        if content_path is not None:
            try:
                content_path.unlink()
                content_removed = True
            except FileNotFoundError:
                content_removed = False

        try:
            meta_path.unlink()
        except FileNotFoundError:
            pass

        if (
            self._token_index is not None
            and meta.token
            and self._token_index.get(meta.token) == name
        ):
            self._token_index.pop(meta.token, None)

        return DeleteResult(
            share_mode=meta.share_mode,
            title=meta.title,
            original_filename=meta.original_filename,
            file_size=meta.file_size,
            upload_time=meta.upload_time,
            content_removed=content_removed,
            was_expired=was_expired,
        )

    def delete_by_token(
        self,
        token: str,
        *,
        expected_share_mode: Literal["file", "voice"],
    ) -> DeleteResult | None:
        """按访问凭据撤销并硬删指定命名空间的文件或语音分享"""
        if not token:
            return None

        with self._lock:
            encoded_filename = self.find_by_token(token)
            if not encoded_filename:
                return None
            return self._delete_locked(
                encoded_filename,
                expected_share_mode=expected_share_mode,
                require_public=False,
            )

    def delete_by_encoded(
        self,
        encoded_filename: str,
        *,
        expected_share_mode: Literal["file", "voice"] = "file",
        require_public: bool = True,
    ) -> DeleteResult | None:
        """按编码文件名撤销并硬删公开文件"""
        with self._lock:
            return self._delete_locked(
                encoded_filename,
                expected_share_mode=expected_share_mode,
                require_public=require_public,
            )

    def purge_expired_contents(
        self,
        grace_seconds: int,
        now: datetime | None = None,
    ) -> int:
        """
        清盘到期超过宽限期的磁盘内容文件，并保留元信息作为 410 墓碑

        仅移除数据文件内容与回写 content_purged_at，保留 .meta.{encoded}.json
        与内存 _token_index 映射以维持 O(1) 410 响应。
        """
        effective_grace = max(0, int(grace_seconds))
        if not self.data_dir.exists():
            return 0

        purged_count = 0
        for meta_path in list(self.data_dir.glob(f"{META_PREFIX}*{META_SUFFIX}")):
            encoded_filename = meta_path.name[len(META_PREFIX) : -len(META_SUFFIX)]
            name = self._safe_encoded_name(encoded_filename)
            if name is None:
                continue

            meta = self.get_meta(name)
            if meta is None or meta.expires_at is None or meta.content_purged_at is not None:
                continue

            current = self._align_now(now, meta.expires_at)
            if current < meta.expires_at + timedelta(seconds=effective_grace):
                continue

            with self._lock:
                # 持锁复查磁盘状态，避免并发 DELETE 删掉 meta 后被清盘写回复活
                if not meta_path.exists():
                    continue
                locked_meta = self.get_meta(name)
                if (
                    locked_meta is None
                    or locked_meta.expires_at is None
                    or locked_meta.content_purged_at is not None
                ):
                    continue

                locked_now = self._align_now(now, locked_meta.expires_at)
                if locked_now < locked_meta.expires_at + timedelta(seconds=effective_grace):
                    continue

                content_path = self.get_file_path(name)
                if content_path is not None:
                    try:
                        content_path.unlink()
                    except FileNotFoundError:
                        pass
                    except OSError:
                        logger.exception("Failed to purge expired content file: %s", name)
                        continue

                updated_meta = locked_meta.model_copy(update={"content_purged_at": locked_now})
                try:
                    self._write_meta_atomic(meta_path, updated_meta)
                except OSError:
                    logger.exception("Failed to update purged tombstone metadata: %s", name)
                    continue

                purged_count += 1

        if purged_count > 0:
            logger.info(
                "Purged %d expired file content(s) (grace_seconds=%d)",
                purged_count,
                effective_grace,
            )

        return purged_count

    def read_file(self, encoded_filename: str) -> bytes | None:
        """
        读取文件内容

        Args:
            encoded_filename: 编码后的文件名

        Returns:
            文件内容，如果文件不存在则返回 None
        """
        file_path = self.get_file_path(encoded_filename)

        if file_path is None:
            return None

        with open(file_path, "rb") as f:
            return f.read()

    def file_exists(self, encoded_filename: str) -> bool:
        """
        检查文件是否存在

        Args:
            encoded_filename: 编码后的文件名

        Returns:
            文件是否存在
        """
        return self.get_file_path(encoded_filename) is not None

    def _remove_exec_permission(self, file_path: Path) -> None:
        """
        移除文件的执行权限

        Args:
            file_path: 文件路径
        """
        current_mode = file_path.stat().st_mode
        new_mode = current_mode & ~0o111
        file_path.chmod(new_mode)


# 全局文件服务实例
file_service = FileService()
