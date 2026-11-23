"""Cross-page state that survives a full reload.

The top-nav tabs are anchor links, so clicking one does a real browser navigation
that wipes ``st.session_state``. A ``cache_resource`` dict lives in the server
process instead, so the last Candidate Hunt (scan + meta) persists across tab
switches. Single-user app, so a shared store is fine.
"""

from __future__ import annotations

import streamlit as st


@st.cache_resource(show_spinner=False)
def hunt_store() -> dict:
    return {}


def save_hunt(scan, meta) -> None:
    s = hunt_store()
    s["scan"], s["meta"] = scan, meta


def load_hunt():
    """(scan_df, meta) — from session_state first (same session), else the store."""
    scan = st.session_state.get("csp_scan")
    meta = st.session_state.get("csp_scan_meta")
    if scan is None:
        s = hunt_store()
        scan, meta = s.get("scan"), s.get("meta")
    return scan, meta


def save_fidelity(positions: list, meta: dict) -> None:
    """Uploaded Fidelity positions — kept app-wide for the life of the server."""
    s = hunt_store()
    s["fidelity"], s["fidelity_meta"] = positions, meta


def load_fidelity():
    """(positions, meta) or (None, None) — usable by any panel, survives tab switches."""
    s = hunt_store()
    return s.get("fidelity"), s.get("fidelity_meta")


def save_fidelity_raw(data: bytes, meta: dict) -> None:
    """Raw Fidelity CSV bytes — kept app-wide so a tool can re-parse with its OWN
    account map (e.g. Recovery Portfolio wants Rollover IRA, which the default
    reconcile map drops). Independent of the parsed ``fidelity`` store above."""
    s = hunt_store()
    s["fid_raw"], s["fid_raw_meta"] = data, meta


def load_fidelity_raw():
    """(raw_bytes, meta) or (None, None)."""
    s = hunt_store()
    return s.get("fid_raw"), s.get("fid_raw_meta")


def save_stage1(df, meta) -> None:
    """The FinViz tab's narrowed result (+ its meta) — kept so it survives navigation,
    so you narrow once then tweak result filters without re-running the Yahoo step."""
    s = hunt_store()
    s["stage1"], s["stage1_meta"] = df, meta


def load_stage1():
    """(stage1_df, meta) — session first (same session), else the store. (None, None) if unrun."""
    df = st.session_state.get("csp_s1")
    meta = st.session_state.get("csp_s1_meta")
    if df is None:
        s = hunt_store()
        df, meta = s.get("stage1"), s.get("stage1_meta")
    return df, meta


def save_hunt_inputs(inp: dict) -> None:
    """The last Candidate-Hunt scan inputs, so Decision Desk can re-run the hunt."""
    hunt_store()["inputs"] = inp


def load_hunt_inputs():
    return hunt_store().get("inputs")


def save_gtc_placed(keys: list) -> None:
    """Which open puts the user has confirmed have a live GTC order at the broker.
    Fidelity can't export open orders, so this is a manual weekly tick that persists."""
    hunt_store()["gtc_placed"] = list(keys)


def load_gtc_placed():
    """List of placed-GTC keys, or None if the user has never set it."""
    return hunt_store().get("gtc_placed")
