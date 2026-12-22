"""Command Center — Monitor Board + P/L, the daily cockpit view.

P/L drill-downs are live from the sheet's TradeLog (Year → Month → Account → Stock).
The Monitor Board summary (Money Matrix · VIX table · Premium Tracker) mirrors the
sheet's MonitorBoard tab — wiring next (its numbers have commas that split in CSV).
"""

from __future__ import annotations

import altair as alt
import pandas as pd
import streamlit as st

from logic import gtc_refresh
from logic import monitor as engine
from services import gsheet, yahoo
from ui import benchmark

# Column order mirrors the sheet's TradeLog, + Cash Reserve/Release, DTE & Action at the end.
# Orig Strike / Break Even sit just before Action — filled for covered-CALL rows (the cost the
# shares sit on, reconstructed from the PUT assignment, same as the Recovery tool).
_TL_COLS = ["Stock", "Account", "Status", "Opt Typ", "Close Date", "Open Date", "Exp Date",
            "Earnings", "Current Price", "Strike Price", "Init Prem", "Return", "Qty", "Profit Loss",
            "Cash Reserve", "Cash Release", "Current Prem", "GTC", "% Captured",
            "Orig Strike", "Break Even", "Action", "DTE"]


@st.cache_data(ttl=120, show_spinner=False)
def _tradelog() -> pd.DataFrame:
    return gsheet.tradelog()


@st.cache_data(ttl=300, show_spinner=False)
def _mb_externals() -> dict:
    return gsheet.monitor_externals()


@st.cache_data(ttl=120, show_spinner=False)
def _mb_market() -> dict:
    return yahoo.market_context()


# Fixed sheet-brand colors (work on both themes); body follows the palette.
_MB_DARK, _MB_SUB, _MB_GOLD = "#1e2c31", "#444444", "#ffd966"
_MB_BAND = ["#e06666", "#ef9a5c", "#ffd966", "#b7d77a", "#93c47d", "#6aa84f"]
_MB_GREEN, _MB_RED, _MB_YELLOW, _MB_BLUE = "#93c47d", "#d88989", "#ffd966", "#6d9eeb"


def _m0(v) -> str:
    v = float(v or 0)
    return f"−${-v:,.0f}" if v < 0 else f"${v:,.0f}"


def _pc(v) -> str:
    return f"{float(v or 0) * 100:.1f}%"


def _mb_pal(c: dict) -> dict:
    return dict(body=c["panel"], txt=c["text"], bd=c["border"], sect=c["raised"])


def _cell(v, pal, *, align="right", bg=None, fg=None, bold=False, bd=None):
    bd = bd or pal["bd"]
    s = f"border:1px solid {bd};padding:5px 9px;text-align:{align};"
    s += f"background:{bg or pal['body']};color:{fg or pal['txt']};"
    if bold:
        s += "font-weight:700;"
    return f"<td style='{s}white-space:nowrap;'>{v}</td>"


def _money_matrix(r: dict, pal: dict) -> str:
    I, L = r["ira"], r["llc"]

    def rowvals(lbl, iv, ip, lv, lp, ready=False):
        def valcell(v, pct):
            fg = None
            if ready:
                fg = "#2f7e25" if float(v) >= 0 else "#c00000"
            pcell = "—" if pct is None else _pc(pct)
            return (_cell(_m0(v), pal, fg=fg, bold=True)
                    + _cell(pcell, pal, align="center", fg=fg))
        lab = (f"<td style='border:1px solid {pal['bd']};padding:5px 9px;text-align:left;"
               f"background:{pal['sect']};color:{pal['txt']};font-weight:700;white-space:nowrap;'>{lbl}</td>")
        return f"<tr>{lab}{valcell(iv, ip)}{valcell(lv, lp)}</tr>"

    def bar(title):
        return (f"<tr><td colspan='5' style='background:{_MB_DARK};color:#fff;font-weight:700;"
                f"padding:5px 9px;text-align:left;border:1px solid {pal['bd']};'>{title}</td></tr>")

    head = "".join(f"<th style='background:{_MB_SUB};color:#fff;border:1px solid {pal['bd']};"
                   f"padding:6px 9px;text-align:{a};font-weight:700;white-space:nowrap;'>{h}</th>"
                   for h, a in [("Metric", "left"), ("IRA", "right"), ("IRA %", "center"),
                                ("LLC", "right"), ("LLC %", "center")])
    body = bar("💰 MONEY")
    body += rowvals("Capital", I["cap"], 1.0, L["cap"], 1.0)
    body += rowvals("🏔️ All Time High", I["ath"], None, L["ath"], None)
    body += rowvals("🏦 Cash Vault (30% ATH)", I["vault"], I["vault"] / I["cap"], L["vault"], L["vault"] / L["cap"])
    body += bar("🛞 WHEEL")
    body += rowvals("Capital", I["wcap"], I["wcap"] / I["cap"], L["wcap"], L["wcap"] / L["cap"])
    body += rowvals("🎯 VIX Target", I["vtgt"], I["vtgt"] / I["wcap"], L["vtgt"], L["vtgt"] / L["wcap"])
    body += rowvals("💰 Cash In Hand", I["cih"], I["cih"] / I["wcap"], L["cih"], L["cih"] / L["wcap"])
    body += rowvals("Deployed", I["dep"], I["dep"] / I["wcap"], L["dep"], L["dep"] / L["wcap"])
    body += rowvals("📞 CC", I["cc"], I["cc"] / I["wcap"], L["cc"], L["cc"] / L["wcap"])
    body += rowvals("🛡️ CSP", I["csp"], I["csp"] / I["wcap"], L["csp"], L["csp"] / L["wcap"])
    body += rowvals("🚀 LEAP", I["leap"], I["leap"] / I["wcap"], L["leap"], L["leap"] / L["wcap"])
    body += rowvals("💰 Ready to deploy", I["rtd"], I["rtd"] / I["wcap"], L["rtd"], L["rtd"] / L["wcap"], ready=True)
    return (f"<table style='border-collapse:collapse;font-size:14.5px;width:100%;'>"
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>")


def _vix_table(r: dict, pal: dict) -> str:
    head = "".join(f"<th style='background:{_MB_SUB};color:#fff;border:1px solid {pal['bd']};"
                   f"padding:8px 11px;text-align:center;font-weight:700;font-size:14px;white-space:nowrap;'>{h}</th>"
                   for h in ["VIX Range", "Up Min", "Up Max", "Dn Min", "Dn Max"])
    up = r["trend"] == "Uptrend"
    body = ""
    for i, b in enumerate(engine.BANDS):
        active = i == r["band"]
        rng = (f"<td style='border:1px solid {pal['bd']};padding:8px 11px;text-align:center;"
               f"background:{_MB_BAND[i]};color:#111;font-weight:700;font-size:14px;'>{b[0]}</td>")
        tds = ""
        for j, val in enumerate(b[1:]):
            hot = active and ((up and j in (0, 1)) or (not up and j in (2, 3)))
            bg = _MB_BLUE if hot else pal["body"]
            fg = "#111" if hot else pal["txt"]
            tds += (f"<td style='border:1px solid {pal['bd']};padding:8px 11px;text-align:center;"
                    f"background:{bg};color:{fg};font-size:14px;{'font-weight:700;' if hot else ''}'>{val * 100:.0f}%</td>")
        body += f"<tr>{rng}{tds}</tr>"
    return (f"<table style='border-collapse:collapse;width:100%;'>"
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>")


def _premium_table(r: dict, pal: dict) -> str:
    head = (f"<th colspan='2' style='background:{_MB_DARK};color:{_MB_GOLD};border:1px solid {pal['bd']};"
            f"padding:8px 11px;text-align:center;font-weight:700;font-size:14px;'>📊 PREMIUM TRACKER</th>")
    body = ""
    for lbl, val in r["premium"]:
        gap = "Gap" in lbl
        bg = pal["body"]
        if gap:
            bg = _MB_GREEN if val <= 0 else _MB_YELLOW
        lab = (f"<td style='border:1px solid {pal['bd']};padding:8px 11px;background:{_MB_SUB};color:#fff;"
               f"font-weight:700;font-size:14px;white-space:nowrap;'>{lbl}</td>")
        val_c = (f"<td style='border:1px solid {pal['bd']};padding:8px 11px;text-align:center;"
                 f"background:{bg};color:{'#111' if gap else pal['txt']};font-size:14px;font-weight:700;'>{_m0(val)}</td>")
        body += f"<tr>{lab}{val_c}</tr>"
    return (f"<table style='border-collapse:collapse;width:100%;'>"
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>")


def _gaps_table(r: dict, pal: dict) -> str:
    cols = ["Account", "CSP Gap", "CC Breaker", "Breaker Gap", "%CSP ITM", "LEAP %", "LEAP Gap"]
    head = "".join(f"<th style='background:{_MB_DARK};color:#fff;border:1px solid {pal['bd']};"
                   f"padding:8px 11px;text-align:center;font-weight:700;font-size:14px;white-space:nowrap;'>{h}</th>"
                   for h in cols)

    def brk_bg(v):
        return _MB_RED if v >= 0.45 else (_MB_YELLOW if v >= 0.30 else _MB_GREEN)

    def rowline(name, d):
        lab = (f"<td style='border:1px solid {pal['bd']};padding:8px 11px;background:{_MB_SUB};color:#fff;"
               f"font-weight:700;text-align:center;font-size:14px;'>{name}</td>")
        cells = [
            (_m0(d["rtd"]), _MB_GREEN if d["rtd"] >= 0 else _MB_RED),
            (_pc(d["ccbrk"]), brk_bg(d["ccbrk"])),
            (_m0(d["brkgap"]), _MB_GREEN if d["brkgap"] >= 0 else _MB_RED),
            (_pc(d["cspitm"]), pal["body"]),
            (_pc(d["leappct"]), pal["body"]),
            (_m0(d["leapgap"]), _MB_GREEN if d["leapgap"] >= 0 else _MB_RED),
        ]
        tds = "".join(f"<td style='border:1px solid {pal['bd']};padding:8px 11px;text-align:center;"
                      f"background:{bg};color:{'#111' if bg != pal['body'] else pal['txt']};"
                      f"font-weight:700;font-size:14px;white-space:nowrap;'>{v}</td>" for v, bg in cells)
        return f"<tr>{lab}{tds}</tr>"

    body = rowline("IRA", r["ira"]) + rowline("LLC", r["llc"]) + rowline("Total", r["total"])
    return (f"<table style='border-collapse:collapse;width:100%;margin-top:8px;'>"
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>")


def board_data() -> dict | None:
    """Live Monitor-Board payload (r + market context), shared by the Command Center
    and the Cockpit view so both read the exact same numbers."""
    df = _tradelog_full()
    if df.empty:
        return None
    ext = _mb_externals()
    mkt = _mb_market()
    vix = mkt.get("vix") or ext.get("vix") or 16.57
    vc = mkt.get("vix_chg")
    vix_chg = vc if vc is not None else (ext.get("vix_chg") or 0.0)
    trend = mkt.get("trend") or ext.get("trend") or "Uptrend"
    r = engine.monitor_board(df, ext.get("ath_ira", 0), ext.get("ath_llc", 0), vix, vix_chg, trend)
    # Single source of truth: overlay the sheet's computed board (VIX alloc / targets / goals)
    # so web = sheet = mobile. TradeLog recompute above remains the fallback if the read fails.
    r = engine.apply_sheet_board(r, gsheet.monitor_board_cells())
    return {"r": r, "df": df, "vix": vix, "vix_chg": vix_chg, "trend": trend,
            "ext": ext, "live": bool(mkt.get("vix"))}


def _monitor_board(c: dict) -> None:
    data = board_data()
    if data is None:
        st.warning("Couldn't load the TradeLog tab.")
        return
    r, vix, vix_chg, trend, mkt = (data["r"], data["vix"], data["vix_chg"],
                                   data["trend"], {"vix": data["live"] or None})
    pal = _mb_pal(c)

    chg_bg = _MB_GREEN if vix_chg <= 0 else _MB_RED
    hdr = (
        f"<div style='display:flex;border-radius:8px;overflow:hidden;margin-bottom:6px;'>"
        f"<div style='flex:2;background:{_MB_DARK};color:#fff;font-weight:800;font-size:15px;"
        f"padding:9px;text-align:center;'>VIX : {vix:.2f}</div>"
        f"<div style='flex:1;background:{chg_bg};color:#00152d;font-weight:800;font-size:14px;"
        f"padding:9px;text-align:center;'>{vix_chg * 100:+.1f}%</div></div>"
        f"<div style='background:{_MB_DARK};color:{_MB_GOLD};font-weight:700;padding:7px;"
        f"text-align:center;border-radius:8px;margin-bottom:10px;'>"
        f"VIX Allocation : {_pc(r['alloc'])}   ·   {trend}</div>")

    board = (
        f"<div style='display:flex;gap:14px;flex-wrap:wrap;align-items:flex-start;'>"
        f"<div style='flex:1;min-width:330px;'>{_money_matrix(r, pal)}</div>"
        f"<div style='flex:1.35;min-width:420px;'>{hdr}"
        f"<div style='margin-bottom:10px;'>{_gaps_table(r, pal)}</div>"
        f"<div style='display:flex;gap:10px;flex-wrap:wrap;align-items:flex-start;'>"
        f"<div style='flex:1.4;min-width:250px;'>{_vix_table(r, pal)}</div>"
        f"<div style='flex:1;min-width:170px;'>{_premium_table(r, pal)}</div></div>"
        f"</div></div>")
    st.markdown(board, unsafe_allow_html=True)

    src = "live Yahoo" if mkt.get("vix") else "sheet"
    st.caption(f"All figures computed live from the TradeLog · ATH ratchet + VIX/trend "
               f"from {src}. Mirrors the MonitorBoard sheet cell-for-cell.")


def _sign(c: dict, v):
    try:
        return f"color:{c['pos']}" if float(v) >= 0 else f"color:{c['neg']}"
    except (TypeError, ValueError):
        return ""


_PL_MONEY = {"P/L", "Cash Release"}


def _pl_html(c: dict, df: pd.DataFrame) -> str:
    """Big-font HTML rendering of a P/L frame ($ formatted, P/L colored green/red).
    Replaces st.dataframe so the font is readable — the columns have plenty of room."""
    cols = list(df.columns)
    head = "".join(
        f"<th style='position:sticky;top:0;background:{c['raised']};color:{c['text']};"
        f"border:1px solid {c['border']};padding:11px 16px;font-weight:800;font-size:14.5px;"
        f"white-space:nowrap;text-align:{'left' if i == 0 else 'right'};'>{col}</th>"
        for i, col in enumerate(cols))
    body = ""
    for _, r in df.iterrows():
        tds = ""
        for i, col in enumerate(cols):
            v = r[col]
            if col in _PL_MONEY:
                try:
                    disp = f"${float(v):,.0f}"
                except (TypeError, ValueError):
                    disp = str(v)
            elif col == "Trades":
                try:
                    disp = f"{int(v):,}"
                except (TypeError, ValueError):
                    disp = str(v)
            else:
                disp = str(v)
            base = (f"border:1px solid {c['border']};padding:10px 16px;color:{c['text']};"
                    f"white-space:nowrap;font-size:15px;text-align:{'left' if i == 0 else 'right'};")
            if col == "P/L":
                base += _sign(c, v) + ";font-weight:800;"
            elif i == 0:
                base += "font-weight:700;"
            tds += f"<td style='{base}'>{disp}</td>"
        body += f"<tr style='background:{c['panel']};'>{tds}</tr>"
    return (f"<div style='overflow:auto;max-height:640px;border:1px solid {c['border']};border-radius:9px;'>"
            f"<table style='border-collapse:collapse;font-size:15px;width:max-content;min-width:100%;'>"
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>")


def _pl_stats(c: dict, yt: pd.DataFrame) -> str:
    pl, cr, tr = yt["P/L"].sum(), yt["Cash Release"].sum(), int(yt["Trades"].sum())

    def tile(lbl, val, col):
        return (f"<div style='flex:1;min-width:118px;background:{c['panel']};border:1px solid {c['border']};"
                f"border-radius:12px;padding:13px 15px;'>"
                f"<div style='font-size:10.5px;font-weight:800;letter-spacing:.09em;text-transform:uppercase;"
                f"color:{c['muted']};'>{lbl}</div>"
                f"<div style='margin-top:5px;font-size:19px;font-weight:800;color:{col};"
                f"white-space:nowrap;font-variant-numeric:tabular-nums;'>{val}</div></div>")
    return (f"<div style='display:flex;gap:11px;flex-wrap:wrap;margin:4px 0 12px;'>"
            f"{tile('Realized P/L', f'${pl:,.0f}', c['pos'] if pl >= 0 else c['neg'])}"
            f"{tile('Cash Released', f'${cr:,.0f}', c['gold'])}"
            f"{tile('Trades', f'{tr:,}', c['blue'])}</div>")


def _pl_tree(c: dict, df: pd.DataFrame, levels: list, open_keys: set, depth: int) -> str:
    """Recursive collapsible pivot in the Stock-Scope chevron style: one bordered
    <details> box per group at each level (Year → Month → Week → Account), the level's
    P/L + Cash Reserve subtotal on the summary row, and leaf Stock rows at the bottom."""
    key = levels[0]
    leaf = len(levels) == 1
    if key == "Year":
        order = sorted(df["Year"].unique(), reverse=True)
    elif key == "Month":
        order = df.drop_duplicates("Month").sort_values("_m", ascending=False)["Month"].tolist()
    elif key == "Week":
        order = sorted(df["Week"].unique())
    elif key == "Stock":
        order = df.groupby("Stock")["P/L"].sum().sort_values(ascending=False).index.tolist()
    else:
        order = sorted(df[key].unique())

    out = ""
    for val in order:
        g = df[df[key] == val]
        pl, cash = g["P/L"].sum(), g["Cash Reserve"].sum()
        plc = c["pos"] if pl >= 0 else c["neg"]
        summ = (f"<span class='per'>{val}</span>"
                f"<span class='pl' style='color:{plc}'>{_m0(pl)}</span>"
                f"<span class='csh'>{_m0(cash)}</span>")
        if leaf:
            out += f"<div class='prow'>{summ}</div>"
        else:
            op = "open" if val in open_keys else ""
            out += (f"<details {op}><summary>{summ}</summary>"
                    f"{_pl_tree(c, g, levels[1:], open_keys, depth + 1)}</details>")
    return out


def _pl_tree_html(c: dict, df: pd.DataFrame, levels: list, open_keys: set) -> str:
    css = f"""<style>
.ptree{{font-variant-numeric:tabular-nums;margin-top:4px}}
.ptree details{{border:1px solid {c['border']};border-radius:8px;margin:5px 0;background:{c['panel']}}}
.ptree details details{{margin:5px 8px}}
.ptree summary{{list-style:none;outline:none;cursor:pointer;padding:9px 12px;display:flex;align-items:center;gap:10px}}
.ptree summary::-webkit-details-marker{{display:none}}
.ptree summary::before{{content:"▸";color:{c['muted']};font-size:11px;transition:transform .15s}}
.ptree details[open]>summary::before{{transform:rotate(90deg)}}
.ptree summary:hover{{background:{c['nav_hover']};border-radius:8px}}
.ptree .prow{{display:flex;align-items:center;gap:10px;padding:7px 12px 7px 32px;border-top:1px solid {c['border_soft']}}}
.ptree .per{{flex:1;white-space:nowrap;font-weight:700;color:{c['text']}}}
.ptree details details .per{{font-weight:600}}
.ptree .prow .per{{font-weight:500;color:{c['mid']}}}
.ptree .pl{{width:110px;text-align:right;font-weight:800}}
.ptree .csh{{width:140px;text-align:right;color:{c['muted']};font-weight:600}}
.ptree .hd{{display:flex;align-items:center;gap:10px;padding:4px 12px 4px 32px;font-size:10px;
  letter-spacing:.05em;text-transform:uppercase;color:{c['muted']};font-weight:800}}
.ptree .hd .per{{color:{c['muted']};font-weight:800}}
.ptree .tot{{display:flex;align-items:center;gap:10px;padding:10px 12px 10px 32px;margin-top:6px;
  border-radius:8px;background:{c['raised']};font-weight:800;font-size:14px}}
</style>"""
    hdr = (f"<div class='hd'><span class='per'>Year → Month → Week → Acct → Stock</span>"
           f"<span class='pl'>Profit / Loss</span><span class='csh'>Cash Reserve</span></div>")
    tpl, tcash = df["P/L"].sum(), df["Cash Reserve"].sum()
    tot = (f"<div class='tot'><span class='per'>Grand Total</span>"
           f"<span class='pl' style='color:{c['pos'] if tpl >= 0 else c['neg']}'>{_m0(tpl)}</span>"
           f"<span class='csh'>{_m0(tcash)}</span></div>")
    body = _pl_tree(c, df, levels, open_keys, 0)
    return f"{css}<div class='ptree'>{hdr}{body}{tot}</div>"


def _pl_section(c: dict, icon: str, title: str, sub: str, rollup: pd.DataFrame, key: str) -> None:
    st.markdown(f"##### {icon} {title}")
    if rollup.empty:
        st.info("No dated rows found.")
        return

    yr = int(rollup["Year"].max())
    mo = rollup[rollup["Year"] == yr].sort_values("_m").iloc[-1]["Month"]   # newest month
    levels = ["Year", "Month", "Week", "Account", "Stock"]
    st.markdown(_pl_tree_html(c, rollup, levels, {yr, mo}), unsafe_allow_html=True)


@st.cache_data(ttl=120, show_spinner=False)
def _pdate(s):
    """Parse a sheet date ('M/D/YYYY', 'M/D/YY', 'YYYY-MM-DD') → date, else None."""
    s = str(s or "").strip()
    if not s:
        return None
    import datetime as _dt
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            return _dt.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


@st.cache_data(ttl=600, show_spinner=False)
def _earnings_map() -> dict:
    """{STOCK → 'M/D/YY'} earnings dates from the TradeRadar sheet's 'Earning Date' column."""
    try:
        wl = gsheet.watchlist()
    except Exception:
        return {}
    if wl is None or wl.empty:
        return {}
    wl.columns = [str(x).strip() for x in wl.columns]
    scol = next((c for c in wl.columns if c.strip().lower() == "stock"), None)
    ecol = next((c for c in wl.columns if "earning" in c.strip().lower()), None)
    if not scol or not ecol:
        return {}
    out = {}
    for _, row in wl.iterrows():
        s = str(row.get(scol, "")).strip().upper()
        d = _pdate(row.get(ecol))
        if s and d:
            out[s] = d.strftime("%-m/%-d/%y")
    return out


def _tradelog_full() -> pd.DataFrame:
    df = gsheet.tradelog()
    if df.empty:
        return df
    df.columns = [str(x).strip() for x in df.columns]
    df["Status"] = df.get("Status", "").astype(str).str.strip()
    df = df[df["Stock"].astype(str).str.strip().ne("")]

    def _gtc(r):
        if (str(r.get("Opt Typ", "")).strip().upper() == "PUT"
                and str(r.get("Status", "")).strip().lower().startswith("open")):
            t = gtc_refresh.gtc_target(r.get("Init Prem"), gtc_refresh._num(r.get("DTE")))
            return f"${t:.2f}" if t is not None else "—"
        return "—"
    df["GTC"] = df.apply(_gtc, axis=1)
    # Earnings date per stock (from TradeRadar) — so every position table flags when its
    # underlying reports. Red in the table when earnings lands on/before the position's expiry.
    emap = _earnings_map()
    df["Earnings"] = df["Stock"].astype(str).str.strip().str.upper().map(emap).fillna("")
    return df


_OPT_STYLE = {
    "Put":  "background-color:rgba(22,163,74,.32);color:#c9f7d6;font-weight:700;text-align:center;",
    "Call": "background-color:rgba(234,179,8,.32);color:#fff0bf;font-weight:700;text-align:center;",
    "LEAP": "background-color:rgba(59,130,246,.30);color:#cfe4ff;font-weight:700;text-align:center;",
    "HOLD": "background-color:rgba(140,105,20,.40);color:#ffd479;font-weight:700;text-align:center;",
}
_POS, _NEG = "color:#43c463;font-weight:700;", "color:#f2555a;font-weight:700;"
_CAP_POS = "background-color:rgba(67,196,99,.22);color:#c9f7d6;font-weight:600;"
_CAP_NEG = "background-color:rgba(242,85,90,.22);color:#ffc9cb;font-weight:600;"


def _n(v):
    try:
        s = str(v).replace("$", "").replace(",", "").replace("%", "").strip()
        return float(s) if s not in ("", "—", "None", "nan") else None
    except (TypeError, ValueError):
        return None


def _f2(v):
    try:
        return f"{float(str(v).replace(',', '')):.2f}"
    except (TypeError, ValueError):
        return "—" if str(v).strip().lower() in ("", "nan", "none") else v


def _f0(v):
    try:
        return f"{float(str(v).replace(',', '')):.0f}"
    except (TypeError, ValueError):
        return "—" if str(v).strip().lower() in ("", "nan", "none") else v


_CASH_ROW = "background-color:rgba(58,44,10,.60);color:#ffd479;font-weight:700;"

# Grey/light = the Google-Sheet's exact colors.
_L_OPT = {
    "Put":  "background-color:#2f7e25;color:#fff;font-weight:700;text-align:center;",
    "Call": "background-color:#d9a400;color:#1a1a1a;font-weight:700;text-align:center;",
    "LEAP": "background-color:#3b78d8;color:#fff;font-weight:700;text-align:center;",
    "HOLD": "background-color:#241a00;color:#ffd066;font-weight:700;text-align:center;",
}
_L_POS, _L_NEG = "color:#188038;font-weight:700;", "color:#c5221f;font-weight:700;"
_L_CAP_POS = "background-color:#b7e1cd;color:#0d652d;font-weight:600;"
_L_CAP_NEG = "background-color:#f4c7c3;color:#a50e0e;font-weight:600;"
_L_PL_NEG = "background-color:#f4c7c3;color:#a50e0e;font-weight:700;"
_L_CASH = "background-color:#241a00;color:#ffd066;font-weight:700;"
_L_ROW = "background-color:#e2e5e7;color:#16212c;"   # light data-row bg (sheet look)


def _is_light(bg: str) -> bool:
    h = str(bg).lstrip("#")
    try:
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except ValueError:
        return False
    return (0.299 * r + 0.587 * g + 0.114 * b) > 140


def _tl_styler(vv, cols, light=False):
    OPT = _L_OPT if light else _OPT_STYLE
    POS = _L_POS if light else _POS
    NEG = _L_NEG if light else _NEG
    CAP_POS = _L_CAP_POS if light else _CAP_POS
    CAP_NEG = _L_CAP_NEG if light else _CAP_NEG
    PL_NEG = _L_PL_NEG if light else _NEG            # light sheet reds the P/L cell; dark reds the text
    CASH = _L_CASH if light else _CASH_ROW

    base = _L_ROW if light else ""      # paint every cell light on Grey so it reads like the sheet

    def _rows(row):
        if str(row.get("Stock", "")).strip().upper() in ("CASH", "VAULT"):
            return [CASH] * len(cols)                 # whole cash row highlighted gold
        s = [base] * len(cols)
        cp, k, ot = _n(row.get("Current Price")), _n(row.get("Strike Price")), str(row.get("Opt Typ", "")).strip().upper()
        if "Current Price" in cols and cp is not None and k is not None and ot in ("PUT", "CALL"):
            otm = cp > k if ot == "PUT" else cp < k     # short option safe (OTM) = green
            s[cols.index("Current Price")] = base + (POS if otm else NEG)
        return s

    st = vv.style.apply(_rows, axis=1) \
        .map(lambda v: OPT.get(str(v).strip(), ""), subset=[x for x in ["Opt Typ"] if x in cols]) \
        .map(lambda v: (PL_NEG if (_n(v) or 0) < 0 else ""), subset=[x for x in ["Profit Loss"] if x in cols]) \
        .map(lambda v: (POS if (_n(v) or 0) >= 50 else ""), subset=[x for x in ["Return"] if x in cols]) \
        .map(lambda v: (CAP_NEG if (_n(v) or 0) < 0 else CAP_POS) if _n(v) is not None else "",
             subset=[x for x in ["% Captured"] if x in cols])

    fmt = {col: _f2 for col in ("Current Price", "Strike Price", "Init Prem", "Current Prem") if col in cols}
    if "Qty" in cols:
        fmt["Qty"] = _f0
    return st.format(fmt, na_rep="—")


_RIGHT = {"Current Price", "Strike Price", "Init Prem", "Return", "Qty", "Profit Loss",
          "Cash Reserve", "Cash Release", "Current Prem", "GTC", "% Captured", "DTE", "% Alloc",
          "Orig Strike", "Break Even"}
_F2SET = {"Current Price", "Strike Price", "Init Prem", "Current Prem", "Orig Strike", "Break Even"}


def _tl_palette(c, light):
    if light:
        return dict(row="#ffffff", alt="#eef1f3", txt="#16212c", bd="#c7ced3",
                    hbg="#1c2e33", htxt="#ffffff",
                    opt={"Put": ("transparent", "#347fd1"), "Call": ("transparent", "#b8860b"),
                         "LEAP": ("transparent", "#6b3fa0"), "HOLD": ("transparent", "#8a6800")},
                    pos="#188038", neg="#c5221f",
                    cap_pos=("#b7e1cd", "#0d652d"), cap_neg=("#f4c7c3", "#a50e0e"),
                    pl_neg=("#f4c7c3", "#a50e0e"), cash=("#241a00", "#ffd066"))
    return dict(row=c["panel"], alt=c["bg"], txt=c["text"], bd=c["border"],
                hbg=c["raised"], htxt=c["text"],
                opt={"Put": ("transparent", c["blue"]), "Call": ("transparent", c["gold"]),
                     "LEAP": ("transparent", "#a78bfa"), "HOLD": ("transparent", c["amber"])},
                pos="#43c463", neg="#f2555a",
                cap_pos=("rgba(67,196,99,.22)", "#c9f7d6"), cap_neg=("rgba(242,85,90,.22)", "#ffc9cb"),
                pl_neg=("transparent", "#f2555a"), cash=("rgba(58,44,10,.6)", "#ffd479"))


_CHIP_COLORS = ["#2f6fb0", "#7a4fb0", "#2f8f6b", "#b06a2f", "#8a2f4f",
                "#4f6a2f", "#2f7f8a", "#6a2f8a", "#a03a3a", "#3a5aa0"]


def _logo_cell(tk: str, url: str) -> str:
    """A ticker logo that never leaves a blank cell: a colored initials badge with
    the real logo layered on top (background-image). If FMP hotlink-blocks or the
    logo is missing, the layer is transparent and the initials show through."""
    tk = (tk or "").strip().upper()
    if tk in ("CASH", "VAULT"):
        return f"<img src='{url}' style='width:22px;height:22px;vertical-align:middle;'>" if url else ""
    if not tk:
        return ""
    col = _CHIP_COLORS[sum(ord(x) for x in tk) % len(_CHIP_COLORS)]
    logo = (f"<span style='position:absolute;inset:0;border-radius:5px;"
            f"background:center/contain no-repeat url({url});'></span>") if url else ""
    return (f"<span style='position:relative;display:inline-block;width:24px;height:24px;vertical-align:middle;'>"
            f"<span style='position:absolute;inset:0;display:flex;align-items:center;justify-content:center;"
            f"background:{col};border-radius:5px;color:#fff;font-size:8.5px;font-weight:800;'>{tk[:2]}</span>"
            f"{logo}</span>")


def _cc_basis_map(df) -> dict:
    """{(STOCK, ACCT): (orig_strike, break_even)} from the PUT assignments in the full
    TradeLog — the share-weighted assignment strike and the break-even (strike − premium
    collected). Same reconstruction the Recovery tool uses, so a covered CALL can display
    the cost its shares sit on. Weighted per share (contract weights cancel)."""
    if df is None or getattr(df, "empty", True):
        return {}
    cols = {str(col).strip(): col for col in df.columns}
    sc, ac, stc = cols.get("Stock"), cols.get("Account"), cols.get("Status")
    oc, kc = cols.get("Opt Typ"), cols.get("Strike Price")
    pc, qc = cols.get("Init Prem"), cols.get("Qty")
    if not (sc and ac and stc and oc and kc):
        return {}
    lots: dict[tuple, list] = {}
    for _, r in df.iterrows():
        if not str(r.get(stc, "")).upper().startswith("ASSI"):
            continue
        if "PUT" not in str(r.get(oc, "")).upper():
            continue
        k = _n(r.get(kc))
        if not k or k <= 0:
            continue
        stock = str(r.get(sc, "")).strip().upper()
        acct = str(r.get(ac, "")).strip().upper()
        lots.setdefault((stock, acct), []).append(
            (k, _n(r.get(pc)) or 0.0, _n(r.get(qc)) or 0.0))
    out: dict[tuple, tuple] = {}
    for key, ll in lots.items():
        sh = sum(q for _, _, q in ll)
        if sh <= 0:
            continue
        out[key] = (sum(k * q for k, _, q in ll) / sh,
                    sum((k - pm) * q for k, pm, q in ll) / sh)
    return out


def _attach_cc_basis(view, full_df):
    """Add 'Orig Strike' + 'Break Even' columns to `view` for covered-CALL rows — the
    assignment strike and break-even the shares sit on (blank for puts / cash / no basis).
    `full_df` is the complete TradeLog (needs the ASSIGNED rows to reconstruct the basis)."""
    v = view.copy()
    bmap = _cc_basis_map(full_df)
    if not bmap or "Opt Typ" not in v.columns:
        v["Orig Strike"] = ""
        v["Break Even"] = ""
        return v
    ostr, bev = [], []
    for _, r in v.iterrows():
        is_call = "CALL" in str(r.get("Opt Typ", "")).upper()
        b = bmap.get((str(r.get("Stock", "")).strip().upper(),
                      str(r.get("Account", "")).strip().upper())) if is_call else None
        ostr.append(f"{b[0]:.2f}" if b else "")
        bev.append(f"{b[1]:.2f}" if b else "")
    v["Orig Strike"] = ostr
    v["Break Even"] = bev
    return v


def _tl_html(vv, cols, c, light, max_h: int | None = 600) -> str:
    p = _tl_palette(c, light)
    _LW = 50          # frozen Logo column width (px); Stock freezes right after it
    def _hth(col):
        left = "left:0;" if col == "Logo" else (f"left:{_LW}px;" if col == "Stock" else "")
        wid = f"min-width:{_LW}px;width:{_LW}px;" if col == "Logo" else ""
        z = 5 if col in ("Logo", "Stock") else 2       # frozen corner headers sit above everything
        return (f"<th style='position:sticky;top:0;{left}{wid}z-index:{z};background:{p['hbg']};color:{p['htxt']};"
                f"border:1px solid {p['bd']};padding:7px 9px;text-align:{'right' if col in _RIGHT else 'left'};"
                f"font-weight:700;white-space:nowrap;'>{'' if col == 'Logo' else col}</th>")
    head = "".join(_hth(col) for col in cols)
    body = ""
    for _, row in vv.iterrows():
        cash = str(row.get("Stock", "")).strip().upper() in ("CASH", "VAULT")
        tds = ""
        for col in cols:
            v = row.get(col)
            v = "" if v is None else str(v)
            align = "right" if col in _RIGHT else "left"
            base = f"border:1px solid {p['bd']};padding:5px 9px;white-space:nowrap;text-align:{align};color:{p['txt']};"
            if col == "Stock":      # frozen: stays visible when scrolled right (cash bg, if any, overrides below)
                base = f"position:sticky;left:{_LW}px;z-index:3;background:{p['row']};" + base
            if col == "Logo":
                cell = _logo_cell(str(row.get("Stock", "")), v)
                lbg = p["cash"][0] if cash else p["row"]
                tds += (f"<td style='position:sticky;left:0;z-index:3;background:{lbg};min-width:{_LW}px;width:{_LW}px;"
                        f"border:1px solid {p['bd']};padding:4px 12px;text-align:center;'>{cell}</td>")
                continue
            disp = _f2(v) if col in _F2SET else (_f0(v) if col == "Qty" else v)
            if disp in ("", "None", "nan"):
                disp = "—"
            if cash:
                bg, tc = p["cash"]
                tds += f"<td style='{base}background:{bg};color:{tc};font-weight:700;'>{disp}</td>"
                continue
            style = base
            if col == "Opt Typ" and v.strip() in p["opt"]:
                bg, tc = p["opt"][v.strip()]
                style = (f"border:1px solid {p['bd']};padding:5px 9px;text-align:center;"
                         f"background:{bg};color:{tc};font-weight:700;")
            elif col == "Current Price":
                cp, k, ot = _n(v), _n(row.get("Strike Price")), str(row.get("Opt Typ", "")).strip().upper()
                if cp is not None and k is not None and ot in ("PUT", "CALL"):
                    otm = cp > k if ot == "PUT" else cp < k
                    style += f"color:{p['pos'] if otm else p['neg']};font-weight:700;"
            elif col == "Profit Loss" and (_n(v) or 0) < 0:
                bg, tc = p["pl_neg"]
                style += f"background:{bg};color:{tc};font-weight:700;"
            elif col == "Return" and (_n(v) or 0) >= 50:
                style += f"color:{p['pos']};font-weight:700;"
            elif col == "% Captured" and _n(v) is not None:
                style += f"color:{p['pos'] if (_n(v) or 0) >= 0 else p['neg']};font-weight:700;"
            elif col in ("Orig Strike", "Break Even") and _n(v) is not None:
                # tint each column INDEPENDENTLY vs the CC strike: green when the call's strike is
                # at/above this level (called there = good), red when below. Orig Strike compares to
                # the assigned strike, Break Even to the break-even — each against its own value.
                k = _n(row.get("Strike Price"))
                if k is not None:
                    style += f"color:{p['pos'] if k >= (_n(v) or 0) else p['neg']};font-weight:700;"
            elif col == "Earnings" and v.strip():
                ed, xp = _pdate(v), _pdate(row.get("Exp Date"))
                if ed and xp and ed <= xp:          # earnings on/before expiry → CSP assignment risk
                    style += f"color:{p['neg']};font-weight:700;"
            tds += f"<td style='{style}'>{disp}</td>"
        body += f"<tr style='background:{p['row']};'>{tds}</tr>"
    mh = f"max-height:{max_h}px;" if max_h else ""
    return (f"<div style='overflow:auto;{mh}border:1px solid {p['bd']};border-radius:8px;'>"
            f"<table style='border-collapse:collapse;font-size:14.5px;width:100%;'>"
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>")


def _trade_log_pdf(base: "pd.DataFrame", filt_lbl: str) -> bytes:
    """Open positions as a landscape PDF — one table PER EXPIRY (soonest first), each with its
    DTE/open/contracts header and a Reserve · P/L footer row. Mirrors the on-screen Trade Positions."""
    import datetime as _dt
    from io import BytesIO
    from reportlab.lib.pagesizes import letter, landscape
    from reportlab.lib import colors as rc
    from reportlab.lib.units import inch
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer

    POS = rc.HexColor("#1a7f37"); NEG = rc.HexColor("#cf222e"); MUT = rc.HexColor("#6b7280")
    INK = rc.HexColor("#111827"); HEADBG = rc.HexColor("#1f2937"); LINE = rc.HexColor("#d0d7de")
    BAND = rc.HexColor("#f6f8fa")
    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=styles["Title"], fontSize=17, textColor=INK, alignment=0, spaceAfter=1)
    meta = ParagraphStyle("meta", parent=styles["Normal"], fontSize=8.5, textColor=MUT, spaceAfter=6)
    gsty = ParagraphStyle("grp", parent=styles["Normal"], fontSize=10.5, textColor=HEADBG,
                          fontName="Helvetica-Bold", spaceBefore=11, spaceAfter=3)

    # Columns to print (on-screen order, only those present)
    want = ["Stock", "Account", "Status", "Opt Typ", "Close Date", "Open Date", "Exp Date", "Earnings",
            "Current Price", "Strike Price", "Init Prem", "Return", "Qty", "Profit Loss", "Cash Reserve"]
    cols = [x for x in want if x in base.columns]
    widths_map = {"Stock": 0.62, "Account": 0.55, "Status": 0.5, "Opt Typ": 0.55, "Close Date": 0.68,
                  "Open Date": 0.68, "Exp Date": 0.68, "Earnings": 0.68, "Current Price": 0.72,
                  "Strike Price": 0.7, "Init Prem": 0.62, "Return": 0.6, "Qty": 0.42,
                  "Profit Loss": 0.74, "Cash Reserve": 0.8}
    ci = {col: i for i, col in enumerate(cols)}

    def fmt(col, v):
        if col in _F2SET:
            return _f2(v)
        if col == "Qty":
            return _f0(v)
        if col in ("Profit Loss", "Cash Reserve"):
            n = _n(v)
            return f"{n:,.0f}" if n is not None else (str(v).strip() if str(v).strip() else "—")
        s = str(v).strip()
        return s if s and s.lower() != "nan" else "—"

    story = []
    story.append(Paragraph("Trade Positions — Open", h1))
    story.append(Paragraph(f"{_dt.datetime.now():%Y-%m-%d} &nbsp;·&nbsp; {filt_lbl} &nbsp;·&nbsp; "
                           f"grouped by expiry · Reserve &amp; P/L subtotal per expiry", meta))

    base = base.copy()
    base["_exp"] = pd.to_datetime(base["Exp Date"], errors="coerce")
    today = pd.Timestamp(_dt.date.today()).normalize()
    groups = [(g["_exp"].min(), exp, g) for exp, g in base.groupby("Exp Date", dropna=False)]
    groups.sort(key=lambda x: (pd.isna(x[0]), x[0]))

    for order, exp, g in groups:
        g = g.assign(_s=g["Stock"].astype(str).str.upper()).sort_values("_s")
        reserve = g["Cash Reserve"].map(lambda x: _n(x) or 0).sum() if "Cash Reserve" in g else 0.0
        pl = g["Profit Loss"].map(lambda x: _n(x) or 0).sum() if "Profit Loss" in g else 0.0
        contracts = int(g["Qty"].map(lambda x: _n(x) or 0).sum()) if "Qty" in g else len(g)
        if pd.notna(order):
            dte = (order.normalize() - today).days
            dte_lbl = f"{dte} DTE" if dte > 0 else ("today" if dte == 0 else "expired")
            exp_lbl = order.strftime("%b %-d, %Y")
        else:
            exp_lbl, dte_lbl = (str(exp) or "No expiry"), "—"
        story.append(Paragraph(f"{exp_lbl} &nbsp;·&nbsp; {dte_lbl} · {len(g)} open · {contracts} contracts", gsty))

        data = [cols]; cmds = []
        for _, row in g.iterrows():
            data.append([fmt(col, row.get(col, "")) for col in cols])
            ri = len(data) - 1
            if "Profit Loss" in ci:
                cmds.append(("TEXTCOLOR", (ci["Profit Loss"], ri), (ci["Profit Loss"], ri),
                             POS if (_n(row.get("Profit Loss")) or 0) >= 0 else NEG))
            if "Return" in ci and (_n(row.get("Return")) or 0) >= 50:
                cmds.append(("TEXTCOLOR", (ci["Return"], ri), (ci["Return"], ri), POS))
        # footer: Reserve + P/L subtotal
        foot = ["" for _ in cols]
        if "Stock" in ci:
            foot[ci["Stock"]] = "TOTAL"
        if "Qty" in ci:
            foot[ci["Qty"]] = f"{contracts}"
        if "Cash Reserve" in ci:
            foot[ci["Cash Reserve"]] = f"${reserve:,.0f}"
        if "Profit Loss" in ci:
            foot[ci["Profit Loss"]] = f"{'+' if pl >= 0 else '−'}${abs(pl):,.0f}"
        data.append(foot)
        fr = len(data) - 1
        cmds += [("FONTNAME", (0, fr), (-1, fr), "Helvetica-Bold"), ("BACKGROUND", (0, fr), (-1, fr), BAND)]
        if "Profit Loss" in ci:
            cmds.append(("TEXTCOLOR", (ci["Profit Loss"], fr), (ci["Profit Loss"], fr), POS if pl >= 0 else NEG))

        base_style = [("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("BACKGROUND", (0, 0), (-1, 0), HEADBG),
                      ("TEXTCOLOR", (0, 0), (-1, 0), rc.white), ("FONTSIZE", (0, 0), (-1, -1), 7),
                      ("GRID", (0, 0), (-1, -1), 0.4, LINE), ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
                      ("ALIGN", (0, 0), (min(ci.get("Opt Typ", 3), 3), -1), "LEFT"),
                      ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 3),
                      ("BOTTOMPADDING", (0, 0), (-1, -1), 3), ("LEFTPADDING", (0, 0), (-1, -1), 4),
                      ("RIGHTPADDING", (0, 0), (-1, -1), 4)]
        t = Table(data, colWidths=[widths_map.get(col, 0.6) * inch for col in cols], repeatRows=1)
        t.setStyle(TableStyle(base_style + cmds))
        story.append(t)

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(letter), leftMargin=0.3 * inch, rightMargin=0.3 * inch,
                            topMargin=0.4 * inch, bottomMargin=0.4 * inch, title="Trade Positions")
    doc.build(story)
    return buf.getvalue()


def _trade_log(c: dict) -> None:
    df = _tradelog_full()
    if df.empty:
        st.warning("Couldn't load the TradeLog tab.")
        return
    base = df[df["Status"].str.lower().str.startswith("open")].copy()
    if base.empty:
        st.info("No open positions.")
        return

    # Filters above the expiry groups — iPhone-style segmented buttons: Account · Opt Type · Moneyness.
    accts = sorted(base["Account"].dropna().astype(str).str.strip().replace("", pd.NA).dropna().unique().tolist())
    fa, fo, fm = st.columns([1.3, 1, 1])
    with fa:
        acct = st.segmented_control("Account", ["All"] + accts, default="All", key="cc_tl_acct") or "All"
    with fo:
        otf = st.segmented_control("Opt Type", ["All", "Call", "Put"], default="All", key="cc_tl_opt") or "All"
    with fm:
        mon = st.segmented_control("Moneyness", ["All", "ITM", "OTM"], default="All", key="cc_tl_money") or "All"
    if acct != "All":
        base = base[base["Account"].astype(str).str.strip() == acct]
    if otf != "All":
        base = base[base["Opt Typ"].astype(str).str.strip().str.upper() == otf.upper()]
    if mon != "All":
        _cp = base["Current Price"].map(engine._money)
        _k = base["Strike Price"].map(engine._money)
        _ot = base["Opt Typ"].astype(str).str.strip().str.upper()
        # PUT ITM = price below strike (assignment risk); CALL ITM = price above strike (called away)
        itm = (((_ot == "PUT") & _cp.notna() & _k.notna() & (_cp < _k))
               | ((_ot == "CALL") & _cp.notna() & _k.notna() & (_cp > _k)))
        base = base[itm if mon == "ITM" else ~itm]
    if base.empty:
        st.info("No positions match the filter.")
        return

    _MONEY = "https://cdn.jsdelivr.net/gh/twitter/twemoji@latest/assets/72x72/1f4b0.png"  # 💰

    def _logo(t):
        tu = str(t).upper()
        if tu in ("CASH", "VAULT"):
            return _MONEY
        return f"https://financialmodelingprep.com/image-stock/{t}.png" if t else ""

    base["Logo"] = base["Stock"].astype(str).str.strip().apply(_logo)
    base = _attach_cc_basis(base, df)               # Orig Strike + Break Even on covered-call rows
    light = _is_light(c.get("bg", ""))
    cols = ["Logo"] + [x for x in _TL_COLS if x in base.columns]

    # iPhone-style: one section per EXPIRY (soonest first), rows ordered by Stock, with a
    # Reserve / P-L subtotal under each. No filters — the daily working set is short.
    import datetime as _dt
    base["_exp"] = pd.to_datetime(base["Exp Date"], errors="coerce")
    today = pd.Timestamp(_dt.date.today()).normalize()
    groups = [(g["_exp"].min(), exp, g) for exp, g in base.groupby("Exp Date", dropna=False)]
    groups.sort(key=lambda x: (pd.isna(x[0]), x[0]))

    muted, text, panel, border = c["muted"], c["text"], c["panel"], c["border"]
    pos, neg = c["pos"], c["neg"]
    for order, exp, g in groups:
        g = g.assign(_s=g["Stock"].astype(str).str.upper()).sort_values("_s")   # order by stock
        reserve = g["Cash Reserve"].map(lambda x: _n(x) or 0).sum() if "Cash Reserve" in g else 0.0
        pl = g["Profit Loss"].map(lambda x: _n(x) or 0).sum() if "Profit Loss" in g else 0.0
        contracts = int(g["Qty"].map(lambda x: _n(x) or 0).sum()) if "Qty" in g else len(g)
        if pd.notna(order):
            exp_lbl = order.strftime("%b %-d")
            dte = (order.normalize() - today).days
            dte_lbl = f"{dte} DTE" if dte > 0 else ("today" if dte == 0 else "expired")
        else:
            exp_lbl, dte_lbl = (str(exp) or "No expiry"), "—"
        plc = pos if pl >= 0 else neg
        st.markdown(
            f"<div style='display:flex;align-items:baseline;gap:12px;flex-wrap:wrap;margin:18px 0 5px;'>"
            f"<span style='font-size:16px;font-weight:900;color:{text};'>📅 {exp_lbl}</span>"
            f"<span style='font-size:12px;font-weight:700;color:{muted};'>{dte_lbl} · "
            f"{len(g)} open · {contracts} contracts</span></div>", unsafe_allow_html=True)
        vv = g[cols].reset_index(drop=True)
        st.markdown(_tl_html(vv, cols, c, light, max_h=None), unsafe_allow_html=True)
        st.markdown(
            f"<div style='text-align:right;font-size:12.5px;font-weight:700;color:{muted};margin:5px 2px 2px;'>"
            f"Reserve <b style='color:{text};'>${reserve:,.0f}</b> &nbsp;·&nbsp; "
            f"P/L <b style='color:{plc};'>{'+' if pl >= 0 else '−'}${abs(pl):,.0f}</b></div>",
            unsafe_allow_html=True)

    csv_df = base[[x for x in cols if x != "Logo"]]
    b1, b2, b3 = st.columns([2, 1, 1])
    with b1:
        st.caption(f"**{len(base)}** positions · **{len(groups)}** expiries")
    with b2:
        _filt = " · ".join(x for x in [None if acct == "All" else acct,
                                       None if otf == "All" else otf,
                                       None if mon == "All" else mon] if x) or "All positions"
        try:
            st.download_button("⬇ Download PDF", _trade_log_pdf(base, _filt),
                               f"JP_Trade_Positions_{_dt.date.today():%Y-%m-%d}.pdf",
                               "application/pdf", use_container_width=True, type="primary")
        except Exception as e:
            st.caption(f"PDF n/a: {e}")
    with b3:
        st.download_button("Download CSV", csv_df.to_csv(index=False).encode(),
                           "trade_log.csv", "text/csv", use_container_width=True)


def render(c: dict) -> None:
    """Portfolio Center — the Monitor Board (Trade Position and P/L are their own pages)."""
    _monitor_board(c)


def render_trade_log(c: dict) -> None:
    """Trade Position page."""
    _trade_log(c)


_MONTHS_ORDER = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                 "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _pl_yoy(c: dict, df: pd.DataFrame) -> None:
    """Year-over-year monthly comparison — grouped bars, one bar per year per month,
    so 2025 vs 2026 (vs 2024) sit side by side and the seasonal pattern reads at a glance."""
    a, b = st.columns([1, 1.2])
    with a:
        basis = st.radio("Basis", ["Open Date", "Close Date"], horizontal=True, key="pl_yoy_basis")
    with b:
        metric = st.radio("Metric", ["Profit / Loss", "Cash Reserve", "# Trades"],
                          horizontal=True, key="pl_yoy_metric")
    roll = engine.pl_rollup(df, basis)
    if roll.empty:
        return
    agg = roll.groupby(["Year", "_m", "Month"], as_index=False).agg(
        pl=("P/L", "sum"), cash=("Cash Reserve", "sum"), n=("Stock", "size"))
    agg["Year"] = agg["Year"].astype(int).astype(str)
    fld = {"Profit / Loss": "pl", "Cash Reserve": "cash", "# Trades": "n"}[metric]
    yfmt = "d" if metric == "# Trades" else "$,.0f"
    years = sorted(agg["Year"].unique(), reverse=True)[:2]             # current + previous only
    agg = agg[agg["Year"].isin(years)]                                 # drop older years (fits 1 page)
    order = [m for m in _MONTHS_ORDER if m in set(agg["Month"])]
    # Current year pops in blue (gold is reserved for the brand); the prior year recedes to
    # grey (theme-aware — light grey on dark, dark grey on the grey theme).
    cur_col = "#3b82f6"
    palette = [cur_col, c["mid"]]
    ax = dict(labelColor=c["mid"], titleColor=c["muted"], gridColor=c["border_soft"],
              domainColor=c["border"], tickColor=c["border"], labelFontSize=13, titleFontSize=12)
    cscale = alt.Scale(domain=years, range=palette[:len(years)])

    # Monthly account % change (IRA+LLC combined) from the Performance sheet, matched by
    # year-month, so each bar can also show how the portfolio moved that month.
    pctmap = {}
    try:
        mdf, _ = benchmark.monthly_df()
        if not mdf.empty:
            mm = mdf.dropna(subset=["date"]).copy()
            base = mm["ira_start"].fillna(0) + mm["llc_start"].fillna(0)
            endv = mm["IRA"].fillna(0) + mm["LLC"].fillna(0)
            mm["pctv"] = (endv - base) / base.replace(0, pd.NA)
            for _, rr in mm.iterrows():
                pctmap[(str(rr["date"].year), rr["date"].strftime("%b"))] = rr["pctv"]
    except Exception:
        pctmap = {}
    agg["pct"] = [pctmap.get((y, m)) for y, m in zip(agg["Year"], agg["Month"])]

    def panel(field, title, height, show_x, legend, pct_labels=False):
        fmt = "d" if field == "n" else "$,.0f"
        lbl = "d" if field == "n" else "$.2s"                 # compact label (e.g. $56k)
        x = alt.X("Month:N", sort=order, title=None,
                  axis=(alt.Axis(labelAngle=0, **ax) if show_x else None))
        xo = alt.XOffset("Year:N", sort=years)
        bars = alt.Chart(agg).mark_bar(cornerRadiusTopLeft=3, cornerRadiusTopRight=3).encode(
            x=x, xOffset=xo,
            y=alt.Y(f"{field}:Q", title=title, axis=alt.Axis(format=fmt, **ax)),
            color=alt.Color("Year:N", scale=cscale, legend=None),
            tooltip=[alt.Tooltip("Year:N"), alt.Tooltip("Month:N"),
                     alt.Tooltip("pl:Q", title="Profit / Loss", format="$,.0f"),
                     alt.Tooltip("cash:Q", title="Cash Reserve", format="$,.0f"),
                     alt.Tooltip("n:Q", title="# Trades", format="d"),
                     alt.Tooltip("pct:Q", title="Acct % chg", format="+.1%")])
        # Value labels on BOTH years (current bright, previous grey). When % labels ride
        # above, lift the $ value to make room for the % line beneath it.
        labels = alt.Chart(agg).mark_text(dy=(-23 if pct_labels else -8),
                                          fontSize=15, fontWeight="bold",
                                          color=c["text"]).encode(   # $ value in regular ink (both years)
            x=x, xOffset=xo, y=alt.Y(f"{field}:Q"),
            text=alt.Text(f"{field}:Q", format=lbl))
        layers = [bars, labels]
        if pct_labels:                                        # monthly account % move, green/red by sign
            pdata = agg[agg["pct"].notna()]
            plabels = alt.Chart(pdata).mark_text(dy=-7, fontSize=12, fontWeight="bold").encode(
                x=x, xOffset=xo, y=alt.Y(f"{field}:Q"),
                text=alt.Text("pct:Q", format="+.1%"),
                color=alt.condition("datum.pct >= 0", alt.value(c["pos"]), alt.value(c["neg"])))
            layers.append(plabels)
        return alt.layer(*layers).properties(height=height, width="container")

    sw = "".join(
        f"<span style='display:inline-block;width:11px;height:11px;border-radius:3px;"
        f"background:{palette[i]};vertical-align:middle;margin:0 4px 0 12px;'></span>"
        f"<span style='font-size:13px;color:{c['text']};font-weight:600;'>{yr}</span>"
        for i, yr in enumerate(years))
    st.markdown(f"##### 📊 {metric} by month — year over year &nbsp;{sw}"
                f"&nbsp; <span style='font-size:12px;color:{c['muted']};font-weight:400'>· # Trades below</span>",
                unsafe_allow_html=True)
    if metric == "# Trades":                                  # already the # Trades chart
        chart = panel("n", metric, 300, True, True)
    else:                                                     # metric on top, # Trades "volume" strip below
        main = panel(fld, metric, 240, False, True, pct_labels=(metric == "Profit / Loss"))
        vol = panel("n", "# Trades", 90, True, False)
        chart = alt.vconcat(main, vol, spacing=6)          # same categories keep the strips aligned
    # Fit the whole thing (incl. axis + labels) to the container so Dec isn't clipped.
    chart = chart.properties(
        padding={"left": 4, "right": 22, "top": 6, "bottom": 4},
        autosize=alt.AutoSizeParams(type="fit-x", contains="padding"))
    chart = chart.configure_view(strokeWidth=0, fill=None).configure(background="transparent")
    st.altair_chart(chart, use_container_width=True)


def render_pl(c: dict) -> None:
    """P/L page — a year-over-year monthly comparison, then Open/Close drill-downs."""
    df = _tradelog()
    if df.empty:
        st.warning("Couldn't load the TradeLog tab.")
        return
    _pl_yoy(c, df)
    st.write("")
    col1, col2 = st.columns(2)
    with col1:
        _pl_section(c, "📆", "P/L by Open Date", "Year → Month → Week → Account → Stock (by entry).",
                    engine.pl_rollup(df, "Open Date"), "cc_open")
    with col2:
        _pl_section(c, "✅", "P/L by Close Date", "Year → Month → Week → Account → Stock (realized).",
                    engine.pl_rollup(df, "Close Date"), "cc_close")
