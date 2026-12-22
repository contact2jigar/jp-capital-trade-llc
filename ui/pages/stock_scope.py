"""Stock Scope — chart (HM+20) + drill-down of how a ticker has moved.

Pick a ticker (QQQ / SPY / any name). Top: the real HM+20 chart — candlesticks,
Bollinger band, BUY/SELL signal markers, HM+20 and RSI(14) panels, pan/scroll into
the past. Below: an expandable Year → Month → Week table (current + last 3 years),
each row's % change with the RSI(14) and BB band at the end of that period.
"""

from __future__ import annotations

import datetime as dt

import pandas as pd
import streamlit as st

from services import gsheet
from services.cache import TTL, cached


# ── data ─────────────────────────────────────────────────────────────────────
@cached(TTL["history"])
def _bars(ticker: str) -> pd.DataFrame | None:
    """~5y daily OHLC from Yahoo. DatetimeIndex + open/high/low/close."""
    import certifi
    import requests
    sym = ticker.strip().upper()
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=5y&interval=1d"
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"},
                         verify=certifi.where(), timeout=15)
        if r.status_code != 200:
            return None
        res = r.json()["chart"]["result"][0]
        ts = res["timestamp"]
        q = res["indicators"]["quote"][0]
        rows = [(dt.datetime.utcfromtimestamp(t).date(), o, h, l, c)
                for t, o, h, l, c in zip(ts, q["open"], q["high"], q["low"], q["close"])
                if c is not None and o is not None]
        if len(rows) < 40:
            return None
        df = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close"])
        df.index = pd.DatetimeIndex(df["date"])
        return df[["open", "high", "low", "close"]]
    except Exception:
        return None


# ── indicator math (list-based; mirrors the iPhone engine) ────────────────────
def _wilder(c: list, n: int) -> list:
    out = [None] * len(c)
    if len(c) <= n:
        return out
    a = 1.0 / n; ag = al = 0.0
    for i in range(1, len(c)):
        d = c[i] - c[i - 1]; g = max(d, 0.0); l = max(-d, 0.0)
        if i == 1: ag, al = g, l
        else: ag = a * g + (1 - a) * ag; al = a * l + (1 - a) * al
        if i >= n:
            out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def _ema_af(x: list, span: int) -> list:
    a = 2.0 / (span + 1); out = [None] * len(x); prev = None
    for i, v in enumerate(x):
        if v is None: continue
        prev = v if prev is None else a * v + (1 - a) * prev
        out[i] = prev
    return out


def _wma(x: list, p: int) -> list:
    out = [None] * len(x); ws = p * (p + 1) / 2
    for i in range(p - 1, len(x)):
        acc = 0.0; ok = True
        for k in range(p):
            v = x[i - p + 1 + k]
            if v is None: ok = False; break
            acc += v * (k + 1)
        if ok: out[i] = acc / ws
    return out


def _indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    c = df["close"]
    # RSI(14) + Bollinger(20,2) for the drill-down + BB overlay
    delta = c.diff()
    ag = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    al = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    df["rsi"] = (100 - 100 / (1 + ag / al.replace(0, float("nan")))).fillna(100.0)
    ma = c.rolling(20).mean(); sd = c.rolling(20).std(ddof=0)
    df["bb_up"] = ma + 2 * sd; df["bb_mid"] = ma; df["bb_lo"] = ma - 2 * sd
    width = df["bb_up"] - df["bb_lo"]
    df["pctb"] = ((c - df["bb_lo"]) / width).where(width > 0)

    # HM+20 — RSI(9) / EMA3(RSI9) / WMA21(RSI9) → gold (BUY) / red (SELL)
    closes = c.tolist()
    r9 = _wilder(closes, 9); e3 = _ema_af(r9, 3); w21 = _wma(r9, 21)
    df["hm_rsi9"] = r9; df["hm_ema3"] = e3; df["hm_wma21"] = w21
    n = len(closes)
    rg = [False] * n; rr = [False] * n
    for i in range(1, n):
        if None in (r9[i], e3[i], w21[i], r9[i - 1], e3[i - 1]):
            continue
        wmaBelow = w21[i] < r9[i] and w21[i] < e3[i]
        gap = min(r9[i], e3[i]) - w21[i]
        deep = w21[i] < 45 and gap >= 8
        mid = 45 <= w21[i] < 65 and gap >= 5
        rising = r9[i] > r9[i - 1] and e3[i] > e3[i - 1]
        rg[i] = wmaBelow and (deep or mid) and rising
        rr[i] = (w21[i] > r9[i] and w21[i] > e3[i]) and (e3[i] < e3[i - 1])
    buy = [False] * n; sell = [False] * n; state = "NONE"
    for i in range(n):
        if rr[i] and state != "RED": sell[i] = True; state = "RED"
        elif rg[i] and state != "GOLD": buy[i] = True; state = "GOLD"
    df["buy"] = buy; df["sell"] = sell
    return df


def _bb_label(pctb) -> str:
    if pctb is None or pd.isna(pctb): return "—"
    return "Lower" if pctb <= 0.20 else ("Upper" if pctb >= 0.80 else "Mid")


# icon + short label per pattern, and its direction. Top-4 each side (Jigar's final list):
# 3 reversals + 1 continuation. Bullish = green chip, bearish = red chip.
_CANDLE_CHIP = {
    # bullish
    "Bull Engulf":   "🟢 Engulf",
    "Hammer":        "🔨 Hammer",
    "Morning Star":  "⭐ Morning",
    "Rising Three":  "📈 Rising 3",
    # bearish
    "Bear Engulf":   "🔴 Engulf",
    "Shooting Star": "💫 Shoot",
    "Evening Star":  "🌇 Evening",
    "Falling Three": "📉 Falling 3",
}
_CANDLE_DIR = {
    "Bull Engulf": "bull", "Hammer": "bull", "Morning Star": "bull", "Rising Three": "bull",
    "Bear Engulf": "bear", "Shooting Star": "bear", "Evening Star": "bear", "Falling Three": "bear",
}
# Short READABLE text token for the narrow CDL column (replaces cryptic emojis; name on hover).
# Direction arrows on Engulf distinguish bull/bear; color still carries the rest.
_CANDLE_TOKEN = {
    "Bull Engulf": "Eng↑", "Hammer": "Ham", "Morning Star": "Morn", "Rising Three": "R3",
    "Bear Engulf": "Eng↓", "Shooting Star": "Shot", "Evening Star": "Eve", "Falling Three": "F3",
}


def _candle_pattern(df: pd.DataFrame | None):
    """Candle signal on the latest daily bar → (label, direction) or None.
    Bullish (green): Bull Engulf › Hammer › Morning Star (reversals, prior down leg) › Rising Three
    Methods (continuation). Bearish (red): Bear Engulf › Shooting Star › Evening Star (reversals,
    prior up leg) › Falling Three Methods (continuation). Reversals gate on the prior leg; the Three
    Methods are 5-candle continuations (big candle, 3 small counter-candles contained in its range,
    big candle again in the trend direction)."""
    if df is None or len(df) < 6:
        return None
    o = df["open"].values; h = df["high"].values
    l = df["low"].values; c = df["close"].values
    i = len(c) - 1
    H, L, O, C = h[i], l[i], o[i], c[i]
    if H - L <= 0:
        return None
    O1, C1 = o[i - 1], c[i - 1]
    O2, C2 = o[i - 2], c[i - 2]
    body = abs(C - O); up = C > O
    prev_body = abs(C1 - O1)
    lower = min(O, C) - L; upper = H - max(O, C)
    b1 = abs(C2 - O2)
    prior_down = C1 < c[i - 3]
    prior_up = C1 > c[i - 3]

    # ── BULLISH reversals (prior down leg) ──
    if prior_down:
        if up and C1 < O1 and C >= O1 and O <= C1 and body > prev_body:
            return ("Bull Engulf", "bull")
        if body > 0 and lower >= 2 * body and upper <= body:
            return ("Hammer", "bull")
        if C2 < O2 and prev_body <= 0.5 * b1 and up and C > (O2 + C2) / 2:
            return ("Morning Star", "bull")

    # ── BEARISH reversals (prior up leg) ──
    if prior_up:
        if (not up) and C1 > O1 and C <= O1 and O >= C1 and body > prev_body:
            return ("Bear Engulf", "bear")
        if body > 0 and upper >= 2 * body and lower <= body:
            return ("Shooting Star", "bear")
        if C2 > O2 and prev_body <= 0.5 * b1 and (not up) and C < (O2 + C2) / 2:
            return ("Evening Star", "bear")

    # ── CONTINUATION (5-candle Three Methods) ──
    f = i - 4
    def rng(k): return h[k] - l[k]
    def bdy(k): return abs(c[k] - o[k])
    mids = (i - 3, i - 2, i - 1)
    if rng(f) > 0 and bdy(f) >= 0.5 * rng(f):
        contained = all(bdy(k) < bdy(f) and h[k] <= h[f] and l[k] >= l[f] for k in mids)
        # Rising Three — big green, 3 small contained pull-backs, big green closing above the first
        if (c[f] > o[f] and contained and up and body >= 0.5 * (H - L)
                and C > c[f] and c[i - 1] <= c[i - 3]):
            return ("Rising Three", "bull")
        # Falling Three — big red, 3 small contained bounces, big red closing below the first
        if (c[f] < o[f] and contained and (not up) and body >= 0.5 * (H - L)
                and C < c[f] and c[i - 1] >= c[i - 3]):
            return ("Falling Three", "bear")
    return None


@st.cache_data(ttl=900, show_spinner=False)
def _weekly_stoch(df: pd.DataFrame, k_len: int = 14, k_smooth: int = 3) -> tuple[float | None, str]:
    """WEEKLY stochastic (14,3,3 slow) from daily OHLC → (%K, state). The "buy the dip" trigger:
    %K beaten down (<20) then crosses back ABOVE 20 pointing up = 'green'. Matches TradingView
    default + the iPhone Signals.swift port (ISO weeks, W-FRI anchor)."""
    try:
        wk = df.resample("W-FRI").agg({"high": "max", "low": "min", "close": "last"}).dropna()
        if len(wk) < 18:
            return None, "neutral"
        ll = wk["low"].rolling(k_len).min()
        hh = wk["high"].rolling(k_len).max()
        rng = (hh - ll).replace(0, pd.NA)
        fast_k = (wk["close"] - ll) / rng * 100
        slow_k = fast_k.rolling(k_smooth).mean().dropna()
        if len(slow_k) < 2:
            return None, "neutral"
        kl = float(slow_k.iloc[-1])
        rising = float(slow_k.iloc[-1]) > float(slow_k.iloc[-2])
        was_beaten = bool((slow_k.iloc[-8:] < 20).any())
        if kl >= 80:
            state = "hot"
        elif kl <= 20:
            state = "oversold"
        elif rising and was_beaten:
            state = "green"
        else:
            state = "neutral"
        return kl, state
    except Exception:
        return None, "neutral"


def ticker_signals(ticker: str) -> dict | None:
    """Compact technical snapshot for one table cell — RSI(14) · BB position · MACD · HM · weekly
    stochastic. Reuses the Scope indicators + the HM state machine; cached 15 min (shared)."""
    df = _bars(ticker)
    if df is None or df.empty:
        return None
    d = _indicators(df)
    last = d.iloc[-1]
    rsi = None if pd.isna(last["rsi"]) else float(last["rsi"])
    bb = _bb_label(last["pctb"])
    cl = d["close"]
    macd = cl.ewm(span=12, adjust=False).mean() - cl.ewm(span=26, adjust=False).mean()
    macd_sig = macd.ewm(span=9, adjust=False).mean()
    macd_up = bool(macd.iloc[-1] >= macd_sig.iloc[-1])
    state, strong, days = "NONE", False, 0
    flips = d.index[(d["buy"]) | (d["sell"])]
    if len(flips):
        lf = flips[-1]
        state = "GOLD" if bool(d.loc[lf, "buy"]) else "RED"
        days = len(d) - 1 - int(d.index.get_loc(lf))
        w = d.loc[lf, "hm_wma21"]
        strong = bool(state == "GOLD" and pd.notna(w) and w < 45)
    # most recent candle pattern within the last 5 completed bars (+ its age in bars + direction)
    candle, candle_dir, candle_age = None, None, None
    for age in range(0, 5):
        idx = len(df) - age
        if idx < 6:
            break
        p = _candle_pattern(df.iloc[:idx])
        if p:
            candle, candle_dir, candle_age = p[0], p[1], age
            break
    stoch_k, stoch_state = _weekly_stoch(df)
    return {"rsi": rsi, "bb": bb, "hm": state, "strong": strong, "days": days,
            "macd_up": macd_up, "candle": candle, "candle_dir": candle_dir, "candle_age": candle_age,
            "stoch_k": stoch_k, "stoch_state": stoch_state}


# ── Fixed lane widths (px) — the header and every row use these so the columns line up
#    vertically. Matches the iPhone SignalsChips layout (BIAS · RSI · BB · MACD · HM · CDL · STO). ──
_SIG_LANES = (("BIAS", 46), ("RSI", 26), ("BB", 34), ("MACD", 30),
              ("HM", 58), ("CDL", 44), ("STO", 42))


def signal_bias(sig: dict) -> str:
    """Net bull/bear read across the six signals → 'BULL' / 'BEAR' / 'MIXED'.
    Bullish: RSI≤35 · BB Lower · MACD up · HM GOLD · bull candle · stoch green/oversold (dip)."""
    net = 0
    r = sig.get("rsi")
    if r is not None:
        net += 1 if r <= 35 else (-1 if r >= 65 else 0)
    bb = sig.get("bb")
    net += 1 if bb == "Lower" else (-1 if bb == "Upper" else 0)
    up = sig.get("macd_up")
    net += 1 if up is True else (-1 if up is False else 0)
    hm = sig.get("hm")
    net += 1 if hm == "GOLD" else (-1 if hm == "RED" else 0)
    cd = sig.get("candle_dir")
    net += 1 if cd == "bull" else (-1 if cd == "bear" else 0)
    ss = sig.get("stoch_state")
    net += 1 if ss in ("green", "oversold") else (-1 if ss == "hot" else 0)
    return "BULL" if net >= 2 else ("BEAR" if net <= -2 else "MIXED")


def signals_header_html(c: dict, show_bias: bool = True) -> str:
    """Header row matching signals_html's lanes — drop in where the old 'RSI·BB·MACD·HM' label went."""
    mut = c["muted"]
    lanes = _SIG_LANES if show_bias else _SIG_LANES[1:]
    cells = "".join(
        f"<span style='display:inline-block;width:{w}px;text-align:center;'>{lbl}</span>"
        for lbl, w in lanes)
    return f"<span style='display:inline-flex;gap:3px;font-size:8.5px;font-weight:700;color:{mut};letter-spacing:.03em;'>{cells}</span>"


def signals_html(c: dict, sig: dict | None, show_bias: bool = True) -> str:
    """One row of the signals column — a leading BULL/MIXED/BEAR verdict pill plus six fixed lanes
    (RSI · BB · MACD · HM · Candle · Stochastic). Fixed lane widths so rows line up vertically. Pass
    a `ticker_signals` dict. Use `signals_header_html` for the matching header."""
    mut = c["muted"]
    lane_w = {k: w for k, w in _SIG_LANES}
    if not sig:
        total = sum(w for _, w in (_SIG_LANES if show_bias else _SIG_LANES[1:])) + 18
        return f"<span style='display:inline-block;width:{total}px;color:{mut};'>—</span>"
    pos, neg, ink = c["pos"], c["neg"], c["text"]
    gold = c.get("gold", "#f5c518")
    amber = c.get("warn", c.get("gold", "#d9822b"))

    def lane(w, inner):
        return f"<span style='display:inline-block;width:{w}px;text-align:center;'>{inner}</span>"

    parts = []
    # BIAS verdict pill
    if show_bias:
        b = signal_bias(sig)
        bcol = pos if b == "BULL" else (neg if b == "BEAR" else mut)
        parts.append(lane(lane_w["BIAS"],
            f"<span style='color:{bcol};font-weight:800;background:{bcol}22;"
            f"padding:1px 6px;border-radius:9px;font-size:9px;'>{b}</span>"))
    # RSI
    r = sig.get("rsi")
    rcol = pos if (r is not None and r <= 35) else neg if (r is not None and r >= 65) else ink
    parts.append(lane(lane_w["RSI"],
        f"<span style='color:{rcol};font-weight:800;'>{r:.0f}</span>" if r is not None else "—"))
    # BB
    bb = sig.get("bb", "—")
    bcol = pos if bb == "Lower" else neg if bb == "Upper" else mut
    bshort = {"Lower": "Low", "Upper": "Up", "Mid": "Mid"}.get(bb, "—")
    parts.append(lane(lane_w["BB"], f"<span style='color:{bcol};font-weight:700;'>{bshort}</span>"))
    # MACD
    up = sig.get("macd_up")
    parts.append(lane(lane_w["MACD"],
        f"<span style='color:{pos if up else neg};font-weight:800;'>{'▲' if up else '▼'}</span>"))
    # HM trend — colored day-count tag
    hm = sig.get("hm", "NONE")
    if hm == "GOLD":
        hcol = gold; hlbl = ("★" if sig.get("strong") else "") + "G"
    elif hm == "RED":
        hcol = neg; hlbl = "R"
    else:
        hcol = mut; hlbl = ""
    if hm in ("GOLD", "RED"):
        hin = (f"<span style='color:{hcol};font-weight:800;background:{hcol}1f;"
               f"padding:1px 4px;border-radius:9px;'>{hlbl} {sig.get('days', 0)}d</span>")
    else:
        hin = f"<span style='color:{mut};'>—</span>"
    parts.append(lane(lane_w["HM"], hin))
    # Candle — short readable text token (full pattern name on hover); green/red tint pill
    cp = sig.get("candle")
    if cp:
        glyph = _CANDLE_TOKEN.get(cp, cp)
        pill = neg if sig.get("candle_dir") == "bear" else pos
        cin = (f"<span title='{cp}' style='color:{pill};font-weight:800;font-size:9px;"
               f"background:{pill}1f;padding:1px 4px;border-radius:7px;'>{glyph}</span>")
    else:
        cin = f"<span style='color:{mut};'>–</span>"
    parts.append(lane(lane_w["CDL"], cin))
    # Weekly stochastic — green pill ⤴ dip-buy · red hot · amber beaten-down · muted neutral
    sk = sig.get("stoch_k")
    if sk is not None:
        kv = int(round(sk)); ss = sig.get("stoch_state", "neutral")
        if ss == "green":
            sin = (f"<span style='color:{pos};font-weight:800;background:{pos}1f;"
                   f"padding:1px 4px;border-radius:9px;'>⤴{kv}</span>")
        elif ss == "hot":
            sin = f"<span style='color:{neg};font-weight:700;'>{kv}↑</span>"
        elif ss == "oversold":
            sin = f"<span style='color:{amber};font-weight:700;'>{kv}↓</span>"
        else:
            sin = f"<span style='color:{mut};'>{kv}</span>"
    else:
        sin = f"<span style='color:{mut};'>—</span>"
    parts.append(lane(lane_w["STO"], sin))

    return (f"<span style='display:inline-flex;gap:3px;align-items:center;"
            f"white-space:nowrap;font-size:11px;'>{''.join(parts)}</span>")


# ── candlestick legend (mini SVG drawings + one-line meanings) ────────────────
def _cndl(cx, bt, bb, wt, wb, color, w=8):
    """One candle: wick line (wt→wb) + body rect (bt→bb). y grows downward."""
    return (f"<line x1='{cx}' y1='{wt}' x2='{cx}' y2='{wb}' stroke='{color}' stroke-width='1.5'/>"
            f"<rect x='{cx-w/2}' y='{bt}' width='{w}' height='{max(bb-bt,2):.0f}' rx='1' fill='{color}'/>")


def candle_legend_html(c: dict) -> str:
    """Two legend tables — Bullish (green chip) and Bearish (red chip) — each with 4 patterns
    (3 reversals + 1 continuation), a mini drawing + a one-line meaning. Pass the signals palette."""
    pos, neg, mut, ink = c["pos"], c["neg"], c["muted"], c["text"]
    panel = c.get("panel", c.get("raised", "#1a1f2b"))
    border = c.get("border", mut)

    def svg(parts):
        return (f"<svg viewBox='0 0 52 56' width='46' height='50' style='flex:none;'>"
                + "".join(parts) + "</svg>")

    # ── bullish drawings ──
    b_engulf  = svg([_cndl(17, 18, 29, 15, 32, neg, 8), _cndl(34, 13, 35, 10, 38, pos, 11)])
    b_hammer  = svg([_cndl(26, 10, 18, 8, 50, pos, 10)])
    b_morning = svg([_cndl(12, 9, 30, 7, 33, neg, 7), _cndl(26, 35, 39, 33, 42, mut, 6),
                     _cndl(40, 16, 35, 13, 38, pos, 7)])
    b_rising  = svg([_cndl(8, 14, 44, 12, 46, pos, 7),
                     _cndl(18, 22, 28, 20, 30, neg, 4), _cndl(26, 26, 32, 24, 34, neg, 4),
                     _cndl(34, 30, 36, 28, 38, neg, 4), _cndl(44, 10, 42, 8, 45, pos, 7)])
    # ── bearish drawings ──
    s_engulf  = svg([_cndl(17, 18, 29, 15, 32, pos, 8), _cndl(34, 13, 35, 10, 38, neg, 11)])
    s_shoot   = svg([_cndl(26, 38, 46, 6, 48, neg, 10)])
    s_evening = svg([_cndl(12, 24, 45, 21, 47, pos, 7), _cndl(26, 13, 17, 11, 20, mut, 6),
                     _cndl(40, 16, 38, 13, 41, neg, 7)])
    s_falling = svg([_cndl(8, 10, 40, 8, 43, neg, 7),
                     _cndl(18, 26, 32, 24, 34, pos, 4), _cndl(26, 22, 28, 20, 30, pos, 4),
                     _cndl(34, 18, 24, 16, 26, pos, 4), _cndl(44, 12, 44, 10, 46, neg, 7)])

    bull_items = [
        (b_engulf,  "🟢 Bull Engulf", "A green body fully swallows the prior red — buyers overwhelm sellers. Strongest buy."),
        (b_hammer,  "🔨 Hammer", "Long lower wick, tiny body — sellers drove it down, buyers slammed it back up. Bottoming tail."),
        (b_morning, "⭐ Morning Star", "Red → small indecision bar → strong green. The classic three-bar bottom."),
        (b_rising,  "📈 Rising Three", "Big green, three small pull-backs contained inside it, then a big green breakout — uptrend resumes, stay in."),
    ]
    bear_items = [
        (s_engulf,  "🔴 Bear Engulf", "A red body fully swallows the prior green — sellers overwhelm buyers. Strongest sell."),
        (s_shoot,   "💫 Shooting Star", "Long upper wick, tiny body at a top — buyers pushed up but got rejected. Topping tail."),
        (s_evening, "🌇 Evening Star", "Green → small indecision bar → strong red. The classic three-bar top."),
        (s_falling, "📉 Falling Three", "Big red, three small bounces contained inside it, then a big red breakdown — downtrend resumes, stay out."),
    ]

    def card(s, name, meaning):
        return (
            f"<div style='flex:1;min-width:210px;display:flex;gap:10px;align-items:center;"
            f"background:{panel};border:1px solid {border};border-radius:8px;padding:8px 10px;'>"
            f"<div style='width:46px;height:50px;display:flex;align-items:center;justify-content:center;'>{s}</div>"
            f"<div style='min-width:0;'>"
            f"<div style='font-weight:800;font-size:12px;color:{ink};margin-bottom:2px;'>{name}</div>"
            f"<div style='font-size:10.5px;line-height:1.35;color:{mut};'>{meaning}</div>"
            f"</div></div>")

    def table(title, accent, note, items):
        cards = "".join(card(*it) for it in items)
        return (
            f"<div style='margin-top:12px;'>"
            f"<div style='font-size:10px;text-transform:uppercase;letter-spacing:.05em;"
            f"font-weight:800;margin-bottom:6px;color:{accent};'>{title} "
            f"<span style='text-transform:none;letter-spacing:0;font-weight:600;color:{mut};'>— {note}</span></div>"
            f"<div style='display:flex;flex-wrap:wrap;gap:8px;'>{cards}</div></div>")

    return (
        f"<div style='font-size:10px;text-transform:uppercase;letter-spacing:.05em;color:{mut};"
        f"font-weight:800;margin-top:12px;'>🕯️ Candle patterns "
        f"<span style='text-transform:none;letter-spacing:0;font-weight:600;'>— the chip in the signals "
        f"column, shown when one fires within the last 5 days</span></div>"
        + table("▲ Bullish · green chip", pos, "3 reversals (off a drop) + Rising Three (uptrend continuation)", bull_items)
        + table("▼ Bearish · red chip", neg, "3 reversals (off a pop) + Falling Three (downtrend continuation)", bear_items))


def _hm_trades(d: pd.DataFrame, mode: str = "strategy", horizon: int = 20,
               years: int = 3) -> list:
    """HM+20 BUY log, two modes:
    • 'strategy' — reproduces the TradingView strategy P&L exactly: BUY -> next SELL,
      each leg FILLED AT THE NEXT BAR'S OPEN (the Pine script's own convention,
      "fill at the next bar's open"). A gold with no later red stays open.
    • 'hold' — each BUY held a FIXED `horizon` of trading days (the SELL is a poor
      whipsaw exit; the real edge is a held horizon = sell a CSP, hold to expiry)."""
    cutoff = d.index[-1] - pd.DateOffset(years=years)
    n = len(d.index)
    idx = d.index
    opens, closes = d["open"].values, d["close"].values
    rsi, pctb = d["rsi"].values, d["pctb"].values
    buys = [i for i in range(n) if bool(d["buy"].iloc[i])]
    trades = []

    if mode == "hold":
        for e in buys:
            if idx[e] < cutoff:
                continue
            xr = e + horizon
            is_open = xr > n - 1
            x = min(xr, n - 1)
            trades.append({"entry": idx[e], "ep": float(closes[e]), "rsi": rsi[e],
                           "pctb": pctb[e], "exit": idx[x], "xp": float(closes[x]),
                           "ret": (closes[x] / closes[e] - 1) if closes[e] else None,
                           "days": horizon, "open": is_open})
    else:  # strategy — BUY -> next SELL, on the SIGNAL bar (matches the chart labels)
        sells = {i for i in range(n) if bool(d["sell"].iloc[i])}
        seq = sorted([(i, "B") for i in buys] + [(i, "S") for i in sells])
        e = None
        for i, t in seq:
            if t == "B" and e is None:
                e = i
            elif t == "S" and e is not None:
                trades.append(_mk_strat(idx, closes, rsi, pctb, e, i)); e = None
        if e is not None:
            trades.append(_mk_strat(idx, closes, rsi, pctb, e, None))
        trades = [t for t in trades if t["entry"] >= cutoff]

    trades.sort(key=lambda t: t["entry"], reverse=True)
    return trades


def _mk_strat(idx, closes, rsi, pctb, e_pos, s_pos) -> dict:
    # entry/exit on the SIGNAL bar itself (= chart BUY/SELL labels), priced at the
    # 3:45 close. (The Pine P&L fills the NEXT bar's open, so it reads 1 bar later.)
    ep = float(closes[e_pos])
    if s_pos is None:
        return {"entry": idx[e_pos], "ep": ep, "rsi": rsi[e_pos], "pctb": pctb[e_pos],
                "exit": None, "xp": None, "ret": None, "days": 0, "open": True}
    xp = float(closes[s_pos])
    return {"entry": idx[e_pos], "ep": ep, "rsi": rsi[e_pos], "pctb": pctb[e_pos],
            "exit": idx[s_pos], "xp": xp, "ret": (xp / ep - 1) if ep else None,
            "days": (idx[s_pos] - idx[e_pos]).days, "open": False}


# ── HM+20 chart ──────────────────────────────────────────────────────────────
def _chart(c: dict, d: pd.DataFrame, n: int, macd=None, macd_sig=None, macd_hist=None) -> None:
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    pos, neg = c["pos"], c["neg"]
    txt, mut, blue, gold = c["text"], c["muted"], c["blue"], c["gold"]
    grid = c["border_soft"]

    has_macd = macd is not None
    if has_macd:
        fig = make_subplots(rows=4, cols=1, shared_xaxes=True,
                            row_heights=[0.52, 0.18, 0.15, 0.15], vertical_spacing=0.02)
    else:
        fig = make_subplots(rows=3, cols=1, shared_xaxes=True,
                            row_heights=[0.60, 0.22, 0.18], vertical_spacing=0.025)

    # Bollinger band (shaded) under the candles
    fig.add_trace(go.Scatter(x=d.index, y=d["bb_up"], line=dict(color=blue, width=0.7, dash="dot"),
                             hoverinfo="skip", showlegend=False), row=1, col=1)
    fig.add_trace(go.Scatter(x=d.index, y=d["bb_lo"], line=dict(color=blue, width=0.7, dash="dot"),
                             fill="tonexty", fillcolor="rgba(88,166,255,0.07)",
                             hoverinfo="skip", showlegend=False), row=1, col=1)
    fig.add_trace(go.Scatter(x=d.index, y=d["bb_mid"], line=dict(color=mut, width=0.7),
                             hoverinfo="skip", showlegend=False), row=1, col=1)
    # candlesticks
    fig.add_trace(go.Candlestick(x=d.index, open=d["open"], high=d["high"],
                                 low=d["low"], close=d["close"],
                                 increasing_line_color=pos, decreasing_line_color=neg,
                                 increasing_fillcolor=pos, decreasing_fillcolor=neg,
                                 line=dict(width=1), showlegend=False, name=""), row=1, col=1)
    # BUY / SELL markers
    b = d[d["buy"]]; s = d[d["sell"]]
    if not b.empty:
        fig.add_trace(go.Scatter(x=b.index, y=b["low"] * 0.985, mode="markers",
                                 marker=dict(symbol="triangle-up", color=gold, size=11,
                                             line=dict(color=txt, width=0.5)),
                                 name="BUY", hovertemplate="BUY %{x|%b %d %Y}<extra></extra>"),
                      row=1, col=1)
    if not s.empty:
        fig.add_trace(go.Scatter(x=s.index, y=s["high"] * 1.015, mode="markers",
                                 marker=dict(symbol="triangle-down", color=neg, size=11,
                                             line=dict(color=txt, width=0.5)),
                                 name="SELL", hovertemplate="SELL %{x|%b %d %Y}<extra></extra>"),
                      row=1, col=1)
    # HM+20 panel — RSI9 vs WMA21
    fig.add_trace(go.Scatter(x=d.index, y=d["hm_wma21"], line=dict(color=gold, width=1.1),
                             hoverinfo="skip", showlegend=False), row=2, col=1)
    fig.add_trace(go.Scatter(x=d.index, y=d["hm_rsi9"], line=dict(color=txt, width=1.3),
                             name="HM+20", hovertemplate="HM %{y:.0f}<extra></extra>"), row=2, col=1)
    # RSI(14) panel
    fig.add_trace(go.Scatter(x=d.index, y=d["rsi"], line=dict(color=blue, width=1.2),
                             name="RSI14", hovertemplate="RSI %{y:.0f}<extra></extra>"), row=3, col=1)
    fig.add_hline(y=70, line=dict(color=neg, width=0.6, dash="dot"), row=3, col=1)
    fig.add_hline(y=30, line=dict(color=blue, width=0.6, dash="dot"), row=3, col=1)

    # MACD(12,26,9) panel — histogram + macd vs signal line
    if has_macd:
        hc = [pos if (v is not None and v >= 0) else neg for v in list(macd_hist)]
        fig.add_trace(go.Bar(x=d.index, y=macd_hist, marker_color=hc, marker_line_width=0,
                             opacity=0.45, showlegend=False, hoverinfo="skip"), row=4, col=1)
        fig.add_trace(go.Scatter(x=d.index, y=macd, line=dict(color=blue, width=1.1),
                             hoverinfo="skip", showlegend=False), row=4, col=1)
        fig.add_trace(go.Scatter(x=d.index, y=macd_sig, line=dict(color=gold, width=1.0),
                             hoverinfo="skip", showlegend=False), row=4, col=1)
        fig.add_hline(y=0, line=dict(color=mut, width=0.6), row=4, col=1)

    # initial window = the chosen range; pan/scroll reveals the rest (5y loaded)
    vis = d.tail(n)
    x0 = vis.index[0]; x1 = d.index[-1]
    pad = (vis["high"].max() - vis["low"].min()) * 0.06
    fig.update_layout(height=600 if has_macd else 520, margin=dict(l=0, r=0, t=6, b=0), showlegend=False,
                      dragmode="pan", hovermode="x unified",
                      paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                      font=dict(color=mut, size=11),
                      xaxis_rangeslider_visible=False)
    fig.update_xaxes(showgrid=False, range=[x0, x1])
    fig.update_yaxes(showgrid=True, gridcolor=grid, zeroline=False)
    fig.update_yaxes(range=[vis["low"].min() - pad, vis["high"].max() + pad], row=1, col=1)
    fig.update_yaxes(range=[0, 100], tickvals=[30, 50, 70], showgrid=False, row=3, col=1)
    st.plotly_chart(fig, use_container_width=True,
                    config={"scrollZoom": True, "displayModeBar": False})


def ticker_detail(c: dict, ticker: str) -> None:
    """Rich ticker detail — the archived TradingView lightweight-charts renderer: candles + Bollinger
    + GOLD/RED (BUY/SELL) markers, RSI(9)/EMA(3)/WMA(21) pane, 52W range bar, MA50/100/200 + MACD
    readout. Copied from the old app (strategies/hm_indicator/chart.py) — TradingView engine, no redesign."""
    df = _bars(ticker)
    if df is None or df.empty:
        st.warning(f"No chart data for {ticker}.")
        return
    try:
        from services import hm_tv_chart
        payload = hm_tv_chart.build_chart_payload(ticker, df, interval="1d")
        try:
            html = hm_tv_chart.render_chart_html(payload, height_price=340, height_rsi=170)
        except TypeError:
            html = hm_tv_chart.render_chart_html(payload)
        import streamlit.components.v1 as components
        components.html(html, height=640, scrolling=True)
    except Exception:
        st.warning(f"Chart unavailable for {ticker}.")


# ── drill-down render helpers ─────────────────────────────────────────────────
def _fmt_ret(v) -> str:
    return "—" if v is None or pd.isna(v) else f"{v * 100:+.1f}%"


def _cls(v) -> str:
    return "flat" if v is None or pd.isna(v) else ("up" if v >= 0 else "dn")


def _ind_html(rsi, pctb) -> str:
    rsi_s = "—" if pd.isna(rsi) else f"{int(round(rsi))}"
    rsi_c = "hot" if (not pd.isna(rsi) and rsi >= 70) else ("cold" if (not pd.isna(rsi) and rsi <= 35) else "")
    bb = _bb_label(pctb)
    bb_c = {"Lower": "cold", "Upper": "hot"}.get(bb, "")
    return (f'<span class="ind">RSI <b class="{rsi_c}">{rsi_s}</b> · BB <b class="{bb_c}">{bb}</b></span>')


def _row(label, ret, rsi, pctb, level) -> str:
    return (f'<div class="row lv{level}"><span class="per">{label}</span>'
            f'<span class="ret {_cls(ret)}">{_fmt_ret(ret)}</span>{_ind_html(rsi, pctb)}</div>')


def _summary(label, ret, rsi, pctb) -> str:
    return (f'<span class="per">{label}</span>'
            f'<span class="ret {_cls(ret)}">{_fmt_ret(ret)}</span>{_ind_html(rsi, pctb)}')


def render(c: dict) -> None:
    st.markdown("#### 🔎 Stock Scope — chart + how far it's moved")

    try:
        _, by = gsheet.watchlist_by_type()
        uni = by.get("All", [])
    except Exception:
        uni = []
    opts = ["QQQ", "SPY"] + [t for t in uni if t not in ("QQQ", "SPY")]
    cc1, cc2 = st.columns([2, 1])
    with cc1:
        pick = st.selectbox("Ticker", opts, index=0, key="scope_pick")
    with cc2:
        typed = st.text_input("…or type one", value="", key="scope_typed").strip().upper()
    ticker = typed or pick

    df = _bars(ticker)
    if df is None or df.empty:
        st.warning(f"No data for {ticker}.")
        return
    d = _indicators(df)

    last = d.iloc[-1]
    snap = st.columns(4)
    snap[0].metric(ticker, f"${last['close']:,.2f}")
    chg = (d["close"].iloc[-1] / d["close"].iloc[-2] - 1) if len(d) > 1 else 0
    snap[1].metric("Today", f"{chg*100:+.2f}%", delta_color=("normal" if chg >= 0 else "inverse"))
    snap[2].metric("RSI(14)", "—" if pd.isna(last["rsi"]) else f"{int(round(last['rsi']))}")
    snap[3].metric("BB", _bb_label(last["pctb"]))

    rng = st.radio("Range", ["6M", "1Y", "2Y", "5Y"], index=1, horizontal=True,
                   key="scope_range", label_visibility="collapsed")
    st.caption("🔺 gold = HM+20 BUY · 🔻 red = SELL · drag / scroll-zoom to see the past")
    _chart(c, d, {"6M": 126, "1Y": 252, "2Y": 504, "5Y": 100000}[rng])

    # HM+20 BUY log — Strategy (matches TradingView P&L) or Hold Nd (CSP what-if)
    mc, hc = st.columns([2, 1])
    mode_label = mc.radio("Mode", ["Strategy (matches TradingView)", "Hold Nd"],
                          index=0, horizontal=True, key="scope_mode",
                          label_visibility="collapsed")
    mode = "strategy" if mode_label.startswith("Strategy") else "hold"
    horizon = 20
    if mode == "hold":
        horizon = int(hc.radio("Hold", ["10d", "20d", "40d"], index=1, horizontal=True,
                               key="scope_horizon", label_visibility="collapsed")[:-1])
    trades = _hm_trades(d, mode=mode, horizon=horizon, years=3)
    if st.checkbox("Lower / Mid-BB entries only  ·  drop Upper-BB traps",
                   value=False, key="scope_bbfilter"):
        trades = [t for t in trades if _bb_label(t["pctb"]) != "Upper"]
    if trades:
        done = [t for t in trades if not t["open"]]
        wins = sum(1 for t in done if (t["ret"] or 0) > 0)
        avg = (sum(t["ret"] for t in done) / len(done) * 100) if done else 0
        pct = f"{round(100*wins/len(done))}%" if done else "—"
        title = ("HM Strategy · BUY → SELL · signal-day close · matches chart labels"
                 if mode == "strategy" else f"HM+20 BUYs · hold {horizon}d")
        exit_col = "SELL" if mode == "strategy" else f"+{horizon}d"
        st.markdown(f"###### {title} · last 3y  ·  "
                    f"**{wins}/{len(done)} green ({pct})** · avg {avg:+.1f}%")
        tr = []
        for t in trades:
            ex = "— open —" if t["open"] else t["exit"].strftime("%-m/%-d/%y")
            xp = "—" if t["open"] else f"${t['xp']:,.0f}"
            rsi = "—" if pd.isna(t["rsi"]) else str(int(round(t["rsi"])))
            rcls = "hot" if (not pd.isna(t["rsi"]) and t["rsi"] >= 70) else ("cold" if (not pd.isna(t["rsi"]) and t["rsi"] <= 35) else "")
            bb = _bb_label(t["pctb"]); bcls = {"Lower": "cold", "Upper": "hot"}.get(bb, "")
            rcell = "…" if t["open"] else _fmt_ret(t["ret"])
            tr.append(f'<tr><td class="d">{t["entry"].strftime("%-m/%-d/%y")}</td><td>${t["ep"]:,.0f}</td>'
                      f'<td class="{rcls}">{rsi}</td><td class="{bcls}">{bb}</td>'
                      f'<td class="d">{ex}</td><td>{xp}</td>'
                      f'<td class="ret {_cls(None if t["open"] else t["ret"])}">{rcell}</td></tr>')
        head = "".join(f"<th>{h}</th>" for h in ["BUY", "$", "RSI", "BB", exit_col, "$", "Ret"])
        st.markdown(_SIG_CSS + f'<table class="sig"><tr>{head}</tr>{"".join(tr)}</table>', unsafe_allow_html=True)

    st.markdown("###### Drill-down · Year → Month → Week")
    yearly = d.resample("YE").last(); yearly["ret"] = yearly["close"].pct_change()
    monthly = d.resample("ME").last(); monthly["ret"] = monthly["close"].pct_change()
    weekly = d.resample("W-FRI").last(); weekly["ret"] = weekly["close"].pct_change()
    years = sorted({ix.year for ix in yearly.index}, reverse=True)[:4]

    html = ['<div class="scope">']
    for yi, yr in enumerate(years):
        yrow = yearly[yearly.index.year == yr]
        if yrow.empty: continue
        yv = yrow.iloc[-1]
        html.append(f'<details class="yr"{" open" if yi == 0 else ""}>')
        html.append(f'<summary>{_summary(str(yr), yv["ret"], yv["rsi"], yv["pctb"])}</summary>')
        for mix, mrow in monthly[monthly.index.year == yr].sort_index(ascending=False).iterrows():
            html.append('<details class="mo">')
            html.append(f'<summary>{_summary(mix.strftime("%b"), mrow["ret"], mrow["rsi"], mrow["pctb"])}</summary>')
            wmo = weekly[(weekly.index.year == mix.year) & (weekly.index.month == mix.month)].sort_index(ascending=False)
            for wix, wrow in wmo.iterrows():
                html.append(_row("wk " + wix.strftime("%b %-d"), wrow["ret"], wrow["rsi"], wrow["pctb"], 2))
            html.append('</details>')
        html.append('</details>')
    html.append('</div>')
    st.markdown(_CSS + "".join(html), unsafe_allow_html=True)


_CSS = """
<style>
.scope{font-variant-numeric:tabular-nums;margin-top:4px}
.scope details{border:1px solid #26333f44;border-radius:8px;margin:5px 0}
.scope details .mo{margin:5px 8px}
.scope summary{list-style:none;cursor:pointer;padding:9px 12px;display:flex;align-items:center;gap:10px}
.scope summary::-webkit-details-marker{display:none}
.scope summary::before{content:"▸";color:#8a97a6;font-size:11px;transition:transform .15s}
.scope details[open]>summary::before{transform:rotate(90deg)}
.scope .row{display:flex;align-items:center;gap:10px;padding:7px 12px 7px 30px;border-top:1px solid #8a97a622}
.scope .per{font-weight:700;min-width:84px}
.scope .mo .per,.scope .row .per{font-weight:600}
.scope .ret{font-weight:700;min-width:70px;text-align:right}
.scope .ret.up{color:#2f9e52}.scope .ret.dn{color:#e0484e}.scope .ret.flat{color:#8a97a6}
.scope .ind{color:#8a97a6;font-size:12px;margin-left:auto}
.scope .ind b.hot{color:#e0484e}.scope .ind b.cold{color:#3f86d6}
</style>
"""

_SIG_CSS = """
<style>
.sig{border-collapse:collapse;font-variant-numeric:tabular-nums;font-size:13px;margin:4px 0 14px;max-width:660px;width:100%}
.sig th{text-align:right;color:#8a97a6;font-size:10px;font-weight:700;padding:5px 9px;border-bottom:1px solid #8a97a655;text-transform:uppercase;letter-spacing:.3px;white-space:nowrap}
.sig th:first-child,.sig th:nth-child(5){text-align:left}
.sig td{text-align:right;padding:6px 9px;border-bottom:1px solid #8a97a618;white-space:nowrap}
.sig td.d{text-align:left;font-weight:600}
.sig tr:hover td{background:#8a97a614}
.sig td.ret{border-left:1px solid #8a97a622}
.sig td.ret.up{color:#2f9e52;font-weight:800}.sig td.ret.dn{color:#e0484e;font-weight:800}.sig td.ret.flat{color:#8a97a6}
.sig td.hot{color:#e0484e;font-weight:700}.sig td.cold{color:#3f86d6;font-weight:700}
</style>
"""
