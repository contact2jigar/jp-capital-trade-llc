"""Framework 2.0 BOT — RH real-time data, 3 alert jobs.
Replaces old scan.py + hunt.py. ALERTS ONLY, NEVER places orders.

Jobs:
  1. GTC-for-CSP      — alert when short put reaches ladder target
  2. NEW CSP          — alert when candidate passes LOCKS + fires a setup
  3. Friday CC refresh — Fridays only, OTM CCs expiring today

Data: Robinhood live quotes via rh_quote.py (no Yahoo).
Alerts: iMessage to self via notify.py.
"""
from __future__ import annotations
import sys, json, hashlib
from pathlib import Path
from datetime import datetime, date, time as dtime
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from services import gsheet            # noqa: E402
from bot import notify                 # noqa: E402
from bot import bot_v2                 # noqa: E402

STATE = HERE / "state_v2.json"
LOG   = HERE / "bot_v2.log"
ET    = ZoneInfo("America/New_York")
OPEN_AT, CLOSE_AT = dtime(10, 0), dtime(15, 55)


def log(msg: str) -> None:
    with LOG.open("a") as f:
        f.write(f"{datetime.now(ET):%Y-%m-%d %H:%M:%S} {msg}\n")


def market_open() -> bool:
    n = datetime.now(ET)
    return n.weekday() < 5 and OPEN_AT <= n.time() <= CLOSE_AT


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text()) if STATE.exists() else {}
    except Exception:
        return {}


def save_state(s: dict) -> None:
    STATE.write_text(json.dumps(s, indent=2, default=str))


def alert_key(msg: str) -> str:
    return hashlib.md5(msg.encode()).hexdigest()[:10]


def already_sent_today(key: str, state: dict) -> bool:
    today = date.today().isoformat()
    rec = state.get(key)
    return bool(rec and rec.get("day") == today)


def mark_sent(key: str, msg: str, state: dict) -> None:
    state[key] = {"day": date.today().isoformat(), "msg": msg[:140]}


def load_positions_from_sheet() -> list[dict]:
    """Pull open CSP/CC positions from TradeLog (sheet column names)."""
    try:
        tl = gsheet.tradelog()
        tl.columns = [str(c).strip() for c in tl.columns]
        op = tl[tl["Status"].astype(str).str.upper().str.startswith("OPEN")]
        op = op[op["Opt Typ"].astype(str).str.upper().isin(["PUT", "CALL"])]
    except Exception as e:
        log(f"sheet read failed: {e}")
        return []

    positions, today = [], date.today()
    for _, r in op.iterrows():
        try:
            exp_str = str(r.get("Exp Date", "")).strip()
            exp = None
            for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
                try:
                    exp = datetime.strptime(exp_str, fmt).date()
                    break
                except Exception:
                    pass
            if exp is None:
                continue
            dte = (exp - today).days
            if dte < 0:
                continue
            qty = int(float(r.get("Qty", -1) or -1))
            positions.append({
                "ticker": str(r["Stock"]).strip().upper(),
                "type":   str(r["Opt Typ"]).strip().upper(),
                "qty":    qty if qty < 0 else -abs(qty),
                "strike": float(r["Strike Price"]),
                "expiry": exp.isoformat(),
                "cost_basis":      float(r.get("Init Prem", 0) or 0),
                "current_price":   0.0,
                "dte":             dte,
                "account":         str(r.get("Account", "")).strip(),
                "underlying_price": 0.0,
            })
        except Exception:
            continue
    return positions


def load_candidates() -> list[dict]:
    """Reuse WheelEngine's own scanner (ui.pages.csp_scanner), then map to
    Framework 2.0 bot format. One source of truth = same results as the tool."""
    try:
        from bot.hunt import run_hunt
        payload = run_hunt()
        rows = payload.get("rows") or []
    except Exception as e:
        log(f"candidate hunt failed: {e}")
        return []

    # Scanner already evaluated all gates — if row is tradable+go, it passed.
    # Alert directly, skip bot_v2.pass_locks (which uses stricter 2.0 off-high).
    alerts_direct = []
    for r in rows:
        if not (r.get("tradable") and r.get("go")):
            continue
        alerts_direct.append(
            f"NEW CSP: {r['ticker']} ${r.get('strike')} {r.get('expiry')} — "
            f"{r.get('setup')} · AOR {r.get('aor')}% · {r.get('best', '?')} · GO"
        )
    # push directly to iMessage queue
    for msg in alerts_direct:
        _emit_alert(msg)

    out = []
    for r in rows:
        if not r.get("tradable") or not r.get("go"):
            continue
        setup_name = str(r.get("setup", "")).strip().lower()
        setup_tag = (
            "IV_DROP_2DAY"     if "iv drop 2" in setup_name else
            "IV_DROP_APPROACH" if "approach"   in setup_name else
            "IV_DROP_FULL"     if "iv drop"    in setup_name else
            "QUALITY_PULLBACK" if "quality"    in setup_name else
            "REVERSAL"         if "reversal"   in setup_name else
            "DEEP_VALUE"       if "deep"       in setup_name else
            "MID_BAND"         if "mid"        in setup_name else
            "50_SMA_RECLAIM"   if "sma"        in setup_name else
            None
        )
        try:
            rsi_v = float(r.get("rsi") or 50)
        except Exception:
            rsi_v = 50
        bb_raw = str(r.get("bb") or "").upper()
        bb_v = "UPPER" if "UPPER" in bb_raw else ("LOWER" if "LOWER" in bb_raw else "MID")
        off_v = float(r.get("offhigh") or 0) / 100.0

        out.append({
            "ticker":   r["ticker"],
            "strike":   r.get("strike"),
            "expiry":   r.get("expiry"),
            "premium":  r.get("prem"),
            "aor":      r.get("aor"),
            "setup_name": setup_tag,
            "best":     r.get("best"),
            "why":      r.get("why", ""),
            # fields pass_locks + fires_setup expect
            "rsi":      rsi_v,
            "bb":       bb_v,
            "off_high_pct": off_v,
            "day_change": float(r.get("chg") or 0),
            "iv":       float(r.get("iv") or 0),
            "cap_breach": not bool(r.get("room_ok", True)),
            "breaker_freeze": False,
            "duplicate_or_weekly_breach": False,
            "earnings_inside": not bool(r.get("earn_ok", True)),
            "two_day_drop": None,
            "lower_bb_touched": False,
            "green_close": False,
            "candle_below_lower_bb": False,
            "quality_pullback": "quality" in setup_name,
            "sma50_reclaim": False,
        })
    return out


def _emit_alert(msg: str) -> None:
    """Fire one alert, respecting daily dedup. Used by direct-scanner path."""
    state = load_state()
    key = alert_key(msg)
    if already_sent_today(key, state):
        return
    notify.imessage(f"🎯 BOT 2.0 · {msg}")
    mark_sent(key, msg, state)
    save_state(state)


def send_alerts(alerts: list[str]) -> None:
    state = load_state()
    sent = 0
    for a in alerts:
        key = alert_key(a)
        if already_sent_today(key, state):
            continue
        notify.imessage(f"🎯 BOT 2.0 · {a}")
        mark_sent(key, a, state)
        sent += 1
    state["_heartbeat"] = {"at": datetime.now(ET).isoformat(), "sent": sent}
    save_state(state)
    log(f"run complete — {len(alerts)} alerts, {sent} new")


def main():
    if not market_open():
        log("market closed, skip")
        return
    positions  = load_positions_from_sheet()
    candidates = load_candidates()
    log(f"loaded {len(positions)} positions, {len(candidates)} candidates")
    alerts = bot_v2.run_bot(positions, candidates)
    if alerts:
        send_alerts(alerts)
    else:
        state = load_state()
        state["_heartbeat"] = {"at": datetime.now(ET).isoformat(), "sent": 0}
        save_state(state)
        log("run complete — 0 alerts")


if __name__ == "__main__":
    main()
