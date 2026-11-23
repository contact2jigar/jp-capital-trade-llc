"""Framework 3.0 BOT — Alert ONLY on:
  1. Lower BB touch on any Core/Growth/Spec watchlist stock
  2. VIX ≥ 18 (approaching 20 ammunition trigger)

No more GTC/NEW CSP/Friday CC alerts. Clean signal only.
Data: Robinhood real-time via rh_quote.py.
Alerts: iMessage via notify.py.
"""
from __future__ import annotations
import sys, json, hashlib
from pathlib import Path
from datetime import datetime, date, time as dtime
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from bot import notify             # noqa: E402
from bot.rh_quote import get_prices  # noqa: E402
import json, urllib.request, urllib.parse, ssl

try:
    import certifi
    _SSL = ssl.create_default_context(cafile=certifi.where())
except Exception:
    _SSL = ssl._create_unverified_context()

_TG_CFG = json.load(open("/Users/jigarpatel/Documents/StreamLitApp/wheel-telegram/config.json"))
_TG_TOKEN = _TG_CFG["telegram_token"]
_TG_CHAT = _TG_CFG["telegram_chat_id"]


def telegram(text: str) -> bool:
    """Send to Telegram @ Jigar / JP WheelEngine bot."""
    try:
        url = f"https://api.telegram.org/bot{_TG_TOKEN}/sendMessage"
        data = urllib.parse.urlencode({"chat_id": _TG_CHAT, "text": text}).encode()
        req = urllib.request.Request(url, data=data)
        urllib.request.urlopen(req, context=_SSL, timeout=10)
        return True
    except Exception:
        return False

STATE = HERE / "state_v3.json"
LOG   = HERE / "bot_v3.log"
ET    = ZoneInfo("America/New_York")
OPEN_AT, CLOSE_AT = dtime(10, 0), dtime(15, 55)
VIX_ALERT_THRESHOLD = 18.0

# Jigar's watchlist — 37 names (per TradeRadar sheet Oct 14 2026)
WATCHLIST = [
    # Index (2) — skip BB alerts, no CSP available
    "QQQ", "SPY",
    # Core (10)
    "AAPL", "AMZN", "AVGO", "CAT", "COST", "GOOGL", "META", "MSFT", "NVDA", "TSLA",
    # Growth (25)
    "AMAT", "AMD", "ARM", "BE", "CLS", "COHR", "CRDO", "CRWD", "DOCN", "DRAM",
    "FTNT", "GLW", "GNRC", "LRCX", "ON", "PLTR", "QCOM", "TSEM", "VRT", "WDC",
    "COIN", "CRCL", "HOOD", "INTC", "IREN", "SPCX", "TQQQ",
]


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


def send_alert(msg: str, state: dict) -> bool:
    """Fire one alert if not already sent today. Returns True if sent."""
    key = alert_key(msg)
    if already_sent_today(key, state):
        return False
    telegram(f"🎯 BOT 3.0 · {msg}")
    mark_sent(key, msg, state)
    return True


def compute_bollinger(prices: list[float], period: int = 20, std_dev: float = 2.0):
    """Simple BB(20,2). Returns (lower, mid, upper) or (None, None, None)."""
    if len(prices) < period:
        return None, None, None
    recent = prices[-period:]
    mid = sum(recent) / period
    variance = sum((p - mid) ** 2 for p in recent) / period
    sd = variance ** 0.5
    return (mid - std_dev * sd, mid, mid + std_dev * sd)


def fetch_history(ticker: str, days: int = 25) -> list[float]:
    """Pull last N daily closes from RH for BB calc."""
    import robin_stocks.robinhood as rh
    try:
        data = rh.get_stock_historicals(ticker, interval="day", span="month", bounds="regular")
        if not data:
            return []
        closes = [float(d.get("close_price") or 0) for d in data if d.get("close_price")]
        return closes[-days:]
    except Exception:
        return []


def job_lower_bb_touch(state: dict) -> int:
    """Alert on any watchlist stock touching lower BB — BUNDLED single message."""
    hits = []
    live_prices = get_prices(WATCHLIST)
    for ticker in WATCHLIST:
        spot = live_prices.get(ticker)
        if not spot:
            continue
        history = fetch_history(ticker)
        lower, mid, upper = compute_bollinger(history)
        if lower is None:
            continue
        # Touch = spot within 1% of lower BB or below
        if spot <= lower * 1.01:
            key = f"BB::{ticker}"
            if already_sent_today(key, state):
                continue
            hits.append((ticker, spot, lower))
            mark_sent(key, f"{ticker} {spot:.2f}", state)
            log(f"BB alert: {ticker} spot {spot:.2f} <= lower {lower:.2f}")

    if hits:
        lines = [f"• {t} ${s:.2f} (BB ${l:.2f})" for t, s, l in hits]
        bundle = f"🎯 BOT 3.0 · LOWER BB TOUCH ({len(hits)})\n" + "\n".join(lines)
        telegram(bundle)
    return len(hits)


def job_vix_threshold(state: dict) -> int:
    """Alert when VIX ≥ 18."""
    import robin_stocks.robinhood as rh
    try:
        # RH doesn't quote ^VIX reliably — go straight to yfinance
        import yfinance as yf
        vix = float(yf.Ticker("^VIX").fast_info.last_price or 0)
        if vix >= VIX_ALERT_THRESHOLD:
            key = "VIX::daily"
            if already_sent_today(key, state):
                return 0
            msg = f"VIX ALERT · VIX {vix:.2f} ≥ {VIX_ALERT_THRESHOLD} — ammunition zone approaching"
            telegram(f"🎯 BOT 3.0 · {msg}")
            mark_sent(key, msg, state)
            log(f"VIX alert: {vix:.2f}")
            return 1
    except Exception as e:
        log(f"VIX fetch failed: {e}")
    return 0


def main():
    if not market_open():
        log("market closed, skip")
        return
    state = load_state()
    bb_count = job_lower_bb_touch(state)
    vix_count = job_vix_threshold(state)
    state["_heartbeat"] = {
        "at": datetime.now(ET).isoformat(),
        "bb_alerts": bb_count,
        "vix_alerts": vix_count,
    }
    save_state(state)
    log(f"run complete — BB:{bb_count} VIX:{vix_count}")


if __name__ == "__main__":
    main()
