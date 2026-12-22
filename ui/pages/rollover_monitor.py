"""🔁 Rollover Monitor — "how is my rollover redeployment doing?"

Context (Jigar, Dec 1 2026): the Rollover IRA + Roth IRA were parked in SPY. When the
market sold off he moved that money OUT of SPY into QQQ + individual stocks at low
prices. This tool reads the same Fidelity positions CSV, keeps ONLY those two accounts,
and shows — position by position — what he got in at (average cost), where it is now,
the % return, and the account totals (invested → current value → gain).

Pure arithmetic off the export. Live Robinhood price when available (CSV snapshot is the
fallback). Never fetches an order, never trades. Reuses the Recovery Portfolio's
quote-aware CSV parser so comma-in-name tickers (COIN) stay aligned, and shares the same
uploaded CSV (upload once, both tools see it).
"""

from __future__ import annotations

from datetime import datetime

import streamlit as st

from services import gsheet, rh, yahoo  # noqa: F401  (rh kept for parity; live prices via shared helper)
from ui import state
from ui.pages.recovery import _money, _tint
from ui.pages.recovery_portfolio import _apply_live_prices, _parse_accounts, _tile
from ui.pages.stock_scope import signals_html, signals_header_html, ticker_signals
from ui.rules_card import rules_card

# Only these two accounts — the rollover redeployment (SPY → QQQ/stocks) + the Roth.
ROLLOVER_ACCTS = {"270254439": "Rollover IRA", "264825991": "ROTH IRA"}
ACCT_TAG = {"Rollover IRA": "#43c463", "ROTH IRA": "#e3a63a"}

SORT_OPTS = {
    "Value":   lambda r: -r["now"],                 # biggest position first (QQQ leads) — default
    "Return":  lambda r: (r["now"] - r["be"]) / r["be"] if r["be"] else 0,  # worst → best
    "Gain $":  lambda r: r["now"] - r["be"],
    "Stock":   lambda r: r["stock"],
}


@st.cache_data(ttl=900, show_spinner=False)
def _highs_map(tickers: tuple) -> dict:
    """{TICKER: (3-month high, 52-week high)} from daily High, one batched 1-year download.
    3M ≈ last 63 trading days; 52W = full-year max. Empty tuple-less dict entry on failure."""
    out: dict = {}
    tl = [t for t in tickers if t]
    if not tl:
        return out
    try:
        import yfinance as yf
        data = yf.download(tl, period="1y", interval="1d", auto_adjust=False,
                           group_by="ticker", progress=False, threads=True)
    except Exception:
        return out
    for t in tl:
        try:
            df = data[t] if len(tl) > 1 else data
            h = df["High"].dropna()
            if h.empty:
                continue
            out[t] = (float(h.tail(63).max()), float(h.max()))
        except Exception:
            continue
    return out


@st.cache_data(ttl=600, show_spinner=False)
def _perf_levels() -> dict:
    """Monthly QQQ & SPY END levels (oldest→newest) from the Performance tab, matched by HEADER
    name ('QQQ End' / 'SPY End') so the sheet's column order can never swap them. {qqq, spy}."""
    g = gsheet.performance()
    if g is None or g.empty or g.shape[0] < 3:
        return {"qqq": [], "spy": []}
    hdr = [str(x).strip().lower() for x in g.iloc[1].tolist()]   # row 1 = column headers

    def findcol(name):
        for i, h in enumerate(hdr):
            if name in h:
                return i
        return None

    qi, si = findcol("qqq end"), findcol("spy end")
    if qi is None or si is None:
        return {"qqq": [], "spy": []}

    def num(v):
        s = str(v).replace("$", "").replace(",", "").replace("%", "").strip()
        try:
            return float(s)
        except ValueError:
            return None

    qq, sp = [], []
    for r in range(2, g.shape[0]):                               # rows 2+ = monthly, NEWEST first
        q, s = num(g.iat[r, qi]), num(g.iat[r, si])
        if q and s and q > 0 and s > 0:
            qq.append(q); sp.append(s)
    qq.reverse(); sp.reverse()                                   # → oldest→newest
    return {"qqq": qq, "spy": sp}


@st.cache_data(ttl=600, show_spinner=False)
def _bench_ytd() -> dict:
    """SPY / QQQ YTD % from the Performance tab's summary row ('SPY: +$X (+7.49%)'). {} on failure."""
    import re
    g = gsheet.performance()
    if g is None or g.empty:
        return {}
    out: dict = {}
    for cell in g.iloc[0].tolist():
        s = str(cell)
        m = re.match(r"\s*(SPY|QQQ)\s*:", s)
        if m:
            pm = re.search(r"\(([-+]?[\d.]+)\s*%\)", s)
            if pm:
                out[m.group(1)] = float(pm.group(1))
    return out


def _rotation(thr_pct: float, window: int = 12) -> dict | None:
    """SPY⇄QQQ rotation state from monthly QQQ/SPY levels. Depth trigger: ROTATE→QQQ fires when
    QQQ is ≥ thr_pct below its recent peak (buy the harder-falling index at the lows); once it
    rebounds off the trough we track QQQ's gain vs SPY (the excess captured in the Rollover)."""
    lv = _perf_levels()
    q, s = lv.get("qqq", []), lv.get("spy", [])
    if len(q) < 3:
        return None
    q, s = q[-window:], s[-window:]
    cur = q[-1]
    peak = max(q); peak_i = q.index(peak)
    dd = (cur - peak) / peak * 100 if peak else 0.0              # ≤ 0, QQQ % below peak
    s_pk = s[peak_i]
    spy_dd = (s[-1] - s_pk) / s_pk * 100 if s_pk else 0.0        # ≤ 0, SPY % below the SAME peak
    spread = spy_dd - dd                                         # +pts = how much MORE QQQ is down than SPY (the opportunity)
    tail = q[peak_i:]; trough = min(tail); trough_i = peak_i + tail.index(trough)
    qqq_reb = (cur - trough) / trough * 100 if trough else 0.0
    s_tr = s[trough_i]
    spy_reb = (s[-1] - s_tr) / s_tr * 100 if s_tr else 0.0
    excess = qqq_reb - spy_reb                                   # QQQ outperformance since trough (captured spread)
    thr = -abs(thr_pct)
    worst_dd = (min(q) - peak) / peak * 100 if peak else 0.0
    if dd <= thr and cur <= trough * 1.01:
        state, tone = "⚡ ROTATE → QQQ", "trigger"               # at the lows — rotate in
    elif dd <= thr:
        state, tone = "HOLDING QQQ — rebounding", "hold"
    elif dd > -2.0:
        state, tone = (("↩ ROTATE → SPY (recovered)", "exit") if worst_dd <= thr
                       else ("IN SPY (waiting)", "wait"))
    else:
        state, tone = "WATCH — building drawdown", "watch"
    return {"state": state, "tone": tone, "dd": dd, "spy_dd": spy_dd, "spread": spread,
            "qqq_reb": qqq_reb, "spy_reb": spy_reb, "excess": excess, "thr": abs(thr_pct)}


def _roll(rec: dict) -> dict:
    """Stocks-only totals for one account (cash is parked, shown separately, no return)."""
    sh = [r for r in rec["shares"] if not r.get("no_cost")]
    inv = sum(r["be"] for r in sh)
    now = sum(r["now"] for r in sh)
    return {"inv": inv, "now": now, "gain": now - inv,
            "ret": (now - inv) / inv * 100 if inv else 0.0,
            "cash": rec.get("cash", 0.0), "n": len(sh)}


def _summary_table(c, order, accts, rolls, ytd_start, ath):
    """Top per-account overview: started (Jan 1) → now → YTD % → ATH → % from ATH. 'wait for ATH'
    is the rotate-back-to-SPY cue, so the ATH column turns green when the account is at its high."""
    gray = c["muted"]
    cols = [("Account", "left"), ("Jan 1 (start)", "right"),
            ("Now", "right"), ("YTD %", "right"), ("ATH", "right"), ("from ATH", "right")]
    head = "".join(
        f"<th style='position:sticky;top:0;background:{c['raised']};color:{c['text']};"
        f"border:1px solid {c['border']};padding:7px 10px;text-align:{al};font-weight:700;"
        f"font-size:11px;white-space:nowrap;'>{h}</th>" for h, al in cols)
    base = f"border:1px solid {c['border']};padding:7px 10px;color:{c['text']};white-space:nowrap;"
    num = f"{base}text-align:right;font-variant-numeric:tabular-nums;"
    body = ""
    t_start = t_now = 0.0
    for k in order:
        label = accts[k]["label"]; R = rolls[k]
        start = ytd_start.get(label, 0.0)
        now = R["now"] + R["cash"]
        ytd = now - start; pct = (ytd / start * 100) if start else 0.0
        ycol = c["pos"] if ytd >= 0 else c["neg"]
        a = ath.get(label, 0.0)
        margin = ((now - a) / a * 100) if a > 0 else None     # % above(+)/below(−) the recorded ATH
        if margin is None:
            acol, at_label = gray, "—"
        elif margin >= 0.05:
            acol, at_label = c["pos"], f"✓ +{margin:.1f}%"    # new-high territory — how far above ATH
        elif margin >= -0.05:
            acol, at_label = c["pos"], "✓ at high"
        else:
            acol, at_label = "#e3a63a", f"{margin:.1f}%"       # still below — gap left to the high
        tag = ACCT_TAG.get(label, c["accent"])
        t_start += start; t_now += now
        body += (
            f"<tr style='background:{c['panel']}'>"
            f"<td style='{base}font-weight:800;'><span style='color:{tag};'>\u25cf</span> {label} "
            f"<span style='color:{gray};font-weight:400;font-size:10px;'>{R['n']} pos</span></td>"
            f"<td style='{num}color:{gray};'>{_money(start) if start else '—'}</td>"
            f"<td style='{num}font-weight:700;'>{_money(now)}</td>"
            f"<td style='{num}font-weight:800;color:{ycol};'>{(f'{pct:+.1f}%') if start else '—'}</td>"
            f"<td style='{num}color:{gray};'>{_money(a) if a > 0 else '—'}</td>"
            f"<td style='{num}font-weight:700;color:{acol};'>{at_label}</td>"
            f"</tr>")
    tytd = t_now - t_start; tpct = (tytd / t_start * 100) if t_start else 0.0
    tcol = c["pos"] if tytd >= 0 else c["neg"]
    tb = f"border:1px solid {c['border']};padding:7px 10px;color:{c['text']};white-space:nowrap;font-weight:900;"
    tn = f"{tb}text-align:right;font-variant-numeric:tabular-nums;"
    body += (
        f"<tr style='background:{c['raised']}'>"
        f"<td style='{tb}'>TOTAL</td>"
        f"<td style='{tn}color:{gray};'>{_money(t_start) if t_start else '—'}</td>"
        f"<td style='{tn}'>{_money(t_now)}</td>"
        f"<td style='{tn}color:{tcol};'>{(f'{tpct:+.1f}%') if t_start else '—'}</td>"
        f"<td style='{tb}'></td><td style='{tb}'></td></tr>")
    return (f"<div style='overflow:auto;border:1px solid {c['border']};border-radius:8px;margin:6px 0 4px;'>"
            f"<table style='border-collapse:collapse;font-size:12.5px;width:100%;'>"
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>")


def _acct_table(c, rows, highs=None, step_pct=20.0, acct_total=0.0):
    gray = c["muted"]
    highs = highs or {}
    # Denominator for each position's weight: the account's total value (positions + cash) when passed,
    # else just the positions. "% Tot" = how big a slice of the rollover this name is → how much a
    # move of it shifts the account.
    positions_total = sum(r.get("now", 0.0) for r in rows)
    denom = acct_total if acct_total > 0 else positions_total
    cols = [("Stock", "left"), ("Shares", "center"),
            ("Entry (Avg)", "right"), ("Now Px", "right"),
            ("3M Hi", "right"), ("52W Hi", "right"), ("from Hi", "right"), ("Action", "right"), ("Invested", "right"),
            ("Current", "right"), ("% Tot", "right"), ("Gain $", "right"), ("Return", "right"),
            (signals_header_html(c), "left")]
    head = "".join(
        f"<th style='position:sticky;top:0;background:{c['raised']};color:{c['text']};"
        f"border:1px solid {c['border']};padding:7px 9px;text-align:{al};font-weight:700;"
        f"font-size:11px;white-space:nowrap;'>{h}</th>" for h, al in cols)
    base = f"border:1px solid {c['border']};padding:6px 9px;color:{c['text']};white-space:nowrap;"
    num = f"{base}text-align:right;font-variant-numeric:tabular-nums;"

    def hi_td(v, now_px):
        """A 3M/52W high cell — gold & bold when price is within 2% of it (near the exit high)."""
        if not v:
            return f"<td style='{num}color:{gray};'>—</td>"
        near = now_px >= v * 0.98
        col = "#e3a63a" if near else gray
        fw = "font-weight:800;" if near else ""
        return f"<td style='{num}color:{col};{fw}'>${v:,.2f}</td>"

    def from_td(v, now_px):
        """% from the 52-week high — the 'time to get out?' number. Green ✓ at/near the high, else the gap."""
        if not v:
            return f"<td style='{num}color:{gray};'>—</td>"
        pct = (now_px - v) / v * 100
        if pct >= -0.3:
            return f"<td style='{num}font-weight:800;color:{c['pos']};'>✓ at high</td>"
        near = pct >= -3.0
        col = "#e3a63a" if near else gray
        fw = "font-weight:800;" if near else ""
        return f"<td style='{num}color:{col};{fw}'>{pct:.1f}%</td>"

    def step_col(ret):
        """Gain-based ladder step-up → (color, label): a position up enough is ready to move UP the
        ladder (stock → QQQ), same %-threshold idea as the 7% QQQ rotation. GREEN at/over the
        trigger (take the win → QQQ), GOLD within 5 pts below it (approaching), else None."""
        if ret >= step_pct:
            return (c["pos"], "→ QQQ")
        if ret >= step_pct - 5:
            return ("#e3a63a", "approaching")
        return None

    def action_td(ret):
        """Three-tier verb: green → QQQ at trigger, gold approaching, else HOLD."""
        sc = step_col(ret)
        if sc:
            return f"<td style='{num}font-weight:900;color:{sc[0]};'>{sc[1]}</td>"
        return f"<td style='{num}color:{gray};'>HOLD</td>"

    def stock_td(stock, ret):
        """Ticker cell, colored green/gold with a ▲ when the position hits/approaches the gain trigger."""
        sc = step_col(ret)
        col = sc[0] if sc else c["text"]
        mark = " ▲" if sc else ""
        return f"<td style='{base}font-weight:800;color:{col};'>{stock}{mark}</td>"

    body = ""
    t_inv = t_now = 0.0
    for r in rows:
        be, now = r["be"], r["now"]
        gain = now - be
        ret = (gain / be * 100) if be else 0.0
        up = gain >= 0
        gcol = c["pos"] if up else c["neg"]
        t_inv += be; t_now += now
        h3, h52 = highs.get(r["stock"].upper(), (None, None))
        body += (
            f"<tr style='background:{c['panel']}'>"
            f"{stock_td(r['stock'], ret)}"
            f"<td style='{base}text-align:center;'>{r['qty']:g}</td>"
            f"<td style='{num}'>${r['avg']:,.2f}</td>"
            f"<td style='{num}color:{gray};'>${r['now_px']:,.2f}</td>"
            f"{hi_td(h3, r['now_px'])}{hi_td(h52, r['now_px'])}{from_td(h52, r['now_px'])}{action_td(ret)}"
            f"<td style='{num}color:{gray};'>{_money(be)}</td>"
            f"<td style='{num}'>{_money(now)}</td>"
            f"<td style='{num}{'font-weight:800;color:' + c['text'] + ';' if denom and now / denom * 100 >= 10 else 'color:' + gray + ';'}'>{(now / denom * 100) if denom else 0.0:.1f}%</td>"
            f"<td style='{num}font-weight:700;color:{gcol};'>{'+' if up else ''}{_money(gain)}</td>"
            f"<td style='{num}font-weight:800;color:{gcol};'>{ret:+.1f}%</td>"
            f"<td style='{base}'>{signals_html(c, ticker_signals(r['stock']))}</td>"
            f"</tr>")
    t_gain = t_now - t_inv
    t_ret = (t_gain / t_inv * 100) if t_inv else 0.0
    tcol = c["pos"] if t_gain >= 0 else c["neg"]
    tb = f"border:1px solid {c['border']};padding:7px 9px;color:{c['text']};white-space:nowrap;font-weight:900;"
    tn = f"{tb}text-align:right;font-variant-numeric:tabular-nums;"
    body += (
        f"<tr style='background:{c['raised']}'>"
        f"<td style='{tb}'>TOTAL</td><td style='{tb}'></td><td style='{tb}'></td>"
        f"<td style='{tb}'></td><td style='{tb}'></td><td style='{tb}'></td><td style='{tb}'></td><td style='{tb}'></td>"
        f"<td style='{tn}'>{_money(t_inv)}</td>"
        f"<td style='{tn}'>{_money(t_now)}</td>"
        f"<td style='{tn}'>{(t_now / denom * 100) if denom else 0.0:.0f}%</td>"
        f"<td style='{tn}color:{tcol};'>{'+' if t_gain >= 0 else ''}{_money(t_gain)}</td>"
        f"<td style='{tn}color:{tcol};'>{t_ret:+.1f}%</td>"
        f"<td style='{tb}'></td>"
        f"</tr>")
    return (f"<div style='overflow:auto;max-height:560px;border:1px solid {c['border']};border-radius:8px;margin-top:8px;'>"
            f"<table style='border-collapse:collapse;font-size:12.5px;width:100%;'>"
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>")


def _report_pdf(order, accts, rolls, g_inv, g_now, g_gain, g_ret, g_cash, keyf, fname, ftime, nlive) -> bytes:
    """The whole Rollover Monitor screen as a native PDF — hero tiles → per-account detail (entry →
    now → return). Light theme for print. Pure display of the same numbers on screen."""
    from io import BytesIO
    from reportlab.lib.pagesizes import letter, landscape
    from reportlab.lib import colors as rc
    from reportlab.lib.units import inch
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer

    POS = rc.HexColor("#1a7f37"); NEG = rc.HexColor("#cf222e"); MUT = rc.HexColor("#6b7280")
    INK = rc.HexColor("#111827"); HEADBG = rc.HexColor("#1f2937"); LINE = rc.HexColor("#d0d7de")

    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=styles["Title"], fontSize=17, textColor=INK, alignment=0, spaceAfter=1)
    meta = ParagraphStyle("meta", parent=styles["Normal"], fontSize=8.5, textColor=MUT, spaceAfter=6)
    acct = ParagraphStyle("acct", parent=styles["Normal"], fontSize=10, textColor=INK, leading=14, spaceBefore=9, spaceAfter=3)
    story = []
    story.append(Paragraph("Rollover Monitor", h1))
    px = "Live prices · Robinhood" if nlive else "CSV snapshot prices"
    story.append(Paragraph(f"{fname} &nbsp;·&nbsp; {ftime} &nbsp;·&nbsp; {px} &nbsp;·&nbsp; "
                           f"Rollover IRA + Roth IRA redeployment (SPY → QQQ/stocks)", meta))

    def tile(lbl, val, col, sub):
        return Paragraph(f"<font size=7.5 color='#6b7280'>{lbl}</font><br/>"
                         f"<font size=15 color='{col}'><b>{val}</b></font><br/>"
                         f"<font size=7 color='#6b7280'>{sub}</font>", styles["Normal"])
    gcolh = "#1a7f37" if g_gain >= 0 else "#cf222e"
    hero = Table([[tile("INVESTED (ENTRY)", _money(g_inv), "#111827", "at your average cost"),
                   tile("CURRENT VALUE", _money(g_now), "#111827", f"stocks now · +{_money(g_cash)} cash parked"),
                   tile("GAIN", f"{'+' if g_gain >= 0 else ''}{_money(g_gain)}", gcolh,
                        f"{g_ret:+.1f}% on the redeployed money")]],
                 colWidths=[3.3 * inch] * 3)
    hero.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, LINE), ("INNERGRID", (0, 0), (-1, -1), 0.5, LINE),
                              ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 9),
                              ("BOTTOMPADDING", (0, 0), (-1, -1), 9), ("LEFTPADDING", (0, 0), (-1, -1), 11)]))
    story.append(hero); story.append(Spacer(1, 10))

    tbl_base = [("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("BACKGROUND", (0, 0), (-1, 0), HEADBG),
                ("TEXTCOLOR", (0, 0), (-1, 0), rc.white), ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -1), 0.4, LINE), ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                ("ALIGN", (0, 0), (0, -1), "LEFT"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6)]

    for k in order:
        rec, R = accts[k], rolls[k]
        gcol = "#1a7f37" if R["gain"] >= 0 else "#cf222e"
        hdr = (f"<b>{rec['label']}</b> &nbsp;<font size=8 color='#6b7280'>{R['n']} positions · "
               f"{_money(R['cash'])} cash</font> &nbsp;&nbsp;<font size=8 color='#6b7280'>Invested</font> "
               f"<b>{_money(R['inv'])}</b> → <b>{_money(R['now'])}</b> &nbsp;"
               f"<font size=8 color='#6b7280'>Gain</font> <font color='{gcol}'>"
               f"{'+' if R['gain'] >= 0 else ''}{_money(R['gain'])} ({R['ret']:+.1f}%)</font>")
        story.append(Paragraph(hdr, acct))
        d = [["Stock", "Shares", "Entry (Avg)", "Now Px", "Invested", "Current", "Gain $", "Return"]]
        dc = []
        for r in sorted((x for x in rec["shares"] if not x.get("no_cost")), key=keyf):
            be, now = r["be"], r["now"]; gain = now - be; ret = (gain / be * 100) if be else 0.0
            d.append([r["stock"], f"{r['qty']:g}", f"${r['avg']:,.2f}", f"${r['now_px']:,.2f}",
                      _money(be), _money(now), f"{'+' if gain >= 0 else ''}{_money(gain)}", f"{ret:+.1f}%"])
            dc.append(("TEXTCOLOR", (6, len(d) - 1), (7, len(d) - 1), POS if gain >= 0 else NEG))
        tg = R["gain"]
        d.append(["TOTAL", "", "", "", _money(R["inv"]), _money(R["now"]),
                  f"{'+' if tg >= 0 else ''}{_money(tg)}", f"{R['ret']:+.1f}%"])
        tr = len(d) - 1
        dc += [("FONTNAME", (0, tr), (-1, tr), "Helvetica-Bold"), ("BACKGROUND", (0, tr), (-1, tr), rc.HexColor("#f6f8fa")),
               ("TEXTCOLOR", (6, tr), (7, tr), POS if tg >= 0 else NEG)]
        dt = Table(d, colWidths=[1.0 * inch, 0.8 * inch, 1.1 * inch, 1.0 * inch, 1.3 * inch, 1.3 * inch, 1.3 * inch, 0.9 * inch], repeatRows=1)
        dt.setStyle(TableStyle(tbl_base + dc + [("BACKGROUND", (0, 1), (-1, tr - 1), rc.white)]))
        story.append(dt)

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(letter), leftMargin=0.4 * inch, rightMargin=0.4 * inch,
                            topMargin=0.4 * inch, bottomMargin=0.4 * inch, title="Rollover Monitor")
    doc.build(story)
    return buf.getvalue()


def render(c: dict) -> None:
    ucol, rcol, pcol = st.columns([4, 1, 1], vertical_alignment="bottom")
    with ucol:
        up = st.file_uploader("Upload Fidelity positions CSV", type=["csv"], key="roll_up",
                              help="Fidelity → Positions → Download. Shared with Recovery Portfolio — "
                                   "upload once, both tools use it. Re-upload to refresh prices.")
    with rcol:
        if st.button("↻ Clear", use_container_width=True, help="Drop the loaded CSV"):
            state.save_fidelity_raw(None, {})
            st.rerun()
    pdf_slot = pcol.empty()                              # filled after the data is built
    if up is not None:
        state.save_fidelity_raw(up.getvalue(),
                                {"name": up.name, "time": datetime.now().strftime("%Y-%m-%d %I:%M %p")})

    raw, meta = state.load_fidelity_raw()
    if not raw:
        st.info("Upload your **Fidelity positions CSV** to see how your **Rollover IRA + Roth IRA** "
                "redeployment is doing — every position's entry price, where it is now, the % return, "
                "and each account's invested → current → gain. (You pulled this money out of SPY and "
                "into QQQ/stocks at the lows — this is how that's playing out.)")
        rules_card(c, _LEAD, _STEPS, title="How this tool works", sub="the math")
        rules_card(c, _LADDER_LEAD, _LADDER_STEPS, title="The Rollover Ladder", sub="reference")
        return

    accts = _parse_accounts(raw)
    accts = {k: v for k, v in accts.items() if k in ROLLOVER_ACCTS}   # Rollover + Roth only
    for k, lbl in ROLLOVER_ACCTS.items():
        if k in accts:
            accts[k]["label"] = lbl
    if not accts:
        st.warning("No Rollover IRA or Roth IRA positions found in this CSV.")
        return
    nlive, ntot = _apply_live_prices(accts)

    # order: Rollover first, then Roth
    order = [k for k in ("270254439", "264825991") if k in accts]
    rolls = {k: _roll(accts[k]) for k in order}

    g_inv = sum(R["inv"] for R in rolls.values())
    g_now = sum(R["now"] for R in rolls.values())
    g_gain = g_now - g_inv
    g_ret = (g_gain / g_inv * 100) if g_inv else 0.0
    g_cash = sum(R["cash"] for R in rolls.values())

    # Start-of-year (Jan 1) base + ATH per account from Config → true YTD and "% from ATH".
    ext = gsheet.monitor_externals()
    YTD_START = {"Rollover IRA": ext.get("ytd_rollover", 0.0) or 0.0,
                 "ROTH IRA": ext.get("ytd_roth", 0.0) or 0.0}
    ATH_ACCT = {"Rollover IRA": ext.get("ath_rollover", 0.0) or 0.0,
                "ROTH IRA": ext.get("ath_roth", 0.0) or 0.0}
    # Trigger %s — seeded from the Config sheet so they PERSIST across reloads + iPhone.
    # Sheet cell is the sticky source of truth; the on-screen −/+ is a live override for this session.
    ROT_TRIG_DEFAULT = (ext.get("rotation_trigger_pct") or 0.0) or 7.0    # QQQ drawdown → rotate SPY→QQQ
    STEP_TRIG_DEFAULT = (ext.get("step_up_pct") or 0.0) or 20.0           # stock gain → step up to QQQ
    g_start = sum(YTD_START.get(ROLLOVER_ACCTS[k], 0.0) for k in order)
    g_curtot = g_now + g_cash
    g_ytd = g_curtot - g_start
    g_ytd_pct = (g_ytd / g_start * 100) if g_start else 0.0
    # 3-month / 52-week highs for every held ticker (one batched download, cached 15 min).
    all_syms = tuple(sorted({r["stock"].upper() for k in order
                             for r in accts[k]["shares"] if not r.get("no_cost")}))
    highs = _highs_map(all_syms)

    fname = meta.get("name", "Fidelity CSV") if meta else "Fidelity CSV"
    ftime = meta.get("time", "") if meta else ""
    px_badge = (f"<span style='color:{c['pos']};font-weight:800;'>🟢 Live prices · Robinhood ({nlive}/{ntot})</span>"
                if nlive else
                f"<span style='color:{c['muted']};font-weight:700;'>⚪ CSV snapshot prices — Robinhood unavailable</span>")
    st.markdown(
        f"<div style='display:flex;gap:14px;flex-wrap:wrap;align-items:center;padding:8px 0 2px;'>"
        f"<span style='color:{c['pos']};font-weight:800;'>✓ Rollover IRA + Roth IRA · "
        f"{sum(R['n'] for R in rolls.values())} positions</span>{px_badge}"
        f"<span style='color:{c['muted']};'>{fname} · {ftime}</span></div>", unsafe_allow_html=True)

    # ── top overview: started (Jan 1) → now → YTD % → ATH → % from ATH ──
    st.markdown(_summary_table(c, order, accts, rolls, YTD_START, ATH_ACCT), unsafe_allow_html=True)

    # ── YTD vs the indexes (YOU = combined rollover, vs SPY / QQQ) ──
    bench = _bench_ytd()
    chips = []
    if g_start:
        chips.append(("YOU", g_ytd_pct, True))
    for nm in ("SPY", "QQQ"):
        if bench.get(nm) is not None:
            chips.append((nm, bench[nm], False))
    if chips:
        def _chip(nm, p, strong):
            col = c["pos"] if p >= 0 else c["neg"]
            bg = _tint(c["pos"], 0.12) if strong else c["panel"]
            return (f"<div style='flex:1;text-align:center;padding:6px 4px;border-radius:8px;"
                    f"background:{bg};border:1px solid {c['border']};'>"
                    f"<div style='font-size:9.5px;letter-spacing:.5px;color:{c['muted']};font-weight:700;'>{nm}</div>"
                    f"<div style='font-size:{15 if strong else 14}px;font-weight:{900 if strong else 800};"
                    f"color:{col};font-variant-numeric:tabular-nums;'>{p:+.1f}%</div></div>")
        st.markdown(
            f"<div style='display:flex;gap:6px;margin:2px 0 6px;'>"
            f"<div style='align-self:center;font-size:10px;color:{c['muted']};font-weight:700;"
            f"letter-spacing:.5px;padding-right:2px;'>YTD vs<br>indexes</div>"
            + "".join(_chip(nm, p, s) for nm, p, s in chips) + "</div>", unsafe_allow_html=True)

    # slim footnote: the dip-buy cost basis + its gain, and cash dry powder (the only bits the table omits)
    gc = c["pos"] if g_gain >= 0 else c["neg"]
    st.markdown(
        f"<div style='font-size:12px;color:{c['muted']};margin:2px 0 4px;'>"
        f"Dip-buy cost {_money(g_inv)} → {_money(g_now)} · "
        f"<b style='color:{gc}'>{'+' if g_gain >= 0 else ''}{_money(g_gain)} ({g_ret:+.1f}%)</b> on the buys · "
        f"<b style='color:{c['text']}'>{_money(g_cash)}</b> cash dry powder</div>", unsafe_allow_html=True)

    # ── SPY ⇄ QQQ rotation signal (compact): depth trigger + rebound captured ──
    tcol, scol, _sp = st.columns([1, 1, 2], vertical_alignment="bottom")
    with tcol:
        thr = st.number_input("QQQ drawdown trigger %", min_value=3.0, max_value=20.0,
                              value=float(ROT_TRIG_DEFAULT), step=1.0, key="roll_thr",
                              help="Flag ROTATE → QQQ when QQQ is this far below its recent monthly peak. "
                                   "Default comes from Config cell 'Rotation Trigger %' so it sticks.")
    with scol:
        step_pct = st.number_input("Stock → QQQ gain trigger %", min_value=5.0, max_value=60.0,
                                   value=float(STEP_TRIG_DEFAULT), step=1.0, key="roll_step",
                                   help="A position up this much from cost turns GREEN ▲ = take the win, "
                                        "step it up to QQQ. Default from Config cell 'Step-Up Trigger %' so it sticks.")
    rot = _rotation(thr)
    if rot:
        tone_col = {"trigger": c["neg"], "hold": c["pos"], "exit": "#e3a63a",
                    "wait": c["muted"], "watch": "#e3a63a"}.get(rot["tone"], c["muted"])
        cap = ""
        if rot["tone"] in ("hold", "exit"):
            cdol = rot["excess"] / 100 * g_now
            ccol = c["pos"] if rot["excess"] >= 0 else c["neg"]
            cap = (f" &nbsp;·&nbsp; <span style='color:{c['muted']}'>captured since trough</span> "
                   f"QQQ <b>{rot['qqq_reb']:+.1f}%</b> vs SPY <b>{rot['spy_reb']:+.1f}%</b> → "
                   f"<b style='color:{ccol}'>{'+' if cdol >= 0 else ''}{_money(cdol)}</b> "
                   f"<span style='color:{c['muted']}'>extra vs SPY</span>")
        # THE SPREAD — the whole point: how much MORE QQQ is down than SPY right now = opportunity to capture.
        sp = ""
        if rot["spread"] > 0.3 and rot["dd"] < -0.5:
            sp = (f"<br><span style='color:{c['muted']}'>spread now:</span> "
                  f"QQQ <b>{rot['dd']:+.1f}%</b> vs SPY <b>{rot['spy_dd']:+.1f}%</b> → "
                  f"<b style='color:{c['text']}'>QQQ down {rot['spread']:.1f} pts more</b> "
                  f"<span style='color:{c['muted']}'>= the spread to capture</span>")
        st.markdown(
            f"<div style='margin:2px 0 6px;padding:9px 13px;border-left:4px solid {tone_col};"
            f"background:{_tint(tone_col, 0.10)};border-radius:8px;font-size:13px;'>"
            f"<b style='color:{tone_col};font-size:14px;'>{rot['state']}</b> "
            f"<span style='color:{c['muted']}'>&nbsp;·&nbsp; QQQ {rot['dd']:+.1f}% from peak "
            f"(trigger ≥ {rot['thr']:.0f}%)</span>{cap}{sp}</div>", unsafe_allow_html=True)

    # ── sort control ──
    _, scol = st.columns([3, 2], vertical_alignment="bottom")
    with scol:
        if st.session_state.get("roll_sort") not in SORT_OPTS:
            st.session_state["roll_sort"] = "Value"
        st.segmented_control("Sort by", list(SORT_OPTS), key="roll_sort", label_visibility="collapsed")
    keyf = SORT_OPTS.get(st.session_state.get("roll_sort", "Value"), SORT_OPTS["Value"])

    # ── PDF export (hero + per-account detail) → the reserved top-row slot ──
    try:
        pdf_bytes = _report_pdf(order, accts, rolls, g_inv, g_now, g_gain, g_ret, g_cash, keyf, fname, ftime, nlive)
        stamp = datetime.now().strftime("%Y-%m-%d")
        pdf_slot.download_button("⬇ PDF", data=pdf_bytes, file_name=f"JP_Rollover_Monitor_{stamp}.pdf",
                                 mime="application/pdf", use_container_width=True,
                                 help="Download this screen (hero + per-account detail) as a PDF")
    except Exception as e:
        pdf_slot.caption(f"PDF n/a: {e}")

    # ── per-account detail ──
    for k in order:
        rec, R = accts[k], rolls[k]
        label = rec["label"]
        tag = ACCT_TAG.get(label, c["accent"])
        rows = sorted((r for r in rec["shares"] if not r.get("no_cost")), key=keyf)
        gcol = c["pos"] if R["gain"] >= 0 else c["neg"]
        st.markdown(
            f"<div style='margin:20px 0 2px;padding:9px 13px;border-left:4px solid {tag};"
            f"background:{_tint(tag, 0.10)};border-radius:8px;display:flex;align-items:center;gap:12px;flex-wrap:wrap;'>"
            f"<span style='font-size:16px;font-weight:900;color:{c['text']}'>{label}</span>"
            f"<span style='font-size:12px;color:{c['muted']}'>{R['n']} positions · {_money(R['cash'])} cash</span>"
            f"<span style='flex:1'></span>"
            f"<span style='font-size:12.5px;color:{c['muted']}'>Invested <b style='color:{c['text']}'>{_money(R['inv'])}</b></span>"
            f"<span style='font-size:12.5px;color:{c['muted']}'>→ now <b style='color:{c['text']}'>{_money(R['now'])}</b></span>"
            f"<span style='font-size:13px;color:{c['muted']}'>Gain <b style='color:{gcol}'>"
            f"{'+' if R['gain'] >= 0 else ''}{_money(R['gain'])} ({R['ret']:+.1f}%)</b></span>"
            f"</div>", unsafe_allow_html=True)
        if rows:
            st.markdown(_acct_table(c, rows, highs, step_pct, R["now"] + R["cash"]), unsafe_allow_html=True)

    rules_card(c, _LEAD, _STEPS, title="How this tool works", sub="the math")
    rules_card(c, _LADDER_LEAD, _LADDER_STEPS, title="The Rollover Ladder", sub="reference")


_LEAD = ("<b>Question it answers:</b> I pulled my Rollover IRA + Roth IRA out of SPY and redeployed it "
         "into QQQ and individual stocks at the lows — how is each position doing now? Shows what you got "
         "in at (average cost), where it is now, the % return, and each account's invested → current → gain. "
         "Pure arithmetic off your Fidelity export; nothing is fetched or traded.")

_STEPS = [
    ("Upload Fidelity Positions CSV", "shared with Recovery Portfolio — upload once, both tools read it"),
    ("Keep only Rollover IRA + Roth IRA", "the two accounts you redeployed out of SPY"),
    ("Entry = Average Cost Basis", "the price you got in at when you moved the money"),
    ("Now Px = live Robinhood price", "CSV snapshot price is the fallback when RH is dormant"),
    ("Invested → Current", "Invested = shares × entry (cost basis) · Current = shares × now"),
    ("Return = (Current − Invested) ÷ Invested", "per position and per account; cash is parked, shown but not in the return"),
]

# 🪜 The Rollover Ladder — the rule this tool enforces (reference).
_LADDER_LEAD = ("<b>The rule:</b> the Rollover ladder is <b>SPY → QQQ → stocks → leverage</b>. "
                "When things fall by a set %, step <b>down</b> into more risk to buy the dip. When they "
                "recover by a set %, climb back <b>up</b> toward safety — in the <b>reverse</b> order. "
                "Two numbers: <b>QQQ −7%</b> (SPY→QQQ) and <b>stock +20%</b> (stock→QQQ).")

_LADDER_STEPS = [
    ("DOWN · SPY → QQQ", "when QQQ is ≥ 7% below its recent peak — buy the index dip (QQQ falls harder, bounces harder)"),
    ("DOWN · QQQ → Stocks", "when individual names are way down — move some QQQ into the hardest-hit stocks for the biggest rebound"),
    ("DOWN · Stocks → Leverage", "deepest dips only (SOXL etc.)"),
    ("UP · Stock → QQQ at +20%", "take the win when a stock is +20% from cost — the 🟢 green ▲ ticker. NOT the old all-time high; +20% is the trigger"),
    ("UP · QQQ → SPY", "once QQQ recovers its drop / captures the rebound — back to home base"),
    ("UP · Reverse order", "come back up in the opposite order you went down: leverage → stocks → QQQ → SPY, one rung at a time as each recovers"),
]
