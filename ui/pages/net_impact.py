"""🐋 Net Impact — "what are the options desks doing today?"

A per-ticker net-premium flow chart in the style of Unusual Whales' Top Net Impact
chart, built from the public CBOE delayed option chain (one request per ticker, no
token). For every ticker in the trading universe (Index · Core · Growth · Spec) plus
IWM we sum today's option $ traded:

    Call $  = Σ (call volume × mid × 100)      ← dollars flowing through calls
    Put  $  = Σ (put  volume × mid × 100)      ← dollars flowing through puts
    NET  $  = Call $ − Put $                    ← bullish (+) vs bearish (−) tilt

Sorted most-bullish → most-bearish, drawn as a diverging bar from a center zero line.

HONEST CAVEAT vs Unusual Whales: UW classifies every single print on the tape as
bid-side (bearish) vs ask-side (bullish) and weights by premium. That classified
time-and-sales tape is a paid feed we don't have. This tool is VOLUME-weighted, not
buy/sell-classified — so it reads "where the option dollars are concentrated today,"
not "institutions bought calls." Directionally the same chart; one notch cruder.

CBOE delayed quotes are ~15-min delayed intraday and show the prior session off-hours
(by design — no greeks/flow after hours). Reads a public JSON; never places an order.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date as _date

import requests
import streamlit as st

from services import gsheet
from services.cache import cached
from ui.pages.stock_scope import signal_bias, signals_html, signals_header_html, ticker_signals
from ui.rules_card import rules_card

_CBOE = "https://cdn-api.cboe.com/api/global/delayed_quotes/options/{sym}.json"
_HDRS = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.cboe.com/"}

# Indices / ETFs to append to the wheel universe so the broad-market tilt shows up
# (SPY + QQQ already live in the 0-Index watchlist bucket; IWM is the small-cap read).
_EXTRA_ETFS = ["IWM"]
# Broad index / leveraged ETFs — their option $ is 10–50× any single name (the most
# liquid options on earth), so they squash the chart. The View toggle isolates them.
_ETF_SET = {"QQQ", "SPY", "IWM", "SOXL", "TQQQ"}
# Watchlist buckets that make up the daily trading universe. 04-Scanner (discovery,
# ~85 names) is intentionally excluded — too slow and not the book.
_UNIVERSE_TYPES = ("0-Index", "01-Core", "02-Growth", "03-Speculative")


def _safe_float(v, d: float = 0.0) -> float:
    try:
        f = float(v)
        return d if f != f else f
    except Exception:
        return d


@cached(120)        # intraday flow — refresh every 2 min, don't hammer CBOE on reruns
def _net_impact(ticker: str) -> dict | None:
    """One CBOE request → {spot, chg, call_prem, put_prem, net, total, call_vol,
    put_vol} in whole dollars. Returns None if the feed has no usable chain."""
    sym = ticker.strip().upper()
    try:
        r = requests.get(_CBOE.format(sym=sym), headers=_HDRS, timeout=15)
        if r.status_code != 200:
            return None
        d = (r.json() or {}).get("data") or {}
    except Exception:
        return None
    opts = d.get("options") or []
    spot = _safe_float(d.get("current_price")) or _safe_float(d.get("close"))
    if not opts:
        return None
    chg = _safe_float(d.get("price_change_percent"))
    call_prem = put_prem = 0.0
    call_vol = put_vol = 0
    for o in opts:
        occ = o.get("option") or ""
        if len(occ) < 15:
            continue
        kind = occ[len(occ) - 9]                       # C / P (right-anchored OCC)
        vol = _safe_float(o.get("volume"))
        if vol <= 0 or kind not in ("C", "P"):
            continue
        bid = _safe_float(o.get("bid")); ask = _safe_float(o.get("ask"))
        px = (bid + ask) / 2 if (bid > 0 and ask > 0) else _safe_float(o.get("last_trade_price"))
        if px <= 0:
            continue
        dollars = vol * px * 100
        if kind == "C":
            call_prem += dollars; call_vol += int(vol)
        else:
            put_prem += dollars; put_vol += int(vol)
    if call_prem == 0 and put_prem == 0:
        return None
    return {
        "ticker": sym, "spot": spot, "chg": chg,
        "call_prem": call_prem, "put_prem": put_prem,
        "net": call_prem - put_prem, "total": call_prem + put_prem,
        "call_vol": call_vol, "put_vol": put_vol,
    }


def _universe() -> list[str]:
    try:
        _types, by = gsheet.watchlist_by_type()
    except Exception:
        by = {}
    out: list[str] = []
    for t in _UNIVERSE_TYPES:
        out.extend(by.get(t, []))
    for e in _EXTRA_ETFS:
        if e not in out:
            out.append(e)
    # de-dup, preserve order
    seen: set[str] = set()
    return [x for x in out if not (x in seen or seen.add(x))]


def _scan(tickers: list[str]) -> list[dict]:
    rows: list[dict] = []
    with ThreadPoolExecutor(max_workers=12) as ex:
        for res in ex.map(_net_impact, tickers):
            if res:
                rows.append(res)
    return rows


def _m(v: float) -> str:
    """$ in millions, UW-style: $694.2M / -$278.8M / <$0.1M."""
    sign = "-" if v < 0 else ""
    a = abs(v)
    if a < 1e5:
        return f"{sign}<$0.1M"
    return f"{sign}${a/1e6:,.1f}M"


def _mom_text(ticker: str, r: dict, sig: dict | None) -> str:
    """Plain-text hover summary for a bar: FLOW (what the bar shows) + MOMENTUM (the signals
    verdict), in words — so hovering a green bar that reads BEAR explains itself. No <, >, or
    quotes so it is safe inside an HTML title attribute."""
    flow = "more call $ than put $" if r["net"] >= 0 else "more put $ than call $"
    base = f"{ticker} — FLOW: {'bullish' if r['net'] >= 0 else 'bearish'} ({_m(r['net'])}, {flow})"
    if not sig:
        return base + "  |  MOMENTUM: n/a"
    parts = []
    rsi = sig.get("rsi")
    parts.append(f"RSI {rsi:.0f}" if rsi is not None else "RSI –")
    parts.append(f"BB {sig.get('bb', '–')}")
    parts.append("MACD up" if sig.get("macd_up") else "MACD down")
    hm = sig.get("hm")
    if hm in ("GOLD", "RED"):
        parts.append(f"HM {'gold' if hm == 'GOLD' else 'red'} {sig.get('days', 0)}d")
    if sig.get("candle"):
        parts.append(f"{sig['candle']} candle")
    sk = sig.get("stoch_k")
    if sk is not None:
        tag = {"green": " turning up", "hot": " overbought", "oversold": " oversold"}.get(
            sig.get("stoch_state"), "")
        parts.append(f"Stoch {sk:.0f}{tag}")
    return f"{base}  |  MOMENTUM: {signal_bias(sig)} — " + ", ".join(parts)


def render(c: dict) -> None:
    pos, neg, text, mut = c["pos"], c["neg"], c["text"], c["muted"]
    panel, raised, border, bsoft = c["panel"], c["raised"], c["border"], c["border_soft"]
    accent, amber = c["accent"], c["amber"]

    # ── Header ────────────────────────────────────────────────────────────────
    st.markdown(
        f"<div style='display:flex;align-items:baseline;gap:12px;flex-wrap:wrap;margin:2px 0 2px'>"
        f"<span style='font-size:26px;font-weight:900;color:{text}'>🐋 Net Impact</span>"
        f"<span style='font-size:13px;color:{mut}'>where the option dollars are flowing today "
        f"· call $ − put $ per ticker</span></div>",
        unsafe_allow_html=True,
    )

    # ── Control bar: extra tickers + universe size + Refresh ───────────────────
    cL, cIn, cR = st.columns([3.2, 1.8, 1], vertical_alignment="bottom")
    with cIn:
        extra_raw = st.text_input("➕ Add tickers", value="ORCL", key="ni_extra",
                                  placeholder="ORCL, DELL, …",
                                  help="Scan extra names beyond your watchlist universe "
                                       "(comma-separated). Edit or clear any time.")
    with cR:
        if st.button("↻ Refresh", use_container_width=True):
            _net_impact.clear()
            st.rerun()
    extras = [t.strip().upper() for t in re.split(r"[,\s]+", extra_raw or "") if t.strip()]
    uni = _universe()
    for e in extras:                      # append custom names, de-duped, keep order
        if e not in uni:
            uni.append(e)
    with cL:
        xtra = f" + {len(extras)} custom" if extras else ""
        st.caption(f"Scanning {len(uni)} tickers · Index · Core · Growth · Spec + IWM{xtra} · "
                   f"CBOE delayed (~15 min) · {_date.today():%b %-d}")

    with st.spinner(f"Reading option flow across {len(uni)} tickers…"):
        rows = _scan(uni)

    if not rows:
        st.warning("No option flow came back from CBOE. If it's after hours the feed "
                   "shows the prior session; otherwise try Refresh in a minute.")
        return

    # ── View toggle: isolate single names from the huge index/ETF flow ────────
    view = st.segmented_control(
        "View", ["All", "Single names", "Indices & ETFs"],
        default="Single names", label_visibility="collapsed",
        help="Index/ETF option $ is 10–50× any single name and squashes the chart. "
             "Each view self-scales to what's shown.",
    ) or "Single names"
    if view == "Single names":
        rows = [r for r in rows if r["ticker"] not in _ETF_SET]
    elif view == "Indices & ETFs":
        rows = [r for r in rows if r["ticker"] in _ETF_SET]
    if not rows:
        st.info("Nothing in this view.")
        return

    rows.sort(key=lambda r: r["net"], reverse=True)            # most bullish → most bearish
    max_abs = max((abs(r["net"]) for r in rows), default=1.0) or 1.0
    tot_call = sum(r["call_prem"] for r in rows)
    tot_put = sum(r["put_prem"] for r in rows)
    net_mkt = tot_call - tot_put
    n_bull = sum(1 for r in rows if r["net"] > 0)
    n_bear = sum(1 for r in rows if r["net"] < 0)

    # ── Summary tiles ─────────────────────────────────────────────────────────
    def _tile(label, val, color, sub=""):
        subh = f"<div style='font-size:11px;color:{mut};font-weight:700;margin-top:2px'>{sub}</div>" if sub else ""
        return (f"<div style='flex:1;min-width:150px;background:{panel};border:1px solid {border};"
                f"border-radius:12px;padding:12px 14px'>"
                f"<div style='font-size:10px;letter-spacing:.5px;text-transform:uppercase;"
                f"color:{mut};font-weight:800'>{label}</div>"
                f"<div style='font-size:22px;font-weight:900;color:{color};margin-top:3px;"
                f"font-variant-numeric:tabular-nums'>{val}</div>{subh}</div>")

    mkt_c = pos if net_mkt >= 0 else neg
    tiles = (
        f"<div style='display:flex;gap:12px;flex-wrap:wrap;margin:6px 0 16px'>"
        f"{_tile('Market Net', _m(net_mkt), mkt_c, 'calls − puts, all names')}"
        f"{_tile('Call Flow', _m(tot_call), pos, 'total $ through calls')}"
        f"{_tile('Put Flow', _m(tot_put), neg, 'total $ through puts')}"
        f"{_tile('Breadth', f'{n_bull} ▲ / {n_bear} ▼', text, 'bullish vs bearish names')}"
        f"</div>")
    st.markdown(tiles, unsafe_allow_html=True)

    # ── Diverging bar chart (the Net Impact chart) ────────────────────────────
    # Two halves around a center zero line: bearish bars grow LEFT (red), bullish
    # bars grow RIGHT (green). Half-width 50% each side; bar width ∝ |net| / max.
    bars = ""
    for r in rows:
        frac = abs(r["net"]) / max_abs
        w = max(frac * 100, 1.2)                               # % of the half-track
        bull = r["net"] >= 0
        col = pos if bull else neg
        valtxt = _m(r["net"])
        tick_c = pos if r["chg"] >= 0 else neg
        # left cell (bearish): bar anchored to the RIGHT edge, value to its left
        # right cell (bullish): bar anchored to the LEFT edge, value to its right
        if bull:
            left_half = "<div style='flex:1'></div>"
            right_half = (
                f"<div style='flex:1;display:flex;align-items:center;gap:7px'>"
                f"<div style='height:15px;width:{w}%;background:{col};border-radius:0 4px 4px 0'></div>"
                f"<span style='font-size:11px;font-weight:700;color:{col};"
                f"font-variant-numeric:tabular-nums;white-space:nowrap'>{valtxt}</span></div>")
        else:
            left_half = (
                f"<div style='flex:1;display:flex;align-items:center;justify-content:flex-end;gap:7px'>"
                f"<span style='font-size:11px;font-weight:700;color:{col};"
                f"font-variant-numeric:tabular-nums;white-space:nowrap'>{valtxt}</span>"
                f"<div style='height:15px;width:{w}%;background:{col};border-radius:4px 0 0 4px'></div></div>")
            right_half = "<div style='flex:1'></div>"
        label = (f"<div style='width:78px;flex:none;text-align:right;padding-right:10px;"
                 f"font-size:12px;font-weight:800;color:{text};white-space:nowrap'>{r['ticker']}"
                 f"<span style='font-size:9.5px;font-weight:700;color:{tick_c};margin-left:5px'>"
                 f"{r['chg']:+.1f}%</span></div>")
        hover = _mom_text(r["ticker"], r, ticker_signals(r["ticker"]))   # flow + momentum, on hover
        bars += (f"<div title='{hover}' style='display:flex;align-items:center;padding:2.5px 0;"
                 f"cursor:help'>"
                 f"{label}<div style='flex:1;display:flex;align-items:center;"
                 f"border-left:2px solid {border}'>{left_half}{right_half}</div></div>")

    st.markdown(
        f"<div style='background:{panel};border:1px solid {border};border-radius:14px;"
        f"padding:14px 16px 16px'>"
        f"<div style='display:flex;justify-content:space-between;font-size:10px;"
        f"text-transform:uppercase;letter-spacing:.5px;color:{mut};font-weight:800;"
        f"padding:0 0 8px 88px'><span style='color:{neg}'>◀ bearish (put $)</span>"
        f"<span style='color:{pos}'>bullish (call $) ▶</span></div>"
        f"{bars}</div>",
        unsafe_allow_html=True,
    )

    # ── Detail table (sorted by magnitude) ────────────────────────────────────
    st.markdown(f"<div style='margin-top:18px'></div>", unsafe_allow_html=True)
    by_mag = sorted(rows, key=lambda r: abs(r["net"]), reverse=True)
    th = (f"text-align:right;padding:7px 10px;font-size:10px;text-transform:uppercase;"
          f"letter-spacing:.4px;color:{mut};font-weight:800;border-bottom:2px solid {border}")
    thl = th.replace("text-align:right", "text-align:left")
    head = (f"<tr><th style='{thl}'>Stock</th><th style='{th}'>Spot</th>"
            f"<th style='{th}'>Chg</th><th style='{th}'>Call $</th><th style='{th}'>Put $</th>"
            f"<th style='{th}'>Net $</th><th style='{th}'>Tilt</th>"
            f"<th style='{th}'>P/C vol</th><th style='{th}'>Total $</th>"
            f"<th style='{thl}'>{signals_header_html(c)}</th></tr>")
    body = ""
    for i, r in enumerate(by_mag):
        bg = raised if i % 2 else panel
        td = f"text-align:right;padding:6px 10px;font-size:12.5px;color:{text};font-variant-numeric:tabular-nums"
        net_c = pos if r["net"] >= 0 else neg
        chg_c = pos if r["chg"] >= 0 else neg
        pcr = (r["put_vol"] / r["call_vol"]) if r["call_vol"] else 0.0
        tilt = ("<span style='color:%s;font-weight:800'>▲ BULL</span>" % pos) if r["net"] >= 0 \
            else ("<span style='color:%s;font-weight:800'>▼ BEAR</span>" % neg)
        body += (
            f"<tr style='background:{bg}'>"
            f"<td style='{td.replace('text-align:right','text-align:left')};font-weight:800'>{r['ticker']}</td>"
            f"<td style='{td}'>${r['spot']:,.2f}</td>"
            f"<td style='{td};color:{chg_c};font-weight:700'>{r['chg']:+.1f}%</td>"
            f"<td style='{td};color:{pos}'>{_m(r['call_prem'])}</td>"
            f"<td style='{td};color:{neg}'>{_m(r['put_prem'])}</td>"
            f"<td style='{td};color:{net_c};font-weight:800'>{_m(r['net'])}</td>"
            f"<td style='{td}'>{tilt}</td>"
            f"<td style='{td};color:{mut}'>{pcr:.2f}</td>"
            f"<td style='{td};color:{mut}'>{_m(r['total'])}</td>"
            f"<td style='text-align:left;padding:6px 10px'>"
            f"{signals_html(c, ticker_signals(r['ticker']))}</td></tr>")
    st.markdown(
        f"<div style='overflow-x:auto;border:1px solid {border};border-radius:12px;margin-top:4px'>"
        f"<table style='width:100%;border-collapse:collapse;min-width:640px'>"
        f"<thead>{head}</thead><tbody>{body}</tbody></table></div>",
        unsafe_allow_html=True,
    )

    # ── How it works ──────────────────────────────────────────────────────────
    rules_card(
        c,
        "A volume-weighted read of today's option dollar flow across your universe — "
        "a free cousin of Unusual Whales' Top Net Impact chart.",
        [
            ("Pull the whole option chain per ticker",
             "one public CBOE delayed-quotes request (~15-min delayed; prior session off-hours)"),
            ("Dollarize every contract with volume",
             "volume × mid × 100, where mid = (bid+ask)/2, else last trade"),
            ("Sum calls and puts separately",
             "Call $ = Σ call dollars · Put $ = Σ put dollars"),
            ("Net = Call $ − Put $",
             "positive = bullish tilt (green, grows right) · negative = bearish (red, grows left)"),
            ("Sort most-bullish → most-bearish",
             "chart by net; table by |net| magnitude"),
            ("Caveat vs Unusual Whales",
             "this is VOLUME-weighted, NOT bid/ask-classified — reads where dollars concentrate, "
             "not proven buying vs selling. UW's classified tape is a paid feed we don't have."),
        ],
        title="How Net Impact is computed",
        sub="the method",
    )
