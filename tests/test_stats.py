"""
接口访问统计、LANOnly 门禁、Token 归因与脱敏测试
"""

import hashlib
import json
import time

from fastapi.testclient import TestClient
import pytest

from transit.config import settings
from transit.main import app
from transit.stats.collector import AccessLogEvent, StatsCollector, stats_collector


@pytest.fixture()
def isolated_stats(tmp_path, monkeypatch):
    """每个测试隔离独立 SQLite stats.db，并开启同步直写钩子"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "api_stats_enabled", True)
    monkeypatch.setattr(settings, "api_stats_retention_days", 30)
    monkeypatch.setattr(settings, "api_stats_lan_cidrs", "")
    monkeypatch.setattr(settings, "api_stats_lan_hosts", "")
    stats_collector.set_db_path(tmp_path / "stats.db")
    stats_collector.reset_for_tests()
    prev_sync = stats_collector.sync_write
    stats_collector.sync_write = True
    try:
        yield stats_collector
    finally:
        stats_collector.sync_write = prev_sync
        stats_collector.set_db_path(None)
        stats_collector.reset_for_tests()


def _lan_client() -> TestClient:
    return TestClient(app, client=("127.0.0.1", 50000))


def _hash8(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:8]


# ---------------------------------------------------------------- 队列与 WAL 存储


def test_bounded_queue_drop_and_wal_mode(tmp_path):
    """队列容量上限 2048：满队直接丢弃并累加 dropped_count，不阻塞；WAL 模式写入"""
    collector = StatsCollector(db_path=tmp_path / "queue.db", max_queue_size=2048)
    now_ms = int(time.time() * 1000)

    for i in range(2048):
        ok = collector.enqueue(
            AccessLogEvent(
                occurred_at=now_ms + i,
                method="GET",
                route_template="/pages/",
                status_code=200,
                duration_ms=5,
                auth_type="anonymous",
                user_id=None,
                api_key_id=None,
                api_key_prefix=None,
                api_key_name=None,
                auth_outcome="ok",
                client_ip="127.0.0.1",
                user_agent="pytest",
                error_code=None,
            )
        )
        assert ok is True

    # 第 2049 条必须被丢弃且不阻塞
    dropped = collector.enqueue(
        AccessLogEvent(
            occurred_at=now_ms + 9999,
            method="GET",
            route_template="/pages/",
            status_code=200,
            duration_ms=5,
            auth_type="anonymous",
            user_id=None,
            api_key_id=None,
            api_key_prefix=None,
            api_key_name=None,
            auth_outcome="ok",
            client_ip="127.0.0.1",
            user_agent="pytest",
            error_code=None,
        )
    )
    assert dropped is False
    assert collector.dropped_count == 1

    flushed = collector.flush()
    assert flushed == 2048

    conn = collector.get_connection()
    try:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        count = conn.execute("SELECT COUNT(*) FROM api_access_logs").fetchone()[0]
        assert str(mode).lower() == "wal"
        assert count == 2048
    finally:
        conn.close()


def test_api_stats_disabled_switch(isolated_stats, monkeypatch):
    """API_STATS_ENABLED=false 时不采集任何访问记录"""
    monkeypatch.setattr(settings, "api_stats_enabled", False)
    client = _lan_client()
    res = client.get("/pages/")
    assert res.status_code == 200

    conn = isolated_stats.get_connection()
    try:
        count = conn.execute("SELECT COUNT(*) FROM api_access_logs").fetchone()[0]
        assert count == 0
    finally:
        conn.close()


# ---------------------------------------------------------------- 路由归一化与降噪


def test_route_normalization_unmatched_and_noise_filtering(isolated_stats):
    """参数路由归一化、未匹配 404 折叠为 /_unmatched、健康探活/静态资源/统计轮询降噪"""
    client = _lan_client()

    # 1. 降噪路径：应被跳过
    assert client.get("/health").status_code == 200
    assert client.get("/assets/app.js").status_code == 404
    assert client.get("/favicon.ico").status_code in (404, 405)
    assert client.get("/stats/api/overview", headers={"host": "localhost"}).status_code == 200

    # 2. 参数化路由：应记录模板而非实际文件名
    res_meta = client.get("/some-encoded-id/report.txt/meta")
    assert res_meta.status_code == 404

    # 3. 未匹配路由（无匹配 route 时折叠为 /_unmatched，避免扫描器造成基数爆炸）
    res_unmatched = client.get("/unmatched/a/b/c/d")
    assert res_unmatched.status_code in (404, 405)

    conn = isolated_stats.get_connection()
    try:
        rows = conn.execute(
            "SELECT method, route_template, status_code FROM api_access_logs ORDER BY id ASC"
        ).fetchall()
        recorded = [(r["method"], r["route_template"], r["status_code"]) for r in rows]
        assert ("GET", "/{encoded_filename}/{original_filename}/meta", 404) in recorded
        assert ("GET", "/_unmatched", res_unmatched.status_code) in recorded
        # 确保降噪路径均未入库
        for _, tpl, _ in recorded:
            assert tpl != "/health"
            assert "/stats/api" not in tpl
            assert not tpl.endswith(".js")
            assert not tpl.endswith(".ico")
    finally:
        conn.close()


# ---------------------------------------------------------------- LANOnly 与 Token 403


@pytest.mark.parametrize(
    "remote_ip,host,headers,expected",
    [
        ("127.0.0.1", "localhost:8000", {}, 200),
        ("::1", "transit.lan", {}, 200),
        ("::ffff:127.0.0.1", "transit.local", {}, 200),
        ("192.168.6.12", "transit-server:8000", {}, 200),
        ("100.64.1.5", "192.168.6.12:8000", {}, 200),
        (
            "172.17.0.2",
            "transit.lan",
            {"X-Real-IP": "192.168.6.50", "X-Forwarded-For": "192.168.6.50, 172.17.0.1"},
            200,
        ),
        ("203.0.113.10", "transit.lan", {}, 403),
        ("172.17.0.2", "transit.lan", {"X-Forwarded-For": "203.0.113.10"}, 403),
        ("172.17.0.2", "transit.lan", {"X-Forwarded-For": "192.168.1.1, 8.8.8.8"}, 403),
        ("127.0.0.1", "transit.lan", {"X-Forwarded-For": "not-an-ip"}, 403),
        ("127.0.0.1", "transit.lan", {"X-Real-IP": "1.1.1.1"}, 403),
        ("192.168.6.10", "transit.wii.pub", {}, 403),
        ("172.17.0.2", "transit-server:8000", {"X-Forwarded-Host": "transit.wii.pub"}, 403),
    ],
)
def test_lan_only_gate(isolated_stats, remote_ip, host, headers, expected):
    """LANOnly 双重 fail-closed 门禁覆盖 IP 链路与 Host 校验"""
    client = TestClient(app, client=(remote_ip, 54321))
    req_headers = {"host": host, **headers}
    for path in ("/stats", "/stats/api/overview", "/stats/api/routes", "/stats/api/errors", "/stats/api/api-keys"):
        res = client.get(path, headers=req_headers)
        assert res.status_code == expected, f"path={path} remote={remote_ip} host={host} headers={headers}"


def test_lan_only_invalid_custom_cidr_fail_closed(isolated_stats, monkeypatch):
    """自定义 CIDR 配置非法时 fail-closed 返回 403"""
    monkeypatch.setattr(settings, "api_stats_lan_cidrs", "invalid-cidr-string")
    client = _lan_client()
    res = client.get("/stats/api/overview", headers={"host": "localhost"})
    assert res.status_code == 403


def test_tokens_cannot_access_stats_endpoints(isolated_stats, monkeypatch):
    """携带 READ_TOKENS / WRITE_TOKENS 访问 /stats* 一律返回 403"""
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "read_tokens", "secret-read-token-123")
    monkeypatch.setattr(settings, "write_tokens", "secret-write-token-456")

    client = _lan_client()
    for path in ("/stats", "/stats/api/overview", "/stats/api/api-keys", "/stats/api/api-keys/__invalid__"):
        r1 = client.get(path, headers={"host": "localhost", "Authorization": "Bearer secret-read-token-123"})
        r2 = client.get(path, headers={"host": "localhost", "X-Auth-Token": "secret-write-token-456"})
        r3 = client.get(f"{path}?token=secret-read-token-123", headers={"host": "localhost"})
        assert r1.status_code == 403
        assert r2.status_code == 403
        assert r3.status_code == 403


# ---------------------------------------------------------------- Token 归因、401/403、脱敏与 5 端点


def test_token_attribution_redaction_and_five_endpoints(isolated_stats, monkeypatch):
    """READ/WRITE Token 哈希归因、401 invalid_key、403 统计、零明文泄漏与 5 端点查询"""
    read_secret = "super-secret-read-xyz"
    write_secret = "super-secret-write-abc"
    bad_secret = "wrong-attacker-token-999"

    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "read_tokens", read_secret)
    monkeypatch.setattr(settings, "write_tokens", write_secret)

    client = _lan_client()

    # 1. 合法写 Token 上传文件
    up = client.post(
        "/",
        files={"file": ("hello.txt", b"hello stats", "text/plain")},
        headers={"Authorization": f"Bearer {write_secret}"},
    )
    assert up.status_code == 200

    # 2. 合法读 Token 查询元信息（via query token，测试 query 参数不泄漏）
    download_url = up.json()["download_url"]
    tok = download_url.split("/protect/", 1)[1].split("/", 1)[0]
    from transit.services.file_service import file_service

    encoded = file_service.find_by_token(tok)
    meta_res = client.get(f"/{encoded}/hello.txt/meta?token={read_secret}")
    assert meta_res.status_code == 200

    # 3. 无效 Token 触发 401
    bad_res = client.post(
        "/",
        files={"file": ("bad.txt", b"x", "text/plain")},
        headers={"X-Auth-Token": bad_secret},
    )
    assert bad_res.status_code == 401

    # 4. 携带 Token 访问 /stats 触发 403
    forbid_res = client.get(
        "/stats/api/overview",
        headers={"host": "localhost", "Authorization": f"Bearer {read_secret}"},
    )
    assert forbid_res.status_code == 403

    # 验证数据库与 API 响应中绝无明文 Token
    conn = isolated_stats.get_connection()
    try:
        raw_dump = json.dumps([dict(r) for r in conn.execute("SELECT * FROM api_access_logs").fetchall()])
        for secret in (read_secret, write_secret, bad_secret):
            assert secret not in raw_dump
    finally:
        conn.close()

    # 验证 5 个查询端点
    ov = client.get("/stats/api/overview", headers={"host": "localhost"})
    assert ov.status_code == 200
    ov_data = ov.json()
    assert ov_data["capabilities"] == {"has_api_keys": True, "scope": "global"}
    assert ov_data["summary"]["total_requests"] >= 4
    assert any(s["auth_type"] == "api_key" for s in ov_data["auth_sources"])
    assert any(s["auth_type"] == "invalid_key" for s in ov_data["auth_sources"])

    rt = client.get("/stats/api/routes?sort=count&limit=10", headers={"host": "localhost"})
    assert rt.status_code == 200
    assert len(rt.json()["items"]) >= 2

    er = client.get("/stats/api/errors?limit=50", headers={"host": "localhost"})
    assert er.status_code == 200
    err_items = er.json()["items"]
    assert any(e["status_code"] == 401 for e in err_items)
    assert any(e["status_code"] == 403 for e in err_items)
    er_dump = json.dumps(err_items)
    for secret in (read_secret, write_secret, bad_secret):
        assert secret not in er_dump

    keys_res = client.get("/stats/api/api-keys", headers={"host": "localhost"})
    assert keys_res.status_code == 200
    keys_data = keys_res.json()
    assert keys_data["summary"]["total_key_requests"] == 2
    assert keys_data["summary"]["active_key_count"] == 2
    assert keys_data["summary"]["unauthorized_401_count"] >= 1
    assert keys_data["summary"]["forbidden_403_count"] >= 1

    write_h8 = _hash8(write_secret)
    read_h8 = _hash8(read_secret)
    by_id = {item["api_key_id"]: item for item in keys_data["items"]}
    assert by_id[write_h8]["api_key_prefix"] == f"tok_{write_h8}"
    assert by_id[write_h8]["api_key_name"] == f"write-token#{write_h8}"
    assert by_id[write_h8]["status"] == "active"
    assert by_id[read_h8]["api_key_prefix"] == f"tok_{read_h8}"
    assert by_id[read_h8]["api_key_name"] == f"read-token#{read_h8}"

    # 单 Key 下钻
    detail = client.get(f"/stats/api/api-keys/{write_h8}", headers={"host": "localhost"})
    assert detail.status_code == 200
    assert detail.json()["key"]["api_key_id"] == write_h8
    assert detail.json()["key"]["count"] == 1

    # __invalid__ 401 下钻
    inv = client.get("/stats/api/api-keys/__invalid__", headers={"host": "localhost"})
    assert inv.status_code == 200
    inv_data = inv.json()
    assert inv_data["key"]["api_key_id"] == "__invalid__"
    assert inv_data["key"]["status"] == "invalid"
    assert inv_data["key"]["count"] == 1
    assert inv_data["recent_errors"][0]["status_code"] == 401


# ---------------------------------------------------------------- 精确延迟分位 & 筛选


def test_exact_percentiles_and_filters(isolated_stats):
    """验证精确 P50/P95/P99 计算及通用筛选参数"""
    now_ms = int(time.time() * 1000)
    for dur in (10, 20, 30, 40, 100):
        isolated_stats.enqueue(
            AccessLogEvent(
                occurred_at=now_ms,
                method="GET",
                route_template="/pages/",
                status_code=200,
                duration_ms=dur,
                auth_type="anonymous",
                user_id=None,
                api_key_id=None,
                api_key_prefix=None,
                api_key_name=None,
                auth_outcome="ok",
                client_ip="127.0.0.1",
                user_agent="pytest",
                error_code=None,
            )
        )
    isolated_stats.enqueue(
        AccessLogEvent(
            occurred_at=now_ms,
            method="POST",
            route_template="/pages/publish",
            status_code=500,
            duration_ms=250,
            auth_type="api_key",
            user_id=None,
            api_key_id="abcd1234",
            api_key_prefix="tok_abcd1234",
            api_key_name="write-token#abcd1234",
            auth_outcome="error_5xx",
            client_ip="127.0.0.1",
            user_agent="pytest",
            error_code="http_500",
        )
    )

    client = _lan_client()
    ov = client.get("/stats/api/overview?method=GET&status_class=2xx", headers={"host": "localhost"})
    assert ov.status_code == 200
    s = ov.json()["summary"]
    assert s["total_requests"] == 5
    assert s["p50_ms"] == 30.0
    assert s["p95_ms"] == 88.0
    assert s["p99_ms"] == 97.6


# ---------------------------------------------------------------- 30 天 TTL 清理


def test_ttl_cleanup_30_days(isolated_stats):
    """验证 30 天 TTL 自动分批清理过期行，保留有效期内数据"""
    now_ms = int(time.time() * 1000)
    old_ms = now_ms - 31 * 86400 * 1000
    recent_ms = now_ms - 1 * 86400 * 1000

    for ts in (old_ms, old_ms + 1000, recent_ms):
        isolated_stats.enqueue(
            AccessLogEvent(
                occurred_at=ts,
                method="GET",
                route_template="/pages/",
                status_code=200,
                duration_ms=10,
                auth_type="anonymous",
                user_id=None,
                api_key_id=None,
                api_key_prefix=None,
                api_key_name=None,
                auth_outcome="ok",
                client_ip="127.0.0.1",
                user_agent="pytest",
                error_code=None,
            )
        )

    deleted = isolated_stats.cleanup_expired(retention_days=30, now_ms=now_ms)
    assert deleted == 2

    conn = isolated_stats.get_connection()
    try:
        remaining = conn.execute("SELECT occurred_at FROM api_access_logs").fetchall()
        assert len(remaining) == 1
        assert remaining[0]["occurred_at"] == recent_ms
    finally:
        conn.close()


# ---------------------------------------------------------------- 内嵌 HTML 页面


def test_embedded_stats_html_page(isolated_stats):
    """GET /stats 返回零构建只读 HTML，包含双 Tab 与下钻 UI 且无外部 CDN"""
    client = _lan_client()
    res = client.get("/stats", headers={"host": "localhost"})
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/html")
    assert res.headers.get("x-content-type-options") == "nosniff"
    assert res.headers.get("cache-control") == "no-store"
    body = res.text
    assert "概览" in body
    assert "Token 专项" in body
    assert "__invalid__" in body
    assert "/stats/api/overview" in body
    assert "cdn." not in body.lower()
