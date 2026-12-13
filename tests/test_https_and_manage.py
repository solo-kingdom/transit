"""
HTTPS 分享链接自适应与 scripts/manage.py 工具测试套件
"""

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from transit.config import settings
from transit.main import app
from transit.routers.files import get_download_base_url
from transit.services.file_service import file_service
from transit.services.pages_service import pages_service
from transit.stats.collector import stats_collector

REPO_ROOT = Path(__file__).resolve().parents[1]
MANAGE_SCRIPT = REPO_ROOT / "scripts" / "manage.py"
SAMPLE_AUDIO = b"ID3\x04\x00\x00\x00\x00\x00\x0fVOICE-HTTPS-TEST-0123456789"


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch):
    """隔离数据目录、pages 目录、索引与配置"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(file_service, "data_dir", tmp_path)
    monkeypatch.setattr(file_service, "_token_index", None)
    monkeypatch.setattr(settings, "auth_enabled", False)
    monkeypatch.setattr(settings, "read_tokens", "")
    monkeypatch.setattr(settings, "write_tokens", "")
    monkeypatch.setattr(settings, "download_host", "")

    pages_root = tmp_path / "pages"
    monkeypatch.setattr(pages_service, "root", pages_root)
    monkeypatch.setattr(pages_service, "registry_path", pages_root / "registry.json")
    monkeypatch.setattr(pages_service, "assets_root", pages_root / "assets")

    stats_collector.set_db_path(tmp_path / "stats.db")
    stats_collector.reset_for_tests()
    prev_sync = stats_collector.sync_write
    stats_collector.sync_write = True
    try:
        yield tmp_path
    finally:
        stats_collector.sync_write = prev_sync
        stats_collector.set_db_path(None)
        stats_collector.reset_for_tests()


def _make_request(
    *,
    scheme: str = "http",
    host: str = "127.0.0.1:9200",
    headers: dict[str, str] | None = None,
) -> Request:
    raw_headers: list[tuple[bytes, bytes]] = [(b"host", host.encode("latin-1"))]
    for k, v in (headers or {}).items():
        raw_headers.append((k.lower().encode("latin-1"), v.encode("latin-1")))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": scheme,
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "headers": raw_headers,
        "client": ("127.0.0.1", 50000),
        "server": (host.split(":", 1)[0], 80),
    }
    return Request(scope)


# ---------------------------------------------------------------- HTTPS get_download_base_url


@pytest.mark.parametrize(
    "download_host,scheme,host,headers,expected",
    [
        # 1. 裸 DOWNLOAD_HOST + X-Forwarded-Proto: https -> https://
        (
            "transit.example.com",
            "http",
            "127.0.0.1:9000",
            {"X-Forwarded-Proto": "https"},
            "https://transit.example.com",
        ),
        # 2. 裸 DOWNLOAD_HOST + 普通 HTTP -> http://
        (
            "transit.example.com",
            "http",
            "127.0.0.1:9000",
            {},
            "http://transit.example.com",
        ),
        # 3. 显式 HTTPS://DOWNLOAD_HOST/ 在普通 HTTP 请求下保留并小写化 https://
        (
            "HTTPS://transit.example.com/",
            "http",
            "127.0.0.1:9000",
            {},
            "https://transit.example.com",
        ),
        # 4. 显式 HTTP://DOWNLOAD_HOST:9200/ 在 HTTPS 反代下仍保留 http://
        (
            "HTTP://transit.example.com:9200/",
            "http",
            "127.0.0.1:9000",
            {"X-Forwarded-Proto": "https"},
            "http://transit.example.com:9200",
        ),
        # 5. DOWNLOAD_HOST 为空 + X-Forwarded-Proto: https + X-Forwarded-Host（含多段、443、非标端口）
        (
            "",
            "http",
            "127.0.0.1:9000",
            {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "proxy.example.com, internal"},
            "https://proxy.example.com",
        ),
        (
            "",
            "http",
            "127.0.0.1:9000",
            {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "proxy.example.com:443"},
            "https://proxy.example.com",
        ),
        (
            "",
            "http",
            "127.0.0.1:9000",
            {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "proxy.example.com:8443"},
            "https://proxy.example.com:8443",
        ),
        # 6. DOWNLOAD_HOST 为空且无 X-Forwarded-Host，走 request.url 与标准端口省略规则
        ("", "http", "localhost:9200", {}, "http://localhost:9200"),
        ("", "http", "localhost:80", {}, "http://localhost"),
        ("", "https", "edge.example.com:443", {}, "https://edge.example.com"),
        ("", "https", "edge.example.com:8443", {}, "https://edge.example.com:8443"),
    ],
)
def test_get_download_base_url_matrix(monkeypatch, download_host, scheme, host, headers, expected):
    """验证 get_download_base_url 对 DOWNLOAD_HOST 与反代头的全部组合"""
    monkeypatch.setattr(settings, "download_host", download_host)
    req = _make_request(scheme=scheme, host=host, headers=headers)
    assert get_download_base_url(req) == expected


def test_all_five_upload_and_publish_endpoints_emit_https_links(monkeypatch):
    """反代 X-Forwarded-Proto: https 下，/、PUT、/voice、/pages/publish、/pages/assets 均生成 https://"""
    monkeypatch.setattr(settings, "download_host", "transit.example.com")
    client = TestClient(app, client=("127.0.0.1", 51000))
    hdr = {"X-Forwarded-Proto": "https"}

    r_post = client.post("/", files={"file": ("a.txt", b"a", "text/plain")}, headers=hdr)
    assert r_post.status_code == 200
    assert r_post.json()["download_url"].startswith("https://transit.example.com/protect/")

    r_put = client.put("/raw.txt", content=b"raw", headers=hdr)
    assert r_put.status_code == 200
    assert r_put.json()["download_url"].startswith("https://transit.example.com/protect/")

    r_voice_post = client.post(
        "/voice",
        files={"file": ("clip.m4a", SAMPLE_AUDIO, "audio/mp4")},
        headers=hdr,
    )
    assert r_voice_post.status_code == 200
    assert r_voice_post.json()["play_url"].startswith("https://transit.example.com/v/")

    r_voice_put = client.put("/voice/clip.mp3", content=SAMPLE_AUDIO, headers=hdr)
    assert r_voice_put.status_code == 200
    assert r_voice_put.json()["play_url"].startswith("https://transit.example.com/v/")

    r_page = client.post(
        "/pages/publish",
        data={
            "category": "guide",
            "slug": "https-check",
            "title": "HTTPS 测试",
            "desc": "摘要",
            "html": "<h1>ok</h1>",
            "category_name": "指南",
        },
        headers=hdr,
    )
    assert r_page.status_code == 200
    assert r_page.json()["url"].startswith("https://transit.example.com/pages/guide/https-check/")
    assert r_page.json()["category_url"].startswith("https://transit.example.com/pages/guide/")

    r_asset = client.post(
        "/pages/assets",
        data={"path": "css/site.css"},
        files={"file": ("site.css", b"body{}", "text/css")},
        headers=hdr,
    )
    assert r_asset.status_code == 200
    assert r_asset.json()["url"].startswith("https://transit.example.com/pages/assets/css/site.css")


# ---------------------------------------------------------------- scripts/manage.py


def _run_manage(tmp_path: Path, *args: str, stdin_text: str | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["DATA_DIR"] = str(tmp_path)
    return subprocess.run(
        [sys.executable, str(MANAGE_SCRIPT), *args],
        env=env,
        input=stdin_text,
        capture_output=True,
        text=True,
        check=False,
    )


def _upload_sample(client: TestClient):
    voice_res = client.post(
        "/voice",
        files={"file": ("voice.m4a", SAMPLE_AUDIO, "audio/mp4")},
        data={"title": "样本语音", "expires_in": "60"},
    ).json()
    v_tok = voice_res["play_url"].split("/v/", 1)[1]
    v_enc = file_service.find_by_token(v_tok)

    pub_res = client.post(
        "/pages/publish" if False else "/",
        files={"file": ("public.txt", b"hello-public", "text/plain")},
        data={"path": "/public", "expires_in": "60"},
    ).json()
    pub_enc = pub_res["download_url"].split("/public/", 1)[1].split("/", 1)[0]
    pub_meta = file_service.get_meta(pub_enc)

    keep_res = client.post(
        "/",
        files={"file": ("keep.txt", b"keep-bytes", "text/plain")},
    ).json()
    keep_tok = keep_res["download_url"].split("/protect/", 1)[1].split("/", 1)[0]
    keep_enc = file_service.find_by_token(keep_tok)

    assert v_enc and pub_enc and pub_meta and keep_enc
    return (v_tok, v_enc), (pub_meta.token, pub_enc), (keep_tok, keep_enc)


def test_manage_delete_list_stats_and_clean(tmp_path: Path):
    """覆盖 manage.py delete / list / stats / clean 的交互、--yes、--json、墓碑与错误退出码"""
    client = TestClient(app, client=("127.0.0.1", 51000))
    (v_tok, v_enc), (_pub_tok, pub_enc), (keep_tok, keep_enc) = _upload_sample(client)

    # 构造 1 条待清盘过期 + 1 条已清盘墓碑
    past = datetime.now() - timedelta(seconds=600)
    for enc in (v_enc, pub_enc):
        mp = file_service.get_meta_path(enc)
        data = json.loads(mp.read_text(encoding="utf-8"))
        data["expires_at"] = past.isoformat()
        mp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    # 仅清盘 pub_enc 形成 1 个墓碑，保留 v_enc 为待清盘
    v_mp = file_service.get_meta_path(v_enc)
    v_orig_meta = json.loads(v_mp.read_text(encoding="utf-8"))
    v_orig_meta["expires_at"] = (datetime.now() - timedelta(seconds=10)).isoformat()
    v_mp.write_text(json.dumps(v_orig_meta, ensure_ascii=False), encoding="utf-8")
    assert file_service.purge_expired_contents(300) == 1

    # 1. stats 展示已清盘墓碑数，且总大小按磁盘实际内容（v_enc + keep_enc）统计
    stats_proc = _run_manage(tmp_path, "stats")
    assert stats_proc.returncode == 0
    assert "总文件数: 3" in stats_proc.stdout
    assert "已过期文件数: 2" in stats_proc.stdout
    assert "已清盘墓碑数: 1" in stats_proc.stdout
    expected_disk_bytes = len(SAMPLE_AUDIO) + len(b"keep-bytes")
    assert f"总大小: {expected_disk_bytes:.2f} B" in stats_proc.stdout

    # 2. list 文本模式含 token/title/protected 及两类过期状态；--json 返回结构化数组
    list_txt = _run_manage(tmp_path, "list")
    assert list_txt.returncode == 0
    assert v_tok in list_txt.stdout
    assert "样本语音" in list_txt.stdout
    assert "受保护: 是" in list_txt.stdout
    assert "受保护: 否" in list_txt.stdout
    assert "[已过期·待清盘]" in list_txt.stdout
    assert "[已过期·已清盘墓碑]" in list_txt.stdout

    list_json_proc = _run_manage(tmp_path, "list", "--json")
    assert list_json_proc.returncode == 0
    items = json.loads(list_json_proc.stdout)
    by_enc = {item["encoded_filename"]: item for item in items}
    assert by_enc[v_enc]["status"] == "expired_pending_purge"
    assert by_enc[v_enc]["title"] == "样本语音"
    assert by_enc[pub_enc]["status"] == "purged_tombstone"
    assert by_enc[pub_enc]["disk_size"] == 0
    assert by_enc[keep_enc]["status"] == "active"

    # 3. delete --json 未带 --yes 返回错误码 1 且不删文件
    no_yes_json = _run_manage(tmp_path, "delete", "--token", keep_tok, "--json")
    assert no_yes_json.returncode == 1
    assert (tmp_path / keep_enc).exists()

    # 4. delete 交互取消不删，确认 yes 后删
    cancel_proc = _run_manage(tmp_path, "delete", "--token", keep_tok, stdin_text="no\n")
    assert cancel_proc.returncode == 0
    assert (tmp_path / keep_enc).exists()

    # 5. delete --token --yes --json 删除有效文件且不回显明文 token
    del_keep = _run_manage(tmp_path, "delete", "--token", keep_tok, "--yes", "--json")
    assert del_keep.returncode == 0
    keep_receipt = json.loads(del_keep.stdout)
    assert keep_receipt["deleted"] is True
    assert keep_receipt["original_filename"] == "keep.txt"
    assert keep_receipt["content_removed"] is True
    assert keep_tok not in del_keep.stdout
    assert not (tmp_path / keep_enc).exists()
    assert not file_service.get_meta_path(keep_enc).exists()

    # 6. delete 参数互斥与不存在目标退出码 1
    assert _run_manage(tmp_path, "delete", "--token", "a", "--encoded", "b", "--yes").returncode != 0
    assert _run_manage(tmp_path, "delete", "--token", "missing-tok", "--yes", "--json").returncode == 1

    # 7. clean --expired --yes 分开统计删除内容文件数与清理元信息/墓碑数
    clean_proc = _run_manage(tmp_path, "clean", "--expired", "--yes")
    assert clean_proc.returncode == 0
    assert "删除文件数: 1" in clean_proc.stdout
    assert "清理元信息/墓碑数: 2（其中已清盘墓碑: 1）" in clean_proc.stdout
    assert not (tmp_path / v_enc).exists()
    assert not file_service.get_meta_path(v_enc).exists()
    assert not file_service.get_meta_path(pub_enc).exists()


def test_manage_delete_encoded_tombstone(tmp_path: Path):
    """manage.py delete --encoded --yes --json 删除已清盘墓碑时 content_removed=False"""
    client = TestClient(app, client=("127.0.0.1", 51000))
    res = client.post(
        "/",
        files={"file": ("tomb.txt", b"tomb-data", "text/plain")},
        data={"path": "/public", "expires_in": "60"},
    ).json()
    enc = res["download_url"].split("/public/", 1)[1].split("/", 1)[0]
    mp = file_service.get_meta_path(enc)
    data = json.loads(mp.read_text(encoding="utf-8"))
    data["expires_at"] = (datetime.now() - timedelta(seconds=600)).isoformat()
    mp.write_text(json.dumps(data), encoding="utf-8")
    assert file_service.purge_expired_contents(300) == 1

    proc = _run_manage(tmp_path, "delete", "--encoded", enc, "--yes", "--json")
    assert proc.returncode == 0
    receipt = json.loads(proc.stdout)
    assert receipt["deleted"] is True
    assert receipt["original_filename"] == "tomb.txt"
    assert receipt["content_removed"] is False
    assert receipt["was_expired"] is True
    assert not mp.exists()
