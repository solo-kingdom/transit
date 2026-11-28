"""
接口访问统计路由（LANOnly 门禁 + Token 403 禁访）

- GET /stats — 内嵌只读统计面板 HTML
- GET /stats/api/overview — 概览指标与趋势
- GET /stats/api/routes — 归一化路由排行
- GET /stats/api/errors — 最近错误明细
- GET /stats/api/api-keys — READ/WRITE Token 专项聚合
- GET /stats/api/api-keys/{key_id} — 单 Token 或 __invalid__ 下钻
"""

from typing import Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse

from ..config import settings
from ..stats.lan import require_lan_only
from ..stats.page import render_stats_page
from ..stats.query import (
    build_query_params,
    query_api_key_detail,
    query_api_keys,
    query_errors,
    query_overview,
    query_routes,
)

router = APIRouter(dependencies=[Depends(require_lan_only)])


def _common_params(
    range: str = Query("24h", description="时间范围: 1h|24h|7d|30d"),
    from_ts: Optional[str] = Query(None, alias="from", description="起始 ISO 时间"),
    to_ts: Optional[str] = Query(None, alias="to", description="结束 ISO 时间"),
    method: Optional[str] = Query(None, description="HTTP 方法筛选"),
    route: Optional[str] = Query(None, description="归一化路由筛选"),
    status_class: Optional[str] = Query(None, description="状态段筛选: 2xx|3xx|4xx|5xx"),
    auth_type: Optional[str] = Query(None, description="来源筛选"),
    api_key_id: Optional[str] = Query(None, description="Token 哈希 ID 筛选"),
):
    return build_query_params(
        range_str=range,
        from_str=from_ts,
        to_str=to_ts,
        method=method,
        route=route,
        status_class=status_class,
        auth_type=auth_type,
        api_key_id=api_key_id,
    )


@router.get("/stats", response_class=HTMLResponse)
async def stats_page():
    """内嵌只读统计面板"""
    return HTMLResponse(
        render_stats_page(service=settings.app_name, version=settings.app_version),
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.get("/stats/api/overview")
async def stats_overview(params=Depends(_common_params)):
    return query_overview(params)


@router.get("/stats/api/routes")
async def stats_routes(
    sort: str = Query("count", description="排序字段: count|error_rate|p95"),
    limit: int = Query(50, ge=1, le=200, description="返回条数"),
    params=Depends(_common_params),
):
    return query_routes(params, sort_by=sort, limit=limit)


@router.get("/stats/api/errors")
async def stats_errors(
    limit: int = Query(100, ge=1, le=100, description="返回条数"),
    params=Depends(_common_params),
):
    return query_errors(params, limit=limit)


@router.get("/stats/api/api-keys")
async def stats_api_keys(params=Depends(_common_params)):
    return query_api_keys(params)


@router.get("/stats/api/api-keys/{key_id}")
async def stats_api_key_detail(key_id: str, params=Depends(_common_params)):
    return query_api_key_detail(key_id, params)
