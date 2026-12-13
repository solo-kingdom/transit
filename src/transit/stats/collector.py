"""
接口访问统计采集器（stdlib sqlite3 WAL + 异步有界批量队列 + TTL 清理）
"""

import asyncio
from collections import deque
from dataclasses import dataclass
import logging
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Optional

from fastapi import Request

from ..config import settings

logger = logging.getLogger(__name__)

MAX_QUEUE_SIZE = 2048
BATCH_SIZE = 100
FLUSH_INTERVAL_SEC = 1.5
TTL_CLEANUP_INTERVAL_SEC = 3600.0
TTL_DELETE_BATCH_SIZE = 5000
DROP_LOG_INTERVAL_SEC = 30.0

UNMATCHED_ROUTE = "/_unmatched"

_HEALTH_PATHS = frozenset({"/health", "/healthz", "/readyz", "/livez"})
_STATIC_PREFIXES = ("/_next/static/", "/assets/")
_STATIC_SUFFIXES = (".js", ".css", ".png", ".svg", ".ico", ".woff2")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS api_access_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    occurred_at INTEGER NOT NULL,
    method TEXT NOT NULL,
    route_template TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    duration_ms INTEGER NOT NULL,
    auth_type TEXT NOT NULL,
    user_id TEXT,
    api_key_id TEXT,
    api_key_prefix TEXT,
    api_key_name TEXT,
    auth_outcome TEXT NOT NULL,
    client_ip TEXT,
    user_agent TEXT,
    error_code TEXT
);
CREATE INDEX IF NOT EXISTS idx_api_access_logs_occurred_at
    ON api_access_logs (occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_api_access_logs_route_occurred
    ON api_access_logs (route_template, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_api_access_logs_status_occurred
    ON api_access_logs (status_code, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_api_access_logs_key_occurred
    ON api_access_logs (api_key_id, occurred_at DESC);
"""

_INSERT_SQL = """
INSERT INTO api_access_logs (
    occurred_at, method, route_template, status_code, duration_ms,
    auth_type, user_id, api_key_id, api_key_prefix, api_key_name,
    auth_outcome, client_ip, user_agent, error_code
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


@dataclass(slots=True)
class AccessLogEvent:
    occurred_at: int
    method: str
    route_template: str
    status_code: int
    duration_ms: int
    auth_type: str
    user_id: Optional[str]
    api_key_id: Optional[str]
    api_key_prefix: Optional[str]
    api_key_name: Optional[str]
    auth_outcome: str
    client_ip: Optional[str]
    user_agent: Optional[str]
    error_code: Optional[str]

    def as_row(self) -> tuple:
        return (
            self.occurred_at,
            self.method,
            self.route_template,
            self.status_code,
            self.duration_ms,
            self.auth_type,
            self.user_id,
            self.api_key_id,
            self.api_key_prefix,
            self.api_key_name,
            self.auth_outcome,
            self.client_ip,
            self.user_agent,
            self.error_code,
        )


def sanitize_text(value: Optional[str], max_len: int = 200) -> Optional[str]:
    """清洗控制字符并截断长度，空串返回 None"""
    if not value:
        return None
    cleaned = _CONTROL_CHARS_RE.sub(" ", value).strip()
    if not cleaned:
        return None
    return cleaned[:max_len]


def should_skip_path(path: str, status_code: int = 200) -> bool:
    """默认降噪过滤：跳过静态资源、健康探活与正常的统计 API 轮询路径（403 等异常拦截保留记录）"""
    if path in _HEALTH_PATHS:
        return True
    if status_code < 400 and (
        path == "/stats/api" or path.startswith("/stats/api/") or "/api-stats" in path
    ):
        return True
    lower = path.lower()
    if lower.startswith(_STATIC_PREFIXES):
        return True
    if lower.endswith(_STATIC_SUFFIXES):
        return True
    return False


def normalize_route_template(request: Request, status_code: int = 200) -> str:
    """提取 FastAPI 匹配后的路由模板并剥离 query；未匹配路由或方法不匹配(405)折叠为 /_unmatched"""
    route = request.scope.get("route")
    route_path = getattr(route, "path", None) if route is not None else None
    if not isinstance(route_path, str) or not route_path:
        return UNMATCHED_ROUTE
    if status_code == 405:
        methods = getattr(route, "methods", None)
        if methods and request.method.upper() not in methods:
            return UNMATCHED_ROUTE
    return route_path.split("?", 1)[0]


def resolve_auth_outcome(status_code: int) -> str:
    if status_code == 401:
        return "unauthorized_401"
    if status_code == 403:
        return "forbidden_403"
    if status_code == 429:
        return "rate_limited_429"
    if status_code >= 500:
        return "error_5xx"
    return "ok"


def extract_client_ip(request: Request) -> Optional[str]:
    forwarded_for = request.headers.get("x-forwarded-for")
    if forwarded_for:
        raw_ip = forwarded_for.split(",")[0].strip()
    elif request.headers.get("x-real-ip"):
        raw_ip = request.headers.get("x-real-ip", "").strip()
    elif request.client:
        raw_ip = request.client.host
    else:
        raw_ip = ""
    return sanitize_text(raw_ip, max_len=64)


class StatsCollector:
    """有界异步批量统计采集器"""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        max_queue_size: int = MAX_QUEUE_SIZE,
        batch_size: int = BATCH_SIZE,
        flush_interval: float = FLUSH_INTERVAL_SEC,
    ) -> None:
        self._explicit_db_path = db_path
        self.max_queue_size = max_queue_size
        self.batch_size = batch_size
        self.flush_interval = flush_interval

        self._queue: deque[AccessLogEvent] = deque()
        self._queue_lock = threading.Lock()
        self._db_lock = threading.Lock()
        self._initialized_paths: set[str] = set()

        self.dropped_count: int = 0
        self.sync_write: bool = False  # 测试同步直写钩子
        self._last_drop_log_ts: float = 0.0
        self._last_cleanup_ts: float = 0.0

        self._wake_event: Optional[asyncio.Event] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._worker_task: Optional[asyncio.Task] = None
        self._running: bool = False

    @property
    def db_path(self) -> Path:
        if self._explicit_db_path is not None:
            return self._explicit_db_path
        return Path(settings.data_dir) / "stats.db"

    def set_db_path(self, db_path: Optional[Path]) -> None:
        self._explicit_db_path = db_path

    def _connect(self, path: Path) -> sqlite3.Connection:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=5.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def ensure_schema(self) -> Path:
        path = self.db_path
        key = str(path.resolve()) if path.is_absolute() else str(path)
        with self._db_lock:
            if key not in self._initialized_paths or not path.exists():
                conn = self._connect(path)
                try:
                    conn.executescript(_SCHEMA_SQL)
                    conn.commit()
                    self._initialized_paths.add(key)
                finally:
                    conn.close()
        return path

    def get_connection(self) -> sqlite3.Connection:
        path = self.ensure_schema()
        return self._connect(path)

    def enqueue(self, event: AccessLogEvent) -> bool:
        """入队统计事件；队列满时直接丢弃并累加 dropped_count，绝不阻塞"""
        if not settings.api_stats_enabled:
            return False

        if self.sync_write:
            self._write_batch([event])
            return True

        should_wake = False
        with self._queue_lock:
            if len(self._queue) >= self.max_queue_size:
                self.dropped_count += 1
                now = time.monotonic()
                if now - self._last_drop_log_ts >= DROP_LOG_INTERVAL_SEC:
                    self._last_drop_log_ts = now
                    logger.warning(
                        "api_stats queue full (capacity=%d), dropped_count=%d",
                        self.max_queue_size,
                        self.dropped_count,
                    )
                return False
            self._queue.append(event)
            should_wake = len(self._queue) >= self.batch_size

        if should_wake and self._wake_event is not None and self._loop is not None:
            try:
                self._loop.call_soon_threadsafe(self._wake_event.set)
            except RuntimeError:
                pass
        return True

    def _drain_batch(self, limit: Optional[int] = None) -> list[AccessLogEvent]:
        items: list[AccessLogEvent] = []
        with self._queue_lock:
            count = len(self._queue) if limit is None else min(len(self._queue), limit)
            for _ in range(count):
                items.append(self._queue.popleft())
        return items

    def _write_batch(self, events: list[AccessLogEvent]) -> int:
        if not events:
            return 0
        path = self.ensure_schema()
        rows = [ev.as_row() for ev in events]
        with self._db_lock:
            conn = self._connect(path)
            try:
                with conn:
                    conn.executemany(_INSERT_SQL, rows)
                return len(rows)
            finally:
                conn.close()

    def flush(self) -> int:
        """同步刷盘所有待写事件（用于停机和单测确定性断言）"""
        total = 0
        while True:
            batch = self._drain_batch(self.batch_size)
            if not batch:
                break
            total += self._write_batch(batch)
        return total

    def cleanup_expired(
        self,
        retention_days: Optional[int] = None,
        now_ms: Optional[int] = None,
    ) -> int:
        """分批清理超过 TTL 的历史记录（每次 LIMIT 5000）"""
        days = retention_days if retention_days is not None else settings.api_stats_retention_days
        if days <= 0:
            return 0
        current_ms = now_ms if now_ms is not None else int(time.time() * 1000)
        cutoff_ms = current_ms - days * 86400 * 1000
        path = self.ensure_schema()
        deleted_total = 0

        with self._db_lock:
            conn = self._connect(path)
            try:
                while True:
                    with conn:
                        cur = conn.execute(
                            f"""
                            DELETE FROM api_access_logs
                            WHERE id IN (
                                SELECT id FROM api_access_logs
                                WHERE occurred_at < ?
                                LIMIT {TTL_DELETE_BATCH_SIZE}
                            )
                            """,
                            (cutoff_ms,),
                        )
                    deleted = cur.rowcount or 0
                    deleted_total += deleted
                    if deleted < TTL_DELETE_BATCH_SIZE:
                        break
            finally:
                conn.close()
        return deleted_total

    def reset_for_tests(self) -> None:
        """清空内存队列与计数器（仅测试使用）"""
        with self._queue_lock:
            self._queue.clear()
        self.dropped_count = 0
        self._initialized_paths.clear()

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._loop = asyncio.get_running_loop()
        self._wake_event = asyncio.Event()
        self._last_cleanup_ts = time.monotonic()
        self._worker_task = asyncio.create_task(self._worker_loop())

    async def stop(self) -> None:
        self._running = False
        if self._wake_event is not None:
            self._wake_event.set()
        if self._worker_task is not None:
            try:
                await asyncio.wait_for(self._worker_task, timeout=5.0)
            except asyncio.TimeoutError:
                self._worker_task.cancel()
            except asyncio.CancelledError:
                pass
            self._worker_task = None
        await asyncio.to_thread(self.flush)

    async def _worker_loop(self) -> None:
        while self._running:
            if self._wake_event is not None:
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=self.flush_interval)
                except asyncio.TimeoutError:
                    pass
                self._wake_event.clear()
            else:
                await asyncio.sleep(self.flush_interval)

            try:
                await asyncio.to_thread(self.flush)
            except Exception:
                logger.exception("api_stats flush failed")

            now = time.monotonic()
            if now - self._last_cleanup_ts >= TTL_CLEANUP_INTERVAL_SEC:
                self._last_cleanup_ts = now
                try:
                    await asyncio.to_thread(self.cleanup_expired)
                except Exception:
                    logger.exception("api_stats ttl cleanup failed")


stats_collector = StatsCollector()
