"""🛡️ JP Hedge Monitor — track the live value of your JP Dual Hedge legs.

Reads the TradeLogJPStrategy tab (CSP + JP Put Hedge + JP Call Hedge rows) and, for
every HEDGE leg, pulls the option's CURRENT value off the chain so you can see whether
a hedge is firing — and, for the CALL hedge, whether it's time to close.

Doctrine (from memory):
  • PUT hedge  = downside crash insurance → NEVER close, hold to expiration.
  • CALL hedge = upside bounce capture (Full JP) → CLOSE at 5–8× cost (rallies peak
                 and reverse; a GTC sell at 5–8× locks the gain).

So the SIGNAL column is the point of the tool:
  CALL: ×≥8 🟢 CLOSE NOW · 5–8 🟢 CLOSE ZONE · 2–5 🟡 WATCH · <2 ⚪ HOLD
  PUT : always 🔵 HOLD to exp (shown with its multiple so you can see it fire).

Two steps, like the other tools: ↻ Refresh rebuilds from the sheet (fast); ▶ Go pulls
the chains and prices every OPEN hedge with a per-ticker progress bar.

Lookback (Nov 10 2026): pick a Year + Month(s) (filtered by OPEN date) to review a past
window. A leg is CLOSED when its Close Px cell is filled in the log (0 = expired
worthless); closed legs show their booked P/L straight from the log — no chain pull — so
only the still-open legs need ▶ Go."""

from __future__ import annotations

from datetime import date, datetime

import streamlit as st

from services import gsheet, option_chain, yahoo
from ui.rules_card import rules_card

_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


# ── parsers / formatters ─────────────────────────────────────────────────────
def _has_val(x) -> bool:
    """True when a cell actually holds a value — INCLUDING an explicit 0 (expired
    worthless). A blank / dash / nan is NOT a value. Used to decide Close Px = closed."""
    s = str(x).strip()
    return s not in ("", "—", "-", "nan", "NaN", "#REF!", "#N/A", "None")


def _parse_date(x) -> date | None:
    s = str(x).strip()
    if not s or s in ("—", "-", "nan", "NaN"):
        return None
    for fmt in ("%m/%d/%y", "%m/%d/%Y", "%Y-%m-%d", "%m-%d-%y", "%m-%d-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _num(x) -> float:
    try:
        s = str(x).replace("$", "").replace(",", "").replace("%", "").strip()
        return float(s) if s not in ("", "—", "-", "nan", "#REF!", "#N/A") else 0.0
    except Exception:
        return 0.0


def _money(v: float) -> str:
    return ("-$" if v < 0 else "$") + f"{abs(v):,.0f}"


def _m2(v: float) -> str:
    return f"${v:,.2f}"


def _d(d: date | None) -> str:
    return f"{d:%-m/%-d}" if d else "—"


# ── live value of one hedge leg (exact strike, nearest expiry) ────────────────
@st.cache_data(ttl=120, show_spinner=False)
def _hedge_value(ticker: str, strike: float, kind: str, dte_target: int) -> dict | None:
    """Current (bid+mid)/2 mark for the `kind` ('put'/'call') option at `strike`, at the
    expiry nearest `dte_target`. Returns {value, bid, dte, spot} or None."""
    # Wide price bands so a far-OTM 10Δ hedge strike is in the pulled chain.
    df = option_chain.load_chain(ticker, max_dte=dte_target + 10,
                                 lo_band=0.6, hi_band=0.95, cboe_first=False)  # RH-first everywhere
    if df.empty or "type" not in df.columns:
        return None
    spot = _num(df["spot"].iloc[0]) if "spot" in df.columns else 0.0
    side = df[df["type"] == kind]
    if side.empty:
        return None
    for d in sorted(side["dte"].unique(), key=lambda x: abs(int(x) - dte_target)):
        sub = side[side["dte"] == d]
        row = min(sub.to_dict("records"), key=lambda r: abs(_num(r.get("strike")) - strike))
        if abs(_num(row.get("strike")) - strike) <= 0.51:        # exact strike match
            bid = _num(row.get("bid")); ask = _num(row.get("ask"))
            mark = _num(row.get("mark")) or _num(row.get("last"))
            mid = (bid + ask) / 2.0 if (bid > 0 and ask > 0) else mark
            val = (bid + mid) / 2.0 if bid > 0 else (mid or mark)
            return {"value": max(0.0, val), "bid": bid, "dte": int(d), "spot": spot}
    return None


# ── Step 1: POPULATE hedge legs from the JP log (fast, no chains) ─────────────
def _populate() -> dict:
    df = gsheet.tradelog_jp()
    if df.empty:
        return {"empty": "TradeLogJPStrategy is empty.", "legs": []}
    cols = {c.strip(): c for c in df.columns}

    def cell(row, name):
        col = cols.get(name)
        return row[col] if col is not None else ""

    # group CSP strike per (ticker, acct, exp) for context on the hedge rows
    csp_strike: dict[tuple, float] = {}
    rows = []
    for _, r in df.iterrows():
        tkr = str(cell(r, "Ticker")).strip().upper()
        acct = str(cell(r, "Acct")).strip().upper()
        leg = str(cell(r, "Leg")).strip()
        exp = _parse_date(cell(r, "Exp Date"))
        if not tkr or not leg:
            continue
        key = (tkr, acct, exp)
        if leg.upper() == "CSP":
            csp_strike[key] = _num(cell(r, "Strike"))
            continue
        low = leg.lower()
        kind = "put" if "put" in low else "call" if "call" in low else None
        if kind is None:
            continue
        entry = _num(cell(r, "Price"))                  # per-share cost paid (mid)
        qty = _num(cell(r, "Qty")) or 1.0
        opn = _parse_date(cell(r, "Open Date")) or _parse_date(cell(r, "Date"))
        # CLOSED when Close Px is filled (0 = expired worthless; both = closed).
        closed = _has_val(cell(r, "Close Px"))
        cpx = _num(cell(r, "Close Px")) if closed else None
        rec_pl = _num(cell(r, "Leg P/L")) if _has_val(cell(r, "Leg P/L")) else (
            (cpx - entry) * 100 * qty if cpx is not None else None)
        rec_mult = _num(cell(r, "Mult")) if _has_val(cell(r, "Mult")) else (
            (cpx / entry) if (cpx and entry) else None)
        rows.append({
            "tkr": tkr, "acct": acct, "kind": kind, "key": key,
            "strike": _num(cell(r, "Strike")),
            "entry": entry,
            "qty": qty,
            "exp": exp,
            "open": opn,
            "closed": closed,
            "close_px": cpx,
            "rec_pl": rec_pl,
            "rec_mult": rec_mult,
        })
    for r in rows:
        r["csp_strike"] = csp_strike.get(r["key"])
    # calls first within a ticker (the close decision), then puts; grouped by ticker
    rows.sort(key=lambda r: (r["tkr"], r["acct"], 0 if r["kind"] == "call" else 1))
    return {"empty": None, "legs": rows}


def _years(legs: list[dict]) -> list[int]:
    ys = {r["open"].year for r in legs if r.get("open")}
    return sorted(ys, reverse=True) or [date.today().year]


# ── Step 2: PRICE every hedge off the chain ───────────────────────────────────
def _price(legs: list[dict], progress=None) -> list[dict]:
    today = date.today()
    open_legs = [r for r in legs if not r.get("closed")]
    tickers = sorted({r["tkr"] for r in open_legs})
    spot_by: dict[str, float] = {}
    for i, tkr in enumerate(tickers, 1):
        if progress:
            progress(i, len(tickers), tkr)
        for r in [x for x in open_legs if x["tkr"] == tkr]:
            dte = (r["exp"] - today).days if r["exp"] else 21
            v = _hedge_value(tkr, r["strike"], r["kind"], max(1, dte))
            if v:
                r["cur"] = v["value"]; r["dte"] = v["dte"]
                r["spot"] = v["spot"] or spot_by.get(tkr, 0.0)
                if r["spot"]:
                    spot_by[tkr] = r["spot"]
            else:
                r["cur"] = None
                r["dte"] = dte
                r["spot"] = spot_by.get(tkr) or (yahoo.get_price(tkr) or 0.0)
                spot_by[tkr] = r["spot"]
    return legs


def _signal(kind: str, mult: float | None, dte: int) -> tuple[str, str]:
    """(emoji+label, color-key) by the × multiple — SAME for PUT and CALL (Jigar Nov 3):
    ≥8× CLOSE NOW · 5–8× CLOSE ZONE · 2–5× WATCH · <2× HOLD."""
    if mult is None:
        return "— no quote", "muted"
    if mult >= 8:
        return "🔴 CLOSE NOW · 8×+", "neg"
    if mult >= 5:
        return "🟠 CLOSE ZONE · 5–8×", "warn"
    if mult >= 2:
        return "🟡 WATCH", "gold"
    return "🟢 HOLD", "pos"


def _closed_signal(close_px: float | None, mult: float | None) -> tuple[str, str]:
    """Outcome label for a CLOSED hedge leg (Close Px filled in the log)."""
    if close_px is not None and close_px <= 0.0001:
        return "⚪ Expired · $0", "muted"               # hedge lapsed unused (insurance)
    if mult and mult >= 2:
        return f"✓ Closed · {mult:.1f}×", "pos"         # the hedge fired & was banked
    return "✓ Closed", "muted"


def _rules(c: dict) -> None:
    rules_card(c,
               "Tracks the <b>live value of your JP Dual Hedge legs</b> so you can see a hedge "
               "firing — and, for the <b>CALL hedge</b>, whether it's time to close.",
               [("Year / Month", "pick a period to pull — empty months = whole year; filters by OPEN date"),
                ("Status", "CLOSED = Close Px is filled in the log (0 = expired worthless) → booked P/L shown; OPEN = still live"),
                ("Cur / Close", "OPEN → live (bid+mid)/2 mark; CLOSED → the Close Px you recorded"),
                ("× Mult", "current ÷ entry — how many times your cost the hedge is worth"),
                ("Signal", "OPEN: ≥8× 🔴 CLOSE NOW · 5–8× 🟠 CLOSE ZONE · 2–5× 🟡 WATCH · <2× 🟢 HOLD; CLOSED: ✓ booked or ⚪ expired $0"),
                ("Go", "prices only the OPEN legs off the chain; closed legs show booked P/L instantly; Refresh rebuilds from the log")],
               title="How this monitor reads your hedges", sub="the rules")


def render(c: dict) -> None:
    if "hm_pop" not in st.session_state:
        st.session_state["hm_pop"] = _populate()
    years = _years(st.session_state["hm_pop"].get("legs", []))

    cy, cm, cs, cg, crf = st.columns([0.9, 1.9, 1.0, 0.85, 0.9], vertical_alignment="bottom")
    yidx = years.index(date.today().year) if date.today().year in years else 0
    year = cy.selectbox("Year", years, index=yidx, key="hm_year")
    months = cm.multiselect("Month(s)", _MONTHS, default=[], key="hm_months",
                            help="Pick one or more — empty = whole year")
    status_sel = cs.selectbox("Status", ["All", "Open", "Closed"], index=0, key="hm_status",
                              help="Open = still live · Closed = Close Px filled in the log")
    go = cg.button("▶ Go", use_container_width=True, type="primary",
                   help="Price the OPEN hedge legs off the live chain")
    refresh = crf.button("↻ Refresh", use_container_width=True,
                         help="Rebuild from the JP log (fast — no chains)")

    if refresh:
        st.cache_data.clear()
        st.session_state.pop("hm_priced", None)
        st.session_state["hm_pop"] = _populate()
    pop = st.session_state["hm_pop"]
    if pop.get("empty"):
        st.info(pop["empty"]); _rules(c); return
    if not pop.get("legs"):
        st.info("No JP hedge legs found in TradeLogJPStrategy."); _rules(c); return

    # ── filter to Year + Month(s) by OPEN date ──
    mset = {_MONTHS.index(m) + 1 for m in months}      # empty = whole year
    legs = [r for r in pop["legs"]
            if r.get("open") and r["open"].year == year
            and (not mset or r["open"].month in mset)]
    # ── Status filter (All / Open / Closed) ──
    if status_sel == "Open":
        legs = [r for r in legs if not r.get("closed")]
    elif status_sel == "Closed":
        legs = [r for r in legs if r.get("closed")]
    period = f"{', '.join(months) or 'All'} {year}"
    if status_sel != "All":
        period += f" · {status_sel}"
    if not legs:
        st.info(f"No {status_sel.lower() if status_sel != 'All' else ''} JP hedge legs in {period}."); _rules(c); return

    n_closed = sum(1 for r in legs if r.get("closed"))
    n_open = len(legs) - n_closed

    if go:
        st.cache_data.clear()
        st.session_state["hm_priced"] = True
    priced = st.session_state.get("hm_priced", False)

    if priced and n_open:
        open_tkrs = sorted({r["tkr"] for r in legs if not r.get("closed")})
        bar = st.progress(0.0, text=f"Pricing hedges… 0/{len(open_tkrs)}")
        legs = _price(legs, progress=lambda i, t, s: bar.progress(i / t, text=f"Pricing {s} … {i}/{t}"))
        bar.empty()
    elif n_open:
        msg = f"{period}: {n_open} open hedge leg(s) — press ▶ Go to price them live."
        if n_closed:
            msg += f" {n_closed} closed leg(s) already show their booked P/L."
        st.info(msg)

    # live/booked value per leg: closed → Close Px; open → live mark (after Go)
    def _val(r):
        return r["close_px"] if r.get("closed") else r.get("cur")

    # ── summary strip (hedges only) ──
    if priced or n_closed:
        val_legs = [r for r in legs if _val(r) is not None]
        cost_t = sum(r["entry"] * 100 * r["qty"] for r in val_legs)
        cur_t = sum((_val(r) or 0) * 100 * r["qty"] for r in val_legs)
        net_t = cur_t - cost_t
        chips = [
            ("HEDGE LEGS", str(len(legs)), c["text"]),
            ("OPEN", str(n_open), c["accent"] if n_open else c["muted"]),
            ("CLOSED", str(n_closed), c["muted"]),
            ("COST", _money(cost_t), c["muted"]),
            ("VALUE", _money(cur_t), c["pos"] if cur_t >= cost_t else c["text"]),
            ("NET", ("+" if net_t >= 0 else "") + _money(net_t),
             c["pos"] if net_t >= 0 else c["neg"]),
        ]
        cells = "".join(
            f"<div style='flex:1;min-width:92px;padding:8px 12px;border-right:1px solid {c['border']};'>"
            f"<div style='font-size:9.5px;font-weight:900;letter-spacing:.4px;color:{c['muted']};'>{lbl}</div>"
            f"<div style='font-size:17px;font-weight:950;color:{col};margin-top:2px;'>{val}</div></div>"
            for lbl, val, col in chips)
        st.markdown(
            f"<div style='display:flex;flex-wrap:wrap;background:{c['panel']};border:1px solid {c['border']};"
            f"border-left:3px solid {c.get('warn', c['accent'])};border-radius:12px;overflow:hidden;"
            f"margin:2px 0 12px;'>{cells}</div>", unsafe_allow_html=True)

    _table(c, legs, priced)
    _rules(c)


def _table(c: dict, legs: list[dict], priced: bool) -> None:
    gold = c.get("gold", "#f5c518")
    hdrs = ("TICKER", "ACCT", "HEDGE", "STATUS", "STRIKE", "ENTRY", "CUR/CLOSE", "P/L",
            "× MULT", "SIGNAL", "CSP", "OPEN", "EXP", "DTE", "SPOT")
    head = "".join(f"<th style='position:sticky;top:0;background:{c['raised']};color:{c['text']};"
                   f"border:1px solid {c['border']};padding:8px 12px;text-align:{'left' if i < 4 else 'right'};"
                   f"font-weight:800;font-size:12px;white-space:nowrap;'>{h}</th>"
                   for i, h in enumerate(hdrs))
    dash = "…" if priced else "—"
    rows = ""
    for L in legs:
        is_call = L["kind"] == "call"
        is_closed = L.get("closed")
        pbg, pfg = (gold, "#101820") if is_call else (c["pos"], "#ffffff")
        pill = (f"<span style='background:{pbg};color:{pfg};padding:2px 9px;border-radius:5px;"
                f"font-size:11px;font-weight:800;'>{'Call' if is_call else 'Put'}</span>")
        # STATUS pill: CLOSED (muted) vs OPEN (accent)
        sbg = c["muted"] if is_closed else c["accent"]
        status = (f"<span style='background:{sbg};color:#ffffff;padding:2px 9px;border-radius:5px;"
                  f"font-size:10.5px;font-weight:800;'>{'CLOSED' if is_closed else 'OPEN'}</span>")

        if is_closed:                                    # booked values from the log
            cur = L.get("close_px")
            mult = L.get("rec_mult")
            pl = L.get("rec_pl")
            sig_txt, sig_key = _closed_signal(cur, mult)
        else:                                            # live mark (after Go)
            cur = L.get("cur")
            mult = (cur / L["entry"]) if (cur is not None and L["entry"]) else None
            pl = ((cur - L["entry"]) * 100 * L["qty"]) if cur is not None else None
            sig_txt, sig_key = _signal(L["kind"], mult, L.get("dte", 21)) if priced else ("—", "muted")
        sig_col = {"neg": c["neg"], "warn": c.get("warn", "#d97706"), "gold": gold,
                   "pos": c["pos"], "muted": c["muted"]}.get(sig_key, c["text"])
        mult_col = (c["pos"] if (mult and mult >= 5) else gold if (mult and mult >= 2) else c["muted"])
        cur_disp = _m2(cur) if cur is not None else dash
        cells = [
            (L["tkr"], "left", c["text"], 800),
            (L["acct"], "left", c["muted"], 700),
            (pill, "left", c["text"], 700),
            (status, "left", c["text"], 700),
            (_m2(L["strike"]), "right", c["text"], 800),
            (_m2(L["entry"]), "right", c["muted"], 700),
            (cur_disp, "right", c["text"], 800),
            (((("+" if pl >= 0 else "") + _money(pl)) if pl is not None else dash), "right",
             c["pos"] if (pl or 0) > 0 else c["neg"] if (pl or 0) < 0 else c["muted"], 800),
            (f"{mult:.1f}×" if mult is not None else dash, "right", mult_col, 900),
            (sig_txt, "right", sig_col, 900),
            (_m2(L["csp_strike"]) if L.get("csp_strike") else "—", "right", c["muted"], 600),
            (_d(L.get("open")), "right", c["muted"], 600),
            (_d(L["exp"]), "right", c["muted"], 600),
            ("—" if is_closed else (f"{L.get('dte')}d" if priced and L.get("dte") is not None else dash),
             "right", c["muted"], 600),
            ("—" if is_closed else (_m2(L["spot"]) if (priced and L.get("spot")) else dash),
             "right", c["muted"], 600),
        ]
        tds = "".join(f"<td style='border:1px solid {c['border']};padding:7px 12px;text-align:{al};"
                      f"color:{cl};font-weight:{fw};white-space:nowrap;font-size:13px;'>{v}</td>"
                      for v, al, cl, fw in cells)
        rows += f"<tr style='background:{c['panel']};'>{tds}</tr>"
    st.markdown(f"<div style='overflow:auto;max-height:620px;border:1px solid {c['border']};border-radius:9px;'>"
                f"<table style='border-collapse:collapse;width:max-content;min-width:100%;'>"
                f"<thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>", unsafe_allow_html=True)
    st.caption("STATUS: CLOSED = Close Px filled in the log (0 = expired worthless) → shows booked P/L. "
               "OPEN → press ▶ Go for the live mark. Call gold · Put green · close at 5–8× cost.")
