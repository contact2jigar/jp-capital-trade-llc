"""📊 Board — a tabular re-imagining of the Cockpit: everything as $ + % tables.

Same live numbers as the Cockpit (command_center.board_data), but organized as the
MonitorBoard tables Jigar lives in: Premium Goals, Wheel Capital, the Focus Matrix
(gaps · breaker · itm · leap), and monthly Performance. Reuses the Cockpit's VIX
strip + shared styling and adds compact board tables. Never places an order.

This is the in-progress replacement for the Cockpit; both run side by side for now.
"""

from __future__ import annotations

import datetime as _dt
import math

import pandas as pd
import streamlit as st

from logic import monitor as engine
from services import config_store
from services import yahoo
from ui import benchmark
from ui.pages import command_center as cc
from ui.pages import cockpit as ck        # shared palettes + helpers (VIX strip, perf, css)

_m = ck._m
_MMF_YIELD = 3.1   # money-market 7-day yield (SPAXX-type core) — bump when Fidelity changes it


def _btag(icon_label: str, sub: str, P: dict) -> str:
    emoji, _, label = icon_label.partition(" ")           # enlarge just the leading emoji
    inner = f"<span class='ck-temoji'>{emoji}</span> {label}" if label else icon_label
    return (f"<div class='ck-chead'><div class='ck-acct'>"
            f"<span class='ck-tag' style='color:{P['ink']};background:{P['steel']}33;"
            f"border:1px solid {P['steel']}88'>{inner}</span>"
            f"<span class='ck-sub'>{sub}</span></div></div>")


def _collapsible(tag: str, body: str, hint: str = "", open_: bool = False) -> str:
    """Wrap a card's header+body in a native <details> so the whole card collapses
    (default CLOSED), matching the iPhone's collapsible cards. `tag` is a _btag header;
    `hint` is a short status (e.g. '21 ITM', '11 this week') shown on the closed summary."""
    op = " open" if open_ else ""
    hintspan = f"<span class='ck-colhint'>{hint}</span>" if hint else ""
    return (f"<details class='ck-col'{op}>"
            f"<summary class='ck-colsum'>{tag}{hintspan}<span class='ck-colmk'></span></summary>"
            f"<div class='ck-colbody'>{body}</div></details>")


def _goals(prem: list, P: dict, mo_earned: float | None = None) -> str:
    """Premium goals — Week & Month: Goal / Earned / Gap ($) + run-rate %."""
    d = {}
    for lbl, val in prem or []:
        s = str(lbl).lower()
        per = "wk" if ("wk" in s or "week" in s) else "mo"
        kind = "goal" if "goal" in s else "earned" if "earn" in s else "gap" if "gap" in s else None
        if kind:
            d[f"{per}_{kind}"] = float(val or 0)
    if mo_earned is not None:
        d["mo_earned"] = mo_earned

    def row(per, name):
        goal = d.get(f"{per}_goal", 0) or 1
        earned = d.get(f"{per}_earned", 0)
        gap = goal - earned
        rate = earned / goal * 100
        rc = P["green"] if rate >= 90 else "#facc15" if rate >= 50 else "#3b82f6"
        gaptxt = f"+{_m(-gap)}" if gap < 0 else _m(gap)
        gcol = P["green"] if gap < 0 else P["amber"]
        return (f"<tr><td class='ck-btl'>{name}</td><td>{_m(goal)}</td>"
                f"<td style='color:{rc}'>{_m(earned)}</td>"
                f"<td style='color:{gcol}'>{gaptxt}</td>"
                f"<td style='color:{rc}'>{rate:.0f}%</td></tr>")

    head = "<tr><th>Period</th><th>Goal</th><th>Earned</th><th>Gap</th><th>Rate</th></tr>"
    return (f"<div class='ck-card ck-bcard'>{_btag('🎯 PREMIUM GOALS', 'week · month', P)}"
            f"<table class='ck-btbl'><thead>{head}</thead>"
            f"<tbody>{row('wk', 'Week')}{row('mo', 'Month')}</tbody></table></div>")


def _wheel_table(r: dict, P: dict) -> str:
    """Wheel-capital breakdown — Capital…Ready-to-Deploy, per account, $ + %."""
    I, L = r["ira"], r["llc"]
    ks = ["cap", "ath", "vault", "wcap", "cih", "dep", "csp", "cc", "leap", "rtd"]
    T = {k: (I.get(k) or 0) + (L.get(k) or 0) for k in ks}
    accts = [("IRA", I), ("LLC", L), ("Total", T)]
    rows_def = [("Capital", "wcap", "cap"), ("Cash Vault", "vault", "ath"),
                ("Cash in Hand", "cih", "wcap"), ("Deployed", "dep", "wcap"),
                ("CSP", "csp", "wcap"), ("CC", "cc", "wcap"),
                ("LEAP", "leap", "wcap"), ("Ready to Deploy", "rtd", "wcap")]
    head = "<tr><th>Wheel capital</th>" + "".join(f"<th>{n}</th>" for n, _ in accts) + "</tr>"
    body = ""
    for lbl, key, base in rows_def:
        hi = key == "rtd"
        cells = ""
        for _, a in accts:
            amt = a.get(key) or 0
            b = a.get(base) or 0
            pct = (amt / b * 100) if b else 0
            cells += (f"<td><div class='ck-wamt' style='color:{P['green'] if hi else P['ink']}'>{_m(amt)}</div>"
                      f"<div class='ck-wpct' style='color:{P['green'] if hi else P['mut']}'>{pct:.1f}%</div></td>")
        body += f"<tr class='{'ck-wrtd' if hi else ''}'><td class='ck-btl'>{lbl}</td>{cells}</tr>"
    return (f"<div class='ck-card ck-bcard'>{_btag('💰 WHEEL CAPITAL', '$ · % · per account', P)}"
            f"<table class='ck-btbl ck-wtbl'><thead>{head}</thead><tbody>{body}</tbody></table></div>")


def _matrix_table(r: dict, P: dict) -> str:
    """Focus matrix — the gate/risk table: gaps · breaker · itm · leap, per account."""
    rows = [("IRA", r["ira"]), ("LLC", r["llc"]), ("Total", r["total"])]
    cols = ["CSP Gap", "CC Breaker", "Freeze Gap", "%CSP ITM", "LEAP %", "LEAP Gap"]
    head = "<tr><th>Account</th>" + "".join(f"<th>{col}</th>" for col in cols) + "</tr>"
    body = ""
    for name, a in rows:
        rtd, ccb = a.get("rtd", 0), (a.get("ccbrk") or 0) * 100
        brkgap, itm = a.get("brkgap", 0), (a.get("cspitm") or 0) * 100
        lp, lg = (a.get("leappct") or 0) * 100, a.get("leapgap", 0)
        bc = P["green"] if ccb < 25 else (P["orange"] if ccb < 30 else P["red"])
        lgc = P["green"] if lg >= 0 else P["red"]
        tot = "ck-mtot" if name == "Total" else ""
        body += (f"<tr class='{tot}'><td class='ck-btl'>{name}</td>"
                 f"<td style='color:{P['green']}'>{_m(rtd)}</td>"
                 f"<td style='color:{bc};font-weight:800'>{ccb:.1f}%</td>"
                 f"<td style='color:{P['green']}'>{_m(brkgap)}</td>"
                 f"<td>{itm:.1f}%</td><td>{lp:.1f}%</td>"
                 f"<td style='color:{lgc}'>{_m(lg)}</td></tr>")
    return (f"<div class='ck-card ck-bcard'>{_btag('🚦 FOCUS MATRIX', 'gaps · breaker · itm · leap', P)}"
            f"<table class='ck-btbl'><thead>{head}</thead><tbody>{body}</tbody></table></div>")


def _goal_card(prem: list, P: dict, mo_earned: float | None = None) -> str:
    """Premium goals merged into ONE compact card — Weekly + Monthly rows, each with the
    earned/goal, gap text, and the blue→yellow→green progress meter."""
    d = {}
    for lbl, val in prem or []:
        s = str(lbl).lower()
        per = "wk" if ("wk" in s or "week" in s) else "mo"
        kind = "goal" if "goal" in s else "earned" if "earn" in s else "gap" if "gap" in s else None
        if kind:
            d[f"{per}_{kind}"] = float(val or 0)
    if mo_earned is not None:
        d["mo_earned"] = mo_earned

    def row(per, title):
        goal = d.get(f"{per}_goal", 0) or 1
        earned = d.get(f"{per}_earned", 0)
        gap = goal - earned
        rate = earned / goal * 100
        w = max(0.0, min(100.0, rate))
        pc = P["green"] if rate >= 90 else "#facc15" if rate >= 50 else "#3b82f6"
        gaptxt = f"Beat goal by · {_m(-gap)}" if gap < 0 else f"Gap to goal · {_m(gap)}"
        gcol = P["green"] if gap < 0 else P["amber"]
        return (f"<div class='ck-grow'>"
                f"<div class='ck-phead'><span class='ck-plabel'>💰 {title}</span>"
                f"<span class='ck-pval'><b style='color:{pc}'>{_m(earned)}</b> "
                f"<span>/ {_m(goal)}</span></span></div>"
                f"<div class='ck-pbot'><span class='ck-pgaptxt' style='color:{gcol}'>{gaptxt}</span>"
                f"<div class='ck-pbar'><div class='ck-pband'></div>"
                f"<div class='ck-pneedle' style='left:{w:.1f}%'></div></div>"
                f"<span class='ck-prpct' style='color:{pc}'>{rate:.0f}%</span></div></div>")

    return (f"<div class='ck-card ck-goalcard'>{_btag('🎯 PREMIUM GOALS', 'weekly · monthly', P)}"
            f"{row('wk', 'Weekly earned')}{row('mo', 'Monthly earned')}</div>")


def _prem_dict(prem: list, mo_earned: float | None = None) -> dict:
    d = {}
    for lbl, val in prem or []:
        s = str(lbl).lower()
        per = "wk" if ("wk" in s or "week" in s) else "mo"
        kind = "goal" if "goal" in s else "earned" if "earn" in s else "gap" if "gap" in s else None
        if kind:
            d[f"{per}_{kind}"] = float(val or 0)
    if mo_earned is not None:
        d["mo_earned"] = mo_earned
    return d


def _period_card(title: str, earned: float, goal: float, P: dict) -> str:
    """Small single-period premium card: label + 💰, earned/goal, run-rate bar + %."""
    goal = goal or 1
    rate = earned / goal * 100
    w = max(0.0, min(100.0, rate))
    rcol = P["green"] if rate >= 100 else P["blue"]        # on track = blue, goal beaten = green
    return (f"<div class='ck-card ck-pcard2'>"
            f"<div class='ck-p2head'><span class='ck-p2label'>{title} earned premium</span>"
            f"<span class='ck-p2icon'>💰</span></div>"
            f"<div class='ck-p2val'><b style='color:{rcol}'>{_m(earned)}</b> <span>/ {_m(goal)}</span></div>"
            f"<div class='ck-p2rate'><span style='color:{rcol}'>{rate:.1f}%</span></div>"
            f"<div class='ck-p2track'><div class='ck-p2fill' style='width:{w:.1f}%'></div></div></div>")


def _meter(frac: float, P: dict, uid: str, zones: list, pace: float | None = None) -> str:
    """Semicircle meter — same geometry as the CC-breaker gauge so the row matches. A dim
    full-arc track, then a colored fill that grows LEFT→RIGHT to `frac`, lighting each
    `zones` colour in turn (red→amber→green), with a needle + arrowhead on top. `pace`
    (0..1) draws a 'today' tick on the arc — where you should be by end of today.
    `zones` = [(start, end, colour), …] as arc fractions 0..1 covering the whole scale."""
    cx, cy, r = 90, 86, 70
    f = max(0.0, min(1.0, float(frac)))

    def pol(deg, rad=r):
        a = math.radians(deg)
        return cx + rad * math.cos(a), cy - rad * math.sin(a)

    def arc(f1, f2, c, w=12):
        if f2 <= f1:
            return ""
        x1, y1 = pol(180 - f1 * 180)
        x2, y2 = pol(180 - f2 * 180)
        return (f'<path d="M{x1:.1f} {y1:.1f} A{r} {r} 0 0 1 {x2:.1f} {y2:.1f}" '
                f'fill="none" stroke="{c}" stroke-width="{w}" stroke-linecap="round"/>')

    track = arc(0.0, 1.0, P["line"], 12)
    fill = "".join(arc(a, min(b, f), c) for a, b, c in zones if f > a)
    pmark = ""
    if pace is not None:                               # "today" tick on the arc
        pf = max(0.0, min(1.0, float(pace)))
        mx1, my1 = pol(180 - pf * 180, r - 9)
        mx2, my2 = pol(180 - pf * 180, r + 9)
        pmark = (f'<line x1="{mx1:.1f}" y1="{my1:.1f}" x2="{mx2:.1f}" y2="{my2:.1f}" '
                 f'stroke="{P["ink"]}" stroke-width="2.5"/>')
    by = cy - 8                                        # raised, shorter needle so it clears the % below
    ang = math.radians(180 - f * 180)
    nx, ny = cx + 46 * math.cos(ang), by - 46 * math.sin(ang)
    mid = f"mtip{uid}"
    return f"""<svg viewBox="0 0 180 92" width="100%" style="max-width:172px" aria-label="meter {f * 100:.0f}%">
      <defs><marker id="{mid}" markerUnits="userSpaceOnUse" markerWidth="15" markerHeight="15" refX="3" refY="7.5" orient="auto"><path d="M0,0 L15,7.5 L0,15 Z" fill="{P['ink']}"/></marker></defs>
      {track}{fill}{pmark}
      <line x1="{cx}" y1="{by}" x2="{nx:.1f}" y2="{ny:.1f}" stroke="{P['ink']}" stroke-width="2.5" stroke-linecap="round" marker-end="url(#{mid})"/>
      <circle cx="{cx}" cy="{by}" r="4" fill="{P['ink']}"/>
      <circle cx="{cx}" cy="{by}" r="7" fill="none" stroke="{P['line']}" stroke-width="1.5"/>
    </svg>"""


def _pace_fracs():
    """How far through the week / month we are, by TRADING days (premium is earned on
    trading days). Weekly = trading days elapsed ÷ 5; Monthly = business days elapsed ÷
    the month's total business days. Used to pro-rate the goal to a 'should be here today'."""
    import calendar
    import datetime as _d
    t = _d.date.today()
    # Mon→1/5 … Fri→5/5, Sat→5/5 (finished week still shown); Sun→0 (new week reset).
    wk = 0.0 if t.weekday() == 6 else min(t.weekday() + 1, 5) / 5.0

    def _bdays(d1, d2):
        n, d = 0, d1
        while d <= d2:
            if d.weekday() < 5:
                n += 1
            d += _d.timedelta(days=1)
        return n
    first = t.replace(day=1)
    last = t.replace(day=calendar.monthrange(t.year, t.month)[1])
    tot = _bdays(first, last)
    mo = (_bdays(first, t) / tot) if tot else 0.0
    return wk, mo


def _year_frac() -> float:
    """Fraction of the YEAR elapsed by trading (business) days — for the yearly goal's pace."""
    import datetime as _d
    t = _d.date.today()

    def _bd(d1, d2):
        n, d = 0, d1
        while d <= d2:
            if d.weekday() < 5:
                n += 1
            d += _d.timedelta(days=1)
        return n
    tot = _bd(_d.date(t.year, 1, 1), _d.date(t.year, 12, 31))
    return (_bd(_d.date(t.year, 1, 1), t) / tot) if tot else 0.0


def _goalmeter_card(pd: dict, P: dict) -> str:
    """Premium Goals — two meter dials (Weekly · Monthly). Needle = run-rate on a 0–100%
    dial where 100% = goal = the far-right end; over-goal pins full right and the % still
    shows the beat. A pace line shows where you should be *today* (goal pro-rated by
    trading days elapsed) and whether you're ahead or behind that."""
    wk_frac, mo_frac = _pace_fracs()

    def one(per, name):
        goal = pd.get(f"{per}_goal", 0) or 1
        earned = pd.get(f"{per}_earned", 0) or 0
        rate = earned / goal * 100
        pace_t = goal * (wk_frac if per == "wk" else mo_frac)      # where you should be today
        # Colour the dial by PACE: how you track vs today's pro-rated target.
        ratio = (earned / pace_t) if pace_t > 0 else (2.0 if earned > 0 else 1.0)  # 0/0 = on pace
        pcol = (P["green"] if ratio >= 1.0 else "#f2c436" if ratio >= 0.75
                else "#f08a24" if ratio >= 0.5 else P["red"])
        zones = [(0.0, 1.0, pcol)]                     # fill length = % of goal · colour = pace
        tag = "ahead" if ratio >= 1.0 else "behind"
        return (f"<div class='ck-bg'><div class='ck-bglabel'>{name}</div>"
                f"{_meter(rate / 100.0, P, 'gl' + per, zones, pace=(wk_frac if per == 'wk' else mo_frac))}"
                f"<div class='ck-gv' style='color:{pcol}'>{rate:.0f}%</div>"
                f"<div class='ck-gz'>{_m(earned)} <span>/ {_m(goal)}</span></div>"
                f"<div style='font-size:9.5px;font-weight:700;color:{pcol};margin-top:1px;'>"
                f"pace {_m(pace_t)} · {tag}</div></div>")
    return (f"<div class='ck-card ck-brkcard ck-gm'>{_btag('🎯 GOALS', '47% AOR · 1.5% ATH', P)}"
            f"<div class='ck-bgrow2'>{one('wk', 'WEEKLY')}{one('mo', 'MONTHLY')}</div></div>")


_PACE_STARTED = 0.05       # below this fraction elapsed, "ahead/behind" is meaningless


def _pace_status(earned: float, goal: float, pf: float, P: dict):
    """(colour, label) for a bar. Colour by how earned tracks today's pace target; the
    label carries the DOLLAR gap vs pace (±$X) — the sign says ahead/behind, the amount
    says whether to push or coast (+$998 on day 2 ≠ +$8,000 on day 12). When the period
    has barely started (pf < 5%) the pace target is ~0, so we show a neutral 'not started'
    instead of pretending a dollar gap is meaningful."""
    pace_t = goal * pf
    if pf < _PACE_STARTED:
        return P["mut"], "not started"
    vs = earned - pace_t
    ratio = (earned / pace_t) if pace_t > 0 else (2.0 if earned > 0 else 1.0)
    col = (P["green"] if ratio >= 1.0 else "#f2c436" if ratio >= 0.75
           else "#f08a24" if ratio >= 0.5 else P["red"])
    return col, f"{'+' if vs >= 0 else '−'}{_m(abs(vs))} vs pace"


def _goalbar_card(pd: dict, P: dict) -> str:
    """Premium Goals as full bullet bars (Monthly + Weekly). The BAR is blue — it shows
    progress toward the goal $ (0 → goal). The 'today' tick marks where you should be by
    end of today, and the AHEAD/BEHIND badge + '±$ vs pace' line are coloured by pace
    (green ahead · warm behind · grey not-started). Each bar also shows % complete and
    $ remaining."""
    wk_frac, mo_frac = _pace_fracs()

    def bar(name, earned, goal, pf):
        goal = goal or 1
        # The BAR carries the status by colour (no pressure number): GREEN when you're ahead of
        # where you should be TODAY (pace) or already past goal, GOLD when a little behind. The
        # right caption says how much is left to reach the full goal.
        pace_t = goal * pf
        pct = earned / goal * 100
        ahead = (earned >= pace_t) or (pct >= 100)
        fill = P["green"] if ahead else P["gold"]
        rem = goal - earned
        rtxt = f"{_m(rem)} to reach · {pct:.0f}%" if rem > 0 else f"goal met · {pct:.0f}% ✓"
        fill_pct = max(0.0, min(100.0, pct))
        mark_pct = max(0.0, min(100.0, pf * 100))
        # Weekly/Monthly only: show the ahead/behind-pace $ in the CENTRE of the same stats line
        # (no extra line → card height unchanged). Yearly keeps just earned/goal + to-reach.
        pace_span = ""
        if name != "YEARLY" and earned > goal:              # only when OVER the goal: how much ahead
            pace_span = (f"<span style='font-size:10.5px;font-weight:700;color:{P['green']};white-space:nowrap'>"
                         f"+{_m(earned - goal)} ahead</span>")
        return (
            f"<div style='margin:6px 8px 5px'>"
            # stats line: earned / goal (left) · ±pace (centre, wk/mo) · remaining-to-reach + % (right)
            f"<div style='display:flex;justify-content:space-between;align-items:baseline;gap:8px;margin-bottom:4px'>"
            f"<span style='font-size:13px;font-weight:800;color:{P['ink']};white-space:nowrap'>{_m(earned)} "
            f"<span style='font-size:9.5px;color:{P['mid']};font-weight:600'>/ {_m(goal)}</span></span>"
            f"{pace_span}"
            f"<span style='font-size:10.5px;color:{P['mut']};white-space:nowrap'>{rtxt}</span></div>"
            # label + colourful (pace-coloured) bar on one line
            f"<div style='display:flex;align-items:center;gap:9px'>"
            f"<span style='font-size:9px;letter-spacing:.06em;text-transform:uppercase;color:{P['mut']};"
            f"font-weight:800;width:54px;flex:none'>{name}</span>"
            f"<div style='position:relative;flex:1;height:11px;background:{P['track']};border-radius:6px'>"
            f"<div style='position:absolute;left:0;top:0;height:100%;width:{fill_pct:.1f}%;background:{fill};"
            f"border-radius:6px'></div>"
            f"<div style='position:absolute;top:-2px;bottom:-2px;left:{mark_pct:.1f}%;width:2px;background:{P['ink']}'></div>"
            f"</div></div></div>")

    mg, me = pd.get("mo_goal", 0) or 1, pd.get("mo_earned", 0) or 0
    wg, we = pd.get("wk_goal", 0) or 1, pd.get("wk_earned", 0) or 0
    yg, ye = pd.get("yr_goal", 0) or 1, pd.get("yr_earned", 0) or 0
    yr_frac = _year_frac()
    sep = f"<div style='border-top:1px solid {P['lsoft']};margin:2px 8px'></div>"
    yearly = f"{bar('YEARLY', ye, yg, yr_frac)}{sep}" if pd.get("yr_goal") else ""
    wcap = pd.get("wheel_cap") or 0
    third = f"Cap {_m(wcap)}" if wcap > 0 else "Base 70%"       # live wheel capital (the 30% base)
    _wheel_pct = int(config_store.get("goals", "annual_target_pct", 30))   # from Config sheet
    sub = f"Wheel {_wheel_pct}% · Deployed 38% · {third}"
    return (f"<div class='ck-card ck-brkcard'>{_btag('🎯 GOALS', sub, P)}"
            f"{yearly}"
            f"{bar('MONTHLY', me, mg, mo_frac)}"
            f"{sep}"
            f"{bar('WEEKLY', we, wg, wk_frac)}</div>")


def _breaker_detail(df, P: dict) -> str:
    """Expandable breakdown of what FILLS the CC Breaker — every open covered CALL and every
    ITM short PUT (strike > current price), with the Cash Reserve each contributes. Their sum
    is exactly the breaker numerator (cc + itm). Compact, fixed-height scrollable so the card
    never balloons; collapsed by default."""
    if df is None or getattr(df, "empty", True):
        return ""
    od = engine._openrows(df)
    need = ["Account", "Stock", "Opt Typ", "Strike Price", "Current Price", "Qty", "Cash Reserve"]
    if od.empty or any(cn not in od.columns for cn in need):
        return ""
    items = []
    for _, x in od.iterrows():
        typ = str(x["Opt Typ"]).upper()
        k, cur = engine._money(x["Strike Price"]), engine._money(x["Current Price"])
        res, qty = engine._money(x["Cash Reserve"]), engine._money(x["Qty"])
        if typ == "CALL":
            kind = "CC"
        elif typ == "PUT" and cur > 0 and k > cur:
            kind = "ITM Put"
        else:
            continue
        items.append((str(x["Account"]).upper(), str(x["Stock"]).upper(), kind, k, cur, qty, res))
    if not items:
        return (f"<details style='margin-top:6px'><summary style='cursor:pointer;font-size:10px;"
                f"color:{P['mut']};font-weight:700'>▸ what's inside</summary>"
                f"<div style='font-size:11px;color:{P['mut']};padding:4px 2px'>No CCs or ITM puts — "
                f"the breaker is all on the cash side.</div></details>")
    items.sort(key=lambda z: (z[0], z[2], -z[6]))
    tot = sum(z[6] for z in items)
    mono = 'font-family:"IBM Plex Mono",ui-monospace,monospace;'
    hd = f"font-size:9px;text-transform:uppercase;letter-spacing:.04em;color:{P['mut']};font-weight:700;"
    head = (f"<tr><th style='{hd}text-align:left;padding:2px 6px'>Acct</th>"
            f"<th style='{hd}text-align:left;padding:2px 6px'>Stock</th>"
            f"<th style='{hd}text-align:left;padding:2px 6px'>Type</th>"
            f"<th style='{hd}text-align:right;padding:2px 6px'>K</th>"
            f"<th style='{hd}text-align:right;padding:2px 6px'>Cur</th>"
            f"<th style='{hd}text-align:right;padding:2px 6px'>Qty</th>"
            f"<th style='{hd}text-align:right;padding:2px 6px'>Reserve</th></tr>")
    body = ""
    for acct, stk, kind, k, cur, qty, res in items:
        kc = P["amber"] if kind == "CC" else P["red"]
        body += (f"<tr style='font-size:11px;color:{P['ink']}'>"
                 f"<td style='padding:2px 6px'>{acct}</td>"
                 f"<td style='padding:2px 6px;font-weight:700'>{stk}</td>"
                 f"<td style='padding:2px 6px;color:{kc};font-weight:700'>{kind}</td>"
                 f"<td style='{mono}text-align:right;padding:2px 6px'>{k:.0f}</td>"
                 f"<td style='{mono}text-align:right;padding:2px 6px;color:{P['mut']}'>{cur:.0f}</td>"
                 f"<td style='{mono}text-align:right;padding:2px 6px'>{qty:.0f}</td>"
                 f"<td style='{mono}text-align:right;padding:2px 6px;font-weight:700'>{_m(res)}</td></tr>")
    return (f"<details style='margin-top:6px'>"
            f"<summary style='cursor:pointer;font-size:10px;color:{P['mut']};font-weight:700'>"
            f"▸ what's inside — {len(items)} positions · {_m(tot)} in the breaker</summary>"
            f"<div style='overflow:auto;max-height:170px;margin-top:4px'>"
            f"<table style='border-collapse:collapse;width:100%'>{head}{body}</table></div></details>")


def _itm_cc_cut(df) -> tuple[dict, float]:
    """Per-account Cash Reserve of the ITM covered calls (current price > strike → will be
    CALLED AWAY). This is exactly what leaves the breaker numerator once they're exercised:
    the shares sell at the strike and that capital returns to cash. {IRA, LLC}, total."""
    cut = {"IRA": 0.0, "LLC": 0.0}
    if df is None or getattr(df, "empty", True):
        return cut, 0.0
    od = engine._openrows(df)
    need = ["Account", "Opt Typ", "Strike Price", "Current Price", "Cash Reserve"]
    if od.empty or any(cn not in od.columns for cn in need):
        return cut, 0.0
    for _, x in od.iterrows():
        if str(x["Opt Typ"]).upper() != "CALL":
            continue
        k, curp = engine._money(x["Strike Price"]), engine._money(x["Current Price"])
        if curp > 0 and curp > k:                          # ITM covered call → called away at strike
            acct = str(x["Account"]).upper()
            if acct in cut:
                cut[acct] += engine._money(x["Cash Reserve"])
    return cut, cut["IRA"] + cut["LLC"]


def _breaker_card(r: dict, P: dict, df=None, if_called: bool = False) -> str:
    """CC Breaker — all three gauges (IRA · LLC · Total), the exact Cockpit semicircle, with an
    expandable breakdown of the CCs + ITM CSPs that fill it. The Now / If-called toggle recomputes
    the breaker as if every ITM covered call were exercised (its capital frees → the needle drops)."""
    from urllib.parse import urlencode
    cut, cut_tot = _itm_cc_cut(df)
    cutmap = {"IRA": cut.get("IRA", 0.0), "LLC": cut.get("LLC", 0.0), "Total": cut_tot}

    def one(name, a, wcap):
        c_cut = cutmap.get(name, 0.0) if if_called else 0.0
        brk = max(0.0, (a.get("ccbrk") or 0) * 100 - (c_cut / wcap * 100 if wcap else 0.0))
        gap = a.get("brkgap", 0) + c_cut                   # removing ITM-CC reserve adds that much headroom
        # CC Breaker on the 0–100% scale — 30 = FREEZE (pull CC-locked capital back under 30%).
        # zones (no red): <30 green = healthy · ≥30 amber = freeze zone (over-committed).
        zc = (P["green"] if brk < 25 else (P["orange"] if brk < 30 else P["red"]))
        gv = f"<div class='ck-gv' style='color:{zc}'>{brk:.1f}%</div>"
        sub = (f"<div style='font-size:9.5px;font-weight:700;color:{P['green']};margin-top:1px'>"
               f"−{_m(c_cut)} called</div>" if (if_called and c_cut > 0) else "")
        return (f"<div class='ck-bg'><div class='ck-bglabel'>{name}</div>"
                f"{ck._gauge(brk, P, 'b' + name)}{gv}"
                f"<div class='ck-gz' style='color:{zc}'>{_m(gap)} <span>gap</span></div>{sub}</div>")
    _wi, _wl = (r["ira"].get("wcap") or 0), (r["llc"].get("wcap") or 0)   # total has no wcap key → sum
    accts = [("IRA", r["ira"], _wi), ("LLC", r["llc"], _wl), ("Total", r["total"], _wi + _wl)]

    def _pill(label, val, active):
        params = {k: v for k, v in st.query_params.items() if k != "spd"}
        params["spd"] = val
        bg = f"{P['steel']}33" if active else "transparent"
        bd = f"{P['steel']}88" if active else f"{P['mut']}44"
        col = P["ink"] if active else P["mut"]
        return (f"<a href='?{urlencode(params)}' target='_self' style='text-decoration:none;"
                f"font-size:10px;font-weight:800;padding:3px 11px;border-radius:999px;"
                f"background:{bg};border:1px solid {bd};color:{col};white-space:nowrap'>{label}</a>")
    toggle = (f"<div style='display:flex;justify-content:flex-end;gap:6px;margin:-4px 0 8px'>"
              f"{_pill('Now', 'now', not if_called)}{_pill('If ITM called', 'called', if_called)}</div>")
    sub = f"0–100% · FREEZE 30{' · after ITM calls exercise' if if_called else ''}"
    return (f"<div class='ck-card ck-brkcard'>{_btag('⚙️ CC Breaker', sub, P)}{toggle}"
            f"<div class='ck-bgrow'>{''.join(one(n, a, w) for n, a, w in accts)}</div>"
            f"{_breaker_detail(df, P)}</div>")


def _money_card(r: dict, P: dict) -> str:
    """Money — Capital · All Time High · Cash Vault (30% ATH), IRA/LLC with $ and %."""
    _T = {k: (r["ira"].get(k) or 0) + (r["llc"].get(k) or 0)
          for k in ("cap", "ath", "ath0", "vault", "cih", "csp")}
    accts = [("IRA", r["ira"]), ("LLC", r["llc"]), ("Total", _T)]
    rows_def = [("All Time High", "ath"), ("Capital", "cap"), ("Cash Vault", "vault")]
    cells = ("<div class='ck-mh ck-mhl'>Money</div>"
             + "".join(f"<div class='ck-mh'>{n}</div>" for n, _ in accts))
    for lbl, key in rows_def:
        cells += f"<div class='ck-ml'>{lbl}</div>"
        for _, a in accts:
            val = _m(a.get(key) or 0)
            cap_v, ath_v = (a.get("cap") or 0), (a.get("ath") or 0)
            at_ath = abs(cap_v - ath_v) < 1                 # value has caught up to the ATH ratchet
            delta = cap_v - (a.get("ath0") or 0)            # new ground made today
            if key == "ath" and at_ath:                     # trophy + record on the ATH row
                cells += f"<div class='ck-mv ck-athrow'><span class='ck-athtrophy'>🏆</span> {val}</div>"
            elif key == "cap" and at_ath and delta > 0.5:   # today's gain sits on the Capital row
                comp = f"${delta / 1e6:.1f}M" if delta >= 1e6 else f"${delta / 1e3:.1f}K"
                cells += f"<div class='ck-mv'><span class='ck-athup'>({comp})</span> {val}</div>"
            elif key == "cap" and ath_v > 0 and cap_v < ath_v - 1:   # below ATH → show drawdown in red
                dd = ath_v - cap_v
                ddk = f"${dd / 1e6:.1f}M" if dd >= 1e6 else f"${dd / 1e3:.1f}K" if dd >= 1000 else f"${dd:.0f}"
                cells += (f"<div class='ck-mv'><span style='color:{P['red']};font-size:10px;"
                          f"font-weight:700'>↓{ddk} ({dd / ath_v * 100:.1f}%)</span> {val}</div>")
            else:
                cells += f"<div class='ck-mv'>{val}</div>"
    # Cash In Hand row — dry powder (cash ABOVE the vault) as a % of WHEEL capital, matching
    # the sheet's Cash In Hand row and the Wheel Summary, so every surface shows one number.
    cells += "<div class='ck-ml'>Cash In Hand</div>"
    for _, a in accts:
        wcap_a = (a.get("cap") or 0) - (a.get("vault") or 0)
        cih_a = a.get("cih") or 0
        cells += f"<div class='ck-mv'>{(cih_a / wcap_a * 100) if wcap_a else 0:.0f}%</div>"
    # Money-market cash (CSP collateral + cash in hand + vault) as a share of TOTAL capital.
    _cash = sum((a.get("csp") or 0) + (a.get("cih") or 0) + (a.get("vault") or 0)
                for a in (r["ira"], r["llc"]))
    _cap = sum((a.get("cap") or 0) for a in (r["ira"], r["llc"]))
    _cashp = (_cash / _cap * 100) if _cap else 0
    _ck = f"${_cash / 1e6:.1f}M" if _cash >= 1e6 else f"${_cash / 1e3:.0f}K"
    msub = f"{_cashp:.0f}% ({_ck}) @ ~{_MMF_YIELD:.1f}% yield · Vault 30%"
    return (f"<div class='ck-card ck-bcard'>{_btag('🏦 MONEY', msub, P)}"
            f"<div class='ck-mgrid'>{cells}</div></div>")


@st.cache_data(ttl=300, show_spinner=False)
def _bench_ytd() -> dict:
    """{'SPY': pct, 'QQQ': pct} YTD % from the Performance tab's row0 summary cells
    (e.g. 'SPY: +$19.82 (+2.91%)') — the SAME source the iPhone benchmark row uses
    (BoardStore head('SPY:')), so the web YOU/SPY/QQQ line ties to the phone."""
    try:
        from services import gsheet as _gs
        g = _gs.performance()
    except Exception:
        return {}
    if g is None or getattr(g, "empty", True):
        return {}
    import re as _re
    out: dict = {}
    for cell in g.iloc[0].tolist():
        s = str(cell).strip()
        for key in ("SPY", "QQQ"):
            if s.startswith(key + ":"):
                m = _re.search(r"\(([-+]?\d+(?:\.\d+)?)\s*%?\)", s)
                if m:
                    out[key] = float(m.group(1))
    return out


@st.cache_data(ttl=120, show_spinner=False)
def _recovery_live_accounts() -> dict:
    """{ACCT_UPPER: live current value} from the RecoveryPortfolio sheet tab, re-priced with LIVE
    Robinhood quotes — Σ(shares × live price) + CASH + OPTIONS per account. Mirrors the iPhone
    PortfolioCard's acctLive so the web grand total matches the phone (the phone is the source of
    truth). Falls back to the sheet's own NowPx/NowVal when a live quote is missing or RH is dormant."""
    try:
        from services import rh as _rh, gsheet as _gs
        g = _gs.recoveryportfolio()
    except Exception:
        return {}
    if g is None or getattr(g, "empty", True):
        return {}

    def _f(x):
        try:
            return float(str(x).replace("$", "").replace(",", "").strip())
        except (ValueError, TypeError):
            return 0.0

    rows, syms = [], set()
    for _, row in g.iterrows():
        acct = str(row[0]).strip().upper()
        stock = str(row[1]).strip().upper() if len(row) > 1 else ""
        if not acct or acct == "ACCOUNT":
            continue
        qty = _f(row[2]) if len(row) > 2 else 0.0
        nowpx = _f(row[4]) if len(row) > 4 else 0.0
        nowval = _f(row[5]) if len(row) > 5 else 0.0
        rows.append((acct, stock, qty, nowpx, nowval))
        if stock and stock not in ("STOCK", "CASH", "OPTIONS"):
            syms.add(stock)
    try:
        quotes = _rh.extended_quotes(sorted(syms)) or {}
    except Exception:
        quotes = {}
    out: dict = {}
    for acct, stock, qty, nowpx, nowval in rows:
        if stock in ("CASH", "OPTIONS"):          # cash + options legs carry their NowVal straight
            out[acct] = out.get(acct, 0.0) + nowval
        elif stock and stock != "STOCK":          # holdings: live price × shares, sheet NowPx fallback
            live = (quotes.get(stock) or {}).get("price") or nowpx
            out[acct] = out.get(acct, 0.0) + qty * live
    return out


def _portfolio_card(r: dict, ext: dict, P: dict) -> str:
    """💼 PORTFOLIO — web port of the iPhone Cockpit hero. Current standing ($ · from Jan-1 · YTD)
    over a BREAKDOWN (Total · Vault · Wheel · IRA · LLC · Rollover · Roth · Cash — each name + value,
    proportion bar, detail with %/ATH/drawdown) and a Retire/Wheel/Cash ALLOCATION bar. Reuses the
    sheet's computed THIS YEAR block (park-stripped, same as _ytd_card) + the Money card's vault/cash,
    so it never drifts from them. Returns '' until the THIS YEAR block has loaded."""
    ext = ext or {}
    blk = {d["label"]: dict(d) for d in (ext.get("this_year") or []) if d.get("label")}
    park = ext.get("park_llc") or 0.0
    for _lbl in ("LLC", "Wheel Total", "Grand Total"):     # strip the parked LEAP/TOD (park-neutral)
        d = blk.get(_lbl)
        if d:
            if d.get("start") is not None:
                d["start"] -= park
            if d.get("now") is not None:
                d["now"] -= park

    def now_of(lbl):
        d = blk.get(lbl)
        return (d.get("now") or 0) if d else 0

    # Account values: LIVE-priced from the RecoveryPortfolio sheet tab + RH quotes (same as the iPhone,
    # the source of truth) so the web grand total matches the phone; fall back to the sheet's THIS YEAR
    # block only when the live read is empty (RH dormant / tab not pasted yet).
    liveacct = _recovery_live_accounts()

    def _acct(key_live, lbl_blk):
        v = liveacct.get(key_live)
        return v if (v and v > 0) else now_of(lbl_blk)

    ira_now = _acct("IRA", "IRA")
    llc_now = _acct("LLC", "LLC")
    roll = _acct("ROLLOVER IRA", "Rollover")
    roth = _acct("ROTH IRA", "Roth")
    individual = liveacct.get("INDIVIDUAL-TOD") or 0
    grand_now = ira_now + llc_now + roll + roth + individual
    if grand_now <= 0:                       # live read empty → fall back to the sheet's Grand Total
        grand_now = now_of("Grand Total")
    if grand_now <= 0:
        return ""
    grand_start = (blk.get("Grand Total") or {}).get("start") or ext.get("ytd_start_total") or 0
    grand_gain = grand_now - grand_start
    ytd_pct = (grand_gain / grand_start * 100) if grand_start else 0
    # Grand-portfolio ATH: the "Grand ATH" config cell if present, else the same $2,286,000 seed the
    # iPhone BoardStore uses — so the Total row shows ATH + drawdown identically on both surfaces.
    grand_ath = ext.get("grand_ath") or 2_286_000
    dd_pct = ((grand_now - grand_ath) / grand_ath * 100) if grand_ath else None

    vault = (r["ira"].get("vault") or 0) + (r["llc"].get("vault") or 0)
    wheel = (r["ira"].get("wcap") or 0) + (r["llc"].get("wcap") or 0)      # wheel trading capital
    dep = (r["ira"].get("dep") or 0) + (r["llc"].get("dep") or 0)
    cc = (r["ira"].get("cc") or 0) + (r["llc"].get("cc") or 0)
    csp = (r["ira"].get("csp") or 0) + (r["llc"].get("csp") or 0)
    cash = (r["ira"].get("cih") or 0) + (r["llc"].get("cih") or 0)
    ira_ath, llc_ath = r["ira"].get("ath") or 0, r["llc"].get("ath") or 0
    ath_tot = ira_ath + llc_ath

    def pct(v):
        return round(v / grand_now * 100) if grand_now else 0

    def fr(v):
        return min(v / grand_now, 1) if grand_now else 0

    def row(name, ncol, val, barcol, detail, ytd=None, ytd_gain=None):
        # Per-account YTD hugs the RIGHT of the detail line, under the $ value — parity with the
        # iPhone PortfolioCard. Shows "+$gain · +x.x% YTD"; green/red, nil when the account has no
        # YTD-Start config cell. (% Dec 22; $ gain Dec 29)
        ytd_html = ""
        if ytd is not None:
            yc = P["green"] if ytd >= 0 else red
            gain_part = (f"{'+' if ytd_gain >= 0 else ''}{_m(ytd_gain)} · "
                         if ytd_gain is not None else "")
            ytd_html = (f"<span style='color:{yc};font-weight:700;font-size:10.5px;"
                        f"font-variant-numeric:tabular-nums;white-space:nowrap;margin-left:8px'>"
                        f"{gain_part}{'+' if ytd >= 0 else ''}{ytd:.1f}% YTD</span>")
        return (f"<div style='margin-bottom:10px'>"
                f"<div style='display:flex;justify-content:space-between;align-items:baseline;gap:8px'>"
                f"<span style='color:{ncol};font-weight:600;font-size:13px;white-space:nowrap'>{name}</span>"
                f"<span style='color:{P['ink']};font-weight:600;font-size:13px;"
                f"font-variant-numeric:tabular-nums'>{_m(val)}</span></div>"
                f"<div style='height:7px;background:{P['track']};border-radius:4px;margin:4px 0 3px;"
                f"overflow:hidden'><div style='height:100%;width:{fr(val)*100:.1f}%;background:{barcol};"
                f"border-radius:4px'></div></div>"
                f"<div style='display:flex;justify-content:space-between;align-items:baseline;gap:8px'>"
                f"<span style='font-size:10px;color:{P['mut']};white-space:nowrap;overflow:hidden;"
                f"text-overflow:ellipsis'>{detail}</span>{ytd_html}</div></div>")

    red = P["red"]
    tot_detail = (f"👑 ATH {_m(grand_ath)} · <span style='color:{red}'>{dd_pct:.1f}% from peak</span>"
                  if dd_pct is not None else "whole portfolio")
    vp = round(vault / ath_tot * 100) if ath_tot else 0
    dep_p = round(dep / wheel * 100) if wheel else 0
    cc_p = round(cc / wheel * 100) if wheel else 0
    csp_p = round(csp / wheel * 100) if wheel else 0
    cash_p = round(cash / wheel * 100) if wheel else 0

    def acct_detail(v, ath):
        if ath > 0:
            dd = (v - ath) / ath * 100
            return f"{pct(v)}% · 👑 ATH {_m(ath)} · <span style='color:{red}'>{dd:.1f}%</span>"
        return f"{pct(v)}%"

    # Per-account YTD % = (live value − that account's Jan-1 config base) ÷ base — same source cells
    # (YTD Start IRA/LLC/Rollover/Roth) the iPhone uses. nil when no base cell → no YTD shown.
    def acct_ytd(now, start):
        return ((now - start) / start * 100) if (start and start > 0 and now > 0) else None

    def acct_gain(now, start):
        return (now - start) if (start and start > 0 and now > 0) else None

    s_ira, s_llc = ext.get("ytd_ira") or 0, ext.get("ytd_llc") or 0
    s_roll, s_roth = ext.get("ytd_rollover") or 0, ext.get("ytd_roth") or 0
    ytd_ira = acct_ytd(ira_now, s_ira)
    ytd_llc = acct_ytd(llc_now, s_llc)
    ytd_roll = acct_ytd(roll, s_roll)
    ytd_roth = acct_ytd(roth, s_roth)
    g_ira, g_llc = acct_gain(ira_now, s_ira), acct_gain(llc_now, s_llc)
    g_roll, g_roth = acct_gain(roll, s_roll), acct_gain(roth, s_roth)

    sky, slate = P.get("blue"), P.get("steel", P["mut"])
    rows = [
        row("Total", P["ink"], grand_now, P.get("steel", P["mut"]), tot_detail),
        row("🏦 Vault", P["gold"], vault, P["gold"], f"{vp}% of ATH · reserve"),
        row("🛞 Wheel", P["orange"], wheel, P["orange"],
            f"{dep_p}% deployed · CC {cc_p}% / CSP {csp_p}% / Cash {cash_p}%"),
        row("IRA", P["blue"], ira_now, P["blue"], acct_detail(ira_now, ira_ath), ytd_ira, g_ira),
        row("LLC", P["purple"], llc_now, P["purple"], acct_detail(llc_now, llc_ath), ytd_llc, g_llc),
    ]
    if roll > 0:
        rows.append(row("Rollover", sky, roll, sky, f"{pct(roll)}% · retirement", ytd_roll, g_roll))
    if roth > 0:
        rows.append(row("Roth", slate, roth, slate, f"{pct(roth)}% · retirement", ytd_roth, g_roth))
    if individual > 0:
        rows.append(row("Individual", P.get("teal", P["green"]), individual,
                        P.get("teal", P["green"]), f"{pct(individual)}% · taxable"))
    rows.append(row("Cash", P["green"], cash, P["green"], f"{pct(cash)}% · dry powder"))

    # ── allocation bar: Retire · Wheel · Cash ──
    segs = [("Retire", roll + roth, P["blue"]), ("Wheel", wheel, P.get("steel", P["mut"])),
            ("Cash", vault, P["green"])]
    tot3 = sum(sv for _, sv, _ in segs) or 1
    seg_html = "".join(
        f"<div style='flex:{sv/tot3:.4f};background:{col};display:flex;align-items:center;"
        f"justify-content:center;color:#fff;font-size:12px;font-weight:700;padding:5px 2px;"
        f"white-space:nowrap;overflow:hidden'>{nm} {round(sv/tot3*100)}%</div>"
        for nm, sv, col in segs)

    gcol = P["green"] if grand_gain >= 0 else red
    head = (f"<div style='display:flex;justify-content:space-between;align-items:flex-start;gap:10px'>"
            f"<div><div style='font-size:24px;font-weight:800;color:{P['ink']};"
            f"font-variant-numeric:tabular-nums'>{_m(grand_now)}</div>"
            f"<div style='font-size:10.5px;color:{P['mut']}'>from {_m(grand_start)} · Jan 1</div></div>"
            f"<div style='text-align:right'><div style='font-size:16px;font-weight:800;color:{gcol}'>"
            f"{'+' if ytd_pct >= 0 else ''}{ytd_pct:.2f}%</div>"
            f"<div style='font-size:10.5px;font-weight:700;color:{gcol}'>"
            f"{'+' if grand_gain >= 0 else ''}{_m(grand_gain)} YTD</div></div></div>")

    # ── benchmark row: YOU vs SPY vs QQQ + lead over SPY (parity with the iPhone card) ──
    bench = _bench_ytd()
    bench_html = ""
    if bench.get("SPY") is not None and bench.get("QQQ") is not None:
        sp, qq = bench["SPY"], bench["QQQ"]
        lead = ytd_pct - sp

        lcol = P["green"] if lead >= 0 else red
        grn = P["green"]
        tilebg = P.get("raised", P.get("panel", P["track"]))

        def _bcard(lbl, valcol, accent, vtext):           # one compact benchmark tile
            return (f"<div style='flex:1;background:{tilebg};border:1px solid {accent};"
                    f"border-radius:9px;padding:7px 8px;text-align:center'>"
                    f"<div style='font-size:9px;font-weight:700;letter-spacing:.06em;color:{P['mut']};"
                    f"text-transform:uppercase'>{lbl}</div>"
                    f"<div style='font-size:16px;font-weight:800;color:{valcol};margin-top:2px;"
                    f"font-variant-numeric:tabular-nums'>{vtext}</div></div>")

        # "You" is dropped — the big YTD % on the first line already is You; its tile now shows vs SPY.
        lead_txt = f"{'▲' if lead >= 0 else '▼'} {abs(lead):.1f}%"
        sp_txt = f"{'+' if sp >= 0 else '-'}{abs(sp):.1f}%"
        qq_txt = f"{'+' if qq >= 0 else '-'}{abs(qq):.1f}%"
        bench_html = (
            f"<div style='margin-top:11px;padding-top:11px;border-top:1px solid {P['line']}'>"
            f"<div style='font-size:10px;font-weight:700;letter-spacing:.05em;color:{P['mut']};"
            f"text-transform:uppercase;margin-bottom:8px'>YTD vs benchmarks</div>"
            f"<div style='display:flex;gap:8px'>"
            f"{_bcard('vs SPY', lcol, grn if lead >= 0 else red, lead_txt)}"
            f"{_bcard('SPY', P['ink'] if sp >= 0 else red, P['line'], sp_txt)}"
            f"{_bcard('QQQ', P['ink'] if qq >= 0 else red, P['line'], qq_txt)}"
            f"</div></div>")

    sub = f"current standing · from Jan-1 · breakdown by Vault / Wheel / account"
    return (f"<div class='ck-card ck-bcard'>{_btag('💼 PORTFOLIO', sub, P)}"
            f"<div style='padding:4px 2px 2px'>{head}{bench_html}</div>"
            f"<div style='border-top:1px solid {P['line']};margin:10px 0 10px'></div>"
            f"<div style='font-size:10px;font-weight:700;letter-spacing:.05em;color:{P['mut']};"
            f"text-transform:uppercase;margin-bottom:8px'>Breakdown</div>"
            f"{''.join(rows)}"
            f"<div style='border-top:1px solid {P['line']};margin:4px 0 10px'></div>"
            f"<div style='font-size:10px;font-weight:700;letter-spacing:.05em;color:{P['mut']};"
            f"text-transform:uppercase;margin-bottom:8px'>Allocation</div>"
            f"<div style='display:flex;border-radius:7px;overflow:hidden;height:28px'>{seg_html}</div></div>")


def _perf_ytd(mdf, year: int) -> dict:
    """Per-account (Jan start, latest-month end) for `year` from the Performance tab — the
    SAME point-to-point basis as the Performance grid's Total column, so the THIS YEAR card
    and the Performance card always agree. Returns {'ira': (start, end), 'llc': (start, end)}."""
    if mdf is None or getattr(mdf, "empty", True):
        return {}
    recs = {rr["date"].month: rr for rr in mdf.to_dict("records") if rr["date"].year == year}
    if 1 not in recs:
        return {}
    lm = max(recs)
    out = {}
    for acct, endk, startk in (("ira", "IRA", "ira_start"), ("llc", "LLC", "llc_start")):
        s, e = recs[1].get(startk), recs[lm].get(endk)
        if s and e:
            out[acct] = (float(s), float(e))
    return out


def _ytd_card(r: dict, ext: dict, P: dict, perf: dict | None = None) -> str:
    """📅 THIS YEAR — mirrors the sheet's COMPUTED S9:W15 block verbatim (the single source of
    truth). The MonitorBoard script computes Start/Now/Gain for IRA, LLC, Wheel Total, Rollover,
    Roth, Retirement Total and Grand Total; the web only lays them out, so it can never drift
    from the sheet or mobile. A row lights up once it has a Now value; Gain/% show only when a
    Start (Jan anchor) is set in the Z/AA config. `r`/`perf` are unused now (kept for the
    caller's signature)."""
    ext = ext or {}
    tag = _btag("📅 THIS YEAR", "live Now (matches Portfolio) · Wheel + Retirement + Taxable vs Jan-1", P)
    # Pure mirror of the sheet's COMPUTED S9:W15 block — Start / Now / Gain exactly as the sheet
    # has them (Jigar Nov 5: "it is not a simple match?"). NO override: do NOT swap Now for live
    # TradeLog capital and do NOT add the LEAP park to Start/Now — that drift is what made the
    # Grand Total Start read $1,928,087 instead of the sheet's $1,912,087. `r`/`perf` unused.
    # dict(d) copies each row so the strip below never mutates the @st.cache_data ext payload
    blk = {d["label"]: dict(d) for d in (ext.get("this_year") or []) if d.get("label")}
    # Jigar Nov 9: THIS YEAR = simple addition of the 4 accounts. The sheet folds the parked LEAP/TOD
    # ($23K) into the LLC start AND now, so the Grand Total reads $1,935,087; strip it from both sides
    # of LLC/Wheel/Grand (gain is park-neutral, unchanged) to show the true 4-account base $1,912,087.
    _park = ext.get("park_llc") or 0.0
    for _lbl in ("LLC", "Wheel Total", "Grand Total"):
        _d = blk.get(_lbl)
        if _d:
            if _d.get("start") is not None:
                _d["start"] = _d["start"] - _park
            if _d.get("now") is not None:
                _d["now"] = _d["now"] - _park
    # LIVE Now overlay (Dec 24 2026, rev Dec 24) — use the SAME source as the PORTFOLIO card
    # (_recovery_live_accounts: RecoveryPortfolio holdings re-priced with live RH quotes + cash +
    # options) and INCLUDE the Individual-TOD account in the Grand Total, so THIS YEAR and PORTFOLIO
    # always show the identical standing (Jigar Dec 24: "PORTFOLIO is correct" — match it). Start
    # stays the sheet's Jan anchor ($1,912,087, 4-account base); Individual adds to Now only (his
    # "Individual acct = full-year YTD total" rule). Falls back to the CSV NowVal sum, then the
    # sheet's own block, if the live read is empty (RH dormant / tab not pasted).
    _liveacct = _recovery_live_accounts()
    if not _liveacct:
        try:
            from services import gsheet as _gs
            _liveacct = {k: v for k, v in (_gs.recovery_account_now() or {}).items() if v}
        except Exception:
            _liveacct = {}
    _amap = (("IRA", "IRA"), ("LLC", "LLC"), ("Rollover", "ROLLOVER IRA"), ("Roth", "ROTH IRA"))
    _live = {lab: _liveacct[key] for lab, key in _amap if _liveacct.get(key)}
    _indiv = _liveacct.get("INDIVIDUAL-TOD") or 0.0
    if _live:
        for _lab, _nowv in _live.items():
            _d = blk.get(_lab)
            if _d:
                _d["now"] = _nowv
                _d["gain"] = (_nowv - _d["start"]) if _d.get("start") is not None else _d.get("gain")

        def _livesum(members):
            return sum((blk[m].get("now") or 0) for m in members if m in blk)

        for _sub, _mem in (("Wheel Total", ["IRA", "LLC"]), ("Retirement Total", ["Rollover", "Roth"])):
            _d = blk.get(_sub)
            if _d and any(m in _live for m in _mem):
                _d["now"] = _livesum(_mem)
                if _d.get("start") is not None:
                    _d["gain"] = _d["now"] - _d["start"]
        if _indiv > 0:         # own row + folded into Grand Total, exactly like the PORTFOLIO card
            blk["Individual"] = {"label": "Individual", "start": None, "now": _indiv, "gain": None}
        _g = blk.get("Grand Total")
        if _g and any(m in _live for m in ("IRA", "LLC", "Rollover", "Roth")):
            _g["now"] = _livesum(["IRA", "LLC", "Rollover", "Roth"]) + (_indiv if _indiv > 0 else 0.0)
            if _g.get("start") is not None:
                _g["gain"] = _g["now"] - _g["start"]
    group_defs = [("Wheel", ["IRA", "LLC"], "Wheel Total"),
                  ("Retirement", ["Rollover", "Roth"], "Retirement Total")]
    if "Individual" in blk and (blk["Individual"].get("now") or 0) > 0:
        group_defs.append(("Taxable", ["Individual"], None))   # no subtotal — folds into Grand Total
    mono = 'font-family:"IBM Plex Mono",ui-monospace,monospace;'   # DOUBLE quotes inside style=''
    accents = {"Wheel": P["blue"], "Retirement": P["purple"], "Taxable": P.get("teal", P["green"])}
    # Grid columns live in a scoped stylesheet so a media query can stack the two groups and
    # shrink the row on phones (inline styles can't carry media queries). .ytg = the two groups,
    # .ytr = one row (label · Start · Now · YTD Gain).
    css = ("<style>.ytg{display:grid;grid-template-columns:1fr 1fr;gap:16px}"
           ".ytr{display:grid;grid-template-columns:1fr 86px 92px 128px}"
           "@media(max-width:760px){.ytg{grid-template-columns:1fr;gap:4px}"
           ".ytr{grid-template-columns:minmax(34px,1fr) auto auto auto;gap:6px}"
           ".ytr>div{font-size:10.5px !important}.ytr>div>span{font-size:9px !important}}</style>")

    def row(label, d, accent, kind=""):          # kind: "" (account) | "sub" (group total)
        start = d.get("start")
        now = d.get("now") or 0
        gain = d.get("gain")
        if gain is None and start is not None:
            gain = now - start
        has_gain = start is not None and start > 0 and gain is not None
        pc = (gain / start * 100) if has_gain else 0.0
        col = (P["green"] if gain >= 0 else P["red"]) if has_gain else P["mut"]
        bg = f"background:{accent}22;" if kind == "sub" else ""     # tinted subtotal row
        lw = "800" if kind == "sub" else "600"
        start_html = _m(start) if start is not None else "—"
        gain_html = (f"{_m(gain)} <span style='font-size:10px;color:{P['mut']}'>({pc:+.1f}%)</span>"
                     if has_gain else "—")
        return (f"<div class='ytr' style='align-items:center;gap:10px;"
                f"border-left:3px solid {accent};{bg}padding:3px 11px;border-radius:6px;margin-bottom:3px'>"
                f"<div style='font-weight:{lw};color:{P['ink']};font-size:13px'>{label}</div>"
                f"<div style='{mono}text-align:right;color:{P['mut']};font-size:12px'>{start_html}</div>"
                f"<div style='{mono}text-align:right;color:{P['ink']};font-size:12px'>{_m(now)}</div>"
                f"<div style='{mono}text-align:right;color:{col};font-weight:700;font-size:13px'>{gain_html}</div></div>")

    hd = f"font-size:9px;text-transform:uppercase;letter-spacing:.05em;color:{P['mut']};font-weight:700;"
    header = (f"<div class='ytr' style='gap:10px;padding:0 11px 2px'>"
              f"<div style='{hd}'>Account</div><div style='{hd}text-align:right'>Start</div>"
              f"<div style='{hd}text-align:right'>Now</div>"
              f"<div style='{hd}text-align:right'>YTD Gain</div></div>")

    cols_html = []
    for gname, members, subtot in group_defs:
        grp = [(n, blk[n]) for n in members if n in blk and blk[n].get("now") is not None]
        if not grp:
            continue
        acc = accents.get(gname, P["blue"])
        body = ("" if subtot is None else header) + "".join(row(n, d, acc) for n, d in grp)
        if subtot and subtot in blk:
            body += row(f"{gname} Total", blk[subtot], acc, kind="sub")
        cols_html.append(f"<div>{body}</div>")
    if not cols_html:
        return (f"<div class='ck-card ck-bcard'>{tag}<div class='ck-sub' style='margin-top:6px'>"
                f"Run <b>Build Monitor Board</b>, then fill the <b>YTD Start</b> values in the sheet's "
                f"Z/AA config to light this up.</div></div>")
    # Grand Total — taken straight from the sheet's computed row (never re-summed here).
    g = blk.get("Grand Total", {})
    tstart = g.get("start") or 0
    tcur = g.get("now") or 0
    tgain = g.get("gain")
    if tgain is None:
        tgain = tcur - tstart
    tpct = (tgain / tstart * 100) if tstart else 0.0
    gc = P["green"] if tgain >= 0 else P["red"]
    head = (f"<div style='display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;margin:2px 0 6px'>"
            f"<span style='font-size:24px;font-weight:800;color:{gc}'>{_m(tgain)}</span>"
            f"<span style='font-size:15px;font-weight:700;color:{gc}'>{tpct:+.1f}%</span>"
            f"<span style='font-size:12px;color:{P['mut']}'>· {_m(tstart)} → {_m(tcur)}</span></div>")
    cols = f"<div class='ytg'>{''.join(cols_html)}</div>"
    ggain = "#4ade80" if tgain >= 0 else "#f87171"     # bright on the dark bar
    grand = (f"<div class='ytr' style='align-items:center;gap:10px;background:#141b2b;"
             f"padding:6px 11px;border-radius:7px;margin-top:5px'>"
             f"<div style='font-weight:800;color:#fff;font-size:13px'>Grand Total</div>"
             f"<div style='{mono}text-align:right;color:#cbd5e1;font-size:12px'>{_m(tstart)}</div>"
             f"<div style='{mono}text-align:right;color:#fff;font-size:12px'>{_m(tcur)}</div>"
             f"<div style='{mono}text-align:right;color:{ggain};font-weight:800;font-size:14px'>"
             f"{_m(tgain)} <span style='font-size:10px;color:#94a3b8'>({tpct:+.1f}%)</span></div></div>")
    return f"{css}<div class='ck-card ck-bcard'>{tag}{head}{cols}{grand}</div>"


def _premium_pivot_html(c: dict, roll, open_set) -> str:
    """Close-Date premium drill-down in the clean cockpit style: one indented label column
    (Year → Month → Week → Account → Stock) with `+`/`−` toggles, then Profit Loss · Cash
    Reserve · ROC. Theme-aware (uses the cockpit palette `c`), minimal row separators."""
    levels = ["Year", "Month", "Week", "Account", "Stock"]
    pos, neg, text, mut = c["pos"], c["neg"], c["text"], c["muted"]

    def vals(pl, cash):
        r = (pl / cash * 100) if cash else None
        plc = neg if pl < 0 else text
        rcl = neg if (r is not None and r < 0) else mut
        rtx = f"{r:.2f}%" if r is not None else "—"
        return (f"<span class='pv-v pv-pl' style='color:{plc}'>{pl:,.0f}</span>"
                f"<span class='pv-v pv-cash'>{cash:,.0f}</span>"
                f"<span class='pv-v pv-roc' style='color:{rcl}'>{rtx}</span>")

    def node(df, lv, depth):
        key = lv[0]
        leaf = len(lv) == 1
        if key == "Year":
            order = sorted(df[key].unique(), reverse=True)
        elif key == "Month":
            order = df.drop_duplicates("Month").sort_values("_m", ascending=False)["Month"].tolist()
        elif key == "Week":
            order = sorted(df["Week"].unique())
        else:                                           # Account, Stock → alphabetical
            order = sorted(df[key].astype(str).unique())
        out = ""
        for val in order:
            g = df[df[key] == val]
            pl, cash = g["P/L"].sum(), g["Cash Reserve"].sum()
            pad = depth * 22
            if leaf:
                out += (f"<div class='pv-row pv-leaf'><span class='pv-lbl' style='padding-left:{pad + 22}px'>"
                        f"{val}</span>{vals(pl, cash)}</div>")
            else:
                op = "open" if val in open_set else ""
                out += (f"<details {op}><summary class='pv-row' style='--lv:{depth}'>"
                        f"<span class='pv-lbl' style='padding-left:{pad}px'>"
                        f"<span class='pv-mk'></span>{val}</span>{vals(pl, cash)}</summary>"
                        f"{node(g, lv[1:], depth + 1)}</details>")
        return out

    hd = (f"<div class='pv-row pv-hd'><span class='pv-lbl'>Year · Month · Week · Account · Stock</span>"
          f"<span class='pv-v'>Profit Loss</span><span class='pv-v'>Cash Reserve</span>"
          f"<span class='pv-v'>ROC</span></div>")
    css = f"""<style>
.pvt{{font-variant-numeric:tabular-nums;border:1px solid {c['border']};border-radius:12px;
  overflow:hidden;background:{c['panel']}}}
.pvt .pv-row{{display:grid;grid-template-columns:1fr 120px 136px 78px;align-items:center;
  padding:8px 12px;border-top:1px solid {c['border_soft']};font-size:13.5px}}
.pvt .pv-hd{{border-top:0;background:{c['raised']};font-size:10px;letter-spacing:.05em;
  text-transform:uppercase;color:{mut};font-weight:800}}
.pvt .pv-hd .pv-lbl,.pvt .pv-hd .pv-v{{color:{mut};font-weight:800}}
.pvt .pv-lbl{{white-space:nowrap;font-weight:700;color:{text}}}
.pvt .pv-leaf .pv-lbl{{font-weight:500;color:{c['mid']}}}
.pvt .pv-v{{text-align:right;font-weight:700}}
.pvt .pv-cash{{color:{mut};font-weight:600}}
.pvt details{{border:0;margin:0}}
.pvt summary{{list-style:none;outline:none;cursor:pointer}}
.pvt summary::-webkit-details-marker{{display:none}}
.pvt summary.pv-row:hover{{background:{c['nav_hover']}}}
.pvt .pv-mk{{display:inline-block;width:16px;color:{mut};font-weight:700;font-size:14px}}
.pvt .pv-mk::before{{content:"+"}}
.pvt details[open]>summary .pv-mk::before{{content:"−"}}
</style>"""
    body = node(roll, levels, 0)
    return f"{css}<div class='pvt'>{hd}{body}</div>"


def _premium_collection_card(c: dict, tdf, mo_target: float = 0.0) -> str:
    """📅 PREMIUM COLLECTION — IRA / LLC / TOT premium split per month, BOOKED (open date) next to
    REALIZED (close date), with a bold year-subtotal row at each year boundary and a grand total.
    Mirrors the iPhone PremiumCollectionCard dual view (same Profit Loss column; drops CASH/VAULT
    and bought-LEAP debits via pl_rollup). When `mo_target` > 0, adds a this-month goal hero
    (Collected / Target / Shortfall + % of goal) and a GOAL % column (open-date TOT vs target,
    green ≥100 · gold ≥75 · orange below) — same source as the GOALS card. '' when empty."""
    try:
        ro = engine.pl_rollup(tdf, "Open Date")
        rc = engine.pl_rollup(tdf, "Close Date")
    except Exception:
        return ""

    def split_idx(roll):
        m = {}
        if roll is not None and not roll.empty:
            d = roll.copy()
            d["_a"] = d["Account"].astype(str).str.upper().str.strip()
            for (y, mo), g in d.groupby(["Year", "Month"]):
                m[(int(y), str(mo))] = dict(
                    ira=float(g[g["_a"] == "IRA"]["P/L"].sum()),
                    llc=float(g[g["_a"] == "LLC"]["P/L"].sum()),
                    tot=float(g["P/L"].sum()), n=int(len(g)))
        return m
    O, C = split_idx(ro), split_idx(rc)
    if not O and not C:
        return ""
    mnum = {mm: i for i, mm in enumerate(_MONTHS, 1)}
    keys = sorted(set(O) | set(C), key=lambda k: (k[0], mnum.get(k[1], 0)), reverse=True)

    pos, neg, mut = c["pos"], c["neg"], c["muted"]
    GOLD, ORANGE = "#C9972B", "#D97A2B"            # goal-pace colors (read on both themes)
    _has_goal = mo_target and mo_target > 0

    def num(v, strong=False):
        col = pos if v >= 0 else neg
        w = ";font-weight:800" if strong else ""
        return f"<td class='pc-n' style='color:{col}{w}'>{v:,.0f}</td>"

    def triple(e, strong=False):
        if e is None:
            return (f"<td class='pc-n' style='color:{mut}'>—</td>" * 3)
        return num(e["ira"], strong) + num(e["llc"], strong) + num(e["tot"], strong)

    def goal_cell(e):
        # GOAL % on the BOOKED (open-date) TOT vs the monthly target — matches iPhone default basis.
        if not _has_goal:
            return ""
        if e is None:
            return f"<td class='pc-n' style='color:{mut};border-left:1px solid {c['border_soft']}'>—</td>"
        pct = e["tot"] / mo_target * 100
        col = pos if pct >= 100 else (GOLD if pct >= 75 else ORANGE)
        return (f"<td class='pc-n' style='color:{col};font-weight:800;"
                f"border-left:1px solid {c['border_soft']}'>{pct:.0f}%</td>")

    def ysum(src, year):
        s = dict(ira=0.0, llc=0.0, tot=0.0)
        for k, e in src.items():
            if k[0] == year:
                for f_ in ("ira", "llc", "tot"):
                    s[f_] += e[f_]
        return s

    rows_html = []
    gO = dict(ira=0.0, llc=0.0, tot=0.0); gC = dict(ira=0.0, llc=0.0, tot=0.0)
    for i, k in enumerate(keys):
        o, cc_ = O.get(k), C.get(k)
        for e, g in ((o, gO), (cc_, gC)):
            if e:
                for f_ in ("ira", "llc", "tot"):
                    g[f_] += e[f_]
        rows_html.append(f"<tr><td class='pc-m'>{k[1]} {k[0]}</td>{triple(o)}{triple(cc_)}{goal_cell(o)}</tr>")
        if i == len(keys) - 1 or keys[i + 1][0] != k[0]:                 # year boundary
            yo, yc = ysum(O, k[0]), ysum(C, k[0])
            rows_html.append(f"<tr class='pc-yr'><td class='pc-m'>{k[0]}</td>"
                             f"{triple(yo, True)}{triple(yc, True)}{goal_cell(None)}</tr>")

    total = (f"<tr class='pc-tot'><td class='pc-m'>Total</td>"
             f"{triple(gO, True)}{triple(gC, True)}{goal_cell(None)}</tr>")

    th = (f"position:sticky;top:0;z-index:2;background:{c['raised']};color:{mut};"
          f"font-size:10px;letter-spacing:.04em;text-transform:uppercase;font-weight:800;"
          f"padding:7px 10px;border-bottom:2px solid {c['border']};")
    sub = (f"background:{c['raised']};color:{mut};font-size:9px;letter-spacing:.03em;"
           f"font-weight:800;padding:4px 10px;border-bottom:2px solid {c['border']};text-align:right")
    _goal_th = (f"<th style='{th}text-align:right;border-left:1px solid {c['border']}' rowspan='2'>Goal</th>"
                if _has_goal else "")
    grp_row = (f"<tr><th style='{th}text-align:left' rowspan='2'>Month</th>"
               f"<th style='{th}text-align:right;border-left:1px solid {c['border']}' colspan='3'>Booked · open date</th>"
               f"<th style='{th}text-align:right;border-left:1px solid {c['border']}' colspan='3'>Realized · close date</th>{_goal_th}</tr>")
    sub_row = (f"<tr>"
               f"<th style='{sub};border-left:1px solid {c['border']}'>IRA</th><th style='{sub}'>LLC</th><th style='{sub}'>TOT</th>"
               f"<th style='{sub};border-left:1px solid {c['border']}'>IRA</th><th style='{sub}'>LLC</th><th style='{sub}'>TOT</th></tr>")
    css = f"""<style>
.pc-tbl{{font-variant-numeric:tabular-nums;border:1px solid {c['border']};border-radius:12px;
  overflow:hidden;min-width:560px;border-collapse:collapse;background:{c['panel']}}}
.pc-tbl td{{padding:7px 10px;border-bottom:1px solid {c['border_soft']};font-size:12.5px}}
.pc-m{{font-weight:700;color:{c['text']};white-space:nowrap;position:sticky;left:0;background:{c['panel']};z-index:1}}
.pc-n{{text-align:right;font-weight:700;font-variant-numeric:tabular-nums}}
.pc-n:nth-child(2),.pc-n:nth-child(5){{border-left:1px solid {c['border_soft']}}}
.pc-tbl .pc-yr td{{background:{c['raised']};font-weight:800}}
.pc-tbl .pc-yr .pc-m{{color:{c['text']};background:{c['raised']}}}
.pc-tbl .pc-tot td{{border-top:2px solid {c['border']};border-bottom:0;background:{c['raised']};font-weight:800}}
.pc-tbl .pc-tot .pc-m{{color:{c['text']};background:{c['raised']}}}
</style>"""
    head = (f"<div style='display:flex;align-items:baseline;gap:10px;margin:14px 0 10px;flex-wrap:wrap'>"
            f"<span style='font-size:13px;font-weight:800;letter-spacing:.4px;text-transform:uppercase;"
            f"color:{c['text']}'>📅 Premium Collection</span>"
            f"<span style='font-size:11px;color:{c['muted']}'>IRA · LLC · TOT per month — booked (open date) vs realized (close date)</span></div>")
    # this-month goal hero (Collected / Target / Shortfall + % of goal) — matches the iPhone card
    hero = ""
    if _has_goal:
        today = _dt.date.today()
        cur_key = (today.year, _MONTHS[today.month - 1])
        coll = float((O.get(cur_key) or {}).get("tot", 0.0))
        pct = coll / mo_target * 100
        short = mo_target - coll
        fill = pos if pct >= 100 else (GOLD if pct >= 75 else ORANGE)
        bar = max(0.0, min(100.0, pct))

        def _hs(label, val, col):
            return (f"<div style='flex:1'><div style='font-size:9px;font-weight:800;letter-spacing:.3px;"
                    f"color:{mut}'>{label}</div>"
                    f"<div style='font-size:18px;font-weight:800;color:{col}'>{val}</div></div>")

        coll_str = ("$" + format(coll, ",.0f")) if coll >= 0 else ("-$" + format(abs(coll), ",.0f"))
        short_lbl = "SHORTFALL" if short > 0 else "OVER"
        short_val = ("$" if short > 0 else "+$") + format(abs(short), ",.0f")
        hero = (f"<div style='border:1px solid {c['border']};border-radius:12px;background:{c['raised']};"
                f"padding:14px 16px;margin:4px 0 2px'>"
                f"<div style='display:flex;justify-content:space-between;align-items:baseline'>"
                f"<span style='font-size:13px;font-weight:800;letter-spacing:.3px;color:{c['text']}'>"
                f"{today.strftime('%B %Y').upper()}</span>"
                f"<span style='font-size:13px;font-weight:800;color:{fill}'>{pct:.0f}% of goal</span></div>"
                f"<div style='display:flex;gap:18px;margin:10px 0 9px'>"
                f"{_hs('COLLECTED', coll_str, pos if coll >= 0 else neg)}"
                f"{_hs('TARGET', '$' + format(mo_target, ',.0f'), c['text'])}"
                f"{_hs(short_lbl, short_val, neg if short > 0 else pos)}</div>"
                f"<div style='height:7px;border-radius:4px;background:{c['border_soft']};overflow:hidden'>"
                f"<div style='height:100%;width:{bar:.0f}%;background:{fill};border-radius:4px'></div></div></div>")

    table = (f"{css}<div style='max-height:560px;overflow:auto;border-radius:12px'>"
             f"<table class='pc-tbl'><thead>{grp_row}{sub_row}</thead>"
             f"<tbody>{''.join(rows_html)}{total}</tbody></table></div>")
    return head + hero + table


def _ccotm(df) -> dict:
    """Per-account $ of covered calls that are OUT of the money (open CALL, strike > current)."""
    od = engine._openrows(df)
    if od.empty or "Opt Typ" not in od:
        return {}
    d = od[od["Opt Typ"].astype(str).str.upper() == "CALL"].copy()
    if d.empty or "Current Price" not in d or "Strike Price" not in d or "Cash Reserve" not in d:
        return {}
    cp = d["Current Price"].map(engine._money)
    k = d["Strike Price"].map(engine._money)
    d = d[(cp > 0) & (k > cp)]
    if d.empty:
        return {}
    res = (d.assign(_r=d["Cash Reserve"].map(engine._money))
           .groupby(d["Account"].astype(str).str.upper())["_r"].sum())
    return res.to_dict()


def _summary_grid(r: dict, P: dict) -> str:
    """One consolidated table — IRA/LLC/Total rows; the 3 decision metrics (Ready · %CSP ITM ·
    CC Breaker) sit in the centre, capital/deploy on the left, positions on the right."""
    accts = [("IRA", r["ira"]), ("LLC", r["llc"]), ("Total", _total_acct(r["ira"], r["llc"]))]
    # (label, kind, key, base, is_key)  kind: dollar | ready (green $). All show $ + %.
    cols = [("Capital", "dollar", "wcap", "cap", False),
            ("Cash in Hand", "dollar", "cih", "wcap", True),   # dry powder after vault — sits right after Capital (Dec 20)
            ("VIX Target", "dollar", "vtgt", "wcap", False),
            ("Deployed", "dollar", "dep", "wcap", False),
            ("Ready to Deploy", "ready", "rtd", "wcap", True),
            ("CSP ITM", "dollar", "itm", "wcap", True),
            ("CSP", "dollar", "csp", "wcap", False),
            ("CC", "dollar", "cc", "wcap", False),
            ("LEAP", "dollar", "leap", "wcap", False)]
    head = "<div class='ck-fh ck-fhl'>Account</div>"
    head += "".join(f"<div class='ck-fh{' ck-khf' if isk else ''}'>{lbl}</div>"
                    for lbl, k, key, base, isk in cols)
    cells = head
    for name, a in accts:
        cells += f"<div class='ck-fa'>{name}</div>"
        for lbl, k, key, base, isk in cols:
            amt = a.get(key) or 0
            b = a.get(base) or 0
            pct = (amt / b * 100) if b else 0
            if k == "ready":                               # amount in a green/red badge (black text),
                bg = "#43c463" if amt >= 0 else "#f2555a"  # then the % as plain green/red text below
                pcol = "#43c463" if amt >= 0 else "#f2555a"
                cells += (f"<div class='ck-wc ck-kcell'>"
                          f"<span class='ck-rbadge' style='background:{bg}'><b>{_m(amt)}</b></span>"
                          f"<span class='ck-rpct' style='color:{pcol}'>{pct:.1f}%</span></div>")
                continue
            cls = "ck-wc ck-kcell" if isk else "ck-wc"
            astyle = " style='font-weight:800'" if key == "cih" else ""   # bold the after-vault cash
            cells += (f"<div class='{cls}'><span class='ck-wca'{astyle}>{_m(amt)}</span>"
                      f"<span class='ck-wcp'>{pct:.1f}%</span></div>")
    T = _total_acct(r["ira"], r["llc"])
    _wc, _dep = (T.get("wcap") or 0), (T.get("dep") or 0)
    _depp = (_dep / _wc * 100) if _wc else 0
    _wck = f"{_wc / 1e3:,.0f}K"
    sub = f"{_depp:.0f}% deployed of Wheel Capital {_wck} · ⏰ check GTC"
    return (f"<div class='ck-card ck-fcard'>{_btag('🛞 WHEEL SUMMARY', sub, P)}"
            f"<div class='ck-sgw'><div class='ck-sgrid'>{cells}</div></div></div>")


def _matrix_grid(r: dict, P: dict) -> str:
    """Focus matrix — IRA/LLC/Total as rows, gates as columns, with green/red cell fills."""
    rows = [("IRA", r["ira"]), ("LLC", r["llc"]), ("Total", r["total"])]
    cols = ["Account", "CSP Gap", "CC Breaker", "Freeze Gap", "%CSP ITM", "LEAP %", "LEAP Gap"]
    cells = "".join(f"<div class='ck-fh{' ck-fhl' if i == 0 else ''}'>{c}</div>"
                    for i, c in enumerate(cols))
    for name, a in rows:
        rtd, ccb = a.get("rtd", 0), (a.get("ccbrk") or 0) * 100
        brkgap, itm = a.get("brkgap", 0), (a.get("cspitm") or 0) * 100
        lp, lg = (a.get("leappct") or 0) * 100, a.get("leapgap", 0)
        bc = P["green"] if ccb < 25 else (P["orange"] if ccb < 30 else P["red"])
        cells += f"<div class='ck-fa'>{name}</div>"
        cells += f"<div class='ck-fg'>{_m(rtd)}</div>"
        cells += f"<div class='ck-fg' style='color:{bc}'>{ccb:.1f}%</div>"
        cells += f"<div class='ck-fg'>{_m(brkgap)}</div>"
        cells += f"<div class='ck-fn'>{itm:.1f}%</div>"
        cells += f"<div class='ck-fn'>{lp:.1f}%</div>"
        cells += f"<div class='ck-{'fg' if lg >= 0 else 'fr'}'>{_m(lg)}</div>"
    return (f"<div class='ck-card ck-fcard'>{_btag('🚦 FOCUS MATRIX', 'gaps · breaker · itm · leap', P)}"
            f"<div class='ck-fgrid'>{cells}</div></div>")


def _itype_rank(it: str) -> int:
    """Leading category number of an Invest Type, e.g. '01-Core'→1, '5-Others'→5; 99 if none."""
    num = ""
    for ch in str(it).strip():
        if ch.isdigit():
            num += ch
        else:
            break
    return int(num) if num else 99


def _alloc_groups(df, acct_upper: str) -> list:
    """Per-stock aggregates for one account, grouped by Invest Type (canonical order; the
    X-list cash bucket is excluded). Each stock aggregates its open rows: P/L & Cash Reserve
    & Qty summed, Current Price & Strike averaged. Returns [(invest_type, [stock dicts])]."""
    if df is None or getattr(df, "empty", True):
        return []
    od = engine._openrows(df)
    need = ["Account", "Stock", "Invest Type", "Profit Loss", "Cash Reserve",
            "Current Price", "Strike Price", "Qty"]
    if od.empty or any(cn not in od.columns for cn in need):
        return []
    d = od[od["Account"].astype(str).str.upper() == acct_upper].copy()
    su = d["Stock"].astype(str).str.upper()
    d = d[~su.isin(["", "NAN", "CASH", "VAULT"])]
    if d.empty:
        return []
    d["_stock"] = d["Stock"].astype(str).str.upper()
    d["_it"] = d["Invest Type"].astype(str).str.strip()
    for raw, k in [("Profit Loss", "_pl"), ("Cash Reserve", "_cash"),
                   ("Current Price", "_price"), ("Strike Price", "_strike"), ("Qty", "_qty")]:
        d[k] = d[raw].map(engine._money)
    # Return column = AOR (annualized) per position; _money doesn't strip '%', so do it here.
    has_ret = "Return" in d.columns
    d["_aor"] = (d["Return"].map(lambda v: engine._money(str(v).replace("%", "")))
                 if has_ret else 0.0)
    # Order groups by their leading category number (01-Core → 02-Growth → 03-Speculative →
    # 04-Scanner → 5-Others), robust to 0-padding ("01" vs "1"). Only the X-list cash bucket
    # is excluded; anything without a number sorts last.
    present = list(dict.fromkeys(d["_it"].tolist()))
    ordered = sorted((it for it in present if it and not it.upper().startswith("X")),
                     key=lambda it: (_itype_rank(it), it))
    out = []
    for it in ordered:
        g = d[d["_it"] == it]
        if g.empty:
            continue
        stocks = []
        for stk, sg in g.groupby("_stock"):
            csum = sg["_cash"].sum()
            waor = float((sg["_aor"] * sg["_cash"]).sum() / csum) if (has_ret and csum) else None
            stocks.append(dict(stock=stk, pl=sg["_pl"].sum(), cash=csum,
                               qty=sg["_qty"].sum(), price=sg["_price"].mean(),
                               strike=sg["_strike"].mean(), aor=waor))
        stocks.sort(key=lambda x: x["stock"])
        out.append((it, stocks))
    return out


def _alloc_card(df, name: str, a: dict, P: dict) -> str:
    """One account's holdings grouped by Invest Type with per-group subtotals:
    Stock · P/L · %Alloc · Cash Reserved · Current · Qty · Strike. %Alloc = Cash Reserve as a
    share of WHEEL capital (after the 30% vault); over the 8% cap shows red."""
    base = a.get("wcap") or 0
    groups = _alloc_groups(df, name.upper())
    cols = ["Stock", "Profit Loss", "% Alloc", "AOR", "Cash Reserved", "Current", "Qty", "Strike"]
    head = "".join(f"<div class='ck-fh{' ck-fhl' if i == 0 else ''}'>{c}</div>"
                   for i, c in enumerate(cols))

    def plcol(v):
        return P["green"] if v >= 0 else P["red"]

    def aor_cell(aor, tot=False):                       # AOR: ≥45 green · <30 orange · else ink
        extra = " ck-xtot" if tot else ""
        if aor is None:
            return f"<div class='ck-ac{extra}' style='color:{P['mut']}'>—</div>"
        col = P["green"] if aor >= 45 else P["orange"] if aor < 30 else P["ink"]
        return f"<div class='ck-ac{extra}' style='color:{col};font-weight:700'>{aor:.0f}%</div>"

    body = ""
    for it, stocks in groups:
        body += f"<div class='ck-xband'>{it}</div>"
        gpl = gcash = gqty = 0.0
        gaor_num = gaor_den = 0.0
        for s in stocks:
            p = (s["cash"] / base * 100) if base else 0
            # % Alloc color: <8% green · 8–10% with a single 1-lot gold (starter) · otherwise red
            if p < 8:
                acol = P["green"]
            elif p <= 10 and s["qty"] <= 1:
                acol = P["gold"]                         # yellow caution (amber reads coppery in Grey)
            else:
                acol = P["red"]
            gpl += s["pl"]; gcash += s["cash"]; gqty += s["qty"]
            if s.get("aor") is not None:
                gaor_num += s["aor"] * s["cash"]; gaor_den += s["cash"]
            body += (f"<div class='ck-fa'>{s['stock']}</div>"
                     f"<div class='ck-ac' style='color:{plcol(s['pl'])}'>{_m(s['pl'])}</div>"
                     f"<div class='ck-ac' style='color:{acol};font-weight:800'>{p:.1f}%</div>"
                     f"{aor_cell(s.get('aor'))}"
                     f"<div class='ck-ac'>{_m(s['cash'])}</div>"
                     f"<div class='ck-ac'>{s['price']:.2f}</div>"
                     f"<div class='ck-ac'>{s['qty']:.0f}</div>"
                     f"<div class='ck-ac'>{s['strike']:.2f}</div>")
        gp = (gcash / base * 100) if base else 0
        gaor = (gaor_num / gaor_den) if gaor_den else None
        body += (f"<div class='ck-fa ck-xtot'>{it.split('-')[-1]} Total</div>"
                 f"<div class='ck-ac ck-xtot' style='color:{plcol(gpl)}'>{_m(gpl)}</div>"
                 f"<div class='ck-ac ck-xtot' style='font-weight:800'>{gp:.1f}%</div>"
                 f"{aor_cell(gaor, tot=True)}"
                 f"<div class='ck-ac ck-xtot'>{_m(gcash)}</div>"
                 f"<div class='ck-ac ck-xtot'></div><div class='ck-ac ck-xtot'>{gqty:.0f}</div>"
                 f"<div class='ck-ac ck-xtot'></div>")
    inner = (head + body) if groups else "<div class='ck-fa'>No open positions.</div>"
    return (f"<div class='ck-card ck-fcard'>"
            f"{_btag(f'🧮 {name} ALLOCATION', '8% cap · 10% 1 lot', P)}"
            f"<div class='ck-xgw'><div class='ck-xgrid'>{inner}</div></div></div>")


def _combined_alloc_card(df, r, P: dict) -> str:
    """Combined exposure per stock ACROSS both accounts — cash reserve summed over IRA+LLC
    as a % of TOTAL wheel capital. The cap on the combined is a flat 8% (no 10% starter
    exception), so any name over 8% combined shows BOLD red. Just Stock · % Alloc."""
    tag = _btag("🔗 COMBINED BY STOCK", "8% cap · 10% 1 lot", P)
    if df is None or getattr(df, "empty", True):
        return ""
    base = (r["ira"].get("wcap") or 0) + (r["llc"].get("wcap") or 0)
    od = engine._openrows(df)
    if od.empty or "Stock" not in od.columns or "Cash Reserve" not in od.columns or base <= 0:
        return f"<div class='ck-card ck-fcard'>{tag}<div class='ck-sub' style='margin-top:6px'>No data.</div></div>"
    d = od.copy()
    d["_stk"] = d["Stock"].astype(str).str.upper()
    d = d[~d["_stk"].isin(["", "NAN", "CASH", "VAULT"])]
    if d.empty:
        return f"<div class='ck-card ck-fcard'>{tag}<div class='ck-sub' style='margin-top:6px'>No open positions.</div></div>"
    d["_cash"] = d["Cash Reserve"].map(engine._money)
    d["_qty"] = d["Qty"].map(engine._money) if "Qty" in d.columns else 0
    d["_pl"] = d["Profit Loss"].map(engine._money) if "Profit Loss" in d.columns else 0.0
    has_ret = "Return" in d.columns
    d["_aor"] = (d["Return"].map(lambda v: engine._money(str(v).replace("%", ""))) if has_ret else 0.0)
    d["_awt"] = d["_aor"] * d["_cash"]                  # collateral-weighted AOR numerator
    g = d.groupby("_stk").agg(_cash=("_cash", "sum"), _qty=("_qty", "sum"),
                              _pl=("_pl", "sum"), _awt=("_awt", "sum")).reset_index()
    g["pct"] = g["_cash"] / base * 100
    g = g.sort_values("pct", ascending=False)

    def aor_html(aor, tot=False):                       # ≥45 green · <30 orange · else ink
        cls = "ck-ca-p ck-ca-tot" if tot else "ck-ca-p"
        if aor is None or pd.isna(aor):
            return f"<div class='{cls}' style='color:{P['mut']}'>—</div>"
        col = P["green"] if aor >= 45 else P["orange"] if aor < 30 else P["ink"]
        return f"<div class='{cls}' style='color:{col};font-weight:700'>{aor:.0f}%</div>"

    head = ("<div class='ck-ca-s ck-ca-h'>Stock</div>"
            "<div class='ck-ca-p ck-ca-h'>P/L</div>"
            "<div class='ck-ca-p ck-ca-h'>Cash Res</div>"
            "<div class='ck-ca-p ck-ca-h'>Qty</div>"
            "<div class='ck-ca-p ck-ca-h'>% Alloc</div>"
            "<div class='ck-ca-p ck-ca-h'>AOR</div>")
    body = ""
    for _, row in g.iterrows():
        pc = row["pct"]
        # % Alloc color: <8% green · 8–10% with a single 1-lot gold (starter) · otherwise red
        if pc < 8:
            col, w = P["green"], "700"
        elif pc <= 10 and row["_qty"] <= 1:
            col, w = P["gold"], "700"                     # yellow caution (amber reads coppery in Grey)
        else:
            col, w = P["red"], "800"
        plc = P["green"] if row["_pl"] >= 0 else P["red"]
        waor = (row["_awt"] / row["_cash"]) if (has_ret and row["_cash"]) else None
        body += (f"<div class='ck-ca-s'>{row['_stk']}</div>"
                 f"<div class='ck-ca-p' style='color:{plc};font-weight:700'>{_m(row['_pl'])}</div>"
                 f"<div class='ck-ca-p'>{_m(row['_cash'])}</div>"
                 f"<div class='ck-ca-p ck-ca-mid'>{row['_qty']:.0f}</div>"
                 f"<div class='ck-ca-p' style='color:{col};font-weight:{w}'>{pc:.1f}%</div>"
                 f"{aor_html(waor)}")
    tcash, tqty, tpl = g["_cash"].sum(), g["_qty"].sum(), g["_pl"].sum()
    tot = tcash / base * 100
    taor = (g["_awt"].sum() / tcash) if (has_ret and tcash) else None
    tplc = P["green"] if tpl >= 0 else P["red"]
    body += (f"<div class='ck-ca-s ck-ca-tot'>Total</div>"
             f"<div class='ck-ca-p ck-ca-tot' style='color:{tplc}'>{_m(tpl)}</div>"
             f"<div class='ck-ca-p ck-ca-tot'>{_m(tcash)}</div>"
             f"<div class='ck-ca-p ck-ca-tot'>{tqty:.0f}</div>"
             f"<div class='ck-ca-p ck-ca-tot'>{tot:.1f}%</div>"
             f"{aor_html(taor, tot=True)}")
    return (f"<div class='ck-card ck-fcard'>{tag}"
            f"<div class='ck-caw'><div class='ck-ca-grid'>{head}{body}</div></div></div>")


@st.cache_data(ttl=300, show_spinner=False)
def _cc_delta_map(stock: str, max_dte: int) -> dict:
    """{strike(int): {dte:int → delta}} of a symbol's calls — real CBOE delta, cached 5 min.
    Powers the live-delta badge on the Covered Calls card (≈ assignment probability)."""
    try:
        from services import option_chain
        cdf = option_chain.load_chain(stock, max_dte=max_dte, lo_band=0.02, hi_band=0.95, cboe_first=False)  # RH-first everywhere
    except Exception:
        return {}
    if cdf is None or getattr(cdf, "empty", True) or "type" not in cdf.columns:
        return {}
    out: dict = {}
    for _, r in cdf[cdf["type"] == "call"].iterrows():
        k = engine._money(r.get("strike")) or 0
        dte = int(engine._money(r.get("dte")) or 0)
        d = engine._money(r.get("delta")) or 0
        if k > 0 and dte > 0 and d > 0:
            out.setdefault(int(round(k)), {})[dte] = d
    return out


def _chart_link(stock: str, P: dict, color: str | None = None, weight: int = 800) -> str:
    """Ticker as a click target → opens its chart popup (handled in render() via ?chart=…).
    Preserves the current query params (nav, theme) so the page stays put."""
    from urllib.parse import urlencode
    params = {k: v for k, v in st.query_params.items() if k != "chart"}
    params["chart"] = stock
    col = color or P["ink"]
    return (f"<a href='?{urlencode(params)}' target='_self' "
            f"style='color:{col};font-weight:{weight};text-decoration:none;"
            f"border-bottom:1px dotted {P['mut']};'>{stock}</a>")


def _called_away_risk_card(df, c: dict) -> str:
    """⚠️ Called-away risk — open covered CALLs whose strike is BELOW the share break-even, so if the
    stock reaches the strike the shares get called at a LOSS. Ranked by how close the price is to the
    strike (closest first); ITM ones flagged red. The point: roll up BEFORE they go ITM. Hidden when
    there are none at risk."""
    if df is None or getattr(df, "empty", True):
        return ""
    P = ck.LIGHT if ck._is_light(c.get("bg", "")) else ck.DARK
    od = engine._openrows(df).copy()
    if od.empty or "Opt Typ" not in od.columns:
        return ""
    basis = cc._cc_basis_map(df)                        # {(STOCK,ACCT): (orig_strike, break_even)}

    def _level(req, itm):
        # severity of a BELOW-COST covered call by the DAILY %-move the stock must make to reach the
        # strike before expiry (gap% ÷ DTE) — a big gap with few days left is SAFE; a small gap with
        # many days is the real threat. 🔴 ITM · 🟠 ≤1.0%/day · 🟡 1.0–2.0%/day · 🟢 >2.0%/day.
        if itm:                                   return (0, "🔴", "CRITICAL", P["red"])
        if req is None:                           return (3, "🟢", "SAFE", P["green"])
        if req <= 1.0:                            return (1, "🟠", "ALERT", P["orange"])
        if req <= 2.0:                            return (2, "🟡", "WARN", P["amber"])
        return (3, "🟢", "SAFE", P["green"])

    items = []
    for _, x in od.iterrows():
        if str(x.get("Opt Typ", "")).upper() != "CALL":
            continue
        stock = str(x.get("Stock", "")).strip().upper()
        acct = str(x.get("Account", "")).strip().upper()
        b = basis.get((stock, acct))
        if not b:
            continue
        orig, be = b
        k = engine._money(x.get("Strike Price")) or 0
        cur = engine._money(x.get("Current Price")) or 0
        qty = engine._money(x.get("Qty")) or 0
        if k <= 0 or be <= 0:                          # every covered call that has a basis
            continue
        shares = int(round(qty)) * 100
        below = k < be                                 # below break-even = called away at a loss (the risk)
        to_k = ((k - cur) / cur * 100) if cur else None   # % price must rise to hit the CC strike (<0 = ITM)
        dte = engine._money(x.get("DTE"))
        itm = bool(cur and cur >= k)
        req = (to_k / max(dte, 1)) if (to_k is not None and to_k > 0 and dte) else None  # %/day to reach strike
        ifc = (k - orig) * shares                          # capital loss if called, vs ORIGINAL assigned strike (premium booked separately)
        uw = (cur - orig) * shares if cur else None        # current paper P/L vs ORIGINAL strike (same basis as If called)
        lv = _level(req, itm) if below else (3, "🟢", "SAFE", P["green"])   # above cost = called at a gain
        dlt = None                                         # live CC delta ×100 (≈ assignment odds)
        dm = _cc_delta_map(stock, int(dte) + 10) if dte else {}
        dd = dm.get(int(round(k)))
        if dd:
            bd = min(dd.keys(), key=lambda x: abs(x - int(dte)))
            dlt = int(round(dd[bd] * 100))
        items.append(dict(stock=stock, acct=acct, orig=orig, k=k, cur=cur, be=be,
                          to_k=to_k, dte=dte, req=req, ifc=ifc, uw=uw, itm=itm, below=below, lv=lv, dlt=dlt))
    if not items:
        return ""
    items.sort(key=lambda z: (0 if z["below"] else 1, z["lv"][0], z["req"] if z["req"] is not None else 9e9))
    from collections import Counter
    cnt = Counter(z["lv"][2] for z in items)
    mono = 'font-family:"IBM Plex Mono",ui-monospace,monospace;'
    hd = f"font-size:9px;text-transform:uppercase;letter-spacing:.04em;color:{P['mut']};font-weight:700;padding:4px 8px;"
    head = (f"<tr><th style='{hd}text-align:left'>Risk</th><th style='{hd}text-align:left'>Stock</th>"
            f"<th style='{hd}text-align:left'>Acct</th><th style='{hd}text-align:right'>Orig Strike</th>"
            f"<th style='{hd}text-align:right'>CC Strike</th><th style='{hd}text-align:right'>Price</th>"
            f"<th style='{hd}text-align:right'>Break-even</th><th style='{hd}text-align:right'>→ strike</th>"
            f"<th style='{hd}text-align:right'>DTE</th>"
            f"<th style='{hd}text-align:right'>Under Water</th><th style='{hd}text-align:right'>If called</th></tr>")
    body = ""
    for i, z in enumerate(items):
        rank, dot, lab, lcol = z["lv"]
        tok_lbl = "ITM" if z["itm"] else (f"{z['to_k']:+.1f}%" if z["to_k"] is not None else "—")
        dte_lbl = f"{int(z['dte'])}" if z["dte"] else "—"
        uw_lbl = _m(z["uw"]) if z["uw"] is not None else "—"
        uw_c = (P["green"] if (z["uw"] or 0) >= 0 else P["red"]) if z["uw"] is not None else P["mut"]
        acc_c = P["blue"] if z["acct"] == "IRA" else P["gold"]
        rowbg = f"background:{P['steel']}20;" if i % 2 else ""           # zebra stripe → trace a row across
        if z["dlt"] is not None:                                          # live delta replaces the dot
            dc = P["red"] if z["dlt"] >= 45 else P["orange"] if z["dlt"] >= 30 else P["green"]
            risk_cell = (f"<span style='color:{P['mut']};font-size:9px'>Δ</span>"
                         f"<span style='{mono}color:{dc};font-weight:800;font-size:13px'>{z['dlt']}</span>")
        else:
            risk_cell = f"{dot} <span style='color:{lcol};font-weight:800;font-size:11px'>{lab}</span>"
        body += (f"<tr style='border-top:1px solid {P['line']};{rowbg}'>"
                 f"<td style='padding:6px 8px;white-space:nowrap'>{risk_cell}</td>"
                 f"<td style='padding:6px 8px;'>{_chart_link(z['stock'], P)}</td>"
                 f"<td style='padding:6px 8px;color:{acc_c};font-weight:700'>{z['acct']}</td>"
                 f"<td style='{mono}text-align:right;padding:6px 8px;color:{P['mut']}'>${z['orig']:,.2f}</td>"
                 f"<td style='{mono}text-align:right;padding:6px 8px;font-weight:700;color:{P['green'] if z['k'] >= z['orig'] else P['red']}'>${z['k']:,.2f}</td>"
                 f"<td style='{mono}text-align:right;padding:6px 8px;color:{P['mut']}'>${z['cur']:,.2f}</td>"
                 f"<td style='{mono}text-align:right;padding:6px 8px;color:{P['mut']}'>${z['be']:,.2f}</td>"
                 f"<td style='{mono}text-align:right;padding:6px 8px;color:{P['mut']};font-weight:700'>{tok_lbl}</td>"
                 f"<td style='{mono}text-align:right;padding:6px 8px;color:{P['mut']}'>{dte_lbl}</td>"
                 f"<td style='{mono}text-align:right;padding:6px 8px;color:{uw_c};font-weight:800'>{uw_lbl}</td>"
                 f"<td style='{mono}text-align:right;padding:6px 8px;color:{P['red']};font-weight:800'>{_m(z['ifc'])}</td></tr>")
    legend = (f"<div style='font-size:10px;color:{P['mut']};padding:7px 8px 2px'>"
              f"Δ = live CC delta ×100 (assignment odds); high = red &nbsp;·&nbsp; "
              f"Under Water = paper P/L now &nbsp;·&nbsp; If called = P/L at the CC strike (both vs original strike)</div>")
    parts = " · ".join(f"{e} {cnt[l]}" for l, e in
                       [("CRITICAL", "🔴"), ("ALERT", "🟠"), ("WARN", "🟡"), ("SAFE", "🟢")] if cnt[l])
    tot_ifc = sum(z["ifc"] for z in items)             # total capital P/L if every CC is called
    below_n = sum(1 for z in items if z["below"]); above_n = len(items) - below_n
    sub = (f"{below_n} below · {above_n} above cost · "
           f"<b style='color:{P['red'] if tot_ifc < 0 else P['green']}'>{_m(tot_ifc)}</b> if all called")
    accent = (P["red"] if cnt["CRITICAL"] else P["orange"] if cnt["ALERT"]
              else P["amber"] if cnt["WARN"] else P["green"])
    hint = f"{below_n} below · {above_n} above"
    table = (f"<div style='overflow:auto;margin-top:6px'><table style='border-collapse:collapse;width:100%'>"
             f"{head}{body}</table></div>{legend}")
    tag = _btag('⚠️ COVERED CALLS', sub, P)
    return (f"<div class='ck-card ck-fcard' style='border-left:3px solid {accent}'>"
            f"{_collapsible(tag, table, hint)}</div>")


def _price_moves_card(df, c: dict) -> str:
    """📈 Price moves — today's move on EVERY open ticker (puts + calls), from live RH quotes:
    yesterday's close → now, % move and the per-share $ change. Picks up the pre/after-hours
    price when the market is closed. Sorted A→Z. Collapsed by default. Mirrors the iPhone card."""
    if df is None or getattr(df, "empty", True):
        return ""
    P = ck.LIGHT if ck._is_light(c.get("bg", "")) else ck.DARK
    od = engine._openrows(df)
    if od is None or getattr(od, "empty", True) or "Stock" not in od.columns:
        return ""
    syms = sorted({str(s).strip().upper() for s in od["Stock"]
                   if str(s).strip() and str(s).strip().upper() not in ("CASH", "VAULT")})
    if not syms:
        return ""
    from services import rh
    # QQQ / SPY pinned at the top as market benchmarks (even though they aren't positions)
    bench_syms = [b for b in ("QQQ", "SPY") if b not in syms]
    quotes = rh.extended_quotes(tuple(syms + bench_syms)) or {}
    pos_rows = sorted(((s, quotes[s]) for s in syms if s in quotes), key=lambda z: z[0])
    bench_rows = [(b, quotes[b]) for b in ("QQQ", "SPY") if b in bench_syms and b in quotes]
    rows = bench_rows + pos_rows
    if not rows:
        return ""

    from ui.pages.stock_scope import ticker_signals, signals_html, candle_legend_html
    # adapt the cockpit palette (P: mut/green/red/ink/gold) → the keys signals_html expects
    _sp = {"muted": P["mut"], "pos": P["green"], "neg": P["red"], "text": P["ink"], "gold": P["gold"],
           "panel": P.get("panel", P.get("steel", "#1a1f2b")), "raised": P.get("steel", "#1a1f2b"),
           "border": P["line"]}

    mono = 'font-family:"IBM Plex Mono",ui-monospace,monospace;'
    hd = f"font-size:9px;text-transform:uppercase;letter-spacing:.04em;color:{P['mut']};font-weight:700;padding:4px 8px;"
    head = (f"<tr><th style='{hd}text-align:left'>Stock</th>"
            f"<th style='{hd}text-align:left'>RSI·BB·MACD·HM</th>"
            f"<th style='{hd}text-align:right'>Yday</th><th style='{hd}text-align:right'>Now</th>"
            f"<th style='{hd}text-align:right'>Chg %</th><th style='{hd}text-align:right'>$ Chg</th></tr>")
    body = ""
    up = 0
    ext_any = False
    for i, (s, q) in enumerate(rows):
        is_bench = i < len(bench_rows)
        price = q.get("price") or 0.0
        prev = q.get("prev") or 0.0
        dps = price - prev                                   # per-share $ change
        pct = (q.get("move") or 0.0) * 100
        if not is_bench and dps >= 0:                        # count only the user's names, not benchmarks
            up += 1
        ext_any = ext_any or bool(q.get("ext"))
        col = P["green"] if dps >= 0 else P["red"]
        if is_bench:
            rowbg = f"background:{P['blue']}14;"             # faint blue band → benchmark
            name = (f"{_chart_link(s, P)}<span style='font-size:8px;color:{P['blue']};font-weight:800;"
                    f"margin-left:5px;letter-spacing:.04em;'>BENCH</span>")
        else:
            rowbg = f"background:{P['steel']}20;" if i % 2 else ""   # zebra stripe → trace a row across
            name = _chart_link(s, P)
        bdr = f"border-top:2px solid {P['line']};" if i == len(bench_rows) else f"border-top:1px solid {P['line']};"
        body += (f"<tr style='{bdr}{rowbg}'>"
                 f"<td style='padding:6px 8px;'>{name}</td>"
                 f"<td style='padding:6px 8px;'>{signals_html(_sp, ticker_signals(s))}</td>"
                 f"<td style='{mono}text-align:right;padding:6px 8px;color:{P['mut']}'>{prev:,.2f}</td>"
                 f"<td style='{mono}text-align:right;padding:6px 8px;font-weight:700;color:{P['ink']}'>{price:,.2f}</td>"
                 f"<td style='{mono}text-align:right;padding:6px 8px;font-weight:800;color:{col}'>{pct:+.1f}%</td>"
                 f"<td style='{mono}text-align:right;padding:6px 8px;font-weight:800;color:{col}'>{dps:+.2f}</td></tr>")
    npos = len(pos_rows)
    down = npos - up
    sub = (f"{npos} tickers · {up} up / {down} down"
           + (" · +QQQ/SPY" if bench_rows else "")
           + (" · ext hrs" if ext_any else ""))
    hint = f"{up}▲ {down}▼"
    table = (f"<div style='overflow:auto;margin-top:6px'><table style='border-collapse:collapse;width:100%'>"
             f"{head}{body}</table></div>")
    legend = candle_legend_html(_sp)
    tag = _btag('📈 PRICE MOVES', sub, P)
    return (f"<div class='ck-card ck-fcard' style='border-left:3px solid {P['blue']}'>"
            f"{_collapsible(tag, table + legend, hint)}</div>")


def _assignment_card(df, c: dict, r: dict | None = None) -> str:
    """Assignment watch — the Trade Log, filtered to what's about to happen: ITM Puts (price
    below strike → will be ASSIGNED) and ITM Calls (price above strike → CALLED AWAY). Reuses
    command_center._tl_html so every column + the logos/colours match the Trade Log exactly.
    % Alloc = Cash Reserve as a share of that account's wheel capital — how much the position
    weighs on the CC Breaker if it converts."""
    if df is None or getattr(df, "empty", True):
        return ""
    P = ck.LIGHT if ck._is_light(c.get("bg", "")) else ck.DARK
    light = ck._is_light(c.get("bg", ""))
    od = engine._openrows(df).copy()
    if od.empty or "Opt Typ" not in od.columns:
        return ""
    wmap = {"IRA": ((r or {}).get("ira", {}).get("wcap") or 0),
            "LLC": ((r or {}).get("llc", {}).get("wcap") or 0)}
    cp = od["Current Price"].map(engine._money)
    k = od["Strike Price"].map(engine._money)
    typ = od["Opt Typ"].astype(str).str.upper()
    itm_put = (typ == "PUT") & (cp > 0) & (k > cp)          # price below strike → assigned
    itm_call = (typ == "CALL") & (cp > 0) & (cp > k)        # price above strike → called away

    def _alloc(row):                                        # Cash Reserve ÷ account wheel cap
        w = wmap.get(str(row.get("Account", "")).strip().upper(), 0)
        cr = engine._money(row.get("Cash Reserve"))
        return f"{cr / w * 100:.1f}%" if w else "—"

    def section(mask, title, color):
        sub = od[mask].copy()
        if sub.empty:
            return ""
        if "DTE" in sub.columns:
            sub = sub.assign(_d=sub["DTE"].map(engine._money)).sort_values("_d")
        sub["Logo"] = sub["Stock"].astype(str).str.strip().apply(
            lambda t: f"https://financialmodelingprep.com/image-stock/{t}.png" if t else "")
        sub["% Alloc"] = sub.apply(_alloc, axis=1)
        cols = []                                           # insert % Alloc right after Qty
        for col in ["Logo"] + [x for x in cc._TL_COLS if x in sub.columns]:
            cols.append(col)
            if col == "Qty":
                cols.append("% Alloc")
        if "% Alloc" not in cols:                           # fallback when Qty is absent
            cols.append("% Alloc")
        hdr = (f"<div style='background:{color}1f;color:{color};font-weight:800;font-size:13px;"
               f"padding:7px 11px;border-radius:7px;margin:12px 0 6px;letter-spacing:.04em;"
               f"display:inline-block'>{title} · {int(mask.sum())}</div>")
        return hdr + cc._tl_html(sub[cols], cols, c, light)

    body = (section(itm_put, "🔴 ITM Puts · will be assigned", "#f2555a")
            + section(itm_call, "🟠 ITM Calls · called away", "#e3a63a"))
    n_itm = int(itm_put.sum() + itm_call.sum())
    if not body:
        body = f"<div class='ck-sub' style='margin-top:6px'>No ITM puts or calls right now.</div>"
    tag = _btag('📒 ASSIGNMENT WATCH', 'ITM puts → assigned · ITM calls → called away', P)
    hint = f"{n_itm} ITM" if n_itm else "none"
    return f"<div class='ck-card ck-fcard'>{_collapsible(tag, body, hint)}</div>"


def _week_expiry_card(df, c: dict) -> str:
    """This week's expiries — open PUT/CALL positions rolling off in the current calendar
    week (Mon–Sun). A quick bottom-of-Cockpit glance at what needs a decision by Friday.
    Reuses command_center._tl_html so columns / logos / colours match the Trade Log."""
    if df is None or getattr(df, "empty", True):
        return ""
    P = ck.LIGHT if ck._is_light(c.get("bg", "")) else ck.DARK
    light = ck._is_light(c.get("bg", ""))
    od = engine._openrows(df).copy()
    if od.empty or "Exp Date" not in od.columns:
        return ""
    today = _dt.date.today()
    wk_start = today - _dt.timedelta(days=today.weekday())        # Monday
    wk_end = wk_start + _dt.timedelta(days=6)                      # Sunday
    exp = pd.to_datetime(od["Exp Date"], errors="coerce").dt.date
    not_cash = ~od["Stock"].astype(str).str.upper().isin(["CASH", "VAULT"])
    sub = od[not_cash & exp.notna() & (exp >= wk_start) & (exp <= wk_end)].copy()
    if sub.empty:
        body = "<div class='ck-sub' style='margin-top:6px'>No positions expiring this week.</div>"
    else:
        if "DTE" in sub.columns:
            sub = sub.assign(_d=sub["DTE"].map(engine._money)).sort_values("_d")
        sub["Logo"] = sub["Stock"].astype(str).str.strip().apply(
            lambda t: f"https://financialmodelingprep.com/image-stock/{t}.png" if t else "")
        sub = cc._attach_cc_basis(sub, df)          # Orig Strike + Break Even on covered-call rows
        cols = ["Logo"] + [x for x in cc._TL_COLS if x in sub.columns]
        body = cc._tl_html(sub[cols], cols, c, light)
    tag = _btag('📅 EXPIRING THIS WEEK', f'open puts/calls rolling off by {wk_end:%b %-d}', P)
    hint = f"{len(sub)} this week" if not sub.empty else "none"
    return f"<div class='ck-card ck-fcard'>{_collapsible(tag, body, hint)}</div>"


def _expiry_summary_card(df, name: str, c: dict) -> str:
    """Per-expiry rollup for ONE account — each expiry's Qty · P/L · Reserve · % Ret ·
    Release summed across its open rows, EXPANDABLE (native <details>, no JS) to the
    per-stock breakdown under that expiry, with a grand total. Mirrors the sheet's pivot;
    scrolls horizontally on narrow (iPhone) widths."""
    if df is None or getattr(df, "empty", True):
        return ""
    P = ck.LIGHT if ck._is_light(c.get("bg", "")) else ck.DARK
    tag = _btag(f"📆 {name} BY EXPIRY", "P/L · reserve · % ret · release · tap a row for stocks", P)
    od = engine._openrows(df).copy()
    need = ["Account", "Exp Date", "Profit Loss", "Cash Reserve", "Qty", "Stock"]
    if od.empty or any(cn not in od.columns for cn in need):
        return f"<div class='ck-card ck-fcard'>{tag}<div class='ck-sub' style='margin-top:6px'>No data.</div></div>"
    d = od[od["Account"].astype(str).str.upper() == name.upper()].copy()
    if d.empty:
        return f"<div class='ck-card ck-fcard'>{tag}<div class='ck-sub' style='margin-top:6px'>No open positions.</div></div>"
    has_rel = "Cash Release" in d.columns
    for raw, k in [("Profit Loss", "_pl"), ("Cash Reserve", "_res"), ("Qty", "_qty")]:
        d[k] = d[raw].map(engine._money)
    d["_rel"] = d["Cash Release"].map(engine._money) if has_rel else 0.0
    d["_exp"] = pd.to_datetime(d["Exp Date"], errors="coerce")
    d["_stk"] = d["Stock"].astype(str).str.upper()

    def nums(qty, pl, res, rel):
        ret = (pl / res * 100) if res else 0.0
        plc = P["green"] if pl >= 0 else P["red"]
        retc = P["green"] if ret >= 0 else P["red"]
        return (f"<div class='ck-exn ck-exmid'>{qty:.0f}</div>"
                f"<div class='ck-exn' style='color:{plc};font-weight:700'>{_m(pl)}</div>"
                f"<div class='ck-exn'>{_m(res)}</div>"
                f"<div class='ck-exn' style='color:{retc};font-weight:700'>{ret:.2f}%</div>"
                f"<div class='ck-exn' style='color:{P['gold']}'>{_m(rel)}</div>")

    groups = []
    for exp, sg in d.groupby("Exp Date", dropna=False):
        stocks = [dict(stk=stk, qty=ss["_qty"].sum(), pl=ss["_pl"].sum(),
                       res=ss["_res"].sum(), rel=ss["_rel"].sum())
                  for stk, ss in sg.groupby("_stk")]
        stocks.sort(key=lambda x: -x["res"])
        groups.append(dict(order=sg["_exp"].min(), raw=str(exp), qty=sg["_qty"].sum(),
                           pl=sg["_pl"].sum(), res=sg["_res"].sum(), rel=sg["_rel"].sum(),
                           stocks=stocks))
    groups.sort(key=lambda x: (pd.isna(x["order"]), x["order"]))

    head = ("<div class='ck-exr ck-exh'><div>Expiry</div><div class='ck-exn'>Qty</div>"
            "<div class='ck-exn'>P/L</div><div class='ck-exn'>Reserve</div>"
            "<div class='ck-exn'>% Ret</div><div class='ck-exn'>Release</div></div>")
    body = ""
    tpl = tres = trel = tqty = 0.0
    for g in groups:
        tpl += g["pl"]; tres += g["res"]; trel += g["rel"]; tqty += g["qty"]
        lbl = g["order"].strftime("%-m/%-d/%y") if pd.notna(g["order"]) else g["raw"]
        stk_rows = "".join(
            f"<div class='ck-exr ck-exstk'><div class='ck-exlbl'>{s['stk']}</div>"
            f"{nums(s['qty'], s['pl'], s['res'], s['rel'])}</div>" for s in g["stocks"])
        body += (f"<details class='ck-exg'><summary class='ck-exr ck-exsum'>"
                 f"<div class='ck-exlbl'>{lbl}</div>{nums(g['qty'], g['pl'], g['res'], g['rel'])}"
                 f"</summary>{stk_rows}</details>")
    tret = (tpl / tres * 100) if tres else 0.0
    tplc = P["green"] if tpl >= 0 else P["red"]
    total = (f"<div class='ck-exr ck-extot'><div class='ck-exlbl'>Total</div>"
             f"<div class='ck-exn'>{tqty:.0f}</div>"
             f"<div class='ck-exn' style='color:{tplc}'>{_m(tpl)}</div>"
             f"<div class='ck-exn'>{_m(tres)}</div>"
             f"<div class='ck-exn'>{tret:.2f}%</div>"
             f"<div class='ck-exn' style='color:{P['gold']}'>{_m(trel)}</div></div>")
    tbl = f"<div class='ck-exw'><div class='ck-ext'>{head}{body}{total}</div></div>"
    hint = f"{len(groups)} expiries · {_m(tpl)} P/L"
    return f"<div class='ck-card ck-fcard'>{_collapsible(tag, tbl, hint)}</div>"


def _positions_by_expiry_card(df, c: dict) -> str:
    """🗓️ POSITIONS BY EXPIRY — the COMBINED open wheel book across expiry dates (both accounts):
    open short PUT/CALL only (LEAPs + held shares excluded), with Open P/L + Cash Reserved hero
    tiles, a reserve-distribution bar (nearest expiry darkest), and a per-expiry drill to the legs.
    Mirrors the iPhone ExpiryLadderCard. '' when there are no open short options."""
    if df is None or getattr(df, "empty", True):
        return ""
    od = engine._openrows(df).copy()
    need = ["Opt Typ", "Exp Date", "Profit Loss", "Cash Reserve", "Qty", "Stock", "Account"]
    if od.empty or any(cn not in od.columns for cn in need):
        return ""
    opt = od["Opt Typ"].astype(str).str.upper().str.strip()
    od = od[opt.isin(["PUT", "CALL"])]                               # short options only
    inv = od.get("Invest Type", "").astype(str).str.upper()
    od = od[~inv.str.contains("LEAP")]                               # drop LEAPs
    if od.empty:
        return ""
    for raw, k in [("Profit Loss", "_pl"), ("Cash Reserve", "_res"), ("Qty", "_qty")]:
        od[k] = od[raw].map(engine._money)
    od["_cur"] = od["Current Price"].map(engine._money) if "Current Price" in od else 0.0
    od["_stk"] = od["Strike Price"].map(engine._money) if "Strike Price" in od else 0.0
    od["_exp"] = pd.to_datetime(od["Exp Date"], errors="coerce")
    od["_acct"] = od["Account"].astype(str).str.upper().str.strip()
    od["_sym"] = od["Stock"].astype(str).str.upper().str.strip()

    buckets = []
    for exp, sg in od.groupby("Exp Date", dropna=False):
        legs = sg.sort_values(["_acct", "_res"], ascending=[True, False])
        buckets.append(dict(order=sg["_exp"].min(), raw=str(exp), pl=sg["_pl"].sum(),
                            res=sg["_res"].sum(), n=len(sg),
                            tickers=list(dict.fromkeys(sg["_sym"])), legs=legs))
    buckets.sort(key=lambda x: (pd.isna(x["order"]), x["order"]))

    tot_pl = sum(b["pl"] for b in buckets)
    tot_res = sum(b["res"] for b in buckets)
    tot_n = sum(b["n"] for b in buckets)
    this_yr = pd.Timestamp.now().year

    def fmt(v):
        return ("−$" if v < 0 else "$") + f"{abs(v):,.0f}"

    def lbl(b):
        if pd.isna(b["order"]):
            return b["raw"]
        return b["order"].strftime("%b %-d") if b["order"].year == this_yr else b["order"].strftime("%b %-d '%y")

    pos_col = c["pos"]; neg_col = c["neg"]; blue = c.get("accent") or "#3b82f6"
    gold = c.get("gold") or "#e3b23c"

    # hero tiles
    plc = pos_col if tot_pl >= 0 else neg_col
    hero = (f"<div class='pe-hero'>"
            f"<div class='pe-tile'><div class='pe-tl'>OPEN P/L</div>"
            f"<div class='pe-tv' style='color:{plc}'>{('+' if tot_pl>=0 else '')}{fmt(tot_pl)}</div>"
            f"<div class='pe-ts'>{tot_n} positions</div></div>"
            f"<div class='pe-tile'><div class='pe-tl'>CASH RESERVED</div>"
            f"<div class='pe-tv' style='color:{blue}'>{fmt(tot_res)}</div>"
            f"<div class='pe-ts'>{len(buckets)} expiries</div></div></div>")

    # reserve-distribution bar (nearest expiry darkest)
    segs = ""
    for i, b in enumerate(buckets):
        frac = b["res"] / tot_res if tot_res else 0
        op = 1.0 - (i / max(1, len(buckets))) * 0.62
        segs += (f"<div style='flex:0 0 {frac*100:.3f}%;min-width:{3 if frac>0 else 0}px;"
                 f"background:{blue};opacity:{op:.2f}'></div>")
    bar = (f"<div class='pe-bar'>{segs}</div>"
           f"<div class='pe-cap'>cash reserve spread — nearest expiry darkest</div>")

    # per-expiry drill
    def leg_row(p):
        pl, res = p["_pl"], p["_res"]
        ret = pl / res * 100 if res else 0
        rc = pos_col if ret >= 0 else neg_col
        ac = blue if p["_acct"] == "IRA" else c["gold"] if "gold" in c else c["text"]
        price = f"${p['_cur']:,.2f}" if p["_cur"] else "—"
        strike = f"${p['_stk']:,.2f}" if p["_stk"] else "—"
        return (f"<div class='pe-leg'><div class='pe-lstk'>{p['_sym']}</div>"
                f"<div class='pe-ln' style='color:{ac};font-weight:700'>{p['_acct']}</div>"
                f"<div class='pe-ln' style='color:{pos_col if pl>=0 else neg_col};font-weight:700'>{fmt(pl)}</div>"
                f"<div class='pe-ln'>{fmt(res)}</div>"
                f"<div class='pe-ln' style='color:{rc};font-weight:700'>{ret:.1f}%</div>"
                f"<div class='pe-ln'>{p['_qty']:.0f}</div>"
                f"<div class='pe-ln'>{price}</div><div class='pe-ln'>{strike}</div></div>")

    hdr = ("<div class='pe-leg pe-lhd'><div class='pe-lstk'>STOCK</div><div class='pe-ln'>ACCT</div>"
           "<div class='pe-ln'>P/L</div><div class='pe-ln'>RESERVE</div><div class='pe-ln'>%RET</div>"
           "<div class='pe-ln'>QTY</div><div class='pe-ln'>PRICE</div><div class='pe-ln'>STRIKE</div></div>")
    sumhdr = ("<div class='pe-shd'><div class='pe-slbl'>EXPIRY · tap to drill</div>"
              "<div class='pe-sn'>P/L</div><div class='pe-sn'>RESERVE</div>"
              "<div class='pe-spct'>% RES</div></div>")
    rows = ""
    for b in buckets:
        bplc = pos_col if b["pl"] >= 0 else neg_col
        pct = b["res"] / tot_res * 100 if tot_res else 0
        pcol = gold if pct >= 50 else c["muted"]
        legs = "".join(leg_row(p) for _, p in b["legs"].iterrows())
        rows += (f"<details class='pe-g'><summary class='pe-sum'>"
                 f"<div class='pe-slbl'>{lbl(b)}</div>"
                 f"<div class='pe-sn' style='color:{bplc};font-weight:700'>{('+' if b['pl']>=0 else '')}{fmt(b['pl'])}</div>"
                 f"<div class='pe-sn' style='color:{blue};font-weight:700'>{fmt(b['res'])}</div>"
                 f"<div class='pe-spct' style='color:{pcol};font-weight:700'>{pct:.0f}%</div></summary>"
                 f"<div class='pe-tick'>{' · '.join(b['tickers'])}</div>"
                 f"<div class='pe-scroll'>{hdr}{legs}</div></details>")
    total = (f"<div class='pe-tot'><div class='pe-slbl'>TOTAL</div>"
             f"<div class='pe-sn' style='color:{plc};font-weight:800'>{('+' if tot_pl>=0 else '')}{fmt(tot_pl)}</div>"
             f"<div class='pe-sn' style='color:{blue};font-weight:800'>{fmt(tot_res)}</div>"
             f"<div class='pe-spct' style='color:{c['text']};font-weight:800'>100%</div></div>")

    css = f"""<style>
.pe-wrap{{font-variant-numeric:tabular-nums}}
.pe-hero{{display:flex;gap:9px;margin:10px 0}}
.pe-tile{{flex:1;background:{c['raised']};border:1px solid {c['border']};border-radius:10px;padding:9px 12px}}
.pe-tl{{font-size:9px;font-weight:900;letter-spacing:.05em;color:{c['muted']}}}
.pe-tv{{font-size:19px;font-weight:950;margin-top:1px}}
.pe-ts{{font-size:9.5px;font-weight:700;color:{c['muted']};margin-top:1px}}
.pe-bar{{display:flex;gap:2px;height:12px;border:1px solid {c['border']};border-radius:6px;overflow:hidden;margin-top:4px}}
.pe-cap{{font-size:9.5px;color:{c['muted']};margin:3px 0 8px}}
.pe-g{{border-bottom:1px solid {c['border_soft']}}}
.pe-sum{{display:flex;align-items:center;gap:6px;padding:8px 2px;cursor:pointer;list-style:none}}
.pe-sum::-webkit-details-marker{{display:none}}
.pe-sum::before{{content:'▸';color:{c['muted']};font-size:11px;transition:transform .15s}}
.pe-g[open] .pe-sum::before{{transform:rotate(90deg)}}
.pe-slbl{{flex:1;font-size:13px;font-weight:700;color:{c['text']}}}
.pe-sn{{width:84px;text-align:right;font-size:12.5px}}
.pe-spct{{width:52px;text-align:right;font-size:12.5px}}
.pe-shd{{display:flex;align-items:center;gap:6px;padding:2px 2px 4px;border-bottom:1px solid {c['border']}}}
.pe-shd div{{font-size:9.5px!important;font-weight:800;color:{c['muted']}!important;letter-spacing:.04em}}
.pe-shd .pe-slbl{{flex:1}}
.pe-tick{{font-size:10px;color:{c['muted']};padding:0 2px 6px 18px}}
.pe-scroll{{overflow-x:auto;padding:0 2px 8px 18px}}
.pe-leg{{display:flex;gap:10px;align-items:center;padding:4px 0;min-width:430px}}
.pe-lhd div{{font-size:8.5px!important;font-weight:800;color:{c['muted']}!important;letter-spacing:.03em}}
.pe-lstk{{width:52px;font-size:11.5px;font-weight:700;color:{c['text']}}}
.pe-ln{{width:60px;text-align:right;font-size:11.5px;color:{c['muted']}}}
.pe-tot{{display:flex;align-items:center;gap:6px;padding:9px 2px;border-top:2px solid {c['border']}}}
.pe-tot .pe-slbl{{font-weight:900}}
</style>"""
    tag = _btag("🗓️ POSITIONS BY EXPIRY",
                "open short puts &amp; calls · P/L collecting + cash reserve by week · excl. LEAPs &amp; held shares",
                ck.LIGHT if ck._is_light(c.get("bg", "")) else ck.DARK)
    return (f"<div class='ck-card ck-fcard pe-wrap'>{tag}{css}{hero}{bar}"
            f"<div class='pe-tbl'>{sumhdr}{rows}{total}</div></div>")


def _cc_deploy_card(df, c: dict) -> str:
    """💤 CC DEPLOYMENT — how much covered-call capital is WORKING vs IDLE.
    IDLE = Jigar's 3-dates-equal convention (Exp Date == Open Date == Close Date =
    a lapsed CC whose shares are waiting to be re-written). COVERED = every other open
    short-call row. Pure TradeLog math (sums Cash Reserve, no option fetches → fast).
    Shows IRA / LLC / Combined, a deployed-vs-idle bar, the per-stock idle list, and the
    1/3-ladder weekly target. Ties to the sheet's own CC capital lines."""
    if df is None or getattr(df, "empty", True):
        return ""
    P = ck.LIGHT if ck._is_light(c.get("bg", "")) else ck.DARK
    tag = _btag("💤 CC DEPLOYMENT", "working vs idle capital · 3 dates equal = waiting to write", P)
    od = engine._openrows(df)
    need = ["Account", "Opt Typ", "Exp Date", "Open Date", "Close Date", "Cash Reserve", "Stock"]
    if od is None or od.empty or any(cn not in od.columns for cn in need):
        return f"<div class='ck-card ck-fcard'>{tag}<div class='ck-sub' style='margin-top:6px'>No data.</div></div>"

    def sd(x):
        return str(x).strip()
    accs = {"IRA": dict(cov=0.0, idle=0.0, items={}), "LLC": dict(cov=0.0, idle=0.0, items={})}
    for _, row in od.iterrows():
        acc = sd(row["Account"]).upper()
        if acc not in accs or sd(row["Opt Typ"]).upper() != "CALL":
            continue                                             # covered calls only (all short)
        res = engine._money(row["Cash Reserve"])
        e, o, cl = sd(row["Exp Date"]), sd(row["Open Date"]), sd(row["Close Date"])
        if e and e == o == cl:                                   # lapsed stub → idle (waiting to write)
            accs[acc]["idle"] += res
            stk = sd(row["Stock"]).upper()
            accs[acc]["items"][stk] = accs[acc]["items"].get(stk, 0.0) + res
        else:
            accs[acc]["cov"] += res
    cov = sum(a["cov"] for a in accs.values())
    idle = sum(a["idle"] for a in accs.values())
    tot = cov + idle
    if tot <= 0:
        return f"<div class='ck-card ck-fcard'>{tag}<div class='ck-sub' style='margin-top:6px'>No open CCs.</div></div>"
    covpct = cov / tot * 100
    idlepct = 100 - covpct

    # Hero: big idle $ + deployed % + a working/idle split bar
    hero = (f"<div style='display:flex;gap:14px;flex-wrap:wrap;align-items:baseline;margin-top:4px'>"
            f"<div><span style='font-size:25px;font-weight:800;color:{P['amber']};"
            f"font-variant-numeric:tabular-nums'>{_m(idle)}</span>"
            f"<span style='font-size:12px;color:{P['mut']};margin-left:6px'>idle · free to write</span></div>"
            f"<div style='flex:1'></div>"
            f"<div style='text-align:right'><span style='font-size:16px;font-weight:800;color:{P['green']}'>{covpct:.0f}%</span>"
            f"<span style='font-size:11px;color:{P['mut']}'> of {_m(tot)} deployed</span></div></div>")
    bar = (f"<div style='display:flex;height:13px;border-radius:7px;overflow:hidden;"
           f"border:1px solid {P['line']};margin:8px 0 2px'>"
           f"<div style='width:{covpct:.1f}%;background:{P['green']}'></div>"
           f"<div style='width:{idlepct:.1f}%;background:{P['amber']}'></div></div>"
           f"<div style='display:flex;justify-content:space-between;font-size:10.5px;color:{P['mut']}'>"
           f"<span>■ working {covpct:.0f}%</span><span>idle {idlepct:.0f}% ■</span></div>")

    # Per-account table (IRA / LLC / Combined)
    def arow(name, a_cov, a_idle, strong=False):
        t = a_cov + a_idle
        p = (a_cov / t * 100) if t else 0.0
        bg = f"background:{P['hi']};" if strong else ""
        fw = "800" if strong else "600"
        return (f"<div style='display:grid;grid-template-columns:1.05fr 1fr 1fr 1fr 0.62fr;gap:4px;"
                f"padding:6px 8px;{bg}border-top:1px solid {P['line']};font-size:12.5px;"
                f"font-variant-numeric:tabular-nums'>"
                f"<div style='font-weight:{fw};color:{P['ink']}'>{name}</div>"
                f"<div style='text-align:right;color:{P['green']}'>{_m(a_cov)}</div>"
                f"<div style='text-align:right;color:{P['amber']}'>{_m(a_idle)}</div>"
                f"<div style='text-align:right;color:{P['ink']}'>{_m(t)}</div>"
                f"<div style='text-align:right;color:{P['mut']}'>{p:.0f}%</div></div>")
    thead = (f"<div style='display:grid;grid-template-columns:1.05fr 1fr 1fr 1fr 0.62fr;gap:4px;"
             f"padding:4px 8px;font-size:10px;letter-spacing:.04em;text-transform:uppercase;"
             f"color:{P['mut']};font-weight:700'>"
             f"<div>Account</div><div style='text-align:right'>Working</div>"
             f"<div style='text-align:right'>Idle</div><div style='text-align:right'>Total</div>"
             f"<div style='text-align:right'>%</div></div>")
    table = (thead + arow("IRA", accs["IRA"]["cov"], accs["IRA"]["idle"])
             + arow("LLC", accs["LLC"]["cov"], accs["LLC"]["idle"])
             + arow("Combined", cov, idle, strong=True))

    # Per-stock idle list (what's waiting), biggest first, per account
    def idle_line(name):
        items = sorted(accs[name]["items"].items(), key=lambda x: -x[1])
        if not items:
            return ""
        chips = " · ".join(f"<b style='color:{P['ink']}'>{s}</b> {_m(v)}" for s, v in items)
        return (f"<div style='font-size:11.5px;color:{P['mut']};margin-top:5px'>"
                f"<span style='color:{P['amber']};font-weight:700'>{name} idle</span> &nbsp;{chips}</div>")
    idle_detail = idle_line("IRA") + idle_line("LLC")

    ladder = (f"<div style='font-size:12px;color:{P['mut']};margin-top:9px;"
              f"border-top:1px dashed {P['line']};padding-top:8px'>"
              f"⅓ ladder ≈ <b style='color:{P['ink']}'>{_m(idle / 3)}</b>/week to redeploy all idle over 3 weeks</div>")

    body = hero + bar + f"<div style='margin-top:10px'>{table}</div>" + idle_detail + ladder
    return f"<div class='ck-card ck-fcard'>{tag}{body}</div>"


_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


@st.cache_data(ttl=900, show_spinner=False)
def _index_monthly_pct() -> dict:
    """SPY & QQQ month-over-month % returns straight from Yahoo (month-end close vs the
    prior month-end). The sheet's SPY/QQQ cells are live GOOGLEFINANCE formulas that do
    NOT evaluate in the public CSV export the app reads, so we source the indexes directly.
    Returns {(year, month): {"SPY": pct, "QQQ": pct}}."""
    out: dict = {}
    for sym in ("SPY", "QQQ"):
        try:
            h = yahoo.get_history(sym, period="3y", interval="1d")
            if h is None or getattr(h, "empty", True) or "Close" not in h:
                continue
            m = h["Close"].resample("ME").last().dropna()   # month-end closes
            for ts, v in (m.pct_change() * 100).items():
                if v == v:                                   # skip the leading NaN
                    out.setdefault((ts.year, ts.month), {})[sym] = float(v)
        except Exception:
            continue
    return out


def _perf_grid(mdf, P: dict, year: int) -> str:
    """Performance for one year — IRA/LLC/SPY/QQQ rows, a FIXED Jan…Dec column set so both
    year cards align for easy comparison (months with no data show —)."""
    tag = _btag(f"📈 PERFORMANCE {year}", "Monthly Return · $ · vs Indexes", P)
    if mdf is None or getattr(mdf, "empty", True):
        return f"<div class='ck-card ck-fcard'>{tag}<div class='ck-sub'>No performance data.</div></div>"
    recs = {rr["date"].month: rr for rr in mdf.to_dict("records") if rr["date"].year == year}
    if not recs:
        return f"<div class='ck-card ck-fcard'>{tag}<div class='ck-sub'>No {year} data.</div></div>"

    def pc(end, start):
        if not start or not end:
            return None
        r = (float(end) / float(start) - 1) * 100
        return r if r == r else None                   # drop nan (missing SPY/QQQ fetch)

    def vals(rr, endk, startk, combined):
        if combined:                                   # Total row = IRA + LLC
            return ((rr.get("IRA") or 0) + (rr.get("LLC") or 0),
                    (rr.get("ira_start") or 0) + (rr.get("llc_start") or 0))
        return rr.get(endk), rr.get(startk)

    def cell(v, amt_s, cc, extra=""):
        if v is None:
            return f"<div class='ck-pcell {extra}'><span class='ck-pv' style='color:{P['mut']}'>—</span></div>"
        amt_html = f"<span class='ck-pa'>{amt_s}</span>" if amt_s else ""
        return (f"<div class='ck-pcell {extra}'><span class='ck-pv' style='color:{cc}'>{v:+.1f}%</span>"
                f"{amt_html}</div>")

    # name, color, endk, startk, combined, is_index (index rows show % only — no $ meaning)
    series = [("IRA", P["blue"], "IRA", "ira_start", False, False),
              ("LLC", P["purple"], "LLC", "llc_start", False, False),
              ("Total", P["ink"], None, None, True, False),
              ("SPY", P["mid"], "SPY", "spy_start", False, True),
              ("QQQ", P["mid"], "QQQ", "qqq_start", False, True)]
    cells = ("<div class='ck-fh ck-fhl'>Series</div>"
             + "".join(f"<div class='ck-fh'>{m}</div>" for m in reversed(_MONTHS))
             + "<div class='ck-fh ck-khf'>Total</div>")
    lm = max(recs)
    idx = _index_monthly_pct()                             # SPY/QQQ from Yahoo (sheet cells don't export)
    for name, col, endk, startk, combined, is_index in series:
        trow = "ck-prow-tot" if combined else ""
        cells += f"<div class='ck-fa {trow}' style='color:{col}'>{name}</div>"
        for mi in range(12, 0, -1):
            if is_index:                                   # SPY / QQQ — % only, from Yahoo
                v = idx.get((year, mi), {}).get(name)
                cc = P["green"] if (v or 0) >= 0 else P["red"]
                cells += cell(v, "", cc, trow)
                continue
            rr = recs.get(mi)
            if not rr:
                cells += cell(None, "", "", trow)
                continue
            e, s = vals(rr, endk, startk, combined)
            v = pc(e, s)
            cc = P["green"] if (v or 0) >= 0 else P["red"]
            ch = (e - s) if (e is not None and s is not None) else None
            amt = "" if (ch is None or ch != ch) else (f"+{ck._mk(ch)}" if ch >= 0 else ck._mk(ch))
            cells += cell(v, amt, cc, trow)
        # Year total — accounts: point-to-point (Jan start → latest end), $ change YTD.
        #              indexes: compound the year's monthly returns (no $).
        if is_index:
            factor, any_m = 1.0, False
            for mi in range(1, 13):
                mv = idx.get((year, mi), {}).get(name)
                if mv is not None:
                    factor *= 1 + mv / 100
                    any_m = True
            tv = (factor - 1) * 100 if any_m else None
            tc = P["green"] if (tv or 0) >= 0 else P["red"]
            cells += cell(tv, "", tc, f"ck-ptot {trow}")
        elif 1 in recs:
            _, bs = vals(recs[1], endk, startk, combined)
            ce, _ = vals(recs[lm], endk, startk, combined)
            tv = pc(ce, bs)
            tc = P["green"] if (tv or 0) >= 0 else P["red"]
            ch = (ce - bs) if (ce is not None and bs is not None) else None
            amt = "" if (ch is None or ch != ch) else (f"+{ck._mk(ch)}" if ch >= 0 else ck._mk(ch))
            cells += cell(tv, amt, tc, f"ck-ptot {trow}")
        else:
            cells += cell(None, "", "", f"ck-ptot {trow}")
    return (f"<div class='ck-card ck-fcard'>{tag}"
            f"<div class='ck-pgw'><div class='ck-pgrid' "
            f"style='grid-template-columns:auto repeat(12,minmax(40px,1fr)) minmax(54px,1fr)'>"
            f"{cells}</div></div></div>")


def _total_acct(I: dict, L: dict) -> dict:
    ks = ["cap", "wcap", "vtgt", "cih", "dep", "csp", "cc", "leap", "rtd", "brkgap", "leapgap", "itm", "ccotm"]
    T = {k: (I.get(k) or 0) + (L.get(k) or 0) for k in ks}
    w = T["wcap"] or 0
    T["ccbrk"] = ((T["cc"] + T["itm"]) / w) if w else 0.0
    T["cspitm"] = (T["itm"] / w) if w else 0.0
    return T


def _wheel_grid(r: dict, P: dict) -> str:
    """Wheel-capital breakdown — IRA/LLC/Total as rows, Capital…Ready-to-Deploy as columns ($ + %)."""
    accts = [("IRA", r["ira"]), ("LLC", r["llc"]), ("Total", _total_acct(r["ira"], r["llc"]))]
    metrics = [("Capital", "wcap", "cap"), ("VIX Target", "vtgt", "wcap"),
               ("Cash in Hand", "cih", "wcap"), ("Deployed", "dep", "wcap"),
               ("CSP", "csp", "wcap"), ("CC", "cc", "wcap"),
               ("LEAP", "leap", "wcap"), ("Ready to Deploy", "rtd", "wcap")]
    cells = ("<div class='ck-fh ck-fhl'>Account</div>"
             + "".join(f"<div class='ck-fh'>{m[0]}</div>" for m in metrics))
    for name, a in accts:
        cells += f"<div class='ck-fa'>{name}</div>"
        for lbl, key, base in metrics:
            hi = key == "rtd"
            amt = a.get(key) or 0
            b = a.get(base) or 0
            pct = (amt / b * 100) if b else 0
            cells += (f"<div class='{'ck-wc-hi' if hi else 'ck-wc'}'>"
                      f"<span class='ck-wca'>{_m(amt)}</span>"
                      f"<span class='ck-wcp'>{pct:.1f}%</span></div>")
    return (f"<div class='ck-card ck-fcard'>{_btag('💰 WHEEL CAPITAL', '$ · % · IRA / LLC / Total', P)}"
            f"<div class='ck-wgrid'>{cells}</div></div>")


def _acct_card(name: str, a: dict, accent: str, P: dict) -> str:
    """One account column: the Wheel-capital breakdown + the Focus-matrix gates, $ + %."""
    wcap = a.get("wcap") or 1
    cap = a.get("cap") or wcap
    ink, mut, g = P["ink"], P["mut"], P["green"]

    def pc(v):
        return f"{(v or 0) / wcap * 100:.1f}%" if wcap else "—"

    ccb = (a.get("ccbrk") or 0) * 100
    bc = g if ccb < 25 else P["amber"] if ccb < 30 else P["orange"] if ccb < 35 else P["red"]
    lg = a.get("leapgap", 0)
    rows = [
        ("Capital", _m(a.get("wcap")), ink, f"{wcap / cap * 100:.1f}%", mut),
        ("VIX Target", _m(a.get("vtgt")), ink, pc(a.get("vtgt")), mut),
        ("Cash in Hand", _m(a.get("cih")), ink, pc(a.get("cih")), mut),
        ("Deployed", _m(a.get("dep")), ink, pc(a.get("dep")), mut),
        ("CSP", _m(a.get("csp")), ink, pc(a.get("csp")), mut),
        ("CC", _m(a.get("cc")), ink, pc(a.get("cc")), mut),
        ("LEAP", _m(a.get("leap")), ink, pc(a.get("leap")), mut),
        ("SEP", None, None, None, None),
        ("Ready / CSP Gap", _m(a.get("rtd")), g, pc(a.get("rtd")), g),
        ("Speedometer", f"{ccb:.1f}%", bc, "", mut),
        ("Freeze Gap", _m(a.get("brkgap")), g, "", mut),
        ("%CSP ITM", f"{(a.get('cspitm') or 0) * 100:.1f}%", ink, "", mut),
        ("LEAP Gap", _m(lg), g if lg >= 0 else P["red"], "", mut),
    ]
    cells = ""
    for lbl, val, vc, pct, pcc in rows:
        if val is None:
            cells += "<div class='ck-asep'></div>"
            continue
        cells += (f"<div class='ck-al'>{lbl}</div>"
                  f"<div class='ck-av' style='color:{vc}'>{val}</div>"
                  f"<div class='ck-ap' style='color:{pcc}'>{pct}</div>")
    badge = (f"<span class='ck-tag' style='color:{accent};background:{accent}22;"
             f"border:1px solid {accent}66'>{name}</span>")
    return (f"<div class='ck-card ck-acard'>"
            f"<div class='ck-chead'><div class='ck-acct'>{badge}"
            f"<span class='ck-sub'>capital · gates</span></div></div>"
            f"<div class='ck-agrid'>{cells}</div></div>")


def _extra_css(P: dict) -> str:
    return f"""<style>
.ck-temoji{{font-size:1.18em;line-height:1;vertical-align:-0.06em}}
.ck-idx{{display:flex;flex-direction:column;gap:3px;justify-content:center;padding-left:4px}}
.ck-ichip{{display:flex;align-items:baseline;gap:6px;line-height:1}}
.ck-il{{font-size:10.5px;letter-spacing:.1em;text-transform:uppercase;color:{P['mut']};font-weight:700;min-width:30px}}
.ck-iv{{font-size:14.5px;font-weight:700;font-variant-numeric:tabular-nums;letter-spacing:-.01em}}
.ck-ifut{{font-size:8px;font-weight:700;letter-spacing:.03em;color:{P['amber']};background:{P['amber']}22;padding:0 3px;border-radius:3px;margin-left:4px;vertical-align:1px}}
.ck-arow{{display:grid;grid-template-columns:1fr 1fr 1fr;gap:11px;margin-bottom:14px;align-items:start}}
.ck-fcard{{padding:10px 15px 12px;margin-bottom:14px}}
.ck-fgrid{{display:grid;grid-template-columns:auto repeat(6,1fr);gap:1px;background:{P['line']};
  border:1px solid {P['line']};border-radius:8px;overflow:hidden;margin-top:8px}}
.ck-fh{{font-size:11px;text-transform:uppercase;letter-spacing:.04em;color:{P['mid']};font-weight:700;
  line-height:1.1;text-align:center;padding:6px 8px;background:{P['plo']}}}
.ck-fhl{{text-align:left}}
.ck-fa{{font-weight:700;font-size:13.5px;line-height:1.1;padding:4px 11px;text-align:left;
  background:{P['plo']};color:{P['ink']}}}
.ck-fg{{text-align:center;padding:8px 8px;font-family:'IBM Plex Mono',ui-monospace,monospace;
  font-weight:700;font-size:12px;line-height:1.1;background:{P['green']}22;color:{P['green']}}}
.ck-fn{{text-align:center;padding:8px 8px;font-family:'IBM Plex Mono',ui-monospace,monospace;
  font-weight:700;font-size:12px;line-height:1.1;background:{P['phi']};color:{P['ink']}}}
.ck-fr{{text-align:center;padding:8px 8px;font-family:'IBM Plex Mono',ui-monospace,monospace;
  font-weight:700;font-size:12px;line-height:1.1;background:{P['red']}26;color:{P['red']}}}
.ck-wgrid{{display:grid;grid-template-columns:auto repeat(8,1fr);gap:1px;background:{P['line']};
  border:1px solid {P['line']};border-radius:8px;overflow:hidden;margin-top:8px}}
.ck-sgw{{overflow-x:auto;overflow-y:hidden;margin-top:8px;border:1px solid {P['line']};
  border-radius:8px;-webkit-overflow-scrolling:touch}}
.ck-sgrid{{display:grid;grid-template-columns:minmax(52px,auto) repeat(9,minmax(76px,1fr));gap:1px;
  background:{P['line']};min-width:100%}}
.ck-pgw{{overflow-x:auto;overflow-y:hidden;margin-top:8px;border:1px solid {P['line']};
  border-radius:8px;-webkit-overflow-scrolling:touch}}
.ck-pgrid{{display:grid;gap:1px;background:{P['line']};min-width:100%}}
.ck-pcell{{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:1px;
  padding:4px 3px;font-family:'IBM Plex Mono',ui-monospace,monospace;background:{P['phi']};
  line-height:1.1;white-space:nowrap}}
.ck-pv{{font-size:12.5px;font-weight:700;line-height:1.1}}
.ck-pa{{font-size:10px;font-weight:600;line-height:1;color:{P['subv']}}}
.ck-ptot{{background:{P['glow']}!important}}
.ck-ptot .ck-pv{{font-weight:800;font-size:13px}}
.ck-pcell.ck-prow-tot{{background:{P['plo']}}}
.ck-fa.ck-prow-tot{{font-weight:800}}
.ck-khf{{color:{P['ink']}!important;font-weight:800!important;
  background:linear-gradient(rgba(0,0,0,.07),rgba(0,0,0,.07)),{P['plo']}!important}}
.ck-kcell{{background:linear-gradient(rgba(0,0,0,.06),rgba(0,0,0,.06)),{P['phi']}!important}}
.ck-rbadge{{display:inline-flex;align-items:center;justify-content:center;padding:3px 12px;border-radius:7px;
  color:#0c1116;line-height:1.15}}
.ck-rbadge b{{font-family:'IBM Plex Mono',ui-monospace,monospace;font-size:13.5px;font-weight:800}}
.ck-rpct{{font-family:'IBM Plex Mono',ui-monospace,monospace;font-size:11px;font-weight:700;margin-top:2px}}
.ck-wc,.ck-wc-hi{{display:flex;flex-direction:column;align-items:center;gap:1px;padding:4px 6px;background:{P['phi']}}}
.ck-wc-hi{{background:{P['green']}22}}
.ck-wca{{font-family:'IBM Plex Mono',ui-monospace,monospace;font-size:13px;font-weight:500;color:{P['ink']};line-height:1.15}}
.ck-wcp{{font-family:'IBM Plex Mono',ui-monospace,monospace;font-size:11px;font-weight:600;color:{P['subv']};line-height:1.15}}
.ck-wc-hi .ck-wca,.ck-wc-hi .ck-wcp{{color:{P['green']}}}
.ck-acard{{padding:10px 15px 11px}}
.ck-agrid{{display:grid;grid-template-columns:1fr auto auto;column-gap:14px;margin-top:6px}}
.ck-al{{font-size:11.5px;font-weight:600;color:{P['ink']};line-height:1.1;padding:2.5px 0}}
.ck-av{{font-family:'IBM Plex Mono',ui-monospace,monospace;font-size:12px;font-weight:700;
  text-align:right;line-height:1.1;padding:2.5px 0}}
.ck-ap{{font-family:'IBM Plex Mono',ui-monospace,monospace;font-size:11px;font-weight:600;
  text-align:right;line-height:1.1;padding:2.5px 0;min-width:44px}}
.ck-asep{{grid-column:1/-1;height:1px;background:{P['line']};margin:4px 0}}
@media (max-width:820px){{.ck-arow{{grid-template-columns:1fr}}}}
.ck-brow2{{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-bottom:14px;align-items:start}}
.ck-salloc{{display:grid;grid-template-columns:auto 1fr 1fr;gap:1px;background:{P['line']};
  border:1px solid {P['line']};border-radius:8px;overflow:hidden;margin-top:8px}}
.ck-ac{{font-family:'IBM Plex Mono',ui-monospace,monospace;font-size:13px;font-weight:500;text-align:center;
  padding:5px 7px;background:{P['phi']};color:{P['ink']};line-height:1.15;white-space:nowrap}}
.ck-xgw{{overflow-x:auto;overflow-y:hidden;margin-top:8px;border:1px solid {P['line']};
  border-radius:8px;-webkit-overflow-scrolling:touch}}
.ck-xgrid{{display:grid;gap:1px;background:{P['line']};min-width:100%;
  grid-template-columns:minmax(56px,auto) auto auto auto minmax(64px,1.4fr) auto auto auto}}
.ck-xband{{grid-column:1/-1;background:{P['plo']};color:{P['mid']};font-weight:800;font-size:11px;
  letter-spacing:.06em;text-transform:uppercase;padding:5px 11px;line-height:1.1}}
.ck-xtot{{background:{P['glow']}!important;font-weight:800!important}}
.ck-xgrid .ck-fa{{padding:5px 8px;font-size:13.5px;white-space:nowrap}}
.ck-xgrid .ck-fh{{padding:5px 4px;white-space:nowrap}}
.ck-xgrid.ck-itmgrid{{grid-template-columns:minmax(44px,1.1fr) 0.7fr 0.7fr 0.9fr 0.9fr 0.55fr 1.3fr 0.8fr 1fr 0.9fr}}
.ck-mpct{{color:{P['mut']}!important;font-weight:600!important}}
.ck-exw{{overflow-x:auto;overflow-y:hidden;margin-top:8px;border:1px solid {P['line']};
  border-radius:8px;-webkit-overflow-scrolling:touch}}
.ck-ext{{min-width:100%;font-size:12px;font-variant-numeric:tabular-nums}}
.ck-exr{{display:grid;grid-template-columns:minmax(98px,1fr) 44px 82px 96px 64px 88px;
  align-items:center;border-bottom:1px solid {P['line']}}}
.ck-exr>div{{padding:5px 8px;white-space:nowrap}}
.ck-exn{{text-align:right;color:{P['ink']}}}
.ck-exmid{{color:{P['mid']}!important}}
.ck-exh>div{{font-size:10px;text-transform:uppercase;letter-spacing:.03em;color:{P['mut']};font-weight:700}}
.ck-exg{{border:0}}
.ck-exsum{{cursor:pointer;list-style:none;background:{P['phi']}}}
.ck-exsum::-webkit-details-marker{{display:none}}
.ck-exsum .ck-exlbl{{font-weight:700;color:{P['ink']}}}
.ck-exsum .ck-exlbl::before{{content:'▸';display:inline-block;width:11px;color:{P['mut']};font-size:9px;margin-right:3px}}
details[open]>.ck-exsum .ck-exlbl::before{{content:'▾'}}
.ck-exstk{{background:{P['plo']}}}
.ck-col{{border:0}}
.ck-colsum{{cursor:pointer;list-style:none;outline:none;position:relative;padding-right:26px}}
.ck-colsum::-webkit-details-marker{{display:none}}
.ck-colhint{{display:block;margin-top:4px;font-size:11.5px;font-weight:700;color:{P['mut']}}}
.ck-colmk{{position:absolute;right:2px;top:4px}}
.ck-colmk::before{{content:'▸';color:{P['mut']};font-size:12px;font-weight:800}}
details.ck-col[open]>.ck-colsum .ck-colmk::before{{content:'▾'}}
details.ck-col[open]>.ck-colsum .ck-colhint{{display:none}}
.ck-colbody{{margin-top:8px}}
.ck-exstk .ck-exlbl{{padding-left:24px;color:{P['mid']};font-size:11.5px}}
.ck-extot{{background:{P['glow']};font-weight:800;border-bottom:0}}
.ck-extot .ck-exlbl{{color:{P['ink']}}}
.ck-bcard .ck-chead,.ck-brkcard .ck-chead{{margin-bottom:2px}}
@media (max-width:820px){{.ck-brow2{{grid-template-columns:1fr}}}}
.ck-brow3{{display:grid;grid-template-columns:1.15fr 1fr .9fr;gap:12px;margin-bottom:14px;align-items:start}}
@media (max-width:820px){{.ck-brow3{{grid-template-columns:1fr}}}}
.ck-caw{{overflow-x:auto;overflow-y:hidden;margin-top:8px;border:1px solid {P['line']};
  border-radius:8px;-webkit-overflow-scrolling:touch}}
.ck-ca-grid{{display:grid;grid-template-columns:minmax(52px,1fr) auto auto auto auto auto;gap:1px;
  background:{P['line']};min-width:100%}}
.ck-ca-s{{padding:4px 10px;background:{P['phi']};font-weight:700;font-size:13px;color:{P['ink']};white-space:nowrap}}
.ck-ca-p{{padding:4px 10px;background:{P['phi']};font-family:'IBM Plex Mono',ui-monospace,monospace;
  font-size:13px;text-align:right;white-space:nowrap}}
.ck-ca-h{{font-size:10px!important;text-transform:uppercase;letter-spacing:.03em;
  color:{P['mut']}!important;font-weight:700!important;font-family:inherit!important}}
.ck-ca-mid{{color:{P['mid']}}}
.ck-ca-tot{{background:{P['glow']}!important;font-weight:800!important;color:{P['ink']}}}
.ck-brow{{display:grid;grid-template-columns:1.5fr 1.55fr 1.35fr;gap:11px;margin-bottom:14px;align-items:stretch}}
.ck-bgrow2{{display:grid;grid-template-columns:repeat(2,1fr);gap:6px;margin-top:4px;align-items:end}}
.ck-gm .ck-gz{{font-size:12px}}
.ck-gm .ck-gz span{{font-size:11px!important;font-weight:600!important;color:{P['subv']}!important;font-family:'IBM Plex Sans',system-ui,sans-serif!important}}
.ck-seg{{color:#0c1116!important}}
.ck-sd{{opacity:1!important;color:#0c1116!important}}
.ck-goalcard,.ck-brkcard{{padding:7px 14px 7px}}
.ck-grow{{padding:9px 0 7px}}
.ck-grow + .ck-grow{{border-top:1px solid {P['lsoft']}}}
.ck-pcard2{{padding:11px 13px 12px;display:flex;flex-direction:column}}
.ck-p2head{{display:flex;justify-content:space-between;align-items:flex-start;gap:6px}}
.ck-p2label{{font-size:9.5px;font-weight:700;letter-spacing:.07em;text-transform:uppercase;color:{P['mid']}}}
.ck-p2icon{{width:26px;height:26px;flex:none;border-radius:8px;display:flex;align-items:center;
  justify-content:center;font-size:13px;background:{P['gold']}1e;border:1px solid {P['gold']}44}}
.ck-p2val{{margin-top:5px;font-family:'IBM Plex Mono',monospace;font-size:19px;font-weight:700;color:{P['gold']}}}
.ck-p2val span{{color:{P['subv']};font-size:12.5px;font-weight:600}}
.ck-p2rate{{display:flex;justify-content:flex-end;align-items:baseline;margin-top:auto;padding-top:8px;
  font-family:'IBM Plex Mono',monospace;font-size:10.5px;font-weight:700}}
.ck-p2track{{height:7px;border-radius:6px;background:{P['track']};border:1px solid {P['lsoft']};
  overflow:hidden;margin-top:4px}}
.ck-p2fill{{height:100%;border-radius:6px;background:linear-gradient(90deg,#e8893a,{P['gold']},{P['green']})}}
.ck-bgrow{{display:grid;grid-template-columns:repeat(3,1fr);gap:6px;margin-top:4px;align-items:end}}
.ck-bg{{display:flex;flex-direction:column;align-items:center;gap:0}}
.ck-bglabel{{font-size:10px;font-weight:700;letter-spacing:.05em;color:{P['mid']};margin-bottom:0}}
.ck-brkcard .ck-bg svg{{max-width:120px!important}}
.ck-brkcard .ck-gv{{font-size:16px;margin-top:-2px;line-height:1.1;font-weight:700}}
.ck-brkcard .ck-gz{{font-size:11px;font-weight:700;margin-top:2px;line-height:1.1;
  font-family:'IBM Plex Mono',ui-monospace,monospace}}
.ck-brkcard .ck-gz span{{color:{P['mut']};font-weight:600;font-size:8px;font-family:'IBM Plex Sans',system-ui,sans-serif}}
.ck-brkcard .ck-bglabel{{line-height:1.1}}
@media (max-width:820px){{.ck-brow{{grid-template-columns:1fr}}}}
.ck-bcard{{padding:7px 14px 7px;margin-bottom:14px}}
.ck-mgrid{{display:grid;grid-template-columns:auto 1fr 1fr 1fr;column-gap:14px;margin-top:6px}}
.ck-mh{{font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:{P['mut']};font-weight:700;
  line-height:1.1;text-align:right;padding:1px 0 4px;border-bottom:1px solid {P['line']}}}
.ck-mhl{{text-align:left}}
.ck-ml{{font-size:13.5px;font-weight:600;line-height:1.1;color:{P['ink']};padding:1.5px 0;
  border-bottom:1px solid {P['lsoft']}}}
.ck-mv{{font-family:'IBM Plex Mono',ui-monospace,monospace;font-size:14px;font-weight:500;line-height:1.1;
  color:{P['ink']};text-align:right;padding:1.5px 0;border-bottom:1px solid {P['lsoft']}}}
.ck-mgrid > :nth-last-child(-n+4){{border-bottom:none}}
.ck-athrow{{color:#37b24d!important;font-weight:700!important}}
.ck-athup{{font-size:9px;font-weight:600;color:#37b24d;opacity:.85}}
.ck-athtrophy{{display:inline-block;animation:ck-athpulse 2.6s ease-in-out infinite}}
@keyframes ck-athpulse{{0%,78%,100%{{transform:scale(1);opacity:1}}
  84%{{transform:scale(1.45);opacity:.6}}90%{{transform:scale(1);opacity:1}}}}
@media (prefers-reduced-motion:reduce){{.ck-athtrophy{{animation:none}}}}
@media (prefers-reduced-motion:reduce){{.ck-athflash{{animation:none}}}}
.ck-btbl{{width:100%;border-collapse:collapse;margin-top:5px}}
.ck-btbl th{{font-size:9px!important;text-transform:uppercase;letter-spacing:.05em;color:{P['mut']};
  line-height:1.2!important;font-weight:700;text-align:right;padding:2px 10px 3px!important;
  border-bottom:1px solid {P['line']};white-space:nowrap}}
.ck-btbl th:first-child{{text-align:left}}
.ck-btbl td{{font-family:'IBM Plex Mono',ui-monospace,monospace;font-size:12px!important;font-weight:700;
  line-height:1.2!important;text-align:right;padding:2.5px 10px!important;border-bottom:1px solid {P['lsoft']};
  white-space:nowrap;color:{P['ink']}}}
.ck-btbl tbody tr:last-child td{{border-bottom:none}}
.ck-btl{{text-align:left!important;color:{P['ink']}!important;
  font-family:'IBM Plex Sans',system-ui,sans-serif!important;font-weight:600!important}}
.ck-wamt{{font-size:13.5px;font-weight:700}}
.ck-wpct{{font-size:10.5px;font-weight:600;margin-top:1px}}
.ck-wrtd td{{background:{P['green']}14}}
.ck-mtot td{{border-top:1px solid {P['line']};font-weight:800}}
@media (max-width:640px){{.ck-btbl th,.ck-btbl td{{padding:5px 7px;font-size:11.5px}}}}
</style>"""


def _index_chips(P: dict) -> str:
    """SPY & QQQ chips for the VIX strip — the ETF's live % during cash hours,
    the index future (ES=F / NQ=F) % when the market is closed (marked ·fut)."""
    q = yahoo.index_quotes()
    if not q:
        return ""
    chips = ""
    for lbl in ("SPY", "QQQ"):
        d = q.get(lbl)
        if not d:
            continue
        chg = d.get("chg") or 0
        col = P["green"] if chg >= 0 else P["red"]
        tag = "<span class='ck-ifut'>fut</span>" if d.get("fut") else ""
        chips += (f"<div class='ck-ichip'><span class='ck-il'>{lbl}{tag}</span>"
                  f"<span class='ck-iv' style='color:{col}'>{chg * 100:+.2f}%</span></div>")
    return f"<div class='ck-idx'>{chips}</div>" if chips else ""


def _leap_alert(df, P: dict) -> str:
    """Top-of-Cockpit alert when any open LEAP is in the GREEN. The flip doctrine exits a
    LEAP at +10–15% (no time stop), so a profitable LEAP is a decision: ≥10% = exit zone,
    0–10% = watch. % gain = P/L ÷ cost (Cash Reserve holds the LEAP debit). Only green LEAPs
    show; if every LEAP is red the banner is hidden entirely."""
    od = engine._openrows(df)
    if od is None or getattr(od, "empty", True) or "Invest Type" not in od.columns:
        return ""
    if "Profit Loss" not in od.columns or "Cash Reserve" not in od.columns:
        return ""
    d = od[od["Invest Type"].astype(str).str.upper().str.contains("LEAP", na=False)].copy()
    if d.empty:
        return ""
    d["_pl"] = d["Profit Loss"].map(engine._money)
    d["_cost"] = d["Cash Reserve"].map(engine._money)
    g = (d.groupby([d["Stock"].astype(str).str.upper(), d["Account"].astype(str).str.upper()])
         .agg(pl=("_pl", "sum"), cost=("_cost", "sum")).reset_index())
    g.columns = ["stock", "acct", "pl", "cost"]
    g = g[g["pl"] >= 0]                                   # only LEAPs in the green
    if g.empty:
        return ""
    g = g.sort_values("pl", ascending=False)
    chips, exitzone = "", False
    for _, row in g.iterrows():
        pct = (row["pl"] / row["cost"] * 100) if row["cost"] else 0
        hot = pct >= 10                                  # flip doctrine exit band +10–15%
        exitzone = exitzone or hot
        col = P["green"] if hot else P["amber"]
        state = "EXIT ZONE" if hot else "watch"
        chips += (f"<span style='display:inline-flex;align-items:center;gap:7px;background:{col}22;"
                  f"border:1px solid {col}66;border-radius:7px;padding:3px 10px;margin:2px 7px 2px 0;"
                  f"font-size:12px;font-weight:700;color:{P['ink']}'>"
                  f"{row['stock']} <span style='color:{P['mut']};font-weight:600'>{row['acct']}</span> "
                  f"<span style='color:{col}'>{_m(row['pl'])} (+{pct:.1f}%)</span>"
                  f"<span style='color:{col};font-size:9px;text-transform:uppercase;letter-spacing:.04em'>"
                  f"{state}</span></span>")
    accent = P["green"] if exitzone else P["amber"]
    msg = ("exit zone — flip doctrine sells +10–15%, GTC-walk the exit"
           if exitzone else "green — watch for the +10–15% exit")
    return (f"<div class='ck-card' style='border-left:4px solid {accent};padding:9px 14px;margin-bottom:10px'>"
            f"<div style='font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:{P['mut']};"
            f"font-weight:800;margin-bottom:6px'>🚀 LEAP in profit · {msg}</div>{chips}</div>")


def _fg_arc_html(score: int, P: dict) -> str:
    """Compact CNN-style half-gauge for Fear & Greed — a conic-gradient ring split into the 5 zones
    with a rotated needle at the score. Pure CSS (Streamlit strips <svg>), mirrors the iPhone FGArc.
    CNN convention: fear = RED (left), greed = GREEN (right)."""
    zones = [(0, 25, "#dc2626"), (25, 45, "#f97316"), (45, 56, "#e3b23c"),
             (56, 75, "#4ade80"), (75, 100, "#16a34a")]
    s = max(0, min(100, score))
    zcol = next((c for lo, hi, c in zones if lo <= s < hi or (hi >= 100 and s >= lo)), P["mut"])
    rot = s / 100 * 180 - 90                                    # -90°=left(0) · 0°=top(50) · +90°=right(100)
    return (f"<span class='fga'>"
            f"<span class='fga-ring'></span>"
            f"<span class='fga-needle' style='transform:rotate({rot:.1f}deg)'></span>"
            f"<span class='fga-hub'></span>"
            f"<span class='fga-num' style='color:{zcol}'>{score}</span>"
            f"</span>")


def _market_snapshot_html(P: dict) -> str:
    """One-line market snapshot above the regime cards — SPY · QQQ day-change + the Fear & Greed
    index — mirroring the iPhone Market Regimes header (which the web was missing). SPY/QQQ
    up=green down=red; F&G follows this card's convention (fear=green=opportunity, greed=red)."""
    q = yahoo.index_quotes() or {}
    fg = yahoo.fear_greed()
    parts = []
    for lbl in ("SPY", "QQQ"):
        d = q.get(lbl)
        if not d:
            continue
        chg = d.get("chg") or 0
        col = P["green"] if chg >= 0 else P["red"]
        fut = "<span class='ms-fut'>fut</span>" if d.get("fut") else ""
        ah_html = ""
        if d.get("ah") is not None:
            ahv = d["ah"]
            ahc = P["green"] if ahv >= 0 else P["red"]
            ahlbl = "PRE" if d.get("ah_pre") else "AH"
            ah_html = (f"<span class='ms-ah'>{ahlbl} <span style='color:{ahc}'>"
                       f"{ahv * 100:+.2f}%</span></span>")
        parts.append(f"<span class='ms-item'><span class='ms-l'>{lbl}{fut}</span>"
                     f"<span class='ms-v' style='color:{col}'>{chg * 100:+.2f}%</span>{ah_html}</span>")
    if fg:
        s = fg["score"]
        parts.append(f"<span class='ms-item ms-fg'>{_fg_arc_html(s, P)}"
                     f"<span class='ms-fgl'>F&amp;G · {fg['rating']}</span></span>")
    if not parts:
        return ""
    row = "<span class='ms-div'></span>".join(parts)
    css = f"""<style>
.ms-bar{{display:flex;align-items:center;gap:16px;flex-wrap:wrap;margin:0 0 12px;padding:9px 15px;
background:{P['plo']};border:1px solid {P['line']};border-radius:12px}}
.ms-item{{display:flex;align-items:baseline;gap:7px}}
.ms-l{{font-size:12px;font-weight:800;color:{P['ink']}}}
.ms-v{{font-size:15px;font-weight:800;font-variant-numeric:tabular-nums}}
.ms-r{{font-size:11px;font-weight:700}}
.ms-fut{{font-size:8px;color:{P['mut']};margin-left:2px;vertical-align:super}}
.ms-ah{{font-size:9.5px;font-weight:700;color:{P['mut']};margin-left:5px;letter-spacing:.02em;font-variant-numeric:tabular-nums}}
.ms-div{{width:1px;height:20px;background:{P['line']};align-self:center}}
.ms-fg{{flex-direction:column;align-items:center;gap:0}}
.ms-fgl{{font-size:9px;font-weight:700;color:{P['mut']};letter-spacing:.02em;margin-top:1px}}
.fga{{position:relative;width:84px;height:58px;display:inline-block;overflow:hidden}}
.fga-ring{{position:absolute;top:0;left:0;width:84px;height:84px;border-radius:50%;
background:conic-gradient(from 270deg,#dc2626 0deg 45deg,#f97316 45deg 81deg,#e3b23c 81deg 100deg,#4ade80 100deg 135deg,#16a34a 135deg 180deg,transparent 180deg 360deg);
-webkit-mask:radial-gradient(circle 42px at 42px 42px,transparent 29px,#000 30px);
mask:radial-gradient(circle 42px at 42px 42px,transparent 29px,#000 30px)}}
.fga-needle{{position:absolute;left:41px;bottom:16px;width:2px;height:30px;border-radius:1px;
background:{P['ink']};transform-origin:bottom center}}
.fga-hub{{position:absolute;left:38px;bottom:13px;width:7px;height:7px;border-radius:50%;background:{P['ink']}}}
.fga-num{{position:absolute;left:0;right:0;bottom:0;text-align:center;font-size:15px;font-weight:800;
font-variant-numeric:tabular-nums}}
</style>"""
    return f"{css}<div class='ms-bar'>{row}</div>"


def _vol_board_html(c: dict, P: dict) -> str:
    """VIX · VXN · SMH-RV30 volatility regime cards from the VIXBoard tab (VIX drives the
    cash target; VXN training-only). Each card: value + day change, regime badge, its own 6-band scale
    with a needle, and the driver's cash-to-HOLD % (band range interpolated by where VIX sits in it)."""
    from services import gsheet
    vb = gsheet.vix_board() or {}
    idxs = vb.get("indices") or []
    if not idxs:
        return ""
    you = vb.get("you")
    text, mut, gold = c["text"], c["muted"], c["gold"]
    pos, neg, panel, border = c["pos"], c["neg"], c["panel"], c["border"]
    amber = c.get("amber", "#d97706")
    raised = c.get("raised", c.get("border_soft", border))
    cards = ""
    for ix in idxs:
        driver = ix["key"] == "VIX"
        bands, cur = ix["bands"], ix["cur"]
        b = bands[cur] if 0 <= cur < len(bands) else None
        val, chg = ix["value"], (ix["change"] or 0)
        chgcol = neg if chg >= 0 else pos                 # vol up = risk up
        tgt = f"{b['cmin'] * 100:.0f}–{b['cmax'] * 100:.0f}%" if b else "—"
        segs = ""
        for k, bd in enumerate(bands):
            lo, hi = bd["lo"], bd["hi"]
            rng = (f"&lt;{hi:.0f}" if lo == 0 else f"{lo:.0f}+" if hi == lo + 10 else f"{lo:.0f}–{hi:.0f}")
            on = " vb-on" if k == cur else ""
            segs += (f"<div class='vb-seg{on}' style='background:{bd['color']};color:{bd['on']}'>"
                     f"<span class='vb-sr'>{bd['short']}</span><span class='vb-sd'>{rng}</span></div>")
        frac = 0.5
        if b and val is not None and b["hi"] > b["lo"]:
            frac = min(1.0, max(0.0, (val - b["lo"]) / (b["hi"] - b["lo"])))
        left = (cur + frac) / max(len(bands), 1) * 100
        bcol = b["color"] if b else P.get("blue", "#3b82f6")
        valtxt = f"{val:.2f}" if val is not None else "—"
        # cash you SHOULD hold — band cash range interpolated by index position in its regime
        # range (band-low/calmer = cmax, band-high/more fear = cmin).
        hold = (b["cmax"] - frac * (b["cmax"] - b["cmin"])) if (b and val is not None) else None
        if driver and hold is not None:
            cashspan = (f"<span class='vb-cash'>HOLD <b style='color:{gold}'>{hold * 100:.1f}%</b>"
                        f" <span style='color:{mut}'>band {tgt}</span></span>")
        else:
            cashspan = f"<span class='vb-cash'>CASH <b style='color:{text}'>{tgt}</b></span>"
        cards += (f"<div class='vb-card' style='border-color:{gold if driver else border}'>"
                  f"<div class='vb-head'><span class='vb-key'>{ix['emoji']} {ix['key']}</span>"
                  f"<span class='vb-badge' style='color:{text};background:{bcol}33;border:1px solid {bcol}'>"
                  f"{ix['regime'].title()}</span></div>"
                  f"<div class='vb-sub'>{ix['universe']} · {'drives cash target' if driver else 'reference'}</div>"
                  f"<div class='vb-vrow'><span class='vb-val'>{valtxt}</span>"
                  f"<span class='vb-chg' style='color:{chgcol}'>{chg * 100:+.1f}%</span>"
                  f"{cashspan}</div>"
                  f"<div class='vb-strip'>{segs}<div class='vb-needle' style='left:{left:.1f}%'></div></div>"
                  f"{_regime_pop(ix, c)}</div>")
    css = f"""<style>
.vb-row{{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-bottom:14px}}
@media(max-width:900px){{.vb-row{{grid-template-columns:1fr}}}}
.vb-card{{position:relative;background:{panel};border:1px solid {border};border-radius:14px;padding:14px}}
.vb-head{{display:flex;align-items:center;justify-content:space-between;gap:8px}}
.vb-key{{font-size:15px;font-weight:800;color:{text}}}
.vb-badge{{font-size:10px;font-weight:800;padding:2px 8px;border-radius:6px;text-transform:uppercase;letter-spacing:.3px;white-space:nowrap}}
.vb-sub{{font-size:11px;color:{mut};margin:2px 0 9px}}
.vb-vrow{{display:flex;align-items:baseline;gap:8px;margin-bottom:9px;flex-wrap:wrap}}
.vb-val{{font-size:24px;font-weight:800;color:{text};font-variant-numeric:tabular-nums}}
.vb-chg{{font-size:12px;font-weight:700}}
.vb-cash{{margin-left:auto;font-size:11px;color:{mut};font-weight:700;white-space:nowrap}}
.vb-strip{{position:relative;display:flex;gap:2px}}
.vb-seg{{flex:1;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:1px;padding:4px 1px;border-radius:4px}}
.vb-seg.vb-on{{outline:2px solid {text};outline-offset:-2px}}
.vb-sr{{font-size:8.5px;font-weight:800;line-height:1.1}}
.vb-sd{{font-size:8px;font-weight:600;opacity:.85}}
.vb-needle{{position:absolute;top:-4px;width:2px;height:calc(100% + 8px);background:{text};transform:translateX(-50%)}}
.vb-pop{{margin-top:9px}}
.vb-pop>summary{{list-style:none;cursor:pointer;font-size:11px;font-weight:800;color:{gold};display:inline-flex;align-items:center;gap:4px;user-select:none}}
.vb-pop>summary::-webkit-details-marker{{display:none}}
.vb-pop>summary::after{{content:'▾';font-size:9px;opacity:.7}}
.vb-pop[open]>summary::after{{content:'▴'}}
.vb-pop>summary:hover{{text-decoration:underline}}
.vb-popbody{{position:absolute;left:12px;right:12px;top:calc(100% - 6px);z-index:60;background:{panel};border:1px solid {border};border-radius:10px;padding:10px;box-shadow:0 12px 32px rgba(0,0,0,.20)}}
.vp-tbl{{width:100%;border-collapse:collapse;font-size:12px;font-variant-numeric:tabular-nums}}
.vp-tbl th{{color:{mut};font-size:9px;font-weight:700;letter-spacing:.3px;text-transform:uppercase;padding:5px 8px;background:{raised};border-bottom:1px solid {border}}}
.vp-tbl th.l,.vp-tbl td:first-child{{text-align:left}}
.vp-tbl th.r,.vp-tbl td.r{{text-align:right}}
.vp-tbl td{{padding:6px 8px;border-bottom:1px solid {border};color:{text}}}
.vp-tbl tr.on td{{font-weight:800}}
.vp-dot{{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:6px;vertical-align:middle}}
.vp-note{{font-size:10px;color:{mut};margin-top:7px;line-height:1.5}}
</style>"""
    return f"{css}<div class='vb-row'>{cards}</div>"


def _regime_pop(ix: dict, c: dict) -> str:
    """Space-saving in-card popup: a tiny '💵 cash targets' link that floats the full
    Regime · Range · Cash Min · Cash Max table (current band lit) OVER the content on click.
    Pure HTML <details> — themed, no Streamlit widget, collapsed by default (zero footprint
    until opened). Mirrors the iPhone RegimeDetailSheet. Needs st.html (not st.markdown)."""
    text, mut = c["text"], c["muted"]
    cur = ix.get("cur", -1)
    th = "".join(f"<th class='{a}'>{h}</th>"
                 for h, a in [("Regime", "l"), ("Range", "r"), ("Cash Min", "r"), ("Cash Max", "r")])
    rows = ""
    for i, b in enumerate(ix["bands"]):
        on = " class='on'" if i == cur else ""
        lo, hi = b["lo"], b["hi"]
        rng = (f"&lt;{hi:.0f}" if lo == 0 else f"{lo:.0f}+" if hi == lo + 10 else f"{lo:.0f}–{hi:.0f}")
        bg = f" style='background:{b['color']}22'" if i == cur else ""
        rows += (f"<tr{on}{bg}><td><span class='vp-dot' style='background:{b['color']}'></span>"
                 f"{b['regime']}</td><td class='r'>{rng}</td><td class='r'>{b['cmin'] * 100:.0f}%</td>"
                 f"<td class='r'>{b['cmax'] * 100:.0f}%</td></tr>")
    note = ("Cash to HOLD by regime. Higher vol (more fear) → hold less, deploy into the fear. "
            "Driver (VIX) sets the portfolio cash target.")
    return (f"<details class='vb-pop'><summary>💵 cash targets</summary><div class='vb-popbody'>"
            f"<table class='vp-tbl'><thead><tr>{th}</tr></thead><tbody>{rows}</tbody></table>"
            f"<div class='vp-note'>{note}</div></div></details>")


def _portfolio_mix_card(df, r, P: dict) -> str:
    """⚖️ Portfolio Mix (40·40·20) — Mega/Growth/Spec share of WHEEL capital per scope
    (Total · IRA · LLC) vs the 40·40·20 gate. Target-centred bars: the centre line IS the
    target; the bar grows LEFT when under (room to add) and RIGHT when over. Colour = deploy
    headroom — green=room/ok · amber=at the line · red=over target or cap. Mirrors the iPhone card.
    Buckets from Invest Type: Core→Mega · Growth→Growth · Speculative/Scanner/Others→Spec."""
    tag = _btag("⚖️ PORTFOLIO MIX",
                "Mega · Growth · Spec vs 40·40·20 of wheel capital — next CSP gate", P)
    if df is None or getattr(df, "empty", True):
        return ""
    od = engine._openrows(df)
    if (od is None or getattr(od, "empty", True)
            or "Invest Type" not in od.columns or "Cash Reserve" not in od.columns):
        return ""
    d = od.copy()
    d["_stk"] = d["Stock"].astype(str).str.upper()
    d = d[~d["_stk"].isin(["", "NAN", "CASH", "VAULT"])]
    if d.empty:
        return ""
    d["_cash"] = d["Cash Reserve"].map(engine._money)
    d["_acct"] = d["Account"].astype(str).str.upper()
    d["_rank"] = d["Invest Type"].map(_itype_rank)

    def buckets(acct):                                      # acct None → IRA + LLC
        dd = d[d["_acct"].isin(["IRA", "LLC"])] if acct is None else d[d["_acct"] == acct]
        mega = float(dd[dd["_rank"] == 1]["_cash"].sum())
        growth = float(dd[dd["_rank"] == 2]["_cash"].sum())
        spec = float(dd[dd["_rank"].isin([3, 4, 5])]["_cash"].sum())
        return mega, growth, spec

    wcap = {"Total": (r["ira"].get("wcap") or 0) + (r["llc"].get("wcap") or 0),
            "IRA": r["ira"].get("wcap") or 0, "LLC": r["llc"].get("wcap") or 0}
    green, red = P["green"], P["red"]
    amber, ink, mut, line = P.get("amber", "#d97706"), P["ink"], P["mut"], P["line"]
    scopes = [("Total", None, ink), ("IRA", "IRA", P["blue"]), ("LLC", "LLC", P.get("purple", P["blue"]))]
    TOL = 3.0
    TGT = {"Mega": (40, "floor"), "Growth": (40, "target"), "Spec": (20, "cap")}

    def K(v):
        return f"${abs(v) / 1000:.1f}K"

    def status(kind, cur, target):
        if kind == "floor":
            return green
        if kind == "target":
            return red if cur > target + TOL else (green if cur < target - TOL else amber)
        return red if cur >= target else (amber if cur >= target - 1 else green)

    def gaptext(kind, cur, target, curd, wc):
        gap = target / 100 * wc - curd                      # + = room to add · − = over
        if kind == "floor":
            return f"+{K(gap)}" if gap > 1000 else "on target"
        if kind == "cap":
            return f"{K(-gap)} over" if gap < 0 else f"+{K(gap)}"
        if abs(cur - target) <= TOL:
            return "on target"
        return f"{K(-gap)} over" if gap < 0 else f"+{K(gap)}"

    blocks = ""
    for sname, acct, tint in scopes:
        wc = wcap[sname]
        if wc <= 0:
            continue
        mega, growth, spec = buckets(acct)
        dep = mega + growth + spec
        vals = {"Mega": mega, "Growth": growth, "Spec": spec}
        rows = ""
        for label in ("Mega", "Growth", "Spec"):
            target, kind = TGT[label]
            curd = vals[label]
            cur = curd / wc * 100 if wc else 0
            col = status(kind, cur, target)
            dev = cur - target
            frac = min(abs(dev) / 24, 1) * 50               # % of the half-bar
            side = "right:50%;" if dev < 0 else "left:50%;"
            rows += (f"<div class='pm-row'><span class='pm-lbl'>{label}</span>"
                     f"<span class='pm-bar'><span class='pm-base'></span>"
                     f"<span class='pm-fill' style='{side}width:{frac:.1f}%;background:{col}'></span>"
                     f"<span class='pm-ctr'></span></span>"
                     f"<span class='pm-val'><b style='color:{col}'>{cur:.0f}%</b> "
                     f"<span style='color:{col}'>{gaptext(kind, cur, target, curd, wc)}</span></span></div>")
        blocks += (f"<div class='pm-scope'><div class='pm-head'>"
                   f"<span class='pm-name' style='color:{tint}'>{sname}</span>"
                   f"<span class='pm-dep'>${dep:,.0f} deployed</span>"
                   f"<span class='pm-wheel' style='color:{tint}'>${wc:,.0f}</span>"
                   f"<span class='pm-wl'>wheel</span></div>{rows}</div>")

    legend = (f"<div class='pm-leg'><span><i style='background:{red}'></i>Over · trim/stop</span>"
              f"<span><i style='background:{amber}'></i>At the line</span>"
              f"<span><i style='background:{green}'></i>Room to add · OK</span></div>")
    css = f"""<style>
.pm-scope{{margin-bottom:13px}}
.pm-head{{display:flex;align-items:baseline;gap:7px;margin-bottom:7px}}
.pm-name{{font-size:15px;font-weight:800}}
.pm-dep{{font-size:11px;color:{mut};font-weight:600}}
.pm-wheel{{margin-left:auto;font-size:14px;font-weight:800}}
.pm-wl{{font-size:9px;color:{mut};font-weight:600}}
.pm-row{{display:flex;align-items:center;gap:10px;margin:6px 0}}
.pm-lbl{{width:54px;font-size:12px;font-weight:600;color:{mut}}}
.pm-bar{{position:relative;flex:1;height:16px}}
.pm-base{{position:absolute;left:0;right:0;top:7px;height:2px;background:{line};border-radius:1px}}
.pm-ctr{{position:absolute;left:50%;top:0;bottom:0;width:2px;background:{ink};transform:translateX(-50%)}}
.pm-fill{{position:absolute;top:4px;height:8px;border-radius:4px}}
.pm-val{{width:150px;text-align:right;font-size:12px;font-variant-numeric:tabular-nums;white-space:nowrap}}
.pm-val b{{font-size:14px}}
.pm-leg{{display:flex;gap:16px;flex-wrap:wrap;margin-top:4px}}
.pm-leg span{{display:inline-flex;align-items:center;gap:5px;font-size:10.5px;color:{mut}}}
.pm-leg i{{width:8px;height:8px;border-radius:2px;display:inline-block}}
</style>"""
    return f"<div class='ck-card'>{tag}{css}<div style='margin-top:8px'>{blocks}{legend}</div></div>"


def render(c: dict) -> None:
    # 📈 Stock chart popup: a ticker link sets ?chart=… → open it, then consume the param so
    # closing the dialog doesn't reopen it on the next rerun. (Reuses the Recovery/Scope chart.)
    _cs = st.query_params.get("chart")
    if _cs:
        st.query_params.pop("chart")
        from ui.pages.stock_scope import ticker_detail

        @st.dialog(f"📈 {_cs}", width="large")
        def _ck_chart_dialog():
            ticker_detail(c, _cs)
        _ck_chart_dialog()

    data = cc.board_data()
    if data is None:
        st.warning("Couldn't load the TradeLog tab.")
        return
    r, vix, vix_chg, trend = data["r"], data["vix"], data["vix_chg"], data["trend"]
    tdf = data.get("df")
    P = ck.LIGHT if ck._is_light(c.get("bg", "")) else ck.DARK
    # Actual cash in hand (free cash + vault) as % of capital — for the VIX marker's status badge.
    _capT = sum((a.get("cap") or 0) for a in (r["ira"], r["llc"]))
    _freeT = sum((a.get("cih") or 0) + (a.get("vault") or 0) for a in (r["ira"], r["llc"]))
    cash_pct = (_freeT / _capT * 100) if _capT else None
    try:
        mdf, _ = benchmark.monthly_df()
    except Exception:
        mdf = None
    _pd = _prem_dict(r.get("premium", []), ck._month_earned())
    _yrs = sorted(set(mdf["date"].dt.year), reverse=True) if (mdf is not None and not getattr(mdf, "empty", True)) else []
    _perf = "".join(_perf_grid(mdf, P, y) for y in _yrs)
    _perf_ytd_d = _perf_ytd(mdf, _dt.date.today().year)       # IRA/LLC YTD on the Performance basis
    # GOALS (v3.0 parity with iPhone — FrameworkTargets.portfolioAOR): all three goals derive from
    # live WHEEL capital (IRA+LLC, = total cap − vault) × Portfolio AOR. Rule 2.0: "30% of wheel
    # capital ÷ 52". Yearly = AOR × wheel cap; Monthly = /12; Weekly = /52. (Was: Wk/Mo = 1.5% of ATH
    # via monitor, Yr = ATH × 0.015 × 12; then briefly on TOTAL capital incl vault — fixed Dec 23.)
    # EARNED stays as-is — Wk/Mo premium collected; Yearly = actual portfolio YTD gain (not premium).
    _PORTFOLIO_AOR = config_store.get("goals", "annual_target_pct", 30) / 100.0   # from Config sheet (single source of truth); 30% default
    _wcapT = sum((a.get("wcap") or 0) for a in (r["ira"], r["llc"]))   # wheel capital = cap − vault
    _pd["wheel_cap"] = _wcapT                                           # for the GOALS subtitle
    if _wcapT > 0:
        _pd["yr_goal"] = _wcapT * _PORTFOLIO_AOR
        _pd["mo_goal"] = _wcapT * _PORTFOLIO_AOR / 12
        _pd["wk_goal"] = _wcapT * _PORTFOLIO_AOR / 52
    if _perf_ytd_d.get("ira") and _perf_ytd_d.get("llc"):
        _park = (data.get("ext") or {}).get("park_llc") or 0        # match THIS YEAR Wheel Total (+ park)
        _pd["yr_earned"] = ((_perf_ytd_d["ira"][1] + _perf_ytd_d["llc"][1])
                            - (_perf_ytd_d["ira"][0] + _perf_ytd_d["llc"][0]) + _park)

    band = r.get("band", 2)
    bdef = engine.BANDS[band] if 0 <= band < len(engine.BANDS) else engine.BANDS[2]
    up = str(trend).lower().startswith("up")               # kept for callers; no longer gates cash
    dmin, dmax = bdef[3] * 100, bdef[4] * 100              # single cash range per regime
    band_lbl, regime_name, regime_emoji = bdef[0], bdef[1], bdef[2]
    chg_col = P["red"] if vix_chg > 0 else P["green"]
    idx_block = _index_chips(P)
    fg = yahoo.fear_greed()
    cols = ["auto"]                                         # VIX now
    if idx_block:
        cols.append("auto")                                # SPY / QQQ chips
    fg_block = ""
    if fg:
        s = fg["score"]
        fgc = (P["red"] if s < 25 else P["amber"] if s < 45 else P["gold"] if s < 55
               else "#7cc47d" if s < 75 else P["green"])
        fg_block = ck._fg_gauge(s, fg["rating"], fgc, P)
        cols.append("auto")                                # Fear & Greed gauge
    cols += ["1fr", "auto"]                                # meter · regime
    vcols = " ".join(cols)
    _rcol = ck.BANDS[band][1] if 0 <= band < len(ck.BANDS) else P["blue"]   # regime badge (emoji + name)
    trend_badge = (f"<span class='ck-trend' style='color:{P['ink']};background:{_rcol}33;"
                   f"border:1px solid {_rcol}'>{regime_emoji} {regime_name}</span>")

    # Top block (market snapshot + regime cards) via st.html so each regime card's <details>
    # "💵 cash targets" popup survives verbatim (st.markdown mangles <details>). The popup is a
    # tiny in-card link that floats the cash-target table on click — space-saving, themed, no widget.
    html_top = f"""{ck._css(P)}{_extra_css(P)}
    <div class="ck-wrap">
      {_market_snapshot_html(P)}
      {_vol_board_html(c, P)}
    </div>"""
    st.html("\n".join(l.lstrip() for l in html_top.splitlines()))

    html = f"""
    <div class="ck-wrap">
      {_leap_alert(tdf, P)}
      <div class="ck-brow">
        {_money_card(r, P)}
        {_breaker_card(r, P, tdf, if_called=(st.query_params.get("spd") == "called"))}
        {_goalbar_card(_pd, P)}
      </div>
      {_summary_grid(r, P)}
      {_portfolio_card(r, data.get("ext"), P)}
      {_ytd_card(r, data.get("ext"), P, _perf_ytd_d)}
      {_perf}
      {_portfolio_mix_card(tdf, r, P)}
      {_cc_deploy_card(tdf, c)}
      <div class="ck-brow3">
        {_alloc_card(tdf, 'IRA', r['ira'], P)}
        {_alloc_card(tdf, 'LLC', r['llc'], P)}
        {_combined_alloc_card(tdf, r, P)}
      </div>
      <div class="ck-brow2">
        {_expiry_summary_card(tdf, 'LLC', c)}
        {_expiry_summary_card(tdf, 'IRA', c)}
      </div>
      {_price_moves_card(tdf, c)}
    </div>"""
    html = "\n".join(line.lstrip() for line in html.splitlines())
    st.markdown(html, unsafe_allow_html=True)

    # 🗓️ Positions by Expiry (combined book, open short options) — iPhone-parity card. Rendered via
    # st.html so its <details> drill + CSS come through verbatim.
    _pe = _positions_by_expiry_card(tdf, c)
    if _pe:
        st.html(_pe)

    # 📅 Premium Collection drill-down (Year → Month → Week → Account → Stock). Rendered with
    # st.html, not folded into the markdown above, so the <details> chevron tree and its CSS come
    # through verbatim (no markdown code-fence / LaTeX mangling).
    _pc = _premium_collection_card(c, tdf, mo_target=_pd.get("mo_goal", 0.0) or 0.0)
    if _pc:
        st.html(_pc)
