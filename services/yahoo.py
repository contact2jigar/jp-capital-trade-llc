"""Yahoo Finance — THE single door for all Yahoo data.

Every page pulls price/history/fundamentals/earnings through these functions.
Change the source once here, the whole app follows. Caching lives inline.

Functions return plain types (float / DataFrame / dict / date) — no Streamlit
in the return values, so logic/ and tests/ can call them too.
"""

from __future__ import annotations

import datetime as dt

import pandas as pd

from services.cache import TTL, cached


@cached(TTL["price"])
def get_price(ticker: str) -> float | None:
    """Latest regular-session price. None if unavailable."""
    try:
        import yfinance as yf
        fi = yf.Ticker(ticker).fast_info
        px = fi.get("last_price") if isinstance(fi, dict) else fi.last_price
        return float(px) if px else None
    except Exception:
        return None


@cached(TTL["history"])
def get_history(ticker: str, period: str = "6mo", interval: str = "1d",
                auto_adjust: bool = True) -> pd.DataFrame:
    """OHLCV history. Columns: Open High Low Close Volume, DatetimeIndex.
    Empty DataFrame on failure. auto_adjust=False keeps raw (unadjusted) OHLC —
    needed where volume/candle analysis must match the broker's tape."""
    try:
        import yfinance as yf
        df = yf.Ticker(ticker).history(period=period, interval=interval,
                                       auto_adjust=auto_adjust)
        return df if df is not None else pd.DataFrame()
    except Exception:
        return pd.DataFrame()


@cached(TTL["price"])
def market_context() -> dict:
    """Live VIX + SPY 100-day regime for the Monitor Board header.
    {vix, vix_chg, spy, sma100, trend}. Empty values on failure (caller falls
    back to the sheet). Trend = SPY vs its ~100-calendar-day average (2-state)."""
    out = {"vix": None, "vix_chg": None, "spy": None, "sma100": None, "trend": None}
    try:
        vh = get_history("^VIX", period="1mo")
        if not vh.empty:
            closes = vh["Close"].dropna()
            out["vix"] = float(closes.iloc[-1])
            if len(closes) >= 2 and closes.iloc[-2]:
                out["vix_chg"] = float(closes.iloc[-1] / closes.iloc[-2] - 1)
        sh = get_history("SPY", period="8mo")
        if not sh.empty:
            c = sh["Close"].dropna()
            out["spy"] = float(c.iloc[-1])
            cutoff = c.index.max() - pd.Timedelta(days=100)
            win = c[c.index >= cutoff]
            out["sma100"] = float(win.mean()) if len(win) else float(c.tail(70).mean())
            if out["sma100"]:
                out["trend"] = "Uptrend" if out["spy"] > out["sma100"] else "Downtrend"
    except Exception:
        pass
    return out


def _market_session() -> str:
    """Which US-equity session we're in (ET): 'open' (weekday 09:30–16:00),
    'preopen' (weekday 00:00–09:30 — overnight/pre-open), else 'afterhours'
    (weekday ≥16:00, or weekend)."""
    try:
        from zoneinfo import ZoneInfo
        now = dt.datetime.now(ZoneInfo("America/New_York"))
    except Exception:
        return "afterhours"
    if now.weekday() >= 5:                                  # Sat/Sun
        return "afterhours"
    t = now.hour * 60 + now.minute
    if 570 <= t < 960:                                      # 9:30 → 16:00 ET
        return "open"
    if t < 570:                                             # 00:00 → 9:30 ET
        return "preopen"
    return "afterhours"                                     # 16:00 → 24:00 ET


def _daily_chg(sym: str) -> tuple[float, float] | None:
    """(last_close, fractional change) from the last two DAILY closes — reliable, matches
    the regular-session % you see on Yahoo. `fast_info.previous_close` is unreliable (can be
    two sessions stale), so we never use it for the % here. Fallback when the chart API fails."""
    try:
        import yfinance as yf
        h = yf.Ticker(sym).history(period="5d")
        closes = [float(x) for x in h["Close"].tolist() if x == x]   # drop NaN
        if len(closes) >= 2 and closes[-2]:
            return closes[-1], closes[-1] / closes[-2] - 1
    except Exception:
        pass
    return None


def _chart_quote(sym: str) -> dict | None:
    """Yahoo chart API (incl. pre/post) → the regular price, the prior close, and the latest
    extended-hours (post- or pre-market) move vs the regular close. Mirrors the iPhone
    MarketData.quote(). Returns {price, prev, ah, ah_pre} or None.
    `ah` is a fraction (e.g. +0.0005) or None when there's no extended print yet."""
    try:
        import requests
        from urllib.parse import quote as _q
        url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{_q(sym)}"
               "?includePrePost=true&interval=5m&range=1d")
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=12)
        res = (r.json().get("chart", {}).get("result") or [None])[0]
        if not res:
            return None
        meta = res.get("meta", {}) or {}
        price = meta.get("regularMarketPrice")
        if not price or price <= 0:
            return None
        prev = meta.get("chartPreviousClose") or meta.get("previousClose") or price
        ah, ah_pre = None, False
        reg_time = meta.get("regularMarketTime")
        reg_start = (((meta.get("currentTradingPeriod") or {}).get("regular") or {}).get("start"))
        ts = res.get("timestamp") or []
        closes = (((res.get("indicators") or {}).get("quote") or [{}])[0].get("close")) or []
        if reg_time and ts and closes:
            n = min(len(ts), len(closes))
            for i in range(n - 1, -1, -1):
                if ts[i] > reg_time + 60 and isinstance(closes[i], (int, float)):
                    ah = closes[i] / price - 1
                    ah_pre = bool(reg_start and ts[i] < reg_start)
                    break
        return {"price": float(price), "prev": float(prev), "ah": ah, "ah_pre": ah_pre}
    except Exception:
        return None


@cached(TTL["price"])
def index_quotes() -> dict:
    """SPY & QQQ for the market strip, session-aware (Jigar Dec 9):
      • cash hours (09:30–16:00) and after-hours (≥16:00) → the ETF's regular-session % change
        (matches Yahoo — e.g. QQQ +0.61%), PLUS the after-hours move as `ah` (· AH chip);
      • pre-open (00:00–09:30) → the index future (ES=F / NQ=F) so the morning read shows where
        the market is pointing (marked ·fut).
    Each value: {px, chg, fut, ah?, ah_pre?} — chg/ah fractions; fut True only pre-open.
    {} on total failure so the caller can hide the chips."""
    session = _market_session()
    use_fut = session == "preopen"
    out: dict = {}
    if use_fut:
        for label, sym in {"SPY": "ES=F", "QQQ": "NQ=F"}.items():
            cq = _chart_quote(sym)
            if cq and cq["prev"]:
                out[label] = {"px": cq["price"], "chg": cq["price"] / cq["prev"] - 1, "fut": True}
            else:
                dc = _daily_chg(sym)
                if dc:
                    out[label] = {"px": dc[0], "chg": dc[1], "fut": True}
    else:
        for label, sym in {"SPY": "SPY", "QQQ": "QQQ"}.items():
            cq = _chart_quote(sym)
            if cq and cq["prev"]:
                d = {"px": cq["price"], "chg": cq["price"] / cq["prev"] - 1, "fut": False}
                if cq["ah"] is not None:
                    d["ah"] = cq["ah"]; d["ah_pre"] = cq["ah_pre"]
                out[label] = d
            else:
                dc = _daily_chg(sym)
                if dc:
                    out[label] = {"px": dc[0], "chg": dc[1], "fut": False}
    return out


@cached(TTL["fundamentals"])
def get_fundamentals(ticker: str) -> dict:
    """Company fundamentals (PE, margins, cash, etc.). {} on failure."""
    try:
        import yfinance as yf
        return dict(yf.Ticker(ticker).info or {})
    except Exception:
        return {}


@cached(TTL["earnings"])
def get_earnings_dates(ticker: str, limit: int = 24) -> list:
    """Past + upcoming earnings dates (list of date), newest-sorted ascending.
    [] on failure."""
    try:
        import yfinance as yf
        edf = yf.Ticker(ticker).get_earnings_dates(limit=limit)
        if edf is None or edf.empty:
            return []
        idx = edf.index
        try:
            idx = idx.tz_localize(None)
        except (TypeError, AttributeError):
            try:
                idx = idx.tz_convert(None)
            except (TypeError, AttributeError):
                pass
        return sorted(d.date() if hasattr(d, "date") else d for d in idx)
    except Exception:
        return []


@cached(TTL["fundamentals"])
def get_atm_iv(ticker: str, price: float) -> float | None:
    """At-the-money implied vol (annualized %) from the nearest expiry's calls.
    A free proxy for a name's current IV. None if no chain / on failure."""
    import math
    if price is None or not (isinstance(price, (int, float)) and math.isfinite(price)) or price <= 0:
        return None      # a bad price breaks ATM selection → skip rather than return garbage
    try:
        import yfinance as yf
        tk = yf.Ticker(ticker)
        exps = tk.options
        if not exps:
            return None
        calls = tk.option_chain(exps[0]).calls
        if calls is None or calls.empty:
            return None
        atm = calls.assign(_d=(calls["strike"] - price).abs()).sort_values("_d")
        iv = float(atm.iloc[0]["impliedVolatility"])
        return iv * 100 if iv else None
    except Exception:
        return None


@cached(TTL["earnings"])
def get_earnings_date(ticker: str) -> dt.date | None:
    """NEXT (today-or-future) earnings date, or None.

    yfinance's `calendar` often reports the LAST reported earnings, not the next one
    (e.g. a date 30 days in the past). A stale past date read as the next earnings is
    dangerous — the board would call a name 'clear' when it could report inside the
    holding window — so a past date is rejected and we fall back to the dated list
    (which carries upcoming dates). None means genuinely unknown, not 'no earnings'."""
    today = dt.date.today()
    cand = None
    try:
        import yfinance as yf
        cal = yf.Ticker(ticker).calendar
        val = None
        if isinstance(cal, dict):
            val = cal.get("Earnings Date")
            if isinstance(val, (list, tuple)) and val:
                val = val[0]
        elif hasattr(cal, "loc") and "Earnings Date" in getattr(cal, "index", []):
            val = cal.loc["Earnings Date"][0]
        if val:
            cand = pd.to_datetime(val).date()
    except Exception:
        cand = None
    if cand and cand >= today:
        return cand
    # calendar missing or stale (past) → first future date from the dated list
    try:
        for d in get_earnings_dates(ticker):            # sorted ascending
            if d >= today:
                return d
    except Exception:
        pass
    return None


@cached(TTL["fundamentals"])
def fear_greed() -> dict | None:
    """CNN Fear & Greed Index — current score (0-100) + rating. Unofficial CNN JSON
    endpoint (needs a browser UA); returns None on any failure so callers can hide it."""
    try:
        import requests
        h = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
             "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"}
        r = requests.get("https://production.dataviz.cnn.io/index/fearandgreed/graphdata",
                         headers=h, timeout=6)
        d = r.json()["fear_and_greed"]
        return {"score": round(float(d["score"])), "rating": str(d.get("rating", "")).title()}
    except Exception:
        return None
