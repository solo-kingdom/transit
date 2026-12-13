"""
语音分享（L2 网页可播不可下）完整测试套件
"""

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from transit.config import settings
from transit.content import detect_content_type, validate_voice_format
from transit.main import app
from transit.services.file_service import file_service
from transit.services.voice_ticket import VOICE_COOKIE_NAME, issue_ticket, verify_ticket
from transit.stats.collector import stats_collector

SAMPLE_AUDIO = b"ID3\x04\x00\x00\x00\x00\x00\x0fVOICE-AUDIO-PAYLOAD-0123456789ABCDEF"
REPO_ROOT = Path(__file__).resolve().parents[1]
MANAGE_SCRIPT = REPO_ROOT / "scripts" / "manage.py"


@pytest.fixture(autouse=True)
def isolated_voice_env(tmp_path: Path, monkeypatch):
    """隔离数据目录、内存 token 索引、语音签名配置与 stats.db"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(file_service, "data_dir", tmp_path)
    monkeypatch.setattr(file_service, "_token_index", None)
    monkeypatch.setattr(settings, "auth_enabled", False)
    monkeypatch.setattr(settings, "read_tokens", "")
    monkeypatch.setattr(settings, "write_tokens", "")
    monkeypatch.setattr(settings, "voice_signing_secret", "")
    monkeypatch.setattr(settings, "voice_ticket_ttl_seconds", 180)
    monkeypatch.setattr(settings, "voice_require_cookie", True)
    monkeypatch.setattr(settings, "api_stats_enabled", True)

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


def _new_client() -> TestClient:
    return TestClient(app, client=("127.0.0.1", 51000))


def _path_of(url: str) -> str:
    rest = url.split("://", 1)[-1]
    return rest[rest.find("/") :]


def _token_from_play_url(play_url: str) -> str:
    return _path_of(play_url).rstrip("/").split("/v/", 1)[1]


def _extract_stream_url(html_body: str) -> str:
    match = re.search(r'"streamUrl"\s*:\s*"([^"]+)"', html_body)
    assert match is not None, "player HTML missing streamUrl config"
    return match.group(1)


def _upload_voice(
    client: TestClient,
    filename: str = "sample.m4a",
    content: bytes = SAMPLE_AUDIO,
    *,
    expires_in: str | None = None,
    title: str | None = None,
    headers: dict[str, str] | None = None,
) -> dict:
    data: dict[str, str] = {}
    if expires_in is not None:
        data["expires_in"] = expires_in
    if title is not None:
        data["title"] = title
    res = client.post(
        "/voice",
        files={"file": (filename, content, "application/octet-stream")},
        data=data,
        headers=headers or {},
    )
    assert res.status_code == 200, res.text
    return res.json()


def _expire_voice_now(token: str) -> str:
    encoded = file_service.find_by_token(token)
    assert encoded is not None
    meta_path = file_service.get_meta_path(encoded)
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    payload["expires_at"] = (datetime.now() - timedelta(seconds=5)).isoformat()
    meta_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return encoded


# ---------------------------------------------------------------- 1. 上传鉴权与 POST / 回归


def test_voice_upload_auth_all_four_methods_and_put_stream(monkeypatch):
    """POST /voice 支持 4 种写 Token 传法；PUT /voice/{filename} 不被鉴权消费裸流"""
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "write_tokens", "write-secret")
    client = _new_client()

    # 缺凭据与错凭据拒绝
    assert (
        client.post("/voice", files={"file": ("a.mp3", SAMPLE_AUDIO, "audio/mpeg")}).status_code
        == 401
    )
    assert (
        client.post(
            "/voice",
            files={"file": ("a.mp3", SAMPLE_AUDIO, "audio/mpeg")},
            headers={"Authorization": "Bearer bad-token"},
        ).status_code
        == 401
    )

    # 1) Authorization 头
    r1 = client.post(
        "/voice",
        files={"file": ("hdr.m4a", SAMPLE_AUDIO, "application/octet-stream")},
        headers={"Authorization": "Bearer write-secret"},
    )
    assert r1.status_code == 200
    assert "/v/" in r1.json()["play_url"]

    # 2) X-Auth-Token 头
    r2 = client.post(
        "/voice",
        files={"file": ("xhdr.mp3", SAMPLE_AUDIO, "audio/mpeg")},
        headers={"X-Auth-Token": "write-secret"},
    )
    assert r2.status_code == 200

    # 3) 表单字段 token
    r3 = client.post(
        "/voice",
        files={"file": ("form.wav", SAMPLE_AUDIO, "audio/wav")},
        data={"token": "write-secret"},
    )
    assert r3.status_code == 200

    # 4) query 参数 token
    r4 = client.post(
        "/voice?token=write-secret",
        files={"file": ("qry.aac", SAMPLE_AUDIO, "audio/aac")},
    )
    assert r4.status_code == 200

    # PUT 裸流上传（带 application/x-www-form-urlencoded 也不消费流）
    put_res = client.put(
        "/voice/raw-clip.mp3?token=write-secret&expires_in=600&title=PUT录音",
        content=SAMPLE_AUDIO,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert put_res.status_code == 200
    put_body = put_res.json()
    assert put_body["content_type"] == "audio/mpeg"
    assert "expires_at" in put_body

    play_path = _path_of(put_body["play_url"])
    page_res = client.get(play_path)
    assert page_res.status_code == 200
    assert "PUT录音" in page_res.text
    stream_res = client.get(_extract_stream_url(page_res.text))
    assert stream_res.status_code == 200
    assert stream_res.content == SAMPLE_AUDIO


def test_regular_file_upload_contract_unchanged():
    """POST / 原契约回归：普通文件仍返回 download_url 且允许下载，普通 .webm 保持 video/webm"""
    client = _new_client()
    txt_res = client.post("/", files={"file": ("plain.txt", b"hello", "text/plain")})
    assert txt_res.status_code == 200
    assert "/protect/" in txt_res.json()["download_url"]
    assert client.get(_path_of(txt_res.json()["download_url"])).status_code == 200

    webm_res = client.post("/", files={"file": ("clip.webm", b"video-bytes", "video/webm")})
    assert webm_res.status_code == 200
    dl = client.get(_path_of(webm_res.json()["download_url"]))
    assert dl.status_code == 200
    assert dl.headers["content-type"].startswith("video/webm")


# ---------------------------------------------------------------- 2. 音频格式白名单与 MIME 修复


def test_audio_mime_fixes_and_voice_whitelist():
    """修复 Python 3.13 .m4a/.ogg 等 MIME 缺失，并校验白名单分类"""
    assert detect_content_type("voice.m4a") == "audio/mp4"
    assert detect_content_type("voice.ogg") == "audio/ogg"
    assert detect_content_type("voice.oga") == "audio/ogg"
    assert detect_content_type("voice.flac") == "audio/flac"
    assert detect_content_type("voice.mp3") == "audio/mpeg"

    client = _new_client()

    # 首选格式：无警告
    for ext, expected_mime in (
        (".mp3", "audio/mpeg"),
        (".m4a", "audio/mp4"),
        (".aac", "audio/aac"),
        (".wav", "audio/wav"),
    ):
        body = _upload_voice(client, filename=f"ok{ext}")
        assert body["content_type"] == expected_mime
        assert "compatibility_warning" not in body

    # 警告格式：允许上传并附带 iOS 兼容提示
    for ext, expected_mime in (
        (".ogg", "audio/ogg"),
        (".oga", "audio/ogg"),
        (".opus", "audio/opus"),
        (".webm", "audio/webm"),
        (".flac", "audio/flac"),
    ):
        body = _upload_voice(client, filename=f"warn{ext}")
        assert body["content_type"] == expected_mime
        assert "compatibility_warning" in body
        assert "iOS" in body["compatibility_warning"]

    # 拒绝 .amr/.silk/非音频/无扩展名/空文件
    for bad_name in ("wechat.amr", "wechat.silk", "doc.txt", "archive.zip", "noext"):
        bad = client.post(
            "/voice",
            files={"file": (bad_name, SAMPLE_AUDIO, "application/octet-stream")},
        )
        assert bad.status_code == 400, bad_name

    empty_res = client.post(
        "/voice",
        files={"file": ("empty.mp3", b"", "audio/mpeg")},
    )
    assert empty_res.status_code == 400

    with pytest.raises(ValueError):
        validate_voice_format("msg.amr")


# ---------------------------------------------------------------- 3. 有效期与 410 全链路过期


def test_expiry_validation_ticket_cap_and_410_lifecycle():
    """expires_in 校验、票据截断 <= expires_at、以及过期后全链路返回 410"""
    client = _new_client()

    for bad in ("0", "-10", "abc", "1.5"):
        res = client.post(
            "/voice",
            files={"file": ("ttl.m4a", SAMPLE_AUDIO, "audio/mp4")},
            data={"expires_in": bad},
        )
        assert res.status_code == 400, bad

    # 有效期 30 秒 < 默认票据 180 秒，验证票据过期时间被截断
    body = _upload_voice(client, filename="short.m4a", expires_in="30")
    token = _token_from_play_url(body["play_url"])
    encoded = file_service.find_by_token(token)
    assert encoded is not None
    meta = file_service.get_meta(encoded)
    assert meta is not None and meta.expires_at is not None

    page_res = client.get(f"/v/{token}")
    assert page_res.status_code == 200
    stream_url = _extract_stream_url(page_res.text)
    ticket_res = client.get(f"/v/{token}/ticket")
    assert ticket_res.status_code == 200
    assert ticket_res.json()["ticket_expires_at"] <= int(meta.expires_at.timestamp())

    # 强制过期：播放页、续期接口、流 GET/HEAD 全部立即返回 410
    _expire_voice_now(token)
    expired_page = client.get(f"/v/{token}")
    assert expired_page.status_code == 410
    assert "已过期" in expired_page.text

    assert client.get(f"/v/{token}/ticket").status_code == 410
    assert client.get(stream_url).status_code == 410
    assert client.head(stream_url).status_code == 410


# ---------------------------------------------------------------- 4. L2 票据机制、Cookie 与防盗链


def test_l2_ticket_unit_and_no_secret_file_in_data_dir(tmp_path: Path):
    """验证票据签发、篡改、过期、跨 token 复用拦截，且不向 data_dir 写入密钥文件"""
    now = 1_700_000_000
    ticket, exp = issue_ticket("tok-a", "sid-1", ttl_seconds=120, now_ts=now)
    assert exp == now + 120
    assert verify_ticket(ticket, "tok-a", "sid-1", require_cookie=True, now_ts=now + 10)
    assert not verify_ticket(ticket, "tok-a", "sid-1", require_cookie=True, now_ts=now + 120)
    assert not verify_ticket(ticket, "tok-b", "sid-1", require_cookie=True, now_ts=now + 10)
    assert not verify_ticket(ticket, "tok-a", "sid-2", require_cookie=True, now_ts=now + 10)
    assert verify_ticket(ticket, "tok-a", None, require_cookie=False, now_ts=now + 10)
    assert not verify_ticket(ticket + "x", "tok-a", "sid-1", require_cookie=True, now_ts=now + 10)

    # 确认没有向 DATA_DIR 写出任何密钥文件
    assert list(tmp_path.glob("*secret*")) == []
    assert list(tmp_path.glob(".*secret*")) == []


def test_l2_cookie_binding_refresh_and_toggle(monkeypatch):
    """缺 Cookie/伪造票据拒 403，纯 GET 续期可用，VOICE_REQUIRE_COOKIE=false 时可兼容降级"""
    client = _new_client()
    body = _upload_voice(client, filename="l2.m4a")
    token = _token_from_play_url(body["play_url"])

    page_res = client.get(f"/v/{token}")
    assert page_res.status_code == 200
    cookie_header = page_res.headers.get("set-cookie", "")
    assert VOICE_COOKIE_NAME in cookie_header
    assert "HttpOnly" in cookie_header
    assert "samesite=lax" in cookie_header.lower()
    assert "Secure" not in cookie_header

    stream_url = _extract_stream_url(page_res.text)

    # 仅带 Cookie 正常放行；续期接口纯 GET 正常返回新票据
    assert client.get(stream_url).status_code == 200
    refresh_res = client.get(f"/v/{token}/ticket")
    assert refresh_res.status_code == 200
    new_stream_url = refresh_res.json()["stream_url"]
    assert client.get(new_stream_url).status_code == 200

    # 篡改票据 403
    assert client.get(f"/v/{token}/stream?t=tampered.sig").status_code == 403

    # 无 Cookie 的客户端持同一个 stream_url 或调用续期接口均返回 403
    anon_client = _new_client()
    assert anon_client.get(new_stream_url).status_code == 403
    assert anon_client.get(f"/v/{token}/ticket").status_code == 403

    # HTTPS 反代头时 Set-Cookie 带 Secure
    https_res = anon_client.get(f"/v/{token}", headers={"X-Forwarded-Proto": "https"})
    assert https_res.status_code == 200
    assert "Secure" in https_res.headers.get("set-cookie", "")

    # VOICE_REQUIRE_COOKIE=false 时无 Cookie 凭有效票据也可播放与续期
    monkeypatch.setattr(settings, "voice_require_cookie", False)
    bare_client = _new_client()
    assert bare_client.get(new_stream_url).status_code == 200
    assert bare_client.get(f"/v/{token}/ticket").status_code == 200


def test_fetch_metadata_and_origin_blocking_with_ios_compat():
    """拦截 document/navigate/cross-site 与跨站 Origin/Referer，兼容无 Sec-Fetch-* 的 iOS"""
    client = _new_client()
    body = _upload_voice(client, filename="guard.m4a")
    token = _token_from_play_url(body["play_url"])
    page_res = client.get(f"/v/{token}")
    stream_url = _extract_stream_url(page_res.text)

    blocked_headers = [
        {"Sec-Fetch-Dest": "document"},
        {"Sec-Fetch-Mode": "navigate"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Referer": "https://evil.example/embed.html"},
    ]
    for hdr in blocked_headers:
        assert client.get(stream_url, headers=hdr).status_code == 403, hdr
        assert client.get(f"/v/{token}/ticket", headers=hdr).status_code == 403, hdr

    # 同源与省略 Sec-Fetch-*（模拟 iOS AppleCoreMedia）放行
    assert client.get(stream_url, headers={"User-Agent": "AppleCoreMedia/1.0"}).status_code == 200
    assert (
        client.get(
            stream_url,
            headers={
                "Origin": "http://testserver",
                "Referer": f"http://testserver/v/{token}",
                "Sec-Fetch-Dest": "audio",
                "Sec-Fetch-Site": "same-origin",
            },
        ).status_code
        == 200
    )


# ---------------------------------------------------------------- 5. Range 206、HEAD 与安全响应头


def test_range_206_head_and_security_headers():
    """验证 Range bytes=0-1 -> 206、HEAD 200 以及 no-store / inline / nosniff / noindex / CSP"""
    client = _new_client()
    body = _upload_voice(client, filename="range-check.mp3")
    token = _token_from_play_url(body["play_url"])

    page_res = client.get(f"/v/{token}")
    assert page_res.status_code == 200
    assert page_res.headers["cache-control"] == "no-store, no-cache, private"
    assert page_res.headers["referrer-policy"] == "same-origin"
    assert page_res.headers["x-content-type-options"] == "nosniff"
    assert page_res.headers["x-robots-tag"] == "noindex, nofollow"
    assert "frame-ancestors 'none'" in page_res.headers["content-security-policy"]

    stream_url = _extract_stream_url(page_res.text)

    full = client.get(stream_url)
    assert full.status_code == 200
    assert full.headers["accept-ranges"] == "bytes"
    assert full.headers["content-disposition"] == "inline"
    assert "filename=" not in full.headers["content-disposition"]
    assert full.headers["cache-control"] == "no-store, no-cache, private"
    assert full.headers["pragma"] == "no-cache"
    assert full.headers["x-content-type-options"] == "nosniff"
    assert full.headers["x-robots-tag"] == "noindex, nofollow"

    partial = client.get(stream_url, headers={"Range": "bytes=0-1"})
    assert partial.status_code == 206
    assert partial.headers["content-range"] == f"bytes 0-1/{len(SAMPLE_AUDIO)}"
    assert partial.content == SAMPLE_AUDIO[:2]

    head = client.head(stream_url)
    assert head.status_code == 200
    assert int(head.headers["content-length"]) == len(SAMPLE_AUDIO)
    assert head.headers["content-disposition"] == "inline"


# ---------------------------------------------------------------- 6. XSS 转义


def test_xss_title_is_escaped_in_player_and_expired_pages():
    """恶意标题在 200 播放页与 410 过期页均被严格转义"""
    client = _new_client()
    evil_title = '</script><script>alert("xss")</script>'
    body = _upload_voice(client, filename="xss.m4a", title=evil_title)
    token = _token_from_play_url(body["play_url"])

    page_res = client.get(f"/v/{token}")
    assert page_res.status_code == 200
    assert '<script>alert("xss")</script>' not in page_res.text
    assert "&lt;/script&gt;&lt;script&gt;alert" in page_res.text

    _expire_voice_now(token)
    expired_res = client.get(f"/v/{token}")
    assert expired_res.status_code == 410
    assert '<script>alert("xss")</script>' not in expired_res.text
    assert "&lt;/script&gt;&lt;script&gt;alert" in expired_res.text


# ---------------------------------------------------------------- 7. 统计脱敏


def test_stats_do_not_leak_voice_token_or_ticket():
    """访问统计 SQLite 记录只含归一化模板，绝不泄露明文 token 或 ?t= 票据"""
    client = _new_client()
    body = _upload_voice(client, filename="stats.m4a")
    token = _token_from_play_url(body["play_url"])

    page_res = client.get(f"/v/{token}")
    stream_url = _extract_stream_url(page_res.text)
    ticket_val = stream_url.split("t=", 1)[1]
    assert client.get(f"/v/{token}/ticket").status_code == 200
    assert client.get(stream_url).status_code == 200
    assert client.get("/v/missing-voice-token").status_code == 404

    conn = stats_collector.get_connection()
    try:
        rows = conn.execute(
            "SELECT method, route_template, status_code, error_code FROM api_access_logs"
        ).fetchall()
        templates = {r["route_template"] for r in rows}
        assert "/voice" in templates
        assert "/v/{token}" in templates
        assert "/v/{token}/ticket" in templates
        assert "/v/{token}/stream" in templates

        dump = json.dumps([dict(r) for r in rows], ensure_ascii=False)
        assert token not in dump
        assert ticket_val not in dump
        assert "t=" not in dump
    finally:
        conn.close()


# ---------------------------------------------------------------- 8. 绕过路径封堵与隐藏文件防御


def test_bypass_download_routes_blocked_for_voice_shares(monkeypatch):
    """/protect /f /public 返回 404，旧编码名直链返回 403；普通文件不可走 /v/{token}"""
    client = _new_client()
    body = _upload_voice(client, filename="secret-voice.m4a")
    token = _token_from_play_url(body["play_url"])
    encoded = file_service.find_by_token(token)
    assert encoded is not None

    # /protect /f /public 均返回 404
    assert client.get(f"/protect/{token}/secret-voice.m4a").status_code == 404
    assert client.get(f"/f/{token}/secret-voice.m4a").status_code == 404
    assert client.get(f"/public/{encoded}/secret-voice.m4a").status_code == 404

    # 旧路径 /{encoded}/{original} 在无认证与带合法读 token 下均返回 403
    assert client.get(f"/{encoded}/secret-voice.m4a").status_code == 403

    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "read_tokens", "read-secret")
    assert (
        client.get(
            f"/{encoded}/secret-voice.m4a",
            headers={"Authorization": "Bearer read-secret"},
        ).status_code
        == 403
    )

    # 元信息查询继续工作且仍不回传 token
    meta_res = client.get(
        f"/{encoded}/secret-voice.m4a/meta",
        headers={"Authorization": "Bearer read-secret"},
    )
    assert meta_res.status_code == 200
    assert meta_res.json()["meta"]["share_mode"] == "voice"
    assert meta_res.json()["meta"]["allow_download"] is False
    assert "token" not in meta_res.json()["meta"]

    # 普通文件不能从 /v/{token} 访问
    monkeypatch.setattr(settings, "auth_enabled", False)
    normal = client.post("/", files={"file": ("normal.mp3", SAMPLE_AUDIO, "audio/mpeg")}).json()
    normal_token = normal["download_url"].split("/protect/", 1)[1].split("/", 1)[0]
    assert client.get(f"/v/{normal_token}").status_code == 404

    # 隐藏文件与 stats.db 不可经旧下载接口读取
    (file_service.data_dir / ".hidden-file").write_text("secret", encoding="utf-8")
    assert client.get("/.hidden-file/anything").status_code == 404
    assert client.get("/stats.db/anything").status_code == 404


# ---------------------------------------------------------------- 9. manage.py 扁平扫描与过期清理


def test_manage_script_flat_scan_and_clean_expired(tmp_path: Path):
    """manage.py 支持扁平 data_dir 扫描、展示 share_mode/过期状态，并 clean --expired"""
    client = _new_client()
    expired_voice = _upload_voice(client, filename="old.m4a", expires_in="60")
    active_voice = _upload_voice(client, filename="live.m4a", expires_in="3600")
    normal_file = client.post("/", files={"file": ("keep.txt", b"keep", "text/plain")}).json()

    old_token = _token_from_play_url(expired_voice["play_url"])
    live_token = _token_from_play_url(active_voice["play_url"])
    normal_token = normal_file["download_url"].split("/protect/", 1)[1].split("/", 1)[0]

    old_encoded = _expire_voice_now(old_token)
    live_encoded = file_service.find_by_token(live_token)
    normal_encoded = file_service.find_by_token(normal_token)
    assert live_encoded and normal_encoded

    env = os.environ.copy()
    env["DATA_DIR"] = str(tmp_path)

    stats_proc = subprocess.run(
        [sys.executable, str(MANAGE_SCRIPT), "stats"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "总文件数: 3" in stats_proc.stdout
    assert "语音分享数: 2" in stats_proc.stdout
    assert "已过期文件数: 1" in stats_proc.stdout

    list_proc = subprocess.run(
        [sys.executable, str(MANAGE_SCRIPT), "list"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "分享模式: voice" in list_proc.stdout
    assert "[已过期·待清盘]" in list_proc.stdout

    clean_proc = subprocess.run(
        [sys.executable, str(MANAGE_SCRIPT), "clean", "--expired", "--force"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "删除文件数: 1" in clean_proc.stdout

    assert not (tmp_path / old_encoded).exists()
    assert not file_service.get_meta_path(old_encoded).exists()
    assert (tmp_path / live_encoded).exists()
    assert file_service.get_meta_path(live_encoded).exists()
    assert (tmp_path / normal_encoded).exists()
    assert file_service.get_meta_path(normal_encoded).exists()
