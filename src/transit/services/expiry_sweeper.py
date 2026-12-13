"""
进程内到期自动清盘后台调度器

定期清理超过到期宽限期的磁盘内容文件，并保留元信息文件作为 410 墓碑。
"""

import asyncio
import logging

from ..config import settings
from .file_service import FileService, file_service

logger = logging.getLogger(__name__)


class ExpirySweeper:
    """后台到期清盘调度器（asyncio.Event + asyncio.to_thread）"""

    def __init__(
        self,
        service: FileService = file_service,
        interval_seconds: float | None = None,
        grace_seconds: int | None = None,
    ) -> None:
        self._service = service
        self._explicit_interval = interval_seconds
        self._explicit_grace = grace_seconds
        self._stop_event: asyncio.Event | None = None
        self._worker_task: asyncio.Task | None = None
        self._running: bool = False

    def _effective_interval(self) -> float:
        if self._explicit_interval is not None:
            return max(0.01, float(self._explicit_interval))
        return float(settings.effective_expiry_sweep_interval_seconds)

    def _effective_grace(self) -> int:
        if self._explicit_grace is not None:
            return max(0, int(self._explicit_grace))
        return settings.effective_expiry_grace_seconds

    def run_once(self) -> int:
        """同步执行一次清盘扫描"""
        return self._service.purge_expired_contents(grace_seconds=self._effective_grace())

    async def start(self) -> None:
        """启动后台清盘循环（幂等）"""
        if self._running:
            return
        self._running = True
        self._stop_event = asyncio.Event()
        self._worker_task = asyncio.create_task(self._worker_loop())

    async def stop(self) -> None:
        """优雅停止后台清盘循环"""
        self._running = False
        if self._stop_event is not None:
            self._stop_event.set()
        if self._worker_task is not None:
            try:
                await asyncio.wait_for(self._worker_task, timeout=5.0)
            except asyncio.TimeoutError:
                self._worker_task.cancel()
            except asyncio.CancelledError:
                pass
            self._worker_task = None
        self._stop_event = None

    async def _worker_loop(self) -> None:
        while self._running:
            try:
                await asyncio.to_thread(self.run_once)
            except Exception:
                logger.exception("expiry sweeper run failed")

            if not self._running:
                break

            if self._stop_event is not None:
                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(),
                        timeout=self._effective_interval(),
                    )
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(self._effective_interval())


expiry_sweeper = ExpirySweeper()
