"""🎯 Projection — portfolio what-if: recover each position to its tier target + premium +
401k bounce, vs the portfolio target, with the GAP. Mirrors the mobile Projection page.
Anchored to the real wheel capital (Monitor Board) so magnitudes match the sheet.

Three modes (Nov 27 2026), each changes only the stock-recovery math:
  • Assumptions — each covered position recovers by its tier % (capped at the CC strike).
  • Exit strike — every covered call is called away at its WRITTEN strike (read-only).
  • Custom strike — set your own exit price per stock·account (one row each), reprojects live.
Premium / retirement bounce / target apply in all three modes. Retirement = Rollover IRA +
Roth IRA + Individual-TOD, from the RecoveryPortfolio actuals (no 'other cash' guess)."""

from __future__ import annotations

from datetime import datetime

import pandas as pd
import streamlit as st

from services import gsheet
from ui.account_table import account_summary, dot_for


def _num(x) -> float:
    try:
        s = str(x).replace("$", "").replace(",", "").replace("%", "").strip()
        return float(s) if s not in ("", "—", "-", "nan", "#REF!", "#N/A") else 0.0
    except Exception:
        return 0.0


def _cat(invest: str) -> str:
    w = str(invest).upper()
    if "CORE" in w or "VALUE" in w:
        return "Core"
    if "GROWTH" in w:
        return "Growth"
    return "Spec"            # Speculative is the catch-all (only 3 categories)


def _money(v: float) -> str:
    return ("-$" if v < 0 else "$") + f"{abs(v):,.0f}"


def _k(v: float) -> str:
    return ("-$" if v < 0 else "$") + f"{abs(v) / 1000:,.1f}K"


def _projection_pdf(P: dict) -> bytes:
    """Projection result as a landscape PDF: assumptions line → 4 stat tiles (+GAP) → Breakdown →
    Positions (full dollars, Jigar's column order). Light theme for print."""
    from io import BytesIO
    from reportlab.lib.pagesizes import letter, landscape
    from reportlab.lib import colors as rc
    from reportlab.lib.units import inch
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer

    POS = rc.HexColor("#1a7f37"); NEG = rc.HexColor("#cf222e"); BLUE = rc.HexColor("#1f6feb")
    GOLD = rc.HexColor("#9a6700"); MUT = rc.HexColor("#6b7280"); INK = rc.HexColor("#111827")
    HEADBG = rc.HexColor("#1f2937"); LINE = rc.HexColor("#d0d7de"); BAND = rc.HexColor("#f6f8fa")
    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=styles["Title"], fontSize=17, textColor=INK, alignment=0, spaceAfter=1)
    meta = ParagraphStyle("meta", parent=styles["Normal"], fontSize=8.5, textColor=MUT, spaceAfter=6)
    sec = ParagraphStyle("sec", parent=styles["Normal"], fontSize=11, textColor=HEADBG, fontName="Helvetica-Bold", spaceBefore=10, spaceAfter=3)
    story = []
    story.append(Paragraph("Projection", h1))
    mode_lbl = P.get("mode_label", "Assumptions")
    if P.get("mode") == "assume":
        detail = (f"recovery Core {P['core']:.0f}% / Growth {P['growth']:.0f}% / Spec {P['spec']:.0f}%")
    elif P.get("mode") == "exit":
        detail = "every covered call called away at its written strike"
    else:
        detail = "custom exit price per stock · account"
    story.append(Paragraph(f"{datetime.now():%Y-%m-%d} &nbsp;·&nbsp; mode: <b>{mode_lbl}</b> &nbsp;·&nbsp; {detail} &nbsp;·&nbsp; "
                           f"retirement bounce {P['bounce']:.1f}% &nbsp;·&nbsp; "
                           f"premium ${P['prem_ira']:,.0f}+${P['prem_llc']:,.0f}/mo × {P['months']:.0f}mo", meta))

    gap = P["gap"]; gcol = "#1a7f37" if gap >= 0 else "#cf222e"
    def tile(lbl, val, col, sub=""):
        s = f"<br/><font size=7 color='{gcol}'>{sub}</font>" if sub else ""
        return Paragraph(f"<font size=7.5 color='#6b7280'>{lbl}</font><br/><font size=14 color='{col}'><b>{val}</b></font>{s}", styles["Normal"])
    hero = Table([[tile("PROJECTED PORTFOLIO", _money(P["total_proj"]), "#111827",
                        f"{'SURPLUS' if gap>=0 else 'GAP'} {'+' if gap>=0 else '−'}{_money(abs(gap))} · target {_money(P['target'])}"),
                   tile("TODAY", _money(P["total_today"]), "#111827"),
                   tile("RECOVERY", "+" + _money(P["recovery"]), "#1a7f37"),
                   tile("PREMIUM", "+" + _money(P["premium"]), "#9a6700")]],
                  colWidths=[3.6*inch, 2.1*inch, 2.1*inch, 2.1*inch])
    hero.setStyle(TableStyle([("BOX",(0,0),(-1,-1),0.5,LINE),("INNERGRID",(0,0),(-1,-1),0.5,LINE),
                              ("VALIGN",(0,0),(-1,-1),"TOP"),("TOPPADDING",(0,0),(-1,-1),9),
                              ("BOTTOMPADDING",(0,0),(-1,-1),9),("LEFTPADDING",(0,0),(-1,-1),11)]))
    story.append(hero); story.append(Spacer(1, 10))

    tbl_base = [("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),("BACKGROUND",(0,0),(-1,0),HEADBG),
                ("TEXTCOLOR",(0,0),(-1,0),rc.white),("FONTSIZE",(0,0),(-1,-1),8.5),
                ("GRID",(0,0),(-1,-1),0.4,LINE),("ALIGN",(1,0),(-1,-1),"RIGHT"),("ALIGN",(0,0),(0,-1),"LEFT"),
                ("VALIGN",(0,0),(-1,-1),"MIDDLE"),("TOPPADDING",(0,0),(-1,-1),4),("BOTTOMPADDING",(0,0),(-1,-1),4),
                ("LEFTPADDING",(0,0),(-1,-1),6),("RIGHTPADDING",(0,0),(-1,-1),6)]

    story.append(Paragraph("Breakdown", sec))
    bd = P["breakdown"]           # list of (label, ira, llc, tot)
    bt = Table([["", "IRA", "LLC", "Total"]] + bd, colWidths=[2.2*inch, 1.6*inch, 1.6*inch, 1.7*inch], repeatRows=1)
    bt.setStyle(TableStyle(tbl_base))
    story.append(bt)

    story.append(Paragraph("Positions", sec))
    _TYPE = {"C": "Call", "P": "Put", "L": "LEAP"}
    _avg = gsheet.recovery_avg_cost()
    strike_hdr = "Exit" if P.get("mode") == "custom" else "Cur Strike"
    head = ["Stock","Account","Type","Current","Target","Avg Cost","Cap","Today","Projected","Recovery",strike_hdr,"Note"]
    data = [head]; cmds = []
    for (stock, acct, t, cur, strike, tgt, cap, today, proj, recov, note, _sh) in P["lines"]:
        a = _avg.get((stock.upper(), acct.upper()))
        data.append([stock, acct, _TYPE.get(t, t), _money(cur), _money(tgt), f"${a:,.2f}" if a else "—",
                     _money(cap), _money(today), _money(proj), ("+" + _money(recov)) if recov > 0 else "—",
                     _money(strike), note])
        ri = len(data) - 1
        cmds.append(("ALIGN",(2,ri),(2,ri),"CENTER")); cmds.append(("ALIGN",(11,ri),(11,ri),"LEFT"))
        if recov > 0: cmds.append(("TEXTCOLOR",(9,ri),(9,ri),POS))
        cmds.append(("TEXTCOLOR",(11,ri),(11,ri), POS if note == "Room" else (GOLD if note == "Capped" else MUT)))
    pt = Table(data, colWidths=[0.7*inch,0.75*inch,0.55*inch,0.85*inch,0.85*inch,0.8*inch,0.8*inch,
                                0.9*inch,0.95*inch,0.9*inch,0.8*inch,0.65*inch], repeatRows=1)
    pt.setStyle(TableStyle(tbl_base + [("ALIGN",(2,0),(2,0),"CENTER"),("ALIGN",(11,0),(11,0),"LEFT"),
                                       ("BACKGROUND",(0,1),(-1,-1),rc.white)] + cmds))
    story.append(pt)

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(letter), leftMargin=0.4*inch, rightMargin=0.4*inch,
                            topMargin=0.4*inch, bottomMargin=0.4*inch, title="Projection")
    doc.build(story)
    return buf.getvalue()


def render(c: dict) -> None:
    # ── Mode selector (Tier % / Current Strike / Custom Strike) ────────────────────
    MODES = ["Tier %", "Current Strike", "Custom Strike"]
    _MODE_KEY = {"Tier %": "assume", "Current Strike": "exit", "Custom Strike": "custom"}
    _MODE_CAP = {
        "assume": "recover each position by its category tier % (capped at the CC strike) · premium / bounce / target apply in all modes",
        "exit":   "every covered call called away at its CURRENT written strike (read-only)",
        "custom": "set your own exit price per stock · account below — recovery reprojects live",
    }
    mode_label = st.segmented_control("Projection mode", MODES, default="Tier %", key="pj_mode")
    if mode_label is None:
        mode_label = "Tier %"
    mode = _MODE_KEY[mode_label]
    st.caption(_MODE_CAP[mode])

    # ── Assumptions (editable; Streamlit remembers them in session). The tier % only
    #    drives the "Tier %" mode, so it's shown there only — premium/bounce/cash/target
    #    apply in every mode and are always shown. ─────────────────────────────────
    with st.expander("⚙ Assumptions", expanded=False):
        if mode == "assume":
            a, b, d = st.columns(3)
            core = a.number_input("Core recovery %", value=10.0, step=1.0, key="pj_core")
            growth = b.number_input("Growth recovery %", value=15.0, step=1.0, key="pj_growth")
            spec = d.number_input("Speculative recovery %", value=15.0, step=1.0, key="pj_spec")
        else:
            core = float(st.session_state.get("pj_core", 10.0))
            growth = float(st.session_state.get("pj_growth", 15.0))
            spec = float(st.session_state.get("pj_spec", 15.0))
        e, f, g = st.columns(3)
        bounce = e.number_input("Retirement bounce (S&P) %", value=3.0, step=0.5, key="pj_bounce",
                                help="% the retirement accounts (Rollover IRA + Roth + Individual-TOD) recover")
        prem_ira = f.number_input("Premium/mo IRA $", value=3000.0, step=250.0, key="pj_premira")
        prem_llc = g.number_input("Premium/mo LLC $", value=3000.0, step=250.0, key="pj_premllc")
        h, j = st.columns(2)
        months = h.number_input("Premium months", value=2.0, step=1.0, key="pj_months")
        target = j.number_input("Portfolio target $", value=2280000.0, step=20000.0, key="pj_target")

    up = {"Core": core / 100, "Growth": growth / 100, "Spec": spec / 100}

    # ── Positions from the TradeLog ──
    df = gsheet.tradelog()
    if df.empty:
        st.info("TradeLog is empty.")
        return
    cols = {col.strip(): col for col in df.columns}

    def cell(row, name):
        col = cols.get(name)
        return row[col] if col is not None else ""

    poss = []
    for _, row in df.iterrows():
        if not str(cell(row, "Status")).upper().startswith("OPEN"):
            continue
        stock = str(cell(row, "Stock")).strip().upper()
        if stock in ("", "CASH", "VAULT"):
            continue
        poss.append(dict(
            stock=stock,
            acct=str(cell(row, "Account")).strip().upper(),
            opt=str(cell(row, "Opt Typ")).upper(),
            cat=_cat(cell(row, "Invest Type")),
            cur=_num(cell(row, "Current Price")),
            strike=_num(cell(row, "Strike Price")),
            qty=_num(cell(row, "Qty")),
            reserve=_num(cell(row, "Cash Reserve")),
        ))

    # ── Recovery + per-position lines, MODE-AWARE (recovery floored at 0 everywhere) ──
    rec = {"IRA": 0.0, "LLC": 0.0}
    lines = []            # (stock, acct, t, cur, strike, tgt, cap, today, proj, recov, note)

    if mode == "custom":
        # Consolidate NON-PUT positions to one row per stock·account (no duplicate rows).
        groups: dict[str, dict] = {}
        for p in poss:
            if "PUT" in p["opt"] or p["cur"] <= 0:
                continue
            sh = 100 * p["qty"]
            key = f"{p['stock']}|{p['acct']}"
            is_cc = "CALL" in p["opt"] and p["strike"] > 0
            basis = p["strike"] if is_cc else p["cur"]
            if key in groups:
                gpr = groups[key]
                tot = gpr["shares"] + sh
                gpr["defexit"] = (gpr["defexit"] * gpr["shares"] + basis * sh) / tot if tot else basis
                gpr["shares"] = tot
                gpr["cur"] = p["cur"]
                if is_cc:
                    gpr["cc_sh"] += sh
                    gpr["cc_sum"] += p["strike"] * sh
            else:
                groups[key] = dict(stock=p["stock"], acct=p["acct"], shares=sh, cur=p["cur"],
                                   defexit=basis, cc_sh=(sh if is_cc else 0.0),
                                   cc_sum=(p["strike"] * sh if is_cc else 0.0))
        gkeys = sorted(groups, key=lambda k: (groups[k]["stock"], groups[k]["acct"]))

        # Editable "Exit prices" — iPhone-parity: one compact row per stock·account with − / +
        # steppers (native number_input), AVG (red when underwater), CALL ceiling (amber when the
        # exit tops it), and a live RECOV column — replaces the plain data-editor grid.
        st.markdown("#### ✏️ Exit prices")
        hdr_l, hdr_r = st.columns([5, 1], vertical_alignment="center")
        hdr_l.caption("nudge with − / + or type · held until Reset · recovery reprojects live · one row per stock · account")
        if hdr_r.button("↺ Reset", key="pj_custom_reset", help="Clear your custom exits back to the written strikes"):
            for k in gkeys:
                st.session_state.pop(f"pj_exit_{k}", None)
            st.rerun()

        avgmap = gsheet.recovery_avg_cost()
        # Ink/primary text inherits the Streamlit theme (works in Light AND Dark); only semantic
        # accents are hardcoded. BL/GD = acct badge, RD = underwater, GN = recovery, MU = muted.
        BL, GD, RD, GN, MU = "#3b82f6", "#d4a017", "#ef4444", "#22c55e", "#8b93a1"
        W = [3.1, 1.0, 1.0, 2.4, 1.5]   # STOCK · AVG · CALL · EXIT · RECOV

        def _hcell(txt, align="right"):
            return (f"<div style='font-size:10px;font-weight:700;color:{MU};text-align:{align};"
                    f"letter-spacing:.3px'>{txt}</div>")
        hc = st.columns(W, vertical_alignment="center")
        for col, (txt, al) in zip(hc, [("STOCK", "left"), ("AVG", "right"), ("CALL", "right"),
                                       ("EXIT  −  ·  +", "center"), ("RECOV", "right")]):
            col.markdown(_hcell(txt, al), unsafe_allow_html=True)

        for k in gkeys:
            gpr = groups[k]; sh = gpr["shares"]; cur = gpr["cur"]
            ccstrike = (gpr["cc_sum"] / gpr["cc_sh"]) if gpr.get("cc_sh") else None
            avg = avgmap.get((gpr["stock"], gpr["acct"]))
            step = 1.0 if cur < 50 else 5.0
            ekey = f"pj_exit_{k}"
            if ekey not in st.session_state:
                st.session_state[ekey] = float(round(gpr["defexit"]))
            rc_ = st.columns(W, vertical_alignment="center")
            badge = BL if gpr["acct"] == "IRA" else GD
            rc_[0].markdown(
                f"<div style='line-height:1.15'>"
                f"<span style='font-weight:800;font-size:13px'>{gpr['stock']}</span> "
                f"<span style='font-weight:700;color:{badge};font-size:10px'>{gpr['acct']}</span><br>"
                f"<span style='color:{MU};font-size:10px'>{int(sh)}sh</span> "
                f"<span style='font-weight:700;font-size:11px'>${cur:,.0f}</span></div>",
                unsafe_allow_html=True)
            acol = RD if (avg and cur < avg) else MU
            rc_[1].markdown(f"<div style='text-align:right;color:{acol};font-size:11.5px'>"
                            f"{('$'+format(avg,',.0f')) if avg else '—'}</div>", unsafe_allow_html=True)
            ex = max(0.0, float(rc_[3].number_input(
                "exit", min_value=0.0, step=step, key=ekey,
                label_visibility="collapsed", format="%.0f")))
            # compare against the DISPLAYED (rounded) strike so a whole-dollar exit that equals a
            # fractional strike isn't falsely flagged as over-the-call.
            over = ccstrike is not None and ex > round(ccstrike) + 0.01
            ccol = GD if over else MU
            cwt = "800" if over else "500"
            rc_[2].markdown(f"<div style='text-align:right;color:{ccol};font-weight:{cwt};font-size:11.5px'>"
                            f"{('$'+format(ccstrike,',.0f')) if ccstrike is not None else '—'}</div>",
                            unsafe_allow_html=True)
            recov = max(0.0, (ex - cur)) * sh
            rc_[4].markdown(f"<div style='text-align:right;color:{GN if recov>0 else MU};"
                            f"font-weight:800;font-size:12px'>"
                            f"{('+$'+format(recov,',.0f')) if recov>0 else '—'}</div>", unsafe_allow_html=True)
            rec[gpr["acct"]] = rec.get(gpr["acct"], 0.0) + recov
            today = cur * sh; proj = ex * sh
            note = "Called" if over else ("Room" if ex > cur else "Flat")
            lines.append((gpr["stock"], gpr["acct"], "C", cur, gpr["defexit"], ex, ex, today, proj, recov, note, sh))
    else:
        for p in poss:
            opt, cur, strike, qty = p["opt"], p["cur"], p["strike"], p["qty"]
            is_call, is_put = "CALL" in opt, "PUT" in opt
            tgt = cur * (1 + up.get(p["cat"], spec / 100))
            sh = 100 * qty
            if is_call:
                if mode == "exit":
                    cap = strike if strike > 0 else cur
                    tgt_shown = cap
                    note = "At strike" if strike > 0 else "No CC"
                else:
                    cap = min(tgt, strike) if strike > 0 else tgt
                    tgt_shown = tgt
                    note = "Capped" if (strike > 0 and tgt >= strike) else "Room"
            else:
                cap = strike if is_put else cur
                tgt_shown = strike if is_put else tgt
                note = "CSP" if is_put else ("LEAP" if "LEAP" in opt else "Long")
            today = cur * sh if is_call else (strike * sh if is_put else cur * sh)
            proj = cap * sh if is_call else today
            recov = max(0.0, proj - today)
            if is_call and p["acct"] in rec:
                rec[p["acct"]] += recov
            lines.append((p["stock"], p["acct"], "C" if is_call else "P" if is_put else "L",
                          cur, strike, tgt_shown, cap, today, proj, recov, note, sh))

    # ── Anchor "today" to the real wheel capital from the Monitor Board ──
    cells = gsheet.monitor_board_cells()
    cap_ira = (cells.get("ira", {}) or {}).get("cap") or 0.0
    cap_llc = (cells.get("llc", {}) or {}).get("cap") or 0.0
    ath_ira = (cells.get("ira", {}) or {}).get("ath") or 0.0
    ath_llc = (cells.get("llc", {}) or {}).get("ath") or 0.0
    _ext = gsheet.monitor_externals()
    _ty = {str(d["label"]).strip().lower(): d for d in _ext.get("this_year", [])}
    # Retirement / non-wheel accounts come from the SAME RecoveryPortfolio actuals the iPhone uses
    # (per-account current value), broken out into the three real accounts — no "Other cash" guess.
    _anow = gsheet.recovery_account_now()

    def _acct_now(needle: str) -> float:
        return sum(v for k, v in _anow.items() if needle in k)

    rollover_now = _acct_now("ROLLOVER") or (_ty.get("rollover", {}).get("now") or 0.0)
    roth_now = _acct_now("ROTH") or (_ty.get("roth", {}).get("now") or 0.0)
    individual_now = _acct_now("INDIVIDUAL")
    retire_now = rollover_now + roth_now + individual_now
    if retire_now <= 0:   # last-ditch fallback so the page never zeros out
        retire_now = _ty.get("retirement total", {}).get("now") or 540000.0

    stocks_today = cap_ira + cap_llc
    recovery = rec["IRA"] + rec["LLC"]
    premium = (prem_ira + prem_llc) * months
    retire_proj = retire_now * (1 + bounce / 100)
    total_today = stocks_today + retire_now
    total_proj = stocks_today + recovery + premium + retire_proj
    gap = total_proj - target

    # ── YTD / ATH standing readouts: where total_proj (and today) land vs the Jan-1 anchor and the
    #    whole-portfolio all-time high — mirrors the iPhone CURRENT / IF-HIT cards. ──
    grand_start = (_ty.get("grand total", {}).get("start") or _ext.get("ytd_start_total") or 0.0)
    grand_ath = _ext.get("grand_ath") or 2_286_000.0
    cur_ytd = (total_today - grand_start) / grand_start if grand_start else 0.0
    proj_ytd = (total_proj - grand_start) / grand_start if grand_start else 0.0
    cur_ath = (total_today - grand_ath) / grand_ath if grand_ath else 0.0
    proj_ath = (total_proj - grand_ath) / grand_ath if grand_ath else 0.0

    brk = [
        ("Stocks now", _money(cap_ira), _money(cap_llc), _money(stocks_today)),
        ("+ Recovery", _money(rec["IRA"]), _money(rec["LLC"]), _money(recovery)),
        ("Stocks projected", _money(cap_ira + rec["IRA"]), _money(cap_llc + rec["LLC"]), _money(stocks_today + recovery)),
        ("+ Premium", _money(prem_ira * months), _money(prem_llc * months), _money(premium)),
        ("Rollover IRA", "", "", _money(rollover_now)),
        ("Roth IRA", "", "", _money(roth_now)),
        ("Individual-TOD", "", "", _money(individual_now)),
        (f"Retirement ↑ {bounce:.1f}%", "", "", _money(retire_proj)),
        ("TOTAL now", "", "", _money(total_today)),
        ("TOTAL projected", "", "", _money(total_proj)),
        ("Target", "", "", _money(target)),
        ("SURPLUS" if gap >= 0 else "GAP", "", "", ("+" if gap >= 0 else "−") + _money(abs(gap))),
    ]
    P = dict(core=core, growth=growth, spec=spec, bounce=bounce, prem_ira=prem_ira, prem_llc=prem_llc,
             months=months, other_cash=0.0, target=target, total_today=total_today,
             total_proj=total_proj, recovery=recovery, premium=premium, gap=gap, breakdown=brk, lines=lines,
             mode=mode, mode_label=mode_label)

    # ── Headline cards ──
    gap_col = c["pos"] if gap >= 0 else c["neg"]
    hdr = (
        f"<div style='display:flex;gap:8px;flex-wrap:wrap;margin:4px 0 10px;'>"
        f"<div style='flex:2;min-width:220px;background:{c['panel']};border:1px solid {c['border']};border-radius:10px;padding:8px 13px;'>"
        f"<div style='font-size:9.5px;font-weight:900;letter-spacing:.06em;color:{c['muted']};'>PROJECTED PORTFOLIO</div>"
        f"<div style='margin-top:1px;font-size:21px;font-weight:950;color:{c['text']};'>{_money(total_proj)}</div>"
        f"<div style='margin-top:1px;font-size:11.5px;font-weight:800;color:{gap_col};'>"
        f"{'SURPLUS' if gap >= 0 else 'GAP'} {('+' if gap >= 0 else '−')}{_money(abs(gap))} · target {_money(target)}</div></div>"
        f"<div style='flex:1;min-width:120px;background:{c['panel']};border:1px solid {c['border']};border-radius:10px;padding:8px 13px;'>"
        f"<div style='font-size:9.5px;font-weight:900;color:{c['muted']};'>TODAY</div>"
        f"<div style='margin-top:1px;font-size:15px;font-weight:900;color:{c['text']};'>{_money(total_today)}</div></div>"
        f"<div style='flex:1;min-width:120px;background:{c['panel']};border:1px solid {c['border']};border-radius:10px;padding:8px 13px;'>"
        f"<div style='font-size:9.5px;font-weight:900;color:{c['muted']};'>RECOVERY</div>"
        f"<div style='margin-top:1px;font-size:15px;font-weight:900;color:{c['pos']};'>+{_money(recovery)}</div></div>"
        f"<div style='flex:1;min-width:120px;background:{c['panel']};border:1px solid {c['border']};border-radius:10px;padding:8px 13px;'>"
        f"<div style='font-size:9.5px;font-weight:900;color:{c['muted']};'>PREMIUM</div>"
        f"<div style='margin-top:1px;font-size:15px;font-weight:900;color:{c['accent'] if 'accent' in c else c['text']};'>+{_money(premium)}</div></div>"
        f"</div>")
    st.markdown(hdr, unsafe_allow_html=True)

    # ── Standing readouts: CURRENT·YTD · IF HIT·YTD · IF HIT·ATH (mirrors the iPhone 3-card row) ──
    def _pct(p: float) -> str:
        return ("+" if p >= 0 else "−") + f"{abs(p) * 100:.1f}%"

    def _scard(lbl, pct, sub):
        col = c["pos"] if pct >= 0 else c["neg"]
        return (f"<div style='flex:1;min-width:110px;background:{c['panel']};border:1px solid {c['border']};"
                f"border-radius:10px;padding:8px 13px;'>"
                f"<div style='font-size:9px;font-weight:900;letter-spacing:.05em;color:{c['muted']};'>{lbl}</div>"
                f"<div style='margin-top:1px;font-size:17px;font-weight:950;color:{col};'>{_pct(pct)}</div>"
                f"<div style='margin-top:1px;font-size:9.5px;font-weight:700;color:{c['muted']};'>{sub}</div></div>")

    st.markdown(
        f"<div style='display:flex;gap:8px;flex-wrap:wrap;margin:0 0 10px;'>"
        + _scard("CURRENT · YTD", cur_ytd, f"{_pct(cur_ath)} vs ATH")
        + _scard("IF HIT · YTD", proj_ytd, "vs Jan 1 " + _money(grand_start))
        + _scard("IF HIT · ATH", proj_ath, "ATH " + _money(grand_ath))
        + "</div>", unsafe_allow_html=True)

    # ── Per-account summary — shared Recovery-Portfolio-style table (consistent across tools) ──
    def _ath_cell(today, ath):
        if ath and ath > 0:
            dd = (today / ath - 1) * 100
            return (f"{_money(ath)}<div style='font-size:10px;font-weight:700;"
                    f"color:{c['neg'] if dd < 0 else c['pos']};'>{dd:+.1f}%</div>")
        return "—"

    def _acc_row(label, n, today, ath, rec_v, prem_v, total=False, dot=None):
        proj = today + rec_v + prem_v
        pct = (rec_v + prem_v) / today * 100 if today else 0.0
        return {"dot": None if total else (dot or dot_for(label)), "total": total, "cells": [
            (label, "left", c["text"], 800),
            (str(n), "center", c["muted"], 600),
            (_money(today), "right", c["text"], 700),
            (_ath_cell(today, ath), "right", c["muted"], 600),
            ("+" + _money(rec_v) if rec_v else "—", "right", c["pos"] if rec_v else c["muted"], 700),
            ("+" + _money(prem_v) if prem_v else "—", "right", c["pos"] if prem_v else c["muted"], 700),
            (_money(proj), "right", c.get("accent", c["text"]), 800),
            (f"+{pct:.1f}%" if pct else "—", "right", c["pos"] if pct else c["muted"], 800),
        ]}

    n_ira = sum(1 for L in lines if L[1] == "IRA")
    n_llc = sum(1 for L in lines if L[1] == "LLC")
    _bg = bounce / 100.0                       # retirement bounce fraction (Rollover + Roth grow by this)
    _phdrs = [("Account", "left"), ("Positions", "center"), ("Today", "right"), ("ATH", "right"),
              ("+ Recovery", "right"), ("+ Premium", "right"), ("Projected", "right"), ("↑ %", "right")]
    _prows = [
        _acc_row("IRA", n_ira, cap_ira, ath_ira, rec["IRA"], prem_ira * months),
        _acc_row("LLC", n_llc, cap_llc, ath_llc, rec["LLC"], prem_llc * months),
        _acc_row("Rollover IRA", "—", rollover_now, 0, rollover_now * _bg, 0.0),       # retirement bounce
        _acc_row("Roth IRA", "—", roth_now, 0, roth_now * _bg, 0.0),                   # retirement bounce
        _acc_row("Individual-TOD", "—", individual_now, 0, individual_now * _bg, 0.0), # retirement bounce
        _acc_row("TOTAL", n_ira + n_llc, total_today, 0, recovery + (retire_proj - retire_now), premium, total=True),
    ]
    st.markdown(account_summary(c, _phdrs, _prows), unsafe_allow_html=True)
    st.caption("IRA + LLC recover to tier target + premium · Rollover + Roth + Individual-TOD grow by the "
               "retirement bounce · the GAP vs target is in the tiles above, full waterfall in 📊 Breakdown below.")

    # ── Breakdown table (IRA / LLC / Total) ──
    def brow(label, ira, llc, tot, strong=False, col=None):
        tc = col or (c["text"] if strong else c["muted"])
        fw = 900 if strong else 600
        tds = "".join(
            f"<td style='border:1px solid {c['border']};padding:8px 14px;text-align:right;"
            f"color:{tc};font-weight:{fw};white-space:nowrap;'>{v}</td>" for v in (ira, llc, tot))
        return (f"<tr><td style='border:1px solid {c['border']};padding:8px 14px;color:{c['text'] if strong else c['muted']};"
                f"font-weight:{fw};'>{label}</td>{tds}</tr>")

    rec_ira, rec_llc = rec["IRA"], rec["LLC"]
    body = "".join([
        brow("Stocks now", _money(cap_ira), _money(cap_llc), _money(stocks_today)),
        brow("+ Recovery", _money(rec_ira), _money(rec_llc), _money(recovery), col=c["pos"]),
        brow("Stocks projected", _money(cap_ira + rec_ira), _money(cap_llc + rec_llc), _money(stocks_today + recovery)),
        brow("+ Premium", _money(prem_ira * months), _money(prem_llc * months), _money(premium), col=c["pos"]),
        brow("Rollover IRA", "", "", _money(rollover_now)),
        brow("Roth IRA", "", "", _money(roth_now)),
        brow("Individual-TOD", "", "", _money(individual_now)),
        brow(f"Retirement ↑ {bounce:.1f}%", "", "", _money(retire_proj)),
        brow("TOTAL now", "", "", _money(total_today), strong=True),
        brow("TOTAL projected", "", "", _money(total_proj), strong=True),
        brow("Target", "", "", _money(target)),
        brow("SURPLUS" if gap >= 0 else "GAP", "", "", ("+" if gap >= 0 else "−") + _money(abs(gap)), strong=True, col=gap_col),
    ])
    head = "".join(f"<th style='border:1px solid {c['border']};background:{c['raised']};color:{c['text']};"
                   f"padding:9px 14px;text-align:{'left' if h == '' else 'right'};font-weight:800;font-size:13px;'>{h}</th>"
                   for h in ("", "IRA", "LLC", "Total"))
    with st.expander("📊 Breakdown · PDF", expanded=False):      # collapsed by default — holds the detail + the PDF button
        st.markdown(f"<table style='border-collapse:collapse;font-size:14px;width:100%;'>"
                    f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>", unsafe_allow_html=True)
        try:
            st.download_button("⬇ Download PDF", data=_projection_pdf(P),
                               file_name=f"JP_Projection_{datetime.now():%Y-%m-%d}.pdf", mime="application/pdf",
                               help="Download the projection (tiles + breakdown + positions) as a PDF")
        except Exception as e:
            st.caption(f"PDF n/a: {e}")

    # ── Per-position detail — for assume / exit only (Custom's editable table is above) ──
    if mode == "custom":
        st.caption("↑ edit any Exit price above — the headline, per-account and breakdown reproject live. "
                   "Puts/CSPs are cash-secured and don't appear here.")
        return

    st.markdown("#### Positions")
    lines.sort(key=lambda x: (x[0], x[1]))             # by STOCK A–Z, then account (easy to find a ticker)
    _TYPE = {"C": "Call", "P": "Put", "L": "LEAP"}
    _avgmap = gsheet.recovery_avg_cost()       # {(STOCK, ACCT): Fidelity avg cost} from RecoveryPortfolio tab
    _asgmap = gsheet.assignment_strike()       # {(STOCK, ACCT): orig weighted PUT-assignment strike} from TradeLog
    strike_hdr = "EXIT" if mode == "exit" else "CUR STRIKE"
    tgt_hdr = "EXIT" if mode == "exit" else "TARGET"
    ph = ("STOCK", "ACCOUNT", "TYPE", "SHARES", "CURRENT", tgt_hdr, "ASSIGNED", "AVG COST", "CAP", "TODAY", "PROJECTED", "RECOVERY", strike_hdr, "NOTE")
    phead = "".join(f"<th style='position:sticky;top:0;background:{c['raised']};color:{c['text']};"
                    f"border:1px solid {c['border']};padding:8px 12px;"
                    f"text-align:{'left' if h in ('STOCK', 'ACCOUNT', 'NOTE') else ('center' if h == 'TYPE' else 'right')};"
                    f"font-weight:800;font-size:12.5px;white-space:nowrap;'>{h}</th>" for h in ph)
    prows = ""
    for (stock, acct, t, cur, strike, tgt, cap, today, proj, recov, note, sh) in lines:
        note_col = (c["pos"] if note in ("Room",) else
                    (c.get("warn", c["muted"]) if note == "Capped" else
                     (c["accent"] if note == "At strike" and "accent" in c else c["muted"])))
        _a = _avgmap.get((stock.upper(), acct.upper()))
        _as = _asgmap.get((stock.upper(), acct.upper()))
        vals = [
            (stock, "left", c["text"], 800), (acct, "left", c["muted"], 700),
            (_TYPE.get(t, t), "center", c["muted"], 600),
            (f"{int(round(sh)):,}", "right", c["muted"], 600),
            (_money(cur), "right", c["muted"], 600), (_money(tgt), "right", c["text"], 800),
            (f"${_as:,.2f}" if _as else "—", "right", c["muted"], 600),  # ASSIGNED (orig PUT strike)
            (f"${_a:,.2f}" if _a else "—", "right", c["text"], 700),     # AVG COST (Fidelity avg)
            (_money(cap), "right", c["muted"], 600), (_money(today), "right", c["muted"], 600),
            (_money(proj), "right", c["text"], 700),
            ("+" + _money(recov) if recov > 0 else "—", "right", c["pos"] if recov > 0 else c["muted"], 800),
            (_money(strike), "right", c["text"], 600), (note, "left", note_col, 800),
        ]
        tds = "".join(f"<td style='border:1px solid {c['border']};padding:7px 12px;text-align:{al};"
                      f"color:{cl};font-weight:{fw};white-space:nowrap;font-size:13px;'>{v}</td>" for v, al, cl, fw in vals)
        prows += f"<tr style='background:{c['panel']};'>{tds}</tr>"
    st.markdown(f"<div style='overflow:auto;max-height:560px;border:1px solid {c['border']};border-radius:9px;'>"
                f"<table style='border-collapse:collapse;width:max-content;min-width:100%;'>"
                f"<thead><tr>{phead}</tr></thead><tbody>{prows}</tbody></table></div>", unsafe_allow_html=True)
    cap_note = ("type = Call / Put / LEAP · current = price now · assigned = original PUT strike you were put at · "
                "exit = your written CC strike · "
                "projected = shares × strike · recovery = projected − today (floored at 0)"
                if mode == "exit" else
                "type = Call / Put / LEAP · current = price now · assigned = original PUT strike you were put at · "
                "target = current × recovery % · "
                "cap = min(target, CC strike) · today = position value now (shares × price) · "
                "projected = value at cap · recovery = projected − today")
    st.caption(cap_note)
