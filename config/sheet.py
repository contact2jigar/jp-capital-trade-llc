"""Single source of truth for the Google Sheet the app reads.

WHY THIS FILE EXISTS
--------------------
Every module that touches the WatchList imports from here, so replacing the sheet
in the future is a ONE-LINE change: update ``WORKBOOK_ID`` below and nothing else.

Google preserves each tab's gid when you "Make a copy" of a workbook — only the
workbook (file) ID changes. Verified 2026-09-13: after a fresh copy, the WatchList
tab kept gid 337359953; just the file ID changed. So the ``TABS`` gids below stay
valid across copies and normally never need touching.

SHARING REQUIREMENT
-------------------
The app reads the sheet through the public CSV-export URL, so the workbook must be
shared **"Anyone with the link → Viewer"** (Share → General access). A fresh copy
starts private; if reads fail with an HTML sign-in page instead of data, re-check
this setting.

WHERE THE ID LIVES (kept out of the public repo)
------------------------------------------------
The workbook ID is the pointer to your trade data, so it is NOT hard-coded here.
It is read from Streamlit Secrets (or a ``GSHEET_WORKBOOK_ID`` env var):

    # .streamlit/secrets.toml  (gitignored locally · pasted into the Cloud UI)
    [gsheet]
    workbook_id = "your-sheet-file-id"

The tab gids below are harmless without the workbook ID, so they stay in code.
"""

from __future__ import annotations

from config import settings

# The workbook (file) ID — read from Secrets so it never sits in the public repo.
WORKBOOK_ID = str(settings.get_secret("gsheet.workbook_id", "")).strip()

# Logical tab name → gid. Stable across copies; edit only if a tab is recreated.
TABS: dict[str, str] = {
    # The standalone WatchList tab was removed (consolidated into TradeRadar); the
    # universe now reads from TradeRadar, which carries the same Stock / Stock Type.
    "traderadar": "921423444",      # RH scanner + Stock / Stock Type (the live universe)
    "tradelog": "1662549766",
    "tradelogjp": "1611145497",     # JP Dual Hedge log (CSP + JP Put/Call Hedge legs)
    "monitorboard": "700303030",
    "performance": "1485071492",
    "scoreboard": "1784110097",     # daily J vs Rayan vs SPY
    "rhsecret": "1624192832",       # RH_ACCESS/REFRESH/DEVICE token block (label col A, value col B)
    "vixboard": "764840241",        # VIX/VXN/SMH-RV30 volatility regime board (VXN drives)
    "recoveryportfolio": "1916959821",  # RecoveryPortfolio — pasted from the web Fidelity-CSV tool (Account·Stock·Shares·AvgCost·NowPx·NowVal·AtAvgVal)
}


def gid(tab: str) -> str:
    """gid for a named tab (KeyError if the name isn't registered above)."""
    return TABS[tab]
