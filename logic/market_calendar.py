"""Market-holiday aware option expiry.

Weekly options nominally expire on Friday, but when that Friday is a US equity-market
holiday the expiry rolls back to the prior open trading day (normally the Thursday) —
e.g. Christmas Fri 12/25 → Thu 12/24, New Year Fri 1/1 → Thu 12/31.

Mirror of the Swift `marketExpiry(_:calendar:)` in the iPhone app (CSVGrid.swift).
"""
from __future__ import annotations

from datetime import date, timedelta


def _observed(d: date) -> date:
    """Holiday observed day: Saturday → Friday before, Sunday → Monday after."""
    wd = d.weekday()            # Mon=0 … Sat=5, Sun=6
    if wd == 5:
        return d - timedelta(days=1)
    if wd == 6:
        return d + timedelta(days=1)
    return d


def _easter(year: int) -> date:
    """Easter Sunday via the Anonymous Gregorian computus."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _us_market_holidays(year: int) -> set[date]:
    """US equity-market full-day closures that can land on a Friday (or the Thursday before)."""
    hols = {
        _observed(date(year, 1, 1)),        # New Year's Day
        _observed(date(year, 6, 19)),       # Juneteenth
        _observed(date(year, 7, 4)),        # Independence Day
        _observed(date(year, 12, 25)),      # Christmas
        _easter(year) - timedelta(days=2),  # Good Friday
    }
    # Thanksgiving = 4th Thursday of November (a Thursday closure)
    nov1 = date(year, 11, 1)
    first_thu = 1 + ((3 - nov1.weekday()) % 7)   # Thu == weekday 3
    hols.add(date(year, 11, first_thu + 21))
    return hols


def market_expiry(friday: date) -> date:
    """Roll a nominal weekly-expiry Friday back off US market holidays.

    Spans the prior year too so a January-holiday rollback into December works.
    """
    hols = _us_market_holidays(friday.year) | _us_market_holidays(friday.year - 1)
    d = friday
    guard = 0
    while d in hols and guard < 7:
        d -= timedelta(days=1)
        guard += 1
    return d
