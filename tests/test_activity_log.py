import gzip
import io
import json
import sqlite3
import zipfile
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

from cryptography.fernet import Fernet

from app.activity_log import summary
from app.cloud_cycle import Checkpoint
from app.config import Settings
from app.gemini_client import GeminiClient
from app.storage import Store

NOW = datetime(2026, 11, 30, 1, tzinfo=timezone.utc)


def records(store, kind):
    return [json.loads(gzip.decompress(row[0])) for row in store.db.execute(
        "SELECT payload FROM activity_log WHERE kind=? ORDER BY id", (kind,))]


def test_full_decision_evidence_survives_recent_view_pruning_and_restart(tmp_path):
    path = str(tmp_path / "trading.db")
    store = Store(path)
    for i in range(130):
        store.policy_decision("005930", {"reason": f"판단 {i}", "market_research": {
            "sources": [{"title": "공개 뉴스", "url": "https://example.org/news"}]},
            "dart": {"financials": {"metrics": {"revenue": 100}}}, "quantity": 0})
    store.db.execute("DELETE FROM policy_decisions WHERE id <= (SELECT MAX(id)-120 FROM policy_decisions)")
    store.db.commit()
    store.db.close()
    store = Store(path)
    rows = records(store, "decision")
    assert len(rows) == 130 and rows[0]["reason"] == "판단 0"
    assert rows[0]["market_research"]["sources"][0]["title"] == "공개 뉴스"
    assert rows[0]["dart"]["financials"]["metrics"]["revenue"] == 100
    assert not records(store, "legacy_decision")  # Restart never reimports recent views.
    store.db.close()


def test_legacy_import_is_once_and_does_not_claim_complete_history(tmp_path):
    path = str(tmp_path / "old.db")
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE orders(id INTEGER PRIMARY KEY,at TEXT,symbol TEXT,side TEXT,quantity INTEGER,
                            price INTEGER,status TEXT,response TEXT);
        INSERT INTO orders VALUES(1,'2026-11-13','005930','BUY',2,100,'FILLED','{"orderId":1}');
        CREATE TABLE gemini_usage(account TEXT,day TEXT,used INTEGER);
        INSERT INTO gemini_usage VALUES('old-account','2026-11-20',50);
    """)
    db.close()
    store = Store(path)
    assert len(records(store, "legacy_order")) == 1
    assert records(store, "legacy_gemini_budget")[0]["reserved_or_attempted"] == 50
    assert summary(store.db)["actual_billed_cost"] is None
    store.db.close()
    store = Store(path)
    assert len(records(store, "legacy_order")) == 1
    assert len(records(store, "legacy_gemini_budget")) == 1
    store.db.close()


def test_expiring_cache_does_not_erase_tokens_or_double_count_cached_calls(tmp_path):
    store = Store(str(tmp_path / "db"))
    settings = Settings(_env_file=None, gemini_api_key="never-store-this-key", gemini_cache_seconds=60)
    response = Mock(status_code=200)
    response.json.return_value = {"candidates": [{"content": {"parts": [{"text": "OK"}]}}],
                                  "usageMetadata": {"promptTokenCount": 10, "totalTokenCount": 15}}
    session = Mock(); session.post.return_value = response
    client = GeminiClient(settings, store, session=session, sleep=lambda _: None)
    first = client.generate("opinion", {}, NOW)
    cached = client.generate("opinion", {}, NOW + timedelta(seconds=5))
    assert cached["request_id"] == first["request_id"]
    client.generate("another", {}, NOW + timedelta(seconds=61))
    assert store.db.execute("SELECT COUNT(*) FROM gemini_cache").fetchone()[0] == 1
    stats = summary(store.db)["gemini"]["developer/" + settings.gemini_model]
    assert stats["attempts"] == session.post.call_count == 2
    assert stats["tokens"]["totalTokenCount"] == 30
    assert len(records(store, "gemini_cache_hit")) == 1
    all_reports = [json.loads(gzip.decompress(r[0])) for r in store.db.execute("SELECT payload FROM activity_log")]
    assert "never-store-this-key" not in json.dumps(all_reports)
    store.db.close()


def test_failed_calls_and_budget_skips_have_distinct_counts(tmp_path):
    store = Store(str(tmp_path / "db"))
    settings = Settings(_env_file=None, gemini_api_key="test", gemini_daily_budget=1)
    session = Mock(); session.post.return_value.status_code = 429
    session.post.return_value.json.return_value = {"error": {"status": "RESOURCE_EXHAUSTED"}}
    client = GeminiClient(settings, store, session=session)
    assert client.generate("one", {}, NOW)["http_status"] == 429
    assert client.generate("two", {}, NOW)["status"] == "daily_budget"
    assert len(records(store, "gemini_request")) == len(records(store, "gemini_result")) == 1
    assert len(records(store, "gemini_skipped")) == 1
    assert records(store, "gemini_result")[0]["usage"] is None
    assert records(store, "gemini_result")[0]["actual_billed_cost"] is None
    store.db.close()


def test_history_is_inside_existing_encrypted_checkpoint(tmp_path, monkeypatch):
    key = Fernet.generate_key()
    monkeypatch.setenv("AQUA_STATE_KEY", key.decode())
    monkeypatch.setenv("GH_TOKEN", "test-token")
    store = Store(str(tmp_path / "trading.db"))
    store.activity("cycle_finished", {"processed_symbols": 40})
    store.db.close()
    checkpoint = Checkpoint()
    checkpoint.session = Mock()
    checkpoint.session.put.return_value.json.return_value = {"content": {"sha": "abc"}}
    checkpoint.save(tmp_path, "ready")
    import base64
    encrypted = base64.b64decode(checkpoint.session.put.call_args.kwargs["json"]["content"])
    with zipfile.ZipFile(io.BytesIO(Fernet(key).decrypt(encrypted))) as archive:
        recovered = tmp_path / "restored.db"
        recovered.write_bytes(archive.read("trading.db"))
    db = sqlite3.connect(recovered)
    assert summary(db)["events"]["cycle_finished"]["count"] == 1
    db.close()
