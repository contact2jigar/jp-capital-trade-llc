"""WheelEngine sidebar — brand + anchor-link grouped nav + Dark/Grey toggle.

Everything is URL-driven (`?nav=<Page>&theme=<Theme>`) so both the active page
and the theme survive every click — no session state, no reset.
"""

from __future__ import annotations

import streamlit as st

from ui import brand, nav


def _enc(s: str) -> str:
    return s.replace(" ", "%20").replace("&", "%26")


def _href(page: str, theme: str, col: set[str] | None = None) -> str:
    url = f"?nav={_enc(page)}&theme={theme}"
    if col:
        url += "&col=" + ",".join(_enc(s) for s in sorted(col))
    return url


def _toggle_href(section: str, active: str, theme: str, col: set[str]) -> str:
    new = set(col) ^ {section}                            # toggle this section in/out of the collapsed set
    return _href(active, theme, new)


def render_sidebar(c: dict, active: str, theme: str) -> None:
    with st.sidebar:
        st.markdown(
            f'<div class="sb-logo"><div class="sb-logo-icon">{brand.gearframe(44)}</div>'
            '<div><div class="sb-logo-title">Wheel<span class="eng">Engine</span></div>'
            '<div class="sb-logo-sub">by JP Capital &amp; Trade</div></div></div>',
            unsafe_allow_html=True)
        # (Refresh lives on the 🔄 in every page's banner now — no sidebar button needed.)

        # Which groups are collapsed — carried in the URL (?col=A,B) so it survives every click,
        # same URL-driven pattern as nav/theme (no session state, no reset).
        _raw = st.query_params.get("col", "")
        col = {s for s in _raw.split(",") if s}

        html = ""
        for section, items in nav.SIDE_GROUPS.items():
            if section:                                   # "" = standalone group (e.g. Cockpit), no header
                closed = section in col
                caret = "▸" if closed else "▾"
                html += (f'<a href="{_toggle_href(section, active, theme, col)}" target="_self" '
                         f'class="sb-section"><span>{section}</span>'
                         f'<span class="sb-caret">{caret}</span></a>')
                if closed:
                    continue                              # header only — items hidden until re-opened
            for label, icon, target in items:
                cls = "sb-item active" if target == active else "sb-item"
                html += (f'<a href="{_href(target, theme, col)}" target="_self" class="{cls}">'
                         f'{icon}&nbsp;&nbsp;{label}</a>')

        html += ('<div class="sb-tagline">Finds · sizes · ranks.<br>Never places an order.</div>'
                 '<span class="sb-section">Theme</span><div class="sb-themes">')
        for t, label in (("Dark", "🌙 Dark"), ("Grey", "◻︎ Grey")):
            tc = "sb-theme active" if t == theme else "sb-theme"
            html += f'<a href="{_href(active, t, col)}" target="_self" class="{tc}">{label}</a>'
        html += '</div>'

        st.markdown(html, unsafe_allow_html=True)
