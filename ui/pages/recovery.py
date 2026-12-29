"""🛟 Recovery Tool — assigned-share piles (basis = strike − premium), with a suggested
covered call at a chosen delta + expiry. Mirrors the mobile Recovery page.

Chain feed: bulk CBOE (one request per symbol → real delta/IV/OI, ~15-min delayed),
falling back to RH live then yfinance. Delta is the feed's own, so the suggested strike is
exact; PREM is the bid/ask mark (CBOE delayed), so it lags the mobile RH live mark slightly.

Two tabs share the same priced piles:
  • Recovery    — the auto-strike result (ORIG · BE · CURRENT · suggested CC).
  • Exit Ladder — leg the exit out over weeks: bucket whole piles (or split a pile's
                  lots) into 1/3-weekly or 1/2-biweekly tranches, each filling toward
                  1/N of total committed capital (measured on ORIG strike or break-even)."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import streamlit as st

from services import gsheet, option_chain
from logic import csp_pricing
from logic import price_walls
from logic import reconcile as rc
from logic.market_calendar import market_expiry
from ui import state
from ui.rules_card import rules_card
from ui.pages.stock_scope import ticker_signals, signals_html


def _stock_link(stock: str, c: dict) -> str:
    """Stock name as a click target → opens its chart popup. Preserves the current
    query params (nav, theme) and just adds rec_chart so the page stays on Recovery."""
    from urllib.parse import urlencode
    params = {k: v for k, v in st.query_params.items() if k != "rec_chart"}
    params["rec_chart"] = stock
    return (f"<a href='?{urlencode(params)}' target='_self' "
            f"style='color:{c['text']};font-weight:800;text-decoration:none;"
            f"border-bottom:1px dotted {c['muted']};'>{stock}</a>")


def _show_chart(c: dict, ticker: str) -> None:
    """Rich ticker detail (iPhone-style: signal · chips · ranges · MA tiles · candles+BB · HM+20 ·
    RSI · MACD). Delegates to the shared Stock Scope `ticker_detail` so every popup matches."""
    from ui.pages.stock_scope import ticker_detail
    ticker_detail(c, ticker)


def _parse_date(x) -> date | None:
    """Parse a sheet date like 10/23/26, 10/23/2026 or 2026-10-23 → date (None if bad)."""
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


def _m2(v: float) -> str:
    return f"${v:,.2f}"


def _tint(hexc: str, a: float) -> str:
    """#rrggbb → rgba(...,a). Used for the 🎯 pick row wash so it tracks the theme accent
    (teal on Dark, blue on Grey) and stays visible on both backgrounds."""
    h = hexc.lstrip("#")
    try:
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        return f"rgba({r},{g},{b},{a})"
    except (ValueError, IndexError):
        return hexc


def _fridays(n: int = 10) -> list[date]:
    """The next `n` option-expiry Fridays, starting with this week's (or today if Friday)."""
    today = date.today()
    d = today + timedelta(days=(4 - today.weekday()) % 7)        # Mon=0 … Fri=4
    # roll each Friday back off market holidays (Christmas 12/25 → Thu 12/24)
    return [market_expiry(d + timedelta(days=7 * i)) for i in range(n)]


def _nearest_idx(dates: list[date], dte_target: int) -> int:
    today = date.today()
    return min(range(len(dates)), key=lambda i: abs((dates[i] - today).days - dte_target))


def _fri_label(d: date) -> str:
    return f"{d:%a %-m/%-d} · {(d - date.today()).days}d"


def _sell_px(r, use_last: bool, use_mid: bool = False) -> float:
    """Expected sell premium. Bid (default) = what you actually collect selling to open.
    Mid = (bid+mid)/2 blend (mid = mark clamped ≥ bid) — a step above bid, more optimistic.
    Falls back to last/mark only in the quote-less pass (illiquid strikes with no bid)."""
    bid = _num(r.get("bid"))
    if bid <= 0:
        return (_num(r.get("last")) or _num(r.get("mark"))) if use_last else 0.0
    if not use_mid:
        return bid
    mark = _num(r.get("mark"))
    mid = mark if mark >= bid else bid
    return (bid + mid) / 2


def _liquid(r, max_ratio: float = 2.5) -> bool:
    """Liquidity guard: a strike is sellable only if it has a real two-sided market. A deep-OTM strike
    on an illiquid / gapped name shows a junk quote (e.g. TSEM $210 bid 1.25 / ask 3.90, a 3× spread,
    and no live bid at all) — the mid/blend there is fantasy. Reject when ask > max_ratio × bid.
    A one-sided quote (bid but no ask) is kept — you can still sell at the bid."""
    bid = _num(r.get("bid"))
    if bid <= 0:
        return False
    ask = _num(r.get("ask"))
    return True if ask <= 0 else ask <= bid * max_ratio


@st.cache_data(ttl=120, show_spinner=False)
def _cc_suggest(stock: str, spot: float, target_delta: float, dte_target: int,
                max_aor: float = 0.0, cboe_first: bool = False, use_mid: bool = False,
                orig: float = 0.0) -> dict | None:
    """A ~target_delta covered call near `dte_target` days out: {strike, delta, prem, aor, dte}.

    `max_aor` (%, 0 = off) CAPS the annualized return: if the Δ-pick is richer, the strike steps
    further OTM (richest strike still ≤ cap) — less premium but MORE upside room for the recovery.
    EXCEPTION: once the Δ-pick's strike reaches `orig` (the original assigned strike), the cap is
    lifted — being called at/above full recovery is the goal, so a rich premium there is a WIN, not
    something to push away from."""
    if spot <= 0:
        return None
    # Bulk CBOE feed: ONE request returns the whole chain with REAL delta (no BS
    # estimate), fast. Falls back to RH/yfinance inside load_chain; the wide hi_band
    # only matters if it lands on RH (a 20Δ call on a high-IV name sits ~+26% OTM).
    # RH live FIRST (accurate prices; CBOE is ~15-min delayed and its stale spot inflates every
    # premium). RH greeks are intermittent → delta is BS-estimated below when absent. Band 0.45
    # covers a deeply-underwater pile's original strike while keeping the per-contract fetch quick.
    df = option_chain.load_chain(stock, max_dte=dte_target + 14,
                                 lo_band=0.05, hi_band=0.45, cboe_first=cboe_first)
    if df.empty or "type" not in df.columns:
        return None
    calls = df[df["type"] == "call"]
    if calls.empty:
        return None
    prev_close = _num(df["prev_close"].iloc[0]) if "prev_close" in df.columns else 0.0
    chg_pct = _num(df["chg_pct"].iloc[0]) if "chg_pct" in df.columns else 0.0
    # Pass 1 = BID ONLY (what you'd collect; a $0 bid is not writable, and a stale `last` there is a
    # fantasy premium). Pass 2 = fall back to last/mark, but ONLY when the WHOLE chain has no bids at
    # all (e.g. HOOD's CBOE snapshot came back quote-less) so a liquid name still shows something.
    dtes = sorted(calls["dte"].unique(), key=lambda d: abs(int(d) - dte_target))
    for use_last in (False, True):
        for d in dtes:
            best, best_diff, cands = None, 9e9, []
            for _, r in calls[calls["dte"] == d].iterrows():
                k = _num(r.get("strike")); dte = int(r.get("dte") or 0)
                if not use_last and not _liquid(r):                 # skip junk-spread / dead strikes
                    continue
                prem = _sell_px(r, use_last, use_mid)               # Bid (default) or (bid+mid)/2 blend
                if k <= 0 or prem <= 0 or dte <= 0:
                    continue
                cdelta = _num(r.get("delta"))                       # CBOE real call delta (positive)
                if cdelta <= 0:                                     # RH/yfinance have no delta → estimate it
                    pdelta = csp_pricing.bs_put_delta(spot, k, dte, r.get("iv"))
                    if pdelta is None:
                        continue
                    cdelta = pdelta + 1.0                           # put-call parity: Δcall = Δput + 1
                row = {"strike": k, "delta": cdelta, "prem": prem, "dte": dte,
                       "exp": str(r.get("expiry")), "approx": use_last,
                       "aor": csp_pricing.aor(prem, k, dte)}
                cands.append(row)
                diff = abs(cdelta - target_delta)
                if diff < best_diff:
                    best_diff = diff
                    best = row
            if best is not None:
                # AOR cap: if the Δ-pick is richer than max_aor, step further OTM for more upside —
                # richest strike still within the cap; if none qualify, the furthest OTM.
                # …BUT once the pick is at/above the ORIGINAL assigned strike, skip the cap: a rich
                # premium that gets you called at full recovery is a win, not an overshoot to avoid.
                above_orig = orig > 0 and best["strike"] >= orig - 1e-6
                if max_aor and not above_orig and best.get("aor") and best["aor"] > max_aor:
                    capped = [x for x in cands if x.get("aor") and x["aor"] <= max_aor]
                    best = (max(capped, key=lambda x: x["aor"]) if capped
                            else min(cands, key=lambda x: x.get("aor") or 9e9))
                best["prev_close"] = prev_close
                best["chg_pct"] = chg_pct
                return best
    return None


@st.cache_data(ttl=120, show_spinner=False)
def _call_wall(stock: str, max_dte: int, cboe_first: bool = False) -> float | None:
    """GEX call wall (resistance ceiling) for `stock` — the SAME engine the 🏛️ Price Wall page
    uses (logic.price_walls.analyze). Needs the FULL chain (the wall usually sits well above spot,
    outside the picker's ±band), so this pulls its own unbanded chain. None if unavailable."""
    try:
        chain = option_chain.load_chain(stock, max_dte=max_dte, cboe_first=cboe_first)
        data = price_walls.analyze(chain)
        cw = (data or {}).get("call_wall")
        s = cw.get("strike") if cw else None
        return float(s) if s else None
    except Exception:
        return None


def _cc_candidates(stock: str, spot: float, dte_target: int, cboe_first: bool = False,
                   use_mid: bool = False) -> list[dict]:
    """ALL call candidates near `dte_target` days out: [{strike, delta, prem, aor, dte, prev_close, chg_pct}].
    Same feed/pricing as _cc_suggest (bid = sellable), used by the Auto strike picker."""
    if spot <= 0:
        return []
    df = option_chain.load_chain(stock, max_dte=dte_target + 14,    # RH live first unless CBOE-only (fast)
                                 lo_band=0.05, hi_band=0.45, cboe_first=cboe_first)
    if df.empty or "type" not in df.columns:
        return []
    calls = df[df["type"] == "call"]
    if calls.empty:
        return []
    prev_close = _num(df["prev_close"].iloc[0]) if "prev_close" in df.columns else 0.0
    chg_pct = _num(df["chg_pct"].iloc[0]) if "chg_pct" in df.columns else 0.0
    # Pass 1 nearest expiry with writable (bid>0) strikes — skips empty new weeklies (DRAM Nov 16)
    # and stale single strikes. Pass 2 falls back to last/mark ONLY when NO expiry has any bid
    # (whole chain quote-less, e.g. HOOD) so a liquid name still yields candidates.
    dtes = sorted(calls["dte"].unique(), key=lambda d: abs(int(d) - dte_target))
    for use_last in (False, True):
        for d in dtes:
            out: list[dict] = []
            for _, r in calls[calls["dte"] == d].iterrows():
                k = _num(r.get("strike")); dte = int(r.get("dte") or 0)
                if not use_last and not _liquid(r):                 # skip junk-spread / dead strikes
                    continue
                prem = _sell_px(r, use_last, use_mid)               # Bid (default) or (bid+mid)/2 blend
                if k <= 0 or prem <= 0 or dte <= 0:
                    continue
                cdelta = _num(r.get("delta"))
                if cdelta <= 0:
                    pd_ = csp_pricing.bs_put_delta(spot, k, dte, r.get("iv"))
                    cdelta = (pd_ + 1.0) if pd_ is not None else 0.0
                out.append({"strike": k, "delta": cdelta, "prem": prem, "dte": dte,
                            "exp": str(r.get("expiry")), "approx": use_last,
                            "aor": csp_pricing.aor(prem, k, dte), "prev_close": prev_close, "chg_pct": chg_pct})
            if out:
                return out
    return []


def _auto_pick(cands: list[dict], orig: float, be: float, min_aor: float = 15.0,
               max_aor: float = 0.0) -> dict | None:
    """AUTO CC strike: the HIGHEST call strike ≤ orig whose AOR ≥ min_aor. Encodes the priority
    ladder — orig (full recovery) > break-even (no loss) > below-BE (small loss, keep income) —
    because the highest qualifying strike is always the least-loss one. None = HOLD (dead money).
    `max_aor` (%, 0 = off) also caps AOR so the pick isn't richer/closer-in than you want."""
    elig = [x for x in cands if x["strike"] <= orig + 1e-6 and (x["aor"] or 0) >= min_aor]
    if max_aor:                                  # drop strikes richer than the cap (keeps more upside)
        capped = [x for x in elig if (x["aor"] or 0) <= max_aor]
        elig = capped or elig                    # but never empty the list → fall back if all exceed
    if not elig:
        return None
    best = dict(max(elig, key=lambda x: x["strike"]))
    best["tier"] = ("orig" if best["strike"] >= orig - 1e-6
                    else "basis" if best["strike"] >= be else "below")
    return best


def _recovery_pdf(piles: list, pick, _reserve, wlabel: str, mode_lbl: str, pricing: str) -> bytes:
    """Recovery (covered-call) plan as a landscape PDF: economics tiles → per-expiry batches, each
    a positions table with a TOTAL row. Light theme for print. Mirrors the on-screen By-Expiry view."""
    from io import BytesIO
    from reportlab.lib.pagesizes import letter, landscape
    from reportlab.lib import colors as rc
    from reportlab.lib.units import inch
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer

    POS = rc.HexColor("#1a7f37"); NEG = rc.HexColor("#cf222e"); GOLD = rc.HexColor("#9a6700")
    MUT = rc.HexColor("#6b7280"); INK = rc.HexColor("#111827"); HEADBG = rc.HexColor("#1f2937")
    LINE = rc.HexColor("#d0d7de"); BAND = rc.HexColor("#f6f8fa")
    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=styles["Title"], fontSize=17, textColor=INK, alignment=0, spaceAfter=1)
    meta = ParagraphStyle("meta", parent=styles["Normal"], fontSize=8.5, textColor=MUT, spaceAfter=6)
    gsty = ParagraphStyle("grp", parent=styles["Normal"], fontSize=10.5, textColor=HEADBG,
                          fontName="Helvetica-Bold", spaceBefore=11, spaceAfter=3)

    def col(v):  # pos/neg color for a signed number string we already formatted
        return POS if v >= 0 else NEG

    story = []
    story.append(Paragraph("Recovery — Covered Calls", h1))
    story.append(Paragraph(f"{datetime.now():%Y-%m-%d} &nbsp;·&nbsp; mode <b>{mode_lbl}</b> "
                           f"&nbsp;·&nbsp; expiry <b>{wlabel}</b> &nbsp;·&nbsp; pricing {pricing} "
                           f"&nbsp;·&nbsp; every CC called at its suggested strike", meta))

    # ── aggregate economics (same math as the on-screen tiles) ──
    prem_cycle = upside = net_basis = cur_value = 0.0
    covered = 0
    for p in piles:
        if not p.get("incl", True):
            continue
        s = pick(p)
        if not s or p.get("called"):
            continue
        sh = p.get("dep", p["shares"])
        covered += 1
        prem_cycle += s["prem"] * sh
        upside += max(0.0, s["strike"] - p["cur"]) * sh
        net_basis += (s["strike"] - p["wbe"]) * sh
        cur_value += p["cur"] * sh
    total_called = prem_cycle + upside

    def tile(lbl, val, cl, sub=""):
        s = f"<br/><font size=7 color='#6b7280'>{sub}</font>" if sub else ""
        return Paragraph(f"<font size=7.5 color='#6b7280'>{lbl}</font><br/>"
                         f"<font size=13 color='{cl}'><b>{val}</b></font>{s}", styles["Normal"])
    hero = Table([[tile("PREMIUM", "+" + _money(prem_cycle), "#1a7f37", f"{covered} piles · {wlabel}"),
                   tile("TOTAL UPSIDE", "+" + _money(upside), "#1a7f37", "price gain if called"),
                   tile("TOTAL IF CALLED", _money(total_called), "#111827", "premium + upside"),
                   tile("NET vs BASIS", _money(net_basis), "#1a7f37" if net_basis >= 0 else "#cf222e",
                        "where you land if called")]],
                 colWidths=[2.5 * inch, 2.5 * inch, 2.5 * inch, 2.5 * inch])
    hero.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, LINE), ("INNERGRID", (0, 0), (-1, -1), 0.5, LINE),
                              ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 9),
                              ("BOTTOMPADDING", (0, 0), (-1, -1), 9), ("LEFTPADDING", (0, 0), (-1, -1), 11)]))
    story.append(hero); story.append(Spacer(1, 8))

    tbl_base = [("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("BACKGROUND", (0, 0), (-1, 0), HEADBG),
                ("TEXTCOLOR", (0, 0), (-1, 0), rc.white), ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("GRID", (0, 0), (-1, -1), 0.4, LINE), ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
                ("ALIGN", (0, 0), (1, -1), "LEFT"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 3.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
                ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5)]
    widths = [0.65, 0.5, 0.7, 1.0, 0.82, 0.55, 0.82, 0.72, 0.72, 0.5, 0.9, 0.85]
    head = ["Stock", "Acct", "Current", f"New {wlabel}/Δ", "Premium", "AOR", "Break Even",
            "Cur CC", "Orig", "Qty", "Deep Water", "If Called"]

    # ── per-expiry batches (same grouping/sort as the By-Expiry screen) ──
    today = date.today()
    groups: dict[object, list] = {}
    for p in piles:
        groups.setdefault(p.get("cc_exp"), []).append(p)
    order = sorted(groups.keys(), key=lambda e: (e is None, e or date.max))

    for exp in order:
        members = sorted(groups[exp], key=lambda p: (p["stock"], p["acct"]))
        title = (exp.strftime("%b %d, %Y") if isinstance(exp, date) else "No expiry date")
        dte = (exp - today).days if isinstance(exp, date) else None
        when = (f" · in {dte}d" if (dte is not None and dte >= 0) else (f" · {abs(dte)}d ago" if dte is not None else ""))
        called_sum = sum((pick(p)["strike"] if (pick(p) and not p.get("called")) else
                          (p["cstrike"] if p.get("called") else 0.0)) * p.get("dep", p["shares"])
                         for p in members if p.get("incl", True))
        cap_sum = sum(_reserve(p) for p in members if p.get("incl", True))
        orig_val = sum(p["wstrike"] * p.get("dep", p["shares"]) for p in members)
        gain_now = called_sum - cap_sum
        vs_strike = called_sum - orig_val
        story.append(Paragraph(
            f"{title}{when} &nbsp;·&nbsp; {len(members)} positions &nbsp;&nbsp; "
            f"IF CALLED <b>{_money(called_sum)}</b> &nbsp;·&nbsp; "
            f"upside <font color='{'#1a7f37' if gain_now >= 0 else '#cf222e'}'>"
            f"{'+' if gain_now >= 0 else ''}{_money(gain_now)}</font> &nbsp;·&nbsp; "
            f"vs strike <font color='{'#1a7f37' if vs_strike >= 0 else '#cf222e'}'>"
            f"{'+' if vs_strike >= 0 else ''}{_money(vs_strike)}</font>", gsty))

        data = [head]; cmds = []
        tot_prem = tot_sh = tot_uw = tot_loss = 0.0
        for p in members:
            s = pick(p); sh = p.get("dep", p["shares"]); full = p["shares"]
            cf = p.get("called"); cs = p["cstrike"]
            uw = (p["cur"] - p["wstrike"]) * sh
            loss_ifc = (s["strike"] - p["wstrike"]) * sh if (s and not cf) else 0.0
            new_c = ("— called" if cf else
                     (f"{_m2(s['strike'])} Δ{s['delta']:.2f}" if (s and s.get("delta") is not None)
                      else (_m2(s["strike"]) if s else "…")))
            data.append([
                p["stock"], p["acct"], _m2(p["cur"]), new_c,
                (_money(0.0) if cf else (_money(s["prem"] * sh) if s else "…")),
                ("—" if cf else (f"{s['aor']:.0f}%" if (s and s.get("aor") is not None) else "…")),
                _m2(p["wbe"]) + (" avg" if p.get("be_src") == "fid" else ""),
                (_m2(cs) if cs else "—"),
                ("—" if p.get("bought") else _m2(p["wstrike"])),
                (f"{sh}/{full}" if sh < full else f"{sh}"),
                _money(uw), (_money(0.0) if cf else (_money(loss_ifc) if s else "…")),
            ])
            ri = len(data) - 1
            if p.get("incl", True) and s and not cf:
                cmds.append(("TEXTCOLOR", (3, ri), (3, ri), POS if s["strike"] >= p["wbe"] else NEG))
            cmds.append(("TEXTCOLOR", (10, ri), (10, ri), col(uw)))
            cmds.append(("TEXTCOLOR", (11, ri), (11, ri), col(loss_ifc)))
            if not p.get("incl", True):
                cmds.append(("TEXTCOLOR", (0, ri), (-1, ri), MUT))
            if p.get("incl", True):
                tot_prem += (s["prem"] * sh if (s and not cf) else 0.0)
                tot_sh += sh; tot_uw += uw; tot_loss += loss_ifc
        # TOTAL row
        data.append(["TOTAL", "", "", "", _money(tot_prem), "", "", "", "", f"{int(tot_sh)}",
                     _money(tot_uw), _money(tot_loss)])
        tr = len(data) - 1
        cmds += [("FONTNAME", (0, tr), (-1, tr), "Helvetica-Bold"), ("BACKGROUND", (0, tr), (-1, tr), BAND),
                 ("TEXTCOLOR", (4, tr), (4, tr), POS), ("TEXTCOLOR", (10, tr), (10, tr), col(tot_uw)),
                 ("TEXTCOLOR", (11, tr), (11, tr), col(tot_loss))]
        t = Table(data, colWidths=[w * inch for w in widths], repeatRows=1)
        t.setStyle(TableStyle(tbl_base + cmds))
        story.append(t)

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(letter), leftMargin=0.35 * inch, rightMargin=0.35 * inch,
                            topMargin=0.4 * inch, bottomMargin=0.4 * inch, title="Recovery Covered Calls")
    doc.build(story)
    return buf.getvalue()


def _recovery_rules(c: dict) -> None:
    rules_card(c,
               "Rebuilds your <b>cost basis</b> from the PUT assignments and finds the best covered-call "
               "strike to dig the position out — priced at the <b>bid</b> you actually collect.",
               [("Pick (tinted row)", "only piles FREE to write (prior CC lapsed — Exp=Open=Close); of those, the third "
                            "closest to BREAK EVEN (smallest ↓ BE = least underwater = most recoverable) — "
                            "write these first. Piles under a live CC stay listed but aren't flagged"),
                ("↓ BE", "how far today's price sits below break-even — the exit distance; closest to 0 wins"),
                ("Basis", "weighted ORIGINAL strike + break-even from the PUT-assignment rows"),
                ("avg tag", "BREAK EVEN replaced by your blended Fidelity Average Cost Basis (DCA folded in) — "
                            "used only where it's LOWER than the tracked basis; upload the positions CSV above"),
                ("Bought shares", "a covered call on straight-bought shares (no PUT assignment) still shows — "
                                  "ORIG STRIKE is “—” and BREAK EVEN comes from the Fidelity avg cost (needs the CSV)"),
                ("3 strikes", "ORIG = assignment price · CUR = the open CC you already hold · NEW = this tool's suggestion"),
                ("Called away", "if CURRENT &gt; your CUR CC strike, the shares get called there → NO new CC: "
                                "PREMIUM $0, IF CALLED $0, AOR —, and RESERVE = CUR strike × qty (not current)"),
                ("Reserve", "capital locked = the price shares actually LEAVE at × qty — "
                            "min(current, governing call strike); an ITM NEW CC caps it at the NEW strike"),
                ("Auto pick (default)", "highest strike ≤ ORIGINAL keeping AOR ≥ 15%"),
                ("Priority ladder", "original strike → break-even → below BE but AOR ≥ 15%"),
                ("Manual Δ override", "35Δ … 10Δ when you want a specific delta instead of Auto"),
                ("Max AOR %", "caps annualized return — if the pick is richer, the strike steps further "
                              "OTM (more upside / recovery room); lower it (45 → 36) to free upside. "
                              "No cap once the strike reaches your ORIG assigned strike (called at full recovery = win)"),
                ("Pricing", "(bid+mid)/2 — a step above bid, more fillable than mid; last/mark only if no bids"),
                ("Liquidity guard", "skips strikes with a junk bid-ask spread (stale / dead deep-OTM quotes)"),
                ("Call wall", "GEX resistance ceiling (same engine as the 🏛️ Price Wall page), with its "
                              "distance from CURRENT. A CC strike AT/ABOVE the wall (green) means price must "
                              "break resistance to reach you — shares likelier KEPT; below the wall = reachable"),
                ("CC expiry", "pick the actual Friday; prices the nearest writable expiry if a weekly is empty")])


def _apply_deploy_qty(piles: list) -> None:
    """Set p['dep'] = shares to write a CC on THIS cycle, read from the saved deploy-qty widgets
    (default = all lots). Called BEFORE the Recovery tables so every economics number reflects the
    chosen quantity; the editable panel (_qty_editor) renders AFTER the tables (Jigar's layout)."""
    for p in piles:
        lots = p["shares"] // 100
        v = int(st.session_state.get(f"dep_{p['stock']}|{p['acct']}|{p['cc_exp']}", lots))
        p["dep"] = max(0, min(v, lots)) * 100


def _qty_editor(c: dict, piles: list) -> None:
    """Deploy-quantity panel — lets you set how many LOTS of each pile to write a CC on THIS cycle
    (default = all). The saved values are read back by _apply_deploy_qty ABOVE, so editing here reruns
    and every economics number in the tables rescales. Rendered BELOW the tables, per Jigar."""
    incl = [p for p in piles if p.get("incl", True)]
    if not incl:
        return
    sa_ct: dict = {}
    for p in incl:
        sa_ct[(p['stock'], p['acct'])] = sa_ct.get((p['stock'], p['acct']), 0) + 1

    def _pkey(p):
        return f"{p['stock']}|{p['acct']}|{p['cc_exp']}"
    n_trim = sum(1 for p in incl
                 if int(st.session_state.get(f"dep_{_pkey(p)}", p['shares'] // 100)) < p['shares'] // 100)
    n_zero = sum(1 for p in incl
                 if int(st.session_state.get(f"dep_{_pkey(p)}", p['shares'] // 100)) == 0)
    if n_zero == len(incl) and incl:            # every pile trimmed to 0 → all economics are $0
        wc1, wc2 = st.columns([5, 1])
        wc1.warning("⚠️ Every position is set to **0 lots**, so all PREMIUM / IF CALLED / AOR "
                    "numbers below show **$0** — this is the deploy quantity, not the option price. "
                    "Reset to full to price the covered calls →")
        if wc2.button("↺ Reset all to full", key="dep_reset_top", use_container_width=True):
            for p in incl:
                st.session_state.pop(f"dep_{_pkey(p)}", None)
            st.rerun()
    label = (f"🎯 Deploy quantity — lots to write a CC on this cycle  ·  {len(incl)} positions"
             + (f"  ·  {n_trim} trimmed" if n_trim else "  ·  all full"))
    with st.expander(label, expanded=bool(n_trim)):
        st.caption("Set how many LOTS of each position to write a covered call on now (default = all). "
                   "Every PREMIUM / IF CALLED / RESERVE / AOR / projected number below reflects this.")
        if st.button("↺ Reset all to full", key="dep_reset"):
            for p in incl:
                st.session_state.pop(f"dep_{_pkey(p)}", None)
            st.rerun()
        ncol = 4
        for i in range(0, len(incl), ncol):
            cols = st.columns(ncol)
            for col, p in zip(cols, incl[i:i + ncol]):
                lots = p["shares"] // 100
                k = f"dep_{_pkey(p)}"
                if k not in st.session_state:
                    st.session_state[k] = int(lots)
                sfx = (f" · {p['cc_exp']:%-m/%-d}"
                       if (sa_ct[(p['stock'], p['acct'])] > 1 and isinstance(p['cc_exp'], date)) else "")
                v = col.number_input(f"{p['stock']} {p['acct']}{sfx}  (of {lots})",
                                     min_value=0, max_value=int(lots), step=1, key=k)
                p["dep"] = int(v) * 100


def _recovery_display(c: dict, piles: list, pick, _reserve, wall, priced: bool, auto: bool,
                      layout: str, wlabel: str, target_delta: float, min_aor: float,
                      max_aor: float, unreal: float) -> None:
    if not priced:
        st.info(f"{len(piles)} assigned-share piles loaded. Press ▶ Go to pull the chains and "
                f"price the covered calls.")

    # ── Aggregate the recovery move at the selected Δ / expiry (meaningful once priced) ──
    prem_cycle = upside = net_basis = coll = aor_wt = cur_value = 0.0
    covered = 0
    for p in piles:
        if not p.get("incl", True):
            continue
        s = pick(p)
        if not s or p.get("called"):          # called-away piles write no new CC → no new premium/upside
            continue
        sh = p.get("dep", p["shares"])         # deploy quantity (lots to write a CC on this cycle)
        covered += 1
        prem_cycle += s["prem"] * sh                               # cash collected this cycle
        upside += max(0.0, s["strike"] - p["cur"]) * sh            # appreciation now → CC strike
        net_basis += (s["strike"] - p["wbe"]) * sh                 # where you land vs basis if called
        cur_value += p["cur"] * sh                                 # current market value of the shares
        c_ = s["strike"] * sh
        coll += c_
        if s["aor"]:
            aor_wt += s["aor"] * c_
    total_called = prem_cycle + upside                            # total cash if every CC is assigned
    blended_aor = (aor_wt / coll) if coll else 0.0                # capital-weighted annualized premium %
    total_roi = (total_called / cur_value * 100) if cur_value > 0 else 0.0   # cycle return on current value
    prem_roi = (prem_cycle / cur_value * 100) if cur_value > 0 else 0.0      # premium-only yield this cycle

    # ── Projected portfolio: whole-account value today vs if every CC is called away ──
    cells = gsheet.monitor_board_cells()
    cap_ira = (cells.get("ira", {}) or {}).get("cap") or 0.0
    cap_llc = (cells.get("llc", {}) or {}).get("cap") or 0.0
    k401 = 540000.0                       # 401k (matches the Projection page's fixed web assumption)
    port_today = cap_ira + cap_llc + k401
    port_gain = upside + prem_cycle       # premium collected + appreciation now → CC strikes
    port_proj = port_today + port_gain
    port_pct = (port_gain / port_today * 100) if port_today else 0.0
    mode_lbl = f"Auto ≥{int(min_aor)}% AOR" if auto else f"{int(target_delta * 100)}Δ"
    if max_aor:
        mode_lbl += f" · cap {int(max_aor)}%"
    if priced:
        _accent = c.get("accent", c["text"])
        _raised = c.get("raised", c["panel"])

        def _eqcell(lbl, val, col):          # one labelled term in the equation row
            return (f"<div style='padding:7px 15px;'>"
                    f"<div style='font-size:9.5px;font-weight:800;letter-spacing:.5px;"
                    f"color:{c['muted']};text-transform:uppercase;'>{lbl}</div>"
                    f"<div style='font-size:16px;font-weight:900;color:{col};"
                    f"font-variant-numeric:tabular-nums;margin-top:2px;'>{val}</div></div>")

        def _op(sym):                        # the + / = operators between terms
            return (f"<div style='display:flex;align-items:center;padding:0 4px;font-size:16px;"
                    f"font-weight:800;color:{c['muted']};'>{sym}</div>")

        # the projected total IS the big number, so the inline equation shows only the components:
        # projected = current + premium + upside (one line, saves vertical space)
        eq = (f"<div style='display:inline-flex;align-items:stretch;flex-wrap:wrap;"
              f"border:1px solid {c['border']};border-radius:10px;overflow:hidden;background:{_raised};'>"
              f"{_eqcell('Current portfolio', _money(port_today), c['text'])}{_op('+')}"
              f"{_eqcell('Premium', '+' + _money(prem_cycle), c['pos'])}{_op('+')}"
              f"{_eqcell('Upside', '+' + _money(upside), c['pos'])}</div>")

        st.markdown(
            f"<div style='background:{c['panel']};border:1px solid {c['border']};border-left:3px solid "
            f"{_accent};border-radius:12px;padding:12px 18px;margin:4px 0 12px;'>"
            f"<div style='display:flex;align-items:center;gap:10px;flex-wrap:wrap;'>"
            f"<span style='font-size:11px;font-weight:900;letter-spacing:.4px;color:{_accent};'>"
            f"🔮 PROJECTED PORTFOLIO</span>"
            f"<span style='font-size:10.5px;font-weight:700;color:{c['muted']};background:{_raised};"
            f"border:1px solid {c['border']};border-radius:20px;padding:2px 11px;'>"
            f"all {covered} CCs called @ {mode_lbl} · exp {wlabel}</span></div>"
            # one row: big projected total + gain badge  =  Current + Premium + Upside
            f"<div style='display:flex;align-items:center;gap:14px;flex-wrap:wrap;margin-top:6px;'>"
            f"<div style='display:flex;align-items:center;gap:10px;flex-wrap:wrap;'>"
            f"<span style='font-size:30px;font-weight:950;color:{c['text']};'>{_money(port_proj)}</span>"
            f"<span style='font-size:14px;font-weight:900;color:{c['pos']};background:{c['pos']}1f;"
            f"border-radius:8px;padding:3px 10px;'>+{_money(port_gain)} · +{port_pct:.1f}%</span></div>"
            f"<span style='font-size:20px;font-weight:800;color:{c['muted']};'>=</span>"
            f"{eq}</div></div>", unsafe_allow_html=True)

    # ── Header: recovery economics, driven by the Δ / week selectors ──
    def _tile(label, value, color, sub=""):
        sub_html = (f"<div style='margin-top:2px;font-size:10.5px;font-weight:600;color:{c['muted']};'>{sub}</div>"
                    if sub else "")
        return (f"<div style='flex:1;min-width:150px;background:{c['panel']};border:1px solid {c['border']};"
                f"border-radius:11px;padding:12px 15px;'>"
                f"<div style='font-size:10px;font-weight:900;letter-spacing:.3px;color:{c['muted']};'>{label}</div>"
                f"<div style='margin-top:3px;font-size:19px;font-weight:950;color:{color};'>{value}</div>{sub_html}</div>")

    nb_col = c["pos"] if net_basis >= 0 else c["neg"]
    warn = c.get("warn", c["text"])
    # Ordered as one left-to-right story: where you are now → what you collect →
    # what you gain if called → where you finally land.
    tiles = [
        # 1) where you are now
        _tile("UNREALIZED", _money(unreal), c["neg"] if unreal < 0 else c["pos"], "paper loss vs basis"),
        # 2) what you collect this cycle (premium → its % → annualized)
        _tile(f"PREMIUM · {wlabel}", _money(prem_cycle), c["pos"], f"{covered} piles · {prem_roi:.1f}% this cycle"),
        _tile("PREMIUM %", f"{prem_roi:.1f}%", c["pos"], "collected · this cycle"),
        _tile("TOTAL AOR", f"{blended_aor:.0f}%", warn, "annualized premium yield"),
        # 3) what you gain if called (upside → premium + upside)
        _tile("TOTAL UPSIDE", _money(upside), c["pos"] if upside >= 0 else c["neg"], "price gain if called"),
        _tile("TOTAL IF CALLED", _money(total_called), c["pos"], "premium + upside"),
        # 4) where you finally land vs your cost
        _tile("NET vs BASIS", _money(net_basis), nb_col, "where you land if called"),
    ]
    if priced:
        st.markdown(f"<div style='display:flex;gap:10px;flex-wrap:wrap;margin:4px 0 10px;'>{''.join(tiles)}</div>",
                    unsafe_allow_html=True)

    # ── By-Expiry: group piles by their CURRENT open-CC expiry (the "ready to deploy" batch),
    #    and show, per batch, what writing a fresh ~Δ CC on it would do. ──
    if layout == "By Expiry":
        today = date.today()
        groups: dict[object, list] = {}
        for p in piles:
            groups.setdefault(p.get("cc_exp"), []).append(p)

        def _agg(members):
            cap = called = prem = collat = aor_wt = 0.0
            for p in members:
                if not p.get("incl", True):
                    continue
                s = pick(p); sh = p.get("dep", p["shares"])
                cap += _reserve(p)
                if p.get("called"):
                    called += p["cstrike"] * sh          # called at the existing CC strike; no new CC
                    continue
                if s:
                    called += s["strike"] * sh
                    prem += s["prem"] * sh
                    collat += s["strike"] * sh
                    if s["aor"]:
                        aor_wt += s["aor"] * s["strike"] * sh
            return {"cap": cap, "called": called, "prem": prem,
                    "roi": (prem / cap * 100) if cap else 0.0,
                    "aor": (aor_wt / collat) if collat else 0.0}

        order = sorted(groups.keys(), key=lambda e: (e is None, e or date.max))
        for exp in order:
            members = sorted(groups[exp], key=lambda p: (p["stock"], p["acct"]))
            g = _agg(members)
            dte = (exp - today).days if isinstance(exp, date) else None
            title = (exp.strftime("%b %d, %Y") if isinstance(exp, date) else "No expiry date")
            when = (f" · in {dte}d" if (dte is not None and dte >= 0) else (f" · {abs(dte)}d ago" if dte is not None else ""))
            gain_now = g["called"] - g["cap"]                               # upside: current → CC strike
            orig_val = sum(p["wstrike"] * p.get("dep", p["shares"]) for p in members)     # original assigned-strike cost
            vs_strike = g["called"] - orig_val                             # still down vs our strike if called
            # the NEW CC's expiry (what the premium/AOR is priced at) — distinct from the batch's
            # existing/expired CC date in the title. Show it so you know which contract to write.
            wexps = sorted({pick(p)["exp"] for p in members
                            if pick(p) and not p.get("called") and pick(p).get("exp")})
            write_lbl = ""
            if wexps and (wd := _parse_date(wexps[0])):
                acc = c.get("accent", c["text"])
                if len(wexps) == 1:
                    write_lbl = (f"&nbsp;&nbsp;<span style='font-size:11px;font-weight:800;color:{acc};'>"
                                 f"Expiry {wd:%b %d} ({(wd - today).days}d)</span>")
                elif (wd2 := _parse_date(wexps[-1])):
                    write_lbl = (f"&nbsp;&nbsp;<span style='font-size:11px;font-weight:800;color:{acc};'>"
                                 f"Expiry {wd:%b %d}–{wd2:%b %d}</span>")
            st.markdown(
                f"<div style='background:{c['raised']};border:1px solid {c['border']};border-radius:10px 10px 0 0;"
                f"border-bottom:none;padding:10px 15px;margin-top:14px;display:flex;align-items:baseline;"
                f"justify-content:space-between;gap:12px;flex-wrap:wrap;'>"
                f"<span><span style='font-size:15px;font-weight:950;color:{c['text']};'>📅 {title}{when}</span>"
                f"&nbsp;&nbsp;<span style='font-size:11px;font-weight:800;color:{c['muted']};'>{len(members)} positions</span>{write_lbl}</span>"
                f"<span style='font-size:11.5px;font-weight:800;color:{c['muted']};'>IF CALLED "
                f"<b style='color:{c.get('accent', c['text'])};'>{_money(g['called'])}</b>"
                f" &nbsp;·&nbsp; upside <b style='color:{c['pos'] if gain_now >= 0 else c['neg']};'>{'+' if gain_now >= 0 else ''}{_money(gain_now)}</b>"
                f" &nbsp;·&nbsp; vs strike <b style='color:{c['pos'] if vs_strike >= 0 else c['neg']};'>{'+' if vs_strike >= 0 else ''}{_money(vs_strike)}</b></span>"
                f"</div>", unsafe_allow_html=True)

            warn = c.get("warn", c["text"])
            tot_cap = sum(_reserve(p) for p in members if p.get("incl", True))
            tot_prem = sum((pick(p)["prem"] * p.get("dep", p["shares"])) for p in members
                           if pick(p) and not p.get("called") and p.get("incl", True))
            tot_sh = sum(p.get("dep", p["shares"]) for p in members if p.get("incl", True))
            # Column order (Jigar Nov 22): CURRENT · PREM · NEW · AOR · BREAK EVEN · CUR · ORIG,
            # with DEEP WATER + IF CALLED at the end (parity with the iPhone Recovery table).
            mhdrs = ("STOCK", "ACCOUNT", "RSI·BB·MACD·HM", "CURRENT", "PREM/SH", "PREMIUM",
                     f"NEW STRIKE {wlabel} / Δ", "CALL WALL", "AOR", "BREAK EVEN", "CUR STRIKE", "ORIG STRIKE",
                     "vs CUR", "↓ BE", "RESERVE", "QTY", "% CHG", "DEEP WATER", "IF CALLED")
            mhead = "".join(f"<th style='background:{c['panel']};color:{c['muted']};border:1px solid {c['border']};"
                            f"padding:6px 12px;text-align:{'left' if i < 3 else 'right'};font-weight:800;"
                            f"font-size:11px;white-space:nowrap;'>{h}</th>" for i, h in enumerate(mhdrs))
            mrows = ""
            for p in members:
                s = pick(p); sh = p.get("dep", p["shares"])   # deploy quantity (lots to CC this cycle)
                full = p["shares"]
                qty_disp = (f"{sh}" + (f" <span style='color:{c['muted']};font-size:10px'>/{full}</span>"
                                       if sh < full else ""))
                cf = p.get("called")                 # shares already ITM on the existing CC → called away
                reserve = _reserve(p)                # capital locked = price shares actually leave at × qty
                cs = p["cstrike"]
                # tint strikes vs the suggested CC strike (green at/above basis, red below)
                if cf:
                    strike_col = c["muted"]; be_col = c["text"]
                else:
                    strike_col = (c["pos"] if s["strike"] >= p["wstrike"] else c["neg"]) if s else None
                    be_col = (c["pos"] if s["strike"] >= p["wbe"] else c["neg"]) if s else None
                cs_col = (c["pos"] if cs >= p["wstrike"] else c["neg"]) if cs else c["muted"]
                loss_ifc = (s["strike"] - p["wstrike"]) * sh if s else None   # capital P/L if called, vs ORIGINAL assigned strike
                uw = (p["cur"] - p["wstrike"]) * sh                           # current paper P/L vs ORIGINAL strike
                incl = p.get("incl", True)
                # NEW STRIKE + economics — a called-away pile writes NO new CC (zeros)
                # Green text once the suggested CC clears BREAK EVEN; green badge once it clears the ORIG assigned strike.
                ns_col = c["muted"] if cf else c["text"]; ns_fw = 700
                if cf:
                    new_strike = f"<span style='color:{c['muted']};font-weight:700'>— called</span>"
                elif s:
                    _inner = (_m2(s["strike"])
                              + (f" <span style='font-size:11px;color:{c['muted']};font-weight:600'>Δ{s['delta']:.2f}</span>"
                                 if s.get("delta") is not None else "")
                              + (f" <span style='font-size:9px;color:{c['muted']}'>~est</span>" if s.get("approx") else ""))
                    _ns = s["strike"]
                    if _ns >= p["wstrike"]:          # at/above ORIGINAL assigned strike → full green badge
                        ns_col = c["pos"]; ns_fw = 800
                        new_strike = (f"<span style='background:{_tint(c['pos'],0.20)};color:{c['pos']};"
                                      f"font-weight:800;padding:1px 7px;border-radius:5px;'>{_inner}</span>")
                    elif _ns >= p["wbe"]:            # at/above BREAK EVEN → bold green text
                        ns_col = c["pos"]; ns_fw = 800
                        new_strike = _inner
                    else:
                        new_strike = _inner
                else:
                    new_strike = "…"
                ifc_v, ifc_col = ((_money(0.0), c["muted"]) if cf
                                  else ((_money(loss_ifc), c["pos"] if loss_ifc >= 0 else c["neg"]) if s
                                        else ("…", c["muted"])))
                aor_v, aor_col = (("—", c["muted"]) if cf
                                  else ((f"{s['aor']:.0f}%", warn) if (s and s["aor"] is not None) else ("…", c["muted"])))
                prsh_v = ("—" if cf else (_m2(s["prem"]) if s else "…"))
                prem_v, prem_col = ((_money(0.0), c["muted"]) if cf
                                    else ((_money(s["prem"] * sh), c["pos"]) if s else ("…", c["muted"])))
                _be_cell = (_m2(p["wbe"]) + (f" <span style='font-size:9px;font-weight:800;color:{c['muted']};"
                            f"border:1px solid {c['border']};border-radius:3px;padding:0 3px;'>avg</span>"
                            if p.get("be_src") == "fid" else ""), "right", be_col or c["text"], 800)
                _under_cell = ((f"{p['under']:+.0f}%" if p.get("under") is not None else "—"), "right",   # ↓ to break-even
                               (c["pos"] if (p.get("under") or 0) >= 0 else c["neg"]), 800)
                _chg_cell = (f"{s['chg_pct']:+.1f}%" if (s and s.get("chg_pct") is not None) else "—", "right",
                             (c["pos"] if (s and (s.get("chg_pct") or 0) >= 0) else c["neg"]) if s else c["muted"], 700)
                # CALL WALL (GEX resistance ceiling) + its distance from CURRENT. Tint green when the
                # suggested CC strike is AT/ABOVE the wall — price must break resistance to reach you,
                # so the shares are likelier KEPT; muted when the strike sits below the wall (reachable).
                cw = wall(p)
                if cw:
                    cw_dist = (cw - p["cur"]) / p["cur"] * 100 if p["cur"] else 0.0
                    cw_col = c["pos"] if (s and s.get("strike") and s["strike"] >= cw) else c["muted"]
                    cw_v = _m2(cw) + (f" <span style='font-size:9px;color:{c['muted']};font-weight:600'>"
                                      f"{cw_dist:+.0f}%</span>")
                else:
                    cw_col, cw_v = c["muted"], "—"
                _wall_cell = (cw_v, "right", cw_col, 700)
                # NEW strike vs CURRENT % (its own cell so it can sit after ORIG STRIKE)
                _vscur_cell = (("—" if cf else (f"{(s['strike']-p['cur'])/p['cur']*100:+.1f}%" if (s and p["cur"]) else "…")),
                               "right", (c["muted"] if cf else ((c["pos"] if (s and (s['strike']-p['cur'])>=0) else c["neg"]) if s else c["muted"])), 700)
                mcells = [
                    (_stock_link(p["stock"], c), "left", c["text"], 800),  # STOCK (pick shown by row tint, no emoji)
                    (p["acct"], "left", c["muted"], 700),                                                      # ACCOUNT
                    (signals_html(c, ticker_signals(p["stock"])), "left", c["text"], 600),                     # signals
                    (_m2(p["cur"]), "right", c["muted"], 600),                                                 # CURRENT
                    (prsh_v, "right", c["muted"], 600),                                                        # PREM/SH
                    (prem_v, "right", prem_col, 800),                                                          # PREMIUM
                    (new_strike, "right", ns_col, ns_fw),                                                      # NEW STRIKE/Δ
                    _wall_cell,                                                                                # CALL WALL (next to NEW STRIKE)
                    (aor_v, "right", aor_col, 800),                                                            # AOR
                    _be_cell,                                                                                  # BREAK EVEN
                    (_m2(cs) if cs else "—", "right", cs_col, 700),                                            # CUR STRIKE
                    ("—" if p.get("bought") else _m2(p["wstrike"]), "right", strike_col or c["muted"], 700),   # ORIG STRIKE
                    _vscur_cell,                                                                               # vs CUR (NEW strike vs CURRENT %)
                    _under_cell,                                                                               # ↓ BE
                    (_money(reserve), "right", c["text"], 700),                                                # RESERVE
                    (qty_disp, "right", c["muted"], 600),                                                      # QTY
                    _chg_cell,                                                                                 # % CHG
                    (_money(uw), "right", c["pos"] if uw >= 0 else c["neg"], 800),                             # DEEP WATER
                    (ifc_v, "right", ifc_col, 800),                                                            # IF CALLED
                ]
                tds = "".join(f"<td style='border:1px solid {c['border']};padding:7px 12px;text-align:{al};"
                              f"color:{cl};font-weight:{fw};white-space:nowrap;font-size:13px;'>{v}</td>"
                              for v, al, cl, fw in mcells)
                _bg = _tint(c['accent'], 0.22) if p.get("pick") else c['panel']    # 🎯 picks tinted in the theme accent
                mrows += f"<tr style='background:{_bg};{'' if incl else 'opacity:0.4;'}'>{tds}</tr>"
            # TOTAL row: average AOR (capital-weighted), total premium, total cash reserve, total shares
            tot_loss = sum((pick(p)["strike"] - p["wstrike"]) * p.get("dep", p["shares"])  # capital P/L if included called
                           for p in members if pick(p) and not p.get("called") and p.get("incl", True))
            tot_uw = sum((p["cur"] - p["wstrike"]) * p.get("dep", p["shares"]) for p in members if p.get("incl", True))
            fcells = [
                ("TOTAL", "left", c["text"], 900),
                ("", "left", c["muted"], 600),                                     # account
                ("", "left", c["muted"], 600),                                     # signals
                ("", "right", c["muted"], 600),                                    # current
                ("", "right", c["muted"], 600),                                    # prem/sh
                (_money(tot_prem), "right", c["pos"], 900),                        # premium
                ("", "right", c["muted"], 600),                                    # new strike
                ("", "right", c["muted"], 600),                                    # call wall
                (f"{g['aor']:.0f}%", "right", warn, 900),                          # AOR
                ("", "right", c["muted"], 600),                                    # break even
                ("", "right", c["muted"], 600),                                    # cur strike
                ("", "right", c["muted"], 600),                                    # orig strike
                ("", "right", c["muted"], 600),                                    # vs CUR
                ("", "right", c["muted"], 600),                                    # ↓ BE
                (_money(tot_cap), "right", c["text"], 900),                        # reserve
                (f"{tot_sh}", "right", c["muted"], 700),                           # qty
                ("", "right", c["muted"], 600),                                    # % chg
                (_money(tot_uw), "right", c["pos"] if tot_uw >= 0 else c["neg"], 900),     # deep water
                (_money(tot_loss), "right", c["pos"] if tot_loss >= 0 else c["neg"], 900),  # if called
            ]
            ftds = "".join(f"<td style='border:1px solid {c['border']};padding:8px 13px;text-align:{al};"
                           f"color:{cl};font-weight:{fw};white-space:nowrap;font-size:13px;'>{v}</td>"
                           for v, al, cl, fw in fcells)
            st.markdown(f"<div style='overflow:auto;border:1px solid {c['border']};border-radius:0 0 10px 10px;'>"
                        f"<table style='border-collapse:collapse;width:100%;'>"
                        f"<thead><tr>{mhead}</tr></thead><tbody>{mrows}</tbody>"
                        f"<tfoot><tr style='background:{c['raised']};'>{ftds}</tr></tfoot></table></div>",
                        unsafe_allow_html=True)
        return                                    # rules card renders in render(), AFTER the deploy panel

    # ── Positions table ──
    # Column order (Jigar Nov 22): NOW · PREM · NEW · Δ · AOR · BREAK EVEN · CUR CC · ORIG,
    # with DEEP WATER + IF CALLED at the end (parity with the iPhone Recovery table).
    hdrs = ("STOCK", "AC", "RSI·BB·MACD·HM", "NOW", "PREM", f"NEW {wlabel}", "Δ", "AOR",
            "BREAK EVEN", "CUR CC", "ORIG", "↓ %", "SH", "↑ UPSIDE", "DEEP WATER", "IF CALLED")
    head = "".join(f"<th style='position:sticky;top:0;background:{c['raised']};color:{c['text']};"
                   f"border:1px solid {c['border']};padding:8px 12px;text-align:{'left' if i < 3 else 'right'};"
                   f"font-weight:800;font-size:12.5px;white-space:nowrap;'>{h}</th>" for i, h in enumerate(hdrs))
    rows = ""
    for p in piles:
        s = pick(p)
        cf = p.get("called")                 # shares already ITM on the existing CC → called away (no new CC)
        cs = p["cstrike"]
        sh = p.get("dep", p["shares"])       # deploy quantity (lots to write a CC on this cycle)
        full = p["shares"]
        qty_disp = (f"{sh}" + (f" <span style='color:{c['muted']};font-size:10px'>/{full}</span>"
                               if sh < full else ""))
        strike_col = be_col = None
        if cf:
            strike_col = c["muted"]; be_col = c["text"]
        elif s:
            strike_col = c["pos"] if s["strike"] >= p["wstrike"] else c["neg"]   # orig strike vs CC strike
            be_col = c["pos"] if s["strike"] >= p["wbe"] else c["neg"]           # break-even vs CC strike
        cs_col = (c["pos"] if cs >= p["wstrike"] else c["neg"]) if cs else c["muted"]
        otm = ((s["strike"] - p["cur"]) / p["cur"] * 100) if (s and not cf and p["cur"]) else None
        under_col = c["neg"] if (p["under"] or 0) < 0 else c["pos"]
        _c_stock = (_stock_link(p["stock"], c), "left", c["text"], 800)   # pick shown by row tint, no emoji
        _c_ac = (p["acct"], "left", c["muted"], 700)
        _c_sig = (signals_html(c, ticker_signals(p["stock"])), "left", c["text"], 600)
        _c_orig = ("—" if p.get("bought") else _m2(p["wstrike"]), "right", strike_col or c["muted"], 700)
        _c_cur_cc = (_m2(cs) if cs else "—", "right", cs_col, 700)                      # existing CC strike
        _c_be = (_m2(p["wbe"]) + (f" <span style='font-size:9px;font-weight:800;color:{c['muted']};"
                 f"border:1px solid {c['border']};border-radius:3px;padding:0 3px;'>avg</span>"
                 if p.get("be_src") == "fid" else ""), "right", be_col or c["text"], 800)
        _c_now = (_m2(p["cur"]), "right", c["muted"], 600)
        _c_deep = (_money((p["cur"] - p["wstrike"]) * sh), "right",
                   c["pos"] if (p["cur"] - p["wstrike"]) >= 0 else c["neg"], 800)
        _c_under = (f"{p['under']:+.0f}%" if p["under"] is not None else "—", "right", under_col, 800)
        _c_sh = (qty_disp, "right", c["muted"], 600)
        _c_new = ("— called" if cf else (_m2(s["strike"]) if s else "…"), "right", c["muted"] if cf else c["text"], 700)
        _c_ifc = (_money(0.0) if cf else (_money((s["strike"] - p["wstrike"]) * sh) if s else "…"), "right",
                  c["muted"] if cf else ((c["pos"] if (s["strike"] - p["wstrike"]) >= 0 else c["neg"]) if s else c["muted"]), 800)
        _c_up = ("—" if cf else (f"+{otm:.0f}%" if otm is not None else "—"), "right",
                 c["muted"] if cf else (c["accent"] if "accent" in c else c["text"]), 700)
        _c_delta = (f"{s['delta']:.2f}" if (s and not cf) else "…", "right", c["muted"], 600)
        _c_prem = (_money(0.0) if cf else (_m2(s["prem"]) if s else "…"), "right", c["muted"] if cf else (c["pos"] if s else c["muted"]), 700)
        _c_aor = ("—" if cf else (f"{s['aor']:.0f}%" if (s and s["aor"] is not None) else "…"), "right",
                  c["muted"] if cf else (c.get("warn", c["text"]) if s else c["muted"]), 800)
        cells = [
            _c_stock, _c_ac, _c_sig,
            _c_now, _c_prem, _c_new, _c_delta, _c_aor, _c_be, _c_cur_cc, _c_orig,
            _c_under, _c_sh, _c_up, _c_deep, _c_ifc,
        ]
        tds = "".join(f"<td style='border:1px solid {c['border']};padding:7px 12px;text-align:{al};"
                      f"color:{cl};font-weight:{fw};white-space:nowrap;font-size:13px;'>{v}</td>"
                      for v, al, cl, fw in cells)
        rows += f"<tr style='background:{_tint(c['accent'], 0.22) if p.get('pick') else c['panel']};'>{tds}</tr>"
    st.markdown(f"<div style='overflow:auto;max-height:620px;border:1px solid {c['border']};border-radius:9px;'>"
                f"<table style='border-collapse:collapse;width:max-content;min-width:100%;'>"
                f"<thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>", unsafe_allow_html=True)
    st.caption("STRIKE & BREAK EVEN tinted green when the suggested CC is at/above basis, red when below.")
    # rules card renders in render(), AFTER the deploy panel (Jigar's layout)


def render(c: dict) -> None:
    # ── stock chart popup: a stock-name link sets ?rec_chart=… → open it, then consume
    #    the param so closing the dialog doesn't reopen it on the next rerun. ──
    _cs = st.query_params.get("rec_chart")
    if _cs:
        st.query_params.pop("rec_chart")

        @st.dialog(f"📈 {_cs}", width="large")
        def _rec_chart_dialog():
            _show_chart(c, _cs)
        _rec_chart_dialog()

    # ── control bar: dropdowns · Scope · ▶ Go (price) · ↻ Refresh ──
    ca, cmi, cma, cb, ceb, cx, cp, cs, cg, cr = st.columns([0.9, 0.82, 0.82, 1.2, 1.15, 0.85, 0.9, 1.1, 0.6, 0.64],
                                                           vertical_alignment="bottom")
    dsel = ca.selectbox("Target Δ", ["Auto", "35Δ", "30Δ", "25Δ", "20Δ", "15Δ", "10Δ"],
                        index=0, key="rec_delta")
    minaor_i = cmi.number_input("Min AOR %", min_value=0, max_value=60, value=25, step=5,
                                key="rec_minaor",
                                help="Auto floor — the LOWEST AOR Auto will accept. Auto picks the "
                                     "highest strike ≤ your cost whose AOR ≥ this (only used in Auto)")
    maxaor_i = cma.number_input("Max AOR %", min_value=10, max_value=100, value=100, step=5,
                                key="rec_maxaor",
                                help="Caps annualized return — lower it to push strikes further "
                                     "OTM for MORE upside / recovery room (e.g. 45 → 36)")
    fris = _fridays()
    exp_sel = cb.selectbox("CC expiry", fris, index=_nearest_idx(fris, 14),
                           format_func=_fri_label, key="rec_exp")      # actual dates, not 2w/3w/4w
    layout = "By Expiry"                                    # Layout selector removed — always By Expiry (Jigar Nov 29)
    # label ON TOP (like "Pricing"), checkbox UNDER it, no emoji (Jigar Nov 29)
    cx.markdown(f"<div style='font-size:0.875rem;color:{c.get('text', '#e6e6e6')};"
                f"margin-bottom:0.3rem;white-space:nowrap;'>Use CBOE</div>", unsafe_allow_html=True)
    cboe_only = cx.checkbox("Use CBOE", value=False, key="rec_cboe", label_visibility="collapsed",
                            help="Default is RH live (accurate, incl. after hours). Check to use the fast bulk "
                                 "CBOE feed instead (one request, real delta, ~15-min delayed; can go stale).")
    pricing = cp.segmented_control("Pricing", ["Bid", "Mid"], default="Bid", key="rec_pricing",
                                   help="Bid = the credit you actually collect (default) · "
                                        "Mid = (bid+mid)/2 blend — a step above bid, more optimistic") or "Bid"
    use_mid = pricing == "Mid"
    go = cg.button("▶ Go", use_container_width=True, type="primary",
                   help="Pull the option chains + price every pile at these settings")
    refresh = cr.button("↻ Refresh", use_container_width=True,
                        help="Reload the sheet (fast — no chains)")
    dte_live = (exp_sel - date.today()).days
    wlabel_live = f"{exp_sel:%-m/%-d}"

    if refresh:
        st.cache_data.clear()
        st.session_state.pop("rec_committed", None)
        st.session_state.pop("rec_priced", None)     # drop cached prices → clean reload
        st.rerun()
    if go:                                       # commit settings + pull fresh chains on ▶ Go
        st.cache_data.clear()
        st.session_state["rec_committed"] = {"dsel": dsel, "dte": int(dte_live),
                                             "wlabel": wlabel_live, "maxaor": int(maxaor_i),
                                             "minaor": int(minaor_i),
                                             "batch": st.session_state.get("rec_expbatch", "All")}
        st.session_state.pop("rec_priced", None)     # force a fresh pull on ▶ Go only

    committed = st.session_state.get("rec_committed")
    priced = bool(committed)
    eff_dsel = committed["dsel"] if priced else dsel     # pricing uses the COMMITTED Δ/expiry;
    dte_target = committed["dte"] if priced else dte_live   # Layout + Scope apply live
    wlabel = committed["wlabel"] if priced else wlabel_live
    max_aor = float(committed.get("maxaor") or 0) if priced else 0.0
    min_aor = float(committed.get("minaor", 15)) if priced else 15.0   # Auto floor (adjustable)
    auto = eff_dsel == "Auto"                   # Auto = highest strike ≤ orig with AOR ≥ 15% (per pile)
    target_delta = {"35Δ": 0.35, "30Δ": 0.30, "25Δ": 0.25, "20Δ": 0.20,
                    "15Δ": 0.15, "10Δ": 0.10}.get(eff_dsel, 0.20)

    df = gsheet.tradelog()
    if df.empty:
        st.info("TradeLog is empty.")
        return
    cols = {col.strip(): col for col in df.columns}

    def cell(row, name):
        col = cols.get(name)
        return row[col] if col is not None else ""

    # ── Break-even source: the blended Average Cost Basis (DCA folded in) is your TRUE
    #    break-even once you've bought more shares lower. FIRST SOURCE = the RecoveryPortfolio
    #    Google-Sheet tab (auto, no upload). A Fidelity CSV here is an optional manual override. ──
    with st.expander("📥 Break-even source — RecoveryPortfolio sheet (auto) · CSV override (optional)", expanded=False):
        # Live status for the auto sheet source.
        try:
            _rdf0 = gsheet.recoveryportfolio()
            _sn = 0
            if _rdf0 is not None and not _rdf0.empty and len(_rdf0) > 1:
                _h0 = [str(h).strip().lower() for h in _rdf0.values.tolist()[0]]
                _sn = (sum(1 for r in _rdf0.values.tolist()[1:]
                           if str(r[_h0.index("stock")]).strip().upper() not in ("", "CASH", "OPTIONS"))
                       if "stock" in _h0 else 0)
        except Exception:
            _sn = 0
        if _sn:
            st.caption(f"✓ **RecoveryPortfolio sheet** is live — {_sn} names. BREAK EVEN marked **avg** "
                       "pulls your blended Average Cost (DCA folded in) straight from the sheet, no upload. "
                       "Paste a fresh block into that tab whenever your Fidelity avg changes.")
        else:
            st.caption("RecoveryPortfolio sheet not reachable yet — paste a fresh block into that tab "
                       "(from the web Recovery Portfolio tool), or upload a CSV below.")
        up = st.file_uploader("Override: Fidelity positions CSV (Fidelity → Positions → Download)",
                              type=["csv"], key="rec_fid_up",
                              help="Optional. A manually uploaded CSV OVERRIDES the sheet's avg where "
                                   "present — use it for a fresher pull. Otherwise the sheet is used "
                                   "automatically. The blended avg replaces BREAK EVEN wherever it's set.")
        if up is not None:
            state.save_fidelity(rc.parse_fidelity(up.getvalue()), {"name": up.name})
        _fid_now, _fmeta = state.load_fidelity()
        if _fid_now:
            _nsh = sum(1 for x in _fid_now if x.get("pos_type") == "SHARE")
            st.caption(f"✓ CSV override active: **{(_fmeta or {}).get('name', 'Fidelity CSV')}** — "
                       f"{_nsh} share lots take precedence over the sheet.")

    # ── Build piles: PUT assignments give basis; keep only those with an OPEN covered call.
    #    Capture each pile's OPEN CC expiry (earliest) so we can group by expiry batch. ──
    lots: dict[tuple, list] = {}            # (stock,acct) → put-assignment lots (for per-share basis)
    cc_batch: dict[tuple, float] = {}       # (stock,acct,exp) → open-CC contracts = ONE batch
    cc_strk: dict[tuple, float] = {}        # (stock,acct,exp) → Σ(existing CC strike × qty) → weighted strike
    cc_free: dict[tuple, bool] = {}         # (stock,acct,exp) → True when the CC has LAPSED (Exp==Open==Close)
    cur_by_stock: dict[str, float] = {}
    for _, row in df.iterrows():
        stock = str(cell(row, "Stock")).strip().upper()
        if stock in ("", "CASH", "VAULT"):
            continue
        acct = str(cell(row, "Account")).strip().upper()
        status = str(cell(row, "Status")).upper()
        opt = str(cell(row, "Opt Typ")).upper()
        cur = _num(cell(row, "Current Price"))
        if cur > 0 and stock not in cur_by_stock:
            cur_by_stock[stock] = cur
        if status.startswith("ASSI") and "PUT" in opt:
            k = _num(cell(row, "Strike Price"))
            if k > 0:
                lots.setdefault((stock, acct), []).append(
                    (k, _num(cell(row, "Init Prem")), _num(cell(row, "Qty"))))
        elif status.startswith("OPEN") and "CALL" in opt:
            exp = _parse_date(cell(row, "Exp Date"))
            q = _num(cell(row, "Qty"))
            key = (stock, acct, exp)
            cc_batch[key] = cc_batch.get(key, 0.0) + q
            cc_strk[key] = cc_strk.get(key, 0.0) + _num(cell(row, "Strike Price")) * q
            # "free to write" = the prior CC lapsed: a zero-duration stub where Exp==Open==Close.
            # A batch counts as free only if EVERY contributing row is such a stub.
            _od, _cd = _parse_date(cell(row, "Open Date")), _parse_date(cell(row, "Close Date"))
            _same = bool(exp and _od and _cd and exp == _od == _cd)
            cc_free[key] = cc_free.get(key, True) and _same

    # Per-account weighted basis (strike & break-even) from the put assignments.
    basis: dict[tuple, tuple] = {}
    for (stock, acct), ll in lots.items():
        assh = int(round(sum(q for _, _, q in ll))) * 100
        if assh <= 0:
            continue
        basis[(stock, acct)] = (sum(k * q * 100 for k, _, q in ll) / assh,
                                sum((k - pm) * q * 100 for k, pm, q in ll) / assh)

    # Blended Average Cost Basis per (stock, acct) → the TRUE break-even after DCA.
    # FIRST SOURCE: the RecoveryPortfolio Google-Sheet tab (AvgCost col), pasted from
    # the web Fidelity-CSV tool — so no upload is needed. A manually uploaded CSV (the
    # expander above) then OVERRIDES it where present (fresher / intentional).
    fid_avg: dict[tuple, float] = {}
    avg_src: dict[tuple, str] = {}
    try:
        rdf = gsheet.recoveryportfolio()
    except Exception:
        rdf = None
    if rdf is not None and not rdf.empty and len(rdf) > 1:
        _rows = rdf.values.tolist()
        _hdr = [str(h).strip().lower() for h in _rows[0]]

        def _ci(*names):
            for n in names:
                if n in _hdr:
                    return _hdr.index(n)
            return -1
        _ia, _is, _iav = _ci("account"), _ci("stock"), _ci("avgcost", "avg cost", "avg")
        if _ia >= 0 and _is >= 0 and _iav >= 0:
            for r in _rows[1:]:
                stk = str(r[_is]).strip().upper() if _is < len(r) else ""
                if stk in ("", "CASH", "OPTIONS"):          # skip per-account CASH/OPTIONS rows
                    continue
                a = _num(r[_iav]) if _iav < len(r) else 0.0
                if a > 0:
                    key = (stk, str(r[_ia]).strip().upper())
                    fid_avg[key], avg_src[key] = a, "sheet"

    # SECOND SOURCE: a manually uploaded Fidelity positions CSV overrides the sheet.
    fid_pos, _ = state.load_fidelity()
    if fid_pos:
        for x in fid_pos:
            if x.get("pos_type") == "SHARE":
                a = _num(x.get("avg_cost"))
                if a > 0:
                    key = (str(x.get("underlying", "")).upper(),
                           str(x.get("acct", "")).upper())
                    fid_avg[key], avg_src[key] = a, "csv"

    # ONE pile per (stock, account, CC-expiry): quantity = that batch's CC contracts × 100.
    # A name with CCs at two expiries (e.g. IREN LLC 10/23 ×3 + 10/30 ×3) becomes two batches.
    piles = []
    for (stock, acct, exp), q in cc_batch.items():
        b = basis.get((stock, acct))
        fa = fid_avg.get((stock, acct))                 # Fidelity blended average (DCA folded in)
        bought = False
        if b is None:
            # Straight-bought shares — no put assignment, so there's no original strike. The basis
            # (break-even) comes entirely from the Fidelity Average Cost Basis. Needs the CSV loaded.
            if not (fa and fa > 0):
                continue                                # no assignment AND no Fidelity avg → can't price it
            wstrike, wbe, be_src, bought = fa, fa, "fid", True   # ORIG blank (shown "—"); BE = avg cost
        else:
            wstrike, wbe = b
            be_src = "log"                              # tracked basis = strike − premium collected
            if fa and fa < wbe:                         # DCA pulled the average below the tracked basis
                wbe, be_src = fa, "fid"
        shares = int(round(q)) * 100
        if shares <= 0:
            continue
        cur = cur_by_stock.get(stock, 0.0)
        cstrike = (cc_strk.get((stock, acct, exp), 0.0) / q) if q else 0.0   # existing open-CC strike
        under = (cur - wbe) / wbe * 100 if (cur and wbe) else None
        called = bool(cstrike > 0 and cur > cstrike)   # already above the CC → shares get called away there
        piles.append({"stock": stock, "acct": acct, "shares": shares, "wstrike": wstrike,
                      "wbe": wbe, "be_src": be_src, "bought": bought, "cur": cur, "under": under,
                      "cc_exp": exp, "cstrike": cstrike, "called": called,
                      "free": cc_free.get((stock, acct, exp), False)})
    piles.sort(key=lambda p: (p["stock"], p["acct"]))        # order by stock (then account)

    # 🎯 Pick flag — the closest third to a clean exit: among the piles actually FREE to write
    # (their prior CC lapsed — Exp==Open==Close), not already called away, rank by how near today's
    # price sits to BREAK EVEN (least underwater = most recoverable) and flag the top third. Piles
    # still under a live CC (future expiry) stay listed but are never flagged — you can't write yet.
    for p in piles:
        p["pick"] = False
    _elig = [p for p in piles if p.get("free") and not p.get("called") and p.get("under") is not None]
    _elig.sort(key=lambda p: p["under"], reverse=True)       # least-negative (closest to BE) first
    for p in _elig[:max(1, (len(_elig) + 2) // 3)]:          # ceil(n/3)
        p["pick"] = True

    # include / exclude: pick which piles to write CCs on — every premium / if-called / AOR total
    # below reflects only the selected ones (default = all).
    if piles:
        # ── Expiry-batch filter — price/show only ONE existing-CC batch (fewer CBOE pulls) or All ──
        def _batch_label(e):
            return e.strftime("%b %d, %Y") if isinstance(e, date) else "No expiry"
        batch_opts = ["All"] + [_batch_label(e) for e in
                                sorted({p["cc_exp"] for p in piles},
                                       key=lambda e: e if isinstance(e, date) else date.max)]
        with ceb:
            _bsel = st.selectbox("Expiry batch", batch_opts, key="rec_expbatch",
                                 help="Price & show only ONE existing-CC expiry batch — fewer CBOE pulls, "
                                      "faster ▶ Go. 'All' = every batch.")
        eff_batch = (committed or {}).get("batch", "All") if priced else _bsel
        if eff_batch != "All" and eff_batch not in batch_opts:
            eff_batch = "All"                                  # committed batch no longer exists → All
        if eff_batch != "All":
            piles = [p for p in piles if _batch_label(p["cc_exp"]) == eff_batch]
        if not piles:
            st.info(f"No piles in the {eff_batch} batch.")
            return

        sa_ct: dict = {}
        for p in piles:
            sa_ct[(p["stock"], p["acct"])] = sa_ct.get((p["stock"], p["acct"]), 0) + 1
        def _plabel(p):
            base = f"{p['stock']} {p['acct']}"
            if sa_ct[(p["stock"], p["acct"])] > 1 and isinstance(p["cc_exp"], date):
                base += f" · {p['cc_exp']:%b %d}"
            return base
        pkeys = [f"{p['stock']}|{p['acct']}|{p['cc_exp']}" for p in piles]
        plabels = {k: _plabel(p) for k, p in zip(pkeys, piles)}
        prev = st.session_state.get("rec_include", pkeys)
        n_on = len([k for k in prev if k in pkeys]) if prev else len(pkeys)
        with cs:                            # render into the top control row → everything on one line
            with st.popover(f"⚙ Scope · {n_on}/{len(pkeys)} piles", use_container_width=True):
                sel = set(st.multiselect("Write CCs on — totals (premium / if-called / AOR) reflect only these",
                                          pkeys, default=pkeys, format_func=lambda k: plabels[k],
                                          key="rec_include", label_visibility="collapsed"))
        for p, k in zip(piles, pkeys):     # flag, don't filter — excluded rows stay visible (greyed, ✗)
            p["incl"] = k in sel
    if not piles:
        st.info("No assigned-share piles found.")
        return

    _apply_deploy_qty(piles)     # read saved per-pile deploy qty (sets p["dep"]; default = full lots)
                                 # — the editable panel renders AFTER the tables (see end of render)

    underwater = sum(1 for p in piles if (p["under"] or 0) < 0)
    unreal = sum((p["cur"] - p["wbe"]) * p.get("dep", p["shares"]) for p in piles if p["cur"])

    # ── CC suggestions — pulled ONLY on ▶ Go (no chain fetch on load; screen never freezes).
    #    A live progress bar shows which ticker is pricing. ──
    sug: dict = {}              # per-stock suggestion (fixed-Δ mode)
    sugp: dict = {}             # per-pile suggestion (Auto mode — strike depends on orig/BE)
    walls: dict = {}            # per-stock GEX call wall (resistance ceiling)
    if priced:
        # Price ONLY when the committed settings are new. A plain rerun (changing Δ, Max AOR,
        # expiry, layout or Scope without pressing ▶ Go) reuses the stored prices — no chain pull,
        # no progress bar, no freeze. ▶ Go / ↻ Refresh clear the store above and force a fresh pull.
        sig = (eff_dsel, int(dte_target), int(max_aor), int(min_aor), bool(cboe_only), eff_batch)
        store = st.session_state.get("rec_priced")
        if store and store.get("sig") == sig:
            sug, sugp = store["sug"], store["sugp"]
            walls = store.get("walls", {})
        else:
            walls: dict = {}
            stocks = sorted({p["stock"] for p in piles})
            _bar = st.progress(0.0, text=f"Pulling option chains… 0/{len(stocks)}")
            if auto:
                cand_cache: dict = {}
                for i, s in enumerate(stocks, 1):
                    _bar.progress(i / len(stocks), text=f"Pricing {s} … {i}/{len(stocks)}")
                    cand_cache[s] = _cc_candidates(s, cur_by_stock.get(s, 0.0), dte_target, cboe_first=cboe_only, use_mid=use_mid)
                for p in piles:
                    sugp[(p["stock"], p["acct"], p["cc_exp"])] = _auto_pick(
                        cand_cache.get(p["stock"], []), p["wstrike"], p["wbe"], min_aor, max_aor)
            else:
                # orig assigned strike per stock (min across its piles) → lets the Δ-picker lift the
                # AOR cap once a suggested strike reaches full recovery (see _cc_suggest `orig`).
                orig_by_stock: dict = {}
                for p in piles:
                    w = p.get("wstrike") or 0.0
                    if w > 0:
                        orig_by_stock[p["stock"]] = min(orig_by_stock.get(p["stock"], 9e9), w)
                for i, s in enumerate(stocks, 1):
                    _bar.progress(i / len(stocks), text=f"Pricing {s} … {i}/{len(stocks)}")
                    sug[s] = _cc_suggest(s, cur_by_stock.get(s, 0.0), target_delta, dte_target, max_aor,
                                         cboe_first=cboe_only, use_mid=use_mid,
                                         orig=orig_by_stock.get(s, 0.0))
            # GEX call wall per stock (resistance ceiling) — reuses the Price Wall engine on a full chain.
            for i, s in enumerate(stocks, 1):
                _bar.progress(i / len(stocks), text=f"Call walls … {i}/{len(stocks)}")
                walls[s] = _call_wall(s, int(dte_target) + 14, cboe_first=cboe_only)
            _bar.empty()
            st.session_state["rec_priced"] = {"sig": sig, "sug": sug, "sugp": sugp, "walls": walls}

    def pick(p):                 # one accessor for both modes (None until priced)
        return sugp.get((p["stock"], p["acct"], p["cc_exp"])) if auto else sug.get(p["stock"])

    def wall(p):                 # GEX call wall (resistance ceiling) for this name, or None
        return walls.get(p["stock"])

    def _reserve(p):             # capital locked = the price the shares actually LEAVE at × qty
        sh = p.get("dep", p["shares"])
        if p.get("called"):                          # already ITM on the existing CC → leaves at that strike
            return p["cstrike"] * sh
        s = pick(p)
        if s and s.get("strike") and s["strike"] < p["cur"]:   # new CC is ITM → leaves at the NEW strike
            return s["strike"] * sh
        return p["cur"] * sh                          # OTM new CC → shares still held at current value

    # ── PDF export (only once priced) — the covered-call plan, per-expiry, as a printable sheet.
    #    Placed UP HERE under the controls (not buried below the tables) so it's easy to find. ──
    if priced:
        _mode_lbl = f"Auto ≥{int(min_aor)}% AOR" if auto else f"{int(target_delta * 100)}Δ"
        if max_aor:
            _mode_lbl += f" · cap {int(max_aor)}%"
        _pc, _ = st.columns([1, 3])
        with _pc:
            try:
                st.download_button(
                    "⬇ Download PDF", type="primary", use_container_width=True,
                    data=_recovery_pdf(piles, pick, _reserve, wlabel, _mode_lbl, pricing),
                    file_name=f"JP_Recovery_CoveredCalls_{date.today():%Y-%m-%d}.pdf",
                    mime="application/pdf",
                    help="The covered-call plan (economics + each expiry batch) as a landscape PDF.")
            except Exception as e:
                st.caption(f"PDF n/a: {e}")

    _recovery_display(c, piles, pick, _reserve, wall, priced, auto, layout, wlabel,
                      target_delta, min_aor, max_aor, unreal)

    _qty_editor(c, piles)        # editable per-pile deploy quantity — BELOW the result table (Jigar)
    _recovery_rules(c)           # "how this tool picks the strike" explainer — last
