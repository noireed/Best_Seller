import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch
import pytest

from app.engine import TradingEngine
from app.loss_guard import KST, LossGuard

NOW = datetime(2026, 11, 16, 1, 0, tzinfo=timezone.utc)  # KST 10:00, 월요일
SETTINGS = SimpleNamespace(daily_loss_limit_pct=0.03, stop_loss_pct=0.08)


def test_daily_limit_halts_buys_for_the_rest_of_the_day_and_resets_next_day():
    guard = LossGuard(SETTINGS, sqlite3.connect(":memory:"))
    assert guard.start_cycle({"totalAssetValue": 50_000_000}, NOW)["buy_halted"] is False
    small = guard.start_cycle({"totalAssetValue": 48_600_000}, NOW)
    assert small["buy_halted"] is False and small["start_equity"] == 50_000_000
    hit = guard.start_cycle({"totalAssetValue": 48_500_000}, NOW)
    assert hit["buy_halted"] is True and hit["daily_return"] == -0.03
    assert guard.review("005930", "BUY", 70000, None, hit)["action"] == "HOLD"
    assert guard.review("005930", "SELL", 70000, None, hit)["action"] == "SELL"
    recovered = guard.start_cycle({"totalAssetValue": 50_000_000}, NOW + timedelta(hours=1))
    assert recovered["buy_halted"] is True
    next_day = guard.start_cycle({"totalAssetValue": 48_500_000}, NOW + timedelta(days=1))
    assert next_day["buy_halted"] is False and next_day["start_equity"] == 48_500_000


def test_day_state_survives_a_new_process_on_the_same_database():
    db = sqlite3.connect(":memory:")
    LossGuard(SETTINGS, db).start_cycle({"totalAssetValue": 50_000_000}, NOW)
    assert LossGuard(SETTINGS, db).start_cycle({"totalAssetValue": 48_000_000}, NOW)["buy_halted"] is True


def test_stop_loss_overrides_any_action_only_at_or_below_the_threshold():
    guard, day = LossGuard(SETTINGS), {"buy_halted": False}
    assert guard.review("005930", "BUY", 92000, 100000, day)["trigger"] == "STOP_LOSS"
    assert guard.review("005930", "HOLD", 92000, 100000, day)["action"] == "SELL"
    assert guard.review("005930", "HOLD", 92001, 100000, day)["trigger"] is None
    assert guard.review("005930", "BUY", 50000, None, day)["action"] == "BUY"


def test_missing_inputs_and_disabled_rules_change_nothing():
    guard = LossGuard(SETTINGS)
    for portfolio in ({}, {"totalAssetValue": True}, {"totalAssetValue": float("nan")}, None):
        assert guard.start_cycle(portfolio, NOW)["buy_halted"] is False
    off = LossGuard(SimpleNamespace(daily_loss_limit_pct=0, stop_loss_pct=0))
    assert off.start_cycle({"totalAssetValue": 1}, NOW)["status"] == "disabled"
    assert off.review("005930", "BUY", 1, 100000, {"buy_halted": False})["action"] == "BUY"


def _engine(portfolio):
    settings = SimpleNamespace(symbols=["005930"], candle_count=100, min_confidence=0.6, cash_reserve_pct=0.1,
                               max_order_value_krw=2_000_000, max_position_pct=0.15,
                               research_comparison_enabled=False, gemini_required_for_buy=False,
                               **vars(SETTINGS))
    api, llm, store = Mock(), Mock(), Mock()
    api.portfolio.return_value = portfolio
    api.limits.return_value = {}
    api.prices.return_value = {"result": [{"symbol": "005930", "price": 70000}]}
    api.candles.return_value = {"candles": []}
    llm.assess.return_value = {"signal": "BUY", "score": 1, "confidence": 0.9, "reason": "test"}
    return TradingEngine(settings, api, llm, store, clock=lambda: NOW), api


def test_engine_sells_a_holding_past_the_stop_even_on_a_buy_signal():
    engine, api = _engine({"totalAssetValue": 50_000_000, "availableCash": 40_000_000, "holdings": [
        {"symbol": "005930", "quantity": 10, "availableQuantity": 10, "averagePrice": 80000}]})
    with patch("app.engine.technical_signal", return_value={"score": 1, "data_ready": True, "reason": "test"}):
        result = engine.run_cycle(scan_only=True)[0]
    assert (result["action"], result["quantity"]) == ("SELL", 10)
    assert result["loss_guard"]["trigger"] == "STOP_LOSS" and result["reason"].startswith("손절")
    assert result["agent_tag"] == "loss_guard:STOP_LOSS"
    api.place_order.assert_not_called()


def test_engine_holds_new_buys_after_the_daily_limit():
    engine, api = _engine({"totalAssetValue": 50_000_000, "availableCash": 50_000_000, "holdings": []})
    with patch("app.engine.technical_signal", return_value={"score": 1, "data_ready": True, "reason": "test"}):
        assert engine.run_cycle(scan_only=True)[0]["action"] == "BUY"
        api.portfolio.return_value = {"totalAssetValue": 48_000_000, "availableCash": 48_000_000, "holdings": []}
        result = engine.run_cycle(scan_only=True)[0]
    assert (result["action"], result["quantity"]) == ("HOLD", 0)
    assert result["loss_guard"]["trigger"] == "DAILY_LOSS_LIMIT"


PULLBACK = {"score": 0.0, "data_ready": True, "reason": "test", "ema20": 71000.0, "ema50": 69000.0,
            "rsi14": 47.0, "momentum20": 0.02}


def test_pullback_buy_needs_an_uptrend_dip_and_no_position_halt_or_stop():
    guard, day = LossGuard(SETTINGS, sqlite3.connect(":memory:")), {"day": "2026-11-16", "buy_halted": False}
    bought = guard.review("005930", "HOLD", 70000, None, day, PULLBACK)
    assert (bought["action"], bought["tag"]) == ("BUY", "loss_guard:PULLBACK_BUY")
    for change in ({"rsi14": 60.0}, {"rsi14": None}, {"momentum20": -0.01}, {"ema20": 68000.0},
                   {"data_ready": False}):
        assert guard.review("005930", "HOLD", 70000, None, day, {**PULLBACK, **change})["action"] == "HOLD"
    assert guard.review("005930", "HOLD", 72000, None, day, PULLBACK)["action"] == "HOLD"
    assert guard.review("005930", "HOLD", 70000, 70500, day, PULLBACK, held=True)["action"] == "HOLD"
    assert guard.review("005930", "HOLD", 70000, None, {**day, "buy_halted": True}, PULLBACK)["action"] == "HOLD"
    guard.mark_stopped("005930", day)
    assert guard.review("005930", "HOLD", 70000, None, day, PULLBACK)["action"] == "HOLD"
    assert guard.review("005930", "BUY", 70000, None, day)["trigger"] == "REENTRY_BLOCK"
    assert guard.review("000660", "HOLD", 70000, None, day, PULLBACK)["action"] == "BUY"
    off = LossGuard(SimpleNamespace(pullback_buy_enabled=False))
    assert off.review("005930", "HOLD", 70000, None, day, PULLBACK)["action"] == "HOLD"


def test_engine_sizes_and_tags_an_agent_pullback_buy():
    engine, api = _engine({"totalAssetValue": 50_000_000, "availableCash": 50_000_000, "holdings": []})
    with patch("app.engine.technical_signal", return_value=PULLBACK):
        result = engine.run_cycle(scan_only=True)[0]
    assert (result["action"], result["quantity"]) == ("BUY", 28)
    assert result["agent_tag"] == "loss_guard:PULLBACK_BUY" and result["reason"].startswith("눌림목")
    api.place_order.assert_not_called()


@pytest.mark.parametrize("verdict, action, quantity", [("PASS", "BUY", 28), ("HOLD", "HOLD", 0)])
def test_pullback_buy_still_requires_gemini_confirmation(verdict, action, quantity):
    engine, api = _engine({"totalAssetValue": 50_000_000, "availableCash": 50_000_000, "holdings": []})
    engine.s.gemini_required_for_buy = True
    engine.gemini = Mock(key="test")
    engine.gemini.review.return_value = {"status": "ok", "verdict": verdict, "reason": "test"}
    with patch("app.engine.technical_signal", return_value=PULLBACK):
        result = engine.run_cycle(scan_only=True)[0]
    assert (result["action"], result["quantity"]) == (action, quantity)
    assert result["agent_tag"] == ("loss_guard:PULLBACK_BUY" if verdict == "PASS" else None)
    engine.gemini.review.assert_called_once()
    api.place_order.assert_not_called()


def test_store_keeps_the_tag_and_migrates_an_existing_orders_table(tmp_path):
    from app.storage import Store
    path = tmp_path / "t.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE orders(id INTEGER PRIMARY KEY, at TEXT, symbol TEXT, side TEXT, quantity INTEGER, "
                "price INTEGER, status TEXT, response TEXT)")
    old.execute("INSERT INTO orders(symbol) VALUES('000660')")
    old.commit()
    old.close()
    store = Store(str(path))
    store.order("005930", "SELL", 10, 70000, "FILLED", {"orderId": 1}, tag="loss_guard:STOP_LOSS")
    store.order("005930", "BUY", 1, 70000, "FILLED", {"orderId": 2})
    assert store.db.execute("SELECT symbol, tag FROM orders ORDER BY id").fetchall() == [
        ("000660", None), ("005930", "loss_guard:STOP_LOSS"), ("005930", None)]
    store.db.close()


def test_recovered_stop_preserves_tag_and_blocks_reentry_on_server_submission_day(tmp_path):
    from app.cloud_recovery import reconcile_orders
    from app.storage import Store
    store = Store(str(tmp_path / "recovered.db"))
    guard = LossGuard(SETTINGS, store.db)
    request = {"action": "SELL", "quantity": 10, "price": 70000,
               "agent_tag": "loss_guard:STOP_LOSS", "loss_guard": {"trigger": "STOP_LOSS"}}
    identity = store.begin_order("005930", request)
    store.db.execute("UPDATE order_intents SET at=? WHERE id=?", (NOW.isoformat(), identity))
    store.db.commit()
    store.finish_order(identity, "UNKNOWN", {"error_type": "Timeout"})
    api = Mock()
    api.orders.return_value = {"totalPages": 1, "orders": [{
        "orderId": 42, "symbol": "005930", "side": "SELL", "quantity": 10,
        "status": "FILLED", "createdAt": (NOW + timedelta(seconds=2)).isoformat()}]}
    # Recovery may run the next day; it must not block the wrong day.
    assert reconcile_orders(store, api, now=NOW + timedelta(days=1))
    assert store.db.execute("SELECT tag FROM orders").fetchone()[0] == "loss_guard:STOP_LOSS"
    day = {"day": NOW.astimezone(KST).date().isoformat(),
           "buy_halted": False}
    assert guard.review("005930", "BUY", 70000, None, day)["trigger"] == "REENTRY_BLOCK"
    tomorrow = {**day, "day": (NOW + timedelta(days=1)).date().isoformat()}
    assert guard.review("005930", "BUY", 70000, None, tomorrow)["action"] == "BUY"
    assert reconcile_orders(store, api)
    assert store.db.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1
    api.place_order.assert_not_called()
    store.db.close()
