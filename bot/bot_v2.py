"""
WheelEngine BOT - Framework 2.0 Compliant
3 Jobs: GTC for CSP, NEW CSP, Friday CC Refresh

RULE: ALERTS ONLY, NEVER PLACES ORDERS
DATA: Real-time quotes via Robinhood (rh_quote.py). NO Yahoo.

Author: Framework 2.0 session, Oct 9 2026
"""

from datetime import datetime
from typing import List, Dict, Optional

try:
    from bot.rh_quote import get_prices, get_option_chain
except ImportError:
    from rh_quote import get_prices, get_option_chain


# ============ DATA REFRESH (RH REAL-TIME) ============

def refresh_prices(positions: List[Dict], candidates: List[Dict]) -> None:
    """
    Fetch live RH prices for all underlyings + option marks.
    Mutates dicts in place. Replaces Yahoo entirely.
    """
    tickers = sorted({p['ticker'] for p in positions} | {c['ticker'] for c in candidates})
    live = get_prices(tickers)

    for p in positions:
        p['underlying_price'] = live.get(p['ticker']) or p.get('underlying_price', 0)
        chain = get_option_chain(
            p['ticker'], p['expiry'], p['strike'],
            opt_type='put' if p['type'] == 'PUT' else 'call'
        )
        if chain:
            p['current_price'] = chain['mark']

    for c in candidates:
        spot = live.get(c['ticker'])
        if spot:
            c['underlying_price'] = spot


# ============ JOB 1: GTC FOR CSP ============

def job_1_gtc(positions: List[Dict]) -> List[str]:
    """
    Scan all open short CSPs. Alert when current price <= GTC target.
    DTE buckets: >21 → 40%, 14-21 → 25%, 7-14 → 20%, <7 → 10%
    """
    alerts = []
    for p in positions:
        if p['type'] != 'PUT' or p['qty'] >= 0:
            continue  # skip non-short-puts
        
        dte = p['dte']
        if dte <= 0:
            continue
        
        if dte > 21:
            target_pct = 0.40
        elif dte > 14:
            target_pct = 0.25
        elif dte > 7:
            target_pct = 0.20
        else:
            target_pct = 0.10
        
        target = p['cost_basis'] * target_pct
        
        if p['current_price'] <= target:
            alerts.append(
                f"GTC: {p['ticker']} ${p['strike']} {p['expiry']} — "
                f"current ${p['current_price']:.2f} ≤ target ${target:.2f} "
                f"({p.get('account', '?')})"
            )
    return alerts


# ============ JOB 2: NEW CSP ============

def job_2_new_csp(candidates: List[Dict]) -> List[str]:
    """
    Alert when candidate passes trade-level LOCKS + fires one of 7 setups.
    Trend setup is watch-only (not alerted).
    """
    alerts = []
    for c in candidates:
        if not pass_locks(c):
            continue
        setup = fires_setup(c)
        if not setup:
            continue
        alerts.append(
            f"NEW CSP: {c['ticker']} ${c['strike']} {c.get('expiry', '')} — "
            f"setup={setup}, AOR={c.get('aor', '?')}%, tier={c.get('tier', '?')}"
        )
    return alerts


def pass_locks(c: Dict) -> bool:
    """
    Framework 2.0 trade-level LOCKS.
    (Vault 30% and VIX allocation are portfolio-level, handled outside bot.)
    """
    if c.get('cap_breach'):
        return False
    if c.get('breaker_freeze'):
        return False
    if c.get('duplicate_or_weekly_breach'):
        return False
    if c.get('earnings_inside'):
        return False
    if c['rsi'] > 65 or c['bb'] == 'UPPER':
        return False
    if c['off_high_pct'] < 0.20:
        return False
    return True


def fires_setup(c: Dict) -> Optional[str]:
    """Return setup name if any of 7 fires. Trend is watch-only, not alerted."""
    if c['day_change'] <= -(c['iv'] / 15):
        return 'IV_DROP_FULL'
    if c['day_change'] <= -(c['iv'] / 20):
        return 'IV_DROP_APPROACH'
    if c['rsi'] < 40 and c.get('lower_bb_touched') and c.get('green_close'):
        return 'REVERSAL'
    if c['rsi'] < 35 and c.get('candle_below_lower_bb'):
        return 'DEEP_VALUE'
    
    two_day_drop = c.get('two_day_drop')
    if two_day_drop is not None and two_day_drop <= -(c['iv'] / 15):
        return 'IV_DROP_2DAY'
    
    if c.get('quality_pullback'):
        return 'QUALITY_PULLBACK'
    if c['bb'] == 'MID':
        return 'MID_BAND'
    if c.get('sma50_reclaim'):
        return '50_SMA_RECLAIM'
    return None


# ============ JOB 3: FRIDAY CC CHECK ============

def job_3_friday_cc(positions: List[Dict], today: datetime) -> List[str]:
    """
    Fridays only. Scan short CCs expiring today.
    Alert OTM CCs (stock < strike) = refresh opportunity.
    """
    alerts = []
    if today.weekday() != 4:  # 4 = Friday
        return alerts
    
    today_str = today.strftime('%Y-%m-%d')
    for p in positions:
        if p['type'] != 'CALL' or p['qty'] >= 0:
            continue
        if p['expiry'] != today_str:
            continue
        if p['underlying_price'] >= p['strike']:
            continue  # ITM = will be called away
        
        alerts.append(
            f"CC REFRESH: {p['ticker']} ${p['strike']} {p['expiry']} "
            f"OTM (spot ${p['underlying_price']}) — review next-week roll"
        )
    return alerts


# ============ MAIN RUNNER ============

def run_bot(positions: List[Dict], candidates: List[Dict], 
            today: Optional[datetime] = None) -> List[str]:
    """
    Run all 3 jobs. Return list of alerts.
    ALERTS ONLY. NEVER PLACES ORDERS.
    """
    if today is None:
        today = datetime.now()

    refresh_prices(positions, candidates)

    alerts = []
    alerts += job_1_gtc(positions)
    alerts += job_2_new_csp(candidates)
    alerts += job_3_friday_cc(positions, today)
    return alerts


# ============ EXAMPLE USAGE ============

if __name__ == '__main__':
    # Example data structures
    sample_positions = [
        {
            'ticker': 'CLS', 'type': 'PUT', 'qty': -1,
            'strike': 350, 'expiry': '2026-10-23',
            'cost_basis': 7.49, 'current_price': 1.80,
            'dte': 14, 'account': 'IRA',
            'underlying_price': 363
        },
        {
            'ticker': 'GLW', 'type': 'CALL', 'qty': -2,
            'strike': 165, 'expiry': '2026-10-09',
            'cost_basis': 4.29, 'current_price': 0.03,
            'dte': 0, 'account': 'LLC',
            'underlying_price': 156.85
        }
    ]
    
    sample_candidates = [
        {
            'ticker': 'ALAB', 'strike': 330, 'expiry': '2026-10-30',
            'premium': 11.40, 'dte': 22, 'tier': 'GROWTH',
            'account': 'IRA', 'aor': 57,
            'day_change': -4.5, 'iv': 85,
            'rsi': 58, 'bb': 'MID', 'off_high_pct': 0.27,
            'cap_breach': False, 'breaker_freeze': False,
            'duplicate_or_weekly_breach': False, 'earnings_inside': False,
            'lower_bb_touched': False, 'green_close': False,
            'candle_below_lower_bb': False, 'quality_pullback': False,
            'sma50_reclaim': False, 'two_day_drop': None
        }
    ]
    
    alerts = run_bot(sample_positions, sample_candidates)
    print("=== BOT ALERTS ===")
    for alert in alerts:
        print(f"  • {alert}")
