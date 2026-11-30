# 개발 담당: 최준혁
"""Compressed, cumulative presentation evidence, independent of expiring caches."""
from collections import Counter
import gzip
import json


def append(db, run_id, kind, at, report, symbol=None):
    payload = gzip.compress(json.dumps(report, ensure_ascii=False, allow_nan=False,
                                       separators=(",", ":")).encode(), mtime=0)
    db.execute("INSERT INTO activity_log(run_id,kind,at,symbol,payload) VALUES(?,?,?,?,?)",
               (run_id, kind, at, symbol, payload))


def initialize(db, run_id, now):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS activity_log(
            id INTEGER PRIMARY KEY, run_id TEXT, kind TEXT, at TEXT, symbol TEXT, payload BLOB);
        CREATE INDEX IF NOT EXISTS activity_log_kind_at ON activity_log(kind,at);
        CREATE TABLE IF NOT EXISTS activity_meta(key TEXT PRIMARY KEY, value TEXT);
    """)
    if db.execute("SELECT 1 FROM activity_meta WHERE key='coverage_started_at'").fetchone():
        return
    # Only rows that still exist can be preserved. This never invents old history.
    with db:
        for at, symbol, raw in db.execute("SELECT at,symbol,report FROM policy_decisions").fetchall():
            append(db, run_id, "legacy_decision", at, json.loads(raw), symbol)
        for row in db.execute("SELECT at,symbol,side,quantity,price,status,response,tag FROM orders").fetchall():
            at, symbol, side, quantity, price, status, raw, tag = row
            append(db, run_id, "legacy_order", at, dict(side=side, quantity=quantity, price=price,
                status=status, response=json.loads(raw) if raw else None, tag=tag), symbol)
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "gemini_cache" in tables:
            for at, raw in db.execute("SELECT at,report FROM gemini_cache").fetchall():
                append(db, run_id, "legacy_gemini_response", at, json.loads(raw))
        if "gemini_usage" in tables:
            for day, used in db.execute("SELECT day,used FROM gemini_usage").fetchall():
                append(db, run_id, "legacy_gemini_budget", now,
                       {"day": day, "reserved_or_attempted": used, "actual_billed_cost": None})
        db.execute("INSERT INTO activity_meta VALUES('coverage_started_at',?)", (now,))


def summary(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='activity_log' AND type='table'").fetchone():
        return {"status": "not_installed", "historical_coverage": "not_verified"}
    groups = {kind: {"count": count, "first_at": first, "last_at": last}
              for kind, count, first, last in db.execute(
                  "SELECT kind,COUNT(*),MIN(at),MAX(at) FROM activity_log GROUP BY kind")}
    models = {}
    for (payload,) in db.execute("SELECT payload FROM activity_log WHERE kind='gemini_result'"):
        row = json.loads(gzip.decompress(payload))
        key = row["backend"] + "/" + row["model"]
        stats = models.setdefault(key, {"attempts": 0, "statuses": Counter(), "tokens": Counter()})
        stats["attempts"] += 1
        stats["statuses"][row["status"]] += 1
        for name, value in (row.get("usage") or {}).items():
            if type(value) is int and value >= 0:
                stats["tokens"][name] += value
    started = db.execute("SELECT value FROM activity_meta WHERE key='coverage_started_at'").fetchone()
    compressed = db.execute("SELECT COALESCE(SUM(length(payload)),0) FROM activity_log").fetchone()[0]
    size = db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0]
    return {"status": "ok", "coverage_started_at": started[0] if started else None,
            "archive_compressed_bytes": compressed, "database_bytes": size,
            "events": groups, "gemini": models, "actual_billed_cost": None,
            "limitations": "Coverage starts at installation. Legacy rows are partial. Token fields may overlap; "
                "do not add totalTokenCount to its components. Attempts include failures; no billing amount is inferred. "
                "Unfinished requests may have reached the provider; a crash can lose events since the last checkpoint."}
