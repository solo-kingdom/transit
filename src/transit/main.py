"""
FastAPI 主应用
文件中转服务入口
"""

import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, PlainTextResponse

from .config import settings
from .landing import render_landing_page
from .routers.access import router as access_router
from .routers.files import router as files_router
from .routers.pages import router as pages_router
from .routers.stats import router as stats_router
from .routers.voice import router as voice_router
from .services.expiry_sweeper import expiry_sweeper
from .skill_doc import load_skill_markdown
from .stats.collector import (
    AccessLogEvent,
    extract_client_ip,
    normalize_route_template,
    resolve_auth_outcome,
    sanitize_text,
    should_skip_path,
    stats_collector,
)

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    # 启动时
    print(f"🚀 {settings.app_name} v{settings.app_version} starting...")
    print(f"📁 Data directory: {settings.data_dir.absolute()}")
    print(f"🔌 Service port: {settings.port}")
    await stats_collector.start()
    if settings.expiry_sweep_enabled:
        await expiry_sweeper.start()

    yield

    # 关闭时
    await expiry_sweeper.stop()
    await stats_collector.stop()
    print(f"👋 {settings.app_name} shutting down...")


# 创建 FastAPI 应用实例
app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="A secure file transit service for multi-region network connectivity",
    lifespan=lifespan,
)


# 访问日志中间件
@app.middleware("http")
async def access_log_middleware(request: Request, call_next):
    """
    访问日志中间件
    记录所有请求的重点信息
    """
    # 记录开始时间
    start_time = time.time()

    # 获取客户端 IP
    forwarded_for = request.headers.get("x-forwarded-for")
    if forwarded_for:
        client_ip = forwarded_for.split(",")[0].strip()
    else:
        client_ip = request.client.host if request.client else "unknown"

    # 获取请求信息
    method = request.method
    path = request.url.path

    # 执行请求
    start_mono = time.monotonic()
    response = await call_next(request)

    # 计算处理时间
    process_time = time.time() - start_time
    duration_ms = max(0, int((time.monotonic() - start_mono) * 1000))

    # 获取响应信息
    status_code = response.status_code

    # 异步采集接口访问统计（降噪过滤 + 路由模板归一化 + 脱敏）
    if settings.api_stats_enabled and not should_skip_path(path, status_code):
        auth_meta = getattr(request.state, "api_stats_auth", None) or {}
        err_code = auth_meta.get("error_code") if status_code >= 400 else None
        if status_code >= 400 and not err_code:
            err_code = f"http_{status_code}"
        stats_collector.enqueue(
            AccessLogEvent(
                occurred_at=int(time.time() * 1000),
                method=method.upper(),
                route_template=normalize_route_template(request, status_code),
                status_code=status_code,
                duration_ms=duration_ms,
                auth_type=auth_meta.get("auth_type", "anonymous"),
                user_id=None,
                api_key_id=auth_meta.get("api_key_id"),
                api_key_prefix=auth_meta.get("api_key_prefix"),
                api_key_name=auth_meta.get("api_key_name"),
                auth_outcome=resolve_auth_outcome(status_code),
                client_ip=sanitize_text(client_ip, max_len=64) or extract_client_ip(request),
                user_agent=sanitize_text(request.headers.get("user-agent"), max_len=200),
                error_code=err_code,
            )
        )

    # 构建日志消息
    log_parts = [
        f"client={client_ip}",
        f"method={method}",
        f"path={path}",
        f"status={status_code}",
        f"time={process_time:.3f}s",
    ]

    # 添加文件大小信息（如果有）
    if "content-length" in response.headers:
        content_length = int(response.headers["content-length"])
        if content_length > 0:
            # 格式化文件大小
            if content_length < 1024:
                size_str = f"{content_length}B"
            elif content_length < 1024 * 1024:
                size_str = f"{content_length / 1024:.2f}KB"
            elif content_length < 1024 * 1024 * 1024:
                size_str = f"{content_length / (1024 * 1024):.2f}MB"
            else:
                size_str = f"{content_length / (1024 * 1024 * 1024):.2f}GB"
            log_parts.append(f"size={size_str}")

    # 根据状态码选择日志级别
    if status_code < 400:
        log_level = logging.INFO
    elif status_code < 500:
        log_level = logging.WARNING
    else:
        log_level = logging.ERROR

    # 记录日志
    logger.log(log_level, " | ".join(log_parts))

    # 添加处理时间到响应头
    response.headers["X-Process-Time"] = f"{process_time:.3f}"

    return response


# 配置 CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 生产环境应配置具体域名
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 注册路由
# 顺序敏感：文件路由的下载路径首段是变量，会吃掉 /public、/protect、/f、/v、/pages、/stats
# 这类路径，必须让访问、语音、页面托管与统计路由先注册，否则它们会静默落到文件路由上
app.include_router(stats_router, tags=["stats"])
app.include_router(access_router, tags=["access"])
app.include_router(voice_router, tags=["voice"])
app.include_router(pages_router, tags=["pages"])
app.include_router(files_router, tags=["files"])


@app.get("/", response_class=HTMLResponse)
async def root(lang: str = Query("zh", description="页面语言：zh 或 en")):
    """
    根路径产品说明页（中英文）

    根路径是服务对外门面，渲染为产品说明页而非 JSON；
    机器可读的服务信息仍可从 /health 获取。
    """
    return HTMLResponse(
        render_landing_page(
            lang=lang,
            service=settings.app_name,
            version=settings.app_version,
        ),
        headers={"X-Content-Type-Options": "nosniff"},
    )


@app.get("/health")
async def health():
    """健康检查端点"""
    return {"status": "healthy"}


@app.get("/skill.md", response_class=PlainTextResponse)
@app.get("/skill", response_class=PlainTextResponse)
async def agent_skill():
    """
    Agent Skill 原文（与落地页嵌入、仓库 .agents/skills/transit/SKILL.md 同一文件）
    """
    return PlainTextResponse(
        load_skill_markdown(),
        media_type="text/markdown; charset=utf-8",
        headers={"X-Content-Type-Options": "nosniff"},
    )
