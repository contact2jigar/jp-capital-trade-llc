"""📥 Assignment History — every PUT that got ASSIGNED in the recent window, with the
info needed to replay the cycle in thinkorswim: open date, premium (credit), strike, and
the assignment (Close) date. PUT assignments only — the shares-put-to-you events.

Source of truth = the TradeLog (sheet). A row counts as an assignment when its Status
starts with "ASSI" and the option type is a PUT; the Close Date is when it was assigned."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import streamlit as st

from services import gsheet, yahoo


def _parse_date(x) -> date | None:
    s = str(x).strip()
    if not s or s in ("—", "-", "nan"):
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


def _px_on(hist, d: date | None) -> float | None:
    """Close on/just before date d from a yahoo history frame (nearest trading day)."""
    if hist is None or getattr(hist, "empty", True) or d is None:
        return None
    try:
        sub = hist[hist.index.date <= d]
        row = sub.iloc[-1] if not sub.empty else hist.iloc[0]
        return float(row["Close"])
    except Exception:
        return None


def render(c: dict) -> None:
    pos, neg, text, mut = c["pos"], c["neg"], c["text"], c["muted"]
    raised, bsoft, panel = c["raised"], c["border_soft"], c["panel"]
    blue, purple = c.get("blue", "#3b82f6"), c.get("accent", "#8b5cf6")

    win = st.radio("Assigned within", ["30 days", "2 months", "3 months", "All"],
                   index=1, horizontal=True, key="asg_window")
    days = {"30 days": 30, "2 months": 60, "3 months": 90, "All": None}[win]
    cutoff = (date.today() - timedelta(days=days)) if days else None

    df = gsheet.tradelog()
    if df.empty:
        st.info("TradeLog is empty.")
        return
    cols = {col.strip(): col for col in df.columns}

    def cell(row, name):
        col = cols.get(name)
        return row[col] if col is not None else ""

    # ── collect PUT assignments ──
    rows = []
    for _, r in df.iterrows():
        stock = str(cell(r, "Stock")).strip().upper()
        if stock in ("", "CASH", "VAULT"):
            continue
        if not str(cell(r, "Status")).upper().startswith("ASSI"):
            continue
        if "PUT" not in str(cell(r, "Opt Typ")).upper():
            continue
        assigned = _parse_date(cell(r, "Close Date")) or _parse_date(cell(r, "Exp Date"))
        if cutoff and (assigned is None or assigned < cutoff):
            continue
        opened = _parse_date(cell(r, "Open Date"))
        strike = _num(cell(r, "Strike Price"))
        prem = _num(cell(r, "Init Prem"))            # per-share credit
        qty = _num(cell(r, "Qty"))
        held = (assigned - opened).days if (assigned and opened) else None
        reserve = _num(cell(r, "Cash Reserve")) or (strike * qty * 100)
        rows.append({"stock": stock, "acct": str(cell(r, "Account")).strip().upper(),
                     "opened": opened, "assigned": assigned, "strike": strike,
                     "prem": prem, "qty": qty, "credit": prem * qty * 100,
                     "reserve": reserve, "held": held})

    # ── stock filter (multi-select; empty = all) + sort ──
    fc1, fc2 = st.columns([3, 2])
    options = sorted({x["stock"] for x in rows})
    picked = fc1.multiselect("Stocks (leave empty for all)", options, default=[], key="asg_stocks")
    if picked:
        rows = [x for x in rows if x["stock"] in picked]
    sort_by = fc2.selectbox("Sort by",
                            ["Assigned ↓", "Assigned ↑", "Ticker A–Z", "Strike ↓", "Strike ↑",
                             "Unreal P/L ↓ (worst)", "Unreal P/L ↑", "Reserve ↓", "Open date ↓"],
                            key="asg_sort")

    if not rows:
        st.info("No PUT assignments in this window.")
        return

    # ── prices: close on the open date + today's price, fetched once per ticker ──
    tickers = sorted({x["stock"] for x in rows})
    hist_by, now_by = {}, {}
    with st.spinner("Fetching open-date & current prices…"):
        for t in tickers:
            hist_by[t] = yahoo.get_history(t, period="1y")
            now_by[t] = yahoo.get_price(t) or _px_on(hist_by[t], date.today())
    for x in rows:
        x["px_open"] = _px_on(hist_by.get(x["stock"]), x["opened"])
        x["px_assigned"] = _px_on(hist_by.get(x["stock"]), x["assigned"])
        x["px_now"] = now_by.get(x["stock"])
        # Unrealized P/L on the assigned shares vs break-even basis (strike − premium credited).
        basis_ps = x["strike"] - x["prem"]
        x["unreal"] = ((x["px_now"] - basis_ps) * x["qty"] * 100) if x["px_now"] else None

    # ── apply the chosen sort ──
    inf = float("inf")
    sorters = {
        "Assigned ↓":  (lambda d: d["assigned"] or date.min, True),
        "Assigned ↑":  (lambda d: d["assigned"] or date.max, False),
        "Ticker A–Z":  (lambda d: d["stock"], False),
        "Strike ↓":    (lambda d: d["strike"], True),
        "Strike ↑":    (lambda d: d["strike"], False),
        "Unreal P/L ↓ (worst)": (lambda d: d["unreal"] if d["unreal"] is not None else inf, False),
        "Unreal P/L ↑": (lambda d: d["unreal"] if d["unreal"] is not None else -inf, True),
        "Reserve ↓":   (lambda d: d["reserve"], True),
        "Open date ↓": (lambda d: d["opened"] or date.min, True),
    }
    keyf, rev = sorters.get(sort_by, (lambda d: d["assigned"] or date.min, True))
    rows.sort(key=keyf, reverse=rev)

    tot_unreal = sum(x["unreal"] for x in rows if x.get("unreal") is not None)
    esc = lambda s: s.replace("$", "&#36;")   # keep markdown from reading $…$ as LaTeX math
    st.markdown(f"##### 📥 Assignment History &nbsp; "
                f"<span style='color:{mut};font-size:13px'>{len(rows)} PUT assignments · "
                f"reserve {esc(_money(sum(x['reserve'] for x in rows)))} · "
                f"credit {esc(_money(sum(x['credit'] for x in rows)))} · "
                f"unreal <span style='color:{pos if tot_unreal >= 0 else neg};font-weight:700'>"
                f"{esc(_money(tot_unreal))}</span></span>",
                unsafe_allow_html=True)

    def acct_tag(a: str) -> str:
        col = blue if a == "IRA" else purple if a == "LLC" else mut
        return f"<span style='color:{col};font-weight:800'>{a}</span>"

    body = ""
    for x in rows:
        od = f"{x['opened']:%b %-d, %y}" if x["opened"] else "—"
        ad = f"{x['assigned']:%b %-d, %y}" if x["assigned"] else "—"
        pxo = f"${x['px_open']:,.2f}" if x["px_open"] else "—"
        pxa = f"${x['px_assigned']:,.2f}" if x["px_assigned"] else "—"
        pxn = f"${x['px_now']:,.2f}" if x["px_now"] else "—"
        body += (f"<tr><td class='ah-t'>{x['stock']}</td>"
                 f"<td>{acct_tag(x['acct'])}</td>"
                 f"<td>{od}</td>"
                 f"<td style='color:{mut}'>{pxo}</td>"
                 f"<td>${x['strike']:,.0f}</td>"
                 f"<td class='ah-a'>{ad}</td>"
                 f"<td style='color:{mut}'>{pxa}</td>"
                 f"<td style='color:{pos}'>${x['prem']:,.2f}</td>"
                 f"<td style='color:{text};font-weight:700'>{pxn}</td>"
                 f"<td>{_money(x['reserve'])}</td>"
                 f"<td style='color:{pos if (x['unreal'] or 0) >= 0 else neg};font-weight:700'>"
                 f"{_money(x['unreal']) if x['unreal'] is not None else '—'}</td>"
                 f"<td>{x['qty']:.0f}</td></tr>")

    css = (f"<style>.ah-wrap{{max-height:72vh;overflow:auto;border:1px solid {bsoft};border-radius:10px}}"
           f".ah-tbl{{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums;font-size:14px}}"
           f".ah-tbl th{{text-align:right;color:{mut};font-size:10px;font-weight:700;letter-spacing:.4px;"
           f"text-transform:uppercase;padding:9px 12px;background:{raised};border-bottom:1px solid {bsoft};"
           f"position:sticky;top:0;z-index:2}}"
           f".ah-tbl th:first-child,.ah-tbl td:first-child,"
           f".ah-tbl th:nth-child(2),.ah-tbl td:nth-child(2){{text-align:left}}"
           f".ah-tbl td{{text-align:right;padding:9px 12px;border-bottom:1px solid {bsoft};color:{text}}}"
           f".ah-tbl td.ah-t{{font-weight:800}}.ah-tbl td.ah-a{{font-weight:700;color:{text}}}</style>")
    head = "".join(f"<th>{h}</th>" for h in
                   ["Ticker", "Acct", "Open Date", "Px @ Open", "Strike", "Assigned", "Px @ Assd",
                    "Prem/sh", "Px Now", "Reserve", "Unreal P/L", "Qty"])
    st.markdown(css + f"<div class='ah-wrap'><table class='ah-tbl'><thead><tr>{head}</tr></thead>"
                f"<tbody>{body}</tbody></table></div>", unsafe_allow_html=True)
    st.caption(f"Use ‘Sort by’ above to reorder. PUT assignments only (shares put to you). "
               f"Px @ Open / @ Assd = close on the open / assignment date · Px Now = latest "
               f"(as of {date.today():%b %-d, %Y}). Assigned = Close Date (falls back to Exp Date). "
               f"Replay each in thinkorswim.")
