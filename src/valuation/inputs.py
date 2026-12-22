"""ValuationInputs: the per-ticker input bundle for the valuation models.

Pure-read composition over the existing SQLite schema. ``load_inputs`` gathers
everything a model needs — annual fundamentals joined with calculated metrics,
the latest market snapshot (beta / risk-free / shares), the full dividend
history, and each fiscal year's on-or-before
period-end closing price — so the models themselves never touch the database.
"""

import math
import sqlite3
import statistics
from dataclasses import dataclass, field
from datetime import date, timedelta
from fractions import Fraction
from typing import Dict, List, Optional, Sequence, Tuple

from ..dividend_payments import distinct_payments
from ..new_york import new_york_day_of
from ..validation.integrity import dividend_gaps

_MAX_FY_HISTORY = 10

#: The dividend completeness check reads a company's latest this many fiscal years, as a collection scores them
#: (``StockDataFetcher._assess``).
DIVIDEND_CHECK_YEARS = 5

#: A year-over-year rise in the share count of at least this factor is read as a
#: stock split, not as ordinary issuance. A declared split dated between the two
#: years' filings needs no threshold (``_normalize_splits``, BUG-245).
SPLIT_JUMP_THRESHOLD = 1.5

#: The largest ratio a seam folds by on the share counts alone. A seam beyond it is
#: read as a unit/scale error in the source data (some fiscal years are filed in
#: thousands, others in units) unless a stored split or the count EPS implies
#: explains it (``_normalize_splits``, Q19): EXE's 1:200 reverse split of 2020 is
#: a corporate action beyond it.
MAX_SPLIT_RATIO = 50.0

#: A declared ratio from ``split_events`` replaces a detected share-count jump
#: when it is within this factor of it. The jump also carries a year of buybacks
#: or issuance (AAPL's 2020 4:1 shows up as 20.0B / 5.252B = 3.81), so the
#: declared ratio is the exact one; a jump nowhere near any declared ratio keeps
#: the detected value (the only evidence there is). A split dated between the
#: two years' filings needs only to be nearer the jump than 1.0 (BUG-245).
DECLARED_SPLIT_TOLERANCE = 1.25

#: An undeclared seam folds by its own ratio only on a split's marks: EPS of the same sign on both sides moved
#: against the count by at least this share of the seam's ratio (in log terms), and revenue didn't move with the
#: count by as much. A stock-paid merger brings its revenue and earnings with it (DUK's Progress Energy: 1.567x
#: the shares, revenue 1.88x, EPS 0.99 to 0.86; LIN's Linde AG: 1.88x and revenue 1.89x, though EPS fell), and
#: an exchange offer's EPS changes sign (Citigroup's 2009, 2.242x): they stay organic (BUG-175, BUG-185). A fiscal
#: year's net income, which a split leaves alone, must also have kept its sign and moved by less than this share of
#: the seam's ratio: a shrinking loss or another company's earnings move EPS against the count too (BUG-247).
SPLIT_EVIDENCE_SHARE = 0.5

#: A fiscal year's share count that a later filing restates by a share split's ratio, within this factor, while the
#: year's EPS moves against it and its net income holds, is the filings' own record of the split (``split_history``,
#: BUG-262): weighted counts are restated exactly (DD's FY2017, 1,598.1M then 532.7M across its 1:3 of 2019).
RESTATED_SPLIT_TOLERANCE = 1.01

#: A split the filings record and Yahoo's history lacks is one no declared share split, or run of them, dated after
#: the earlier filing and up to this many days after the later one explains within DECLARED_SPLIT_TOLERANCE: Yahoo
#: dates a split by its ex-date, which can follow the first filing restated for it by days.
RESTATED_SPLIT_SLACK_DAYS = 92

#: A later 10-K's view of a fiscal year with its share count and revenue each moved by more than this factor, either
#: way, from the view before it, and its net income not held as a split holds it, is another company's year: a reverse
#: merger restates the years its accounting acquirer reports to that company's figures (KDP's FY2017: Dr Pepper
#: Snapple's 182.8M shares, $1,076M and $6,690M, then Keurig's 790.5M, $378M and $4,269M). On the stored vintages only
#: reverse mergers do (ECHO, JCI, KDP, TMUS: count and revenue each 1.45x or more); a restatement for discontinued
#: operations holds the count, a split net income (``_predecessor_until``, BUG-263).
PREDECESSOR_MOVE = 1.25

#: A fiscal year ending less than this many days after the listing (the first price bar) is the listing's year
#: or one before it: its weighted count leaves out the preferred stock that converted at the listing (PLTR's
#: 577M in FY2019 against 1.92B after), so a seam from it into the public count folds, whatever EPS did (BUG-185).
LISTING_YEAR_DAYS = 366

#: A "dividend" at least this many times the payments around it, on a day the
#: split history records a spin-off price factor, is the spun-off shares' value.
SPIN_OFF_DIVIDEND_MULTIPLE = 5.0

#: Market cap / price more than this factor above the snapshot share count means
#: the count misses a share class (or units) that the market cap includes, and
#: every class and unit counts (Q7, decided: APP 10%, META 15%, SPG's units 17%,
#: BX 65%). Within it the two figures are Yahoo's rounding.
SHARE_CLASS_GAP = 1.02

#: A share count under this share of the latest FY's diluted shares (on today's
#: basis) is incomplete: buybacks don't shrink a company by a quarter in a year.
MIN_SHARE_COUNT_RATIO = 0.75


def _declared_run(observed: float, period_end: Optional[str],
                  splits: Sequence[Tuple[str, float]]) -> List[Tuple[str, float]]:
    """The declared split, or run of consecutive splits, dated after
    *period_end* whose ratio is closest to the *observed* seam ratio, if within
    DECLARED_SPLIT_TOLERANCE of it; otherwise none. A run covers a seam that
    spans two splits (e.g. restated for both NVDA's 4:1 and 10:1)."""
    later = [(when, ratio) for when, ratio in splits
             if ratio and ratio > 0 and (period_end is None or str(when)[:10] > str(period_end)[:10])]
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


@dataclass
class FYRecord:
    """One fiscal year of fundamentals relevant to valuation.

    Per-share figures (``eps_diluted``, ``ffo_per_share``) and ``shares`` are
    normalized onto TODAY's share basis by ``load_inputs`` (the latest year's,
    moved by any split after its filing) —
    the same convention Yahoo's adjusted price bars use — so that multi-year
    per-share series and price/EPS multiples are comparable across a split.
    ``split_factor`` records the factor that was applied to this year (1.0 =
    as reported). ``private_count`` marks a year that ended before the listing
    and that only a listing's jump put on the public count: the converted
    preferred that jump stands for can't be told from a merger around the
    listing (BUG-188). ``predecessor`` marks a year before the first one a
    reverse merger restated to its accounting acquirer's figures: the year is
    the other company's, its shares and EPS too (KDP's FY2016, Dr Pepper
    Snapple's, before Keurig's FY2017; ``_predecessor_until``, BUG-263).

    ``depreciation_amortization`` and ``capex`` are absolute dollar figures, not
    per-share, so they are never split-adjusted.

    ``dividends_per_share`` is SEC's dividends per share for the fiscal year (the
    10-K's declared series, else its cash-paid one) on the basis of Yahoo's dividends:
    today's split basis like the EPS (divided by ``split_factor``, after any split
    between its own filing and the EPS's), then divided by the spin-off and
    stock-dividend factors after the year, as Yahoo divides its payments
    (``load_inputs``).
    """

    fiscal_year: int
    period_end: Optional[str]
    net_income: Optional[float]
    total_equity: Optional[float]
    eps_diluted: Optional[float]
    shares: Optional[float]
    fcf: Optional[float]
    ffo_per_share: Optional[float]
    depreciation_amortization: Optional[float] = None
    capex: Optional[float] = None
    split_factor: float = 1.0
    private_count: bool = False
    dividends_per_share: Optional[float] = None
    predecessor: bool = False

    def eps(self) -> Optional[float]:
        """Diluted EPS as reported, else net income / shares."""
        if self.eps_diluted is not None:
            return self.eps_diluted
        if self.net_income is not None and self.shares:
            return self.net_income / self.shares
        return None

    def bvps(self) -> Optional[float]:
        """Book value (total equity) per share."""
        if self.total_equity is not None and self.shares:
            return self.total_equity / self.shares
        return None


@dataclass
class ValuationInputs:
    """Everything the model suite needs for one ticker."""

    ticker: str
    sector_class: str = "general"
    fy_records: List[FYRecord] = field(default_factory=list)
    shares_outstanding: Optional[float] = None
    #: Where ``shares_outstanding`` came from (see ``_total_shares``).
    shares_source: str = "market_snapshot"
    #: Ordinary shares per ADS when a foreign issuer's per-share figures were
    #: moved to the ADS basis Yahoo prices it on (see ``_ads_ratio``); 1.0 otherwise.
    ads_ratio: float = 1.0
    #: Why a foreign issuer's ADS ratio couldn't be read, if it couldn't: the models
    #: on filed per-share figures or counts are then N/A with this reason.
    ads_unreadable: Optional[str] = None
    beta: Optional[float] = None
    risk_free_rate: Optional[float] = None
    #: The day the rate is for, and where it came from ("fred", "treasury_gov" or
    #: "estimate"); None for snapshots written before they were recorded.
    risk_free_rate_date: Optional[str] = None
    risk_free_rate_source: Optional[str] = None
    #: Not loaded or read since Q2 (Yahoo's earningsGrowth is one quarter's change, no forecast); kept so callers
    #: that still pass it keep working.
    analyst_growth: Optional[float] = None
    dividends: List[Tuple[str, float]] = field(default_factory=list)
    fy_end_prices: Dict[int, float] = field(default_factory=dict)
    as_of: Optional[date] = None
    #: True when a unit/scale discontinuity in the source share counts (a seam
    #: beyond MAX_SPLIT_RATIO nothing explains) forced the older fiscal years to
    #: be dropped (see ``_normalize_splits``).
    history_truncated: bool = False
    #: Each fiscal year the dividend completeness check (BUG-012, ``dividend_gaps``) flags as missing Yahoo payments,
    #: over the stored payments and the latest DIVIDEND_CHECK_YEARS fiscal years, as ``(fiscal_year, gap_from,
    #: gap_to)``: the payments either side of the gap in Yahoo's schedule (Q4: DDM is N/A where it reads them).
    dividend_gaps: List[Tuple[int, str, str]] = field(default_factory=list)


def _split_marks(ratio: float, eps_older: Optional[float], eps_newer: Optional[float],
                 revenue_older: Optional[float], revenue_newer: Optional[float]) -> bool:
    """Whether an undeclared seam of *ratio* bears a split's marks (SPLIT_EVIDENCE_SHARE).

    A split multiplies the share count and divides as-reported EPS by the same factor, so EPS of one sign must
    move against the count, by magnitude: a loss-making company's per-share loss grows across a reverse split
    (GE: -2.62 to -4.99 over its 1:8). A seam whose EPS changes sign, or is missing or zero, carries no such mark.
    Revenue, where both periods have it, must not move with the count by as much: a split leaves it alone, a
    stock-paid merger brings its own. Both figures are as reported, and the test only judges seams no declared
    split explains: earnings can outgrow a split's ratio in its year (NOW 2023)."""
    if not eps_older or not eps_newer or (eps_older > 0) != (eps_newer > 0):
        return False
    direction = 1.0 if ratio > 1.0 else -1.0
    enough = SPLIT_EVIDENCE_SHARE * abs(math.log(ratio))
    if -direction * math.log(eps_newer / eps_older) < enough:
        return False
    if revenue_older and revenue_newer and revenue_older > 0 and revenue_newer > 0:
        return direction * math.log(revenue_newer / revenue_older) < enough
    return True


def _implied_count_moves(ratio: float, income_older: Optional[float], income_newer: Optional[float],
                         eps_older: Optional[float], eps_newer: Optional[float]) -> bool:
    """Whether the count a period's EPS divides by (net income / diluted EPS) moved with a seam of *ratio*, within
    DECLARED_SPLIT_TOLERANCE. A split restates the count and EPS together; BX's diluted count takes the Holdings
    units in and out (1,195M, 666M, 1,207M) while its EPS keeps dividing by about 670M (BUG-185). Unknown when a
    figure is missing, and then it doesn't decide. The fiscal years and the quarters (``history_inputs``) alike."""
    if not (income_older and income_newer and eps_older and eps_newer):
        return True
    implied = (income_newer / eps_newer) / (income_older / eps_older)
    return implied > 0 and abs(math.log(implied / ratio)) <= math.log(DECLARED_SPLIT_TOLERANCE)


def _implied_count_explains(ratio: float, income_older: Optional[float], income_newer: Optional[float],
                            eps_older: Optional[float], eps_newer: Optional[float]) -> bool:
    """Whether the count each year's EPS divides by (net income to common, else net income, over diluted EPS) moved
    with a seam of *ratio* beyond MAX_SPLIT_RATIO, within DECLARED_SPLIT_TOLERANCE: a split restates the count and
    EPS together, while a count filed in thousands one year and in units the next leaves EPS alone. Every figure must
    be known, nonzero and imply a count above zero: unknown doesn't explain such a seam (Q19). Net income before
    preferred dividends implies another count: EXE's FY2017-18, 721M then 7.72M shares, a 1:93 move, where its
    figures to common imply 901M then 4.55M, the 1:200 its diluted counts show."""
    if not (income_older and income_newer and eps_older and eps_newer):
        return False
    implied = (income_newer / eps_newer) / (income_older / eps_older)
    return implied > 0 and abs(math.log(implied / ratio)) <= math.log(DECLARED_SPLIT_TOLERANCE)


def _net_income_held(ratio: float, ni_older: Optional[float], ni_newer: Optional[float]) -> bool:
    """Whether net income, which a split leaves alone, held across a seam of *ratio*: it kept its sign and moved by
    less than SPLIT_EVIDENCE_SHARE of the seam's ratio, in log terms. EPS moves against the count when earnings move
    too: PCG's July 2020 Chapter 11 exit issuance took its count 2.38x while its loss shrank from 7,656M to 1,318M
    (EPS -14.50 to -1.05), and KDP's FY2017 is Keurig's, the accounting acquirer of the 2018 reverse merger, after
    Dr Pepper Snapple's FY2016 (4.24x the shares, net income 847M to 378M) (BUG-247). Unknown when a year lacks it,
    and then it doesn't decide, as for the count EPS implies. A quarterly seam reads the trailing years' net income
    at its two quarters: one quarter's own swings too far (DD's 52M then 888M across 2017 Q1, BUG-264)."""
    if not (ni_older and ni_newer):
        return True
    moved = abs(math.log(abs(ni_newer) / abs(ni_older)))
    return (ni_older > 0) == (ni_newer > 0) and moved < SPLIT_EVIDENCE_SHARE * abs(math.log(ratio))


def _filed_between(split: Tuple[str, float], f_old: Optional[str], f_new: Optional[str]) -> bool:
    """Whether *split* can explain the seam between two years whose share figures
    were last filed on *f_old* and *f_new*: a share split restates the filings made
    after it, so it lies between them. Unknown dates don't decide, nor do the
    spin-off and merger price factors no filing restates (not simple ratios)."""
    when, ratio = split
    if not (f_old and f_new and ratio and ratio > 0 and _simple_ratio(ratio)):
        return True
    return f_old[:10] < str(when)[:10] <= f_new[:10]


def _splits_filed_between(splits: Sequence[Tuple[str, float]], f_old: Optional[str],
                          f_new: Optional[str]) -> List[Tuple[str, float]]:
    """The declared share splits (simple ratios) dated between two years' filings, *f_old* < date <= *f_new*: the
    newer year's figures are restated for them and the older year's aren't, so the seam between the two is their
    product times a year of buybacks, issuance or a stock-paid merger. None when either date is unknown."""
    if not (f_old and f_new):
        return []
    return [(when, ratio) for when, ratio in splits
            if ratio and ratio > 0 and _simple_ratio(ratio) and f_old[:10] < str(when)[:10] <= f_new[:10]]


def _restated_between(splits: Sequence[Tuple[str, float]], filed_from: Optional[str],
                      filed_to: Optional[str]) -> float:
    """The factor that puts a share count last filed on *filed_from* onto the basis of figures last filed on
    *filed_to*: the share splits dated between the two filings, divided out when *filed_to* is the earlier. A filing
    restates its figures for every share split made before it, but a year's cover count is filed once or twice and
    its EPS three times: GOOGL's FY2020 count of 0.675B was last filed in February 2022, its EPS in February 2023,
    restated for the 20:1 split between (BUG-173). Only share splits count (simple ratios of 3:2 or more, or 2:3 or
    less, within MAX_SPLIT_RATIO as ``_apply_later_splits`` takes them: a 100:1 in Yahoo's history is a bad record,
    BUG-270), and unknown dates move nothing. A split dated on *filed_from*'s day is in that filing already."""
    if not (filed_from and filed_to):
        return 1.0
    since, until = str(filed_from)[:10], str(filed_to)[:10]
    factor = 1.0
    for when, ratio in splits:
        day = str(when)[:10]
        if not (ratio and ratio > 0 and _simple_ratio(ratio)
                and (SPLIT_JUMP_THRESHOLD <= ratio <= MAX_SPLIT_RATIO
                     or 1.0 / MAX_SPLIT_RATIO <= ratio <= 1.0 / SPLIT_JUMP_THRESHOLD)):
            continue
        if since < day <= until:
            factor *= ratio
        elif until < day <= since:
            factor /= ratio
    return factor


def _normalize_splits(records: List[FYRecord],
                      shares_detect: List[Optional[float]],
                      splits: Sequence[Tuple[str, float]] = (),
                      detect_filed: Optional[Sequence[Optional[str]]] = None,
                      revenue: Optional[Sequence[Optional[float]]] = None,
                      first_bar: Optional[str] = None,
                      income_to_common: Optional[Sequence[Optional[float]]] = None,
                      detect_from_eps: Optional[Sequence[bool]] = None,
                      ) -> Tuple[List[FYRecord], bool]:
    """Restate every year's per-share figures onto the current share basis.

    ``financials_annual`` stores per-share values AS REPORTED, and SEC filings
    restate only ~3 prior years after a split, so a long per-share series has a
    hard discontinuity where the stored data switches basis — not at the split
    date itself. Splits are therefore detected from the share-count series.
    When ``split_events`` declares a ratio close to a detected jump, that exact
    ratio is applied (see ``_declared_run``), since the jump also carries a
    year of buybacks or issuance. Walking newest -> oldest, each seam's ratio
    ``shares[i + 1] / shares[i]`` is classified:

    * ``1.5 .. 50``    -> forward split; fold into the cumulative factor.
    * ``1/50 .. 1/1.5`` -> reverse split; same treatment with a factor < 1,
      which scales the older years' per-share values UP and their share counts
      DOWN — exactly the correction a reverse split needs.
      Either folds by a declared share split (a simple ratio: a spin-off's price
      factor changes no share count; those filed between the two years first,
      at any ratio, below), by its own ratio on a split's marks in EPS
      and *revenue* (``_split_marks``) when the count EPS implies moved with it
      (``_implied_count_moves``) and net income held (``_net_income_held``), or
      by its own ratio when the older year ends before the listing (*first_bar*)
      or in its year (LISTING_YEAR_DAYS). Otherwise it stays: a merger, an
      exchange offer, a count that swings alone (BUG-185), an issuance while a
      loss shrinks, a reverse merger (BUG-247). A year that ended before the
      first bar and that only a listing's jump folds is marked
      ``private_count``: a merger around the listing jumps the same way (DELL's
      EMC, BUG-188).
    * beyond ``+/- 50x`` -> folds only when it is explained (Q19): by a stored
      share split, or run of them, within DECLARED_SPLIT_TOLERANCE of it (as
      above, each split once and between the two years' filings), else by its
      own ratio when the count each year's EPS implies moved with it
      (``_implied_count_explains``, on *income_to_common* where a year has it,
      else net income; every figure known), unless both years' detection
      counts are net income / EPS (*detect_from_eps*): that count is the seam
      compared with itself (BUG-377). EXE's FY2017-18 seam is its 1:200
      reverse split of 2020, which Yahoo's history lacks. Otherwise it is a unit
      break: the source data mixes units across fiscal years (thousands vs
      units), so everything older than this seam is on an unknown scale and
      CANNOT be compared to the modern series. Truncate: drop the older records
      and stop walking. The models' "insufficient history" guards then take
      over honestly.
    * otherwise -> ordinary issuance / buyback; no adjustment.

    A filing restates its figures for every share split made before it, so
    when *detect_filed* says when each year's share figure was last filed (the
    vintages), a share split explains a seam only if it lies between the two
    years' filings: one that every stored year already reflects can't have made
    a seam, though a stock-paid merger's may sit near its ratio. And the splits
    that lie between them made it: with both dates known, they fold whenever
    the seam is nearer their product than 1.0, whatever the threshold and the
    tolerance above, as buybacks take a 3:2 seam under 1.5 (ODFL's FY2017-18,
    1.493) and a stock-paid merger in the same years takes it beyond 1.25x
    (CNC's FY2015-16, 2.66 for its 2:1; BUG-245). Equal splits are told apart
    by their dates, so each takes its own seam (WRB's three 3:2s). *splits*
    holds the share splits the filings record beside Yahoo's
    (``split_history``): a real split folds by its own ratio, whatever the
    years' earnings did, wherever the vintages show it (BUG-262); the marks'
    own-ratio fold is for the seams they don't.

    Mutates the surviving *records* in place and returns
    ``(surviving_records, history_truncated)``. Per-share values are DIVIDED by
    the cumulative factor and share counts MULTIPLIED by it; split-invariant
    absolutes (net_income, total_equity) are untouched — which keeps ``bvps()``
    correct.
    """
    factor = 1.0
    listed = ((date.fromisoformat(str(first_bar)[:10]) + timedelta(days=LISTING_YEAR_DAYS)).isoformat()
              if first_bar else None)
    # From a seam only the listing explains, the years that ended before the first bar have the private count.
    private = False
    # The walk rescales each year as it goes, so the EPS test reads the figures
    # as reported, on the basis the share counts are.
    reported_eps = [rec.eps_diluted for rec in records]
    # Each declared split explains one seam: an older jump (an acquisition paid
    # in shares) can't take a split a newer seam already used.
    unused = list(splits)
    for i in range(len(records) - 2, -1, -1):
        older, newer = shares_detect[i], shares_detect[i + 1]
        if older and newer and older > 0 and newer > 0:
            ratio = newer / older
            forward = SPLIT_JUMP_THRESHOLD <= ratio <= MAX_SPLIT_RATIO
            reverse = (1.0 / MAX_SPLIT_RATIO) <= ratio <= (1.0 / SPLIT_JUMP_THRESHOLD)
            beyond = ratio > MAX_SPLIT_RATIO or ratio < 1.0 / MAX_SPLIT_RATIO
            f_old, f_new = (detect_filed[i], detect_filed[i + 1]) if detect_filed else (None, None)
            between = [] if beyond else _splits_filed_between(unused, f_old, f_new)
            between_ratio = math.prod(split_ratio for _, split_ratio in between)
            if beyond:
                # A stored split that explains the seam, else the count EPS implies (Q19); else a unit
                # discontinuity: the pre-seam years are uncomparable.
                run = _declared_run(ratio, records[i].period_end,
                                    [split for split in unused
                                     if _simple_ratio(split[1]) and _filed_between(split, f_old, f_new)])
                common = income_to_common or [None] * len(records)
                from_eps = detect_from_eps or [False] * len(records)
                if run:
                    unused = [split for split in unused if split not in run]
                    factor *= math.prod(split_ratio for _, split_ratio in run)
                elif not (from_eps[i] and from_eps[i + 1]) and _implied_count_explains(
                        ratio,
                        common[i] if common[i] is not None else records[i].net_income,
                        common[i + 1] if common[i + 1] is not None else records[i + 1].net_income,
                        reported_eps[i], reported_eps[i + 1]):
                    factor *= ratio
                else:
                    return records[i + 1:], True
            # The splits filed between the two years made this seam, whatever buybacks or a merger did beside them.
            elif between and abs(math.log(ratio / between_ratio)) < abs(math.log(ratio)):
                unused = [split for split in unused if split not in between]
                factor *= between_ratio
            elif forward or reverse:
                candidates = [split for split in unused
                              if _simple_ratio(split[1]) and _filed_between(split, f_old, f_new)]
                run = _declared_run(ratio, records[i].period_end, candidates)
                listing = (listed is not None and records[i].period_end is not None
                           and str(records[i].period_end)[:10] < listed)
                if run:
                    unused = [split for split in unused if split not in run]
                    factor *= math.prod(split_ratio for _, split_ratio in run)
                elif (_split_marks(ratio, reported_eps[i], reported_eps[i + 1],
                                   revenue[i] if revenue else None, revenue[i + 1] if revenue else None)
                      and _implied_count_moves(ratio, records[i].net_income, records[i + 1].net_income,
                                               reported_eps[i], reported_eps[i + 1])
                      and _net_income_held(ratio, records[i].net_income, records[i + 1].net_income)):
                    factor *= ratio
                elif listing:
                    factor *= ratio
                    private = True
        rec = records[i]
        rec.split_factor = factor
        rec.private_count = (private and first_bar is not None and rec.period_end is not None
                             and str(rec.period_end)[:10] < str(first_bar)[:10])
        if factor == 1.0:
            continue
        if rec.eps_diluted is not None:
            rec.eps_diluted /= factor
        if rec.ffo_per_share is not None:
            rec.ffo_per_share /= factor
        if rec.shares is not None:
            rec.shares *= factor
    return records, False


def _simple_ratio(ratio: float) -> bool:
    """True for a share split's ratio, a simple fraction (2:1, 3:2, 9:4, 1:8,
    10:1). The spin-off and merger price factors in Yahoo's split history are
    not (ABT's 2.0842 for AbbVie, DELL's 1.806, RTX's 1.589); on the real-data
    copy every simple factor of 3:2 or more is a share split."""
    return any(abs(float(Fraction(r).limit_denominator(4)) - r) <= 1e-9 * r for r in (ratio, 1.0 / ratio))


def is_share_split(ratio: Optional[float]) -> bool:
    """Whether a ratio in Yahoo's split history is a share split (2:1, 3:2, 1:8...).

    The history also holds spin-off price factors and stock dividends (GE's 1.281 for GE HealthCare,
    1.04). Those move the price but not the filed share counts.
    """
    if ratio is None or ratio <= 0 or abs(ratio - 1.0) < 1e-9:
        return False
    return _simple_ratio(ratio)


def _nearest_share_split(moved: float) -> Optional[float]:
    """The simple ratio (``_simple_ratio``) nearest *moved*, a count's restatement: 1/3 for DD's 0.33332."""
    whole = moved if moved >= 1.0 else 1.0 / moved
    nearest = float(Fraction(whole).limit_denominator(4))
    if nearest <= 1.0:
        return None
    return nearest if moved >= 1.0 else 1.0 / nearest


def _restated_splits(vintages: Sequence[Sequence],
                     declared: Sequence[Tuple[str, float]]) -> List[Tuple[str, str, float]]:
    """The share splits the filings record that no share split in *declared* (Yahoo's split history) explains, as
    (earlier filing, later filing, ratio): the split was made between the two.

    *vintages* are every filing's view of each fiscal year, as (fiscal_year, filed_date, weighted diluted count,
    diluted EPS, net income). A split restates the years a later filing reports: the year's count moves by the split's
    ratio, its EPS against it, and its net income stays (COO's FY2022: 49.7M and $7.76, then 198.8M and $1.94 across
    the 4:1 of 2024). So when two consecutive filings' views of one year have the count (the weighted diluted count,
    else net income / EPS, as the split detection reads it) moved by a share split's ratio of 3:2 or more, or 2:3 or
    less, within RESTATED_SPLIT_TOLERANCE, with a split's marks in the year's EPS and its net income held (the
    rules of an undeclared seam, ``_split_marks`` and ``_net_income_held``, on one year's figures), the filings
    record a split between the two filings. One that a declared share split, or run of them, explains (dated after
    the first filing of the earlier view's count and up to RESTATED_SPLIT_SLACK_DAYS after the later, within
    DECLARED_SPLIT_TOLERANCE) is Yahoo's already: a 10-K/A repeats its original's figures, so one filed after a split
    is an unrestated view later than the split, and the split it shows is the declared one (BUG-381). A reverse
    merger restates the year to the acquirer's figures, its net income included (KDP's FY2017: 182.8M and $5.89,
    then Keurig's 790.5M and $0.47; ECHO's FY2021), and a count filed in thousands one year and in units the next
    leaves its EPS alone: neither is a split. Each split once, from the earliest filings that show it."""
    by_year: Dict[int, List[Tuple[str, bool, float, float, Optional[float]]]] = {}
    for fiscal_year, filed, weighted, eps, income in sorted(
            (v for v in vintages if v[0] is not None and v[1]), key=lambda v: (int(v[0]), str(v[1])[:10])):
        weighted_count = bool(weighted)
        count = weighted if weighted_count else (income / eps if income is not None and eps else None)
        if count and count > 0 and eps:
            by_year.setdefault(int(fiscal_year), []).append((str(filed)[:10], weighted_count, count, eps, income))
    found: List[Tuple[str, str, float]] = []
    for views in by_year.values():
        for i, (earlier, later) in enumerate(zip(views, views[1:])):
            if earlier[1] != later[1] or earlier[0] == later[0]:
                continue
            first = i
            while first > 0 and abs(math.log(views[first - 1][2] / earlier[2])) <= math.log(RESTATED_SPLIT_TOLERANCE):
                first -= 1
            moved = later[2] / earlier[2]
            ratio = _nearest_share_split(moved)
            if ratio is None or abs(math.log(moved / ratio)) > math.log(RESTATED_SPLIT_TOLERANCE):
                continue
            if not (ratio >= SPLIT_JUMP_THRESHOLD or ratio <= 1.0 / SPLIT_JUMP_THRESHOLD):
                continue
            if not (_split_marks(moved, earlier[3], later[3], None, None)
                    and _net_income_held(moved, earlier[4], later[4])):
                continue
            until = (date.fromisoformat(later[0]) + timedelta(days=RESTATED_SPLIT_SLACK_DAYS)).isoformat()
            near = [(str(when)[:10], split) for when, split in declared
                    if split and split > 0 and _simple_ratio(split) and str(when)[:10] <= until]
            if _declared_run(moved, views[first][0], sorted(near)):
                continue
            found.append((earlier[0], later[0], ratio))
    splits: List[Tuple[str, str, float]] = []
    for since, day, ratio in sorted(found, key=lambda s: (s[1], s[0])):
        if not any(abs(math.log(ratio / kept)) < 1e-9
                   and abs((date.fromisoformat(day) - date.fromisoformat(kept_day)).days) <= 366
                   for _, kept_day, kept in splits):
            splits.append((since, day, ratio))
    return splits


def _with_restated_splits(declared: Sequence[Tuple[str, float]],
                          restated: Sequence[Tuple[str, str, float]]) -> List[Tuple[str, float]]:
    """*declared* (Yahoo's split history, as (date, ratio)) with each split in *restated* (``_restated_splits``) put
    in. Yahoo records a reverse split that came with a spin-off as one price factor, the two mixed (DD's 0.4725 of
    2019-06-03: its 1:3 and Corteva's spin-off; HLT's 0.4873, LDOS's 0.405, MSI's 0.2474, WTW's 0.3775), and its
    bars and payments are divided by it, the split included; read as a spin-off's factor, it took the split out of
    every close and dividend before it again. The factor that isn't a share split nearest the split's ratio, dated
    between the filings (as ``_restated_splits`` places a declared one), is the split's (on its day) times the
    spin-off's: it becomes the two. Without one, the split is dated on the later filing, the first restated for it
    (EXE's 1:200 of 2020: Yahoo's bars begin after it) (BUG-262). Sorted by date."""
    events = [(str(when)[:10], ratio) for when, ratio in declared]
    for since, day, ratio in restated:
        until = (date.fromisoformat(day) + timedelta(days=RESTATED_SPLIT_SLACK_DAYS)).isoformat()
        holders = [k for k, (when, factor) in enumerate(events)
                   if factor and factor > 0 and not is_share_split(factor) and since < when <= until]
        if holders:
            k = min(holders, key=lambda h: abs(math.log(events[h][1] / ratio)))
            when, factor = events[k]
            events[k:k + 1] = [(when, ratio)] + ([(when, factor / ratio)] if abs(math.log(factor / ratio)) > 1e-9
                                                 else [])
        else:
            events.append((day, ratio))
    return sorted(events, key=lambda e: e[0])


def _with_filing_splits(events: Sequence[Tuple[str, float]],
                        filed: Sequence[Tuple[str, str, float]]) -> List[Tuple[str, float]]:
    """*events* (a split history, as (date, ratio)) with each share split in *filed* (``filing_splits``: the splits
    the filer's 10-Qs and 10-Ks restated, as (last filing on the old basis, first on the new, ratio)) taken out of the
    Yahoo factor that holds it. HON's 1:2 of 2026-06-29 is inside Yahoo's 0.9535 (the split times a spin-off's
    1.907), and its 10-Qs restated 2025's counts by half months before a 10-K could (BUG-184). Where the window
    (after the old-basis filing, up to RESTATED_SPLIT_SLACK_DAYS after the new-basis one, as
    ``_with_restated_splits`` reads it) holds no share split already (Yahoo's own, or one the 10-K vintages put in),
    the factor in it that isn't a share split nearest the split's ratio becomes the two. A split with no such factor
    adds nothing: the filings alone don't date it, and a reverse merger's restated counts read as one (KDP's 2018:
    1:29 and 13:3). Sorted by date."""
    history = [(str(when)[:10], ratio) for when, ratio in events]
    for since, day, ratio in filed:
        if not is_share_split(ratio):
            continue
        until = (date.fromisoformat(str(day)[:10]) + timedelta(days=RESTATED_SPLIT_SLACK_DAYS)).isoformat()
        inside = [k for k, (when, factor) in enumerate(history)
                  if factor and factor > 0 and abs(factor - 1.0) > 1e-9 and str(since)[:10] < when <= until]
        if not inside or any(is_share_split(history[k][1]) for k in inside):
            continue
        k = min(inside, key=lambda h: abs(math.log(history[h][1] / ratio)))
        when, factor = history[k]
        history[k:k + 1] = [(when, ratio), (when, factor / ratio)]  # a factor that isn't a share split is no split's
    return sorted(history, key=lambda e: e[0])


def split_history(conn: sqlite3.Connection, ticker: str) -> List[Tuple[str, float]]:
    """*ticker*'s split history as (date, ratio), oldest first: Yahoo's (``split_events``), with the share splits
    its filings record and Yahoo's history lacks put in (``_restated_splits``, ``_with_restated_splits``; BUG-262),
    and the splits its 10-Qs restated taken out of Yahoo's combined factors (``filing_splits``,
    ``_with_filing_splits``; BUG-184). The fiscal years (``load_inputs``), the quarters
    (``history_inputs.load_history_inputs``) and the gurus' 13F changes (``ownership.portfolio.load_splits``) read
    the same one, their seams, prices and payments alike. A database from before the vintages were kept has Yahoo's
    alone; one from before ``filing_splits``, no 10-Q splits."""
    declared = [(str(r[0])[:10], r[1]) for r in conn.execute(
        "SELECT date, ratio FROM split_events WHERE ticker = ? ORDER BY date", (ticker,)).fetchall()]
    try:
        vintages = [tuple(r) for r in conn.execute(
            "SELECT fiscal_year, filed_date, weighted_avg_shares_diluted, eps_diluted, net_income "
            "FROM financials_annual_vintages WHERE ticker = ?", (ticker,)).fetchall()]
    except sqlite3.OperationalError:  # a database from before the vintages were kept
        return declared
    events = _with_restated_splits(declared, _restated_splits(vintages, declared))
    try:
        filed = [(str(r[0])[:10], str(r[1])[:10], float(r[2])) for r in conn.execute(
            "SELECT old_basis_filed, new_basis_filed, ratio FROM filing_splits WHERE ticker = ? "
            "ORDER BY new_basis_filed, old_basis_filed", (ticker,)).fetchall()]
    except sqlite3.OperationalError:  # a database from before the filings' splits were kept
        return events
    return _with_filing_splits(events, filed)


def _moved(ratio: float) -> bool:
    """Whether a figure moved by *ratio* moved by more than PREDECESSOR_MOVE, either way, by magnitude."""
    return abs(math.log(abs(ratio))) > math.log(PREDECESSOR_MOVE)


def _predecessor_until(vintages: Sequence[Sequence]) -> Optional[int]:
    """The first fiscal year a reverse merger restated to its accounting acquirer's figures, or None: the years before
    it are the other company's (``FYRecord.predecessor``, BUG-263).

    *vintages* are every filing's view of each fiscal year, as (fiscal_year, filed_date, weighted diluted count,
    diluted EPS, net income, revenue). A view whose count (the weighted diluted count, else net income / EPS, as
    ``_restated_splits`` reads it) and revenue each moved by more than PREDECESSOR_MOVE, either way, from the view
    before it, its net income not held as a split holds it (``_net_income_held``, against the count's move), is another
    company's year: DD's FY2017, restated for its 1:3 and the Dow and Corteva spin-offs (count 0.333x, revenue 0.19x,
    net income 0.79x), is a split's. The filing that restated it reports the acquirer's years from the earliest it
    restated (JCI's FY2016 10-K: FY2014-15, Johnson Controls' after Tyco's); of several such filings, the latest's. A
    figure missing from either view decides nothing."""
    by_year: Dict[int, List[Tuple[str, float, float, float]]] = {}
    for fiscal_year, filed, weighted, eps, income, revenue in sorted(
            (v for v in vintages if v[0] is not None and v[1]), key=lambda v: (int(v[0]), str(v[1])[:10])):
        count = weighted if weighted else (income / eps if income and eps else None)
        if count and count > 0 and income and revenue:
            by_year.setdefault(int(fiscal_year), []).append((str(filed)[:10], count, income, revenue))
    restated = [(later[0], fiscal_year) for fiscal_year, views in by_year.items()
                for earlier, later in zip(views, views[1:])
                if _moved(later[1] / earlier[1]) and _moved(later[3] / earlier[3])
                and not _net_income_held(later[1] / earlier[1], earlier[2], later[2])]
    if not restated:
        return None
    latest = max(filed for filed, _ in restated)
    return min(fiscal_year for filed, fiscal_year in restated if filed == latest)


def _acquirer_reports_from(vintages: Sequence[Sequence], acquirer_from: int) -> Optional[str]:
    """The filing day of a reverse merger's accounting acquirer's first annual report, the first filed after the other
    company's last, or None (BUG-406). Until then the price bars may still be the other company's: the merger closed
    before it, on a day nothing stored gives (KDP's 2018-07-09, its first 10-K as Keurig's 2019-02-28).

    *vintages* are as ``_predecessor_until`` reads them, and *acquirer_from* is what it found. The other company's
    views are those of the years before *acquirer_from* filed before the latest restating filing, and of any year,
    each view a later one moved from (as ``_predecessor_until`` reads a move) and the views before it: KDP's last is
    Dr Pepper Snapple's 10-K of 2018-02-14, ECHO's EchoStar's of 2023-02-23. A view without count, net income and
    revenue is not read."""
    by_year: Dict[int, List[Tuple[str, float, float, float]]] = {}
    for fiscal_year, filed, weighted, eps, income, revenue in sorted(
            (v for v in vintages if v[0] is not None and v[1]), key=lambda v: (int(v[0]), str(v[1])[:10])):
        count = weighted or (income / eps if income and eps else None)  # as _predecessor_until reads it
        if count and count > 0 and income and revenue:
            by_year.setdefault(int(fiscal_year), []).append((str(filed)[:10], count, income, revenue))

    def moved(earlier: Tuple[str, float, float, float], later: Tuple[str, float, float, float]) -> bool:
        return (_moved(later[1] / earlier[1]) and _moved(later[3] / earlier[3])
                and not _net_income_held(later[1] / earlier[1], earlier[2], later[2]))

    moves = {fiscal_year: [k for k in range(1, len(views)) if moved(views[k - 1], views[k])]
             for fiscal_year, views in by_year.items()}
    restating = [by_year[fiscal_year][k][0] for fiscal_year, ks in moves.items() for k in ks]
    if not restating:
        return None
    latest = max(restating)
    other: List[str] = []
    for fiscal_year, views in by_year.items():
        if fiscal_year < acquirer_from:
            other += [view[0] for view in views if view[0] < latest]
        if moves[fiscal_year]:
            other += [view[0] for view in views[:moves[fiscal_year][-1]]]
    last = max(other)  # the earlier view of the latest restatement, at least
    return min((view[0] for views in by_year.values() for view in views if view[0] > last), default=None)


def price_factor_after(day: str, events: Sequence[Tuple[str, float]], last_bar: str) -> float:
    """PF(d): the product of the factors in *events* that aren't share splits, dated in (*day*, *last_bar*].

    Yahoo divides every close before such a factor's day by it, so a bar's close times PF is the price
    it traded at, on the bars' split basis. A factor after the last bar isn't in the bars yet.
    """
    d, last = str(day)[:10], str(last_bar)[:10]
    return float(math.prod(r for when, r in events
                           if r and r > 0 and not is_share_split(r) and d < str(when)[:10] <= last))


def _apply_later_splits(records: List[FYRecord], splits: Sequence[Tuple[str, float]],
                        filed: Optional[str], today_counts: Sequence[float] = (),
                        priced_on: Optional[str] = None) -> None:
    """Move every year onto today's basis when a split came after the latest filing.

    Filings restate per-share figures only for splits made before they are
    issued, so ``_normalize_splits`` reaches the latest FY's basis and no
    further. KLAC's FY2025 10-K (filed 2025-08-08) predates its 10:1 split of
    2026-06-12: every stored EPS is pre-split while the price is post-split.
    Only share splits count (a ratio of 3-for-2 or more, or its reverse down to
    2-for-3, within MAX_SPLIT_RATIO): Yahoo's split
    history also holds spin-off price factors and stock dividends (HON 0.9535).
    Without a filing date nothing moves, because a split between the year end
    and the filing is already restated in it. Spin-off and merger factors of
    3:2 or more sit in the split history too (ABT's 2.084 for AbbVie), but
    their ratios aren't simple (``_simple_ratio``): such factors apply only
    when one of Yahoo's counts (``today_counts``) moved by them beside the
    simple ones, within DECLARED_SPLIT_TOLERANCE (its own count, when market
    cap / price also counts units), and not without a count to show it. Each
    factor is judged on its own (BUG-050): of the factors that aren't simple,
    the set whose product with the simple ones lands nearest a count applies.
    A simple ratio is a split even before Yahoo's count catches up with it
    (KLAC: 133.75M filed, 1.31B today), and whatever factor beside it Yahoo's
    count refuses. A split after *priced_on*, the day of the price the values
    are compared with, isn't in that price (a quote failed since), so it moves
    nothing.
    """
    if not filed:
        return
    simple = 1.0
    others: List[float] = []
    for when, ratio in splits:
        if ratio and str(when)[:10] > str(filed)[:10] and (priced_on is None or str(when)[:10] <= priced_on) and (
                SPLIT_JUMP_THRESHOLD <= ratio <= MAX_SPLIT_RATIO
                or 1.0 / MAX_SPLIT_RATIO <= ratio <= 1.0 / SPLIT_JUMP_THRESHOLD):
            if _simple_ratio(ratio):
                simple *= ratio
            else:
                others.append(ratio)
    filed_shares = next((r.shares for r in reversed(records) if r.shares and r.shares > 0), None)
    factor = simple
    if others and filed_shares:
        best: Optional[float] = None
        for picked in range(2 ** len(others)):  # the empty set first: a tie keeps the simple splits alone
            product = simple * math.prod(ratio for k, ratio in enumerate(others) if picked >> k & 1)
            gap = min((abs(math.log(count / (filed_shares * product))) for count in today_counts
                       if count and count > 0), default=math.inf)
            if gap <= math.log(DECLARED_SPLIT_TOLERANCE) and (best is None or gap < best):
                factor, best = product, gap
    if factor == 1.0:
        return
    for rec in records:
        rec.split_factor *= factor
        if rec.eps_diluted is not None:
            rec.eps_diluted /= factor
        if rec.ffo_per_share is not None:
            rec.ffo_per_share /= factor
        if rec.shares is not None:
            rec.shares *= factor


def _ads_ratio(filed_to_market: float) -> Optional[float]:
    """The ADS ratio a filed-to-market share-count ratio shows, or None when it
    can't be read.

    A foreign issuer's 20-F or 40-F counts ordinary shares, while Yahoo quotes the
    ADS (TSM: 25.93B ordinary, 5.186B ADS). A ratio in [0.8, 1.25] is a 1:1 listing,
    as buybacks and issuance drift a filed count that far from today's; any other is
    a whole number n >= 2 of shares per ADS (or of ADSs per share) within 5% and a
    quarter of a share, so a drifted 8-share ADS doesn't read as 9 (BUG-076).
    """
    if 0.8 <= filed_to_market <= 1.25:
        return 1.0
    for candidate, per_ads in ((filed_to_market, True), (1.0 / filed_to_market, False)):
        n = round(candidate)
        if n >= 2 and abs(candidate - n) <= min(0.05 * n, 0.25):
            return float(n) if per_ads else 1.0 / n
    return None


def _undo_splits_after_price(records: List[FYRecord], splits: Sequence[Tuple[str, float]],
                             filed: Optional[str], priced_on: Optional[str]) -> None:
    """Take a split the filings restated after the price's day back out of every year.

    The latest filing restates its years for a split made before it, and
    ``_normalize_splits`` brings the older ones onto that basis; but a price
    quoted before the split isn't on it. That happens when a later run's quote
    failed, keeping a snapshot older than a split the latest 10-K already
    reflects (BUG-060). Only share splits count (simple ratios of 3-for-2 or
    more, or their reverses down to 2-for-3): no filing restates for a spin-off's price factor.
    """
    if not (filed and priced_on):
        return
    factor = math.prod(ratio for when, ratio in splits
                       if ratio and priced_on < str(when)[:10] <= str(filed)[:10]
                       and (SPLIT_JUMP_THRESHOLD <= ratio <= MAX_SPLIT_RATIO
                            or 1.0 / MAX_SPLIT_RATIO <= ratio <= 1.0 / SPLIT_JUMP_THRESHOLD)
                       and _simple_ratio(ratio))
    if factor == 1.0:
        return
    for rec in records:
        rec.split_factor /= factor
        if rec.eps_diluted is not None:
            rec.eps_diluted *= factor
        if rec.ffo_per_share is not None:
            rec.ffo_per_share *= factor
        if rec.shares is not None:
            rec.shares /= factor


def _yahoo_dividend_factors(conn: sqlite3.Connection, ticker: str, flagged: bool,
                             splits: Sequence[Tuple[str, float]]) -> List[Tuple[str, float]]:
    """Yahoo's dividend adjustment as ``[(ex_date, factor)]``, newest first.

    Yahoo lowers every price before an ex-date by 1 - d / (the close before it), so
    a stored dividend-adjusted price divided by the factors of the dividends after
    it is the market close. The stored close before an ex-date carries the later
    dividends' factors too, so each factor is solved with them:
    f = 1 / (1 + d * later / close). Against Yahoo's unadjusted closes, the golden
    basket's FY-end prices come back within 0.0001% (iteration 53's probe).

    Yahoo adjusted the stored bars for the dividends it knew when it served them,
    which the last such bar dates (the last flagged one, or any bar of a database
    from before the flag): a dividend after it, a later run's whose bar request
    failed, was never in them, so it isn't undone (BUG-084). Each payment goes onto the
    bars' split basis first, from the day Yahoo served it: a later run that stored a split
    and its dividends on the new basis while its bar request failed left post-split amounts
    beside pre-split closes, and KO's FY-end prices came out up to 12.8% low (BUG-104).
    """
    served = conn.execute(
        "SELECT max(date) FROM price_bars WHERE ticker = ?" + (" AND dividend_adjusted" if flagged else ""),
        (ticker,),
    ).fetchone()[0]
    factors: List[Tuple[str, float]] = []
    later = 1.0
    dated = "served_on" in {r[1] for r in conn.execute("PRAGMA table_info(dividend_events)")}
    for ex, amount, paid in conn.execute(
        "SELECT substr(date, 1, 10), amount, " + ("served_on" if dated else "NULL") + " FROM dividend_events "
        "WHERE ticker = ? AND amount > 0 AND substr(date, 1, 10) <= ? ORDER BY date DESC",
        (ticker, str(served or "")[:10]),
    ).fetchall():
        prev = conn.execute(
            "SELECT close FROM price_bars WHERE ticker = ? AND date < ? ORDER BY date DESC LIMIT 1",
            (ticker, ex),
        ).fetchone()
        if prev is None or not prev[0]:
            continue
        factor = 1.0 / (1.0 + amount * _dividend_onto(splits, served, paid) * later / prev[0])
        factors.append((ex, factor))
        later *= factor
    return factors


def _dividend_onto(splits: Sequence[Tuple[str, float]], onto: Optional[str],
                   served_on: Optional[str]) -> float:
    """The factor that puts a dividend Yahoo served on *served_on* onto the split basis of
    the day *onto*: the price's (BUG-103), or the stored bars' last day (BUG-104).

    Yahoo adjusts a payment for every split up to the day it serves it, so a split between
    that day and *onto* is in one of them only: a later run whose dividend request failed
    keeps the payments from before a split it stored, beside a price after it, and DDM read
    ten times its value (BUG-103). The bars' rule (``bars_to_price``), payment by payment. A
    payment without a served day is on the basis of every stored split, as before: until
    BUG-103's fix a run stored no split without the dividends from the same chart request.
    Without *onto* (no price, no bars) nothing moves.
    """
    if not onto:
        return 1.0
    target = str(onto)[:10]
    served = str(served_on)[:10] if served_on else None
    factor = 1.0
    for when, ratio in splits:
        day = str(when)[:10]
        if ratio and target < day and (served is None or day <= served):
            factor *= ratio
        elif ratio and served is not None and served < day <= target:
            factor /= ratio
    return factor


def _drop_spin_off_dividends(dividends: List[Tuple[str, float]],
                             splits: Sequence[Tuple[str, float]]) -> List[Tuple[str, float]]:
    """Cash dividends only: drop a spin-off that Yahoo also records as a dividend.

    Yahoo records some spin-offs twice: a price factor in the split history and,
    the same day, a "dividend" worth the distributed shares (DHR's 2016 Fortive
    spin-off: 1.319 and $24.56, 228x its regular payment; ETN 2001, ABT 2004).
    Both signals are needed: stock dividends also leave small factors in the
    split history beside ordinary cash dividends (SCCO), and a large payment on
    any other day is a special dividend, not a spin-off.
    """
    spin_off_days = {str(when)[:10] for when, ratio in splits
                     if ratio and ratio != 1.0 and 1.0 / SPLIT_JUMP_THRESHOLD < ratio < SPLIT_JUMP_THRESHOLD}
    kept = []
    for when, amount in dividends:
        day = str(when)[:10]
        if day in spin_off_days:
            others = [a for w, a in dividends if str(w)[:10] != day and abs(
                (date.fromisoformat(str(w)[:10]) - date.fromisoformat(day)).days) <= 400]
            if others and amount > SPIN_OFF_DIVIDEND_MULTIPLE * statistics.median(others):
                continue
        kept.append((when, amount))
    return kept


def bars_to_price_factor(splits: Sequence[Tuple[str, float]], priced_on: Optional[str],
                         last_bar: Optional[str]) -> float:
    """The factor that puts a price bar onto the basis of the price quoted on *priced_on*.

    The bars are on the basis of every split up to their last day, which their daily
    history reaches. A split between that day and the price's is in one of them only, as
    when a later run stored it while its price-history request failed (BUG-094).
    """
    factor = 1.0
    if priced_on and last_bar:
        last = str(last_bar)[:10]
        for when, ratio in splits:
            if ratio and priced_on < str(when)[:10] <= last:
                factor *= ratio
            elif ratio and last < str(when)[:10] <= priced_on:
                factor /= ratio
    return factor


def _total_shares(snapshot: Optional[float], market_cap: Optional[float], price: Optional[float],
                  records: List[FYRecord]) -> Tuple[Optional[float], str]:
    """Shares of every class, for per-share values that are compared with the price.

    Yahoo's share count can cover one class of several (GOOGL's class A: 5.87B
    of 12.23B shares), while market cap / price counts them all, the way Yahoo
    values the company: every class and partnership unit counts whenever market
    cap / price is more than SHARE_CLASS_GAP above the count (Q7; the FY count no
    longer settles a 2-5% gap, which followed its drift: BUG-051). Without Yahoo's
    count, market cap / price is the count (BUG-039). A count still
    under MIN_SHARE_COUNT_RATIO of the latest FY's diluted shares on today's basis
    is incomplete too (HON, whose market cap is halved as well), so that FY count
    is used instead.
    """
    latest = next((r.shares for r in reversed(records) if r.shares and r.shares > 0), None)
    count, source = snapshot, "market_snapshot"
    by_value = market_cap / price if market_cap and price else None
    if by_value and (not snapshot or by_value > SHARE_CLASS_GAP * snapshot):
        count, source = by_value, "market_cap / price"
    if count and latest and count < MIN_SHARE_COUNT_RATIO * latest:
        count, source = latest, "financials_annual"
    return count, source


def load_inputs(conn: sqlite3.Connection, ticker: str, max_years: int = _MAX_FY_HISTORY) -> ValuationInputs:
    """Build the ValuationInputs bundle for *ticker*.

    ``conn.row_factory`` must be ``sqlite3.Row``. Missing rows degrade to
    ``None``/empty fields — applicability is the models' concern, not the loader's.
    """
    row = conn.execute(
        "SELECT sector_class FROM companies WHERE ticker = ?", (ticker,)
    ).fetchone()
    sector = (row["sector_class"] if row is not None else None) or "general"

    # A database from before net income to common was kept lacks the column (the backfill reads without migrating).
    to_common = ("fa.net_income_to_common" if any(c[1] == "net_income_to_common" for c in conn.execute(
        "PRAGMA table_info(financials_annual)")) else "NULL") + " AS net_income_to_common, "
    fy_rows = conn.execute(
        "SELECT fa.fiscal_year, fa.period_end, fa.filed_date, fa.form, fa.net_income, " + to_common +
        "fa.total_equity, fa.revenue, "
        "fa.eps_diluted, fa.weighted_avg_shares_diluted, fa.shares_outstanding, "
        "fa.depreciation_amortization, fa.capex, fa.dividends_per_share, "
        "ma.free_cash_flow, ma.ffo_per_share "
        "FROM financials_annual fa "
        "LEFT JOIN metrics_annual ma "
        "  ON ma.ticker = fa.ticker AND ma.fiscal_year = fa.fiscal_year "
        "WHERE fa.ticker = ? AND fa.fiscal_year IS NOT NULL "
        "ORDER BY fa.fiscal_year ASC",
        (ticker,),
    ).fetchall()
    # When each year's share figures were last filed, per field (the vintages, every
    # filing's view of each year): a share split restates only the filings made after it.
    filed_by_field: Dict[Tuple[int, str], str] = {}
    try:
        for v in conn.execute(
            "SELECT fiscal_year, "
            "MAX(CASE WHEN weighted_avg_shares_diluted IS NOT NULL THEN filed_date END), "
            "MAX(CASE WHEN eps_diluted IS NOT NULL THEN filed_date END), "
            "MAX(CASE WHEN shares_outstanding IS NOT NULL THEN filed_date END), "
            "MAX(CASE WHEN dividends_per_share IS NOT NULL THEN filed_date END) "
            "FROM financials_annual_vintages WHERE ticker = ? GROUP BY fiscal_year",
            (ticker,),
        ).fetchall():
            for field_name, filed_on in zip(("weighted_avg_shares_diluted", "eps_diluted", "shares_outstanding",
                                             "dividends_per_share"), (v[1], v[2], v[3], v[4])):
                if filed_on:
                    filed_by_field[(int(v[0]), field_name)] = filed_on
    except sqlite3.OperationalError:  # a database from before the vintages were kept
        pass
    # Yahoo's split history with the splits the filings record put in (BUG-262).
    splits = split_history(conn, ticker)
    # The first year a reverse merger restated to its acquirer's figures: the years before it are the other company's.
    try:
        acquirer_from = _predecessor_until([tuple(v) for v in conn.execute(
            "SELECT fiscal_year, filed_date, weighted_avg_shares_diluted, eps_diluted, net_income, revenue "
            "FROM financials_annual_vintages WHERE ticker = ?", (ticker,)).fetchall()])
    except sqlite3.OperationalError:  # a database from before the vintages were kept
        acquirer_from = None
    records: List[FYRecord] = []
    shares_detect: List[Optional[float]] = []
    detect_filed: List[Optional[str]] = []
    detect_from_eps: List[bool] = []
    dps_onto_detect: Dict[int, float] = {}
    # The valuations read the latest _MAX_FY_HISTORY years; the quality scores ask for one more (a 10-year
    # CAGR). Splits fold newest first, so an older year never moves a newer one.
    for r in fy_rows[-max_years:]:
        # OCF - capex, interest already through OCF. A stored levered_fcf from before
        # BUG-169's fix took interest off again, so it isn't read.
        fcf = r["free_cash_flow"]
        shares = (
            r["weighted_avg_shares_diluted"]
            if r["weighted_avg_shares_diluted"] is not None
            else r["shares_outstanding"]
        )
        # Split detection needs the share count that MATCHES the reported EPS,
        # so net_income / eps_diluted is preferred over shares_outstanding
        # (weighted_avg_shares_diluted is NULL for e.g. GOOGL).
        detect, detect_field = r["weighted_avg_shares_diluted"], "weighted_avg_shares_diluted"
        if detect is None and r["net_income"] is not None and r["eps_diluted"]:
            detect, detect_field = r["net_income"] / r["eps_diluted"], "eps_diluted"
        if detect is None:
            detect, detect_field = r["shares_outstanding"], "shares_outstanding"
        if detect_field == "eps_diluted" and shares is not None:
            # The year's count is the cover's, as filed, while the EPS the detection reads may have been restated
            # since for a split: the count goes onto its EPS's basis, the one the detection folds (BUG-173).
            fiscal_year = int(r["fiscal_year"])
            shares *= _restated_between(splits, filed_by_field.get((fiscal_year, "shares_outstanding")),
                                        filed_by_field.get((fiscal_year, "eps_diluted")))
        shares_detect.append(detect)
        detect_from_eps.append(detect_field == "eps_diluted")
        detect_filed.append(filed_by_field.get((int(r["fiscal_year"]), detect_field)))
        if r["dividends_per_share"] is not None:
            # The year's dividends per share go onto the basis of the share figure the split detection reads, which
            # a later filing may have restated for a split (the count's rule above, BUG-173); split_factor then
            # takes them to today's, as it takes the EPS.
            fiscal_year = int(r["fiscal_year"])
            dps_onto_detect[fiscal_year] = r["dividends_per_share"] / _restated_between(
                splits, filed_by_field.get((fiscal_year, "dividends_per_share")), detect_filed[-1])
        records.append(
            FYRecord(
                fiscal_year=int(r["fiscal_year"]),
                period_end=r["period_end"],
                net_income=r["net_income"],
                total_equity=r["total_equity"],
                eps_diluted=r["eps_diluted"],
                shares=shares,
                fcf=fcf,
                ffo_per_share=r["ffo_per_share"],
                depreciation_amortization=r["depreciation_amortization"],
                capex=r["capex"],
            )
        )
    filed = fy_rows[-1]["filed_date"] if fy_rows else None
    # A split made after the latest filing restated nothing stored, so it can't
    # explain a seam (an older merger's would take it); _apply_later_splits
    # moves every year by it instead.
    restated = [s for s in splits if not filed or str(s[0])[:10] <= str(filed)[:10]]
    first_bar = conn.execute("SELECT MIN(date) FROM price_bars WHERE ticker = ?", (ticker,)).fetchone()[0]
    records, history_truncated = _normalize_splits(records, shares_detect, restated, detect_filed,
                                                   [r["revenue"] for r in fy_rows[-max_years:]],
                                                   str(first_bar)[:10] if first_bar else None,
                                                   [r["net_income_to_common"] for r in fy_rows[-max_years:]],
                                                   detect_from_eps)
    for rec in records:
        rec.predecessor = acquirer_from is not None and rec.fiscal_year < acquirer_from

    # SELECT *: a database not yet migrated lacks the rate's date and source columns,
    # and the backfill reads it without migrating.
    snap = conn.execute(
        "SELECT * FROM market_snapshots "
        "WHERE ticker = ? ORDER BY collected_at DESC LIMIT 1",
        (ticker,),
    ).fetchone()
    snap_columns = set(snap.keys()) if snap is not None else set()
    # Today's count of every class, as Yahoo has it, to confirm a split after the filing.
    yahoo_counts = [snap["shares_outstanding"]] if snap and snap["shares_outstanding"] else []
    if snap and snap["market_cap"] and snap["current_price"]:
        yahoo_counts.append(snap["market_cap"] / snap["current_price"])
    # Values are compared with this snapshot's price, so they stay on its basis: when a
    # later run's quote failed (no new snapshot) but it stored a split made since, that
    # split moves no year (BUG-048), one the latest filing already restated is taken back
    # out (BUG-060), and Yahoo's dividends and price bars, adjusted for every split it
    # knew, are taken back to the price's basis. The price's day is New York's, as the
    # splits' are: a quote stamped 02:30 in UTC+7 on a split's day is the day before's,
    # before the split (BUG-079).
    priced_on = (new_york_day_of(snap["collected_at"])
                 if snap is not None and snap["current_price"] is not None and snap["collected_at"] else None)
    _apply_later_splits(records, splits, filed, yahoo_counts, priced_on)
    _undo_splits_after_price(records, splits, filed, priced_on)
    # A foreign issuer's filings count ordinary shares while the price is per ADS
    # (BUG-065): its per-share figures move to the ADS basis, before the share count
    # is chosen, so the 75% rule compares like with like. The ratio is the latest FY's
    # period-end count (else its diluted one), on today's basis, over market cap /
    # price, which counts every class where Yahoo's count can be one (BUG-076).
    ads = 1.0
    ads_unreadable = None
    latest = next((r for r in reversed(records) if r.shares and r.shares > 0), None)
    form = str(fy_rows[-1]["form"] or "") if fy_rows else ""
    if form[:4] in ("20-F", "40-F") and latest is not None and snap is not None:
        market_count = (snap["market_cap"] / snap["current_price"]
                        if snap["market_cap"] and snap["current_price"] else snap["shares_outstanding"])
        row = next(r for r in fy_rows if int(r["fiscal_year"]) == latest.fiscal_year)
        basis = row["weighted_avg_shares_diluted"] or row["shares_outstanding"]
        filed_count = (row["shares_outstanding"] * latest.shares / basis
                       if row["shares_outstanding"] and basis else latest.shares)
        read = _ads_ratio(filed_count / market_count) if market_count else 1.0
        if read is None:
            ads_unreadable = (f"the ADS ratio can't be read: the latest {form} counts "
                              f"{filed_count / market_count:.2f} shares for each one the market counts")
        else:
            ads = read
        for rec in records if ads != 1.0 else ():
            rec.split_factor /= ads
            if rec.eps_diluted is not None:
                rec.eps_diluted *= ads
            if rec.ffo_per_share is not None:
                rec.ffo_per_share *= ads
            if rec.shares is not None:
                rec.shares /= ads
    served = conn.execute("SELECT max(date) FROM price_bars WHERE ticker = ?", (ticker,)).fetchone()[0]
    # Every step above divided the EPS by the factor it multiplied split_factor by. Yahoo also divides each payment
    # by the spin-off and stock-dividend factors after it, up to the day it served it, as it does the closes (FTV's
    # $0.08 a quarter in 2024 reads 0.0603 after Ralliant's 1.327 of 2025), so a year's payments compare with the
    # TTM's across a spin-off. SEC's figure takes the factors after the year, up to the last bar, onto that basis.
    for rec in records:
        if rec.fiscal_year in dps_onto_detect:
            rec.dividends_per_share = dps_onto_detect[rec.fiscal_year] / rec.split_factor / (
                price_factor_after(str(rec.period_end)[:10], splits, str(served)[:10])
                if served and rec.period_end else 1.0)
    # The band's closes, once as traded, differ from the price only by the share splits between them (BUG-303).
    bars_to_split_basis = bars_to_price_factor([s for s in splits if is_share_split(s[1])], priced_on,
                                               str(served)[:10] if served else None)
    shares, shares_source = _total_shares(
        snap["shares_outstanding"] if snap else None,
        snap["market_cap"] if snap else None,
        snap["current_price"] if snap else None,
        records,
    )
    as_of = date.today()
    if snap is not None and snap["collected_at"]:
        try:
            as_of = date.fromisoformat(str(snap["collected_at"])[:10])
        except ValueError:  # unparseable timestamp -> today
            pass
    # Yahoo's dividends come to the price's basis from the day Yahoo served them, as the
    # bars do (BUG-103), whatever the SEC record holds (BUG-078). A database from before
    # the column, read without migrating, keeps every stored split's basis. A payment Yahoo
    # served twice is read once (BUG-154).
    served_column = "served_on" in {r[1] for r in conn.execute("PRAGMA table_info(dividend_events)")}
    payments = distinct_payments(conn.execute(
        "SELECT date, amount, " + ("served_on" if served_column else "NULL") + " AS served_on "
        "FROM dividend_events WHERE ticker = ? AND amount IS NOT NULL ORDER BY date ASC",
        (ticker,),
    ).fetchall(), lambda r: r["date"], lambda r: r["amount"])
    served_on = {r["date"]: r["served_on"] for r in payments}
    dividends = [(day, amount * _dividend_onto(splits, priced_on, served_on.get(day)))
                 for day, amount in _drop_spin_off_dividends([(r["date"], r["amount"]) for r in payments], splits)]
    # The completeness check as a collection runs it (the latest years, the payments as Yahoo served them, SEC's
    # figures as filed, the schedule ending on the snapshot's day, BUG-025), on the payments stored now: a refresh
    # stores Yahoo's payments too (BUG-160, BUG-258).
    gaps = [(int(gap.year), gap.gap_from, gap.gap_to) for gap in dividend_gaps(
        {str(r["fiscal_year"]): {"period_end": r["period_end"], "dividends_per_share": r["dividends_per_share"]}
         for r in fy_rows},
        [{"date": r["date"], "amount": r["amount"]} for r in payments],
        [{"date": day, "ratio": ratio} for day, ratio in splits],
        [str(r["fiscal_year"]) for r in fy_rows[-DIVIDEND_CHECK_YEARS:]], as_of)]

    # A bar from yfinance's default history is Yahoo's dividend-adjusted price,
    # lower by every dividend paid since (BUG-075): one flagged so, or any bar of a
    # database from before the flag. The multiples band wants the market close.
    flagged = "dividend_adjusted" in {r[1] for r in conn.execute("PRAGMA table_info(price_bars)")}
    factors: Optional[List[Tuple[str, float]]] = None
    fy_end_prices: Dict[int, float] = {}
    for rec in records:
        if rec.period_end is None:
            continue
        bar = conn.execute(
            "SELECT date, close" + (", dividend_adjusted" if flagged else "") + " FROM price_bars "
            "WHERE ticker = ? AND date <= ? ORDER BY date DESC LIMIT 1",
            (ticker, rec.period_end),
        ).fetchone()
        if bar is None or bar["close"] is None:
            continue
        close = bar["close"]
        if not flagged or bar["dividend_adjusted"]:
            if factors is None:
                factors = _yahoo_dividend_factors(conn, ticker, flagged, splits)
            close /= math.prod(f for ex, f in factors if ex > str(bar["date"])[:10])
        # Yahoo divides closes before a spin-off by its price factor, which the filed EPS never sees: the band
        # wants the close as traded (BUG-172; the valuation history's PF(d)). That close then moves to the price's
        # basis by share splits alone: a spin-off between the bars and the price changes no share (BUG-303).
        if served:
            close *= price_factor_after(str(bar["date"])[:10], splits, str(served)[:10])
        fy_end_prices[rec.fiscal_year] = close * bars_to_split_basis

    return ValuationInputs(
        ticker=ticker,
        sector_class=sector,
        fy_records=records,
        shares_outstanding=shares,
        shares_source=shares_source,
        ads_ratio=ads,
        ads_unreadable=ads_unreadable,
        beta=snap["beta"] if snap else None,
        risk_free_rate=snap["risk_free_rate"] if snap else None,
        risk_free_rate_date=snap["risk_free_rate_date"] if "risk_free_rate_date" in snap_columns else None,
        risk_free_rate_source=snap["risk_free_rate_source"] if "risk_free_rate_source" in snap_columns else None,
        dividends=dividends,
        fy_end_prices=fy_end_prices,
        as_of=as_of,
        history_truncated=history_truncated,
        dividend_gaps=gaps,
    )
