from __future__ import annotations

import hashlib
import io
import sqlite3
import tarfile
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import router
from app.application.services.chat_graph import _fallback_answer_from_hits, format_for_qqbot
from app.core import bootstrap
from app.core.config import Settings
from app.domain.entities import Citation


def _make_sample_pack(tar_path: Path, collection: str = "fzu_knowledge_v2") -> str:
    db_bytes_buf = Path(tar_path.with_suffix(".db.tmp"))
    conn = sqlite3.connect(str(db_bytes_buf))
    conn.execute("CREATE TABLE chunks (doc_id TEXT PRIMARY KEY)")
    conn.execute("INSERT INTO chunks (doc_id) VALUES ('c1')")
    conn.commit()
    conn.close()
    db_bytes = db_bytes_buf.read_bytes()
    db_bytes_buf.unlink(missing_ok=True)
    snap_bytes = b"fake-qdrant-snapshot"

    with tarfile.open(tar_path, "w:gz") as tar:
        for arcname, payload in (
            ("runtime/fzu_assistant.db", db_bytes),
            (f"qdrant/{collection}.snapshot", snap_bytes),
        ):
            info = tarfile.TarInfo(name=arcname)
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
    return hashlib.sha256(tar_path.read_bytes()).hexdigest()


def test_format_for_qqbot_respects_include_links_false() -> None:
    citations = [
        Citation(
            id=1,
            doc_id="d1",
            title="关于转专业报名的通知",
            section_path="教务处",
            url="https://jwch.fzu.edu.cn/info/1036/12345.htm",
            source="fzu_notify",
            publish_date="2026-01-01",
            authority_level=0.9,
            score=0.92,
            snippet="测试片段",
        )
    ]
    out = format_for_qqbot(
        "请看详情（https://jwch.fzu.edu.cn/a.htm）或 https://example.com/b。",
        citations,
        max_chars=380,
        include_links=False,
    )
    assert "http://" not in out
    assert "https://" not in out
    assert "关于转专业报名的通知" in out


def test_fallback_answer_without_hits_and_links() -> None:
    with_link = _fallback_answer_from_hits([], include_links=True)
    without_link = _fallback_answer_from_hits([], include_links=False)
    assert "https://" in with_link
    assert "https://" not in without_link


def test_format_for_qqbot_hides_citations_and_markers() -> None:
    citations = [
        Citation(
            id=1,
            doc_id="d1",
            title="关于转专业报名的通知",
            section_path="教务处",
            url="https://jwch.fzu.edu.cn/info/1036/12345.htm",
            source="fzu_notify",
            publish_date="2026-01-01",
            authority_level=0.9,
            score=0.92,
            snippet="测试片段",
        )
    ]
    out = format_for_qqbot(
        "可以申请 [1, 3, 4]。详情见官网（https://jwch.fzu.edu.cn/a.htm）[2]。",
        citations,
        max_chars=2000,
        include_links=False,
        include_citations=False,
    )
    assert "来源：" not in out
    assert "[1" not in out and "[2]" not in out
    assert "http" not in out
    assert "可以申请。详情见官网。" == out


def test_api_chat_forwards_include_links_option() -> None:
    captured: dict[str, object] = {}

    class _FakeOrchestrator:
        async def ask(self, query: str, **kwargs: object) -> dict[str, object]:
            captured["query"] = query
            captured.update(kwargs)
            return {"reply": "ok"}

    class _FakeLimiter:
        def check(self, key: str) -> None:
            return None

    class _FakeSettings:
        bot_api_key = ""

    class _FakeContainer:
        settings = _FakeSettings()
        bot_rate_limiter = _FakeLimiter()
        chat_orchestrator = _FakeOrchestrator()

    app = FastAPI()
    app.state.container = _FakeContainer()
    app.include_router(router)
    client = TestClient(app)

    resp = client.post(
        "/api/chat",
        json={
            "query": "转专业什么时候报名？",
            "channel": "qqbot",
            "session_id": "s1",
            "options": {"max_chars": 260, "include_links": False},
        },
    )
    assert resp.status_code == 200
    assert captured["channel"] == "qqbot"
    assert captured["max_chars"] == 260
    assert captured["include_links"] is False
    assert captured["include_citations"] is False


def test_api_chat_default_options_match_web_without_citations() -> None:
    captured: dict[str, object] = {}

    class _FakeOrchestrator:
        async def ask(self, query: str, **kwargs: object) -> dict[str, object]:
            captured.update(kwargs)
            return {"reply": "ok"}

    class _FakeLimiter:
        def check(self, key: str) -> None:
            return None

    class _FakeSettings:
        bot_api_key = ""

    class _FakeContainer:
        settings = _FakeSettings()
        bot_rate_limiter = _FakeLimiter()
        chat_orchestrator = _FakeOrchestrator()

    app = FastAPI()
    app.state.container = _FakeContainer()
    app.include_router(router)
    client = TestClient(app)

    resp = client.post("/api/chat", json={"query": "挂科能转专业吗？", "channel": "qqbot"})
    assert resp.status_code == 200
    assert captured["max_chars"] == 2000
    assert captured["include_citations"] is False


def test_bootstrap_restores_from_local_offline_pack(tmp_path: Path, monkeypatch) -> None:
    pack = tmp_path / "fzu-index-sanitized-test.tar.gz"
    sha = _make_sample_pack(pack)
    runtime_dir = tmp_path / "runtime"
    uploaded: dict[str, object] = {}

    def _fake_upload(qdrant_url: str, collection: str, snapshot_file: Path, api_key: str = "") -> None:
        uploaded["url"] = qdrant_url
        uploaded["collection"] = collection
        uploaded["bytes"] = snapshot_file.read_bytes()

    monkeypatch.setattr(bootstrap, "_upload_qdrant_snapshot", _fake_upload)
    cfg = Settings(
        runtime_dir=runtime_dir,
        qdrant_url="http://qdrant:6333",
        index_pack_path=str(pack),
        index_pack_sha256=sha,
    )

    assert bootstrap.try_restore_index_pack(cfg) is True
    assert uploaded["collection"] == "fzu_knowledge_v2"
    assert uploaded["bytes"] == b"fake-qdrant-snapshot"
    assert bootstrap._sqlite_has_chunks(cfg.sqlite_path) is True
    assert not list(runtime_dir.glob("*.tmp"))


def test_bootstrap_rejects_bad_sha256_and_leaves_no_db(tmp_path: Path) -> None:
    pack = tmp_path / "fzu-index-sanitized-bad.tar.gz"
    _make_sample_pack(pack)
    runtime_dir = tmp_path / "runtime"
    cfg = Settings(
        runtime_dir=runtime_dir,
        qdrant_url="http://qdrant:6333",
        index_pack_path=str(pack),
        index_pack_sha256="0" * 64,
    )
    try:
        bootstrap.try_restore_index_pack(cfg)
        raise AssertionError("Expected RuntimeError for SHA-256 mismatch")
    except RuntimeError as exc:
        assert "SHA-256" in str(exc)
    assert not cfg.sqlite_path.exists()
    assert not list(runtime_dir.glob("*.tmp"))
