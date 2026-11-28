"""
接口访问统计只读查询服务

实现 5 个标准端点的数据聚合、精确延迟分位计算与 Token 专项下钻。
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
import time
from typing import Any, Optional

from ..auth import token_hash8
from ..config import settings
from .collector import StatsCollector, stats_collector

INVALID_KEY_DRILLDOWN_ID = "__invalid__"

_RANGE_MS = {
    "1h": 3600 * 1000,
    "24h": 24 * 3600 * 1000,
    "7d": 7 * 24 * 3600 * 1000,
    "30d": 30 * 24 * 3600 * 1000,
}

_STATUS_RANGES = {
    "2xx": (200, 299),
    "3xx": (300, 399),
    "4xx": (400, 499),
    "5xx": (500, 599),
}


@dataclass(slots=True)
class StatsQueryParams:
    range_key: str = "24h"
    from_ms: int = 0
    to_ms: int = 0
    bucket_ms: int = 3600 * 1000
    method: Optional[str] = None
    route: Optional[str] = None
    status_class: Optional[str] = None
    auth_type: Optional[str] = None
    api_key_id: Optional[str] = None


def _parse_iso_to_ms(raw: str) -> int:
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def ms_to_iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def build_query_params(
    range_str: str = "24h",
    from_str: Optional[str] = None,
    to_str: Optional[str] = None,
    method: Optional[str] = None,
    route: Optional[str] = None,
    status_class: Optional[str] = None,
    auth_type: Optional[str] = None,
    api_key_id: Optional[str] = None,
) -> StatsQueryParams:
    now_ms = int(time.time() * 1000)
    range_key = range_str if range_str in _RANGE_MS else "24h"

    to_ms = _parse_iso_to_ms(to_str) if to_str else now_ms
    if from_str:
        from_ms = _parse_iso_to_ms(from_str)
    else:
        from_ms = to_ms - _RANGE_MS[range_key]

    if from_ms > to_ms:
        from_ms = to_ms - _RANGE_MS[range_key]

    span_ms = max(1, to_ms - from_ms)
    if span_ms <= 2 * 3600 * 1000:
        bucket_ms = 60 * 1000
    elif span_ms <= 48 * 3600 * 1000:
        bucket_ms = 3600 * 1000
    else:
        bucket_ms = 24 * 3600 * 1000

    return StatsQueryParams(
        range_key=range_key,
        from_ms=from_ms,
        to_ms=to_ms,
        bucket_ms=bucket_ms,
        method=method.strip().upper() if method and method.strip() else None,
        route=route.strip() if route and route.strip() else None,
        status_class=(
            status_class.strip().lower()
            if status_class and status_class.strip().lower() in _STATUS_RANGES
            else None
        ),
        auth_type=auth_type.strip() if auth_type and auth_type.strip() else None,
        api_key_id=api_key_id.strip() if api_key_id and api_key_id.strip() else None,
    )


def exact_percentile(sorted_values: list[int], pct: float) -> float:
    """基于已排序样本计算精确百分位数（线性插值）"""
    n = len(sorted_values)
    if n == 0:
        return 0.0
    if n == 1:
        return float(sorted_values[0])
    idx = (n - 1) * (pct / 100.0)
    lo = int(idx)
    hi = min(lo + 1, n - 1)
    frac = idx - lo
    val = sorted_values[lo] + frac * (sorted_values[hi] - sorted_values[lo])
    return round(val, 2)


def _build_where(
    params: StatsQueryParams,
    extra_clauses: Optional[list[str]] = None,
    extra_args: Optional[list[Any]] = None,
) -> tuple[str, list[Any]]:
    clauses = ["occurred_at >= ?", "occurred_at <= ?"]
    args: list[Any] = [params.from_ms, params.to_ms]

    if params.method:
        clauses.append("method = ?")
        args.append(params.method)
    if params.route:
        clauses.append("route_template = ?")
        args.append(params.route)
    if params.status_class and params.status_class in _STATUS_RANGES:
        lo, hi = _STATUS_RANGES[params.status_class]
        clauses.append("status_code BETWEEN ? AND ?")
        args.extend([lo, hi])
    if params.auth_type:
        clauses.append("auth_type = ?")
        args.append(params.auth_type)
    if params.api_key_id:
        if params.api_key_id == INVALID_KEY_DRILLDOWN_ID:
            clauses.append("auth_type = 'invalid_key'")
        else:
            clauses.append("api_key_id = ?")
            args.append(params.api_key_id)

    if extra_clauses:
        clauses.extend(extra_clauses)
    if extra_args:
        args.extend(extra_args)

    return " AND ".join(clauses), args


def _active_token_hashes() -> dict[str, tuple[str, str]]:
    """返回当前生效的 READ/WRITE token 哈希映射：{hash8: (prefix, name)}"""
    result: dict[str, tuple[str, str]] = {}
    for tok in settings.read_token_list:
        h = token_hash8(tok)
        result[h] = (f"tok_{h}", f"read-token#{h}")
    for tok in settings.write_token_list:
        h = token_hash8(tok)
        result[h] = (f"tok_{h}", f"write-token#{h}")
    return result


def _row_to_error_item(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "occurred_at": ms_to_iso(row["occurred_at"]),
        "method": row["method"],
        "route_template": row["route_template"],
        "status_code": row["status_code"],
        "duration_ms": row["duration_ms"],
        "auth_type": row["auth_type"],
        "api_key_id": row["api_key_id"],
        "api_key_prefix": row["api_key_prefix"],
        "api_key_name": row["api_key_name"],
        "auth_outcome": row["auth_outcome"],
        "client_ip": row["client_ip"],
        "user_agent": row["user_agent"],
        "error_code": row["error_code"],
    }


def _build_series(rows: list[Any], bucket_ms: int) -> list[dict[str, Any]]:
    buckets: dict[int, list[Any]] = defaultdict(list)
    for row in rows:
        b = (row["occurred_at"] // bucket_ms) * bucket_ms
        buckets[b].append(row)

    series: list[dict[str, Any]] = []
    for b in sorted(buckets.keys()):
        items = buckets[b]
        durations = sorted(r["duration_ms"] for r in items)
        err_4xx = sum(1 for r in items if 400 <= r["status_code"] < 500)
        err_5xx = sum(1 for r in items if r["status_code"] >= 500)
        series.append(
            {
                "bucket": ms_to_iso(b),
                "total": len(items),
                "error_4xx": err_4xx,
                "error_5xx": err_5xx,
                "p95_ms": exact_percentile(durations, 95.0),
            }
        )
    return series


def _aggregate_routes(
    rows: list[Any],
    sort_by: str = "count",
    limit: int = 50,
) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for row in rows:
        grouped[(row["method"], row["route_template"])].append(row)

    items: list[dict[str, Any]] = []
    for (method, route_tpl), group in grouped.items():
        count = len(group)
        err_4xx = sum(1 for r in group if 400 <= r["status_code"] < 500)
        err_5xx = sum(1 for r in group if r["status_code"] >= 500)
        err_rate = round((err_4xx + err_5xx) / count, 4) if count else 0.0
        durations = sorted(r["duration_ms"] for r in group)
        avg_ms = round(sum(durations) / count, 2) if count else 0.0
        items.append(
            {
                "method": method,
                "route_template": route_tpl,
                "count": count,
                "error_4xx": err_4xx,
                "error_5xx": err_5xx,
                "error_rate": err_rate,
                "avg_ms": avg_ms,
                "p95_ms": exact_percentile(durations, 95.0),
                "p99_ms": exact_percentile(durations, 99.0),
            }
        )

    if sort_by == "error_rate":
        items.sort(key=lambda x: (x["error_rate"], x["count"]), reverse=True)
    elif sort_by == "p95":
        items.sort(key=lambda x: (x["p95_ms"], x["count"]), reverse=True)
    else:
        items.sort(key=lambda x: x["count"], reverse=True)

    return items[:limit]


def query_overview(
    params: StatsQueryParams,
    collector: StatsCollector = stats_collector,
) -> dict[str, Any]:
    where_sql, args = _build_where(params)
    conn = collector.get_connection()
    try:
        rows = conn.execute(
            f"""
            SELECT occurred_at, method, route_template, status_code, duration_ms, auth_type
            FROM api_access_logs
            WHERE {where_sql}
            ORDER BY occurred_at ASC
            """,
            args,
        ).fetchall()
    finally:
        conn.close()

    total = len(rows)
    span_sec = max(1.0, (params.to_ms - params.from_ms) / 1000.0)
    ok_count = sum(1 for r in rows if r["status_code"] < 400)
    err_4xx = sum(1 for r in rows if 400 <= r["status_code"] < 500)
    err_5xx = sum(1 for r in rows if r["status_code"] >= 500)
    durations = sorted(r["duration_ms"] for r in rows)
    active_routes = len({(r["method"], r["route_template"]) for r in rows})

    status_counts = {"2xx": 0, "3xx": 0, "4xx": 0, "5xx": 0}
    auth_counts: dict[str, int] = defaultdict(int)
    for r in rows:
        sc = r["status_code"]
        if 200 <= sc < 300:
            status_counts["2xx"] += 1
        elif 300 <= sc < 400:
            status_counts["3xx"] += 1
        elif 400 <= sc < 500:
            status_counts["4xx"] += 1
        elif sc >= 500:
            status_counts["5xx"] += 1
        auth_counts[r["auth_type"]] += 1

    return {
        "capabilities": {
            "has_api_keys": True,
            "scope": "global",
        },
        "summary": {
            "total_requests": total,
            "rps": round(total / span_sec, 4),
            "success_rate": round(ok_count / total, 4) if total else 0.0,
            "error_4xx_rate": round(err_4xx / total, 4) if total else 0.0,
            "error_5xx_rate": round(err_5xx / total, 4) if total else 0.0,
            "avg_duration_ms": round(sum(durations) / total, 2) if total else 0.0,
            "p50_ms": exact_percentile(durations, 50.0),
            "p95_ms": exact_percentile(durations, 95.0),
            "p99_ms": exact_percentile(durations, 99.0),
            "active_routes": active_routes,
        },
        "series": _build_series(rows, params.bucket_ms),
        "status_distribution": [
            {"status_class": cls, "count": status_counts[cls]}
            for cls in ("2xx", "3xx", "4xx", "5xx")
        ],
        "auth_sources": [
            {"auth_type": k, "count": v}
            for k, v in sorted(auth_counts.items(), key=lambda kv: kv[1], reverse=True)
        ],
    }


def query_routes(
    params: StatsQueryParams,
    sort_by: str = "count",
    limit: int = 50,
    collector: StatsCollector = stats_collector,
) -> dict[str, Any]:
    clamped_limit = max(1, min(limit, 200))
    where_sql, args = _build_where(params)
    conn = collector.get_connection()
    try:
        rows = conn.execute(
            f"""
            SELECT method, route_template, status_code, duration_ms
            FROM api_access_logs
            WHERE {where_sql}
            """,
            args,
        ).fetchall()
    finally:
        conn.close()

    return {
        "items": _aggregate_routes(rows, sort_by=sort_by, limit=clamped_limit),
    }


def query_errors(
    params: StatsQueryParams,
    limit: int = 100,
    collector: StatsCollector = stats_collector,
) -> dict[str, Any]:
    clamped_limit = max(1, min(limit, 100))
    where_sql, args = _build_where(params, extra_clauses=["status_code >= 400"])
    conn = collector.get_connection()
    try:
        rows = conn.execute(
            f"""
            SELECT id, occurred_at, method, route_template, status_code, duration_ms,
                   auth_type, api_key_id, api_key_prefix, api_key_name,
                   auth_outcome, client_ip, user_agent, error_code
            FROM api_access_logs
            WHERE {where_sql}
            ORDER BY occurred_at DESC, id DESC
            LIMIT ?
            """,
            [*args, clamped_limit],
        ).fetchall()
    finally:
        conn.close()

    return {"items": [_row_to_error_item(r) for r in rows]}


def query_api_keys(
    params: StatsQueryParams,
    collector: StatsCollector = stats_collector,
) -> dict[str, Any]:
    where_sql, args = _build_where(params)
    conn = collector.get_connection()
    try:
        rows = conn.execute(
            f"""
            SELECT occurred_at, status_code, duration_ms, auth_type,
                   api_key_id, api_key_prefix, api_key_name
            FROM api_access_logs
            WHERE {where_sql}
            """,
            args,
        ).fetchall()
    finally:
        conn.close()

    active_map = _active_token_hashes()
    key_rows = [r for r in rows if r["api_key_id"]]
    total_key_requests = len(key_rows)
    unauthorized_401 = sum(
        1 for r in rows if r["status_code"] == 401 or r["auth_type"] == "invalid_key"
    )
    forbidden_403 = sum(1 for r in rows if r["status_code"] == 403)

    grouped: dict[str, list[Any]] = defaultdict(list)
    for r in key_rows:
        grouped[r["api_key_id"]].append(r)

    items: list[dict[str, Any]] = []
    for key_id, group in grouped.items():
        count = len(group)
        durations = sorted(r["duration_ms"] for r in group)
        err_4xx = sum(1 for r in group if 400 <= r["status_code"] < 500)
        err_5xx = sum(1 for r in group if r["status_code"] >= 500)
        last_ms = max(r["occurred_at"] for r in group)
        latest = max(group, key=lambda r: r["occurred_at"])
        is_active = key_id in active_map
        prefix = latest["api_key_prefix"] or (active_map[key_id][0] if is_active else f"tok_{key_id}")
        name = latest["api_key_name"] or (active_map[key_id][1] if is_active else f"token#{key_id}")
        items.append(
            {
                "api_key_id": key_id,
                "api_key_prefix": prefix,
                "api_key_name": name,
                "user_id": None,
                "status": "active" if is_active else "revoked",
                "count": count,
                "share": round(count / total_key_requests, 4) if total_key_requests else 0.0,
                "error_4xx": err_4xx,
                "error_5xx": err_5xx,
                "p95_ms": exact_percentile(durations, 95.0),
                "last_seen_at": ms_to_iso(last_ms),
            }
        )

    items.sort(key=lambda x: x["count"], reverse=True)
    active_key_count = sum(1 for item in items if item["status"] == "active")

    return {
        "summary": {
            "total_key_requests": total_key_requests,
            "active_key_count": active_key_count,
            "unauthorized_401_count": unauthorized_401,
            "forbidden_403_count": forbidden_403,
        },
        "items": items,
    }


def query_api_key_detail(
    key_id: str,
    params: StatsQueryParams,
    collector: StatsCollector = stats_collector,
) -> dict[str, Any]:
    is_invalid = key_id == INVALID_KEY_DRILLDOWN_ID
    extra_clause = "auth_type = 'invalid_key'" if is_invalid else "api_key_id = ?"
    extra_args: list[Any] = [] if is_invalid else [key_id]

    where_sql, args = _build_where(
        params,
        extra_clauses=[extra_clause],
        extra_args=extra_args,
    )
    conn = collector.get_connection()
    try:
        rows = conn.execute(
            f"""
            SELECT id, occurred_at, method, route_template, status_code, duration_ms,
                   auth_type, api_key_id, api_key_prefix, api_key_name,
                   auth_outcome, client_ip, user_agent, error_code
            FROM api_access_logs
            WHERE {where_sql}
            ORDER BY occurred_at ASC
            """,
            args,
        ).fetchall()
    finally:
        conn.close()

    count = len(rows)
    durations = sorted(r["duration_ms"] for r in rows)
    err_4xx = sum(1 for r in rows if 400 <= r["status_code"] < 500)
    err_5xx = sum(1 for r in rows if r["status_code"] >= 500)
    last_seen = ms_to_iso(max(r["occurred_at"] for r in rows)) if rows else None

    if is_invalid:
        key_info = {
            "api_key_id": INVALID_KEY_DRILLDOWN_ID,
            "api_key_prefix": "invalid",
            "api_key_name": "Invalid / Unrecognized Tokens",
            "user_id": None,
            "status": "invalid",
            "count": count,
            "share": 1.0 if count else 0.0,
            "error_4xx": err_4xx,
            "error_5xx": err_5xx,
            "p95_ms": exact_percentile(durations, 95.0),
            "last_seen_at": last_seen,
        }
    else:
        active_map = _active_token_hashes()
        is_active = key_id in active_map
        latest = rows[-1] if rows else None
        prefix = (
            (latest["api_key_prefix"] if latest else None)
            or (active_map[key_id][0] if is_active else f"tok_{key_id}")
        )
        name = (
            (latest["api_key_name"] if latest else None)
            or (active_map[key_id][1] if is_active else f"token#{key_id}")
        )
        key_info = {
            "api_key_id": key_id,
            "api_key_prefix": prefix,
            "api_key_name": name,
            "user_id": None,
            "status": "active" if is_active else "revoked",
            "count": count,
            "share": 1.0 if count else 0.0,
            "error_4xx": err_4xx,
            "error_5xx": err_5xx,
            "p95_ms": exact_percentile(durations, 95.0),
            "last_seen_at": last_seen,
        }

    error_rows = [r for r in rows if r["status_code"] >= 400]
    recent_errors = [_row_to_error_item(r) for r in reversed(error_rows[-50:])]

    return {
        "key": key_info,
        "series": _build_series(rows, params.bucket_ms),
        "top_routes": _aggregate_routes(rows, sort_by="count", limit=20),
        "error_routes": _aggregate_routes(error_rows, sort_by="count", limit=20),
        "recent_errors": recent_errors,
    }
