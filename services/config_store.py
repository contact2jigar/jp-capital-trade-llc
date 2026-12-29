"""config_store — the app's settings, read from (and written back to) the Config
table in JPDataRepository, so the sheet is the single source of truth across web
and iPhone.

Config table columns:  module · key · value · type · updated · note
Lookup key is "module.key" (e.g. "growth_planner.target_aor_pct").

READ:  public CSV export (no auth) — load_config() / get().
WRITE: POST to the Apps Script web app (runs as Jigar) — set_value(). Needs the
       doPost extended with a {"config": {...}} branch (see JP_Log_Post_Howto.md).
"""

from __future__ import annotations

from datetime import date

from config import sheet as _sheet
from config import settings
from services.gsheet import read_published_csv


def _cast(value, type_):
    """Cast a cell string to the type named in the `type` column."""
    t = (str(type_) or "").strip().lower()
    s = ("" if value is None else str(value)).strip()
    if s == "":
        return None
    if t in ("int",):
        try:
            return int(float(s))
        except ValueError:
            return None
    if t in ("pct", "float", "number"):
        try:
            return float(s)
        except ValueError:
            return None
    if t in ("bool",):
        return s.upper() in ("TRUE", "1", "YES", "Y")
    return s  # string / enum / anything else


def load_config() -> dict:
    """{'module.key': typed_value} from the Config table. {} if unreachable."""
    df = read_published_csv(_sheet.DATA_REPO_ID, _sheet.data_repo_gid("config"))
    out: dict = {}
    if df is None or df.empty:
        return out
    for _, row in df.iterrows():
        mod = str(row.get("module", "")).strip()
        key = str(row.get("key", "")).strip()
        if not mod or not key:
            continue
        out[f"{mod}.{key}"] = _cast(row.get("value"), row.get("type"))
    return out


def get(module: str, key: str, default=None):
    """Typed value for module.key, or `default` if missing/unreadable."""
    val = load_config().get(f"{module}.{key}")
    return default if val is None else val


def set_value(module: str, key: str, value) -> str | None:
    """Write module.key = value back to the Config table via the Apps Script web app.

    Returns the ISO date stamped on success, or None if no endpoint is configured
    / the post failed. The web app answers 405 even on success, so a 405 is treated
    as OK (same quirk as the trade-log poster). Caller should clear the read cache.
    """
    url = settings.get_secret("gsheet.config_web_app_url", "")
    if not url:
        return None                  # write-back not configured yet (deploy the Config web app)
    today = date.today().isoformat()
    payload = {"table": "Config",
               "match": {"module": module, "key": key},
               "set": {"value": value, "updated": today}}
    # Use requests + certifi — the same proven SSL path as the CSV reads. The
    # framework Python's urllib has no CA bundle, so urllib SSL-fails here.
    try:
        import certifi
        import requests
        requests.post(url, json=payload, verify=certifi.where(), timeout=30)
        return today
    except Exception:
        return None


def _post(payload: dict) -> bool:
    """POST a payload to the JPDataRepository web app. True on success (best-effort — the app
    answers 405 even on success, so any completed request counts). Uses requests + certifi:
    the framework Python's urllib has no CA bundle and SSL-fails here."""
    url = settings.get_secret("gsheet.config_web_app_url", "")
    if not url:
        return False
    try:
        import certifi
        import requests
        requests.post(url, json=payload, verify=certifi.where(), timeout=30)
        return True
    except Exception:
        return False


def upsert(table: str, match: dict, set_: dict) -> bool:
    """Update the row in `table` whose match-columns all equal (append if none), by column name."""
    stamped = dict(set_)
    stamped.setdefault("updated", date.today().isoformat())
    return _post({"table": table, "match": match, "set": stamped})


def replace_table(table: str, rows: list[list]) -> bool:
    """Replace ALL data rows of `table` (header kept) with `rows` — each in the tab's column order.
    Used by the Fidelity-CSV sync to rewrite PortfolioAssets (needs the web app's `replace` mode)."""
    return _post({"table": table, "replace": rows})


def clear_cache() -> None:
    """Drop the cached CSV so the next read reflects a write-back."""
    try:
        from services import gsheet as _g
        _g._read_published_csv_cached.clear()   # st.cache_data clear on the inner reader
    except Exception:
        pass
