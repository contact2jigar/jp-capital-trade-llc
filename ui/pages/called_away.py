"""⚠️ CC Guard — two covered-call watch tables on your assigned-share piles:

  1. CALLED-AWAY RISK — CCs expiring THIS WEEK written BELOW the original assigned strike (called =
     a realized loss), ranked by risk (worse of distance-to-strike & live Δ), with roll-UP ideas.
  2. DEAD-MONEY CCs — CCs at/above the original strike on a deep-underwater name, so the strike is
     far OTM and earns almost nothing; shows roll-DOWN ideas to collect real premium.

Both reconstruct the original strike from the PUT-assignment rows (same as the Recovery Tool) and
price roll candidates with the Recovery Tool's Auto rule: the highest strike ≤ ORIG keeping AOR ≥ 15%.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import streamlit as st

from services import gsheet, option_chain
from logic.market_calendar import market_expiry
from ui.rules_card import rules_card
from ui.pages.recovery import _cc_candidates as _roll_cands, _auto_pick   # ~Nwk candidates + Auto rule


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


def _m2(v: float) -> str:
    return f"${v:,.2f}"


def _money(v: float) -> str:
    return ("-$" if v < 0 else "$") + f"{abs(v):,.0f}"


def _this_friday() -> date:
    t = date.today()
    fri = t + timedelta(days=(4 - t.weekday()) % 7)      # 0=Mon … 4=Fri
    return market_expiry(fri)                            # roll back off holidays (Christmas → Thu)


@st.cache_data(ttl=120, show_spinner=False)
def _call_deltas(stock: str, max_dte: int) -> dict:
    """{(dte, strike) → call delta} from the live chain, for looking up a specific CC's delta."""
    df = option_chain.load_chain(stock, max_dte=max_dte + 7, cboe_first=False)  # RH-first everywhere
    if df is None or df.empty or "type" not in df.columns:
        return {}
    calls = df[df["type"] == "call"]
    out: dict = {}
    for _, r in calls.iterrows():
        d = abs(_num(r.get("delta")))
        if d > 0:
            out[(int(r.get("dte") or 0), round(_num(r.get("strike")), 1))] = d
    return out


def _lookup_delta(deltas: dict, cc_dte: int, strike: float) -> float | None:
    """Nearest (dte, strike) call delta to the CC we're watching."""
    if not deltas:
        return None
    best, bestcost = None, 9e9
    for (d, k), dv in deltas.items():
        cost = abs(d - cc_dte) * 2 + abs(k - strike)     # prefer same expiry, then nearest strike
        if cost < bestcost:
            bestcost, best = cost, dv
    return best


def _risk(dist: float, delta: float | None) -> tuple[int, str, str]:
    """(rank, label, color-key) — rank 0 = most at risk. Worse of distance & delta."""
    d_rank = 0 if dist >= 0 else 1 if dist >= -0.03 else 2 if dist >= -0.08 else 3
    x_rank = 3 if delta is None else (0 if delta >= 0.50 else 1 if delta >= 0.30
                                      else 2 if delta >= 0.15 else 3)
    rank = min(d_rank, x_rank)
    return {0: (0, "🔴 ITM", "neg"), 1: (1, "🟠 HIGH", "amber"),
            2: (2, "🟡 WATCH", "gold"), 3: (3, "🟢 SAFE", "pos")}[rank]


def _roll_up(cands: list, cc_strike: float, orig: float, min_aor: float = 15.0) -> dict | None:
    """Roll-UP: HIGHEST strike ABOVE the current CC but ≤ ORIG keeping AOR ≥ 15% (upside + income)."""
    elig = [x for x in cands if cc_strike < x["strike"] <= orig + 1e-6 and (x["aor"] or 0) >= min_aor]
    return max(elig, key=lambda x: x["strike"], default=None)


def _roll_exp(picks: list) -> str:
    """ ' · Nov 13' — the expiry those roll candidates land on (first non-empty), for the header."""
    for p in picks:
        if p and p.get("exp"):
            d = _parse_date(p["exp"])
            if d:
                return f" · {d:%b %d}"
    return ""


def render(c: dict) -> None:
    text, mut = c["text"], c["muted"]
    pos, neg = c["pos"], c["neg"]
    amber, gold = c.get("amber", "#d97706"), c.get("gold", "#b8860b")
    border, raised = c["border"], c["raised"]
    blue, purple = c.get("blue", "#3b82f6"), c.get("accent", "#8b5cf6")
    colmap = {"pos": pos, "neg": neg, "amber": amber, "gold": gold}

    today, fri = date.today(), _this_friday()
    horizon = today + timedelta(days=21)                 # dead-money table looks out ~3 weeks
    df = gsheet.tradelog()
    if df.empty:
        st.info("TradeLog is empty.")
        return
    cols = {col.strip(): col for col in df.columns}

    def cell(row, name):
        col = cols.get(name)
        return row[col] if col is not None else ""

    # ── basis (original assigned strike) per (stock, acct) from PUT assignments ──
    lots: dict[tuple, list] = {}
    cur_by_stock: dict[str, float] = {}
    for _, r in df.iterrows():
        stock = str(cell(r, "Stock")).strip().upper()
        if stock in ("", "CASH", "VAULT"):
            continue
        acct = str(cell(r, "Account")).strip().upper()
        cur = _num(cell(r, "Current Price"))
        if cur > 0 and stock not in cur_by_stock:
            cur_by_stock[stock] = cur
        if str(cell(r, "Status")).upper().startswith("ASSI") and "PUT" in str(cell(r, "Opt Typ")).upper():
            k = _num(cell(r, "Strike Price"))
            if k > 0:
                lots.setdefault((stock, acct), []).append((k, _num(cell(r, "Init Prem")), _num(cell(r, "Qty"))))
    basis: dict[tuple, float] = {}
    be_by: dict[tuple, float] = {}
    for (stock, acct), ll in lots.items():
        sh = sum(q for _, _, q in ll)
        if sh > 0:
            basis[(stock, acct)] = sum(k * q for k, _, q in ll) / sh            # weighted original strike
            be_by[(stock, acct)] = sum((k - pm) * q for k, pm, q in ll) / sh    # weighted break-even

    # ── split open CCs into the two tables ──
    atrisk_rows, dead_rows = [], []
    for _, r in df.iterrows():
        if not str(cell(r, "Status")).upper().startswith("OPEN") or "CALL" not in str(cell(r, "Opt Typ")).upper():
            continue
        exp = _parse_date(cell(r, "Exp Date"))
        if exp is None or exp < today:
            continue
        stock = str(cell(r, "Stock")).strip().upper()
        acct = str(cell(r, "Account")).strip().upper()
        orig = basis.get((stock, acct))
        strike = _num(cell(r, "Strike Price"))
        cur = cur_by_stock.get(stock, 0.0)
        if orig is None or strike <= 0:
            continue
        base = {"stock": stock, "acct": acct, "exp": exp, "strike": strike, "orig": orig,
                "be": be_by.get((stock, acct), orig), "cur": cur,
                "shares": int(round(_num(cell(r, "Qty")))) * 100, "dte": (exp - today).days}
        if exp <= fri and strike < orig:                              # 1) this week, below cost → risk
            atrisk_rows.append(base)
        elif exp <= horizon and strike >= orig and 0 < cur < strike:  # 2) ≥ cost, deep OTM → dead money
            dead_rows.append(base)

    def acct_c(a):  # account tag color
        return blue if a == "IRA" else purple

    def _rollcell(roll, td, be, orig):
        if not roll:
            return f"<td style='{td};text-align:right;color:{mut}'>—</td>" * 3
        ap = " <span style='font-size:8px;color:" + mut + "'>~</span>" if roll.get("approx") else ""
        k = roll["strike"]
        scol = pos if k >= be - 1e-6 else neg                 # green clears break-even, red below it
        badge = (f" <span style='background:{pos};color:#fff;font-size:8px;font-weight:800;"
                 f"padding:1px 4px;border-radius:4px;vertical-align:middle'>ORIG</span>"
                 if k >= orig - 1e-6 else "")                 # at/above the original strike = full recovery
        return (f"<td style='{td};text-align:right;color:{scol};font-weight:700'>{_m2(k)}{badge}</td>"
                f"<td style='{td};text-align:right;color:{pos}'>{_money(roll['prem'] * 100)}{ap}</td>"
                f"<td style='{td};text-align:right;color:{gold};font-weight:700'>{roll['aor']:.0f}%</td>")

    st.markdown(f"<div style='font-size:22px;font-weight:800;color:{text}'>🩺 CC Guard "
                f"<span style='font-size:14px;font-weight:700;color:{mut}'>· exp {fri:%a %b %d}</span></div>",
                unsafe_allow_html=True)

    # ============================ TABLE 1 — CALLED-AWAY RISK ============================
    if atrisk_rows:
        stocks = {r["stock"] for r in atrisk_rows}
        maxd = max(r["dte"] for r in atrisk_rows)
        dcache = {s: _call_deltas(s, maxd) for s in stocks}
        with st.spinner("Pricing roll-ups…"):
            r2 = {s: _roll_cands(s, cur_by_stock.get(s, 0.0), 2) for s in stocks}
            r3 = {s: _roll_cands(s, cur_by_stock.get(s, 0.0), 3) for s in stocks}
        for r in atrisk_rows:
            r["dist"] = (r["cur"] - r["strike"]) / r["strike"] if r["strike"] else 0.0
            r["delta"] = _lookup_delta(dcache.get(r["stock"], {}), r["dte"], r["strike"])
            r["rank"], r["rlabel"], r["rcol"] = _risk(r["dist"], r["delta"])
            r["loss"] = (r["strike"] - r["orig"]) * r["shares"]
            r["ru2"] = _roll_up(r2.get(r["stock"], []), r["strike"], r["orig"])
            r["ru3"] = _roll_up(r3.get(r["stock"], []), r["strike"], r["orig"])
        atrisk_rows.sort(key=lambda r: (r["rank"], -r["dist"]))
        hot = [r for r in atrisk_rows if r["rank"] <= 1]
        tot_loss = sum(r["loss"] for r in hot)
        exps = sorted({r["exp"] for r in atrisk_rows})
        exp_lbl = f"{exps[0]:%a %b %d}" if len(exps) == 1 else f"{exps[0]:%b %d}–{exps[-1]:%b %d}"
        esc = lambda s: s.replace("$", "&#36;")
        risk_note = (f" <span style='color:{mut};font-size:12px'>· <b style='color:{neg}'>{len(hot)}</b> at risk · "
                     f"if called {esc(_money(tot_loss))}</span>") if hot else ""
        st.markdown(f"##### 🔴 Called-away risk · {len(atrisk_rows)}{risk_note}", unsafe_allow_html=True)
        groups = [("", 2, mut), ("THIS-WEEK CC", 8, text),
                  (f"ROLL → +2w{_roll_exp([r['ru2'] for r in atrisk_rows])}", 3, pos),
                  (f"ROLL → +3w{_roll_exp([r['ru3'] for r in atrisk_rows])}", 3, pos)]
        grow = "".join(f"<th colspan='{n}' style='background:{raised};color:{col};border-bottom:1px solid {border};"
                       f"padding:5px 8px;text-align:center;font-weight:900;font-size:10px;letter-spacing:.5px;"
                       f"text-transform:uppercase'>{g}</th>" for g, n, col in groups)
        hdrs = ["STOCK", "ACCT", "CC STRIKE", "ORIG STRIKE", "BREAK EVEN", "CURRENT", "Δ", "DIST", "LOSS IF CALLED",
                "RISK", "STRIKE", "PREM", "AOR", "STRIKE", "PREM", "AOR"]
        th = "".join(f"<th style='text-align:{a};padding:6px 10px;color:{mut};font-size:9.5px;font-weight:700;"
                     f"letter-spacing:.3px;text-transform:uppercase;background:{raised};border-bottom:1px solid {border}'>{h}</th>"
                     for h, a in zip(hdrs, ["left", "left"] + ["right"] * 14))
        body = ""
        for r in atrisk_rows:
            rc = colmap.get(r["rcol"], text)
            d_txt = f"Δ{r['delta']:.2f}" if r["delta"] is not None else "—"
            be_col = pos if r["strike"] >= r["be"] else neg
            td = f"padding:7px 10px;border-bottom:1px solid {border};font-variant-numeric:tabular-nums"
            body += (f"<tr><td style='{td};color:{text};font-weight:800'>{r['stock']}</td>"
                     f"<td style='{td};color:{acct_c(r['acct'])};font-weight:800'>{r['acct']}</td>"
                     f"<td style='{td};text-align:right;color:{text};font-weight:700'>{_m2(r['strike'])}</td>"
                     f"<td style='{td};text-align:right;color:{mut}'>{_m2(r['orig'])}</td>"
                     f"<td style='{td};text-align:right;color:{be_col};font-weight:700'>{_m2(r['be'])}</td>"
                     f"<td style='{td};text-align:right;color:{text}'>{_m2(r['cur'])}</td>"
                     f"<td style='{td};text-align:right;color:{rc};font-weight:700'>{d_txt}</td>"
                     f"<td style='{td};text-align:right;color:{rc};font-weight:700'>{r['dist'] * 100:+.1f}%</td>"
                     f"<td style='{td};text-align:right;color:{neg};font-weight:700'>{_money(r['loss'])}</td>"
                     f"<td style='{td};text-align:right;color:{rc};font-weight:800'>{r['rlabel']}</td>"
                     f"{_rollcell(r['ru2'], td, r['be'], r['orig'])}{_rollcell(r['ru3'], td, r['be'], r['orig'])}</tr>")
        st.markdown(f"<div style='overflow:auto;border:1px solid {border};border-radius:10px;margin-top:6px'>"
                    f"<table style='width:100%;border-collapse:collapse;font-size:12.5px'>"
                    f"<thead><tr>{grow}</tr><tr>{th}</tr></thead><tbody>{body}</tbody></table></div>",
                    unsafe_allow_html=True)
    else:
        st.caption("🔴 Called-away risk: no below-cost CCs expiring this week. ✅")

    # ============================ TABLE 2 — DEAD-MONEY CCs ============================
    if dead_rows:
        stocks = {r["stock"] for r in dead_rows}
        maxd2 = max(r["dte"] for r in dead_rows)
        dc2 = {s: _call_deltas(s, maxd2) for s in stocks}
        with st.spinner("Pricing roll-downs…"):
            d1 = {s: _roll_cands(s, cur_by_stock.get(s, 0.0), 1) for s in stocks}
            d2 = {s: _roll_cands(s, cur_by_stock.get(s, 0.0), 2) for s in stocks}
        for r in dead_rows:
            r["otm"] = (r["cur"] - r["strike"]) / r["strike"] if r["strike"] else 0.0
            r["delta"] = _lookup_delta(dc2.get(r["stock"], {}), r["dte"], r["strike"])
            r["rd1"] = _auto_pick(d1.get(r["stock"], []), r["orig"], r["orig"], 15.0)
            r["rd2"] = _auto_pick(d2.get(r["stock"], []), r["orig"], r["orig"], 15.0)
        dead_rows.sort(key=lambda r: r["otm"])            # deepest-OTM (deadest) first
        st.markdown("<div style='height:10px'></div>", unsafe_allow_html=True)
        st.markdown(f"##### 🪜 Dead-money CCs — Roll-down · {len(dead_rows)}")
        groups = [("", 2, mut), ("CURRENT CC", 7, text),
                  (f"ROLL DOWN ~1w{_roll_exp([r['rd1'] for r in dead_rows])}", 3, pos),
                  (f"ROLL DOWN ~2w{_roll_exp([r['rd2'] for r in dead_rows])}", 3, pos)]
        grow = "".join(f"<th colspan='{n}' style='background:{raised};color:{col};border-bottom:1px solid {border};"
                       f"padding:5px 8px;text-align:center;font-weight:900;font-size:10px;letter-spacing:.5px;"
                       f"text-transform:uppercase'>{g}</th>" for g, n, col in groups)
        hdrs = ["STOCK", "ACCT", "CC STRIKE", "ORIG STRIKE", "BREAK EVEN", "CURRENT", "Δ", "OTM", "EXP",
                "STRIKE", "PREM", "AOR", "STRIKE", "PREM", "AOR"]
        th = "".join(f"<th style='text-align:{a};padding:6px 10px;color:{mut};font-size:9.5px;font-weight:700;"
                     f"letter-spacing:.3px;text-transform:uppercase;background:{raised};border-bottom:1px solid {border}'>{h}</th>"
                     for h, a in zip(hdrs, ["left", "left"] + ["right"] * 6 + ["left"] + ["right"] * 6))
        body = ""
        for r in dead_rows:
            d_txt = f"Δ{r['delta']:.2f}" if r["delta"] is not None else "—"
            td = f"padding:7px 10px;border-bottom:1px solid {border};font-variant-numeric:tabular-nums"
            body += (f"<tr><td style='{td};color:{text};font-weight:800'>{r['stock']}</td>"
                     f"<td style='{td};color:{acct_c(r['acct'])};font-weight:800'>{r['acct']}</td>"
                     f"<td style='{td};text-align:right;color:{text};font-weight:700'>{_m2(r['strike'])}</td>"
                     f"<td style='{td};text-align:right;color:{mut}'>{_m2(r['orig'])}</td>"
                     f"<td style='{td};text-align:right;color:{mut}'>{_m2(r['be'])}</td>"
                     f"<td style='{td};text-align:right;color:{text}'>{_m2(r['cur'])}</td>"
                     f"<td style='{td};text-align:right;color:{mut};font-weight:700'>{d_txt}</td>"
                     f"<td style='{td};text-align:right;color:{mut};font-weight:700'>{r['otm'] * 100:+.0f}%</td>"
                     f"<td style='{td};color:{mut}'>{r['exp']:%a %b %d}</td>"
                     f"{_rollcell(r['rd1'], td, r['be'], r['orig'])}{_rollcell(r['rd2'], td, r['be'], r['orig'])}</tr>")
        st.markdown(f"<div style='overflow:auto;border:1px solid {border};border-radius:10px;margin-top:6px'>"
                    f"<table style='width:100%;border-collapse:collapse;font-size:12.5px'>"
                    f"<thead><tr>{grow}</tr><tr>{th}</tr></thead><tbody>{body}</tbody></table></div>",
                    unsafe_allow_html=True)
    else:
        st.caption("💤 Dead-money CCs: none at/above cost sitting deep OTM. ✅")

    rules_card(c,
               "Watches the covered calls on your assigned-share piles and suggests rolls that "
               "<b>collect premium without locking a loss</b> — never below AOR 15%.",
               [("Called-away risk", "open CC strike BELOW original, expiring this week (called = realized loss)"),
                ("Dead-money", "CC at/above original but deep OTM (cur &lt; strike) — earns almost nothing"),
                ("Risk flag", "worse of distance-to-strike and live Δ → 🔴 ITM / 🟠 HIGH / 🟡 WATCH / 🟢 SAFE"),
                ("Roll pick (Auto rule)", "highest strike ≤ ORIG keeping AOR ≥ 15%"),
                ("Liquidity guard", "skips junk-spread / dead strikes so the roll is actually fillable"),
                ("Roll-up (+2w / +3w)", "stays ABOVE the current CC for upside + income"),
                ("Roll-down (~1w / ~2w)", "brings the strike IN a week or two to collect real premium"),
                ("Strike color", "green ≥ break-even, red below; ORIG badge = at/above original (full recovery)"),
                ("~ marker", "priced off last (no live bid)")])
