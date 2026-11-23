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
    """Next `n` option-expiry Fridays from tomorrow on, as (iso, 'Nov 21') for the date picker."""
    out: list[tuple[str, str]] = []
    d = date.today() + timedelta(days=1)
    while len(out) < n:
        if d.weekday() == 4:                      # Friday
            out.append((d.isoformat(), d.strftime("%b %d")))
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


def _candidates(ticker: str, targets: list[tuple[str, int]], lo: float, hi: float, is_mega: bool,
                put_d: float = HEDGE_DELTA, call_d: float = HEDGE_DELTA, use_mid: bool = False
                ) -> tuple[float, float, float, list[dict]]:
    """(spot, prev_close, chg_pct, rows) — each row = a short PUT in the Δ band plus its
    paired PUT + CALL hedges and the barbell AOR math (now computed for Mega too).
    `targets` = [(expiry-iso, target-dte)] — each picked expiry maps to the nearest chain DTE."""
    max_dte = max((d for _, d in targets), default=28)
    df = option_chain.load_chain(ticker, max_dte=max_dte + 10, cboe_first=True)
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
                "oi": int(_num(r.get("oi"))), "base_aor": base_aor,
                "ph": ph, "ch": ch, "aor_put": aor_put, "aor_bb": aor_bb,
                "net_kept": (prem - pc - cc) * 100,
            })
    rows.sort(key=lambda x: (x["week"], -x["strike"]))
    # mark the single best QUALIFYING row (highest AOR-after-PUT ≥ floor) for the green highlight
    q = [x for x in rows if x["aor_put"] >= FLOOR]
    if q:
        best = max(q, key=lambda x: x["aor_put"])
        best["best"] = True
    return spot, prev, chg, rows


def _cc_candidates(ticker: str, targets: list[tuple[str, int]], lo: float, hi: float,
                   use_mid: bool = False
                   ) -> tuple[float, float, float, list[dict]]:
    """(spot, prev_close, chg_pct, rows) — COVERED-CALL picker: each row = a CALL in the Δ band
    you could WRITE against shares you own. Premium = bid (the credit you collect); AOR on the
    strike (the called-away price). No hedges, no barbell — just the call chain + income math."""
    max_dte = max((d for _, d in targets), default=28)
    df = option_chain.load_chain(ticker, max_dte=max_dte + 10, cboe_first=True)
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
        spot, prev, chg, rows = _cc_candidates(tk, targets, lo, hi, use_mid)
        _os, rsi, _bb, pctb, lowbb = _oversold(tk)
    live_on = False
    if live_rh:
        rh_px = rh.get_price(tk)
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


def render(c: dict) -> None:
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

    # Real expiry Fridays instead of week buckets (Jigar Nov 17: dates are easier to read). Default ≈ 2/3/4w out.
    fridays = _expiry_fridays(6)
    exp_opts = [iso for iso, _ in fridays]
    exp_lbl = dict(fridays)
    exp_default = exp_opts[1:4] if len(exp_opts) >= 4 else exp_opts

    with st.form("csp_band", border=False):
        if is_call:
            ca, cb, cd, cg = st.columns([1.9, 0.7, 0.7, 0.6])
        else:
            ca, cb, cd, ce, cf, cg = st.columns([1.5, 0.6, 0.6, 0.7, 0.7, 0.6])
        esel = ca.multiselect("Expiry dates", exp_opts, default=exp_default,
                              format_func=lambda x: exp_lbl.get(x, x), key="csp_exps")
        dmin = cb.number_input("Min Δ", min_value=0.01, max_value=0.95, value=0.20,
                               step=0.01, format="%.2f", key="csp_dmin")
        dmax = cd.number_input("Max Δ", min_value=0.01, max_value=0.95, value=0.30,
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
    elif tickers:
        st.caption(f"Short PUT Δ {lo:.2f}–{hi:.2f} · premium = **{px_lbl}** · PUT hedge ≈{put_d:.2f}Δ (below short) · "
                   f"CALL hedge ≈{call_d:.2f}Δ (above spot), buy @ mid · AOR-after-PUT floor {FLOOR:.0f}% · "
                   f"CALL hedge only when **oversold @ lower BB** · Mega hedges shown (caution-flagged) · CBOE feed (~15-min delayed)")

    for tk in tickers:
        if is_call:                                   # covered-call picker path (no hedges, no barbell)
            _render_cc(c, tk, targets, lo, hi, live_rh, amber, use_mid)
            continue
        is_mega = tk in MEGA
        with st.spinner(f"Loading {tk}…"):
            spot, prev, chg, rows = _candidates(tk, targets, lo, hi, is_mega, put_d, call_d, use_mid)
            osold, rsi, below_bb, pctb, lowbb = _oversold(tk)   # run for Mega too — hedges now shown
        live_on = False
        if live_rh:                                   # swap in the live Robinhood last price
            rh_px = rh.get_price(tk)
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
        head = (f"<div style='background:{c['raised']};border:1px solid {c['border']};"
                f"border-radius:10px 10px 0 0;border-bottom:none;padding:10px 15px;margin-top:16px;"
                f"display:flex;align-items:center;gap:8px;flex-wrap:wrap;'>"
                f"<span style='font-size:16px;font-weight:950;color:{c['text']};'>{tk}</span>"
                f"<span style='font-size:12px;font-weight:700;color:{c['muted']};'>"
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
        # grouped header row + column header row
        groups = [("CSP (SHORT)", 8, c["text"]), (f"PUT HEDGE {put_d * 100:.0f}Δ", 2, c["pos"]),
                  (f"CALL HEDGE {call_d * 100:.0f}Δ", 2, amber), ("METRICS", 4, c["text"])]
        grow = "".join(f"<th colspan='{n}' style='background:{c['raised']};color:{col};border:1px solid {c['border']};"
                       f"padding:5px 10px;text-align:center;font-weight:900;font-size:10px;letter-spacing:.5px;"
                       f"text-transform:uppercase;'>{g}</th>" for g, n, col in groups)
        hdrs = ["WK", "EXP", "CURRENT PRICE", "STRIKE", "Δ", "PREM", "BASE AOR", "DTE",
                "STRIKE (Δ)", "COST", "STRIKE (Δ)", "COST",
                "AOR→PUT", "AOR→JP", "NET KEPT", "✓"]
        thead = "".join(f"<th style='background:{c['panel']};color:{c['muted']};border:1px solid {c['border']};"
                        f"padding:6px 10px;text-align:{'left' if i < 2 else 'right'};font-weight:800;"
                        f"font-size:10.5px;white-space:nowrap;'>{h}</th>" for i, h in enumerate(hdrs))

        body = ""
        for r in rows:
            emj, vcolname = _verdict(r["aor_put"], is_mega)
            vcol = c.get(vcolname, c["text"]) if vcolname != "amber" else amber
            if r.get("best"):
                emj = f"{emj} <span style='color:{c['pos']};font-weight:900;font-size:10px;'>◀ best</span>"
            ph, ch = r["ph"], r["ch"]
            def _psub(ps):   # small per-share price under the ×100 total (the limit price to enter)
                return f"<div style='font-size:9.5px;color:{gray};font-weight:600'>${ps:,.2f}/sh</div>"
            ph_strike = f"{_m2(ph['strike'])} <span style='color:{gray};'>({ph['delta']:.2f})</span>" if ph else "—"
            ph_cost = (_money(ph["cost"] * 100) + _psub(ph["cost"])) if ph else "—"
            ch_strike = f"{_m2(ch['strike'])} <span style='color:{gray};'>({ch['delta']:.2f})</span>" if ch else "—"
            ch_cost = (_money(ch["cost"] * 100) + _psub(ch["cost"])) if ch else "—"
            hedge_col = c["text"]
            aor_put_col = c["pos"] if r["aor_put"] >= FLOOR else amber if r["aor_put"] >= 30 else c["neg"]
            cells = [
                (f"{r['week']}w", "left", c["text"], 800),
                (_fmt_exp(r["exp"]), "left", gray, 600),
                (_m2(spot) if spot else "—", "right", gray, 600),
                (_m2(r["strike"]), "right", c["text"], 800),
                (f"{r['delta']:.2f}", "right", gray, 600),
                (_money(r["prem"] * 100)
                 + f"<div style='font-size:9.5px;color:{gray};font-weight:600'>${r['prem']:,.2f}/sh</div>",
                 "right", c["pos"], 800),
                (f"{r['base_aor']:.0f}%", "right", gray, 700),
                (f"{r['dte']}d", "right", gray, 600),
                (ph_strike, "right", hedge_col, 700),
                (ph_cost, "right", hedge_col, 700),
                (ch_strike, "right", hedge_col, 700),
                (ch_cost, "right", hedge_col, 700),
                (f"{r['aor_put']:.0f}%", "right", aor_put_col, 900),
                (f"{r['aor_bb']:.0f}%", "right",
                 c["pos"] if r["aor_bb"] >= 40 else gray, 800 if r["aor_bb"] >= 40 else 700),
                (_money(r["net_kept"]), "right", c["text"], 700),
                (emj, "right", vcol, 900),
            ]
            tds = "".join(f"<td style='border:1px solid {c['border']};padding:7px 10px;text-align:{al};"
                          f"color:{cl};font-weight:{fw};white-space:nowrap;font-size:12.5px;'>{v}</td>"
                          for v, al, cl, fw in cells)
            # green left border = the best qualifying (highest AOR-after-PUT) row — the pick
            lb = f"box-shadow:inset 3px 0 0 {c['pos']};" if r.get("best") else ""
            body += f"<tr style='background:{c['panel']};{lb}'>{tds}</tr>"

        st.markdown(f"<div style='overflow:auto;border:1px solid {c['border']};border-radius:0 0 10px 10px;'>"
                    f"<table style='border-collapse:collapse;width:100%;'>"
                    f"<thead><tr>{grow}</tr><tr>{thead}</tr></thead><tbody>{body}</tbody></table></div>",
                    unsafe_allow_html=True)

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
               "Builds the <b>JP Dual Hedge</b> for each candidate — a fat 30Δ short PUT wrapped in cheap "
               "far-OTM crash insurance, all priced at the <b>mid</b>.",
               [("Short strike", "30Δ PUT — the income leg, fat premium"),
                ("PUT hedge", "closest to 10Δ below the short, keeping AOR after hedge ≥ 36%"),
                ("CALL hedge", "only when oversold at the lower BB (Full JP); otherwise PUT-only"),
                ("Pricing", "mid on every leg (not bid)"),
                ("Hedge DTE", "= short DTE (match-DTE); no GTC — hold to expiration"),
                ("Mega flagged", "NVDA/AMZN/TSLA/AVGO/META get a ⚠️ caution tag (hedge rarely holds the 36% floor) but the PUT/CALL hedges + AOR-after-hedge are now shown, same as any stock")])
