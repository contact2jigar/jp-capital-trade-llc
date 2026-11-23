"""⏮️ Backtest — historical option chain (step 1).

Pick a ticker and how many weeks to rewind; pull the option chain exactly as it
stood on that past date. This is the foundation for backtesting the wheel: to
test "what would a 30Δ CSP written 3 weeks ago have paid?", you first need the
chain from 3 weeks ago — the live feeds (RH / CBOE / yfinance) only know today.

Source: Alpaca historical options (`services.alpaca_hist`). It lists the
contracts that existed in the expiry window, then pulls each contract's daily
bar on the as-of date → the option's price + volume on that day. The underlying's
close that day centres the chain on the money.

Two steps, like the other tools:
  • pick ticker / weeks-back / expiry window / strike band
  • ▶ Pull chain → the reconstructed chain, calls | strike | puts, ATM banded.

Step 1 = see the chain. Next steps (later): pick a strike rule (e.g. 30Δ / % OTM),
roll forward week by week, and tally the premium a strategy would have collected.
"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import streamlit as st

from services import alpaca_hist as ah
from ui.rules_card import rules_card


def _money(v: float) -> str:
    return ("-$" if v < 0 else "$") + f"{abs(v):,.2f}"


def _prev_friday(d: date) -> date:
    """Nudge a weekend as-of date back to Friday (no option bars on weekends)."""
    while d.weekday() >= 5:          # 5=Sat, 6=Sun
        d -= timedelta(days=1)
    return d


def render(c: dict) -> None:
    # ── header ───────────────────────────────────────────────────────────────
    st.markdown(
        f"<div style='display:flex;align-items:baseline;gap:10px;margin:2px 0 10px;'>"
        f"<span style='font-size:22px;font-weight:800;color:{c['text']};'>⏮️ Backtest</span>"
        f"<span style='font-size:12.5px;color:{c['muted']};'>historical option chain — "
        f"rewind the market and pull the chain as it stood</span></div>",
        unsafe_allow_html=True)

    if not ah.available():
        st.error("Alpaca keys not found. Add an `[alpaca.mt]` section "
                 "(api_key / secret_key) to `.streamlit/secrets.toml`.")
        return

    # ── control bar ──────────────────────────────────────────────────────────
    k1, k2, k3, k4, k5, kb = st.columns(
        [1.3, 1.0, 0.9, 0.9, 1.0, 0.9], vertical_alignment="bottom")
    ticker = k1.text_input("Ticker", value=st.session_state.get("bt_tkr", "SPCX"),
                           key="bt_tkr").upper().strip()
    weeks = k2.number_input("Weeks back", min_value=1, max_value=52,
                            value=st.session_state.get("bt_wk", 3), step=1, key="bt_wk")
    max_dte = k3.number_input("Max DTE", min_value=7, max_value=120,
                              value=45, step=1, key="bt_dte",
                              help="Show expiries from the as-of date out to this many days")
    band = k4.number_input("Strike band ±%", min_value=5, max_value=80,
                           value=30, step=5, key="bt_band",
                           help="Only strikes within ±this % of the underlying (keeps it near the money)")
    otype = k5.selectbox("Type", ["All", "Call", "Put"], index=0, key="bt_type")
    pull = kb.button("▶ Pull chain", use_container_width=True, type="primary")

    as_of = _prev_friday(date.today() - timedelta(weeks=int(weeks)))
    st.caption(f"As-of date → **{as_of:%a %b %-d, %Y}**  ·  "
               f"{int(weeks)} week{'s' if weeks != 1 else ''} back from today")

    if pull:
        st.session_state["bt_go"] = {"tkr": ticker, "as_of": as_of.isoformat(),
                                     "dte": int(max_dte), "band": int(band),
                                     "otype": otype.lower()}

    go = st.session_state.get("bt_go")
    if not go:
        st.info("Pick a ticker and weeks-back, then **▶ Pull chain**. "
                "Example: **SPCX**, 3 weeks back.")
        rules_card(c, _LEAD, _STEPS, title="How the backtest chain is built", sub="the steps")
        return

    g_as_of = date.fromisoformat(go["as_of"])
    with st.spinner(f"Pulling {go['tkr']} chain as of {g_as_of:%b %-d, %Y} from Alpaca…"):
        df = ah.historical_chain(go["tkr"], g_as_of, max_dte=go["dte"],
                                 band=go["band"] / 100.0, opt_type=go["otype"])

    if df is None or not len(df):
        err = st.session_state.get("_alpaca_err")
        st.warning(f"No chain returned for **{go['tkr']}** on {g_as_of:%b %-d, %Y}. "
                   "Alpaca options history starts ~Feb 2024; the ticker may also be "
                   "non-optionable or had no prints that day."
                   + (f"\n\n`{err}`" if err else ""))
        rules_card(c, _LEAD, _STEPS, title="How the backtest chain is built", sub="the steps")
        return

    spot = float(df["underlying"].iloc[0])
    expiries = sorted(df["expiry"].unique())

    # ── hero: as-of + underlying ─────────────────────────────────────────────
    st.markdown(
        f"<div style='display:flex;flex-wrap:wrap;gap:0;background:{c['panel']};"
        f"border:1px solid {c['border']};border-left:3px solid {c['accent']};"
        f"border-radius:12px;padding:2px 0;margin:6px 0 12px;'>"
        + _cell(c, "TICKER", go["tkr"], c["text"])
        + _cell(c, "AS-OF", f"{g_as_of:%b %-d, %Y}", c["text"])
        + _cell(c, "UNDERLYING", _money(spot) if spot else "—", c["accent"])
        + _cell(c, "EXPIRIES", str(len(expiries)), c["text"])
        + _cell(c, "CONTRACTS", str(len(df)), c["text"])
        + _cell(c, "SOURCE", "Alpaca", c["muted"])
        + "</div>", unsafe_allow_html=True)

    # ── expiry focus ─────────────────────────────────────────────────────────
    exp_labels = [f"{e:%b %-d}  ·  {(e - g_as_of).days}d" for e in expiries]
    sel = st.selectbox("Expiry", exp_labels, index=0, key="bt_exp")
    exp = expiries[exp_labels.index(sel)]
    sub = df[df["expiry"] == exp]

    st.markdown(_chain_html(c, sub, spot, exp, g_as_of), unsafe_allow_html=True)

    # downloadable raw chain (all expiries)
    st.download_button(
        "⬇ Download full chain (CSV)",
        df.to_csv(index=False).encode(),
        file_name=f"{go['tkr']}_chain_{g_as_of:%Y%m%d}.csv",
        mime="text/csv")

    rules_card(c, _LEAD, _STEPS, title="How the backtest chain is built", sub="the steps")


def _cell(c: dict, lbl: str, val: str, col: str) -> str:
    return (f"<div style='flex:1;min-width:96px;padding:9px 14px;"
            f"border-right:1px solid {c['border']};'>"
            f"<div style='font-size:9.5px;font-weight:900;letter-spacing:.4px;"
            f"color:{c['muted']};'>{lbl}</div>"
            f"<div style='font-size:16px;font-weight:800;color:{col};margin-top:2px;'>{val}</div></div>")


def _chain_html(c: dict, sub: pd.DataFrame, spot: float, exp: date, as_of: date) -> str:
    """Classic chain: CALLS (close·vol) | STRIKE | PUTS (close·vol), ATM banded."""
    calls = sub[sub["type"] == "call"].set_index("strike")
    puts = sub[sub["type"] == "put"].set_index("strike")
    strikes = sorted(set(calls.index) | set(puts.index))
    # nearest strike to spot = ATM anchor
    atm = min(strikes, key=lambda k: abs(k - spot)) if strikes else None

    head = (f"<tr>"
            f"<th style='{_th(c,'right')}'>CALL $</th><th style='{_th(c,'right')}'>CALL vol</th>"
            f"<th style='{_th(c,'center')};background:{c['raised']};'>STRIKE</th>"
            f"<th style='{_th(c,'right')}'>PUT $</th><th style='{_th(c,'right')}'>PUT vol</th>"
            f"</tr>")
    body = []
    for k in strikes:
        cc = calls.loc[k] if k in calls.index else None
        pp = puts.loc[k] if k in puts.index else None
        is_atm = (k == atm)
        cprice = _money(float(cc["close"])) if cc is not None and float(cc["close"]) else "—"
        cvol = f"{int(cc['volume']):,}" if cc is not None and cc["volume"] else "—"
        pprice = _money(float(pp["close"])) if pp is not None and float(pp["close"]) else "—"
        pvol = f"{int(pp['volume']):,}" if pp is not None and pp["volume"] else "—"
        itm_call = k < spot          # call ITM below spot
        itm_put = k > spot           # put ITM above spot
        rowbg = c["nav_active_bg"] if is_atm else "transparent"
        strike_col = c["accent"] if is_atm else c["text"]
        body.append(
            f"<tr style='background:{rowbg};'>"
            f"<td style='{_td(c,'right', c['pos'] if itm_call else c['mid'])}'>{cprice}</td>"
            f"<td style='{_td(c,'right', c['muted'])}'>{cvol}</td>"
            f"<td style='{_td(c,'center', strike_col)};font-weight:800;background:{c['raised'] if not is_atm else c['nav_active_bg']};'>{k:g}</td>"
            f"<td style='{_td(c,'right', c['pos'] if itm_put else c['mid'])}'>{pprice}</td>"
            f"<td style='{_td(c,'right', c['muted'])}'>{pvol}</td>"
            f"</tr>")

    note = (f"<div style='font-size:11px;color:{c['muted']};margin:4px 2px 8px;'>"
            f"Expiry <b style='color:{c['text']}'>{exp:%b %-d, %Y}</b> · "
            f"{(exp - as_of).days} DTE as of {as_of:%b %-d} · underlying "
            f"<b style='color:{c['accent']}'>{_money(spot)}</b> · ATM strike "
            f"<b style='color:{c['accent']}'>{atm:g}</b> · green = ITM · prices are "
            f"that day's close.</div>")
    return (note +
            f"<div style='overflow-x:auto;'><table style='width:100%;border-collapse:collapse;"
            f"font-size:12.5px;font-variant-numeric:tabular-nums;'>"
            f"{head}{''.join(body)}</table></div>")


def _th(c: dict, al: str) -> str:
    return (f"position:sticky;top:0;z-index:1;background:{c['raised']};color:{c['text']};"
            f"border:1px solid {c['border']};padding:7px 12px;text-align:{al};"
            f"font-size:9.5px;font-weight:900;letter-spacing:.4px;")


def _td(c: dict, al: str, col: str) -> str:
    return (f"border:1px solid {c['border']};padding:6px 12px;text-align:{al};color:{col};")


_LEAD = ("A backtest needs the chain from a PAST date — the live feeds only know "
         "today. This rebuilds it from Alpaca's historical options data.")
_STEPS = [
    ("Rewind", "as-of date = today − weeks-back (nudged to Friday if it lands on a weekend)."),
    ("List contracts", "every option on the ticker expiring from the as-of date out to Max DTE."),
    ("Filter near-the-money", "keep strikes within ±band% of the underlying's close that day."),
    ("Price the day", "pull each contract's daily bar and take its close on (or just before) the as-of date — plus volume."),
    ("Centre on spot", "the underlying's close that day sets moneyness and the ATM anchor. Prices = that day's close; greeks/OI aren't in daily bars (modelled later)."),
]
