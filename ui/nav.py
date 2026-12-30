"""WheelEngine navigation — grouped sections (sidebar order) + routing."""

from __future__ import annotations

# TOP tabs — the WheelEngine daily flow. Candidate Scanner is now a Tool (discovery,
# occasional — it builds the WatchList), so it's off the daily top nav.
TOP: list[tuple[str, str]] = [
    ("Cockpit", "🛰️"),
    ("Trade Positions", "📒"),
    ("Decision Desk", "⚖️"),
    ("LEAP Scanner", "🚀"),
    ("Day Predictor", "🔮"),
]

# LEFT sidebar groups → [(label, icon, target_page)]. "Command Center" points back to
# the WheelEngine home so we don't need a Back button on every page.
#
# TOP of the side menu mirrors the iPhone app's page order (the clean daily flow
# Jigar prefers) + Reconcile pulled up here because it's his most-used tool. Pages
# that exist only on the web (portfolio analytics, scanners, reference) sit BELOW,
# so the menus feel like one product. iPhone order:
#   Cockpit · Trade Log · Trade Radar · Day Predictor · Recovery · Projection ·
#   Scope · BB Reversion · Price Wall · Seasonality
SIDE_GROUPS: dict[str, list[tuple[str, str, str]]] = {
    # ── TOP = iPhone hub structure, mirrored as grouped pages (iPhone has no hubs on web,
    #    so each iPhone hub becomes a labeled group with its tabs as rows). Groups + order
    #    match the iPhone sidebar: Cockpit · My Positions · Portfolio · JP Trade Builder ·
    #    Monitor · Research · Reference. Web-only extras sit in their own groups at the BOTTOM.
    #    Labels mirror the iPhone app; the 3rd tuple item is the (unchanged) route key. ──
    "": [
        ("Cockpit", "🎛️", "Cockpit"),
        ("My Positions", "📒", "Trade Positions"),         # iPhone "My Positions" (was "Trade Log")
    ],
    "PORTFOLIO": [                                          # iPhone Portfolio hub: Portfolio·Recovery·Income·Projection
        ("Reconcile", "🔄", "Reconcile"),                  # daily first step — Jigar always runs it (web-only)
        ("Recovery Portfolio", "⛰️", "Recovery Portfolio"),
        ("Rollover Monitor", "🔁", "Rollover Monitor"),    # Rollover + Roth redeploy: entry → now → return
        ("Recovery Tool", "🛟", "Recovery Tool"),
        ("DCA Recovery", "📉", "DCA Recovery"),             # recovery-family (web-only tab)
        ("Income Planner", "💰", "Income Planner"),
        ("Projection", "🎯", "Projection"),
        ("Growth Planner", "🚀", "Growth Planner"),      # 2027 two-slider what-if: deploy × AOR
    ],
    "JP TRADE BUILDER": [                                   # iPhone JP Trade Builder hub: Trade Radar·Hedge Builder·Turbo·Price Wall
        ("Trade Radar", "📡", "Decision Desk"),
        ("JP Trade Builder", "🛡️", "CSP Planner"),         # Hedge Builder + Turbo tabs live inside this page
        ("Price Wall", "🏛️", "Price Wall Map"),
    ],
    "MONITOR": [                                            # iPhone Monitor hub: Hedge Monitor · CC Guard
        ("Hedge Monitor", "⚖️", "Hedge Monitor"),
        ("CC Guard", "🩺", "CC Guard"),
    ],
    "RESEARCH": [                                           # iPhone Research hub + web-only research tools
        ("Trade History", "🕰️", "Trade History"),
        ("Assignment History", "📥", "Assignment History"), # recent PUT assignments → replay in TOS (web-only)
        ("Scope", "🔭", "Stock Scope"),
        ("BB Reversion", "⤵️", "BB Reversion"),
        ("Scoreboard", "🏁", "Scoreboard"),
        ("Seasonality", "📅", "Seasonality"),
        ("Day Predictor", "🔮", "Day Predictor"),           # web-only
        ("Net Impact", "🐋", "Net Impact"),                # web-only
        ("Backtest", "⏮️", "Backtest"),                    # web-only
    ],
    "REFERENCE": [
        ("Wheel Rules", "📜", "Wheel Rules"),            # the 8 gates + drawdown lessons, one checklist
        ("JP Strategy", "🛡️", "JP Strategy"),
        ("Framework 2.0", "🎯", "Framework 2.0"),
        ("Risk Gates", "🛡️", "Risk Gates"),
        ("Entry Setup", "📊", "Entry Setup"),
        ("3-Tier & Deployment", "🪜", "3-Tier & Deployment"),
        ("Financials", "💵", "Financials"),
    ],
    "TOOLS": [                                              # iPhone TOOLS group
        ("Retirement Planner", "🏖️", "Retirement Planner"),  # "will my money last?" draw-down survival
    ],
    # ── web-only, below the iPhone-mirrored section ──
    "ANALYTICS": [
        ("P/L", "📊", "P/L"),
        ("Performance", "📈", "Performance"),
        ("Allocation", "🧮", "Allocation"),
    ],
    "MORE": [
        ("LEAP Scanner", "🚀", "LEAP Scanner"),
        ("Candidate Scanner", "🔎", "Candidate Scanner"),
        ("Report", "📄", "Report"),
    ],
}

# NOTE: command_center.py and cockpit.py are no longer menu pages, but both stay in
# the tree as SHARED code — command_center.board_data + cockpit's palettes/helpers are
# imported by cockpit_board, pl, leap_scanner, trade_position and day_predictor.
ROUTES: dict[str, str] = {
    "Cockpit":           "ui.pages.cockpit_board",       # the Board is the Cockpit
    "Trade Positions":   "ui.pages.trade_position",
    "Candidate Scanner": "ui.pages.csp_scanner",
    "LEAP Scanner":      "ui.pages.leap_scanner",
    "Decision Desk":     "ui.pages.candidate_hunt",
    "Day Predictor":     "ui.pages.day_predictor",
    "P/L":               "ui.pages.pl",
    "Performance":       "ui.pages.performance",
    "Projection":        "ui.pages.projection",
    "Growth Planner":    "ui.pages.growth_planner",
    "Retirement Planner": "ui.pages.retirement_planner",
    "Recovery Tool":     "ui.pages.recovery",
    "DCA Recovery":      "ui.pages.dca_recovery",
    "Recovery Portfolio": "ui.pages.recovery_portfolio",
    "Rollover Monitor": "ui.pages.rollover_monitor",
    "Income Planner":    "ui.pages.income",
    "CSP Planner":       "ui.pages.csp_planner",
    "Assignment History": "ui.pages.assignment_history",
    "CC Guard": "ui.pages.called_away",
    "Hedge Monitor": "ui.pages.hedge_monitor",
    "Allocation":        "ui.pages.allocation",
    "Stock Scope":       "ui.pages.stock_scope",
    "Trade History":     "ui.pages.trade_history",
    "BB Reversion":      "ui.pages.bb_reversion",
    "Price Wall Map":    "ui.pages.price_wall_map",
    "Seasonality":       "ui.pages.seasonality",
    "Scoreboard":        "ui.pages.scoreboard",
    "Net Impact":        "ui.pages.net_impact",
    "Backtest":          "ui.pages.backtest",
    "Reconcile":         "ui.pages.reconcile",
    "Report":            "ui.pages.report",
    "Entry Setup":       "ui.pages.entry_setup",
    "Risk Gates":        "ui.pages.risk_gates",
    "Wheel Rules":       "ui.pages.ref_wheel_rules",
    "JP Strategy":       "ui.pages.ref_jp_strategy",
    "Framework 2.0":     "ui.pages.ref_framework2",
    "3-Tier & Deployment": "ui.pages.ref_tier_deploy",
    "Financials":        "ui.pages.financials_ref",
}

DEFAULT = "Cockpit"
