"""HistoryInputs: what the valuation history reads for one ticker (Milestone 1).

Pure reads over the SQLite schema, like ``inputs.load_inputs``:
- the month-end closes;
- each trailing twelve months' fundamentals, with the day they became known;
- a share count per quarter, on the price bars' split basis.

Every multiple is then taken on totals, with market cap = close x PF(d) x shares. That holds across
splits and spin-offs, where dividing a price by a filed EPS doesn't, since filed counts sit on mixed
split bases. See docs/superpowers/specs/2026-10-21-valuation-history-design.md.
"""

import json
import math
import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from ..dividend_payments import distinct_payments
from ..new_york import new_york_day_of
from ..parsers.calculated_metrics import CalculatedMetrics
from ..scores.fundamentals import debt_tagged, no_debt, unread_debt
from .inputs import (
    DECLARED_SPLIT_TOLERANCE,
    MAX_SPLIT_RATIO,
    SPLIT_JUMP_THRESHOLD,
    _acquirer_reports_from,
    _dividend_onto,
    _drop_spin_off_dividends,
    _implied_count_moves,
    _moved,
    _net_income_held,
    _predecessor_until,
    _split_marks,
    _yahoo_dividend_factors,
    bars_to_price_factor,
    is_share_split,
    price_factor_after,
    split_history,
)

__all__ = ["is_share_split", "price_factor_after"]  # defined in .inputs, which the multiples band reads too

#: A quarter's 10-Q is known this many days after the quarter ends (the deadline is 40 or 45 days).
QUARTER_LAG_DAYS = 45
#: A fiscal year's fourth quarter is known on its 10-K's first filing day, if the vintages have one within
#: Q4_FILING_WINDOW_DAYS of the year end (the stored 10-Ks: median 51 days, 99th percentile 62); else after
#: Q4_LAG_DAYS.
Q4_LAG_DAYS = 75
Q4_FILING_WINDOW_DAYS = 120
#: A quarter BUG-275 put onto its year's 10-K's D&A basis holds a share of an amortization only that 10-K tags.
SPREAD_TAG = "derived:amortization_spread"
#: A trailing year's quarters end within this many days of its end: three quarters back is 273-280 days, the same
#: quarter a year back 364 or more.
TRAILING_QUARTERS_DAYS = 350
#: Fundamentals known for more than this many days at a date are stale there: a quarter or more was missed.
STALE_DAYS = 200
#: A share field must cover this share of the latest RECENT_QUARTERS quarters to be the ticker's: the
#: quarters the 10-year window reads. PRU files weighted counts only from 2016, 57% of all its quarters.
SHARE_FIELD_COVERAGE = 0.6
RECENT_QUARTERS = 40
#: A count from net income / diluted EPS needs EPS of at least this much: EPS is filed to the cent, so a
#: smaller one is up to 5% off or more (PRU's 2009 Q1: $14M over $0.01).
MIN_EPS_FOR_COUNT = 0.10
#: A quarter whose count moves more than SPIKE_MOVE and comes back within SPIKE_RETURN is a glitch.
SPIKE_MOVE = 0.15
SPIKE_RETURN = 0.05
#: Our latest count and Yahoo's (market cap / price) this far apart means another class or units (Q7).
YAHOO_SHARE_GAP = 1.25
#: The stored quarters are the latest restated figures, and later filings restate the quarters before a
#: split for up to three years, so a split's seam can sit up to three years and a filing's lag before it
#: (AAPL's 4:1 of 2020-08-31 shows at 2017-12-30, NFLX's 10:1 of 2025-11-17 at 2023-03-31): a seam matches
#: a declared split dated after its older quarter and no more than this many days after its newer one.
#: Unbounded, an older seam would take a split after the latest quarter (APH's 2026-09-03; BUG-174). Splits of
#: one ratio within that reach tie, and the walk runs newest first, so the latest goes to the newest seam: WRB's
#: 3:2s of 2019, 2022 and 2024 made seams in 2017, 2020 and 2022 (BUG-248).
SEAM_RESTATEMENT_DAYS = 3 * 365 + 120
#: The listing's quarter, the first one ending on or after the first bar and within this many days of it (a
#: 14-week quarter), averages the private company's count with the public one: preferred stock converting,
#: shares sold (UBER's 2019 Q2: 1.11B against 1.70B after). An undeclared seam right after it is the
#: listing's, and the public count applies back to it, as to every bar.
LISTING_QUARTER_DAYS = 98
#: A quarter ending within this many days of a fiscal year's end is its fourth (the 52/53-week years).
YEAR_END_DAYS = 7

SHARE_FIELDS = ("weighted_avg_shares_basic", "shares_outstanding", "weighted_avg_shares_diluted")
NI_OVER_EPS = "net_income/eps_diluted"


@dataclass
class TTMPoint:
    """One trailing twelve months, ending on *period_end*, as known from *known_on*.

    The share count is the quarter's own, on the bars' split basis. The rest are totals, so splits
    don't touch them.
    """

    period_end: str
    known_on: date
    shares: Optional[float]
    revenue: Optional[float] = None
    net_income: Optional[float] = None
    #: Net income less preferred dividends and participating securities' share, where all four quarters have it.
    net_income_to_common: Optional[float] = None
    common_equity: Optional[float] = None
    fcf: Optional[float] = None
    ebitda: Optional[float] = None
    net_debt: Optional[float] = None
    ffo: Optional[float] = None
    #: The quarter lacks the long-term debt its company's 10-Ks report (by the 10-K before it, Q22), or, for a company
    #: whose 10-Ks never report any, tags no debt after a 10-K whose debt is unknown (BUG-375): no net debt, so no
    #: enterprise value.
    debt_missing: bool = False
    #: A trailing year from a reverse merger's accounting acquirer's first year on whose count isn't the other
    #: company's (it moved more than PREDECESSOR_MOVE from the other company's last, or the other company has no
    #: trailing year with a count to compare), so it doesn't meet a price before ``HistoryInputs.other_price_until``
    #: (BUG-406).
    acquirer_count: bool = False

    @property
    def earnings(self) -> Optional[float]:
        """What P/E divides the market cap by: net income to common where the trailing year has it, as Yahoo's
        price / EPS is and P/B is on common equity, else net income (Q16)."""
        return self.net_income_to_common if self.net_income_to_common is not None else self.net_income


@dataclass
class HistoryInputs:
    """Everything the valuation history needs for one ticker; *na_reason* says why it can't run."""

    ticker: str
    sector_class: str = "general"
    #: (day, close) for each month's last bar, on the bars' basis. The last one is the latest bar.
    months: List[Tuple[str, float]] = field(default_factory=list)
    #: Yahoo's price factors that aren't share splits (spin-offs, stock dividends), as (day, ratio).
    price_factors: List[Tuple[str, float]] = field(default_factory=list)
    last_bar: Optional[str] = None
    points: List[TTMPoint] = field(default_factory=list)
    #: Cash dividends as (ex-date, amount), on the bars' basis.
    dividends: List[Tuple[str, float]] = field(default_factory=list)
    share_field: Optional[str] = None
    splits_applied: List[Tuple[str, float]] = field(default_factory=list)
    #: Yahoo's count of every class (market cap / price), on the bars' basis.
    yahoo_shares: Optional[float] = None
    current_price: Optional[float] = None
    priced_on: Optional[str] = None
    #: Puts a bar's close onto the latest snapshot price's basis (``inputs.bars_to_price_factor``).
    bars_to_price: float = 1.0
    collected_on: Optional[date] = None
    #: The filing day of a reverse merger's accounting acquirer's first annual report
    #: (``inputs._acquirer_reports_from``): a bar before it may be the other company's price (BUG-406).
    other_price_until: Optional[str] = None
    na_reason: Optional[str] = None


def _day(value: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def filed_by(collected_on: date) -> date:
    """The last day a report a collection on *collected_on* stored can have been filed: that day, or the Friday
    before a weekend's, since the SEC accepts no filing at weekends (BUG-250)."""
    return collected_on - timedelta(days=max(collected_on.weekday() - 4, 0))


def known_on(period_end: str, fiscal_quarter: Optional[int], first_annual_filed: Optional[str],
             collected_on: Optional[date], spread_filed: Optional[str] = None) -> date:
    """The day a quarter's trailing year became known.

    No quarter stores its filing date, so a lag rule stands in:
    - a fiscal fourth quarter is known on its 10-K's first filing day, if that is within
      Q4_FILING_WINDOW_DAYS of the year end, and otherwise after Q4_LAG_DAYS;
    - any other quarter is known after QUARTER_LAG_DAYS;
    - a trailing year holding a quarter BUG-275 spread onto its year's 10-K's D&A basis is known no earlier than
      *spread_filed*, the filing day of the 10-K that supplies the spread (``_spread_quarters``): the quarter holds a
      share of an amortization only that 10-K tags, so before it the history reads the trailing years known before
      (BUG-390, BUG-395).

    The result is capped at *collected_on* (New York's day): what was stored was known by the day it was
    collected, and by the last weekday on or before it, since the SEC accepts no filing at weekends (``filed_by``).
    So a quarter a Sunday's collection stored is known at Friday's bar, the latest point (BUG-250). A period is
    never known before it ends: a year ending on the collection's weekend isn't known on the Friday before
    (BUG-388).
    """
    end = date.fromisoformat(str(period_end)[:10])
    known = end + timedelta(days=QUARTER_LAG_DAYS)
    if fiscal_quarter == 4:
        known = end + timedelta(days=Q4_LAG_DAYS)
        filed = _day(first_annual_filed)
        if filed is not None and end < filed <= end + timedelta(days=Q4_FILING_WINDOW_DAYS):
            known = filed
    spread = _day(spread_filed)
    if spread is not None:
        known = max(known, spread)
    if collected_on is not None:
        known = max(min(known, filed_by(collected_on)), end)
    return known


def _share_count(row: Mapping[str, Any], name: str) -> Optional[float]:
    if name == NI_OVER_EPS:
        ni, eps = row.get("net_income"), row.get("eps_diluted")
        return abs(ni / eps) if ni is not None and eps and abs(eps) >= MIN_EPS_FOR_COUNT else None
    value = row.get(name)
    return float(value) if value is not None and value > 0 else None


def pick_share_field(rows: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """The ticker's one share field: the first covering at least SHARE_FIELD_COVERAGE of the latest
    RECENT_QUARTERS quarters (*rows* oldest first).

    The order is weighted basic, shares outstanding, weighted diluted, then net income / diluted
    EPS. Diluted counts flip in loss quarters, when anti-dilution leaves them basic (BX, PANW).
    """
    recent = list(rows)[-RECENT_QUARTERS:]
    if not recent:
        return None
    for name in SHARE_FIELDS + (NI_OVER_EPS,):
        have = sum(1 for r in recent if _share_count(r, name) is not None)
        if have / len(recent) >= SHARE_FIELD_COVERAGE - 1e-9:
            return name
    return None


def normalize_share_series(ends: Sequence[str], counts: Sequence[Optional[float]],
                           eps: Sequence[Optional[float]], splits: Sequence[Tuple[str, float]],
                           yahoo_count: Optional[float] = None,
                           revenue: Optional[Sequence[Optional[float]]] = None,
                           listed: Optional[str] = None,
                           net_income: Optional[Sequence[Optional[float]]] = None,
                           trailing_income: Optional[Sequence[Optional[float]]] = None,
                           ) -> Tuple[List[Optional[float]], List[Tuple[str, float]]]:
    """Every quarter's share count on the bars' split basis, today's, as Yahoo's closes are.

    Filings restate only the quarters around a split, so a stored series switches basis at a seam,
    not at the split itself. These are the rules of ``inputs._normalize_splits``, quarter by quarter,
    walking newest to oldest:
    - A count that moves more than SPIKE_MOVE and comes back within SPIKE_RETURN is a glitch, and is
      dropped.
    - A seam within DECLARED_SPLIT_TOLERANCE of a declared split, or run of splits, dated after the
      older quarter (and filed by the newer one), and nearer that run than 1.0, folds the run in.
      Each declared split explains one seam, and of equal runs the latest a stored quarter can reflect: one
      dated after the latest quarter only if no other fits, as its 10-Q may have been filed after it.
    - An undeclared seam of SPLIT_JUMP_THRESHOLD or more folds by its own ratio after the quarter of the
      listing on *listed* (LISTING_QUARTER_DAYS), or on the fiscal years' rule (``inputs._normalize_splits``):
      a split's marks in EPS and *revenue* (SPLIT_EVIDENCE_SHARE), the count EPS implies (the quarter's
      *net_income* over its EPS) moved with it (``inputs._implied_count_moves``), and net income held
      (``inputs._net_income_held``) where a year's net income is read: the trailing year's at the two
      quarters (*trailing_income*), as one quarter's swings too far (DD's 52M then 888M across 2017 Q1, a
      1:3 reverse split) (BUG-264). Otherwise it stays organic, as a merger, an exchange offer, a count
      that swings alone or an issuance while a loss shrinks does. *splits* holds the share splits the
      filings record beside Yahoo's (``inputs.split_history``): DD's 1:3, which Yahoo mixes with the
      Corteva spin-off, folds by its own ratio, the count's drift left in the quarters (BUG-262).
    - A seam beyond MAX_SPLIT_RATIO is a change of units: the older quarters are dropped. (The fiscal years
      fold one a stored split or the count EPS implies explains, Q19; on the real copy every quarterly
      seam beyond it is a glitch or a change of units.)

    A gap then carries the count before it. A split after the latest quarter, which no stored quarter
    reflects, applies only when it brings our latest count nearer *yahoo_count* (on the bars' basis).
    Returns the counts and the splits applied.
    """
    n = len(counts)
    raw: List[Optional[float]] = [c if c is not None and c > 0 else None for c in counts]
    for i in range(1, n - 1):
        a, b, c = raw[i - 1], raw[i], raw[i + 1]
        if a and b and c and abs(b / a - 1.0) > SPIKE_MOVE and abs(c / a - 1.0) <= SPIKE_RETURN:
            raw[i] = None
    out: List[Optional[float]] = [None] * n
    applied: List[Tuple[str, float]] = []
    valid = [i for i in range(n) if raw[i] is not None]
    if not valid:
        return out, applied
    unused = [(str(when)[:10], ratio) for when, ratio in splits if ratio and ratio > 0]
    factor = 1.0
    newest = raw[valid[-1]]
    out[valid[-1]] = newest
    first = 0
    latest_end = str(ends[-1])[:10]
    for k in range(len(valid) - 2, -1, -1):
        i, j = valid[k], valid[k + 1]
        older, newer = raw[i], raw[j]
        assert older is not None and newer is not None
        ratio = newer / older
        if ratio > MAX_SPLIT_RATIO or ratio < 1.0 / MAX_SPLIT_RATIO:
            first = j  # a change of units: nothing older compares
            break
        horizon = (date.fromisoformat(str(ends[j])[:10]) + timedelta(days=SEAM_RESTATEMENT_DAYS)).isoformat()
        reachable = [s for s in unused if s[0] <= horizon]
        run = (_seam_run(ratio, ends[i], [s for s in reachable if s[0] <= latest_end])
               or _seam_run(ratio, ends[i], reachable))
        run_ratio = math.prod(r for _, r in run) if run else 1.0
        if run and abs(math.log(ratio / run_ratio)) < abs(math.log(ratio)):
            unused = [s for s in unused if s not in run]
            factor *= run_ratio
            applied.extend(run)
        elif ratio >= SPLIT_JUMP_THRESHOLD or ratio <= 1.0 / SPLIT_JUMP_THRESHOLD:
            listing = (i == 0 and listed is not None and (date.fromisoformat(str(ends[0])[:10])
                       - timedelta(days=LISTING_QUARTER_DAYS)).isoformat() < listed[:10])
            if listing or (_split_marks(ratio, eps[i], eps[j], revenue[i] if revenue else None,
                                        revenue[j] if revenue else None)
                           and _implied_count_moves(ratio, net_income[i] if net_income else None,
                                                    net_income[j] if net_income else None, eps[i], eps[j])
                           and _net_income_held(ratio, trailing_income[i] if trailing_income else None,
                                                trailing_income[j] if trailing_income else None)):
                factor *= ratio
        out[i] = older * factor
    carried: Optional[float] = None
    for i in range(first, n):
        if out[i] is None:
            out[i] = carried
        else:
            carried = out[i]
    later = [s for s in unused if s[0] > latest_end]
    latest = next((c for c in reversed(out) if c), None)
    if later and latest and yahoo_count:
        moved = math.prod(r for _, r in later)
        if abs(math.log(latest * moved / yahoo_count)) < abs(math.log(latest / yahoo_count)):
            out = [c * moved if c is not None else None for c in out]
            applied.extend(later)
    return out, sorted(applied)


def _seam_run(observed: float, after: str, splits: Sequence[Tuple[str, float]]) -> List[Tuple[str, float]]:
    """The run of consecutive declared splits dated after *after* whose ratio is nearest the seam's, within
    DECLARED_SPLIT_TOLERANCE, the latest winning a tie: the walk meets the newest seam first, and a split's seam
    is older than any later split's, so equal splits take their seams in order (``inputs._declared_run``, BUG-248).
    """
    later = sorted((when, ratio) for when, ratio in splits if ratio and ratio > 0 and when > after[:10])
    best: List[Tuple[str, float]] = []
    best_gap = math.log(DECLARED_SPLIT_TOLERANCE)
    for start in range(len(later)):
        run = 1.0
        for end in range(start, len(later)):
            run *= later[end][1]
            gap = abs(math.log(observed / run))
            if gap <= best_gap:
                best, best_gap = later[start:end + 1], gap
    return best


def _rows(conn: sqlite3.Connection, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
    cur = conn.execute(sql, tuple(params))
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def _optional_rows(conn: sqlite3.Connection, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
    """Rows from a table a database from before it was kept lacks (vintages, collection runs)."""
    try:
        return _rows(conn, sql, params)
    except sqlite3.OperationalError:
        return []


def _columns(conn: sqlite3.Connection, table: str) -> set:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _near_year_end(end: str, year_ends: Sequence[date]) -> bool:
    day = _day(end)
    return day is not None and any(abs((day - y).days) <= YEAR_END_DAYS for y in year_ends)


def _debt_before(debt_by_year_end: Sequence[Tuple[str, bool]], end: str) -> bool:
    """Whether the latest 10-K ending on or before *end* (the first, for a quarter before any) has debt a quarter
    can lack: (year end, has it) in year-end order."""
    before = [debt for year_end, debt in debt_by_year_end if year_end <= end]
    return before[-1] if before else bool(debt_by_year_end) and debt_by_year_end[0][1]


def _supplied(filings: Any) -> Optional[str]:
    """The filing day of the 10-K that supplies a spread quarter's D&A, as its ``source_filings`` JSON names it
    (BUG-395), else None."""
    try:
        filing = json.loads(filings).get("depreciation_amortization") if filings else None
    except (ValueError, AttributeError):
        return None
    day = _day(filing.get("filed")) if isinstance(filing, dict) else None
    return day.isoformat() if day else None


def _spread_quarters(conn: sqlite3.Connection, ticker: str,
                     year_filed: Sequence[Tuple[str, str]]) -> List[Tuple[str, Optional[str]]]:
    """Each stored quarter whose D&A BUG-275 spread onto its year's 10-K's basis (its ``source_tags``), with the
    filing day of the 10-K that supplies the spread: the one its ``source_filings`` names, the first of the year's
    10-Ks to give the year every D&A figure the spread read (the parser's ``_da_bases``), so a year whose amortization
    or line a later 10-K first tags waits for that one (AVGO's FY2024: its 10-K of 2025-12-18, not its first of
    2024-12-20; BUG-395). A quarter stored before that column names none: its year's first 10-K, the first year in
    *year_filed* (year end, first filing day; in year-end order) ending on or after the quarter and within
    TRAILING_QUARTERS_DAYS of it, else None (BUG-390), until the next collection. Empty in a database from before the
    ``source_tags`` column, whose quarters are read as before."""
    columns = _columns(conn, "financials_quarterly")
    if "source_tags" not in columns:
        return []
    filings = "source_filings" if "source_filings" in columns else "NULL AS source_filings"
    out: List[Tuple[str, Optional[str]]] = []
    for r in _rows(conn, f"SELECT period_end, source_tags, {filings} FROM financials_quarterly WHERE ticker = ? "
                   "AND source_tags LIKE ? ORDER BY period_end", (ticker, f"%{SPREAD_TAG}%")):
        try:
            tags = json.loads(r["source_tags"])
        except ValueError:
            continue
        if not isinstance(tags, dict) or tags.get("depreciation_amortization") != SPREAD_TAG:
            continue
        end = str(r["period_end"])[:10]
        supplied = _supplied(r["source_filings"])
        if supplied is None:
            until = (date.fromisoformat(end) + timedelta(days=TRAILING_QUARTERS_DAYS)).isoformat()
            supplied = next((filed for year_end, filed in year_filed if end <= year_end <= until), None)
        out.append((end, supplied))
    return out


def load_history_inputs(conn: sqlite3.Connection, ticker: str) -> HistoryInputs:
    """Read the history's inputs for *ticker*. Its ``na_reason`` is set when the history can't run."""
    x = HistoryInputs(ticker=ticker)
    company = _rows(conn, "SELECT sector_class FROM companies WHERE ticker = ?", (ticker,))
    if not company:
        x.na_reason = "no company record"
        return x
    x.sector_class = company[0]["sector_class"] or "general"
    ttm = _rows(conn, "SELECT * FROM financials_ttm WHERE ticker = ? AND period_end IS NOT NULL "
                "ORDER BY period_end", (ticker,))
    if not ttm:
        x.na_reason = "no trailing-twelve-month financials"
        return x
    # Yahoo's split history with the share splits the filings record put in, as the fiscal years read it (BUG-262).
    splits = [(when, float(ratio)) for when, ratio in split_history(conn, ticker) if ratio and ratio > 0]
    x.price_factors = [(when, ratio) for when, ratio in splits if not is_share_split(ratio)]

    # Each month's last bar. A bar from yfinance's default history is dividend-adjusted (BUG-075): one
    # flagged so, or any bar of a database from before the flag, goes back to the market close, as
    # load_inputs does for the fiscal year ends.
    flagged = "dividend_adjusted" in _columns(conn, "price_bars")
    month_ends: Dict[str, Dict[str, Any]] = {}
    first_bar: Optional[str] = None
    for bar in _rows(conn, "SELECT date, close" + (", dividend_adjusted" if flagged else "") + " FROM price_bars "
                     "WHERE ticker = ? AND close IS NOT NULL ORDER BY date", (ticker,)):
        month_ends[str(bar["date"])[:7]] = bar
        first_bar = first_bar or str(bar["date"])[:10]
    if not month_ends or first_bar is None:
        x.na_reason = "no price history"
        return x
    # A quarter that ended before the first bar is from before the listing: its share count is the pre-IPO
    # base (UBER's 454M in 2019 Q1 against 1.7B after), and no price met it.
    ttm = [row for row in ttm if str(row["period_end"])[:10] >= first_bar]
    if not ttm:
        x.na_reason = "no trailing-twelve-month financials since the listing"
        return x
    factors: Optional[List[Tuple[str, float]]] = None
    for month in sorted(month_ends):
        bar = month_ends[month]
        day, close = str(bar["date"])[:10], float(bar["close"])
        if not flagged or bar.get("dividend_adjusted"):
            if factors is None:
                factors = _yahoo_dividend_factors(conn, ticker, flagged, splits)
            close /= math.prod(f for ex, f in factors if ex > day)
        x.months.append((day, close))
    x.last_bar = x.months[-1][0]

    # The latest snapshot with a price: a later run whose quote failed leaves a row without price, market cap
    # or count, and reading it would switch off the share guard and the later-split confirmation (BUG-176).
    snaps = _rows(conn, "SELECT * FROM market_snapshots WHERE ticker = ? AND current_price IS NOT NULL "
                  "ORDER BY collected_at DESC LIMIT 1", (ticker,))
    snap = snaps[0] if snaps else {}
    x.current_price = snap.get("current_price")
    # The price's day is New York's, on which the splits are dated (BUG-079).
    x.priced_on = (new_york_day_of(snap["collected_at"])
                   if snap.get("current_price") is not None and snap.get("collected_at") else None)
    x.bars_to_price = bars_to_price_factor(splits, x.priced_on, x.last_bar)
    # Yahoo's count moves onto the bars' basis by the share splits between them alone: a spin-off's factor moves the
    # price, not the count (BUG-178).
    to_bars_count = bars_to_price_factor([s for s in splits if is_share_split(s[1])], x.priced_on, x.last_bar)
    if snap.get("market_cap") and snap.get("current_price"):
        x.yahoo_shares = snap["market_cap"] / snap["current_price"] * to_bars_count
    elif snap.get("shares_outstanding"):
        x.yahoo_shares = snap["shares_outstanding"] * to_bars_count
    runs = _optional_rows(conn, "SELECT max(collected_at) AS c FROM collection_runs WHERE ticker = ?", (ticker,))
    x.collected_on = _day(new_york_day_of((runs[0]["c"] if runs else None) or snap.get("collected_at")) or x.last_bar)

    served_column = "served_on" in _columns(conn, "dividend_events")
    payments = distinct_payments(  # a payment Yahoo served twice, once (BUG-154)
        _rows(conn, "SELECT date, amount, " + ("served_on" if served_column else "NULL AS served_on")
              + " FROM dividend_events WHERE ticker = ? AND amount > 0 ORDER BY date", (ticker,)),
        lambda p: p["date"], lambda p: p["amount"])
    served_on = {str(p["date"])[:10]: p["served_on"] for p in payments}
    cash = _drop_spin_off_dividends([(str(p["date"])[:10], float(p["amount"])) for p in payments], splits)
    x.dividends = [(day, amount * _dividend_onto(splits, x.last_bar, served_on.get(day))) for day, amount in cash]

    quarters = _rows(conn, "SELECT * FROM financials_quarterly WHERE ticker = ? AND period_end >= ? "
                     "ORDER BY period_end", (ticker, first_bar))
    x.share_field = pick_share_field(quarters)
    if x.share_field is None:
        x.na_reason = "no share counts in the quarterly financials"
        return x
    ends = [str(q["period_end"])[:10] for q in quarters]
    share_splits = [(when, ratio) for when, ratio in splits if is_share_split(ratio) and when <= x.last_bar]
    trailing = {str(row["period_end"])[:10]: row.get("net_income") for row in ttm}
    counts, x.splits_applied = normalize_share_series(
        ends, [_share_count(q, x.share_field) for q in quarters], [q.get("eps_diluted") for q in quarters],
        share_splits, x.yahoo_shares, revenue=[q.get("revenue") for q in quarters], listed=first_bar,
        net_income=[q.get("net_income") for q in quarters], trailing_income=[trailing.get(end) for end in ends])
    shares_at = dict(zip(ends, counts))

    first_filed: Dict[int, str] = {}
    year_filed: List[Tuple[str, str]] = []  # (year end, its first 10-K's filing day), as the first 10-K dates it
    for r in _optional_rows(
            conn, "SELECT fiscal_year, period_end, MIN(filed_date) AS filed FROM financials_annual_vintages "
            "WHERE ticker = ? AND filed_date IS NOT NULL AND (form LIKE '10-K%' OR form LIKE '20-F%' OR "
            "form LIKE '40-F%') GROUP BY fiscal_year", (ticker,)):
        if r["fiscal_year"] is not None:
            first_filed[int(r["fiscal_year"])] = str(r["filed"])[:10]
            if r["period_end"]:
                year_filed.append((str(r["period_end"])[:10], str(r["filed"])[:10]))
    spread = _spread_quarters(conn, ticker, sorted(year_filed))
    annual = _rows(conn, "SELECT a.fiscal_year, a.period_end, a.long_term_debt, a.short_term_debt, "
                   "a.commercial_paper, a.interest_expense, a.revenue, a.debt_issued, a.debt_repaid, m.total_debt "
                   "FROM financials_annual a LEFT JOIN metrics_annual m "
                   "ON m.ticker = a.ticker AND m.fiscal_year = a.fiscal_year WHERE a.ticker = ? "
                   "AND a.period_end IS NOT NULL ORDER BY a.period_end", (ticker,))
    year_ends = [d for d in (_day(r["period_end"]) for r in annual) if d is not None]
    # A company whose 10-Ks report long-term debt but whose 10-Q lacks it (TMUS's $81B in 2026's Q1 and Q2)
    # would read a net debt short by all of it: unknown, then, rather than wrong. Unless the latest 10-K at or
    # before it (the first, for a quarter before any) reads as without debt, as the scores read a year (no debt
    # tagged, no interest and no long-term debt issued that proves a debt, outside banks and insurers; ``no_debt``):
    # the company had none to tag then (AXON's FY2016-21, before its notes of December 2022; Q22, BUG-293). A 10-K
    # with some debt tagged but no long-term debt may hold debt the mapping doesn't read (BUG-294), so its quarters
    # stay unknown. A company whose 10-Ks never report long-term debt follows the scores' read of the 10-K: a quarter
    # with no debt tagged after one whose debt is unknown (``unread_debt``: interest or issuance proving a debt no
    # tag holds) is unknown too (BUG-375: AES, PCAR, whose debt is tagged only with dimensions).
    files_long_term_debt = any((r["long_term_debt"] or 0) > 0 for r in annual)
    long_term_debt_by_year = {r["fiscal_year"]: r["long_term_debt"] for r in annual}
    debt_by_year_end = [(str(r["period_end"])[:10],
                         not no_debt(r, x.sector_class, long_term_debt_by_year.get((r["fiscal_year"] or 0) - 1)))
                        for r in annual]
    # (Such a company has no long-term debt the year before any 10-K to prove its interest.)
    unread_by_year_end = [(str(r["period_end"])[:10], unread_debt(r, x.sector_class) is not None) for r in annual]
    by_end = {str(q["period_end"])[:10]: q for q in quarters}
    calc = CalculatedMetrics()
    point_years: List[Optional[int]] = []
    for row in ttm:
        end = str(row["period_end"])[:10]
        # A trailing year ending after the last day the collection's reports can have been filed was never filed by it
        # (CCI's stray 2026-12-31 row, empty but for its treasury stock; a year ending on the collection's weekend,
        # BUG-388): known on no day.
        if x.collected_on is not None and end > filed_by(x.collected_on).isoformat():
            continue
        # A trailing year holding a quarter spread onto its year's 10-K's D&A basis is known from the filing day of the
        # 10-K that supplies the spread, and on no day where nothing dates such a 10-K (BUG-390, BUG-395).
        since = (date.fromisoformat(end) - timedelta(days=TRAILING_QUARTERS_DAYS)).isoformat()
        held = [filed for q_end, filed in spread if since < q_end <= end]
        if None in held:
            continue
        quarter = by_end.get(end, {})
        fiscal_quarter = quarter.get("fiscal_quarter")
        if fiscal_quarter is None and _near_year_end(end, year_ends):
            fiscal_quarter = 4
        fiscal_year = row.get("fiscal_year") or quarter.get("fiscal_year")
        metrics = calc.calculate_all(row, sector=x.sector_class)
        equity = row.get("total_equity")
        if files_long_term_debt:
            debt_missing = row.get("long_term_debt") is None and _debt_before(debt_by_year_end, end)
        else:
            debt_missing = not debt_tagged(row) and _debt_before(unread_by_year_end, end)
        x.points.append(TTMPoint(
            period_end=end,
            known_on=known_on(end, fiscal_quarter,
                              first_filed.get(int(fiscal_year)) if fiscal_year is not None else None,
                              x.collected_on, max(filed for filed in held if filed) if held else None),
            shares=shares_at.get(end),
            revenue=row.get("revenue"),
            net_income=row.get("net_income"),
            # None in a database from before the column (``SELECT *``): P/E then takes net income.
            net_income_to_common=row.get("net_income_to_common"),
            common_equity=equity - (row.get("preferred_equity") or 0.0) if equity is not None else None,
            # Operating cash flow alone isn't free cash flow: without capex there is none.
            fcf=metrics.get("free_cash_flow") if row.get("capex") is not None else None,
            ebitda=metrics.get("ebitda"),
            net_debt=None if debt_missing else metrics.get("net_debt"),
            ffo=metrics.get("ffo"),
            debt_missing=debt_missing,
        ))
        point_years.append(int(fiscal_year) if fiscal_year is not None else None)

    # A reverse merger (``inputs._predecessor_until``, BUG-263): from the accounting acquirer's first year on the stored
    # quarters may be its figures, while the bars stay the other company's price until the merger closed, on a day
    # nothing stored gives, but before the acquirer's first annual report. A trailing year from that first year on
    # whose count moved more than PREDECESSOR_MOVE from the other company's last is the acquirer's, and every one is
    # when the other company has no trailing year with a count (BUG-406).
    views = [(v["fiscal_year"], v["filed_date"], v["weighted_avg_shares_diluted"], v["eps_diluted"], v["net_income"],
              v["revenue"]) for v in _optional_rows(
        conn, "SELECT fiscal_year, filed_date, weighted_avg_shares_diluted, eps_diluted, net_income, revenue "
        "FROM financials_annual_vintages WHERE ticker = ?", (ticker,))]
    acquirer_from = _predecessor_until(views)
    if acquirer_from is not None:
        x.other_price_until = _acquirer_reports_from(views, acquirer_from)
        theirs = [p.shares for p, fy in zip(x.points, point_years)
                  if fy is not None and fy < acquirer_from and p.shares]
        for p, fy in zip(x.points, point_years):
            if p.shares and (fy is None or fy >= acquirer_from):
                p.acquirer_count = not theirs or _moved(p.shares / theirs[-1])

    latest = next((c for c in reversed(counts) if c), None)
    if not x.yahoo_shares:
        x.na_reason = "no quote with a price to check the share count against"
    elif latest:
        gap = max(latest, x.yahoo_shares) / min(latest, x.yahoo_shares)
        if gap > YAHOO_SHARE_GAP:
            x.na_reason = (f"our share count ({latest / 1e6:,.0f}M) and Yahoo's ({x.yahoo_shares / 1e6:,.0f}M) "
                           f"differ {gap:.2f}x: another share class or units")
    return x
