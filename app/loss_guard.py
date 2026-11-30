"""직접 만든 규칙 기반 매매 에이전트(LLM 미사용): 손실 제한과 눌림목 매수.

엔진의 기본 판단을 검토해 아래 경우에만 바꾸고, 바꾼 거래에는 `<agent_tag>:<규칙>` 태그를 붙입니다.

- STOP_LOSS: 현재가가 평균 매입가 대비 손절선 이하이면 다른 판단과 무관하게 매도.
- DAILY_LOSS_LIMIT: KST 기준 그날 처음 관측한 총자산 대비 손실이 한도에 닿으면 당일 신규 매수를 보류.
  한 번 걸리면 자산이 회복해도 당일에는 풀리지 않습니다. 매도는 막지 않습니다.
- REENTRY_BLOCK: 당일 손절 매도가 접수된 종목은 그날 다시 사지 않습니다.
- PULLBACK_BUY: 기본 판단이 보류이고 미보유인 종목이 상승 추세(EMA20 > EMA50, 20봉 모멘텀 양수) 안에서
  EMA50~EMA20 사이로 눌렸고 RSI14가 40~55이면 매수.

입력이 없거나 비정상이면 판단을 바꾸지 않습니다. 실제 주문 차단은 RiskManager와 주문 대사가 따로 합니다.
태그는 로컬 기록(orders.tag, 판단 기록의 agent_tag)이며 거래 서버에는 전송되지 않습니다.

`python -m app.loss_guard`로 당일 상태와 태그가 붙은 주문을 볼 수 있습니다(조회 전용).
"""
import json
import math
import sqlite3
from pathlib import Path
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
_TABLES = (
    "CREATE TABLE IF NOT EXISTS risk_days(day TEXT PRIMARY KEY, start_equity REAL NOT NULL, "
    "halted INTEGER NOT NULL DEFAULT 0, at TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS risk_stops(day TEXT NOT NULL, symbol TEXT NOT NULL, PRIMARY KEY(day, symbol))",
)


def _positive(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and value > 0 else None


class LossGuard:
    def __init__(self, settings, db=None):
        self.daily_limit = getattr(settings, "daily_loss_limit_pct", 0.03)
        self.stop_loss = getattr(settings, "stop_loss_pct", 0.08)
        self.pullback_buy = getattr(settings, "pullback_buy_enabled", True)
        self.tag = getattr(settings, "agent_tag", "loss_guard")
        # 테스트용 Mock 저장소처럼 실제 연결이 아니면 프로세스 메모리에만 둡니다.
        self.db = db if isinstance(db, sqlite3.Connection) else None
        self._days, self._stops = {}, set()
        if self.db is not None:
            with self.db:
                for ddl in _TABLES:
                    self.db.execute(ddl)

    def _day(self, day, equity, now):
        if self.db is None:
            return self._days.setdefault(day, [equity, False])
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO risk_days(day,start_equity,halted,at) VALUES(?,?,0,?)",
                            (day, equity, now.isoformat()))
        start, halted = self.db.execute("SELECT start_equity, halted FROM risk_days WHERE day=?", (day,)).fetchone()
        return [start, bool(halted)]

    def _halt(self, day):
        if self.db is None:
            self._days[day][1] = True
        else:
            with self.db:
                self.db.execute("UPDATE risk_days SET halted=1 WHERE day=?", (day,))

    def start_cycle(self, portfolio, now):
        """사이클마다 한 번 호출합니다. 당일 기준 자산을 기록하고 매수 중단 여부를 돌려줍니다."""
        day = now.astimezone(KST).date().isoformat()
        if not self.daily_limit:
            return {"status": "disabled", "day": day, "buy_halted": False}
        equity = _positive(portfolio.get("totalAssetValue")) if isinstance(portfolio, dict) else None
        if equity is None:
            return {"status": "unavailable", "day": day, "buy_halted": False}
        start, halted = self._day(day, equity, now)
        change = equity / start - 1
        if not halted and change <= -self.daily_limit:
            self._halt(day)
            halted = True
        return {"status": "ok", "day": day, "start_equity": start, "equity": equity,
                "daily_return": round(change, 6), "limit": -self.daily_limit, "buy_halted": halted}

    def mark_stopped(self, symbol, day):
        """손절 매도가 접수된 종목을 기록해 당일 재매수를 막습니다."""
        if self.db is None:
            self._stops.add((day["day"], symbol))
        else:
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO risk_stops(day,symbol) VALUES(?,?)", (day["day"], symbol))

    def _stopped(self, symbol, day):
        if self.db is None:
            return (day.get("day"), symbol) in self._stops
        return self.db.execute("SELECT 1 FROM risk_stops WHERE day=? AND symbol=?",
                               (day.get("day"), symbol)).fetchone() is not None

    @staticmethod
    def _pullback(technical, price):
        if not isinstance(technical, dict) or technical.get("data_ready") is not True:
            return None
        fast, slow = _positive(technical.get("ema20")), _positive(technical.get("ema50"))
        rsi, momentum = technical.get("rsi14"), technical.get("momentum20")
        if not fast or not slow or any(isinstance(v, bool) or not isinstance(v, (int, float))
                                       or not math.isfinite(v) for v in (rsi, momentum)):
            return None
        if fast > slow and slow <= price <= fast and 40 <= rsi <= 55 and momentum > 0:
            return (f"눌림목 매수: 상승 추세(EMA20 {fast:,.0f} > EMA50 {slow:,.0f}) 안에서 현재가 {price:,}원, "
                    f"RSI14={rsi:.1f}, 20봉 모멘텀={momentum:.2%}")
        return None

    def review(self, symbol, action, price, entry_price, day, technical=None, held=False):
        """종목 판단을 검토합니다. entry_price는 보유 중일 때만 넘깁니다."""
        def result(new_action, trigger, reason, **extra):
            return {"action": new_action, "trigger": trigger, "tag": f"{self.tag}:{trigger}",
                    "reason": reason, **extra}

        entry = _positive(entry_price)
        if self.stop_loss and entry and price <= entry * (1 - self.stop_loss):
            return result("SELL", "STOP_LOSS", f"손절: 평균 매입가 {entry:,.0f}원 대비 {price / entry - 1:.1%}",
                          entry_price=entry)
        if action == "SELL":
            return {"action": action, "trigger": None, "tag": None}
        halted, stopped = day.get("buy_halted"), self._stopped(symbol, day)
        if action == "BUY" and halted:
            return result("HOLD", "DAILY_LOSS_LIMIT",
                          f"일일 손실 제한: 당일 기준 자산 대비 {day['daily_return']:.1%}, 신규 매수 중단")
        if action == "BUY" and stopped:
            return result("HOLD", "REENTRY_BLOCK", "당일 손절한 종목: 재매수 보류")
        if action == "HOLD" and self.pullback_buy and not held and not halted and not stopped:
            reason = self._pullback(technical, price)
            if reason:
                return result("BUY", "PULLBACK_BUY", reason)
        return {"action": action, "trigger": None, "tag": None}


def main():
    from .config import get_settings
    path = get_settings().db_path
    if not Path(path).exists():
        raise SystemExit(f"기록 없음: {path}")
    db = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    days = db.execute("SELECT day, start_equity, halted FROM risk_days ORDER BY day DESC LIMIT 5").fetchall() \
        if "risk_days" in tables else []
    tagged = "tag" in {r[1] for r in db.execute("PRAGMA table_info(orders)")}
    orders = db.execute("SELECT at, symbol, side, quantity, price, status, tag FROM orders "
                        "WHERE tag IS NOT NULL ORDER BY id DESC LIMIT 50").fetchall() if tagged else []
    print(json.dumps({
        "days": [{"day": d, "start_equity": e, "buy_halted": bool(h)} for d, e, h in days],
        "tagged_orders": [dict(zip(("at", "symbol", "side", "quantity", "price", "status", "tag"), row))
                          for row in orders]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
