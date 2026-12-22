"""Delisted companies (BUG-437): a company whose latest price bar is more than DELISTED_DAYS days before the market's
latest day here is marked delisted. It is left out of the valuations (every model N/A, so no medians, verdicts or
upside; no historical value or range against its last price; no other indicator) and of the ranks (the universe's,
the sector's, the industry's and the Magic Formula's), and its N/A reasons say why. Its stored data stays: filings,
bars, snapshots, the valuation history's months and the quality scores themselves.

The market's latest day is the lower median of the companies' latest price-bar days, not the clock and not the newest
bar: an old copy of the database, a holiday or a quiet month marks nobody, and neither does a run that collects a few
companies after a long gap (against the newest bar, every company it didn't collect would be marked). At least half
the companies have a bar on or after it. A company without price bars has no latest day: it is never marked and
counts for nothing in the median, as before this rule. The benchmark's bars (^GSPC) aren't a company's.
"""

import sqlite3
import statistics
from datetime import date
from typing import Dict

#: A company whose latest price bar is more than this many days before the market's latest day is delisted.
DELISTED_DAYS = 30


def latest_bars(conn: sqlite3.Connection) -> Dict[str, str]:
    """Each company's latest price-bar day (YYYY-MM-DD), for the companies with bars; {} without the tables."""
    try:
        rows = conn.execute("SELECT c.ticker, (SELECT MAX(p.date) FROM price_bars p WHERE p.ticker = c.ticker) "
                            "FROM companies c").fetchall()
    except sqlite3.OperationalError:  # a database without companies or price bars
        return {}
    return {str(ticker): str(day)[:10] for ticker, day in rows if day}


def delisted_reasons(conn: sqlite3.Connection) -> Dict[str, str]:
    """The delisted companies, each with its N/A reason."""
    latest = latest_bars(conn)
    if not latest:
        return {}
    market = date.fromisoformat(statistics.median_low(sorted(latest.values())))
    return {ticker: (f"delisted: no price since {day}, more than {DELISTED_DAYS} days before {market.isoformat()}, "
                     "the median company's latest price day")
            for ticker, day in sorted(latest.items()) if (market - date.fromisoformat(day)).days > DELISTED_DAYS}
