"""🛡️ JP Strategy Barbell Planner — type tickers, see each 30Δ-band CSP paired with its
JP hedges so you can pick the trade that lands AOR-after-hedge in the 36–40% band.

Per candidate short PUT (Δ band, default 0.20–0.30) it finds, in the SAME expiry:
  • PUT hedge  — closest-to-10Δ PUT below the short strike (buy @ mid) — crash protection
  • CALL hedge — closest-to-10Δ CALL above spot (buy @ mid) — upside bounce leg (barbell)
and computes Base AOR, AOR after PUT, AOR after Barbell, Net Kept, and a Qualifies flag.

Rules (JP Strategy v3, Nov 1 2026): hedge ≈10Δ, match-DTE, 36% floor on AOR-after-PUT (the
mandatory hedge). The CALL leg is situational — recommended only when the stock is oversold
at the lower Bollinger band (per jp-upside-hedge-oversold). Mega (NVDA/AMZN/TSLA/AVGO/META) is
flagged — hedges usually can't hold the 36% floor (advisory caution tag), but the PUT/CALL hedge
legs and AOR-after-hedge are now shown for Mega too (Jigar Nov 9). Chain = CBOE feed (~15-min delayed)."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

import pandas as pd
import streamlit as st

from services import gsheet, option_chain, rh, yahoo
from logic import csp_pricing, leap_setup
from logic.market_calendar import market_expiry
from ui.rules_card import rules_card

MEGA = {"NVDA", "AMZN", "TSLA", "AVGO", "META"}   # JP-exempt (see jp-mandatory-except-mega)
HEDGE_DELTA = 0.10                                # both hedges target ~10Δ
FLOOR = 36.0                                      # AOR-after-PUT floor (%)


def _clean_type(t) -> str:
    """Normalize the sheet's messy prefixes (01-Core / 1-Value / 02-Growth …) to a clean label."""
    return re.sub(r"^\d+\s*-\s*", "", str(t)).strip().title() or "Others"


@st.cache_data(ttl=120, show_spinner=False)
def _universe() -> dict[str, list[str]]:
    """{Stock Type → sorted tickers}. The Trade Radar / WatchList **Stock Type** column is the
    authoritative categorization (clean 0-Index / 01-Core / 02-Growth / 03-Speculative / 04-Scanner),
    so it WINS. The TradeLog only ADDS older/off-radar traded names not on the radar. (Jigar Nov 10:
    the TradeLog's per-row "Invest Type" is inconsistent — e.g. SOXL had 3-Speculative, 5-Others AND
    blank across its rows, and last-row-wins mis-filed it under "Others"; pull by Stock Type instead.)"""
    latest: dict[str, str] = {}
    # 1) WatchList / Trade Radar Stock Type — AUTHORITATIVE category for every listed name
    try:
        _, by_type = gsheet.watchlist_by_type()
        for t, tickers in by_type.items():
            if str(t) == "All":
                continue
            lbl = _clean_type(t)
            for s in tickers:
                s = str(s).strip().upper()
                if s and s not in ("CASH", "VAULT", "NAN"):
                    latest[s] = lbl
    except Exception:
        pass
    # 2) traded names from the TradeLog NOT already categorized by the radar (off-radar positions)
    df = gsheet.tradelog()
    if not df.empty:
        cols = {col.strip(): col for col in df.columns}
        sc, tc = cols.get("Stock"), cols.get("Invest Type")
        if sc:
            for _, r in df.iterrows():
                s = str(r[sc]).strip().upper()
                if s in ("", "CASH", "VAULT", "NAN") or s in latest:
                    continue
                raw = _clean_type(r[tc]) if tc else "Others"
                latest[s] = "Others" if raw in ("", "Nan") else raw
    uni: dict[str, list[str]] = {}
    for s, t in latest.items():
        uni.setdefault(t, []).append(s)
    return {t: sorted(set(v)) for t, v in sorted(uni.items())}


def _num(x) -> float:
    try:
        s = str(x).replace("$", "").replace(",", "").replace("%", "").strip()
        return float(s) if s not in ("", "—", "-", "nan", "#REF!", "#N/A") else 0.0
    except Exception:
        return 0.0


def _m2(v: float) -> str:
    return f"${v:,.2f}"


def _money(v: float) -> str:
    return ("-$" if v < 0 else "$") + f"{abs(v):,.0f}"


def _fmt_exp(iso) -> str:
    try:
        return datetime.strptime(str(iso), "%Y-%m-%d").strftime("%b %d")
    except Exception:
        return str(iso)


def _expiry_fridays(n: int = 6) -> list[tuple[str, str]]:
    """Next `n` option-expiry dates from tomorrow on, HOLIDAY-ADJUSTED (a holiday Friday like
    Dec 25 / Jan 1 rolls back to the prior trading day — Dec 24 / Dec 31), as (iso, 'Dec 24')."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    d = date.today() + timedelta(days=1)
    while len(out) < n:
        if d.weekday() == 4:                      # nominal weekly-expiry Friday
            exp = market_expiry(d)                 # roll off market holidays (Dec 25 → 24, Jan 1 → Dec 31)
            iso = exp.isoformat()
            if iso not in seen:                   # a rolled-back Friday can't collide, but guard anyway
                seen.add(iso)
                dte = (exp - date.today()).days
                out.append((iso, f"{exp.strftime('%b %d')} ({dte}d)"))   # date + days, app-consistent
            d += timedelta(days=7)
        else:
            d += timedelta(days=1)
    return out


@st.cache_data(ttl=600, show_spinner=False)
def _oversold(ticker: str) -> tuple[bool, float | None, bool, float | None, float | None]:
    """(is_oversold, rsi14, at_or_below_lower_BB, pctB, lower_band) from 6mo daily history.
    Oversold = RSI<30 OR close ≤ lower Bollinger(20,2) — the trigger for the barbell CALL hedge.
    %B = (close − lower) / (upper − lower): 0 = on the lower band, 1 = upper band, <0 = below."""
    try:
        h = yahoo.get_history(ticker, period="6mo")
        if h is None or getattr(h, "empty", True) or len(h) < 25:
            return False, None, False, None, None
        close = pd.Series(h["Close"]).astype(float)
        rsi = float(leap_setup._wilder_rsi(close, 14).iloc[-1])
        mid = close.rolling(20).mean()
        sd = close.rolling(20).std(ddof=0)
        upper, lower = (mid + 2 * sd).iloc[-1], (mid - 2 * sd).iloc[-1]
        last = close.iloc[-1]
        below_bb = bool(pd.notna(lower) and last <= lower)
        pctb = ((last - lower) / (upper - lower)) if (pd.notna(upper) and pd.notna(lower) and upper > lower) else None
        return ((rsi < 30 or below_bb),
                (None if rsi != rsi else round(rsi, 1)), below_bb,
                (round(pctb, 3) if pctb is not None else None),
                (round(float(lower), 2) if pd.notna(lower) else None))
    except Exception:
        return False, None, False, None, None


def _bull_candle(o: list, h: list, lo: list, c: list) -> str | None:
    """Strongest bullish REVERSAL candle on the latest daily bar(s), or None. Priority:
    Bullish Engulfing > Morning Star > Piercing > Hammer. Reversal patterns only fire in a
    recent decline, so they read as a bounce signal — the confirmation a Turbo bet wants."""
    n = len(c)
    if n < 3:
        return None
    O, H, L, C = o[-1], h[-1], lo[-1], c[-1]
    O1, C1 = o[-2], c[-2]
    O2, C2 = o[-3], c[-3]
    body = abs(C - O)
    lower_wick = min(O, C) - L
    upper_wick = H - max(O, C)
    prior_down = (c[-2] < c[-6]) if n >= 6 else (C1 < O2)     # pulled back into the pattern
    # Bullish engulfing — green body swallows yesterday's red body
    if C1 < O1 and C > O and O <= C1 and C >= O1 and body > 0 and prior_down:
        return "Bull Engulf"
    # Morning star — big red, small-body star, strong green closing into the first body
    if (C2 < O2 and abs(C1 - O1) < abs(C2 - O2) * 0.5 and C > O
            and C > (O2 + C2) / 2 and max(O1, C1) < C2):
        return "Morning Star"
    # Piercing line — opens below yesterday's close, closes back above its midpoint (but < its open)
    if C1 < O1 and O < C1 and C > (O1 + C1) / 2 and C < O1 and C > O and prior_down:
        return "Piercing"
    # Hammer — small body up top, long lower wick, after a decline
    if body > 0 and lower_wick >= 2 * body and upper_wick <= body and prior_down:
        return "Hammer"
    return None


@st.cache_data(ttl=600, show_spinner=False)
def _candle_signal(ticker: str) -> str | None:
    """A bullish reversal candle label for the ticker (shares the cached 3mo history)."""
    try:
        h = yahoo.get_history(ticker, period="3mo")
        if h is None or getattr(h, "empty", True) or len(h) < 5:
            return None
        return _bull_candle(
            [float(x) for x in h["Open"]], [float(x) for x in h["High"]],
            [float(x) for x in h["Low"]], [float(x) for x in h["Close"]])
    except Exception:
        return None


def _candle_chip(c: dict, label: str | None) -> str:
    """Green reversal-candle chip, matching the RSI/%B chip style. Empty when no pattern."""
    if not label:
        return ""
    icon = {"Hammer": "🔨", "Bull Engulf": "🟢", "Piercing": "🗡️", "Morning Star": "⭐"}.get(label, "🕯️")
    col = c["pos"]
    return (f"<span style='background:{col}1a;color:{col};border:1px solid {col}66;border-radius:6px;"
            f"padding:2px 8px;font-size:11px;font-weight:800;white-space:nowrap;'>{icon} {label}</span>")


def _nearest(side: pd.DataFrame, *, target: float = HEDGE_DELTA, below: float | None = None,
             above: float | None = None, min_oi: int = 25) -> dict | None:
    """Closest-to-`target`-Δ row on one option side, optionally restricted to strikes below/above
    a bound, preferring liquid strikes (OI ≥ min_oi, relaxed if none qualify). Returns
    {strike, delta, cost, oi} where cost = mid (mark = (bid+ask)/2) per share, ask fallback."""
    if side is None or side.empty:
        return None
    df = side.copy()
    df["_k"] = df["strike"].map(_num)
    df["_d"] = df["delta"].map(lambda x: abs(_num(x)))
    df["_oi"] = df["oi"].map(lambda x: int(_num(x)))
    df["_cost"] = df.apply(lambda r: _num(r.get("mark")) or _num(r.get("ask")) or _num(r.get("last")), axis=1)
    if below is not None:
        df = df[df["_k"] < below]
    if above is not None:
        df = df[df["_k"] > above]
    df = df[(df["_cost"] > 0) & (df["_d"] > 0)]
    if df.empty:
        return None
    liquid = df[df["_oi"] >= min_oi]
    pick_from = liquid if not liquid.empty else df
    r = pick_from.loc[(pick_from["_d"] - target).abs().idxmin()]
    return {"strike": float(r["_k"]), "delta": float(r["_d"]),
            "cost": float(r["_cost"]), "oi": int(r["_oi"])}


def _sell_px(r, use_mid: bool) -> float:
    """Sell-side premium: Bid = the credit you actually collect (default); Mid = (bid+mid)/2 blend
    (mid = mark clamped ≥ bid) — a step above bid, more optimistic. Falls back to last/mark w/o a bid."""
    bid = _num(r.get("bid"))
    if bid <= 0:
        return _num(r.get("last")) or _num(r.get("mark")) or 0.0
    if not use_mid:
        return bid
    mark = _num(r.get("mark"))
    mid = mark if mark >= bid else bid
    return (bid + mid) / 2


@st.cache_data(ttl=60, show_spinner=False)    # live RH last price — cached 60s so a radio pick doesn't
def _live_price(ticker: str) -> float | None: # re-hit the network per ticker; still refreshes each minute
    return rh.get_price(ticker)


@st.cache_data(ttl=600, show_spinner=False)   # cache the pulled chain so a radio pick (= Streamlit
                                              # rerun) reuses it; "▶ Go" clears the cache for a fresh pull
def _candidates(ticker: str, targets: list[tuple[str, int]], lo: float, hi: float, is_mega: bool,
                put_d: float = HEDGE_DELTA, call_d: float = HEDGE_DELTA, use_mid: bool = False,
                live_rh: bool = False) -> tuple[float, float, float, list[dict]]:
    """(spot, prev_close, chg_pct, rows) — each row = a short PUT in the Δ band plus its
    paired PUT + CALL hedges and the barbell AOR math (now computed for Mega too).
    `targets` = [(expiry-iso, target-dte)] — each picked expiry maps to the nearest chain DTE.
    live_rh=True pulls the WHOLE chain from Robinhood (live, accurate after hours) instead of
    the ~15-min-delayed CBOE feed — which goes stale on less-liquid names (COHR/WDC)."""
    max_dte = max((d for _, d in targets), default=28)
    df = option_chain.load_chain(ticker, max_dte=max_dte + 10, cboe_first=not live_rh)
    if df.empty or "type" not in df.columns:
        return 0.0, 0.0, 0.0, []
    spot = float(df["spot"].iloc[0]) if "spot" in df.columns else 0.0
    prev = _num(df["prev_close"].iloc[0]) if "prev_close" in df.columns else 0.0
    chg = _num(df["chg_pct"].iloc[0]) if "chg_pct" in df.columns else 0.0
    puts, calls = df[df["type"] == "put"], df[df["type"] == "call"]
    if puts.empty:
        return spot, prev, chg, []
    rows: list[dict] = []
    seen: set[int] = set()
    for _iso, dte_t in targets:
        dtes = sorted(puts["dte"].unique(), key=lambda d: abs(int(d) - dte_t))
        if not dtes:
            continue
        dte = int(dtes[0])
        if dte in seen:                           # two picked dates resolved to the same chain expiry
            continue
        seen.add(dte)
        exp_iso = str(puts[puts["dte"] == dte]["expiry"].iloc[0])
        exp_puts, exp_calls = puts[puts["dte"] == dte], calls[calls["dte"] == dte]
        # PUT-hedge ladder for this expiry — a menu of OTM puts below spot (crash insurance the user
        # can pick on the RIGHT side of the flight picker), a few deltas, deduped by strike.
        hl: list[dict] = []
        hk: set[float] = set()
        for td in (0.06, 0.08, HEDGE_DELTA, 0.12, 0.15):
            h = _nearest(exp_puts, target=td, below=spot)
            if h and h["strike"] not in hk:
                hk.add(h["strike"]); hl.append(h)
        hl.sort(key=lambda x: -x["strike"])                  # highest strike (closest, priciest) first
        for _, r in exp_puts.iterrows():
            d = abs(_num(r.get("delta"))); k = _num(r.get("strike"))
            prem = _sell_px(r, use_mid)                     # Bid (default) or (bid+mid)/2 blend
            if k <= 0 or prem <= 0 or not (lo <= d <= hi):
                continue
            base_aor = csp_pricing.aor(prem, k, dte) or 0.0
            ph = _nearest(exp_puts, target=put_d, below=k)       # PUT hedge: below short (now shown for Mega too)
            ch = _nearest(exp_calls, target=call_d, above=spot)  # CALL hedge: above spot
            pc = ph["cost"] if ph else 0.0
            cc = ch["cost"] if ch else 0.0
            aor_put = (csp_pricing.aor(prem - pc, k, dte) or 0.0) if ph else base_aor
            aor_bb = (csp_pricing.aor(prem - pc - cc, k, dte) or 0.0) if (ph or ch) else base_aor
            rows.append({
                "week": max(1, round(dte / 7)), "dte": dte, "exp": exp_iso, "strike": k, "delta": d, "prem": prem,
                "oi": int(_num(r.get("oi"))), "vol": int(_num(r.get("volume"))), "base_aor": base_aor,
                "ph": ph, "ch": ch, "aor_put": aor_put, "aor_bb": aor_bb,
                "net_kept": (prem - pc - cc) * 100, "hedge_ladder": hl,
            })
    rows.sort(key=lambda x: (x["week"], -x["strike"]))
    # mark the single best QUALIFYING row (highest AOR-after-PUT ≥ floor) for the green highlight
    q = [x for x in rows if x["aor_put"] >= FLOOR]
    if q:
        best = max(q, key=lambda x: x["aor_put"])
        best["best"] = True
    return spot, prev, chg, rows


@st.cache_data(ttl=600, show_spinner=False)   # cache so a radio pick (rerun) reuses the chain; Go clears
def _cc_candidates(ticker: str, targets: list[tuple[str, int]], lo: float, hi: float,
                   use_mid: bool = False, live_rh: bool = False
                   ) -> tuple[float, float, float, list[dict]]:
    """(spot, prev_close, chg_pct, rows) — COVERED-CALL picker: each row = a CALL in the Δ band
    you could WRITE against shares you own. Premium = bid (the credit you collect); AOR on the
    strike (the called-away price). No hedges, no barbell — just the call chain + income math."""
    max_dte = max((d for _, d in targets), default=28)
    df = option_chain.load_chain(ticker, max_dte=max_dte + 10, cboe_first=not live_rh)
    if df.empty or "type" not in df.columns:
        return 0.0, 0.0, 0.0, []
    spot = float(df["spot"].iloc[0]) if "spot" in df.columns else 0.0
    prev = _num(df["prev_close"].iloc[0]) if "prev_close" in df.columns else 0.0
    chg = _num(df["chg_pct"].iloc[0]) if "chg_pct" in df.columns else 0.0
    calls = df[df["type"] == "call"]
    if calls.empty:
        return spot, prev, chg, []
    rows: list[dict] = []
    seen: set[int] = set()
    for _iso, dte_t in targets:
        dtes = sorted(calls["dte"].unique(), key=lambda d: abs(int(d) - dte_t))
        if not dtes:
            continue
        dte = int(dtes[0])
        if dte in seen:
            continue
        seen.add(dte)
        exp_iso = str(calls[calls["dte"] == dte]["expiry"].iloc[0])
        exp_calls = calls[calls["dte"] == dte]
        for _, r in exp_calls.iterrows():
            d = abs(_num(r.get("delta"))); k = _num(r.get("strike"))
            prem = _sell_px(r, use_mid)                     # Bid (default) or (bid+mid)/2 blend
            if k <= 0 or prem <= 0 or not (lo <= d <= hi):
                continue
            mid = _num(r.get("mark")) or prem        # (bid+ask)/2 per-share — the mid limit
            aor = csp_pricing.aor(prem, k, dte) or 0.0
            rows.append({
                "week": max(1, round(dte / 7)), "dte": dte, "exp": exp_iso, "strike": k,
                "delta": d, "prem": prem, "mid": mid, "oi": int(_num(r.get("oi"))),
                "vol": int(_num(r.get("volume"))), "aor": aor,
                "otm": ((k - spot) / spot * 100) if spot else 0.0,
            })
    rows.sort(key=lambda x: (x["dte"], x["strike"]))
    if rows:                                       # green highlight = richest AOR in the band
        max(rows, key=lambda x: x["aor"])["best"] = True
    return spot, prev, chg, rows


def _verdict(aor_put: float, is_mega: bool) -> tuple[str, str]:
    """(emoji, color-name) for the Qualifies column — on AOR-after-PUT (the mandatory hedge).
    Mega now scores on the same AOR-after-hedge math (Jigar Nov 9: show hedges for Mega too)."""
    if aor_put >= FLOOR:
        return "✅", "pos"
    if aor_put >= 30:
        return "⚠️", "amber"
    return "❌", "neg"


def _render_cc(c: dict, tk: str, targets: list[tuple[str, int]], lo: float, hi: float,
               live_rh: bool, amber: str, use_mid: bool = False) -> None:
    """Covered-call picker — one ticker: banner + a flat CALL table (strike · Δ · OTM% · prem · AOR)."""
    gray = c["muted"]
    with st.spinner(f"Loading {tk}…"):
        spot, prev, chg, rows = _cc_candidates(tk, targets, lo, hi, use_mid, live_rh)
        _os, rsi, _bb, pctb, lowbb = _oversold(tk)
    live_on = False
    if live_rh:
        rh_px = _live_price(tk)
        if rh_px and rh_px > 0:
            spot = rh_px
            if prev:
                chg = (spot - prev) / prev * 100
            live_on = True
    # EARLY = RH extended-hours price (pre-market / live), same source the Day Predictor uses —
    # the real price when CBOE's ~15-min spot is stale (e.g. early morning).
    eq = rh.extended_quotes((tk,)).get(tk.upper(), {})
    early, early_mv = eq.get("price"), eq.get("move")
    chg_html = (f" &nbsp; <span style='font-size:12px;font-weight:800;"
                f"color:{c['pos'] if chg >= 0 else c['neg']};'>{chg:+.2f}% today</span>"
                f" <span style='font-size:11px;color:{c['muted']};'>· prev {_m2(prev)}</span>"
                if (spot and prev) else "")

    def _chip(lbl: str, val: str, col: str) -> str:
        return (f"<span style='background:{col}1a;color:{col};border:1px solid {col}66;border-radius:6px;"
                f"padding:2px 8px;font-size:11px;font-weight:800;white-space:nowrap;'>{lbl} {val}</span>")
    chips = ""
    if rsi is not None:                               # high RSI = good for writing a CC (overbought)
        rcol = c["pos"] if rsi >= 60 else amber if rsi >= 45 else c["neg"]
        chips += _chip("RSI", f"{rsi:g}", rcol)
    if pctb is not None:
        bcol = c["pos"] if pctb >= 0.8 else amber if pctb >= 0.5 else c["muted"]
        chips += " " + _chip("%B", f"{pctb * 100:.0f}%", bcol)
    cc_badge = (f"<span style='background:{c['pos']}18;color:{c['pos']};border:1px solid {c['pos']}66;"
                f"border-radius:6px;padding:2px 9px;font-size:11px;font-weight:800;'>📞 Covered Call</span>")
    head = (f"<div style='background:{c['raised']};border:1px solid {c['border']};"
            f"border-radius:10px 10px 0 0;border-bottom:none;padding:10px 15px;margin-top:16px;"
            f"display:flex;align-items:center;gap:8px;flex-wrap:wrap;'>"
            f"<span style='font-size:16px;font-weight:950;color:{c['text']};'>{tk}</span>"
            f"<span style='font-size:12px;font-weight:700;color:{c['muted']};'>"
            f"{(('live ' if live_on else 'spot ') + _m2(spot)) if spot else 'no chain data'}</span>"
            + (f"<span style='font-size:9.5px;font-weight:900;letter-spacing:.3px;color:#fff;"
               f"background:{c['pos']};border-radius:4px;padding:1px 5px;'>⚡ LIVE RH</span>" if live_on else "")
            + f"{chg_html}<span style='display:inline-flex;gap:6px;'>{chips}</span>"
            f"<span style='margin-left:auto;'>{cc_badge}</span></div>")
    st.markdown(head, unsafe_allow_html=True)

    if not rows:
        st.markdown(f"<div style='border:1px solid {c['border']};border-radius:0 0 10px 10px;"
                    f"padding:12px 15px;color:{c['muted']};font-size:13px;'>No calls in the "
                    f"Δ {lo:.2f}–{hi:.2f} band for the selected expiries.</div>", unsafe_allow_html=True)
        return

    hdrs = ["EXP", "DTE", "CURRENT PRICE", "EARLY", "STRIKE", "Δ", "OTM %", "PREM", "BID/SH", "MID/SH", "AOR", "VOL", "OI", "✓"]
    thead = "".join(f"<th style='background:{c['panel']};color:{c['muted']};border:1px solid {c['border']};"
                    f"padding:6px 10px;text-align:{'left' if i < 1 else 'right'};font-weight:800;"
                    f"font-size:10.5px;white-space:nowrap;'>{h}</th>" for i, h in enumerate(hdrs))
    body = ""
    for r in rows:
        aor_col = c["pos"] if r["aor"] >= 30 else amber if r["aor"] >= 20 else gray
        chk = (f"✅ <span style='color:{c['pos']};font-weight:900;font-size:10px;'>◀ best</span>"
               if r.get("best") else "")
        cells = [
            (_fmt_exp(r["exp"]), "left", gray, 600),
            (f"{r['dte']}d", "right", gray, 600),
            (_m2(spot) if spot else "—", "right", gray, 600),
            (_m2(early) if early else "—", "right",
             (c["pos"] if (early_mv or 0) >= 0 else c["neg"]) if early else gray, 800),
            (_m2(r["strike"]), "right", c["text"], 800),
            (f"{r['delta']:.2f}", "right", gray, 600),
            (f"{r['otm']:+.1f}%", "right", c["pos"] if r["otm"] >= 0 else c["neg"], 700),
            (_money(r["prem"] * 100), "right", c["pos"], 800),
            (f"${r['prem']:,.2f}", "right", gray, 600),
            (f"${r['mid']:,.2f}", "right", c["text"], 700),
            (f"{r['aor']:.0f}%", "right", aor_col, 900),
            (f"{r['vol']:,}", "right", gray, 600),
            (f"{r['oi']:,}", "right", gray, 600),
            (chk, "right", c["pos"], 900),
        ]
        tds = "".join(f"<td style='border:1px solid {c['border']};padding:7px 10px;text-align:{al};"
                      f"color:{cl};font-weight:{fw};white-space:nowrap;font-size:12.5px;'>{v}</td>"
                      for v, al, cl, fw in cells)
        lb = f"box-shadow:inset 3px 0 0 {c['pos']};" if r.get("best") else ""
        body += f"<tr style='background:{c['panel']};{lb}'>{tds}</tr>"
    st.markdown(f"<div style='overflow:auto;border:1px solid {c['border']};border-radius:0 0 10px 10px;'>"
                f"<table style='border-collapse:collapse;width:100%;'><thead><tr>{thead}</tr></thead>"
                f"<tbody>{body}</tbody></table></div>", unsafe_allow_html=True)


# ── JP Turbo (put-financed call) helpers ────────────────────────────────────
TURBO_CALL_DELTA = 0.40      # the long call we BUY — goal 40Δ (real upside participation)
TURBO_PUT_DELTA = 0.30       # the short put we SELL to finance it (tunable — must leave a credit)
TURBO_DTE_TARGET = 195       # ≈6.5 months — the default LEAP horizon (goal 6–7mo, min 6mo)


def _monthly_expiries(n: int = 14) -> list[tuple[str, str]]:
    """Third-Friday monthly expiries for the next `n` months — the LEAP-friendly picker for
    Turbo (6–7mo out). Returns [(iso, "May 15 '27"), …], genuinely future only."""
    out: list[tuple[str, str]] = []
    today = date.today()
    y, m = today.year, today.month
    for _ in range(n + 1):
        first = date(y, m, 1)
        fri = first + timedelta(days=(4 - first.weekday()) % 7)      # first Friday
        third = market_expiry(fri + timedelta(days=14))              # third Friday = monthly expiry (holiday-adjusted)
        if third > today + timedelta(days=20):                       # skip the almost-here one
            out.append((third.isoformat(), third.strftime("%b %d '%y")))
        m += 1
        if m > 12:
            m, y = 1, y + 1
    return out


def _pick_row(side: pd.DataFrame, target: float, *, below: float | None = None,
              above: float | None = None, min_oi: int = 25):
    """The chain row closest to `target` Δ on one side, optionally bounded, preferring liquid
    strikes. Returns the pandas row (with original columns) so the caller can price it; None if none."""
    if side is None or side.empty:
        return None
    df = side.copy()
    df["_k"] = df["strike"].map(_num)
    df["_d"] = df["delta"].map(lambda x: abs(_num(x)))
    df["_c"] = df.apply(lambda r: _num(r.get("mark")) or _num(r.get("ask")) or _num(r.get("last")), axis=1)
    df["_oi"] = df["oi"].map(lambda x: int(_num(x)))
    if below is not None:
        df = df[df["_k"] < below]
    if above is not None:
        df = df[df["_k"] > above]
    df = df[(df["_c"] > 0) & (df["_d"] > 0)]
    if df.empty:
        return None
    liquid = df[df["_oi"] >= min_oi]
    pf = liquid if not liquid.empty else df
    return pf.loc[(pf["_d"] - target).abs().idxmin()]


PUT_LADDER = [0.25, 0.30, 0.35]            # sell-put ladder — 25/30/35Δ, always at or below spot
CALL_LADDER = [0.40, 0.45, 0.50]           # buy-call ladder — 40Δ goal + more ITM; never below 40Δ (no lotto)


def _turbo_ladder(side: pd.DataFrame, deltas: list[float], sel_d: float, spot: float,
                  is_put: bool, use_mid: bool) -> list[dict]:
    """A small ladder of strikes — one nearest each delta in `deltas` (plus the user's sel_d),
    deduped by strike. Puts: credit = sell price, below spot. Calls: cost = mid, above spot.
    The row nearest sel_d is flagged sel=True. Puts sorted high→low strike, calls low→high."""
    out: dict[float, dict] = {}
    for td in sorted(set(deltas + [sel_d])):
        # puts: strikes AT or below spot (the +0.01 includes an exactly-at-the-money strike)
        r = _pick_row(side, td, below=(spot + 0.01) if is_put else None, above=None if is_put else spot)
        if r is None:
            continue
        k = _num(r.get("strike"))
        if k <= 0 or k in out:
            continue
        d = abs(_num(r.get("delta")))
        if is_put:
            px = _sell_px(r, use_mid)                      # credit collected
            otm = (spot - k) / spot
        else:
            px = _num(r.get("mark")) or _num(r.get("ask")) or _num(r.get("last"))   # cost paid
            otm = (k - spot) / spot
        if px <= 0:
            continue
        out[k] = {"strike": k, "delta": d, "px": px, "otm": otm, "sel": False}
    rows = list(out.values())
    if rows:
        min(rows, key=lambda r: abs(r["delta"] - sel_d))["sel"] = True
    rows.sort(key=lambda r: (-r["strike"] if is_put else r["strike"]))
    return rows


@st.cache_data(ttl=600, show_spinner=False)   # cache so a flight-picker radio (rerun) reuses the chain; Go clears
def _turbo_candidates(ticker: str, targets: list[tuple[str, int]], sell_d: float, buy_d: float,
                      use_mid: bool) -> tuple[float, float, float, list[dict]]:
    """(spot, prev, chg, rows) — one row PER EXPIRY, each carrying a SELL-put ladder and a BUY-call
    ladder (a few strikes each) plus the net-credit math for the selected deltas. The short-put
    premium finances the long call; a positive NET is the credit you keep."""
    max_dte = max((d for _, d in targets), default=TURBO_DTE_TARGET)
    df = option_chain.load_chain(ticker, max_dte=max_dte + 25, cboe_first=False)  # RH-first everywhere
    if df.empty or "type" not in df.columns:
        return 0.0, 0.0, 0.0, []
    spot = float(df["spot"].iloc[0]) if "spot" in df.columns else 0.0
    prev = _num(df["prev_close"].iloc[0]) if "prev_close" in df.columns else 0.0
    chg = _num(df["chg_pct"].iloc[0]) if "chg_pct" in df.columns else 0.0
    puts, calls = df[df["type"] == "put"], df[df["type"] == "call"]
    if puts.empty or calls.empty or spot <= 0:
        return spot, prev, chg, []
    rows: list[dict] = []
    seen: set[int] = set()
    for _iso, dte_t in targets:
        pool = list(puts["dte"].unique())
        if not pool:
            continue
        dte = int(sorted(pool, key=lambda d: abs(int(d) - dte_t))[0])
        if dte in seen:
            continue
        seen.add(dte)
        ep, ec = puts[puts["dte"] == dte], calls[calls["dte"] == dte]
        exp_iso = str(ep["expiry"].iloc[0])
        put_rows = _turbo_ladder(ep, PUT_LADDER, sell_d, spot, True, use_mid)
        call_rows = _turbo_ladder(ec, CALL_LADDER, buy_d, spot, False, use_mid)
        sp = next((r for r in put_rows if r["sel"]), None)
        sc = next((r for r in call_rows if r["sel"]), None)
        if not sp or not sc:
            continue
        net = sp["px"] - sc["px"]                           # selected pair; >0 = credit kept
        rows.append({
            "dte": dte, "exp": exp_iso, "week": max(1, round(dte / 7)),
            "puts": put_rows, "calls": call_rows, "sel_put": sp, "sel_call": sc,
            "net": net, "net_credit": net * 100,
            "fin_pct": (sc["px"] / sp["px"]) if sp["px"] else 0.0,
            "down_be": sp["strike"] - net,
            "collat": sp["strike"] * 100,
        })
    rows.sort(key=lambda x: x["dte"])
    cred = [x for x in rows if x["net"] > 0]               # best = richest kept credit
    if cred:
        max(cred, key=lambda x: x["net"])["best"] = True
    return spot, prev, chg, rows


def _render_turbo(c: dict) -> None:
    amber = c.get("amber", "#d97706")
    gray = c["muted"]
    uni = _universe()
    all_stocks = sorted({s for v in uni.values() for s in v})

    c1, c2, cprice = st.columns([1, 2.6, 0.9], vertical_alignment="bottom")
    sel_type = c1.selectbox("Stock type", ["All"] + list(uni.keys()), key="tb_type")
    pool = all_stocks if sel_type == "All" else uni.get(sel_type, [])
    tickers = c2.multiselect("Stocks", pool, key="tb_stocks")
    pricing = cprice.segmented_control("Put credit", ["Bid", "Mid"], default="Bid", key="tb_pricing",
                                       help="Bid = the credit you actually collect on the short put (default) · "
                                            "Mid = (bid+mid)/2 blend") or "Bid"
    use_mid = pricing == "Mid"

    months = _monthly_expiries(14)
    exp_opts = [iso for iso, _ in months]
    exp_lbl = dict(months)
    today = date.today()
    # default-select the monthly nearest the 6–7mo target
    default_exp = ([min(exp_opts, key=lambda x: abs((date.fromisoformat(x) - today).days - TURBO_DTE_TARGET))]
                   if exp_opts else [])

    with st.form("turbo_band", border=False):
        ca, cb, cd, cg = st.columns([2.2, 0.8, 0.8, 0.6])
        esel = ca.multiselect("Expiry (6–7mo goal)", exp_opts, default=default_exp,
                              format_func=lambda x: exp_lbl.get(x, x), key="tb_exps")
        sell_d = cb.number_input("Sell PUT Δ", min_value=0.05, max_value=0.60, value=TURBO_PUT_DELTA,
                                 step=0.01, format="%.2f", key="tb_putd")
        buy_d = cd.number_input("Buy CALL Δ", min_value=0.10, max_value=0.70, value=TURBO_CALL_DELTA,
                                step=0.01, format="%.2f", key="tb_calld")
        cg.markdown("<div style='height:1.72rem'></div>", unsafe_allow_html=True)
        go = cg.form_submit_button("▶ Go", type="primary", use_container_width=True,
                                   help="Pull the LEAP chains + price the pair")
    if go:
        st.cache_data.clear()
    picked = sorted(esel) or default_exp
    targets = [(iso, max(1, (date.fromisoformat(iso) - today).days)) for iso in picked]

    if not uni:
        raw = st.text_input("Tickers (comma-separated)", key="tb_tickers", placeholder="SOXL, AMD, IREN")
        tickers = [t.strip().upper() for t in re.split(r"[,\s]+", raw or "") if t.strip()]

    px_lbl = "mid ((bid+mid)/2)" if use_mid else "bid"
    if tickers:
        st.caption(f"SELL put ≈{sell_d:.2f}Δ (credit = **{px_lbl}**) → finances a BUY call ≈{buy_d:.2f}Δ "
                   f"(the 40Δ upside leg), same expiry · **keep a net credit** so a 6-month drift still pays · "
                   f"best run **oversold + high VIX** (fear funds the call) · CBOE feed (~15-min delayed)")

    for tk in tickers:
        with st.spinner(f"Loading {tk} LEAP chain…"):
            spot, prev, chg, rows = _turbo_candidates(tk, targets, sell_d, buy_d, use_mid)
            osold, rsi, below_bb, pctb, lowbb = _oversold(tk)

        chg_html = (f" &nbsp; <span style='font-size:12px;font-weight:800;"
                    f"color:{c['pos'] if chg >= 0 else c['neg']};'>{chg:+.2f}% today</span>"
                    if (spot and prev) else "")
        if osold:
            rtxt = f"RSI {rsi}" if rsi is not None else "oversold"
            bbtxt = " · ≤ lower BB" if below_bb else ""
            badge = (f"<span style='background:{amber}22;color:{amber};border:1px solid {amber};"
                     f"border-radius:6px;padding:2px 9px;font-size:11px;font-weight:800;'>"
                     f"⚡ OVERSOLD ({rtxt}{bbtxt}) — Turbo setup live</span>")
        else:
            badge = (f"<span style='background:{gray}1a;color:{gray};border:1px solid {gray}66;"
                     f"border-radius:6px;padding:2px 9px;font-size:11px;font-weight:800;'>"
                     f"Not oversold — Turbo pays best on a VIX spike" + (f" · RSI {rsi}" if rsi is not None else "") + "</span>")

        def _tchip(lbl, val, col):
            return (f"<span style='background:{col}1a;color:{col};border:1px solid {col}66;border-radius:6px;"
                    f"padding:2px 8px;font-size:11px;font-weight:800;white-space:nowrap;'>{lbl} {val}</span>")
        tchips = ""
        if rsi is not None:
            tchips += _tchip("RSI", f"{rsi:g}", c["neg"] if rsi < 30 else amber if rsi < 45 else c["pos"])
        if pctb is not None:
            tchips += " " + _tchip("%B", f"{pctb * 100:.0f}%", c["neg"] if pctb <= 0 else amber if pctb <= 0.2 else gray)
        _candle = _candle_chip(c, _candle_signal(tk))
        if _candle:
            tchips += " " + _candle
        head = (f"<div style='background:{c['raised']};border:1px solid {c['border']};"
                f"border-radius:10px 10px 0 0;border-bottom:none;padding:10px 15px;margin-top:16px;"
                f"display:flex;align-items:center;gap:8px;flex-wrap:wrap;'>"
                f"<span style='font-size:16px;font-weight:950;color:{c['text']};'>{tk}</span>"
                f"<span style='font-size:12px;font-weight:700;color:{gray};'>"
                f"{('spot ' + _m2(spot)) if spot else 'no chain data'}</span>{chg_html}"
                f"<span style='display:inline-flex;gap:6px;'>{tchips}</span>"
                f"<span style='margin-left:auto;'>{badge}</span></div>")
        st.markdown(head, unsafe_allow_html=True)

        if not rows:
            st.markdown(f"<div style='border:1px solid {c['border']};border-radius:0 0 10px 10px;"
                        f"padding:12px 15px;color:{gray};font-size:13px;'>No LEAP pair found at "
                        f"{sell_d:.2f}Δ put / {buy_d:.2f}Δ call for the selected expiries.</div>",
                        unsafe_allow_html=True)
            continue

        def _psub(ps):
            return f"<div style='font-size:9px;color:{gray};font-weight:600'>${ps:,.2f}/sh</div>"

        def _ladder_html(rows_l, is_put):
            label = "SELL PUT · engine (credit)" if is_put else f"BUY CALL · {buy_d*100:.0f}Δ upside (cost)"
            lcol = c["pos"] if is_put else amber
            px_col = c["pos"] if is_put else c["neg"]
            arrow = "↓" if is_put else "↑"
            sign = "" if is_put else "−"
            pxlbl = "CREDIT" if is_put else "COST"
            trs = ""
            for x in rows_l:
                rbg = c["raised"] if x["sel"] else c["panel"]
                selmark = (f" <span style='color:{c['pos']};font-weight:900;font-size:9px;'>◀</span>"
                           if x["sel"] else "")
                fw = 900 if x["sel"] else 700
                trs += (
                    f"<tr style='background:{rbg}'>"
                    f"<td style='border:1px solid {c['border']};padding:5px 9px;text-align:right;"
                    f"color:{c['text']};font-weight:{fw};white-space:nowrap;font-size:12px;'>"
                    f"{_m2(x['strike'])} <span style='color:{gray};'>({x['delta']:.2f})</span>{selmark}</td>"
                    f"<td style='border:1px solid {c['border']};padding:5px 9px;text-align:right;"
                    f"color:{gray};font-size:11px;'>{x['otm']*100:.0f}%{arrow}</td>"
                    f"<td style='border:1px solid {c['border']};padding:5px 9px;text-align:right;"
                    f"color:{px_col};font-weight:{fw};font-size:12px;white-space:nowrap;'>"
                    f"{sign}{_money(x['px']*100)}{_psub(x['px'])}</td></tr>")
            return (
                f"<table style='border-collapse:collapse;width:100%;'>"
                f"<thead><tr><th colspan='3' style='background:{c['raised']};color:{lcol};"
                f"border:1px solid {c['border']};padding:5px 9px;text-align:left;font-weight:900;"
                f"font-size:9.5px;letter-spacing:.4px;text-transform:uppercase;'>{label}</th></tr>"
                f"<tr>" + "".join(
                    f"<th style='background:{c['panel']};color:{gray};border:1px solid {c['border']};"
                    f"padding:4px 9px;text-align:right;font-weight:800;font-size:9.5px;'>{h}</th>"
                    for h in ("STRIKE (Δ)", f"OTM{arrow}", pxlbl))
                + f"</tr></thead><tbody>{trs}</tbody></table>")

        for r in rows:
            best = r.get("best")
            puts, calls = r["puts"], r["calls"]
            dte = r["dte"]
            # Flight-picker: pick one PUT (outbound) + one CALL (return) → live NET + AOR.
            exp_hdr = (f"<div style='display:flex;align-items:center;gap:8px;flex-wrap:wrap;"
                       f"padding:9px 13px;background:{c['panel']};border:1px solid {c['border']};"
                       f"border-radius:10px 10px 0 0;border-bottom:none;'>"
                       f"<span style='font-size:13px;font-weight:900;color:{c['text']};'>{_fmt_exp(r['exp'])}</span>"
                       f"<span style='font-size:11px;color:{gray};'>· {dte}d · spot {_m2(spot)}</span>"
                       + (f"<span style='color:{c['pos']};font-weight:900;font-size:10px;'>◀ best pair</span>" if best else "")
                       + "<span style='margin-left:auto;font-size:10px;color:" + gray + ";'>pick a put + a call ↓</span></div>")
            st.markdown(exp_hdr, unsafe_allow_html=True)

            pdef = next((i for i, x in enumerate(puts) if x["sel"]), 0)
            cdef = next((i for i, x in enumerate(calls) if x["sel"]), 0)
            kb = f"turbo_{tk}_{r['exp']}"
            # radio labels render as MARKDOWN → escape '$' (else it starts LaTeX math and garbles)
            esc = lambda v: _money(v).replace("$", "\\$")
            cpa, cca = st.columns(2)
            with cpa:
                pi = st.radio("🟢 SELL PUT · engine (credit)", list(range(len(puts))), index=pdef,
                              format_func=lambda i: f"\\${puts[i]['strike']:,.0f} · {puts[i]['delta']:.2f}Δ · "
                                                    f"{puts[i]['otm']*100:.0f}%↓ · +{esc(puts[i]['px']*100)}",
                              key=kb + "_p")
            with cca:
                ci = st.radio("🟡 BUY CALL · 40Δ upside (cost)", list(range(len(calls))), index=cdef,
                              format_func=lambda i: f"\\${calls[i]['strike']:,.0f} · {calls[i]['delta']:.2f}Δ · "
                                                    f"{calls[i]['otm']*100:.0f}%↑ · −{esc(calls[i]['px']*100)}",
                              key=kb + "_c")
            sp, sc = puts[pi], calls[ci]
            net_credit = sp["px"] * 100 - sc["px"] * 100
            collat = sp["strike"] * 100
            aor = (net_credit / collat * 365 / dte * 100) if (collat and dte) else 0.0
            down_be = sp["strike"] - sp["px"]
            fin_pct = (sc["px"] / sp["px"]) if sp["px"] else 0.0
            net_col = c["pos"] if net_credit > 0 else c["neg"]
            aor_col = c["pos"] if aor > 0 else c["neg"]
            net_line = (
                f"<div style='padding:11px 15px;background:{c['raised']};border:1px solid {c['border']};"
                f"border-radius:0 0 10px 10px;display:flex;align-items:center;gap:18px;flex-wrap:wrap;'>"
                f"<div><div style='font-size:9px;font-weight:800;letter-spacing:.4px;color:{gray};'>NET CREDIT</div>"
                f"<div style='font-size:20px;font-weight:950;color:{net_col};'>{_money(net_credit)}</div></div>"
                f"<div><div style='font-size:9px;font-weight:800;letter-spacing:.4px;color:{gray};'>AOR</div>"
                f"<div style='font-size:20px;font-weight:950;color:{aor_col};'>{aor:.0f}%</div></div>"
                f"<span style='color:{gray};font-size:12px;'>sell {sp['delta']:.2f}Δ ${sp['strike']:,.0f} put × "
                f"buy {sc['delta']:.2f}Δ ${sc['strike']:,.0f} call</span>"
                f"<span style='margin-left:auto;color:{gray};font-size:12px;'>call eats "
                f"<b style='color:{c['text']}'>{fin_pct*100:.0f}%</b> · down BE "
                f"<b style='color:{c['text']}'>{_m2(down_be)}</b> · collat "
                f"<b style='color:{c['text']}'>{_money(collat)}</b></span></div>")
            st.markdown(net_line, unsafe_allow_html=True)

    rules_card(c,
               "<b>JP Turbo Trade</b> — a short put <b>finances a long call</b> on an oversold name, "
               "same expiry, structured to <b>keep a net credit</b>. Fear (high VIX) funds leveraged upside.",
               [("Buy CALL", "≈40Δ, the real upside leg (goal — tunable)"),
                ("Sell PUT", "≈30Δ engine below spot — its premium finances the call"),
                ("Net credit", "put premium − call cost stays <b>positive</b> → a 6-month drift still paid you"),
                ("Horizon", "6–7 months out (min 6mo) — long enough for the short put to throw off real premium"),
                ("Trigger", "oversold (RSI&lt;30 or ≤ lower BB) + elevated VIX — ⚡ badge; a bullish reversal candle (🔨 Hammer / 🟢 Engulf) confirms the bounce"),
                ("Downside", "open below the put strike — DOWN BE = effective buy-in if assigned (it's a wheel restart, not a loss)"),
                ("Pricing", "put credit = bid (default) or bid/mid blend · call cost = mid")],
               title="How JP Turbo picks the pair", sub="the rules")


def _render_hedge(c: dict) -> None:
    warn = c.get("warn", c["text"])
    amber = c.get("amber", "#d97706")
    uni = _universe()
    all_stocks = sorted({s for v in uni.values() for s in v})

    # Stock type → Stocks stays live (the type filters the pool). The band controls live in a
    # FORM so Min/Max/weeks/hedge-Δ commit ATOMICALLY on ▶ Go — st.number_input otherwise lets the
    # box value and Streamlit's stored value diverge, so a plain rerun could run a stale band
    # (Jigar Nov 10: boxes showed 0.25/0.32 but the table ran 0.20–0.30).
    # ONE row (Jigar Nov 17): Stock type · Stocks on the LEFT, Side · Live RH on the RIGHT,
    # bottom-aligned so everything shares a baseline. Side + checkbox live OUTSIDE the form → flip instantly.
    c1, c2, cside, cprice, c3 = st.columns([1, 2.2, 0.8, 0.9, 1.0], vertical_alignment="bottom")
    sel_type = c1.selectbox("Stock type", ["All"] + list(uni.keys()), key="csp_type")
    pool = all_stocks if sel_type == "All" else uni.get(sel_type, [])
    tickers = c2.multiselect("Stocks", pool, key="csp_stocks")
    side = cside.segmented_control("Side", ["Put", "Call"], default="Put", key="csp_side",
                                   help="PUT = JP dual-hedge barbell (short PUT + hedges) · "
                                        "CALL = covered-call strike picker (write against shares you own)") or "Put"
    is_call = side == "Call"
    pricing = cprice.segmented_control("Pricing", ["Bid", "Mid"], default="Bid", key="csp_pricing",
                                       help="Bid = the credit you actually collect (default) · "
                                            "Mid = (bid+mid)/2 blend — a step above bid, more optimistic") or "Bid"
    use_mid = pricing == "Mid"
    live_rh = c3.checkbox("⚡ Live RH price", value=False, key="csp_live_rh",
                          help="Show the live Robinhood last price instead of the ~15-min delayed CBOE spot")

    # Real expiry Fridays instead of week buckets (Jigar Nov 17: dates are easier to read).
    # Default to a SINGLE expiry — the one nearest 30 DTE without going over (Jigar Dec 26:
    # don't pre-select a spread of dates; pick ~30d and I'll add more myself).
    fridays = _expiry_fridays(6)
    exp_opts = [iso for iso, _ in fridays]
    exp_lbl = dict(fridays)
    _dte = lambda iso: (date.fromisoformat(iso) - date.today()).days
    _le30 = [iso for iso in exp_opts if _dte(iso) <= 30]
    exp_default = [max(_le30, key=_dte)] if _le30 else (exp_opts[:1] or [])

    with st.form("csp_band", border=False):
        if is_call:
            ca, cb, cd, cg = st.columns([1.9, 0.7, 0.7, 0.6])
        else:
            ca, cb, cd, ce, cf, cg = st.columns([1.5, 0.6, 0.6, 0.7, 0.7, 0.6])
        esel = ca.multiselect("Expiry dates", exp_opts, default=exp_default,
                              format_func=lambda x: exp_lbl.get(x, x), key="csp_exps")
        dmin = cb.number_input("Min Δ", min_value=0.01, max_value=0.95, value=0.20,
                               step=0.01, format="%.2f", key="csp_dmin")
        dmax = cd.number_input("Max Δ", min_value=0.01, max_value=0.95, value=0.45,
                               step=0.01, format="%.2f", key="csp_dmax")
        if is_call:
            put_d = call_d = HEDGE_DELTA                      # no hedges in the covered-call picker
        else:
            put_d = ce.number_input("PUT hedge Δ", min_value=0.02, max_value=0.40, value=0.10,
                                    step=0.01, format="%.2f", key="csp_putd")
            call_d = cf.number_input("CALL hedge Δ", min_value=0.02, max_value=0.40, value=0.10,
                                     step=0.01, format="%.2f", key="csp_calld")
        cg.markdown("<div style='height:1.72rem'></div>", unsafe_allow_html=True)   # align w/ inputs
        go = cg.form_submit_button("▶ Go", type="primary", use_container_width=True,
                                   help="Apply the band + re-pull live chains")
    if go:
        st.cache_data.clear()
    lo, hi = (dmin, dmax) if dmin <= dmax else (dmax, dmin)   # tolerate flipped entry
    today = date.today()
    picked = sorted(esel) or exp_default
    targets = [(iso, max(1, (date.fromisoformat(iso) - today).days)) for iso in picked]

    if not uni:                              # universe unavailable → fall back to typing
        raw = st.text_input("Tickers (comma-separated)", key="csp_tickers", placeholder="AMAT, BE, ALAB")
        tickers = [t.strip().upper() for t in re.split(r"[,\s]+", raw or "") if t.strip()]
    px_lbl = "mid ((bid+mid)/2)" if use_mid else "bid"
    if tickers and is_call:
        st.caption(f"Covered-call Δ {lo:.2f}–{hi:.2f} · premium = **{px_lbl}** you collect · AOR on the strike "
                   f"(the called-away price) · no hedges · CBOE feed (~15-min delayed)")

    for tk in tickers:
        if is_call:                                   # covered-call picker path (no hedges, no barbell)
            _render_cc(c, tk, targets, lo, hi, live_rh, amber, use_mid)
            continue
        is_mega = tk in MEGA
        with st.spinner(f"Loading {tk}…"):
            spot, prev, chg, rows = _candidates(tk, targets, lo, hi, is_mega, put_d, call_d, use_mid, live_rh)
            osold, rsi, below_bb, pctb, lowbb = _oversold(tk)   # run for Mega too — hedges now shown
        live_on = False
        if live_rh:                                   # swap in the live Robinhood last price (60s-cached)
            rh_px = _live_price(tk)
            if rh_px and rh_px > 0:
                spot = rh_px
                if prev:
                    chg = (spot - prev) / prev * 100   # recompute today's move off the live price
                live_on = True

        # ── banner: ticker + spot + the entry-mode badge ──
        chg_html = (f" &nbsp; <span style='font-size:12px;font-weight:800;"
                    f"color:{c['pos'] if chg >= 0 else c['neg']};'>{chg:+.2f}% today</span>"
                    f" <span style='font-size:11px;color:{c['muted']};'>· prev {_m2(prev)}</span>"
                    if (spot and prev) else "")
        # Mega caution tag (hedges are now shown for Mega, but they rarely hold the floor — advisory only)
        mega_tag = ""
        if is_mega:
            mega_tag = (f"<span style='background:{c['muted']}22;color:{c['muted']};border:1px solid {c['muted']}55;"
                        f"border-radius:6px;padding:2px 9px;font-size:11px;font-weight:800;'>"
                        f"⚠️ Mega — hedge rarely holds {FLOOR:.0f}% floor</span> ")
        if osold:
            rtxt = f"RSI {rsi}" if rsi is not None else "oversold"
            bbtxt = " · ≤ lower BB" if below_bb else ""
            badge = (f"<span style='background:{amber}22;color:{amber};border:1px solid {amber};"
                     f"border-radius:6px;padding:2px 9px;font-size:11px;font-weight:800;'>"
                     f"⚡ OVERSOLD ({rtxt}{bbtxt}) — Dual-Hedge CALL recommended</span>")
        else:
            badge = (f"<span style='background:{c['pos']}18;color:{c['pos']};border:1px solid {c['pos']}66;"
                     f"border-radius:6px;padding:2px 9px;font-size:11px;font-weight:800;'>"
                     f"Standard JP — PUT hedge only" + (f" · RSI {rsi}" if rsi is not None else "") + "</span>")
        # RSI + Bollinger %B chips (the two oversold signals that gate the CALL hedge)
        def _chip(lbl: str, val: str, col: str) -> str:
            return (f"<span style='background:{col}1a;color:{col};border:1px solid {col}66;border-radius:6px;"
                    f"padding:2px 8px;font-size:11px;font-weight:800;white-space:nowrap;'>{lbl} {val}</span>")
        chips = ""
        if rsi is not None:
            rcol = c["neg"] if rsi < 30 else amber if rsi < 45 else c["pos"]
            chips += _chip("RSI", f"{rsi:g}", rcol)
        if pctb is not None:
            bcol = c["neg"] if pctb <= 0 else amber if pctb <= 0.2 else c["muted"]
            btxt = f"{pctb * 100:.0f}%" + (f" · low {_m2(lowbb)}" if lowbb else "")
            chips += " " + _chip("%B", btxt, bcol)
        _candle = _candle_chip(c, _candle_signal(tk))
        if _candle:
            chips += " " + _candle
        head = (f"<div style='background:{c['raised']};border:1px solid {c['border']};"
                f"border-radius:10px 10px 0 0;border-bottom:none;padding:10px 15px;margin-top:16px;"
                f"display:flex;align-items:center;gap:8px;flex-wrap:wrap;'>"
                f"<span style='font-size:16px;font-weight:950;color:{c['text']};'>{tk}</span>"
                f"<span style='font-size:17px;font-weight:950;color:{c['text']};'>"
                f"{(('live ' if live_on else 'spot ') + _m2(spot)) if spot else 'no chain data'}</span>"
                + (f"<span style='font-size:9.5px;font-weight:900;letter-spacing:.3px;color:#fff;"
                   f"background:{c['pos']};border-radius:4px;padding:1px 5px;'>⚡ LIVE RH</span>" if live_on else "")
                + f"{chg_html}"
                f"<span style='display:inline-flex;gap:6px;'>{chips}</span>"
                f"<span style='margin-left:auto;'>{mega_tag}{badge}</span></div>")
        st.markdown(head, unsafe_allow_html=True)

        if not rows:
            st.markdown(f"<div style='border:1px solid {c['border']};border-radius:0 0 10px 10px;"
                        f"padding:12px 15px;color:{c['muted']};font-size:13px;'>No puts in the "
                        f"Δ {lo:.2f}–{hi:.2f} band for the selected expiries.</div>", unsafe_allow_html=True)
            continue

        gray = c["muted"]
        esc = lambda v: _money(v).replace("$", "\\$")   # radio labels render as markdown → escape '$'
        # Flight-picker (same as Turbo): group the short-PUT candidates by expiry → ONE picker per
        # expiry. Pick a short strike and its hedges + net AOR + premium recompute live below.
        order, egroups = [], {}
        for r in rows:
            if r["exp"] not in egroups:
                order.append(r["exp"]); egroups[r["exp"]] = []
            egroups[r["exp"]].append(r)

        for exp_iso in order:
            grp = egroups[exp_iso]
            wk, dte = grp[0]["week"], grp[0]["dte"]
            has_best = any(g.get("best") for g in grp)
            def_idx = next((i for i, g in enumerate(grp) if g.get("best")), None)
            if def_idx is None:
                def_idx = max(range(len(grp)), key=lambda i: grp[i]["aor_put"])

            exp_hdr = (f"<div style='display:flex;align-items:center;gap:8px;flex-wrap:wrap;"
                       f"padding:9px 13px;background:{c['panel']};border:1px solid {c['border']};"
                       f"border-radius:10px 10px 0 0;border-bottom:none;'>"
                       f"<span style='font-size:13px;font-weight:900;color:{c['text']};'>{_fmt_exp(exp_iso)}</span>"
                       f"<span style='font-size:11px;color:{gray};'>· {wk}w · {dte}d · spot {_m2(spot)}</span>"
                       + (f"<span style='color:{c['pos']};font-weight:900;font-size:10px;'>◀ best here</span>" if has_best else "")
                       + f"<span style='margin-left:auto;font-size:10px;color:{gray};'>sell ← · → buy hedge</span></div>")
            st.markdown(exp_hdr, unsafe_allow_html=True)

            # Two-sided flight picker: LEFT = short PUT you SELL · RIGHT = PUT hedge you BUY.
            ladder = grp[0].get("hedge_ladder") or []
            cL, cR = st.columns(2)
            # highlight ONLY the deepest-liquidity strike's OI·Vol (green) — the one to pick; rest stay plain
            best_liq = max(range(len(grp)), key=lambda j: (grp[j]["oi"], grp[j]["vol"]))
            pi = cL.radio("SELL PUT (credit)", list(range(len(grp))), index=def_idx,
                          format_func=lambda i, g=grp, b=best_liq: (
                              f"🟢 \\${g[i]['strike']:,.2f} · {g[i]['delta']:.2f}Δ · "
                              f"base {g[i]['base_aor']:.0f}% · +{esc(g[i]['prem'] * 100)} · "
                              + (f":green[**OI {g[i]['oi']:,} · Vol {g[i]['vol']:,}**]" if i == b
                                 else f"OI {g[i]['oi']:,} · Vol {g[i]['vol']:,}")),
                          key=f"hedge_sell_{tk}_{exp_iso}")
            r = grp[pi]
            # default the hedge to the auto-pick nearest the short (r["ph"]), else the richest rung
            hdef = next((j for j, h in enumerate(ladder) if r["ph"] and h["strike"] == r["ph"]["strike"]), 0)
            if ladder:
                hj = cR.radio("BUY PUT hedge (cost)", list(range(len(ladder))), index=hdef,
                              format_func=lambda j, L=ladder: f"🔵 \\${L[j]['strike']:,.2f} · {L[j]['delta']:.2f}Δ · "
                                                              f"−{esc(L[j]['cost'] * 100)}",
                              key=f"hedge_buy_{tk}_{exp_iso}")
                hedge = ladder[hj]
            else:
                hedge = r["ph"]
            # recompute the pair live from the two picks (CALL hedge stays the auto upside leg)
            ch = r["ch"]
            pc = hedge["cost"] if hedge else 0.0
            cc = ch["cost"] if ch else 0.0
            prem = r["prem"]; k = r["strike"]; dte = r["dte"]
            aor_put = (csp_pricing.aor(prem - pc, k, dte) or 0.0) if hedge else r["base_aor"]
            aor_jp = (csp_pricing.aor(prem - pc - cc, k, dte) or 0.0) if (hedge or ch) else r["base_aor"]
            net_kept = (prem - pc - cc) * 100
            ph_txt = (f"<span style='color:{c['pos']}'>buy PUT</span> {_m2(hedge['strike'])} ({hedge['delta']:.2f}) "
                      f"<b style='color:{c['neg']}'>−{_money(pc * 100)}</b>" if hedge else
                      f"<span style='color:{gray}'>no PUT hedge</span>")
            ch_txt = (f"<span style='color:{amber}'>CALL</span> {_m2(ch['strike'])} ({ch['delta']:.2f}) "
                      f"<b style='color:{c['neg']}'>−{_money(cc * 100)}</b>" if ch else
                      f"<span style='color:{gray}'>CALL —</span>")
            aor_put_col = c["pos"] if aor_put >= FLOOR else amber if aor_put >= 30 else c["neg"]
            aor_jp_col = c["pos"] if aor_jp >= 40 else gray
            emj, _vn = _verdict(aor_put, is_mega)

            def _stat(lbl, val, col):
                return (f"<div><div style='font-size:9px;font-weight:800;letter-spacing:.4px;color:{gray};'>{lbl}</div>"
                        f"<div style='font-size:19px;font-weight:950;color:{col};'>{val}</div></div>")
            net_line = (
                f"<div style='padding:11px 15px;background:{c['raised']};border:1px solid {c['border']};"
                f"border-radius:0 0 10px 10px;display:flex;align-items:center;gap:18px;flex-wrap:wrap;'>"
                + _stat("AOR no-hedge", f"{r['base_aor']:.0f}%", c["text"])      # raw rate on the premium
                + _stat("AOR after hedge", f"{aor_put:.0f}%", aor_put_col)       # after PUT hedge — your 36–40% rule
                + _stat("premium", _money(prem * 100), c["pos"])                 # gross credit you collect
                + _stat("net kept", _money(net_kept), c["text"])                 # what's left after every hedge
                + f"<span style='margin-left:auto;font-size:13.5px;color:{gray};'>"
                  f"<b style='color:{c['text']};'>TRADE</b> · sell {r['delta']:.2f}Δ "
                  f"{_m2(k)} put (+{_money(prem * 100)}) · {ph_txt} · {ch_txt} &nbsp;{emj}</span></div>")
            st.markdown(net_line, unsafe_allow_html=True)

    if is_call:
        rules_card(c,
                   "<b>Covered-call picker</b> — lists every <b>CALL</b> in the Δ band you could write against "
                   "shares you already own, with the premium you collect and the annualized return.",
                   [("Strike band", "every call with Δ in your Min–Max band, at each picked expiry"),
                    ("Premium", "the <b>bid</b> — the credit you actually collect writing the call"),
                    ("AOR", "premium ÷ strike × (365 ÷ DTE) — annualized on the called-away price"),
                    ("OTM %", "how far the strike sits above spot — your upside room before called away"),
                    ("Best", "the ◀ best row is the richest AOR in the band"),
                    ("No hedges", "covered by your shares — no PUT/CALL hedge, no barbell"),
                    ("Expiries", "pick the actual Fridays; each maps to the nearest writable chain expiry")])
        return
    rules_card(c,
               "",   # lead blurb removed — just the numbered steps
               [("Short strike", "30Δ PUT — the income leg, fat premium"),
                ("PUT hedge", "closest to 10Δ below the short, keeping AOR after hedge ≥ 36%"),
                ("CALL hedge", "only when oversold at the lower BB (Full JP); otherwise PUT-only"),
                ("Pricing", "mid on every leg (not bid)"),
                ("Hedge DTE", "= short DTE (match-DTE); no GTC — hold to expiration"),
                ("Mega flagged", "NVDA/AMZN/TSLA/AVGO/META get a ⚠️ caution tag (hedge rarely holds the 36% floor) but the PUT/CALL hedges + AOR-after-hedge are now shown, same as any stock")])


# ── Tab shell: Hedge (the JP dual-hedge barbell) · Turbo (put-financed call) ──
def render(c: dict) -> None:
    st.markdown(f"<div style='display:flex;align-items:baseline;gap:12px;flex-wrap:wrap;margin:2px 0 6px'>"
                f"<span style='font-size:22px;font-weight:900;color:{c['text']}'>🛡️ JP Trade Builder</span>"
                f"<span style='font-size:12.5px;color:{c['muted']}'>pick the strikes — never places an order</span>"
                f"</div>", unsafe_allow_html=True)
    t_hedge, t_turbo = st.tabs(["🛡️ Hedge", "🚀 Turbo"])
    with t_hedge:
        _render_hedge(c)
    with t_turbo:
        _render_turbo(c)
