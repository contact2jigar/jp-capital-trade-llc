"""⛰️ Recovery Portfolio — "if every stock recovered to its average cost, what would
the portfolio be?"

Upload a Fidelity positions CSV. Every account gets its own section (the three wheel
accounts — IRA · LLC · Rollover IRA — first, then the rest). Each section shows the
FULL account value (stocks + options + cash — it ties to your Fidelity account total
to the dollar) and the same portfolio with only the STOCK holdings lifted from today's
price up to their average cost (break-even):

    • Portfolio now   = stocks (now) + options + cash      → matches Fidelity
    • Recovered       = stocks (at average) + options + cash
    • Recovery needed = Recovered − now  (= the stock hole to climb back)

Options & cash are left exactly as they are — only stocks recover. Straight math off
the export; never fetches a quote, never places an order.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime

import streamlit as st

from services import rh, gsheet
from ui import state
from ui.pages.recovery import _num, _money, _tint
from ui.rules_card import rules_card

# Friendly labels for the known accounts (numbers from the real Fidelity export).
# Any account present in the CSV but not listed here falls back to its Account-name column.
ACCT_NAMES = {
    "148537624": "IRA",             # Traditional IRA
    "Z52229635": "LLC",             # Limited Liability Company
    "270254439": "Rollover IRA",
    "264825991": "ROTH IRA",
    "X77951079": "Individual-TOD",  # holds the CRDO LEAP
    "X64917767": "Joint-TOD",
}
# The three wheel accounts render first, in this order; everything else follows by size.
WHEEL_ORDER = ["IRA", "LLC", "Rollover IRA"]
ACCT_TAG = {"IRA": "#58a6ff", "LLC": "#a56bff", "Rollover IRA": "#43c463",
            "ROTH IRA": "#e3a63a", "Individual-TOD": "#f2555a", "Joint-TOD": "#7d8b9a"}
_ACCT_RE = re.compile(r"^[A-Z0-9]{8,12}$")   # guards against CSV trailer/disclaimer rows

# "Sort stocks by" options → key function applied within each account's stock table.
SORT_OPTS = {
    "Recovery $": lambda r: -r["gap"],      # biggest dollar hole first
    "↑ Needed":   lambda r: (r["gap"] <= 0, r["gap_pct"]),  # closest-to-break-even underwater first; ✓-above winners sink to the bottom (default)
    "Stock":      lambda r: r["stock"],     # A–Z
    "Now $":      lambda r: -r["now"],       # largest position first
    "At Avg $":   lambda r: -r["be"],
}


def _parse_accounts(raw: bytes) -> dict:
    """{acct_num: {label, shares:[...], opt, cash}} parsed with a quote-aware CSV reader.

    Fidelity Descriptions like "COINBASE GLOBAL, INC. CLASS A" contain commas, so a
    naive split mis-aligns the value columns — we read it properly here.
    Columns: 0 Account · 1 Account name · 2 Symbol · 4 Qty · 7 Current value ·
             13 Cost basis total · 14 Avg cost.
    Every row's Current value is bucketed (shares / options / cash) so each account
    total ties to Fidelity to the dollar.
    """
    out: dict[str, dict] = {}
    try:
        text = raw.decode("utf-8-sig", errors="replace")
    except Exception:
        return out
    reader = csv.reader(io.StringIO(text))
    try:
        next(reader)                                    # header row
    except StopIteration:
        return out
    for row in reader:
        if len(row) < 8:
            continue
        num = row[0].strip()
        if not _ACCT_RE.match(num):                     # skip disclaimer / blank trailer rows
            continue
        sym = row[2].strip()
        if not sym:
            continue
        label = ACCT_NAMES.get(num) or (row[1].strip() if len(row) > 1 and row[1].strip() else num)
        rec = out.setdefault(num, {"label": label, "shares": [], "opt": 0.0, "cash": 0.0})
        cur = _num(row[7])
        if sym.startswith("-"):                         # option leg
            rec["opt"] += cur
            continue
        up = sym.upper()
        if "**" in sym or "MONEY MARKET" in up or "SPAXX" in up or "FDRXX" in up:
            rec["cash"] += cur                          # money-market sweep
            continue
        if " " in sym or not sym.replace("*", "").isupper():
            rec["cash"] += cur                          # "Pending activity" & other non-ticker cash rows
            continue
        # share row
        if len(row) < 15:
            continue
        qty = _num(row[4])
        cost = _num(row[13])
        avg = _num(row[14])
        if qty <= 0 or cur <= 0:
            continue
        now_px = cur / qty if qty else 0.0
        if cost <= 0:
            # Fidelity has no cost basis for this lot (e.g. transferred-in TSLA / CLS-LLC show "--").
            # Can't compute recovery, so show the holding flagged with basis = current value
            # (0 recovery, not an underwater hole) rather than silently dropping it.
            rec["shares"].append({"stock": sym, "qty": qty, "avg": 0.0, "now_px": now_px,
                                  "now": cur, "be": cur, "gap": 0.0, "gap_pct": 0.0, "no_cost": True})
            continue
        gap = cost - cur                       # + = underwater (hole), − = already above cost
        gap_pct = (avg / now_px - 1) * 100 if now_px else 0.0   # how much it must rise
        rec["shares"].append({"stock": sym, "qty": qty, "avg": avg, "now_px": now_px,
                              "now": cur, "be": cost, "gap": gap, "gap_pct": gap_pct})
    for rec in out.values():
        rec["shares"].sort(key=lambda r: r["gap"], reverse=True)   # biggest hole first
    return out


def _apply_live_prices(accts: dict) -> tuple[int, int]:
    """FIRST PREFERENCE = live Robinhood quotes (real-time brokerage feed); the Fidelity
    CSV snapshot price is only the fallback. Overrides each stock's now_px / now / gap /
    gap_pct in place so the whole page (and the iPhone paste block) reflects the live price.
    Returns (updated, total). Graceful: if RH login is dormant the CSV prices stand."""
    syms = tuple(sorted({r["stock"].upper() for rec in accts.values() for r in rec["shares"]}))
    total = sum(len(rec["shares"]) for rec in accts.values())
    if not syms:
        return 0, total
    try:
        q = rh.extended_quotes(syms)                    # {SYM: {price, prev, move, ext}} · cached
    except Exception:
        q = {}
    n = 0
    for rec in accts.values():
        for r in rec["shares"]:
            live = (q.get(r["stock"].upper()) or {}).get("price")
            if live and live > 0:
                r["now_px"] = live
                r["now"] = live * r["qty"]
                if r.get("no_cost"):                    # unknown basis → keep neutral (basis tracks price)
                    r["be"] = r["now"]; r["gap"] = 0.0; r["gap_pct"] = 0.0
                else:
                    r["gap"] = r["be"] - r["now"]       # + = still underwater vs cost basis
                    r["gap_pct"] = (r["avg"] / live - 1) * 100 if live else 0.0
                r["live"] = True
                n += 1
        rec["shares"].sort(key=lambda x: x["gap"], reverse=True)   # biggest hole first (post-live)
    return n, total


def _roll(acct: dict) -> dict:
    """Per-account totals from a parsed account bucket."""
    sh = acct["shares"]
    s_now = sum(r["now"] for r in sh)
    s_be = sum(r["be"] for r in sh)
    opt, cash = acct["opt"], acct["cash"]
    port_now = s_now + opt + cash
    recovery = s_be - s_now
    return {"s_now": s_now, "s_be": s_be, "opt": opt, "cash": cash,
            "port_now": port_now, "port_rec": port_now + recovery, "recovery": recovery,
            "holes": sum(1 for r in sh if r["gap"] > 0), "n": len(sh)}


def _tradelog_basis() -> dict:
    """{(STOCK, ACCT): break_even_per_share} from the TradeLog PUT-assignment rows —
    break-even = assignment strike − premium collected, weighted by qty. Same source the
    Recovery TOOL uses for its basis. Fills the Fidelity CSV's missing cost basis (e.g. TSLA '--')."""
    try:
        df = gsheet.tradelog()
    except Exception:
        return {}
    if df is None or df.empty:
        return {}
    cols = {str(col).strip(): col for col in df.columns}

    def cell(row, name):
        col = cols.get(name)
        return row[col] if col is not None else ""

    lots: dict = {}
    for _, row in df.iterrows():
        stock = str(cell(row, "Stock")).strip().upper()
        acct = str(cell(row, "Account")).strip().upper()
        status = str(cell(row, "Status")).upper()
        opt = str(cell(row, "Opt Typ")).upper()
        if not stock or not acct:
            continue
        if status.startswith("ASSI") and "PUT" in opt:          # a PUT assignment → a share lot
            k = _num(cell(row, "Strike Price"))
            if k > 0:
                lots.setdefault((stock, acct), []).append(
                    (k, _num(cell(row, "Init Prem")), _num(cell(row, "Qty"))))
    out: dict = {}
    for key, ll in lots.items():
        sh = sum(q for _, _, q in ll)
        if sh > 0:
            out[key] = sum((k - pm) * q for k, pm, q in ll) / sh   # weighted break-even / share
    return out


def _fill_missing_basis(accts: dict) -> int:
    """For holdings Fidelity gave no cost basis (no_cost, e.g. TSLA), fall back to the TradeLog
    break-even. Rows with no TradeLog assignment stay no_cost (shown as N/A). Returns count filled."""
    bmap = _tradelog_basis()
    if not bmap:
        return 0
    n = 0
    for rec in accts.values():
        acct = rec["label"].upper()
        for r in rec["shares"]:
            if not r.get("no_cost"):
                continue
            be_px = bmap.get((r["stock"].upper(), acct))
            if be_px and be_px > 0:
                r["avg"] = be_px
                r["be"] = be_px * r["qty"]
                r["gap"] = r["be"] - r["now"]
                r["gap_pct"] = (be_px / r["now_px"] - 1) * 100 if r["now_px"] else 0.0
                r.pop("no_cost", None)
                r["basis_src"] = "TL"                    # break-even came from the TradeLog, not Fidelity
                n += 1
    return n


def _ordered(accts: dict) -> list:
    """(num, rec, roll) for every account worth showing — wheel accounts first (fixed
    order), then the rest by portfolio value, skipping empty accounts."""
    rolled = [(num, rec, _roll(rec)) for num, rec in accts.items()]
    shown = [t for t in rolled if t[2]["n"] > 0 or abs(t[2]["port_now"]) >= 1]

    def key(t):
        lbl = t[1]["label"]
        wheel = WHEEL_ORDER.index(lbl) if lbl in WHEEL_ORDER else len(WHEEL_ORDER)
        return (wheel, -t[2]["port_now"])
    return sorted(shown, key=key)


def _sheet_tsv(sections) -> str:
    """Tab-separated rows for the manual bridge: paste into a 'RecoveryPortfolio' sheet tab,
    which the iPhone reads. One row per stock holding, plus a CASH and an OPTIONS row per
    account (NowVal = AtAvgVal for those, since only stocks recover) so the iPhone can sum
    every row and still tie each account's portfolio total to Fidelity."""
    lines = ["Account\tStock\tShares\tAvgCost\tNowPx\tNowVal\tAtAvgVal"]
    for _num_, rec, _R in sections:
        label = rec["label"]
        for r in rec["shares"]:
            lines.append(f"{label}\t{r['stock']}\t{r['qty']:g}\t{r['avg']:.4f}\t"
                         f"{r['now_px']:.4f}\t{r['now']:.2f}\t{r['be']:.2f}")
        if abs(rec["cash"]) > 0.005:
            lines.append(f"{label}\tCASH\t\t\t\t{rec['cash']:.2f}\t{rec['cash']:.2f}")
        if abs(rec["opt"]) > 0.005:
            lines.append(f"{label}\tOPTIONS\t\t\t\t{rec['opt']:.2f}\t{rec['opt']:.2f}")
    return "\n".join(lines)


def _tile(c, label, value, color=None, sub=""):
    col = color or c["text"]
    subh = f"<div style='font-size:11px;color:{c['muted']};margin-top:2px'>{sub}</div>" if sub else ""
    return (f"<div style='flex:1;min-width:160px;background:{c['panel']};border:1px solid {c['border']};"
            f"border-radius:12px;padding:12px 15px'>"
            f"<div style='font-size:10.5px;font-weight:700;letter-spacing:1px;text-transform:uppercase;"
            f"color:{c['muted']}'>{label}</div>"
            f"<div style='font-size:22px;font-weight:900;color:{col};margin-top:3px;"
            f"font-variant-numeric:tabular-nums'>{value}</div>{subh}</div>")


def _summary_table(c, sections):
    """One row per account — the at-a-glance breakup under the hero."""
    cols = [("Account", "left"), ("Holdings", "center"), ("Portfolio Now", "right"),
            ("If Recovered", "right"), ("Recovery Needed", "right"), ("Stocks ↑", "right")]
    head = "".join(
        f"<th style='background:{c['raised']};color:{c['text']};border:1px solid {c['border']};"
        f"padding:8px 11px;text-align:{al};font-weight:700;font-size:11.5px;white-space:nowrap;'>{h}</th>"
        for h, al in cols)
    base = f"border:1px solid {c['border']};padding:8px 11px;color:{c['text']};white-space:nowrap;"
    body = ""
    t_now = t_rec = t_gap = 0.0
    for num, rec, R in sections:
        t_now += R["port_now"]; t_rec += R["port_rec"]; t_gap += R["recovery"]
        tag = ACCT_TAG.get(rec["label"], c["accent"])
        dot = (f"<span style='display:inline-block;width:9px;height:9px;border-radius:50%;"
               f"background:{tag};margin-right:8px;vertical-align:middle;'></span>")
        up = R["recovery"] > 0
        gcol = c["neg"] if up else c["pos"]
        gap_s = _money(R["recovery"]) if up else "✓ whole"
        climb = f"+{R['recovery']/R['s_now']*100:.1f}%" if (up and R["s_now"]) else "—"
        body += (
            f"<tr style='background:{c['panel']}'>"
            f"<td style='{base}font-weight:800;'>{dot}{rec['label']}</td>"
            f"<td style='{base}text-align:center;color:{c['muted']};'>{R['n']}</td>"
            f"<td style='{base}text-align:right;font-variant-numeric:tabular-nums;font-weight:700;'>{_money(R['port_now'])}</td>"
            f"<td style='{base}text-align:right;font-variant-numeric:tabular-nums;color:{c['accent']};'>{_money(R['port_rec'])}</td>"
            f"<td style='{base}text-align:right;font-variant-numeric:tabular-nums;font-weight:700;color:{gcol};'>{gap_s}</td>"
            f"<td style='{base}text-align:right;font-variant-numeric:tabular-nums;color:{gcol};'>{climb}</td>"
            f"</tr>")
    tb = f"border:1px solid {c['border']};padding:9px 11px;color:{c['text']};white-space:nowrap;font-weight:900;"
    tclimb = f"+{t_gap/sum(R['s_now'] for _,_,R in sections)*100:.1f}%" if t_gap > 0 and sum(R['s_now'] for _,_,R in sections) else "—"
    body += (
        f"<tr style='background:{c['raised']}'>"
        f"<td style='{tb}'>TOTAL</td>"
        f"<td style='{tb}text-align:center;'>{sum(R['n'] for _,_,R in sections)}</td>"
        f"<td style='{tb}text-align:right;font-variant-numeric:tabular-nums;'>{_money(t_now)}</td>"
        f"<td style='{tb}text-align:right;font-variant-numeric:tabular-nums;color:{c['accent']};'>{_money(t_rec)}</td>"
        f"<td style='{tb}text-align:right;font-variant-numeric:tabular-nums;color:{c['neg'] if t_gap>0 else c['pos']};'>{_money(t_gap)}</td>"
        f"<td style='{tb}text-align:right;font-variant-numeric:tabular-nums;color:{c['neg'] if t_gap>0 else c['pos']};'>{tclimb}</td>"
        f"</tr>")
    return (f"<div style='overflow:auto;border:1px solid {c['border']};border-radius:10px;margin:10px 0 2px;'>"
            f"<table style='border-collapse:collapse;font-size:13px;width:100%;'>"
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>")


def _acct_table(c, rows):
    cols = [("Stock", "left"), ("Shares", "center"), ("Avg Cost", "right"),
            ("Now Px", "right"), ("Now $", "right"), ("At Avg $", "right"),
            ("Recovery $", "right"), ("↑ Needed", "right")]
    head = "".join(
        f"<th style='position:sticky;top:0;background:{c['raised']};color:{c['text']};"
        f"border:1px solid {c['border']};padding:7px 9px;text-align:{al};font-weight:700;"
        f"font-size:11px;white-space:nowrap;'>{h}</th>" for h, al in cols)
    base = f"border:1px solid {c['border']};padding:6px 9px;color:{c['text']};white-space:nowrap;"
    body = ""
    t_now = t_be = t_gap = 0.0
    for r in rows:
        t_now += r["now"]; t_be += r["be"]; t_gap += r["gap"]
        if r.get("no_cost"):                           # Fidelity gave no cost basis → show, but no recovery math
            body += (
                f"<tr style='background:{c['panel']}'>"
                f"<td style='{base}font-weight:800;'>{r['stock']}</td>"
                f"<td style='{base}text-align:center;'>{r['qty']:g}</td>"
                f"<td style='{base}text-align:right;color:{c['muted']};'>N/A</td>"
                f"<td style='{base}text-align:right;font-variant-numeric:tabular-nums;color:{c['muted']};'>${r['now_px']:,.2f}</td>"
                f"<td style='{base}text-align:right;font-variant-numeric:tabular-nums;'>{_money(r['now'])}</td>"
                f"<td style='{base}text-align:right;color:{c['muted']};'>—</td>"
                f"<td style='{base}text-align:right;color:{c['muted']};'>cost N/A</td>"
                f"<td style='{base}text-align:right;color:{c['muted']};'>—</td>"
                f"</tr>")
            continue
        under = r["gap"] > 0
        gcol = c["neg"] if under else c["pos"]
        gap_s = _money(r["gap"]) if under else "✓ above"
        pct_s = f"+{r['gap_pct']:.0f}%" if under else f"{r['gap_pct']:.0f}%"
        avg_mark = (f" <span style='font-size:9px;font-weight:800;color:{c['muted']};' "
                    f"title='break-even from TradeLog (strike − premium); Fidelity had no cost basis'>TL</span>"
                    if r.get("basis_src") == "TL" else "")
        body += (
            f"<tr style='background:{c['panel']}'>"
            f"<td style='{base}font-weight:800;'>{r['stock']}</td>"
            f"<td style='{base}text-align:center;'>{r['qty']:g}</td>"
            f"<td style='{base}text-align:right;font-variant-numeric:tabular-nums;'>${r['avg']:,.2f}{avg_mark}</td>"
            f"<td style='{base}text-align:right;font-variant-numeric:tabular-nums;color:{c['muted']};'>${r['now_px']:,.2f}</td>"
            f"<td style='{base}text-align:right;font-variant-numeric:tabular-nums;'>{_money(r['now'])}</td>"
            f"<td style='{base}text-align:right;font-variant-numeric:tabular-nums;'>{_money(r['be'])}</td>"
            f"<td style='{base}text-align:right;font-variant-numeric:tabular-nums;font-weight:700;color:{gcol};'>{gap_s}</td>"
            f"<td style='{base}text-align:right;font-variant-numeric:tabular-nums;color:{gcol};'>{pct_s}</td>"
            f"</tr>")
    tb = f"border:1px solid {c['border']};padding:7px 9px;color:{c['text']};white-space:nowrap;font-weight:900;"
    body += (
        f"<tr style='background:{c['raised']}'>"
        f"<td style='{tb}'>STOCKS</td><td style='{tb}'></td><td style='{tb}'></td><td style='{tb}'></td>"
        f"<td style='{tb}text-align:right;font-variant-numeric:tabular-nums;'>{_money(t_now)}</td>"
        f"<td style='{tb}text-align:right;font-variant-numeric:tabular-nums;'>{_money(t_be)}</td>"
        f"<td style='{tb}text-align:right;font-variant-numeric:tabular-nums;color:{c['neg'] if t_gap>0 else c['pos']};'>{_money(t_gap)}</td>"
        f"<td style='{tb}'></td></tr>")
    return (f"<div style='overflow:auto;max-height:520px;border:1px solid {c['border']};border-radius:8px;margin-top:8px;'>"
            f"<table style='border-collapse:collapse;font-size:12.5px;width:100%;'>"
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>")


def render(c: dict) -> None:
    ucol, rcol = st.columns([5, 1], vertical_alignment="bottom")
    with ucol:
        up = st.file_uploader("Upload Fidelity positions CSV", type=["csv"], key="recp_up",
                              help="Fidelity → Positions → Download. Kept for this session; re-upload to refresh prices.")
    with rcol:
        if st.button("↻ Clear", use_container_width=True, help="Drop the loaded CSV"):
            state.save_fidelity_raw(None, {})
            st.rerun()
    if up is not None:
        state.save_fidelity_raw(up.getvalue(),
                                {"name": up.name, "time": datetime.now().strftime("%Y-%m-%d %I:%M %p")})

    raw, meta = state.load_fidelity_raw()
    if not raw:
        st.info("Upload your **Fidelity positions CSV** to see, per account, what the portfolio "
                "would be worth if every stock climbed back to its **average cost** — and exactly "
                "how much recovery that takes. Totals tie to your Fidelity account balances.")
        rules_card(c, _LEAD, _STEPS, title="How this tool works", sub="the math")
        return

    accts = _parse_accounts(raw)
    _fill_missing_basis(accts)                          # fill '--' cost basis from TradeLog break-even (e.g. TSLA)
    nlive, ntot = _apply_live_prices(accts)            # RH live price first; CSV snapshot fallback
    sections = _ordered(accts)
    n_pos = sum(s[2]["n"] for s in sections)
    if not sections:
        st.warning("No positions found. Make sure it's the Fidelity **Positions** export (not account history).")
        return

    fname = meta.get("name", "Fidelity CSV") if meta else "Fidelity CSV"
    ftime = meta.get("time", "") if meta else ""
    # Live-price badge: green when Robinhood quotes are driving Now Px, grey when it fell
    # back to the CSV snapshot (RH login dormant / offline).
    if nlive:
        px_badge = (f"<span style='color:{c['pos']};font-weight:800;'>🟢 Live prices · Robinhood "
                    f"({nlive}/{ntot})</span>")
    else:
        px_badge = (f"<span style='color:{c['muted']};font-weight:700;'>⚪ CSV snapshot prices "
                    f"— Robinhood unavailable</span>")
    st.markdown(
        f"<div style='display:flex;gap:14px;flex-wrap:wrap;align-items:center;padding:8px 0 2px;'>"
        f"<span style='color:{c['pos']};font-weight:800;'>✓ Loaded {n_pos} holdings · {len(sections)} accounts</span>"
        f"{px_badge}"
        f"<span style='color:{c['muted']};'>{fname} · {ftime}</span></div>",
        unsafe_allow_html=True)

    # ── Combined summary (ALL parsed accounts, so it ties to Fidelity "All accounts") ──
    allrolls = [_roll(rec) for rec in accts.values()]
    g_now = sum(r["port_now"] for r in allrolls)
    g_rec = sum(r["port_rec"] for r in allrolls)
    g_gap = sum(r["recovery"] for r in allrolls)
    g_snow = sum(r["s_now"] for r in allrolls)
    climb = (g_gap / g_snow * 100) if g_snow else 0.0
    st.markdown(
        f"<div style='display:flex;gap:10px;flex-wrap:wrap;margin:6px 0 4px'>"
        + _tile(c, "Portfolio now", _money(g_now), c["text"],
                sub=("stocks live (RH) + options + cash" if nlive else "stocks + options + cash · ties to Fidelity"))
        + _tile(c, "If stocks recover to avg", _money(g_rec), c["accent"], sub="options & cash unchanged")
        + _tile(c, "Recovery needed", _money(g_gap), c["neg"] if g_gap > 0 else c["pos"],
                sub=f"stocks must rise +{climb:.1f}% on average" if g_gap > 0 else "already whole")
        + "</div>", unsafe_allow_html=True)
    # ── Account breakup table (the at-a-glance summary under the hero) ──
    st.markdown(_summary_table(c, sections), unsafe_allow_html=True)

    # ── Per-account detail ──
    hcol, scol = st.columns([3, 2], vertical_alignment="bottom")
    with hcol:
        st.markdown(f"<div style='font-size:12px;font-weight:700;letter-spacing:1px;text-transform:uppercase;"
                    f"color:{c['muted']};margin:22px 0 2px'>Per-account detail</div>", unsafe_allow_html=True)
    with scol:
        # Pre-seed the selection in session_state (robust across the per-run module
        # reload) instead of relying on `default=`, which wasn't holding its selected
        # state — so clicks now register and the active pill highlights reliably.
        if st.session_state.get("recp_sort") not in SORT_OPTS:
            st.session_state["recp_sort"] = "↑ Needed"
        sort_by = st.segmented_control("Sort stocks by", list(SORT_OPTS),
                                       key="recp_sort", label_visibility="collapsed")
    keyf = SORT_OPTS.get(sort_by or "↑ Needed", SORT_OPTS["↑ Needed"])
    for num, rec, R in sections:
        # Float "cost N/A" holdings (no Fidelity cost basis, e.g. TSLA) to the TOP so they're
        # always visible — otherwise gap=0 buries them with the ✓-above winners at the bottom.
        rows = sorted(rec["shares"], key=lambda r: (not r.get("no_cost", False), keyf(r)))
        label = rec["label"]
        tag = ACCT_TAG.get(label, c["accent"])
        gcol = c["neg"] if R["recovery"] > 0 else c["pos"]
        climb_a = (R["recovery"] / R["s_now"] * 100) if R["s_now"] else 0.0
        st.markdown(
            f"<div style='margin:20px 0 2px;padding:9px 13px;border-left:4px solid {tag};"
            f"background:{_tint(tag, 0.10)};border-radius:8px;'>"
            # line 1 — account + the portfolio headline
            f"<div style='display:flex;align-items:center;gap:12px;flex-wrap:wrap;'>"
            f"<span style='font-size:16px;font-weight:900;color:{c['text']}'>{label}</span>"
            f"<span style='font-size:12px;color:{c['muted']}'>{R['n']} holdings · {R['holes']} underwater</span>"
            f"<span style='flex:1'></span>"
            f"<span style='font-size:12.5px;color:{c['muted']}'>Portfolio now <b style='color:{c['text']}'>{_money(R['port_now'])}</b></span>"
            f"<span style='font-size:12.5px;color:{c['muted']}'>→ recovered <b style='color:{c['accent']}'>{_money(R['port_rec'])}</b></span>"
            f"<span style='font-size:13px;color:{c['muted']}'>Recovery <b style='color:{gcol}'>{_money(R['recovery'])}</b>"
            + (f" <span style='color:{gcol}'>(+{climb_a:.1f}%)</span>" if R["recovery"] > 0 else "") + "</span>"
            f"</div>"
            # line 2 — the breakdown that explains the portfolio number
            f"<div style='font-size:11.5px;color:{c['muted']};margin-top:5px;padding-top:5px;"
            f"border-top:1px solid {_tint(tag, 0.22)};'>"
            f"Stocks <b style='color:{c['text']}'>{_money(R['s_now'])}</b> → "
            f"<b style='color:{c['accent']}'>{_money(R['s_be'])}</b> at avg"
            f" &nbsp;·&nbsp; Options <b style='color:{c['text']}'>{_money(R['opt'])}</b>"
            f" &nbsp;·&nbsp; Cash <b style='color:{c['text']}'>{_money(R['cash'])}</b>"
            f"</div></div>", unsafe_allow_html=True)
        if rows:
            st.markdown(_acct_table(c, rows), unsafe_allow_html=True)

    # ── Copy-for-Sheet export — manual bridge so the iPhone can show these true values ──
    with st.expander("📱 Copy for the iPhone — paste into a 'RecoveryPortfolio' sheet tab"):
        st.caption("Make a tab named **RecoveryPortfolio** in the workbook, click **A1**, and paste "
                   "(use the copy button, top-right of the box). The iPhone reads this tab to show the "
                   "same Recovery Portfolio with your true Fidelity numbers — no CSV upload on the phone. "
                   "Re-paste whenever you upload a fresh CSV. CASH / OPTIONS rows carry each account's "
                   "non-stock value so the portfolio totals still tie to Fidelity.")
        st.code(_sheet_tsv(sections), language=None)

    rules_card(c, _LEAD, _STEPS, title="How this tool works", sub="the math")


_LEAD = ("<b>Question it answers:</b> if every stock I hold recovered back to the price I paid "
         "(the <b>average cost</b> / break-even), what would each account be worth — and how big is "
         "the climb to get there? Portfolio totals tie to your Fidelity account balances; only stocks "
         "recover. Pure arithmetic off your export — nothing is fetched or traded.")

_STEPS = [
    ("Upload Fidelity Positions CSV", "read with a quote-aware parser (so comma-in-name tickers like COIN are correct)"),
    ("Every account gets a section", "the three wheel accounts first, then the rest by size"),
    ("Portfolio now = stocks + options + cash", "every row's Current Value — ties to your Fidelity account total to the dollar"),
    ("Stocks at avg = shares × Average Cost Basis", "the break-even value — each holding's paper loss erased"),
    ("Recovery $ = stocks at avg − stocks now", "the hole to climb; ↑ Needed = how much the stock must rise (avg ÷ now − 1)"),
    ("Options & cash stay as-is", "only stocks recover; short options show as a negative value, exactly as Fidelity reports them"),
]
