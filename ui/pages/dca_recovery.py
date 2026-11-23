"""📉 DCA Recovery Planner — get rid of underwater assignments at (or above) your cost.

Idea (Jigar, Nov 2026): for each assigned pile that's underwater, we want to EXIT at cost, not
at a loss. Two levers: (1) dollar-cost-average — buy more at today's lower price so the blended
cost drops and an exit strike becomes reachable, then (2) write an AGGRESSIVE covered call
(~40-50% AOR) that pays premium AND can get called = clean release, one lot at a time.

Built one step at a time:
  • STEP 1 (this): scan every underwater assigned pile and RANK the ones closest to a clean exit
    — three lenses: gap to break-even, % underwater (vs avg cost), and (Step 2) gap to a writable CC.
  • STEP 2 (next): the DCA modeller — buy N lots at current → new blended avg.
  • STEP 3 (next): pull the chain → the aggressive CC near the new avg that pays ~40-50% AOR.
"""

from __future__ import annotations

import streamlit as st

from services import gsheet
from ui.pages.recovery import _num, _money, _m2, _parse_date
from ui.rules_card import rules_card


def _fmt_date(d) -> str:
    return d.strftime("%-m/%-d/%y") if d else "—"


def _piles() -> list[dict]:
    """Underwater piles you STILL HOLD — a (stock, account) qualifies only if it has an OPEN
    covered call in the TradeLog (the same "still holding" signal the Recovery tool uses, so names
    you've since SOLD don't show). Basis comes from its PUT-assignment rows: avg cost = weighted
    assigned strike; break-even = that minus the premium collected. Shares = open-CC contracts × 100."""
    df = gsheet.tradelog()
    if df.empty:
        return []
    cols = {c.strip(): c for c in df.columns}

    def cell(row, n):
        col = cols.get(n)
        return row[col] if col is not None else ""

    puts: dict[tuple, list] = {}       # (stock,acct) → [(strike, init_prem, qty)]  (assignment basis)
    cc_open: dict[tuple, float] = {}   # (stock,acct) → OPEN covered-call contracts (= still holding)
    cur_by: dict[str, float] = {}
    for _, row in df.iterrows():
        s = str(cell(row, "Stock")).strip().upper()
        if s in ("", "CASH", "VAULT"):
            continue
        a = str(cell(row, "Account")).strip().upper()
        status = str(cell(row, "Status")).upper()
        opt = str(cell(row, "Opt Typ")).upper()
        cur = _num(cell(row, "Current Price"))
        if cur > 0 and s not in cur_by:
            cur_by[s] = cur
        if status.startswith("ASSI") and "PUT" in opt:
            k = _num(cell(row, "Strike Price"))
            if k > 0:
                ad = _parse_date(cell(row, "Exp Date")) or _parse_date(cell(row, "Open Date"))
                puts.setdefault((s, a), []).append((k, _num(cell(row, "Init Prem")), _num(cell(row, "Qty")), ad))
        elif status.startswith("OPEN") and "CALL" in opt:          # OPEN covered call → still holding
            cc_open[(s, a)] = cc_open.get((s, a), 0.0) + _num(cell(row, "Qty"))

    out: list[dict] = []
    for (s, a), cq in cc_open.items():          # ONLY names with an open position (open CC)
        if cq <= 0:
            continue
        lots = puts.get((s, a))
        if not lots:                            # need a PUT-assignment basis to be a recovery pile
            continue
        qsum = sum(q for _, _, q, _ in lots) or 1
        shares = int(round(cq)) * 100
        strikes = [k for k, _, _, _ in lots]
        wstrike = sum(k * q for k, _, q, _ in lots) / qsum         # avg assigned cost
        wbe = sum((k - pm) * q for k, pm, q, _ in lots) / qsum     # break-even (cost − premium collected)
        adates = [d for _, _, _, d in lots if d]                   # PUT-assignment dates
        assign_date = max(adates) if adates else None              # latest assignment
        cur = cur_by.get(s, 0.0)
        if cur <= 0 or cur >= wbe:                              # only UNDERWATER names
            continue
        out.append({
            "stock": s, "acct": a, "shares": shares,
            "ostrike": min(strikes), "omulti": len(set(strikes)) > 1,   # strike(s) you were assigned at
            "assign_date": assign_date, "amulti": len(set(adates)) > 1,  # latest assignment date (·+ if multiple)
            "avgcost": wstrike, "be": wbe, "cur": cur,
            "gap_be": wbe - cur,
            "gap_be_pct": ((wbe - cur) / wbe * 100) if wbe else 0.0,     # vs break-even (the real exit)
            "under_pct": ((cur - wstrike) / wstrike * 100) if wstrike else 0.0,  # vs avg cost
        })
    out.sort(key=lambda p: p["gap_be_pct"])        # closest to break-even first = easiest clean exit
    return out


def render(c: dict) -> None:
    piles = _piles()
    acc_col = {"IRA": c.get("blue", c["text"]), "LLC": c.get("purple", c["text"])}

    if not piles:
        st.info("No underwater assigned piles found.")
        _rules(c)
        return

    # summary strip
    n = len(piles)
    tot_sh = sum(p["shares"] for p in piles)
    tot_gap = sum(p["gap_be"] * p["shares"] for p in piles)
    st.markdown(
        f"<div style='background:{c['panel']};border:1px solid {c['border']};border-left:3px solid "
        f"{c.get('accent', c['text'])};border-radius:12px;padding:11px 18px;margin:4px 0 12px;"
        f"display:flex;align-items:baseline;gap:18px;flex-wrap:wrap;'>"
        f"<span style='font-size:11px;font-weight:900;letter-spacing:.4px;color:{c.get('accent', c['muted'])};'>"
        f"📉 DCA RECOVERY · STEP 1</span>"
        f"<span style='font-size:13px;font-weight:700;color:{c['text']};'>{n} underwater piles</span>"
        f"<span style='font-size:12px;color:{c['muted']};'>{tot_sh:,} shares</span>"
        f"<span style='font-size:12px;color:{c['muted']};'>"
        f"<b style='color:{c['neg']};'>{_money(tot_gap)}</b> to climb back to break-even</span>"
        f"</div>", unsafe_allow_html=True)

    hdrs = ("#", "STOCK", "ACCT", "ASSIGNED", "SHARES", "ORIG STRIKE", "AVG COST", "BREAK EVEN", "CURRENT",
            "GAP → BE", "% UNDERWATER")
    head = "".join(
        f"<th style='position:sticky;top:0;background:{c['raised']};color:{c['text']};"
        f"border:1px solid {c['border']};padding:8px 12px;text-align:{'left' if i < 4 else 'right'};"
        f"font-weight:800;font-size:12px;white-space:nowrap;'>{h}</th>" for i, h in enumerate(hdrs))

    rows = ""
    for i, p in enumerate(piles, 1):
        top = i <= 5
        # rank badge — gold for the Top 5 (closest to a clean exit), muted otherwise
        rk = (f"<span style='display:inline-block;min-width:20px;text-align:center;font-weight:900;"
              f"font-size:12px;color:{'#101820' if top else c['muted']};"
              f"background:{c.get('gold', '#f5c518') if top else 'transparent'};"
              f"border-radius:5px;padding:1px 5px;'>{i}</span>")
        ac = acc_col.get(p["acct"], c["muted"])
        cells = [
            (rk, "left", c["text"], 700),
            (p["stock"], "left", c["text"], 800),
            (p["acct"], "left", ac, 800),
            (_fmt_date(p.get("assign_date")) + ("·+" if p.get("amulti") else ""), "left", c["muted"], 600),
            (f"{p['shares']:,}", "right", c["muted"], 600),
            (_m2(p["ostrike"]) + ("·+" if p.get("omulti") else ""), "right", c["muted"], 600),
            (_m2(p["avgcost"]), "right", c["muted"], 700),
            (_m2(p["be"]), "right", c["text"], 700),
            (_m2(p["cur"]), "right", c["muted"], 600),
            (f"{_m2(p['gap_be'])} <span style='font-size:10px;color:{c['muted']};'>"
             f"({p['gap_be_pct']:.1f}%)</span>", "right", c.get("warn", c["text"]), 800),
            (f"{p['under_pct']:.1f}%", "right", c["neg"], 800),
        ]
        bg = (c.get("raised", c["panel"]) if top else c["panel"])
        tds = "".join(
            f"<td style='border:1px solid {c['border']};padding:7px 12px;text-align:{al};"
            f"color:{cl};font-weight:{fw};white-space:nowrap;font-size:13px;'>{v}</td>"
            for v, al, cl, fw in cells)
        rows += f"<tr style='background:{bg};'>{tds}</tr>"

    # max-height → the header row freezes (sticky top:0) while the 26 rows scroll under it
    st.markdown(
        f"<div style='overflow:auto;max-height:72vh;border:1px solid {c['border']};border-radius:9px;'>"
        f"<table style='border-collapse:collapse;width:max-content;min-width:100%;'>"
        f"<thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>", unsafe_allow_html=True)
    st.caption("Ranked by gap to break-even (closest to a clean at-cost exit first). Top 5 = gold rank. "
               "% UNDERWATER is vs your AVG COST; GAP → BE is vs break-even (cost after premium collected). "
               "Next step: DCA modeller + the 40–50% AOR covered call from the chain.")
    _rules(c)


def _rules(c: dict) -> None:
    rules_card(c,
               "Finds underwater assigned piles and ranks the ones <b>closest to a clean exit</b>, so "
               "you can dollar-cost-average down and write an aggressive CC to release them at cost.",
               [("Universe", "names you STILL HOLD (have an OPEN covered call) with a PUT-assignment basis, currently underwater — sold names don't show"),
                ("Avg cost", "weighted strike you were assigned at"),
                ("Break-even", "avg cost − premium you collected (the price you exit at $0 loss)"),
                ("Gap → BE", "how far current price must rise to reach break-even — smallest = closest to exit"),
                ("% underwater", "current vs avg cost (the raw hole)"),
                ("Next", "Step 2 = DCA (buy more → new blended avg) · Step 3 = the ~40–50% AOR covered call from the chain")],
               title="How this tool ranks your recovery candidates")
