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
from ui.pages.stock_scope import ticker_signals, signals_html, signals_header_html
from ui.rules_card import rules_card

# Friendly labels for the known accounts (numbers from the real Fidelity export).
# Any account present in the CSV but not listed here falls back to its Account-name column.
ACCT_NAMES = {
    "148537624": "IRA",             # Traditional IRA
    "Z52229635": "LLC",             # Limited Liability Company
    "270254439": "Rollover IRA",
    "264825991": "Roth IRA",        # canonical label — matches the JPDataRepository tables (iPhone store keys by exact label)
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
    """{(STOCK, ACCT): (break_even_per_share, assign_avg_per_share)} from the TradeLog PUT-assignment
    rows — break-even = weighted (strike − premium); assign = weighted raw assignment strike (the price
    you were PUT the shares at). Same source the Recovery TOOL uses (BREAK EVEN + ORIG STRIKE)."""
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
            be = sum((k - pm) * q for k, pm, q in ll) / sh        # weighted break-even / share
            assign = sum(k * q for k, _, q in ll) / sh            # weighted raw assignment strike / share
            out[key] = (be, assign)
    return out


def _tradelog_cc_strikes() -> dict:
    """{(STOCK, ACCT): [(strike, contracts), ...]} — the CURRENT open short covered-call strikes from the
    TradeLog (Status OPEN, Opt Typ CALL, sold B/S='S' so long hedge calls / LEAPs drop out). This is the
    price the shares would actually be CALLED AWAY at today — the Current Strike column + the If Called math.
    A name can have several (a laddered CC across strikes/expiries)."""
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

    out: dict = {}
    for _, row in df.iterrows():
        if not str(cell(row, "Status")).upper().startswith("OPEN"):
            continue
        if str(cell(row, "Opt Typ")).strip().upper() != "CALL":
            continue
        if str(cell(row, "B / S")).strip().upper() == "B":          # long call (hedge) → not a covered call
            continue
        stock = str(cell(row, "Stock")).strip().upper()
        acct = str(cell(row, "Account")).strip().upper()
        k = _num(cell(row, "Strike Price"))
        q = _num(cell(row, "Qty"))
        if stock and acct and k > 0 and q > 0:
            out.setdefault((stock, acct), []).append((k, q))
    return out


def _parse_date(s):
    """TradeLog dates are M/D/YY or M/D/YYYY. → datetime.date, or None."""
    import datetime
    s = str(s).strip()
    if not s or s.lower() == "nan":
        return None
    for fmt in ("%m/%d/%y", "%m/%d/%Y"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def _tradelog_premium(lots_map: dict) -> dict:
    """{(STOCK, ACCT): premium_$ collected AFTER the assignment(s) that make up the CURRENT shares}.
    Jigar's rule (Nov 23): look back only as many of the MOST-RECENT assignments as you hold lots now
    — 2 lots → the last 2 assignments, 1 lot → only the last — then sum SELL premium (B/S='S', so bought
    LEAPs/hedges drop out) with Open Date on/after that anchor date. Init Prem × Qty × 100 (Trade-History
    convention). Only names with a TradeLog PUT assignment get a number; the rest show '—'. DISPLAY ONLY —
    never feeds the recovery math; it's "how much the CCs have paid me since I got stuck with these shares."""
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

    # pass 1 — collect each (stock, acct)'s PUT-assignment events: (date, contracts)
    events: dict = {}
    for _, row in df.iterrows():
        if not str(cell(row, "Status")).upper().startswith("ASSI"):
            continue
        if "PUT" not in str(cell(row, "Opt Typ")).upper():
            continue
        stock = str(cell(row, "Stock")).strip().upper()
        acct = str(cell(row, "Account")).strip().upper()
        if not stock or not acct:
            continue
        d = _parse_date(cell(row, "Close Date")) or _parse_date(cell(row, "Exp Date")) or _parse_date(cell(row, "Open Date"))
        if d is None:
            continue
        events.setdefault((stock, acct), []).append((d, _num(cell(row, "Qty"))))

    # anchor = date of the oldest assignment still part of the current holding (walk newest→oldest
    # until the accumulated contracts cover the lots held now; if assignments < lots, oldest wins)
    anchor: dict = {}
    for key, evs in events.items():
        evs = sorted((e for e in evs if e[0]), key=lambda e: e[0], reverse=True)
        if not evs:
            continue
        need = max(1, int(round(lots_map.get(key, 1))))
        cum = 0.0
        a = evs[-1][0]
        for d, q in evs:
            a = d
            cum += q
            if cum >= need:
                break
        anchor[key] = a

    # pass 2 — SELL premium collected on/after the anchor date
    out: dict = {}
    for _, row in df.iterrows():
        if str(cell(row, "B / S")).strip().upper() != "S":
            continue
        key = (str(cell(row, "Stock")).strip().upper(), str(cell(row, "Account")).strip().upper())
        a = anchor.get(key)
        if a is None:
            continue
        od = _parse_date(cell(row, "Open Date"))
        if od is None or od < a:
            continue
        prem = _num(cell(row, "Init Prem")) * _num(cell(row, "Qty")) * 100
        if prem > 0:
            out[key] = out.get(key, 0.0) + prem
    return out


def _fill_missing_basis(accts: dict) -> int:
    """Attach the raw assignment price (r['assign']) to EVERY row that has a TradeLog assignment, and
    for holdings Fidelity gave no cost basis (no_cost, e.g. TSLA) fall back to the TradeLog break-even
    for the Avg Cost. Rows with no TradeLog assignment keep assign=None. Returns count of basis-fills."""
    bmap = _tradelog_basis()
    lots_map = {(r["stock"].upper(), rec["label"].upper()): r["qty"] / 100.0   # current lots held per name
                for rec in accts.values() for r in rec["shares"]}
    pmap = _tradelog_premium(lots_map)                   # premium collected AFTER the current lots' assignment(s)
    ccmap = _tradelog_cc_strikes()                       # current open covered-call strikes → Current Strike / If Called
    if not bmap and not pmap and not ccmap:
        return 0
    n = 0
    for rec in accts.values():
        acct = rec["label"].upper()
        for r in rec["shares"]:
            r["prem_collected"] = pmap.get((r["stock"].upper(), acct), 0.0)
            r["cc_strikes"] = ccmap.get((r["stock"].upper(), acct), [])
            tl = bmap.get((r["stock"].upper(), acct))
            if tl:
                r["assign"] = tl[1]                      # raw assignment price → the Assign $ column (all rows)
            if r.get("no_cost") and tl:
                be_px = tl[0]
                if be_px > 0:
                    r["avg"] = be_px
                    r["be"] = be_px * r["qty"]
                    r["gap"] = r["be"] - r["now"]
                    r["gap_pct"] = (be_px / r["now_px"] - 1) * 100 if r["now_px"] else 0.0
                    r.pop("no_cost", None)
                    r["basis_src"] = "TL"                # break-even came from the TradeLog, not Fidelity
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


def _sheet_tsv(sections, ath_map=None) -> str:
    """Tab-separated rows for the manual bridge: paste into a 'RecoveryPortfolio' sheet tab,
    which the iPhone reads. One row per stock holding, plus a CASH and an OPTIONS row per
    account (NowVal = AtAvgVal for those, since only stocks recover) so the iPhone can sum
    every row and still tie each account's portfolio total to Fidelity.
    Col I = ATH (account all-time high, repeated on each stock row; only IRA & LLC have one).
    Col J = PremCollected (total option premium ever collected on that ticker — display only)."""
    ath_map = ath_map or {}
    lines = ["Account\tStock\tShares\tAvgCost\tNowPx\tNowVal\tAtAvgVal\tAssignCost\tATH\tPremCollected"]
    for _num_, rec, _R in sections:
        label = rec["label"]
        ath = ath_map.get(label, 0.0)
        ath_s = f"{ath:.2f}" if ath > 0 else ""
        for r in rec["shares"]:
            assign = f"{r['assign']:.4f}" if r.get("assign") else ""   # col H = raw assignment price (TradeLog)
            prem = f"{r['prem_collected']:.2f}" if r.get("prem_collected") else ""   # col J = premium collected
            lines.append(f"{label}\t{r['stock']}\t{r['qty']:g}\t{r['avg']:.4f}\t"
                         f"{r['now_px']:.4f}\t{r['now']:.2f}\t{r['be']:.2f}\t{assign}\t{ath_s}\t{prem}")
        if abs(rec["cash"]) > 0.005:
            lines.append(f"{label}\tCASH\t\t\t\t{rec['cash']:.2f}\t{rec['cash']:.2f}\t\t\t")
        if abs(rec["opt"]) > 0.005:
            lines.append(f"{label}\tOPTIONS\t\t\t\t{rec['opt']:.2f}\t{rec['opt']:.2f}\t\t\t")
    return "\n".join(lines)


ASSETS_HEADER = ["account", "symbol", "shares", "average_cost",
                 "assignment_strike", "target_exit_price", "last_px", "updated"]


def _numstr(v, spec: str = "g") -> str:
    """Format a number for the sheet, or '' for missing / NaN / inf — so a blank cell stays
    blank instead of being written as the literal text 'nan'."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return ""
    if f != f or f == float("inf") or f == float("-inf"):   # NaN or infinity
        return ""
    return format(f, spec)


def _keepable(v) -> str:
    """A retained sheet value, or '' when it's blank or a stray 'nan'/'none' placeholder."""
    s = str(v).strip()
    return "" if s.lower() in ("", "nan", "none") else s


def _repo_asset_rows(sections) -> tuple[list, dict]:
    """Build the PortfolioAssets rows (header order above) + {label: (cash, opt)} from the parsed
    holdings, RETAINING each row's target_exit_price (and assignment_strike when TradeLog has none)
    from the current PortfolioAssets table. last_px = the fresh live/CSV price. Shared by the one-click
    sync and the manual-paste fallback so both emit the identical new-format table."""
    from datetime import date as _date
    from config import sheet as _cfg

    today = _date.today().isoformat()
    keep_exit: dict = {}
    keep_assign: dict = {}
    try:
        cur = gsheet.read_published_csv(_cfg.DATA_REPO_ID, _cfg.data_repo_gid("portfolio_assets"))
        if cur is not None and not cur.empty:
            for _, r in cur.iterrows():
                k = (str(r.get("account", "")).strip().upper(), str(r.get("symbol", "")).strip().upper())
                te = _keepable(r.get("target_exit_price", ""))
                if te:
                    keep_exit[k] = te
                asg = _keepable(r.get("assignment_strike", ""))
                if asg:
                    keep_assign[k] = asg
    except Exception:
        pass

    rows: list = []
    acct_meta: dict = {}            # label -> (cash, opt)
    for _num_, rec, _R in sections:
        label = rec["label"]
        acct_meta[label] = (rec.get("cash", 0.0), rec.get("opt", 0.0))
        for r in rec["shares"]:
            k = (label.upper(), r["stock"].upper())
            assign = _numstr(r.get("assign")) or keep_assign.get(k, "")
            rows.append([label, r["stock"], _numstr(r.get("qty")), _numstr(r.get("avg"), ".4f"),
                         assign, keep_exit.get(k, ""),
                         _numstr(r.get("now_px", r.get("avg")), ".4f"), today])
    return rows, acct_meta


def _assets_tsv(sections) -> str:
    """The new 8-column PortfolioAssets table as TSV (manual-paste fallback for the one-click sync)."""
    rows, _ = _repo_asset_rows(sections)
    return "\n".join(["\t".join(ASSETS_HEADER)] + ["\t".join(str(x) for x in r) for r in rows])


def _sync_to_repo(sections) -> tuple[bool, str]:
    """Push the parsed Fidelity holdings → JPDataRepository, so one upload refreshes BOTH the web and
    the iPhone with no copy-paste:
      • PortfolioAssets — REPLACED with the current holdings (sold-out names drop out), RETAINING each
        row's target_exit_price (and assignment_strike when TradeLog has none). last_px = the fresh
        live/CSV price, so the Portfolio card has a correct fallback when RH is dormant.
      • PortfolioAccounts — cash / options_value UPSERTED per account; ATH / YTD-start rows untouched.
    Needs the web app's `replace` mode deployed. Returns (ok, message)."""
    from datetime import date as _date
    from services import config_store

    today = _date.today().isoformat()
    rows, acct_meta = _repo_asset_rows(sections)
    ok = config_store.replace_table("PortfolioAssets", rows)
    for label, (cash, opt) in acct_meta.items():
        if not config_store.upsert("PortfolioAccounts", {"account": label},
                                   {"cash": round(cash, 2), "options_value": round(opt, 2)}):
            ok = False
    msg = (f"✓ Synced {len(rows)} holdings + {len(acct_meta)} accounts to JPDataRepository · {today}"
           if ok else "Sync failed — is the JPDataRepository web app deployed with `replace` mode?")
    return ok, msg


def _tile(c, label, value, color=None, sub=""):
    col = color or c["text"]
    subh = f"<div style='font-size:11px;color:{c['muted']};margin-top:2px'>{sub}</div>" if sub else ""
    return (f"<div style='flex:1;min-width:160px;background:{c['panel']};border:1px solid {c['border']};"
            f"border-radius:12px;padding:12px 15px'>"
            f"<div style='font-size:10.5px;font-weight:700;letter-spacing:1px;text-transform:uppercase;"
            f"color:{c['muted']}'>{label}</div>"
            f"<div style='font-size:22px;font-weight:900;color:{col};margin-top:3px;"
            f"font-variant-numeric:tabular-nums'>{value}</div>{subh}</div>")


def _summary_table(c, sections, ath_map=None):
    """One row per account — the at-a-glance breakup under the hero. ATH column (Nov 23) shows each
    account's all-time high (only IRA & LLC are ratchet-tracked in the sheet) with its drawdown-from-peak."""
    ath_map = ath_map or {}
    cols = [("Account", "left"), ("Holdings", "center"), ("Portfolio Now", "right"), ("ATH", "right"),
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
        ath = ath_map.get(rec["label"], 0.0)
        if ath > 0:
            dd = (R["port_now"] / ath - 1) * 100            # drawdown from the account's peak
            ath_cell = (f"<td style='{base}text-align:right;font-variant-numeric:tabular-nums;'>{_money(ath)}"
                        f"<div style='font-size:10px;font-weight:700;color:{c['neg'] if dd<0 else c['pos']};'>{dd:+.1f}%</div></td>")
        else:
            ath_cell = f"<td style='{base}text-align:right;color:{c['muted']};'>—</td>"
        body += (
            f"<tr style='background:{c['panel']}'>"
            f"<td style='{base}font-weight:800;'>{dot}{rec['label']}</td>"
            f"<td style='{base}text-align:center;color:{c['muted']};'>{R['n']}</td>"
            f"<td style='{base}text-align:right;font-variant-numeric:tabular-nums;font-weight:700;'>{_money(R['port_now'])}</td>"
            f"{ath_cell}"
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
        f"<td style='{tb}text-align:right;color:{c['muted']};' title='ATH ratchet-tracked for IRA & LLC only'>—</td>"
        f"<td style='{tb}text-align:right;font-variant-numeric:tabular-nums;color:{c['accent']};'>{_money(t_rec)}</td>"
        f"<td style='{tb}text-align:right;font-variant-numeric:tabular-nums;color:{c['neg'] if t_gap>0 else c['pos']};'>{_money(t_gap)}</td>"
        f"<td style='{tb}text-align:right;font-variant-numeric:tabular-nums;color:{c['neg'] if t_gap>0 else c['pos']};'>{tclimb}</td>"
        f"</tr>")
    return (f"<div style='overflow:auto;border:1px solid {c['border']};border-radius:10px;margin:10px 0 2px;'>"
            f"<table style='border-collapse:collapse;font-size:13px;width:100%;'>"
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>")


def _cc_strike_wavg(r):
    """Weighted-average current covered-call strike for a holding (blended across a laddered CC), and the
    exact 'if called' share P&L over the covered contracts. Returns (wavg_strike, called_pl, covered_shares)
    or (None, None, 0) when there's no open covered call on the name."""
    ccs = r.get("cc_strikes") or []
    if not ccs:
        return None, None, 0
    qsum = sum(q for _, q in ccs)
    if qsum <= 0:
        return None, None, 0
    wavg = sum(k * q for k, q in ccs) / qsum
    covered = qsum * 100
    avg = r.get("avg") or 0.0
    # Exact: sum over each lot (strike − avg) × contracts × 100 (laddered-aware); equals (wavg − avg)×covered.
    pl = sum((k - avg) * q * 100 for k, q in ccs) if avg else None
    return wavg, pl, covered


def _acct_table(c, rows):
    # Column order (Jigar Dec 17): Stock · Avg Cost · Now Px · Current Strike · Assign $ · Shares · Recovery $ ·
    #   If Called · Now $ · At Avg $ · ↑ Needed · Prem Collected · signals.
    # Current Strike = live open covered-call strike (where shares get CALLED today) — NOT Assign $ (the price you
    #   were PUT the shares at). If Called = (Current Strike − Avg Cost) × covered shares, + or −, red when a loss.
    # Prem Collected = total option premium ever collected on the ticker — DISPLAY ONLY, never in the recovery math.
    cols = [("Stock", "left"), ("Avg Cost", "right"), ("Now Px", "right"), ("Current Strike", "right"),
            ("Assign $", "right"), ("Shares", "center"), ("Recovery $", "right"), ("If Called", "right"),
            ("Now $", "right"), ("At Avg $", "right"), ("↑ Needed", "right"), ("Prem Collected", "right"),
            (signals_header_html(c), "left")]
    head = "".join(
        f"<th style='position:sticky;top:0;background:{c['raised']};color:{c['text']};"
        f"border:1px solid {c['border']};padding:7px 9px;text-align:{al};font-weight:700;"
        f"font-size:11px;white-space:nowrap;'>{h}</th>" for h, al in cols)
    base = f"border:1px solid {c['border']};padding:6px 9px;color:{c['text']};white-space:nowrap;"
    num = f"{base}text-align:right;font-variant-numeric:tabular-nums;"

    def assign_s(r):                                    # raw PUT-assignment price (TradeLog), — when not assigned
        return f"${r['assign']:,.2f}" if r.get("assign") else "—"

    def strike_cell(r):                                 # CURRENT open covered-call strike (blended if laddered)
        wavg, _, covered = _cc_strike_wavg(r)
        if wavg is None:
            return f"<td style='{num}color:{c['muted']};' title='no open covered call on this name'>—</td>"
        ccs = r.get("cc_strikes") or []
        distinct = sorted({k for k, _ in ccs})
        held = r.get("qty", 0)
        cov_note = "" if covered >= held else f" · {int(covered)} of {int(held)} sh covered"
        laddr = (f"<span style='font-size:9px;color:{c['muted']};'> ·{len(distinct)}</span>"
                 if len(distinct) > 1 else "")
        tip = "covered-call strike" + (
            " — blended " + " / ".join(f"${k:,.2f}×{int(q)}" for k, q in ccs) if len(distinct) > 1 else "") + cov_note
        return f"<td style='{num}font-weight:700;' title='{tip}'>${wavg:,.2f}{laddr}</td>"

    def called_cell(r):
        # Gain/loss LOCKED IN if the shares are called away at your CURRENT covered-call strike:
        # (strike − avg) × covered shares. Green when the strike is at/above cost, RED when below (a real loss).
        _, pl, _ = _cc_strike_wavg(r)
        if pl is None or r.get("no_cost") or not r.get("avg"):
            return f"<td style='{num}color:{c['muted']};'>—</td>"
        col = c["pos"] if pl >= 0 else c["neg"]
        val = ("+" + _money(pl)) if pl >= 0 else _money(pl)
        wavg, _, _ = _cc_strike_wavg(r)
        tip = f"Called at ${wavg:,.2f} vs ${r['avg']:,.2f} avg → {val} on the shares"
        return f"<td style='{num}font-weight:700;color:{col};' title='{tip}'>{val}</td>"

    def prem_cell(r):                                   # total premium collected on this ticker — display only
        p = r.get("prem_collected", 0.0)
        val = f"+{_money(p)}" if p else "—"
        col = c["pos"] if p else c["muted"]
        return f"<td style='{num}color:{col};' title='SELL premium collected since the assignment(s) that make up the shares you hold now (last N assignments for N lots) — not used in recovery math'>{val}</td>"

    body = ""
    t_now = t_be = t_gap = t_prem = t_called = 0.0
    for r in rows:
        t_now += r["now"]; t_be += r["be"]; t_gap += r["gap"]; t_prem += r.get("prem_collected", 0.0)
        _, _pl, _ = _cc_strike_wavg(r)
        if _pl is not None and not r.get("no_cost"):
            t_called += _pl
        if r.get("no_cost"):                           # Fidelity gave no cost basis + no TradeLog → show, no recovery math
            body += (
                f"<tr style='background:{c['panel']}'>"
                f"<td style='{base}font-weight:800;'>{r['stock']}</td>"
                f"<td style='{base}text-align:right;color:{c['muted']};'>N/A</td>"
                f"<td style='{num}color:{c['muted']};'>${r['now_px']:,.2f}</td>"
                f"{strike_cell(r)}"
                f"<td style='{num}color:{c['muted']};'>{assign_s(r)}</td>"
                f"<td style='{base}text-align:center;'>{r['qty']:g}</td>"
                f"<td style='{base}text-align:right;color:{c['muted']};'>—</td>"
                f"{called_cell(r)}"
                f"<td style='{num}'>{_money(r['now'])}</td>"
                f"<td style='{base}text-align:right;color:{c['muted']};'>—</td>"
                f"<td style='{base}text-align:right;color:{c['muted']};'>—</td>"
                f"{prem_cell(r)}"
                f"<td style='{base}'>{signals_html(c, ticker_signals(r['stock']))}</td>"
                f"</tr>")
            continue
        under = r["gap"] > 0
        gcol = c["neg"] if under else c["pos"]
        gap_s = _money(r["gap"]) if under else "✓ above"
        # Above break-even: show the cushion as "▲X% up", never a bare "−10%" that reads as a loss.
        pct_s = f"+{r['gap_pct']:.0f}%" if under else f"▲{abs(r['gap_pct']):.0f}% up"
        avg_mark = (f" <span style='font-size:9px;font-weight:800;color:{c['muted']};' "
                    f"title='break-even from TradeLog (strike − premium); Fidelity had no cost basis'>TL</span>"
                    if r.get("basis_src") == "TL" else "")
        body += (
            f"<tr style='background:{c['panel']}'>"
            f"<td style='{base}font-weight:800;'>{r['stock']}</td>"
            f"<td style='{num}'>${r['avg']:,.2f}{avg_mark}</td>"
            f"<td style='{num}color:{c['muted']};'>${r['now_px']:,.2f}</td>"
            f"{strike_cell(r)}"
            f"<td style='{num}color:{c['muted']};'>{assign_s(r)}</td>"
            f"<td style='{base}text-align:center;'>{r['qty']:g}</td>"
            f"<td style='{num}font-weight:700;color:{gcol};'>{gap_s}</td>"
            f"{called_cell(r)}"
            f"<td style='{num}'>{_money(r['now'])}</td>"
            f"<td style='{num}'>{_money(r['be'])}</td>"
            f"<td style='{num}color:{gcol};'>{pct_s}</td>"
            f"{prem_cell(r)}"
            f"<td style='{base}'>{signals_html(c, ticker_signals(r['stock']))}</td>"
            f"</tr>")
    tb = f"border:1px solid {c['border']};padding:7px 9px;color:{c['text']};white-space:nowrap;font-weight:900;"
    prem_tot = f"+{_money(t_prem)}" if t_prem else "—"
    called_tot = ("+" + _money(t_called)) if t_called >= 0 else _money(t_called)
    body += (
        f"<tr style='background:{c['raised']}'>"
        f"<td style='{tb}'>STOCKS</td>"
        f"<td style='{tb}'></td><td style='{tb}'></td><td style='{tb}'></td><td style='{tb}'></td><td style='{tb}'></td>"  # avg, now px, strike, assign, shares
        f"<td style='{tb}text-align:right;font-variant-numeric:tabular-nums;color:{c['neg'] if t_gap>0 else c['pos']};'>{_money(t_gap)}</td>"
        f"<td style='{tb}text-align:right;font-variant-numeric:tabular-nums;color:{c['pos'] if t_called>=0 else c['neg']};'>{called_tot}</td>"
        f"<td style='{tb}text-align:right;font-variant-numeric:tabular-nums;'>{_money(t_now)}</td>"
        f"<td style='{tb}text-align:right;font-variant-numeric:tabular-nums;'>{_money(t_be)}</td>"
        f"<td style='{tb}'></td>"
        f"<td style='{tb}text-align:right;font-variant-numeric:tabular-nums;color:{c['pos'] if t_prem else c['muted']};'>{prem_tot}</td>"
        f"<td style='{tb}'></td>"  # signals
        f"</tr>")
    return (f"<div style='overflow:auto;max-height:520px;border:1px solid {c['border']};border-radius:8px;margin-top:8px;'>"
            f"<table style='border-collapse:collapse;font-size:12.5px;width:100%;'>"
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>")


def _report_pdf(sections, ath_map, g_now, g_rec, g_gap, climb, fname, ftime, nlive):
    """Build the whole Recovery Portfolio screen as a native PDF (reportlab Platypus): three hero
    tiles → account summary table (with ATH) → per-account detail for ALL accounts. Light theme for
    print. Returns PDF bytes. Prem Collected is shown but (like on screen) never in the recovery math."""
    from io import BytesIO
    from reportlab.lib.pagesizes import letter, landscape
    from reportlab.lib import colors as rc
    from reportlab.lib.units import inch
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer

    POS = rc.HexColor("#1a7f37"); NEG = rc.HexColor("#cf222e"); ACC = rc.HexColor("#117d70")
    MUT = rc.HexColor("#6b7280"); INK = rc.HexColor("#111827"); HEADBG = rc.HexColor("#1f2937")
    LINE = rc.HexColor("#d0d7de"); BAND = rc.HexColor("#f6f8fa")

    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=styles["Title"], fontSize=17, textColor=INK, alignment=0, spaceAfter=1)
    meta = ParagraphStyle("meta", parent=styles["Normal"], fontSize=8.5, textColor=MUT, spaceAfter=6)
    acct = ParagraphStyle("acct", parent=styles["Normal"], fontSize=10, textColor=INK, leading=14, spaceBefore=9, spaceAfter=2)
    note = ParagraphStyle("note", parent=styles["Normal"], fontSize=8, textColor=MUT, spaceAfter=2)
    story = []

    story.append(Paragraph("Recovery Portfolio", h1))
    px = "Live prices · Robinhood" if nlive else "CSV snapshot prices"
    story.append(Paragraph(f"{fname} &nbsp;·&nbsp; {ftime} &nbsp;·&nbsp; {px} &nbsp;·&nbsp; "
                           f"if every stock recovered to its average cost", meta))

    # ── hero tiles ──
    def tile(lbl, val, col, sub):
        return Paragraph(f"<font size=7.5 color='#6b7280'>{lbl}</font><br/>"
                         f"<font size=15 color='{col}'><b>{val}</b></font><br/>"
                         f"<font size=7 color='#6b7280'>{sub}</font>", styles["Normal"])
    hero = Table([[tile("PORTFOLIO NOW", _money(g_now), "#111827", "stocks live + options + cash"),
                   tile("IF STOCKS RECOVER TO AVG", _money(g_rec), "#117d70", "options &amp; cash unchanged"),
                   tile("RECOVERY NEEDED", _money(g_gap), "#cf222e" if g_gap > 0 else "#1a7f37",
                        f"stocks must rise +{climb:.1f}% on average" if g_gap > 0 else "already whole")]],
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

    # ── account summary table ──
    data = [["Account", "Holdings", "Portfolio Now", "ATH", "If Recovered", "Recovery Needed", "Stocks ↑"]]
    cmds = []; t_now = t_rec = t_gap = 0.0
    for _, rec, R in sections:
        t_now += R["port_now"]; t_rec += R["port_rec"]; t_gap += R["recovery"]
        up = R["recovery"] > 0
        gap_s = _money(R["recovery"]) if up else "whole ✓"
        climb_s = f"+{R['recovery']/R['s_now']*100:.1f}%" if (up and R["s_now"]) else "—"
        ath = ath_map.get(rec["label"], 0.0)
        ath_s = f"{_money(ath)}  ({(R['port_now']/ath-1)*100:+.1f}%)" if ath > 0 else "—"
        data.append([rec["label"], str(R["n"]), _money(R["port_now"]), ath_s, _money(R["port_rec"]), gap_s, climb_s])
        ri = len(data) - 1
        cmds.append(("TEXTCOLOR", (4, ri), (4, ri), ACC))
        cmds.append(("TEXTCOLOR", (5, ri), (6, ri), NEG if up else POS))
    nsum = sum(R["s_now"] for _, _, R in sections)
    data.append(["TOTAL", str(sum(R["n"] for _, _, R in sections)), _money(t_now), "—", _money(t_rec),
                 _money(t_gap) if t_gap > 0 else "whole ✓", f"+{t_gap/nsum*100:.1f}%" if (t_gap > 0 and nsum) else "—"])
    tr = len(data) - 1
    cmds += [("FONTNAME", (0, tr), (-1, tr), "Helvetica-Bold"), ("BACKGROUND", (0, tr), (-1, tr), BAND),
             ("TEXTCOLOR", (4, tr), (4, tr), ACC), ("TEXTCOLOR", (5, tr), (6, tr), NEG if t_gap > 0 else POS)]
    st_tbl = Table(data, colWidths=[1.5 * inch, 0.8 * inch, 1.35 * inch, 1.95 * inch, 1.35 * inch, 1.5 * inch, 0.9 * inch], repeatRows=1)
    st_tbl.setStyle(TableStyle(tbl_base + cmds))
    story.append(st_tbl)

    # ── per-account detail ──
    needf = SORT_OPTS["↑ Needed"]
    for _, rec, R in sections:
        up = R["recovery"] > 0
        rcol = "#cf222e" if up else "#1a7f37"
        climb_a = (R["recovery"] / R["s_now"] * 100) if R["s_now"] else 0.0
        hdr = (f"<b>{rec['label']}</b> &nbsp;<font size=8 color='#6b7280'>{R['n']} holdings · {R['holes']} underwater</font>"
               f" &nbsp;&nbsp;<font size=8 color='#6b7280'>Portfolio now</font> <b>{_money(R['port_now'])}</b>"
               f" → <font color='#117d70'>{_money(R['port_rec'])}</font>"
               f" &nbsp;<font size=8 color='#6b7280'>Recovery</font> <font color='{rcol}'>{_money(R['recovery'])}"
               + (f" (+{climb_a:.1f}%)" if up else "") + "</font>")
        story.append(Paragraph(hdr, acct))
        story.append(Paragraph(f"Stocks {_money(R['s_now'])} → {_money(R['s_be'])} at avg &nbsp;·&nbsp; "
                               f"Options {_money(R['opt'])} &nbsp;·&nbsp; Cash {_money(R['cash'])}", note))
        rows = sorted(rec["shares"], key=lambda r: (not r.get("no_cost", False), needf(r)))
        if not rows:
            story.append(Paragraph("No stock holdings.", note)); continue
        d = [["Stock", "Avg Cost", "Now Px", "Cur Strike", "Assign $", "Shares", "Recovery $", "If Called", "Now $", "At Avg $", "↑ Needed", "Prem"]]
        dc = []
        for r in rows:
            nc = r.get("no_cost")
            if nc:
                avg = "N/A"; atavg = "—"; rec_s = "cost N/A"; need = "—"
            else:
                avg = f"${r['avg']:,.2f}" + (" TL" if r.get("basis_src") == "TL" else "")
                atavg = _money(r["be"]); uu = r["gap"] > 0
                rec_s = _money(r["gap"]) if uu else "above ✓"
                need = f"+{r['gap_pct']:.0f}%" if uu else f"+{abs(r['gap_pct']):.0f}% up"
            assign = f"${r['assign']:,.2f}" if r.get("assign") else "—"
            # Current Strike + If Called — from the live covered-call strike(s): (strike − avg) × covered shares.
            wavg, called_pl, _cov = _cc_strike_wavg(r)
            strike_s = f"${wavg:,.2f}" if wavg is not None else "—"
            if nc:
                called_pl = None
            called = "—" if called_pl is None else (("+" + _money(called_pl)) if called_pl >= 0 else _money(called_pl))
            prem = f"+{_money(r['prem_collected'])}" if r.get("prem_collected") else "—"
            d.append([r["stock"], avg, f"${r['now_px']:,.2f}", strike_s, assign, f"{r['qty']:g}",
                      rec_s, called, _money(r["now"]), atavg, need, prem])
            ri = len(d) - 1
            if not nc:
                dc.append(("TEXTCOLOR", (6, ri), (6, ri), NEG if r["gap"] > 0 else POS))   # Recovery $
                dc.append(("TEXTCOLOR", (10, ri), (10, ri), NEG if r["gap"] > 0 else POS)) # ↑ Needed
            if called_pl is not None:
                dc.append(("TEXTCOLOR", (7, ri), (7, ri), POS if called_pl >= 0 else NEG)) # If Called
            if r.get("prem_collected"):
                dc.append(("TEXTCOLOR", (11, ri), (11, ri), POS))
        dt = Table(d, colWidths=[0.72 * inch, 0.9 * inch, 0.8 * inch, 0.82 * inch, 0.82 * inch, 0.58 * inch,
                                 0.95 * inch, 0.9 * inch, 0.9 * inch, 0.9 * inch, 0.72 * inch, 0.82 * inch], repeatRows=1)
        dt.setStyle(TableStyle(tbl_base + dc + [("BACKGROUND", (0, 1), (-1, -1), rc.white)]))
        story.append(dt)

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(letter), leftMargin=0.4 * inch, rightMargin=0.4 * inch,
                            topMargin=0.4 * inch, bottomMargin=0.4 * inch, title="Recovery Portfolio")
    doc.build(story)
    return buf.getvalue()


def render(c: dict) -> None:
    ucol, rcol, pcol = st.columns([4, 1, 1], vertical_alignment="bottom")
    with ucol:
        up = st.file_uploader("Upload Fidelity positions CSV", type=["csv"], key="recp_up",
                              help="Fidelity → Positions → Download. Kept for this session; re-upload to refresh prices.")
    with rcol:
        if st.button("↻ Clear", use_container_width=True, help="Drop the loaded CSV"):
            state.save_fidelity_raw(None, {})
            st.rerun()
    pdf_slot = pcol.empty()                              # filled after the data is built (needs sections)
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
    try:
        ext = gsheet.monitor_externals()
        ath_map = {"IRA": ext.get("ath_ira", 0.0), "LLC": ext.get("ath_llc", 0.0)}
    except Exception:
        ath_map = {}
    st.markdown(_summary_table(c, sections, ath_map), unsafe_allow_html=True)

    # ── PDF export (hero + summary + per-account detail, all accounts) → the reserved top-row slot ──
    try:
        pdf_bytes = _report_pdf(sections, ath_map, g_now, g_rec, g_gap, climb, fname, ftime, nlive)
        stamp = datetime.now().strftime("%Y-%m-%d")
        pdf_slot.download_button("⬇ PDF", data=pdf_bytes, file_name=f"JP_Recovery_Portfolio_{stamp}.pdf",
                                 mime="application/pdf", use_container_width=True,
                                 help="Download this screen (hero + summary + per-account detail) as a PDF")
    except Exception as e:
        pdf_slot.caption(f"PDF n/a: {e}")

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

    # ── Sync to JPDataRepository — one click updates PortfolioAssets + PortfolioAccounts for BOTH
    #    the web and the iPhone (retains each holding's target exit price; drops sold-out names). ──
    st.markdown(f"<div style='font-size:12px;font-weight:700;letter-spacing:1px;text-transform:uppercase;"
                f"color:{c['muted']};margin:22px 0 2px'>Sync to JPDataRepository</div>", unsafe_allow_html=True)
    scol, mcol = st.columns([1, 3], vertical_alignment="center")
    with scol:
        do_sync = st.button("⬆ Sync holdings", use_container_width=True,
                            help="Write these holdings to PortfolioAssets + PortfolioAccounts. "
                                 "Keeps each stock's target exit price; removes sold-out positions.")
    with mcol:
        if do_sync:
            ok, msg = _sync_to_repo(sections)
            (st.success if ok else st.error)(msg)
        else:
            st.caption("Updates both apps from this CSV — **target exit prices are preserved**, "
                       "sold-out names are dropped, and `last_px` is refreshed so values stay right "
                       "when markets are closed. ATH / YTD-start are left untouched.")

    # ── Manual paste fallback — only if the web-app sync isn't available ──
    with st.expander("📋 Manual paste (fallback) — PortfolioAssets TSV"):
        st.caption("Only needed if the one-click sync above isn't working. Click **A1** in the "
                   "**PortfolioAssets** tab and paste — this is the new 8-column format "
                   "(target exit prices retained). Then set each account's cash / options in "
                   "**PortfolioAccounts** by hand.")
        st.code(_assets_tsv(sections), language=None)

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
    ("Current Strike = your live covered-call strike", "the price the shares get CALLED AWAY at today (NOT Assign $, which is the price you were PUT the shares at). Blended when the CC is laddered across strikes; '—' when no covered call is open on the name."),
    ("If Called = (Current Strike − Avg Cost) × Shares", "the gain/loss you LOCK IN if the shares are called away at your current strike — green when the strike sits at/above your cost, RED when it's below cost (a real loss). This is the recovery-CC trade-off made visible."),
    ("Options & cash stay as-is", "only stocks recover; short options show as a negative value, exactly as Fidelity reports them"),
]
