"""
按凭据撤销删除、到期清盘（410 墓碑）、5 处读入口与 Caddy 规则测试套件
"""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from transit.config import settings
from transit.main import app
from transit.services.expiry_sweeper import ExpirySweeper, expiry_sweeper
from transit.services.file_service import FileService, file_service
from transit.services.pages_service import pages_service
from transit.stats.collector import stats_collector

REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_AUDIO = b"ID3\x04\x00\x00\x00\x00\x00\x0fVOICE-TEST-AUDIO-0123456789"


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch):
    """隔离数据目录、索引、页面目录、清盘配置与 stats.db"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(file_service, "data_dir", tmp_path)
    monkeypatch.setattr(file_service, "_token_index", None)
    monkeypatch.setattr(settings, "auth_enabled", False)
    monkeypatch.setattr(settings, "read_tokens", "")
    monkeypatch.setattr(settings, "write_tokens", "")
    monkeypatch.setattr(settings, "download_host", "")
    monkeypatch.setattr(settings, "voice_signing_secret", "")
    monkeypatch.setattr(settings, "voice_ticket_ttl_seconds", 180)
    monkeypatch.setattr(settings, "voice_require_cookie", True)
    monkeypatch.setattr(settings, "expiry_sweep_enabled", True)
    monkeypatch.setattr(settings, "expiry_sweep_interval_seconds", 300)
    monkeypatch.setattr(settings, "expiry_grace_seconds", 300)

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


def _client() -> TestClient:
    return TestClient(app, client=("127.0.0.1", 51000))


def _path_of(url: str) -> str:
    rest = url.split("://", 1)[-1]
    return rest[rest.find("/") :]


def _extract_token(url: str, marker: str) -> str:
    return _path_of(url).split(marker, 1)[1].split("/", 1)[0]


def _extract_stream_url(player_html: str) -> str:
    import re

    match = re.search(r'"streamUrl"\s*:\s*"([^"]+)"', player_html)
    assert match is not None
    return match.group(1)


def _set_expires_at(encoded: str, when: datetime) -> None:
    meta_path = file_service.get_meta_path(encoded)
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    payload["expires_at"] = when.isoformat()
    meta_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------- P0: DELETE 路由、鉴权、删序与自愈


def test_delete_voice_share_and_invalidate_tickets():
    """DELETE /v/{token} 返回 200 无明文 token 回执，并立刻令已签发短票据与 /ticket 失效"""
    client = _client()
    up = client.post(
        "/voice",
        files={"file": ("voice.m4a", SAMPLE_AUDIO, "audio/mp4")},
        data={"title": "周会纪要"},
    )
    assert up.status_code == 200
    token = _extract_token(up.json()["play_url"], "/v/")
    encoded = file_service.find_by_token(token)
    assert encoded is not None

    # 先打开播放页拿到 Cookie 与 180s 短票据，确认删前可播放与续期
    page = client.get(f"/v/{token}")
    assert page.status_code == 200
    stream_url = _extract_stream_url(page.text)
    assert client.get(f"/v/{token}/ticket").status_code == 200
    assert client.get(stream_url).status_code == 200

    # 执行删除
    res = client.delete(f"/v/{token}")
    assert res.status_code == 200
    assert res.headers.get("cache-control") == "no-store"
    body = res.json()
    assert set(body.keys()) == {
        "deleted",
        "share_mode",
        "title",
        "original_filename",
        "file_size",
        "upload_time",
        "content_removed",
        "was_expired",
    }
    assert body["deleted"] is True
    assert body["share_mode"] == "voice"
    assert body["title"] == "周会纪要"
    assert body["original_filename"] == "voice.m4a"
    assert body["file_size"] == len(SAMPLE_AUDIO)
    assert body["content_removed"] is True
    assert body["was_expired"] is False
    assert token not in res.text

    # 盘上内容与元信息均已删，重复删除与既有读路径/短票据均立刻 404
    assert not (file_service.data_dir / encoded).exists()
    assert not file_service.get_meta_path(encoded).exists()
    assert file_service.find_by_token(token) is None
    assert client.delete(f"/v/{token}").status_code == 404
    assert client.get(f"/v/{token}").status_code == 404
    assert client.get(f"/v/{token}/ticket").status_code == 404
    assert client.get(stream_url).status_code == 404
    assert client.head(stream_url).status_code == 404


def test_delete_file_routes_protect_f_and_public():
    """/protect、/f、/public 全部删除路由形态均返回 200 回执且删后不可访问"""
    client = _client()

    # 1-4: /protect/{token}, /protect/{token}/{orig}, /f/{token}, /f/{token}/{orig}
    for route_template in (
        "/protect/{token}",
        "/protect/{token}/{orig}",
        "/f/{token}",
        "/f/{token}/{orig}",
    ):
        up = client.post("/", files={"file": ("doc.txt", b"secret-doc", "text/plain")})
        assert up.status_code == 200
        tok = _extract_token(up.json()["download_url"], "/protect/")
        delete_path = route_template.format(token=tok, orig="doc.txt")

        del_res = client.delete(delete_path)
        assert del_res.status_code == 200, delete_path
        assert del_res.headers.get("cache-control") == "no-store"
        payload = del_res.json()
        assert payload["deleted"] is True
        assert payload["share_mode"] == "file"
        assert payload["title"] == ""
        assert payload["original_filename"] == "doc.txt"
        assert payload["content_removed"] is True
        assert payload["was_expired"] is False
        assert "token" not in payload
        assert tok not in del_res.text

        assert client.get(_path_of(up.json()["download_url"])).status_code == 404
        assert client.delete(delete_path).status_code == 404

    # 公开文件也可走 /protect/{token}（与读接口语义一致，仅校验 share_mode=="file"）
    pub_via_tok = client.post(
        "/",
        files={"file": ("open-tok.txt", b"open-by-token", "text/plain")},
        data={"path": "/public"},
    )
    assert pub_via_tok.status_code == 200
    pub_enc = _extract_token(pub_via_tok.json()["download_url"], "/public/")
    pub_meta = file_service.get_meta(pub_enc)
    assert pub_meta is not None and not pub_meta.protected
    assert client.delete(f"/protect/{pub_meta.token}").status_code == 200
    assert client.get(_path_of(pub_via_tok.json()["download_url"])).status_code == 404

    # 5-6: /public/{encoded}, /public/{encoded}/{orig}
    for route_template in ("/public/{enc}", "/public/{enc}/{orig}"):
        up = client.post(
            "/",
            files={"file": ("pub.txt", b"public-doc", "text/plain")},
            data={"path": "/public"},
        )
        assert up.status_code == 200
        enc = _extract_token(up.json()["download_url"], "/public/")
        meta = file_service.get_meta(enc)
        assert meta is not None
        delete_path = route_template.format(enc=enc, orig="pub.txt")

        del_res = client.delete(delete_path)
        assert del_res.status_code == 200, delete_path
        assert del_res.json()["content_removed"] is True
        assert meta.token not in del_res.text
        assert client.get(f"/public/{enc}/pub.txt").status_code == 404
        assert client.get(f"/protect/{meta.token}/pub.txt").status_code == 404
        assert client.delete(delete_path).status_code == 404


def test_delete_requires_write_token_when_auth_enabled(monkeypatch):
    """AUTH_ENABLED=true 时所有 DELETE 仅放行 WRITE_TOKENS；匿名/读 token/per-file token 均 401"""
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "read_tokens", "read-secret")
    monkeypatch.setattr(settings, "write_tokens", "write-secret")
    client = _client()
    write_hdr = {"Authorization": "Bearer write-secret"}

    voice_up = client.post(
        "/voice",
        files={"file": ("v.m4a", SAMPLE_AUDIO, "audio/mp4")},
        headers=write_hdr,
    )
    prot_up = client.post(
        "/",
        files={"file": ("p.txt", b"p", "text/plain")},
        headers=write_hdr,
    )
    pub_up = client.post(
        "/",
        files={"file": ("o.txt", b"o", "text/plain")},
        data={"path": "/public"},
        headers=write_hdr,
    )
    v_tok = _extract_token(voice_up.json()["play_url"], "/v/")
    p_tok = _extract_token(prot_up.json()["download_url"], "/protect/")
    o_enc = _extract_token(pub_up.json()["download_url"], "/public/")

    targets = [
        (f"/v/{v_tok}", v_tok),
        (f"/protect/{p_tok}", p_tok),
        (f"/f/{p_tok}/p.txt", p_tok),
        (f"/public/{o_enc}", o_enc),
    ]
    for path, share_cred in targets:
        assert client.delete(path).status_code == 401
        assert client.delete(path, headers={"Authorization": "Bearer read-secret"}).status_code == 401
        assert client.delete(path, headers={"Authorization": f"Bearer {share_cred}"}).status_code == 401

    # 原资源均未被误删
    assert client.get(f"/v/{v_tok}").status_code == 200
    assert client.get(f"/protect/{p_tok}/p.txt").status_code == 200
    assert client.get(f"/public/{o_enc}/o.txt").status_code == 200

    # 合法写凭据放行（含 X-Auth-Token 与 query ?token=）
    assert client.delete(f"/v/{v_tok}", headers={"X-Auth-Token": "write-secret"}).status_code == 200
    assert client.delete(f"/protect/{p_tok}?token=write-secret").status_code == 200
    assert client.delete(f"/public/{o_enc}", headers=write_hdr).status_code == 200


def test_delete_namespace_isolation_and_protected_page_no_conflict():
    """跨命名空间删除统一 404 且不破坏原资源；4 段受保护页面路径不被文件删除路由吞掉"""
    client = _client()

    voice_up = client.post("/voice", files={"file": ("v.m4a", SAMPLE_AUDIO, "audio/mp4")})
    v_tok = _extract_token(voice_up.json()["play_url"], "/v/")
    v_enc = file_service.find_by_token(v_tok)
    assert v_enc is not None

    prot_up = client.post("/", files={"file": ("s.txt", b"secret", "text/plain")})
    p_tok = _extract_token(prot_up.json()["download_url"], "/protect/")
    p_enc = file_service.find_by_token(p_tok)
    assert p_enc is not None

    # 跨命名空间拒绝 404
    assert client.delete(f"/v/{p_tok}").status_code == 404
    assert client.delete(f"/protect/{v_tok}").status_code == 404
    assert client.delete(f"/protect/{v_tok}/v.m4a").status_code == 404
    assert client.delete(f"/f/{v_tok}").status_code == 404
    assert client.delete(f"/f/{v_tok}/v.m4a").status_code == 404
    assert client.delete(f"/public/{p_enc}").status_code == 404
    assert client.delete(f"/public/{p_enc}/s.txt").status_code == 404
    assert client.delete(f"/public/{v_enc}").status_code == 404

    # 原资源及内存索引完好无损
    assert file_service.find_by_token(v_tok) == v_enc
    assert file_service.find_by_token(p_tok) == p_enc
    assert client.get(f"/v/{v_tok}").status_code == 200
    assert client.get(f"/protect/{p_tok}/s.txt").status_code == 200

    # 受保护页面 4 段路径不与 2~3 段文件 DELETE 冲突
    page_res = client.post(
        "/pages/publish",
        data={
            "category": "guide",
            "slug": "secret-page",
            "title": "私密页",
            "desc": "摘要",
            "html": "<h1>secret</h1>",
            "category_name": "指南",
            "protected": "true",
        },
    )
    assert page_res.status_code == 200
    page_path = _path_of(page_res.json()["url"])
    assert client.delete(page_path).status_code == 405
    assert client.get(page_path).status_code == 200


def test_delete_expired_unpurged_and_offline_index_self_heal():
    """删除已过期未清盘文件返 was_expired=True；离线删 meta 后 find_by_token 自愈弹出索引"""
    client = _client()
    exp_up = client.post(
        "/",
        files={"file": ("old.txt", b"old-bytes", "text/plain")},
        data={"expires_in": "60"},
    )
    tok = _extract_token(exp_up.json()["download_url"], "/protect/")
    enc = file_service.find_by_token(tok)
    assert enc is not None
    _set_expires_at(enc, datetime.now() - timedelta(seconds=10))

    res = client.delete(f"/protect/{tok}")
    assert res.status_code == 200
    assert res.json()["was_expired"] is True
    assert res.json()["content_removed"] is True
    assert client.delete(f"/protect/{tok}").status_code == 404

    # 离线删除场景：先建索引再直接从磁盘移除 meta
    off_up = client.post("/", files={"file": ("offline.txt", b"off", "text/plain")})
    off_tok = _extract_token(off_up.json()["download_url"], "/protect/")
    off_enc = file_service.find_by_token(off_tok)
    assert off_enc is not None
    assert file_service._token_index is not None and off_tok in file_service._token_index

    file_service.get_meta_path(off_enc).unlink()
    assert file_service.find_by_token(off_tok) is None
    assert off_tok not in file_service._token_index
    assert client.delete(f"/protect/{off_tok}").status_code == 404


def test_delete_strict_order_and_oserror_keeps_meta(monkeypatch):
    """硬删严格先内容后 meta；内容 unlink 抛 OSError 时返回 500 且不破坏 meta 与索引"""
    client = _client()
    up1 = client.post("/", files={"file": ("order.txt", b"123", "text/plain")})
    tok1 = _extract_token(up1.json()["download_url"], "/protect/")
    enc1 = file_service.find_by_token(tok1)
    assert enc1 is not None

    unlinked: list[str] = []
    orig_unlink = Path.unlink

    def recording_unlink(self: Path, missing_ok: bool = False):
        unlinked.append(self.name)
        return orig_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", recording_unlink)
    assert client.delete(f"/protect/{tok1}").status_code == 200
    assert unlinked == [enc1, f".meta.{enc1}.json"]
    monkeypatch.undo()

    # 模拟内容文件 unlink 失败
    up2 = client.post("/", files={"file": ("fail.txt", b"456", "text/plain")})
    tok2 = _extract_token(up2.json()["download_url"], "/protect/")
    enc2 = file_service.find_by_token(tok2)
    assert enc2 is not None

    def failing_unlink(self: Path, missing_ok: bool = False):
        if self.name == enc2:
            raise OSError("simulated disk failure")
        return orig_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", failing_unlink)
    err_res = client.delete(f"/protect/{tok2}")
    assert err_res.status_code == 500
    monkeypatch.undo()

    assert (file_service.data_dir / enc2).exists()
    assert file_service.get_meta_path(enc2).exists()
    assert file_service.find_by_token(tok2) == enc2
    assert client.get(f"/protect/{tok2}/fail.txt").status_code == 200


# ---------------------------------------------------------------- P1: 到期清盘、410 墓碑与 5 处读入口


def test_purge_grace_boundary_timezone_and_logging(caplog):
    """宽限期边界、永不过期跳过、时区对齐、幂等性及仅清盘 >0 时输出 INFO 摘要日志"""
    client = _client()
    exp_up = client.post(
        "/",
        files={"file": ("ttl.txt", b"payload", "text/plain")},
        data={"expires_in": "60"},
    )
    keep_up = client.post("/", files={"file": ("keep.txt", b"stay", "text/plain")})
    tz_up = client.post(
        "/",
        files={"file": ("tz.txt", b"tz-payload", "text/plain")},
        data={"expires_in": "60"},
    )

    exp_tok = _extract_token(exp_up.json()["download_url"], "/protect/")
    keep_tok = _extract_token(keep_up.json()["download_url"], "/protect/")
    tz_tok = _extract_token(tz_up.json()["download_url"], "/protect/")

    exp_enc = file_service.find_by_token(exp_tok)
    keep_enc = file_service.find_by_token(keep_tok)
    tz_enc = file_service.find_by_token(tz_tok)
    assert exp_enc and keep_enc and tz_enc

    base_expiry = datetime(2026, 12, 13, 12, 0, 0)
    _set_expires_at(exp_enc, base_expiry)
    _set_expires_at(tz_enc, base_expiry.replace(tzinfo=timezone.utc))

    caplog.set_level(logging.INFO, logger="transit.services.file_service")

    # 宽限期差 1 秒：不触发清盘，无 INFO 日志
    before_grace = base_expiry + timedelta(seconds=299)
    assert file_service.purge_expired_contents(300, now=before_grace) == 0
    assert (file_service.data_dir / exp_enc).exists()
    assert not any("Purged" in r.message for r in caplog.records)

    # 恰好到达宽限期边界（注意 tz_enc 为 UTC，naive 对比 base_expiry+300s 时一并对齐）
    caplog.clear()
    at_grace = base_expiry + timedelta(seconds=300)
    purged = file_service.purge_expired_contents(300, now=at_grace)
    assert purged == 2

    # 磁盘内容已删，.meta 墓碑保留并记录 content_purged_at，内存索引保留用于 O(1) 410
    assert not (file_service.data_dir / exp_enc).exists()
    assert not (file_service.data_dir / tz_enc).exists()
    assert file_service.get_meta_path(exp_enc).exists()
    tombstone_meta = file_service.get_meta(exp_enc)
    assert tombstone_meta is not None and tombstone_meta.content_purged_at is not None
    assert file_service.find_by_token(exp_tok) == exp_enc
    assert (file_service.data_dir / keep_enc).exists()

    purge_logs = [r for r in caplog.records if "Purged 2 expired file content(s)" in r.message]
    assert len(purge_logs) == 1

    # 二次扫描跳过已清盘墓碑，返回 0 且不再打 INFO 日志
    caplog.clear()
    assert file_service.purge_expired_contents(300, now=at_grace + timedelta(minutes=10)) == 0
    assert not any("Purged" in r.message for r in caplog.records)


def test_all_five_read_entry_points_return_410_on_purged_tombstone():
    """清盘后内容文件离盘，全部 5 处读入口对墓碑持续返回 410，删除墓碑后返 404"""
    client = _client()

    prot = client.post(
        "/",
        files={"file": ("p.txt", b"secret", "text/plain")},
        data={"expires_in": "60"},
    ).json()
    pub = client.post(
        "/",
        files={"file": ("o.txt", b"public", "text/plain")},
        data={"path": "/public", "expires_in": "60"},
    ).json()
    voice = client.post(
        "/voice",
        files={"file": ("v.m4a", SAMPLE_AUDIO, "audio/mp4")},
        data={"expires_in": "60", "title": "过期语音"},
    ).json()

    p_tok = _extract_token(prot["download_url"], "/protect/")
    o_enc = _extract_token(pub["download_url"], "/public/")
    v_tok = _extract_token(voice["play_url"], "/v/")
    p_enc = file_service.find_by_token(p_tok)
    v_enc = file_service.find_by_token(v_tok)
    assert p_enc and v_enc

    # 预先拿语音播放页 Cookie 与流 URL
    v_page = client.get(f"/v/{v_tok}")
    assert v_page.status_code == 200
    stream_url = _extract_stream_url(v_page.text)

    # 令三者全部过期并执行清盘
    past = datetime.now() - timedelta(seconds=600)
    for enc in (p_enc, o_enc, v_enc):
        _set_expires_at(enc, past)

    assert file_service.purge_expired_contents(300) == 3
    assert not (file_service.data_dir / p_enc).exists()
    assert not (file_service.data_dir / o_enc).exists()
    assert not (file_service.data_dir / v_enc).exists()

    # 1. access._file_response (/protect, /f, /public) -> 410
    assert client.get(f"/protect/{p_tok}/p.txt").status_code == 410
    assert client.get(f"/f/{p_tok}/p.txt").status_code == 410
    assert client.get(f"/public/{o_enc}/o.txt").status_code == 410

    # 2. voice.voice_player_page (GET /v/{token}) -> 410 过期页
    expired_html = client.get(f"/v/{v_tok}")
    assert expired_html.status_code == 410
    assert "已过期" in expired_html.text

    # 3. voice.refresh_voice_ticket (GET /v/{token}/ticket) -> 410
    assert client.get(f"/v/{v_tok}/ticket").status_code == 410

    # 4. voice.stream_voice_audio (GET|HEAD /v/{token}/stream) -> 410
    assert client.get(stream_url).status_code == 410
    assert client.head(stream_url).status_code == 410

    # 5a. files.download_file (GET /{encoded}/{original}) -> 410
    assert client.get(f"/{p_enc}/p.txt").status_code == 410
    assert client.get(f"/{o_enc}/o.txt").status_code == 410
    assert client.get(f"/{v_enc}/v.m4a").status_code == 410

    # 5b. files.get_file_meta (GET /{encoded}/{original}/meta) -> 410
    assert client.get(f"/{p_enc}/p.txt/meta").status_code == 410
    assert client.get(f"/{o_enc}/o.txt/meta").status_code == 410
    assert client.get(f"/{v_enc}/v.m4a/meta").status_code == 410

    # 对已清盘墓碑执行 DELETE -> 200 (was_expired=True, content_removed=False)，之后全部 404
    for del_url in (f"/protect/{p_tok}", f"/public/{o_enc}", f"/v/{v_tok}"):
        d = client.delete(del_url)
        assert d.status_code == 200, del_url
        assert d.json()["was_expired"] is True
        assert d.json()["content_removed"] is False
        assert client.delete(del_url).status_code == 404

    assert client.get(f"/protect/{p_tok}/p.txt").status_code == 404
    assert client.get(f"/public/{o_enc}/o.txt").status_code == 404
    assert client.get(f"/v/{v_tok}").status_code == 404
    assert client.get(f"/v/{v_tok}/ticket").status_code == 404
    assert client.get(stream_url).status_code == 404
    assert client.get(f"/{p_enc}/p.txt").status_code == 404
    assert client.get(f"/{p_enc}/p.txt/meta").status_code == 404


def test_unexpired_missing_content_still_returns_404():
    """未过期但磁盘内容文件缺失时，所有读入口仍返回 404 而非 410"""
    client = _client()
    prot = client.post("/", files={"file": ("gone.txt", b"x", "text/plain")}).json()
    voice = client.post("/voice", files={"file": ("gone.m4a", SAMPLE_AUDIO, "audio/mp4")}).json()

    p_tok = _extract_token(prot["download_url"], "/protect/")
    p_enc = file_service.find_by_token(p_tok)
    v_tok = _extract_token(voice["play_url"], "/v/")
    v_enc = file_service.find_by_token(v_tok)
    assert p_enc and v_enc

    v_page = client.get(f"/v/{v_tok}")
    stream_url = _extract_stream_url(v_page.text)

    (file_service.data_dir / p_enc).unlink()
    (file_service.data_dir / v_enc).unlink()

    assert client.get(f"/protect/{p_tok}/gone.txt").status_code == 404
    assert client.get(f"/{p_enc}/gone.txt").status_code == 404
    assert client.get(f"/{p_enc}/gone.txt/meta").status_code == 404
    assert client.get(f"/v/{v_tok}").status_code == 404
    assert client.get(f"/v/{v_tok}/ticket").status_code == 404
    assert client.get(stream_url).status_code == 404


def test_concurrent_delete_during_purge_never_resurrects_meta(tmp_path: Path, monkeypatch):
    """清盘扫描期间并发 DELETE 删除目标后，持锁复查不会把已删 meta 写回复活"""
    svc = FileService()
    svc.data_dir = tmp_path
    svc._token_index = None

    enc, meta = svc.save_file(b"race-payload", "race.txt", "127.0.0.1", expires_in=10)
    meta_path = svc.get_meta_path(enc)
    past = datetime.now() - timedelta(seconds=500)
    data = json.loads(meta_path.read_text(encoding="utf-8"))
    data["expires_at"] = past.isoformat()
    meta_path.write_text(json.dumps(data), encoding="utf-8")

    # 1. 确定性竞态：在 purge 首次扫完、持锁即将删内容之前插入并发 DELETE
    orig_get_meta = svc.get_meta
    calls = {"count": 0}

    def racing_get_meta(name: str):
        calls["count"] += 1
        res = orig_get_meta(name)
        if calls["count"] == 1:
            # 模拟并发 DELETE 在扫完后、清盘落盘前完成删除
            assert svc.delete_by_token(meta.token, expected_share_mode="file") is not None
        return res

    monkeypatch.setattr(svc, "get_meta", racing_get_meta)
    assert svc.purge_expired_contents(300) == 0
    monkeypatch.undo()
    assert not meta_path.exists()
    assert not (tmp_path / enc).exists()

    # 2. 多线程并发压力：20 个过期文件同时执行 DELETE 与 purge
    tokens: list[tuple[str, str]] = []
    for i in range(20):
        e, m = svc.save_file(f"item-{i}".encode(), f"f{i}.txt", "127.0.0.1", expires_in=10)
        mp = svc.get_meta_path(e)
        d = json.loads(mp.read_text(encoding="utf-8"))
        d["expires_at"] = past.isoformat()
        mp.write_text(json.dumps(d), encoding="utf-8")
        tokens.append((m.token, e))

    def delete_one(tok: str) -> None:
        svc.delete_by_token(tok, expected_share_mode="file")

    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [pool.submit(svc.purge_expired_contents, 300) for _ in range(3)]
        for tok, _ in tokens:
            futs.append(pool.submit(delete_one, tok))
        for fut in futs:
            fut.result()

    # 所有文件均被删除，没有墓碑或 meta 复活
    for _, e in tokens:
        assert not (tmp_path / e).exists()
        assert not svc.get_meta_path(e).exists()


def test_settings_clamping_and_sweeper_lifespan(monkeypatch):
    """配置钳制 (>=5 / >=0) 与 main.lifespan 受 expiry_sweep_enabled 控制启停"""
    monkeypatch.setattr(settings, "expiry_sweep_interval_seconds", 1)
    monkeypatch.setattr(settings, "expiry_grace_seconds", -10)
    assert settings.effective_expiry_sweep_interval_seconds == 5
    assert settings.effective_expiry_grace_seconds == 0

    client = _client()
    up = client.post(
        "/",
        files={"file": ("life.txt", b"lifespan-body", "text/plain")},
        data={"expires_in": "10"},
    ).json()
    tok = _extract_token(up["download_url"], "/protect/")
    enc = file_service.find_by_token(tok)
    assert enc is not None
    _set_expires_at(enc, datetime.now() - timedelta(seconds=60))

    # expiry_sweep_enabled=False 时不启动清盘任务
    monkeypatch.setattr(settings, "expiry_sweep_enabled", False)
    with TestClient(app):
        assert not expiry_sweeper._running
        assert (file_service.data_dir / enc).exists()

    # expiry_sweep_enabled=True 时随 lifespan 启动并清盘，退出时优雅停止
    monkeypatch.setattr(settings, "expiry_sweep_enabled", True)
    with TestClient(app):
        assert expiry_sweeper._running
        assert client.get(f"/protect/{tok}/life.txt").status_code == 410
    assert not expiry_sweeper._running
    assert not (file_service.data_dir / enc).exists()
    assert file_service.get_meta_path(enc).exists()

    # 直接单元测试 ExpirySweeper.run_once
    sweeper = ExpirySweeper(service=file_service, interval_seconds=0.05, grace_seconds=0)
    assert sweeper.run_once() == 0


# ---------------------------------------------------------------- Caddyfile 规则校验


def test_caddyfile_port_method_rules():
    """config/Caddyfile :9202 放行 POST/PUT/DELETE，:9201 保持仅允许 GET/HEAD"""
    content = (REPO_ROOT / "config" / "Caddyfile").read_text(encoding="utf-8")

    block_9202 = content.split(":9202 {", 1)[1].split("\n}", 1)[0]
    block_9201 = content.split(":9201 {", 1)[1].split("\n}", 1)[0]

    assert "{method} in ['POST', 'PUT', 'DELETE']" in block_9202
    assert "{method} in ['GET', 'HEAD']" in block_9201
    for forbidden in ("POST", "PUT", "DELETE"):
        assert forbidden not in block_9201.split("@denied", 1)[1].split("}", 1)[0]
