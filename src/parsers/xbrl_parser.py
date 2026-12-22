"""XBRL data parser for SEC EDGAR financial data."""

import logging
import math
import re
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from fractions import Fraction
from functools import lru_cache
from itertools import combinations
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

from ..mappings.canonical import CANONICAL_FIELDS, DURATION, INSTANT, SIGN_ABS, SIGN_NET
from ..mappings.sectors import BANK
from .share_scale import _SCALES, _best_scale
from .share_scale import _TOLERANCE as _SCALE_TOLERANCE

# Duration bounds (in days) used to distinguish annual vs quarterly periods.
# A "full year" span is ~365 days; a quarter is ~91 days. Bounds are generous
# to absorb 52/53-week fiscal calendars, whose quarters run 12 to 17 weeks: a
# 12-12-12-16-week year ends on a 16- or 17-week fourth quarter (COST, PEP: 112
# and 119 days; BUG-095). Two quarters, a gap in the rungs, run 160 or more.
_FULL_YEAR_MIN_DAYS = 350
_FULL_YEAR_MAX_DAYS = 380
_QUARTER_MIN_DAYS = 80
_QUARTER_MAX_DAYS = 120
#: Two ends this many days apart or fewer are one period's: a 52/53-week year is tagged to its nominal month-end at
#: times, at most 6 days off (CIEN's 10-K of 2019 ends its year to 2019-11-02 on 2019-10-31). Ends further apart are
#: two periods, and a fiscal year's record holds one (BUG-341). Over the cached filings no full-year flow end lies 8 to
#: 90 days from its fiscal-year key's main one (13 lie 1-7 days off, 13 over 90).
_SAME_PERIOD_DAYS = 7

# Forms that carry quarterly and annual statement facts. A foreign issuer's annual
# report (20-F, 40-F) counts as annual; its 6-K interim reports aren't read.
_QUARTERLY_FORMS = {"10-Q", "10-Q/A", "10-K", "10-K/A"}
_ANNUAL_FORMS = {"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"}
#: Forms of filers reporting as foreign private issuers.
_FOREIGN_FORMS = {"20-F", "20-F/A", "40-F", "40-F/A", "6-K"}
_FRAME_YEAR_RE = re.compile(r"CY(\d{4})")
_FRAME_QUARTER_RE = re.compile(r"^CY(\d{4})Q(\d)")
#: Fields reported in dollars: a filer reporting in another currency resolves none.
_DOLLAR_FIELDS = frozenset(f.key for f in CANONICAL_FIELDS if f.xbrl_unit.startswith("USD"))
_FIELDS = {f.key: f for f in CANONICAL_FIELDS}


#: Net income's tag for the figure basic EPS divides: after preferred dividends and participating securities.
_TO_COMMON = "NetIncomeLossAvailableToCommonStockholdersBasic"
#: The (EPS, weighted count) pairs a filing's figure for common is checked with, basic first (its own).
_EPS_PAIRS = (("eps_basic", "weighted_avg_shares_basic"), ("eps_diluted", "weighted_avg_shares_diluted"))
#: The per-share figures a derived quarter takes from its own 3-month fact where the two agree within the rounding of
#: the year-to-date figures differenced: they are one figure, and the difference carries the halves' rounding (C's
#: Q3 2026 nine months less six, 2.86, for its 10-Q's 2.85; BUG-335).
_OWN_QUARTER_EPS = frozenset(key for key, _count in _EPS_PAIRS)
#: Two year-to-date figures rounded to the cent differ from the quarter's own by up to a cent and a half.
_EPS_ROUNDING = 0.015 + 1e-9


def _fact_key(entry: Dict[str, Any]) -> Tuple[Any, Any, Any]:
    """A fact's filing and span: what one filing says for one period."""
    return entry.get("accn"), entry.get("start"), entry.get("end")


def _eps_gap(figure: float, eps: float, count: float) -> float:
    """How far *count*, on the power of 1000 nearest (share_scale's), is from *figure* / *eps*: inf where they
    differ in sign or there's nothing to divide."""
    if not eps or count <= 0 or figure / eps <= 0:
        return math.inf
    implied = figure / eps
    return min(abs(count * scale / implied - 1.0) for scale in _SCALES)


def _by_fact(us_gaap: Dict[str, Any], key: str, tags: Iterable[str]) -> Dict[Tuple[Any, Any, Any], float]:
    """Each filing's figure for each period under *key*'s first of *tags* that has one."""
    values: Dict[Tuple[Any, Any, Any], float] = {}
    for tag in tags:
        for entry in us_gaap.get(tag, {}).get("units", {}).get(_FIELDS[key].xbrl_unit, []):
            if isinstance(entry.get("val"), (int, float)) and entry.get("start"):
                values.setdefault(_fact_key(entry), float(entry["val"]))
    return values


def _eps_pairs(us_gaap: Dict[str, Any]) -> List[Tuple[Dict[Tuple[Any, Any, Any], float],
                                                     Dict[Tuple[Any, Any, Any], float]]]:
    """Each filing's EPS and weighted count for each period, as ``_EPS_PAIRS`` pairs them."""
    return [(_by_fact(us_gaap, eps, _FIELDS[eps].tags), _by_fact(us_gaap, count, _FIELDS[count].tags))
            for eps, count in _EPS_PAIRS]


#: The field of net income to common alone, which the valuation history's P/E divides by (Q16).
_TO_COMMON_FIELD = "net_income_to_common"
#: An EPS filed to the cent checks a figure only from this size: a smaller one is 5% off or more by its rounding alone
#: (MCHP's nine months to 2025-12-31: $2.4M to common, EPS $0.00; Ford's FY2019 $47M at $0.01).
_MIN_CHECKING_EPS = 0.10


def _to_common_contradicted(us_gaap: Dict[str, Any]) -> FrozenSet[Tuple[str, str, Any]]:
    """The to-common figures, as ``("net_income_to_common", tag, (accn, start, end))``, that their own filing's EPS x
    count contradicts (Q16): the field of their own doesn't read them at all.

    The test is BUG-252's (``_to_common_set_aside``): its basic pair, else its diluted, more than share_scale's 10%
    from the figure, a count on its power of 1000. Net income ranks such a figure last only where another tag is the
    EPS's figure; this field has no other tag, and a figure that isn't the one EPS divides isn't to common: EG's
    FY2016-20 $792.4M ... where their EPS make $985.7M .... A filing without EPS for the period, or with one under
    _MIN_CHECKING_EPS, can't contradict it.
    """
    figures = _by_fact(us_gaap, "net_income", (_TO_COMMON,))
    if not figures:
        return frozenset()
    pairs = _eps_pairs(us_gaap)
    unread: Set[Tuple[str, str, Any]] = set()
    for key, figure in figures.items():
        pair = next(((eps[key], counts[key]) for eps, counts in pairs if key in eps and key in counts), None)
        if pair is not None and abs(pair[0]) >= _MIN_CHECKING_EPS and _eps_gap(figure, *pair) > _SCALE_TOLERANCE:
            unread.add((_TO_COMMON_FIELD, _TO_COMMON, key))
    return frozenset(unread)


#: A bank's revenue is its net interest income plus its noninterest income (``derived_fields._bank_revenue``); a revenue
#: figure under this share of the two is a part of it (BUG-328). Over the cached filings every figure under it is a
#: contract-revenue part (the highest 0.776 of the two); the lowest total is 0.90 (STT's Q3 2023).
_BANK_REVENUE_SHARE = 0.8


def _bank_revenue_parts(us_gaap: Dict[str, Any]) -> FrozenSet[Tuple[str, str, Any]]:
    """The revenue figures, as ``("revenue", tag, (accn, start, end))``, that are a part of a bank's revenue: under
    0.8 of the net interest income plus the noninterest income their own filing tags for the period (BUG-328).
    Revenue doesn't read them, so the year or quarter takes the two's sum (``derived_fields._bank_revenue``), as
    the filer's other periods do: FITB's FY2016-23 10-Ks tag the contract revenue of a part of its noninterest
    income, $0.55-0.60B, beside net interest income and noninterest income of $6.3-8.7B together (RF's $58-104M,
    HBAN's and MTB's likewise), and NTRS's 10-Qs only theirs, 0.61-0.68 of the two (BNY's of 2018, 0.70-0.71). The
    sum, not the noninterest income alone: MS's FY2012 revenues of $26.178B, beside
    noninterest income of $26.383B and net interest income of -$0.205B, are its revenue."""
    nii = _by_fact(us_gaap, "net_interest_income", _FIELDS["net_interest_income"].tags)
    noninterest = _by_fact(us_gaap, "noninterest_income", _FIELDS["noninterest_income"].tags)
    parts: Set[Tuple[str, str, Any]] = set()
    for tag in _FIELDS["revenue"].tags:
        for key, figure in _by_fact(us_gaap, "revenue", (tag,)).items():
            if key in nii and key in noninterest and figure < _BANK_REVENUE_SHARE * (nii[key] + noninterest[key]):
                parts.add(("revenue", tag, key))
    return frozenset(parts)


def _revenue_parts_shown(us_gaap: Dict[str, Any]) -> FrozenSet[Tuple[str, str, Any]]:
    """The revenue figures, as ``("revenue", tag, (accn, start, end))``, that their own filing shows are a part of its
    revenue for the period (BUG-392): below, by more than ``_AGREE``, another revenue figure the filing tags for the
    period that its cost of revenue plus gross profit, or its operating income plus operating expenses, add up to.
    Revenue doesn't read them, whatever the gap: NTAP's FY2026 10-K tags `Revenues` of $5.657B for FY2024 beside
    contract revenue of $6.268B, its cost of revenue and gross profit making the second (and its 10-Qs likewise).
    Only below: a larger figure can be a total with revenue outside the gross profit (SNA's and CAT's `Revenues`
    with their financial services revenue, beside net sales). Contract revenue including excise taxes shows nothing
    and is shown nothing, as the tag order alone settles it (``_REVENUE_WITH_TAXES``). One filing's figures alone, so a
    restatement in another filing stays with the tag order (``_revenue_set_aside``), and no record reads a later
    filing's evidence."""
    figures = {tag: _by_fact(us_gaap, "revenue", (tag,)) for tag in _FIELDS["revenue"].tags
               if tag != _REVENUE_WITH_TAXES}
    cost, gross, income, expenses = (_by_fact(us_gaap, key, _FIELDS[key].tags) for key in (
        "cost_of_revenue", "gross_profit", "operating_income", "operating_expenses"))
    parts: Set[Tuple[str, str, Any]] = set()
    for key in set().union(*figures.values()):
        by_tag = {tag: by_key[key] for tag, by_key in figures.items() if key in by_key}
        totals = [a[key] + b[key] for a, b in ((cost, gross), (income, expenses)) if key in a and key in b]
        shown = [value for value in by_tag.values() if any(_agree(value, total) for total in totals)]
        if not shown:
            continue
        revenue = max(shown)
        parts.update(("revenue", tag, key) for tag, value in by_tag.items()
                     if value < revenue and not _agree(value, revenue))
    return frozenset(parts)


#: A cost-of-revenue figure under this share of the cost a part of its period already had (``_stray_costs``) is no
#: cost of the period, nor a part of it that matters (BUG-405). Over the cached filings the figures so below it beside
#: one that isn't are strays at 0.001-0.020 of it (SBAC, CBRE) and parts at 0.13 or more (a product or a service
#: cost beside the other: SLB 0.13-0.87, WM 0.17-0.20, INTU 0.36-0.99, VZ 0.81-0.87), left to the tag order.
_STRAY_COST_SHARE = 0.1


def _stray_costs(us_gaap: Dict[str, Any]) -> FrozenSet[Tuple[str, str, Any]]:
    """The cost-of-revenue figures, as ``("cost_of_revenue", tag, (accn, start, end))``, that are no cost of their
    period (BUG-405): under ``_STRAY_COST_SHARE`` of the cost of revenue a filing of that day or before gives for a
    part of the period from its start (a 10-Q's year to date), which the period's cost holds, where their own filing
    tags, for the period, another cost-of-revenue figure that isn't below it. Cost of revenue doesn't read them, so
    that other figure is: SBAC's 10-Ks of 2012 and 2013 tag `CostOfRevenue` of $0.187-0.192M for FY2009-12 (rank 1)
    beside their cost of revenues of $180.5-279.5M, its 10-Qs' nine months $133.7-190.1M (a gross margin of about
    100%); CBRE's of 2017-19 $40M and $78M for FY2015-16 beside cost of services of $7.08B and $9.12B. Whether such
    a figure is a stray or a part of the cost, the other is the cost within a tenth of what the year had by its 10-Q.
    A larger figure below the part is a part of a cost its filing tags in parts (SLB's cost of sales beside its cost
    of services), and stays with the tag order, as one cost figure alone does: a restatement may make a year's cost
    less than the nine months first reported. A first quarter has no part, so an earlier report of the period itself
    stands in the same way (BUG-408): CBRE's 10-Q of 2017 tags `CostOfRevenue` of $12.4M for the first quarter of
    2016 beside the cost of services of $2,013.6M its 10-Q of 2016 gave it alone, which made the second quarter its
    six months less the stray ($4.255B). A part is read from a filing whose figures for it agree, and none from after
    the period's own filing, so no record reads a later filing's evidence."""
    figures: Dict[Tuple[Any, Any, Any], Dict[str, float]] = defaultdict(dict)
    filed: Dict[Tuple[Any, Any, Any], str] = {}
    for tag in _FIELDS["cost_of_revenue"].tags:
        for entry in us_gaap.get(tag, {}).get("units", {}).get("USD", []):
            if isinstance(entry.get("val"), (int, float)) and entry.get("start") and entry.get("accn"):
                figures[_fact_key(entry)].setdefault(tag, float(entry["val"]))
                filed[_fact_key(entry)] = entry.get("filed") or ""
    parts: Dict[Any, List[Tuple[str, str, str, float]]] = defaultdict(list)  # start -> [(end, filed, accn, figure)]
    for (accn, start, end), by_tag in figures.items():
        values = list(by_tag.values())
        if all(_agree(value, values[0]) for value in values):
            parts[start].append((end, filed[(accn, start, end)], accn, values[0]))
    strays: Set[Tuple[str, str, Any]] = set()
    for key, by_tag in figures.items():
        own, start, end = key
        for shorter in (True, False):  # a part of the period, then another report of the period itself (BUG-408)
            part = max((value for part_end, part_filed, accn, value in parts.get(start, ())
                        if (part_end < end if shorter else part_end == end and accn != own)
                        and part_filed <= filed[key]), default=None)
            if part is None:
                continue
            stray = {tag for tag, value in by_tag.items() if value < _STRAY_COST_SHARE * part}
            if stray and any(value >= part or _agree(value, part) for value in by_tag.values()):
                strays.update(("cost_of_revenue", tag, key) for tag in stray)
    return frozenset(strays)


#: The fields some of whose figures aren't read at all (``_unread``).
_UNREAD_FIELDS = frozenset({_TO_COMMON_FIELD, "revenue", "cost_of_revenue"})


def _unread(unread: FrozenSet[Tuple[str, str, Any]], field: Any, tag: str, entry: Dict[str, Any]) -> bool:
    """Whether *entry*, a fact under *tag*, is one *field* doesn't read (``_to_common_contradicted``,
    ``_bank_revenue_parts``, ``_revenue_parts_shown``, ``_stray_costs``). Net income's set-aside figures
    (``_to_common_set_aside``) are keyed alike: they rank last, and are still read; revenue's (``_revenue_set_aside``)
    are keyed by fiscal year."""
    return field.key in _UNREAD_FIELDS and (field.key, tag, _fact_key(entry)) in unread


def _to_common_set_aside(us_gaap: Dict[str, Any]) -> FrozenSet[Tuple[str, str, Any]]:
    """The to-common figures, as ``("net_income", tag, (accn, start, end))``, that aren't the figure their own
    filing's EPS divides (BUG-252).

    Net income takes that figure where a period has no ``NetIncomeLoss``: by definition basic EPS x the basic
    count, the year's net income less preferred dividends and what participating securities take. One gives way
    where its filing's EPS x count for the period (its basic pair, else its diluted; a count in thousands or
    millions on its power of 1000) is more than share_scale's 10% from it, and within 10% of the same filing's
    figure under a later tag: EG's FY2016-20 10-Ks tag $792.4M ... $262M to common beside ProfitLoss of $996.3M ...
    $514M, which their EPS make (and their 10-Qs likewise); PNC's 10-K of 2021 tags FY2018-20 figures 16-62% below
    its EPS's, L3Harris' of 2019 FY2017's 16% above. A figure after preferred dividends stays (EPS x count makes
    it), and so does one that an EPS rounded near zero checks no figure with (Ford's FY2019 at $0.01).
    """
    field = _FIELDS["net_income"]
    later = field.tags[field.tags.index(_TO_COMMON) + 1:]
    figures = _by_fact(us_gaap, "net_income", (_TO_COMMON,))
    if not figures:
        return frozenset()
    others = [_by_fact(us_gaap, "net_income", (tag,)) for tag in later]
    pairs = _eps_pairs(us_gaap)
    aside: Set[Tuple[str, str, Any]] = set()
    for key, figure in figures.items():
        pair = next(((eps[key], counts[key]) for eps, counts in pairs if key in eps and key in counts), None)
        if pair is None or _eps_gap(figure, *pair) <= _SCALE_TOLERANCE:
            continue
        if any(key in other and _eps_gap(other[key], *pair) <= _SCALE_TOLERANCE for other in others):
            aside.add(("net_income", _TO_COMMON, key))
    return frozenset(aside)


def _ranks_last(set_aside: FrozenSet[Tuple[str, str, Any]], field: Any, tag: str, period: Any,
                entry: Dict[str, Any]) -> bool:
    """Whether *entry*, a fact under *tag* for *period*, ranks after every other tag of *field*: its period's
    figure is set aside (``_revenue_set_aside``) or the fact itself is (``_to_common_set_aside``)."""
    return (field.key, tag, period) in set_aside or (field.key, tag, _fact_key(entry)) in set_aside


def _in_dollars(periods: Iterable[Dict[str, Any]]) -> bool:
    """Whether any period holds a dollar figure, not just share counts."""
    return any(_DOLLAR_FIELDS & period.keys() for period in periods)


def _foreign_filings(us_gaap: Dict[str, Any]) -> Dict[str, str]:
    """The filings (accessions) reported in a currency other than dollars, with it:
    those with no more USD facts than facts in another currency. Such a filing's few
    USD facts are a convenience translation (TSM: 4,624 TWD facts beside 1,010 USD
    ones; BUG-065). Decided filing by filing, since a filer can change its reporting
    currency (the Yandex-to-Nebius path: rubles, then dollars; BUG-077)."""
    counts: Dict[str, Counter] = defaultdict(Counter)
    for tag in us_gaap.values():
        for unit, entries in tag.get("units", {}).items():
            if re.fullmatch(r"[A-Z]{3}", unit):
                for entry in entries:
                    counts[entry.get("accn") or ""][unit] += 1
    foreign = {}
    for accn, by_currency in counts.items():
        others = [(n, currency) for currency, n in by_currency.items() if currency != "USD"]
        if others and by_currency.get("USD", 0) <= max(others)[0]:
            foreign[accn] = max(others)[1]
    return foreign


#: The factors a filing's dollar figures are off by where it lost their scale: figures in thousands or in millions
#: tagged as dollars (``_off_scale_filings``, BUG-454).
_LOST_SCALES = (1.0e3, 1.0e6)
#: The fewest dollar figures a filing shares with other filings that decide whether it lost their scale.
_LOST_SCALE_MIN_SHARED = 10
#: The tags whose figures decide it: the canonical fields' (the figures the records read).
_LOST_SCALE_TAGS = tuple(dict.fromkeys(tag for field in CANONICAL_FIELDS for tag in field.tags))


def _off_scale_filings(us_gaap: Dict[str, Any]) -> FrozenSet[str]:
    """The filings (accessions) whose dollar figures lost their scale: of the dollar figures above or below zero they
    give under a canonical field's tag for a period another filing gives too (at least ``_LOST_SCALE_MIN_SHARED``),
    more than half are another filing's figure over 10^3 or 10^6 and agree with none, two other filings or more so
    giving them (BUG-454). Southwest's 10-Qs of 2011-08-05 and 2011-10-25 tag every dollar figure in millions as
    dollars (the 2010 comparatives too: the half year's operating income 417 for $417M), Kimberly-Clark's of
    2010-05-07 likewise, Atmos Energy's of 2011-02-09 in thousands. One filing alone doesn't say which side lost the
    scale: a filing whose figures were 10^3 too large would make the ones it repeats look so."""
    figures: Dict[Tuple[str, Any, Any], List[Tuple[str, float]]] = defaultdict(list)
    for name in _LOST_SCALE_TAGS:
        for entry in us_gaap.get(name, {}).get("units", {}).get("USD", []):
            val = entry.get("val")
            if isinstance(val, (int, float)) and val != 0:
                figures[(name, entry.get("start"), entry.get("end"))].append((entry.get("accn") or "", val))
    shared: Counter = Counter()
    off: Counter = Counter()
    against: Dict[str, Set[str]] = defaultdict(set)
    least = min(_LOST_SCALES) * (1 - 2 * _AGREE)  # the smallest gap a lost scale makes
    for given in figures.values():
        if len(given) < 2:
            continue
        sizes = [abs(val) for _, val in given]
        if max(sizes) < least * min(sizes):  # no figure is another's over 10^3: none lost its scale
            first = given[0][0]
            if any(accn != first for accn, _ in given):
                shared.update([accn for accn, _ in given])
            continue
        for accn, val in given:
            others = [(filing, other) for filing, other in given if filing != accn]
            if not others:
                continue
            shared[accn] += 1
            if any(_agree(other, val) for _, other in others):
                continue
            larger = {filing for filing, other in others if any(_agree(other, val * k) for k in _LOST_SCALES)}
            if larger:
                off[accn] += 1
                against[accn] |= larger
    return frozenset(accn for accn, n in off.items()
                     if shared[accn] >= _LOST_SCALE_MIN_SHARED and 2 * n > shared[accn] and len(against[accn]) >= 2)


def _dollar_filings(us_gaap: Dict[str, Any]) -> Dict[str, Any]:
    """The filer's facts less those of its filings in another currency (see
    ``_foreign_filings``): a filer that switched to dollars keeps its filings since,
    and one that left dollars its filings before; and less the dollar figures of the filings that lost their scale
    (``_off_scale_filings``)."""
    foreign = _foreign_filings(us_gaap)
    if foreign:
        us_gaap = _without_filings(us_gaap, lambda accn, unit: accn in foreign)
    off_scale = _off_scale_filings(us_gaap)
    if off_scale:
        us_gaap = _without_filings(us_gaap, lambda accn, unit: unit == "USD" and accn in off_scale)
    return us_gaap


def _without_filings(us_gaap: Dict[str, Any], dropped: Callable[[str, str], bool]) -> Dict[str, Any]:
    """*us_gaap* less the facts whose filing (accession) and unit *dropped* names."""
    kept: Dict[str, Any] = {}
    for name, tag in us_gaap.items():
        units = {unit: [e for e in entries if not dropped(e.get("accn") or "", unit)]
                 for unit, entries in tag.get("units", {}).items()}
        units = {unit: entries for unit, entries in units.items() if entries}
        if units:
            kept[name] = {**tag, "units": units}
    return kept


#: Temporary equity, between liabilities and equity, which no canonical field holds: redeemable non-controlling
#: interests and redeemable preferred stock (SPGI's $4.917B of redeemable interests at 2025-12-31, WDC's $0.876B
#: convertible preferred at 2023-06-30). Its total with the interests, else the parent's part and the interests' (their
#: total, else their parts); ``temporary_equity``.
_TEMPORARY_EQUITY_TOTAL = ("TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterests",)
_TEMPORARY_EQUITY_PARENT = ("TemporaryEquityCarryingAmountAttributableToParent", "TemporaryEquityCarryingAmount")
_TEMPORARY_EQUITY_NCI = ("RedeemableNoncontrollingInterestEquityCarryingAmount",
                         "TemporaryEquityCarryingAmountAttributableToNoncontrollingInterest")
_TEMPORARY_EQUITY_NCI_PARTS = ("RedeemableNoncontrollingInterestEquityCommonCarryingAmount",
                               "RedeemableNoncontrollingInterestEquityPreferredCarryingAmount",
                               "RedeemableNoncontrollingInterestEquityOtherCarryingAmount")
_TEMPORARY_EQUITY_TAGS = (_TEMPORARY_EQUITY_TOTAL + _TEMPORARY_EQUITY_PARENT + _TEMPORARY_EQUITY_NCI
                          + _TEMPORARY_EQUITY_NCI_PARTS)


def temporary_equity(figure: Callable[[Tuple[str, ...]], Optional[float]]) -> float:
    """The temporary equity a balance sheet gives (0.0 for none), *figure* giving its figure under the first of some
    tags with one: the total with the redeemable non-controlling interests, else the parent's part plus the interests'
    (their total, else their parts). One figure tagged as both parts is one figure (KKR's 2023 10-K tags $615M under
    each)."""
    total = figure(_TEMPORARY_EQUITY_TOTAL)
    if total is not None:
        return total
    parent = figure(_TEMPORARY_EQUITY_PARENT)
    interests = figure(_TEMPORARY_EQUITY_NCI)
    if interests is None:
        parts = [part for part in (figure((tag,)) for tag in _TEMPORARY_EQUITY_NCI_PARTS) if part is not None]
        interests = sum(parts) if parts else None
    if parent is not None and parent == interests:
        return parent
    return (parent or 0.0) + (interests or 0.0)


#: minority_interest's tag, the two equities the non-controlling interests are the difference of, and the balance
#: sheet's figures that prove the difference (BUG-063): its total (else its total assets) and its liabilities.
_NCI = "MinorityInterest"
_PARENT_EQUITY = "StockholdersEquity"
_EQUITY_WITH_NCI = "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"
_NCI_PROOF = ("LiabilitiesAndStockholdersEquity", "Assets", "Liabilities") + _TEMPORARY_EQUITY_TAGS
#: The share of the balance sheet's total its liabilities, equity with the interests and temporary equity may miss it
#: by and still prove the interests (where they miss it by less than the figures without them do).
_NCI_CLOSE = 0.01


def _noncontrolling_interest_derived(us_gaap: Dict[str, Any]) -> Dict[str, Any]:
    """*us_gaap* with a MinorityInterest fact, the equity including the non-controlling interests less the parent's
    equity, for each annual report and balance-sheet date it gives both on, where they differ, it tags no
    MinorityInterest on that date, and its balance sheet closes with them: its liabilities, that equity and its
    temporary equity (``temporary_equity``) make its total within ``_NCI_CLOSE``, nearer than with the parent's equity
    (BUG-063). A filer that tags its interests in parts (BX: $6.155B and $4.326B at 2024-12-31; BXP, EXR, MAA) or under
    no tag minority_interest read left it empty, and the balance sheet missed assets = liabilities + equity + NCI by
    them. The equity with the interests is often tagged for another figure (Agilent's -$226M at 2025-10-31 beside its
    $6.741B equity; JPM's FY2010 10-K, its 2009 equity before a restatement beside the restated one), which the balance
    sheet doesn't close with, or closes with less nearly than without; one that tags no liabilities proves nothing and
    gets none. A 10-Q's parent equity can be another figure too, which its equity with the interests then closes the
    balance sheet beside (Teledyne's 10-Qs of 2016-17: -$0.4B beside $1.3B), so a 10-Q's figures make none. Every
    figure is the filing's, so the fact is too (its accession and filing day): each vintage and as-of record reads it
    as filed."""
    def facts(tag: str) -> List[Dict[str, Any]]:
        return [entry for entry in us_gaap.get(tag, {}).get("units", {}).get("USD", []) if not entry.get("start")]

    tagged = {(entry.get("accn"), entry.get("end")) for entry in facts(_NCI)}
    filed: Dict[str, Dict[Tuple[Any, Any], Any]] = {
        tag: {(entry.get("accn"), entry.get("end")): entry.get("val") for entry in facts(tag)}
        for tag in (_PARENT_EQUITY,) + _NCI_PROOF}
    derived: Dict[Tuple[Any, Any], Dict[str, Any]] = {}
    for entry in facts(_EQUITY_WITH_NCI):
        key = (entry.get("accn"), entry.get("end"))
        if not key[0] or key in tagged or entry.get("form") not in _ANNUAL_FORMS:
            continue

        def figure(tags: Tuple[str, ...]) -> Optional[float]:
            return next((float(filed[tag][key]) for tag in tags if isinstance(filed[tag].get(key), (int, float))),
                        None)

        total, own = entry.get("val"), figure((_PARENT_EQUITY,))
        sheet, liabilities = figure(_NCI_PROOF[:2]), figure(_NCI_PROOF[2:3])
        if not isinstance(total, (int, float)) or own is None or total == own or not sheet or liabilities is None:
            continue
        missed = sheet - liabilities - total - temporary_equity(figure)  # with the interests; without: + them
        if abs(missed) > _NCI_CLOSE * abs(sheet) or abs(missed) >= abs(missed + total - own):
            continue
        derived[key] = {**{k: v for k, v in entry.items() if k != "frame"}, "val": total - own}
    if not derived:
        return us_gaap
    body = us_gaap.get(_NCI, {})
    units = body.get("units", {})
    return {**us_gaap, _NCI: {**body, "units": {**units, "USD": units.get("USD", []) + list(derived.values())}}}


#: A cost of revenue filed in two parts, the cost of goods and the cost of services (``_cost_parts_summed``), and the
#: revenue parts whose costs they are.
_COST_PARTS = ("CostOfGoodsSold", "CostOfServices")
#: The mark on a cost fact made the sum of the two parts, and the source tag of the figure read from one (BUG-435): the
#: codebase's "derived:" family, as a year-to-date difference's ("derived:ytd_diff") and a D&A spread's.
_SUMMED = "_summed"
_SUMMED_TAG = "derived:cost_parts_summed"
_REVENUE_PARTS = ("SalesRevenueGoodsNet", "SalesRevenueServicesNet")
#: The cost of revenue's whole, which a filing that tags it beside the parts gives as filed.
_COST_WHOLES = ("CostOfRevenue", "CostOfGoodsAndServicesSold")


def _cost_parts_summed(us_gaap: Dict[str, Any]) -> Dict[str, Any]:
    """*us_gaap* with the cost of goods and the cost of services a filing tags for a period, beside no whole cost of
    revenue (``_COST_WHOLES``), each made their sum where the filing's income statement shows them as its cost of
    revenue: a revenue figure it tags for the period less its gross profit is the sum (within ``_AGREE``), or, where it
    tags no gross profit, its goods and its services revenue make a revenue figure it tags (BUG-407). Read by the tag
    order, the cost of goods alone was the cost of revenue: INTU's 10-K of 2015 tags a product cost of $139M beside a
    service cost of $556M, its product and service revenue making its $4.192B (a gross margin of 96.7% for 83.4%); WM,
    SLB, VZ, HAL, NOC, RTX and others likewise, until their filings of 2018 tag the whole. A gross profit that is
    revenue less another figure leaves them as filed (AXON's 10-K of 2013: its cost of products sold, $47.0M, holds its
    $3.9M of services). Parts beside revenue they don't make (DE's net sales and services beside its finance income),
    whose costs needn't be the cost of revenue, and parts a filing's statement can't judge (no gross profit or revenue
    parts beside a revenue figure: a 10-K's quarterly note, a later report's comparative column) are summed where a
    filing of that day or before proves the same period's two lines, and their sum is that filing's (BUG-432: FISV's
    10-Ks repeat each first quarter's costs without the proof, and its second quarters were the summed half-year less a
    goods-only first quarter; NOC's 10-Qs of 2012 split 2011's same sum anew between the two). A period no filing of
    that day or before proved is summed where one proved another period of its year, a rung of its ladder (the same
    start): RTX's 10-Qs of 2010 give the half year and nine months of 2009 beside revenue with other income, its 10-Q
    of 2010-04-26 proved the first quarter, and its second quarter differenced a goods-only half year less a summed
    first quarter (BUG-438). Parts of zero prove nothing (BKR's 10-Q of 2017-07-28). Else they stay as filed.
    No filing reads a later filing's evidence, so each view reads each filing's figure as of its day."""
    filed: Dict[Tuple[Any, Any, Any], str] = {}

    def tagged(tags: Iterable[str]) -> Dict[Tuple[Any, Any, Any], List[float]]:
        figures: Dict[Tuple[Any, Any, Any], List[float]] = defaultdict(list)
        for tag in tags:
            for entry in us_gaap.get(tag, {}).get("units", {}).get("USD", []):
                if isinstance(entry.get("val"), (int, float)) and entry.get("start") and entry.get("accn"):
                    figures[_fact_key(entry)].append(float(entry["val"]))
                    filed.setdefault(_fact_key(entry), entry.get("filed") or "")
        return figures

    goods, services = (tagged((tag,)) for tag in _COST_PARTS)
    wholes, gross = tagged(_COST_WHOLES), tagged(_FIELDS["gross_profit"].tags)
    revenues = tagged(tag for tag in _FIELDS["revenue"].tags if tag not in _REVENUE_PARTS)
    goods_revenue, services_revenue = (tagged((tag,)) for tag in _REVENUE_PARTS)
    sums: Dict[Tuple[Any, Any, Any], float] = {}
    unjudged: List[Tuple[Any, Any, Any]] = []
    proofs: Dict[Tuple[Any, Any], List[Tuple[str, float]]] = defaultdict(list)
    for key in (goods.keys() & services.keys()) - wholes.keys():
        total = goods[key][0] + services[key][0]
        if key in gross and key in revenues:
            shown = any(_agree(revenue - profit, total) for revenue in revenues[key] for profit in gross[key])
            if not shown:
                continue  # its gross profit shows them otherwise
        else:
            shown = any(_agree(part + other, revenue) for part in goods_revenue.get(key, ())
                        for other in services_revenue.get(key, ()) for revenue in revenues.get(key, ()))
        if shown:
            sums[key] = total
            proofs[key[1:]].append((filed[key], total))
        else:
            unjudged.append(key)
    years: Dict[Any, List[str]] = defaultdict(list)  # the days a filing proved a period of a year (its start)
    for (start, _end), proved in proofs.items():
        years[start].extend(day for day, total in proved if total)
    for key in unjudged:
        total = goods[key][0] + services[key][0]
        same = [proven for day, proven in proofs.get(key[1:], ()) if day <= filed[key] and proven]
        if any(_agree(total, proven) for proven in same) or (
                not same and any(day <= filed[key] for day in years.get(key[1], ()))):
            sums[key] = total
    if not sums:
        return us_gaap
    summed = dict(us_gaap)
    for tag in _COST_PARTS:
        units = us_gaap[tag]["units"]
        summed[tag] = {**us_gaap[tag], "units": {**units, "USD": [
            {**entry, "val": sums[_fact_key(entry)], _SUMMED: True} if _fact_key(entry) in sums else entry
            for entry in units["USD"]]}}
    return summed


def _mark_summed_costs(us_gaap: Dict[str, Any], periods: Iterable[Dict[str, Any]]) -> None:
    """Name a cost of revenue ``_cost_parts_summed`` made the sum of two parts, in the period's ``_source_tags``
    (``_SUMMED_TAG``), where its figure is the one such a fact gives for the period's end (and the filing its
    ``_source_filings`` names, where it names one): the tag alone said the cost of goods (BUG-435), in the annual
    record, each filing's view and the quarters (a year's first quarter read from its own 3-month fact, BUG-440).
    Last, after every step that reads the tag (a repair, ``_read_together``)."""
    for period in periods:
        tags, value = period.get("_source_tags") or {}, period.get("cost_of_revenue")
        tag = tags.get("cost_of_revenue")
        if tag not in _COST_PARTS or not isinstance(value, (int, float)):
            continue
        accn = (period.get("_source_filings", {}).get("cost_of_revenue") or {}).get("accn")
        for entry in us_gaap.get(tag, {}).get("units", {}).get("USD", []):
            if (entry.get(_SUMMED) and entry.get("end") == period.get("period_end")
                    and (not accn or entry.get("accn") == accn)
                    and isinstance(entry.get("val"), (int, float)) and abs(entry["val"]) == abs(value)):
                tags["cost_of_revenue"] = _SUMMED_TAG
                break


#: The mark on a DebtCurrent fact ``_current_debt_combined`` made of a filing's borrowings and current maturities, and
#: the source tag of a short-term debt read from one (BUG-268): no filing tagged that figure DebtCurrent.
_COMBINED = "_combined"
_COMBINED_TAG = "derived:debt_combined"
#: The mark on a CommercialPaper fact a view stated for a filing from an earlier annual report's paper
#: (``_current_debt_set_aside``, BUG-256): the filing that report is, as ``_filing_of`` names it.
_PAPER_FROM = "_paper_from"
#: The mark on a fact ``_current_debt_lines`` placed under a concept short-term debt reads, and the
#: source tag a short-term debt read from it names (BUG-450): the concept the filing tagged the line under (XYZ's
#: OtherLongTermDebtCurrent), or ``_LINES_SUMMED_TAG`` for converts placed with the maturities beside them summed
#: (CRM's FY2014 10-K), a figure no filing tagged.
_PLACED_FROM = "_placed_from"
_LINES_SUMMED_TAG = "derived:current_debt_summed"


def _facts_read(us_gaap: Dict[str, Any], tag: str, period: Dict[str, Any], key: str) -> List[Dict[str, Any]]:
    """The facts of *tag* the period's figure of *key* can be read from: on the period's end, in the filing its
    ``_source_filings`` names (any, naming none), of the figure's size."""
    value, end = period.get(key), period.get("period_end")
    accn = ((period.get("_source_filings") or {}).get(key) or {}).get("accn")
    return [e for e in us_gaap.get(tag, {}).get("units", {}).get("USD", [])
            if e.get("end") == end and (not accn or e.get("accn") == accn)
            and isinstance(e.get("val"), (int, float)) and isinstance(value, (int, float))
            and abs(e["val"]) == abs(value)]


def _mark_combined_debt(us_gaap: Dict[str, Any], periods: Iterable[Dict[str, Any]]) -> None:
    """Say in the periods' provenance how two figures were made (BUG-268), where the figure read is the one such a
    fact gives for the period's end: a short-term debt that is a combined DebtCurrent fact (``_current_debt_combined``)
    names ``_COMBINED_TAG`` in ``_source_tags``, not DebtCurrent, which no filing tagged; one that is a line
    ``_current_debt_lines`` placed names what its mark says (``_PLACED_FROM``: the concept the filing tagged, or
    ``_LINES_SUMMED_TAG``), not the concept it was placed as (BUG-450); and a commercial paper
    that is a stated fact (``_PAPER_FROM``) names in ``_source_filings`` the earlier annual report whose paper it is,
    not the later filing that shows no paper of its own, so the as-of view's ``carried_from`` names it. Values are
    untouched. Last, after every step that reads the tag, as ``_mark_summed_costs`` (``_short_term_debt_lines`` reads
    the annual record's tag by its own name: ``_real_tag``)."""
    for period in periods:
        tags, filings, end = period.get("_source_tags") or {}, period.get("_source_filings") or {}, period.get(
            "period_end")
        value = period.get("short_term_debt")
        if tags.get("short_term_debt") == "DebtCurrent" and isinstance(value, (int, float)):
            same = _facts_read(us_gaap, "DebtCurrent", period, "short_term_debt")
            if same and all(e.get(_COMBINED) for e in same):
                tags["short_term_debt"] = _COMBINED_TAG
        if tags.get("short_term_debt") and isinstance(value, (int, float)):  # only placed facts carry the mark
            marks = {e.get(_PLACED_FROM) for e in _facts_read(us_gaap, tags["short_term_debt"], period,
                                                                "short_term_debt")}
            if len(marks) == 1 and None not in marks:  # every such fact placed, from one line
                tags["short_term_debt"] = marks.pop()
        value = period.get("commercial_paper")
        source = filings.get("commercial_paper")
        if source and isinstance(value, (int, float)):
            for e in us_gaap.get("CommercialPaper", {}).get("units", {}).get("USD", []):
                if (e.get(_PAPER_FROM) and e.get("end") == end and e.get("accn") == source.get("accn")
                        and isinstance(e.get("val"), (int, float)) and e["val"] == value):
                    filings["commercial_paper"] = dict(e[_PAPER_FROM])
                    break


def _real_tag(tag: str) -> str:
    """The us-gaap tag a short-term debt's source tag reads from: ``_COMBINED_TAG``'s facts are DebtCurrent's, and a
    line ``_current_debt_lines`` placed (``_PLACED_FROM``) is read as the concept it was placed as (BUG-450)."""
    if tag in _BORROWING_LINES + (_BORROWINGS_SUMMED,):
        return "ShortTermBorrowings"
    if tag in _MATURITY_LINES + (_LINES_SUMMED_TAG,):
        return "LongTermDebtCurrent"
    return "DebtCurrent" if tag == _COMBINED_TAG else tag


#: The direct cost lines an income statement can show beside its cost of revenue, each the cost of a part of its
#: revenue, and each group's first tag with a figure counts (``_cost_lines_in_cost_of_revenue``): managed care's
#: medical costs, net of reinsurance (the gross figure is before it), the cost of its premiums (BUG-397); a lessor's
#: direct costs of its leased property, the cost of its rental revenue (BUG-400).
_COST_LINES = (("PolicyholderBenefitsAndClaimsIncurredNet", "PolicyholderBenefitsAndClaimsIncurredHealthCare"),
               ("DirectCostsOfLeasedAndRentedPropertyOrEquipment",))
#: An income statement's total costs, which its revenue less makes its operating income, or its income before taxes
#: where interest expense is among them.
_COSTS_TOTALS = ("CostsAndExpenses", "BenefitsLossesAndExpenses")


def _cost_lines_in_cost_of_revenue(us_gaap: Dict[str, Any]) -> Dict[str, Any]:
    """*us_gaap* with each cost-of-revenue fact holding the direct cost lines (``_COST_LINES``) its filing tags for
    its period, where the filing's income statement shows them beside it: its total costs for the period
    (``_COSTS_TOTALS``), which a revenue figure it tags for the period less makes its operating income or its
    pre-tax income (within ``_AGREE``), hold the cost of revenue and the lines together, and the cost of revenue is
    one figure. UNH's 10-K for 2025 tags its cost of products sold ($50.655B) as cost of revenue beside medical costs
    of $313.995B, its total costs of $428.603B holding both ($447.567B of revenue less them its $18.964B of earnings
    from operations), so its gross margin read 88.7% for 18.5% (BUG-397; Yahoo's 20.0%). CCI's 10-K for 2025 tags
    its services cost ($0.113B) beside its site rental costs of operations ($0.992B), in costs and expenses of
    $2.189B (BUG-400). The total shows only that the cost of revenue and the lines fit in it together, not that the
    cost leaves them out: a cost that already holds them is left as filed where it makes more than the total with
    them again (the lines larger than the total's other costs), or where the filing's own gross profit for the
    period is its revenue less the cost alone (BUG-401); one that holds them, fits the total with them again and
    comes with no gross profit is summed all the same (CCI's 10-K of 2024 would be, without the services cost it
    tags too). A cost of revenue is left as filed where the filing tags two cost figures (CCI's 10-K of 2023 its
    services cost of $0.448B beside its whole cost of operations, $1.927B, for 2020), either of which may hold
    them. Every figure is the filing's, so each view reads each filing's figure as
    summed or not: the annual record, the quarters, each vintage and as-of record; a quarter the ladder takes as the
    difference of two filings' figures can so pair a sum with a cost left as filed."""
    def tagged(tags: Iterable[str]) -> Dict[Tuple[Any, Any, Any], List[float]]:
        figures: Dict[Tuple[Any, Any, Any], List[float]] = defaultdict(list)
        for tag in tags:
            for entry in us_gaap.get(tag, {}).get("units", {}).get("USD", []):
                if isinstance(entry.get("val"), (int, float)) and entry.get("start") and entry.get("accn"):
                    figures[_fact_key(entry)].append(float(entry["val"]))
        return figures

    def first(tags: Tuple[str, ...]) -> Dict[Tuple[Any, Any, Any], float]:
        by_key: Dict[Tuple[Any, Any, Any], float] = {}
        for tag in tags:
            for key, figures in tagged((tag,)).items():
                by_key.setdefault(key, figures[0])
        return by_key

    cost_tags = _FIELDS["cost_of_revenue"].tags
    costs, totals = tagged(cost_tags), tagged(_COSTS_TOTALS)
    revenues = tagged(_FIELDS["revenue"].tags)
    incomes = tagged(_FIELDS["operating_income"].tags + _FIELDS["pretax_income"].tags)
    gross = tagged(_FIELDS["gross_profit"].tags)
    lines = [first(group) for group in _COST_LINES]
    added: Dict[Tuple[Any, Any, Any], float] = {}
    for key, figures in costs.items():
        if any(not _agree(figure, figures[0]) for figure in figures):
            continue
        if any(_agree(revenue - figures[0], profit) for revenue in revenues.get(key, ())
               for profit in gross.get(key, ())):
            continue  # the filing's own gross profit is its revenue less the cost alone: the cost holds the lines
        extra = sum(line[key] for line in lines if line.get(key, 0.0) > 0)
        with_lines = figures[0] + extra
        if extra and any((with_lines <= total or _agree(with_lines, total))
                         and any(_agree(revenue - total, income) for revenue in revenues.get(key, ())
                                 for income in incomes.get(key, ()))
                         for total in totals.get(key, ())):
            added[key] = extra
    if not added:
        return us_gaap
    summed = dict(us_gaap)
    for tag in cost_tags:
        units = us_gaap.get(tag, {}).get("units", {})
        if "USD" in units:
            summed[tag] = {**us_gaap[tag], "units": {**units, "USD": [
                {**entry, "val": entry["val"] + added[_fact_key(entry)]}
                if _fact_key(entry) in added and isinstance(entry.get("val"), (int, float)) else entry
                for entry in units["USD"]]}}
    return summed


def _net_outflows_as_paid(us_gaap: Dict[str, Any]) -> Dict[str, Any]:
    """*us_gaap* with its net outflows (``SIGN_NET``: acquisitions, net of the cash acquired)
    as paid: positive a payment, negative cash brought in, as the taxonomy has them. A filing
    whose gross outflows (capex, dividends, buybacks, debt repaid) are mostly below zero signs
    its outflows negative (LLY's 10-Q filed 2009-10-30, TXN's filed 2009-07-29 and 2009-10-30), and its
    net outflows are turned back.
    Read by size, a net inflow was an outflow: WFC's FY2008 -$11.2B with Wachovia (BUG-127)."""
    votes: Dict[str, int] = defaultdict(int)
    for field in CANONICAL_FIELDS:
        if field.sign != SIGN_ABS:
            continue
        for tag in field.tags:
            for entry in us_gaap.get(tag, {}).get("units", {}).get(field.xbrl_unit, []):
                value = entry.get("val")
                if entry.get("start") and entry.get("accn") and isinstance(value, (int, float)) and value:
                    votes[entry["accn"]] += 1 if value < 0 else -1
    negated = {accn for accn, vote in votes.items() if vote > 0}
    if not negated:
        return us_gaap

    def as_paid(entry: Dict[str, Any]) -> Dict[str, Any]:
        value = entry.get("val")
        if entry.get("accn") in negated and isinstance(value, (int, float)) and value:
            return {**entry, "val": -value}
        return entry

    turned = dict(us_gaap)
    for field in CANONICAL_FIELDS:
        if field.sign != SIGN_NET:
            continue
        for tag in field.tags:
            units = us_gaap.get(tag, {}).get("units", {})
            if field.xbrl_unit in units:
                entries = [as_paid(entry) for entry in units[field.xbrl_unit]]
                turned[tag] = {**us_gaap[tag], "units": {**units, field.xbrl_unit: entries}}
    return turned


#: Tags read only on the dates a filing's balance sheet covers, those it tags the balance
#: sheet's total on (a note's total assets can stand at earlier year ends: PH's 2024 10-K at
#: 2022's): a cash flow statement reconciles cash with restricted cash (ASU 2016-18), so the
#: total also stands at each earlier year end the statement covers; and a note's commercial
#: paper on another day isn't the year's (MCO's FY2016 10-K tags $566M at 2017-02-22, which
#: took FY2017 once its year end's paper was set aside; JNJ's 2024-05-15 made a quarter of its
#: own; BUG-143). The cash line with federal funds sold too: AXP's 10-K of 2019 tags FY2015's
#: opening balance with restricted cash, $23.239B for its $22.762B line, and COF's of 2012 a day
#: no balance sheet of it shows, 2011-01-07, which made a quarter of its own (BUG-261).
_BALANCE_SHEET_ONLY = ("CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "CommercialPaper",
                       "CashCashEquivalentsAndFederalFundsSold")
_BALANCE_SHEET_TOTAL = "LiabilitiesAndStockholdersEquity"


def _on_balance_sheet_dates(us_gaap: Dict[str, Any]) -> Dict[str, Any]:
    """*us_gaap* with the ``_BALANCE_SHEET_ONLY`` tags' facts kept on their filing's balance-sheet
    dates. Cash reads the restricted-cash total last, for balance sheets that tag nothing else
    (GE's FY2025; BUG-139); read from a cash flow statement's opening balances too, it made
    cash-only years (DIS's FY2016) and, in the vintages, replaced a balance sheet's own cash in
    a filing's view (PH's FY2022: $0.536B, its 2024 10-K's $6.648B with the Meggitt escrow)."""
    if not any(tag in us_gaap for tag in _BALANCE_SHEET_ONLY):
        return us_gaap
    dates: Dict[str, Set[str]] = defaultdict(set)
    for entry in us_gaap.get(_BALANCE_SHEET_TOTAL, {}).get("units", {}).get("USD", []):
        if entry.get("accn") and entry.get("end"):
            dates[entry["accn"]].add(entry["end"])
    kept = dict(us_gaap)
    for tag in _BALANCE_SHEET_ONLY:
        if tag in us_gaap:
            units = us_gaap[tag].get("units", {})
            kept[tag] = {**us_gaap[tag], "units": {
                unit: [e for e in entries if e.get("end") in dates.get(e.get("accn") or "", ())]
                for unit, entries in units.items()}}
    return kept


#: The figures that date a filing's balance sheet for long-term debt: its total, else its total assets (a filing that
#: tags the total tags it on its balance sheet alone; its total assets can stand in a note at an earlier year end).
_BALANCE_SHEET_DATES = (_BALANCE_SHEET_TOTAL, "Assets")
#: The debt figures read on their filing's balance-sheet dates alone: long-term and short-term debt's (BUG-319,
#: BUG-416).
_DATED_DEBT = _FIELDS["long_term_debt"].tags + _FIELDS["short_term_debt"].tags


def _debt_on_balance_sheet_dates(us_gaap: Dict[str, Any]) -> Dict[str, Any]:
    """*us_gaap* with long-term debt's facts kept on their filing's balance-sheet dates, those it tags
    ``_BALANCE_SHEET_DATES`` on, where it tags either: the dates of its total where it tags one, else of its total
    assets. A note's figure on another day isn't the year's, and took it
    from the balance sheet's line under a tag ranked after it: PSX's FY2015 10-K tags LongTermDebt $1.1B at 2015-03-02
    beside its year end's $8.843B; TGT's 10-K for the year to January 2011 LongTermDebtNoncurrent $1.0B at 2010-07-31,
    which took the year to 2010-01-30 ahead of its $10.643B of unsecured debt there;
    ECHO's FY2023 10-K LongTermDebt $1.98B at 2024-11-30, which took FY2024 from its FY2024 10-K's $25.66B (BUG-319).
    A filing's total assets in a note stand at an earlier year end its balance sheet doesn't show: CHD's FY2023 10-K
    tags them at 2021-12-31 beside LongTermDebtNoncurrent $2.202B there (its 2023 figure), which took FY2021 from the
    $1.611B its own balance sheet shows (BUG-273); so a filing that tags its total is dated by it, and by its total
    assets only days from it (``_SAME_PERIOD_DAYS``: an adoption day's opening balance sheet, CVS's 2019-01-01).
    A filing that tags neither keeps its figures (REG's and MAA's 10-Ks for FY2010-17, whose balance sheets the
    company facts don't carry). Short-term debt's facts likewise (``_DATED_DEBT``): GE's 10-Q for 2015-09-30 tags
    LongTermDebtAndCapitalLeaseObligationsCurrent $2.0B at 2015-10-09 in a note, which made a quarter of its own
    (BUG-416)."""
    found: List[Dict[str, Set[str]]] = []
    for tag in _BALANCE_SHEET_DATES:
        found.append({})
        for entry in us_gaap.get(tag, {}).get("units", {}).get("USD", []):
            if entry.get("accn") and entry.get("end"):
                found[-1].setdefault(entry["accn"], set()).add(entry["end"])
    totals, assets = found
    dates = {accn: totals[accn] | {end for end in ends if any(_same_period(end, day) for day in totals[accn])}
             if accn in totals else ends for accn, ends in assets.items()}
    for accn, ends in totals.items():
        dates.setdefault(accn, ends)
    kept = dict(us_gaap)
    for tag in _DATED_DEBT:
        if tag in us_gaap:
            units = us_gaap[tag].get("units", {})
            kept[tag] = {**us_gaap[tag], "units": {
                unit: [e for e in entries if e.get("accn") not in dates or e.get("end") in dates[e["accn"]]]
                for unit, entries in units.items()}}
    return kept


#: The total with restricted cash, and the cash equivalents cash reads after it, which most filers tag only in a note,
#: as a part of their cash line (``canonical.py``, BUG-161).
_RESTRICTED_CASH = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
_CASH_EQUIVALENTS = "CashEquivalentsAtCarryingValue"
#: What a cash flow statement's total adds to the balance sheet's cash line: restricted cash, and deposits a clearing
#: house counts with it (ICE's margin deposits); not ``Deposits``, a bank's deposit liabilities.
_BESIDE_THE_CASH_LINE = ("Restricted", "DepositsAssets")


def _cash_totals_set_aside(us_gaap: Dict[str, Any]) -> Dict[str, Any]:
    """*us_gaap* less the restricted-cash total a filing tags on a date where it is that filing's cash equivalents
    plus restricted cash (or such deposits) it tags there: the equivalents are then its balance sheet's cash line, and
    the total the cash flow statement's. ICE's 10-Ks for FY2018-22 tag their cash line as the equivalents, beside short-
    and long-term restricted cash and, from FY2021, $82-146B of margin deposits the total adds: read first, the total
    made FY2020-21's cash $83.6B and $148.0B for $0.583B and $0.607B (BUG-161)."""
    totals, equivalents = _by_filing(us_gaap, _RESTRICTED_CASH), _by_filing(us_gaap, _CASH_EQUIVALENTS)
    dates = totals.keys() & equivalents.keys()
    if not dates:
        return us_gaap
    beside: Dict[Tuple[str, str], List[float]] = defaultdict(list)
    for tag in us_gaap:
        if tag.startswith(_BESIDE_THE_CASH_LINE):
            for key, value in _by_filing(us_gaap, tag).items():
                if key in dates:
                    beside[key].append(value)
    aside = {key for key in dates if any(_agree(sum(parts), totals[key] - equivalents[key])
                                         for n in range(1, len(beside[key]) + 1)
                                         for parts in combinations(beside[key], n))}
    if not aside:
        return us_gaap
    body = us_gaap[_RESTRICTED_CASH]
    return {**us_gaap, _RESTRICTED_CASH: {**body, "units": {
        unit: [e for e in entries if (e.get("accn"), e.get("end")) not in aside]
        for unit, entries in body.get("units", {}).items()}}}


#: Cash, which cash reads before the total with restricted cash, and the figures for cash and its equivalents without
#: restricted cash that show a date's cash line apart from it (``_cash_parts_set_aside``).
_CASH = "Cash"
_CASH_LINES = ("CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsAndShortTermInvestments",
               "CashAndCashEquivalentsFairValueDisclosure")


def _cash_parts_set_aside(us_gaap: Dict[str, Any]) -> Dict[str, Any]:
    """*us_gaap* less the Cash a filing tags beside the restricted-cash total where Cash is a part of that total: where
    on one of the filing's dates the total agrees with a figure for cash and its equivalents above Cash (a
    ``_CASH_LINES`` figure, or Cash and the cash equivalents together) that this filing or an earlier one tags there,
    the total holds no restricted cash and is the balance sheet's cash line, and the filing's Cash is set aside on each
    of its dates (one balance sheet tags a line alike in each column). CF's 10-Ks tag the line, $1.614B for FY2024, as
    the total and in the fair-value note, its 10-Qs only as the total, beside a note's $0.168B of Cash; TGT's tag it as
    the total and with its short-term investments, $4.762B for FY2025, beside $0.276B; KLAC's FY2020 10-K tags the total
    its earlier filings tag as CashAndCashEquivalentsAtCarryingValue. Where Cash is the line (ES's, HIG's, PGR's), the
    total adds restricted cash, and no such figure agrees with it (BUG-260)."""
    totals, cash = _by_filing(us_gaap, _RESTRICTED_CASH), _by_filing(us_gaap, _CASH)
    if not totals.keys() & cash.keys():
        return us_gaap
    filed = {e["accn"]: e.get("filed") or "" for tag in (_RESTRICTED_CASH, _CASH)
             for e in us_gaap[tag].get("units", {}).get("USD", []) if e.get("accn")}
    lines = [_by_filing(us_gaap, tag) for tag in _CASH_LINES]
    equivalents = _by_filing(us_gaap, _CASH_EQUIVALENTS)
    shown: Dict[str, List[Tuple[str, float]]] = defaultdict(list)  # each date's lines above Cash, by filing day
    for (accn, end), value in cash.items():
        figures = [line[(accn, end)] for line in lines if (accn, end) in line]
        if equivalents.get((accn, end)):
            figures.append(value + equivalents[(accn, end)])
        shown[end].extend((filed[accn], figure) for figure in figures if figure > value and not _agree(figure, value))
    parts = {accn for (accn, end), total in totals.items()
             if any(day <= filed[accn] and _agree(figure, total) for day, figure in shown.get(end, ()))}
    if not parts:
        return us_gaap
    body = us_gaap[_CASH]
    return {**us_gaap, _CASH: {**body, "units": {
        unit: [e for e in entries if e.get("accn") not in parts] for unit, entries in body.get("units", {}).items()}}}


#: LongTermDebt, a total with the current maturities, and the noncurrent figures long-term debt
#: reads after it (``canonical.py``).
_DEBT_TOTAL = "LongTermDebt"
_DEBT_NONCURRENT = ("LongTermDebtAndCapitalLeaseObligations", "LongTermNotesPayable", "UnsecuredLongTermDebt",
                    "ConvertibleLongTermNotesPayable")


def _by_filing(us_gaap: Dict[str, Any], tag: str) -> Dict[Tuple[str, str], float]:
    """A tag's dollar figures at an instant, by filing and date: ``{(accn, end): value}``."""
    return {(e["accn"], e["end"]): e["val"] for e in us_gaap.get(tag, {}).get("units", {}).get("USD", [])
            if e.get("accn") and e.get("end") and not e.get("start") and isinstance(e.get("val"), (int, float))}


def _noncurrent_debt(us_gaap: Dict[str, Any], tags: Tuple[str, ...] = _DEBT_NONCURRENT) -> Dict[Tuple[str, str], float]:
    """Each filing date's noncurrent long-term debt, its figure under the first of *tags* it tags. A LongTermDebt total
    is weighed against the figures long-term debt reads after it (``_DEBT_NONCURRENT``): a filing that tags
    LongTermDebtNoncurrent reads that before any total. The filer's own total debt is weighed against the figure the
    record reads beside the short-term debt, LongTermDebtNoncurrent first (``_current_debt_combinations``)."""
    noncurrent: Dict[Tuple[str, str], float] = {}
    for tag in reversed(tags):
        noncurrent.update(_by_filing(us_gaap, tag))  # the first tag's figure
    return noncurrent


#: Long-term debt's tags by kind: the noncurrent figures, and the totals (with the current maturities, notes payable
#: in total, or the debt and lease obligations: HST's balance sheet's debt; BUG-331). Two figures of one kind on a date
#: describe one line; one under ``_PART`` of the other is a part of it (``_debt_parts_set_aside``).
_DEBT_KINDS = (("LongTermDebtNoncurrent",) + _DEBT_NONCURRENT,
               (_DEBT_TOTAL, "NotesPayable", "DebtAndCapitalLeaseObligations"))
_PART = 0.5
#: Notes payable are a part of the debt and lease obligations beside them where they fall short of them by more than
#: a lease line: HST's FY2014-15 10-Ks tag NotesPayable on their senior notes ($2.376B for FY2015) beside the balance
#: sheet's debt with the credit facility and the mortgages ($4.017B), over half of it; AFL's notes are its $7.402B
#: line of notes payable and lease obligations (FY2024) less $96M of leases, the same debt (BUG-409).
_PARTS_OF = {("NotesPayable", "DebtAndCapitalLeaseObligations"): 0.95}


def _debt_parts_set_aside(us_gaap: Dict[str, Any]) -> Dict[str, Any]:
    """*us_gaap* less the long-term debt figure a filing tags on a date beside a figure of the same kind
    (``_DEBT_KINDS``) under a tag long-term debt reads after it, more than twice as large: a note's part, or a figure
    mis-scaled, ranked ahead of the balance sheet's line. PHM's 10-Ks for FY2021-25 tag LongTermDebt of $31-77M beside
    the notes payable of their balance sheets, $1.6-2.0B; GNRC's FY2016 10-K LongTermDebtNoncurrent of $1,048,400, its
    $1,048.4M term loan in thousands, beside its $1.007B line (BUG-319). The same figure under the same tag on the date
    in a later filing goes with it, though that filing tags the line no more: BIIB's FY2015 10-K tags
    LongTermDebtAndCapitalLeaseObligations $18.1M beside $6.56B of notes, its FY2016 10-K FY2015's $18.1M alone. Not in
    an earlier filing, whose vintage holds what was known then; nor another figure, which a later filing can restate
    (AXON's FY2024 10-K/A moved its $680M of notes to current debt: noncurrent $0). A noncurrent figure below a total
    is the total less its current maturities, which BUG-141 weighs (``_debt_totals_set_aside``): those stay. HST's
    10-Ks tag LongTermDebt on their credit facility's loans ($0.896B for FY2024) beside the balance sheet's debt,
    DebtAndCapitalLeaseObligations $5.083B: the facility is a part of it (BUG-331); their notes payable, 95% or less of
    it, too (``_PARTS_OF``; BUG-409)."""
    aside: Dict[str, Set[Tuple[str, str]]] = defaultdict(set)
    for kind in _DEBT_KINDS:
        tags = [tag for tag in _FIELDS["long_term_debt"].tags if tag in kind]
        figures = {tag: _by_filing(us_gaap, tag) for tag in tags}
        filed = {e["accn"]: e.get("filed") or "" for tag in tags
                 for e in us_gaap.get(tag, {}).get("units", {}).get("USD", []) if e.get("accn")}
        parts: Dict[Tuple[str, str, float], str] = {}  # (tag, end, figure): the first filing that shows it a part
        for i, tag in enumerate(tags):
            for (accn, end), value in figures[tag].items():
                if any((accn, end) in figures[later]
                       and figures[later][(accn, end)] * _PARTS_OF.get((tag, later), _PART) > value
                       for later in tags[i + 1:]):
                    part = (tag, end, value)
                    parts[part] = min(parts.get(part, filed[accn]), filed[accn])
        for tag in tags:
            for (accn, end), value in figures[tag].items():
                first = parts.get((tag, end, value))
                if first is not None and first <= filed[accn]:
                    aside[tag].add((accn, end))
    if not aside:
        return us_gaap
    out = dict(us_gaap)
    for tag, keys in aside.items():
        units = us_gaap[tag].get("units", {})
        out[tag] = {**us_gaap[tag], "units": {**units, "USD": [
            e for e in units.get("USD", []) if (e.get("accn"), e.get("end")) not in keys]}}
    return out


def _debt_beside_zero(tag: str) -> bool:
    """Whether a figure under *tag* above zero says a filing's long-term debt isn't nil (``_debt_zeros_set_aside``):
    long-term debt's own tags but the totals with current debt, and a noncurrent debt line under a concept long-term
    debt doesn't read (``_line_concept``, ``_noncurrent_concept``); not a lease's."""
    if tag in _FIELDS["long_term_debt"].tags:
        return tag not in (_OWN_TOTAL, _OWN_DEBT_AND_LEASES, _WITH_MATURITIES)
    return _line_concept(tag) and _noncurrent_concept(tag) and "Lease" not in tag


def _current_debt_concept(tag: str) -> bool:
    """Whether *tag* carries a current debt figure: short-term debt's own tags, or a debt line ending "Current"."""
    return tag in _FIELDS["short_term_debt"].tags or (
        tag.endswith("Current") and bool(_DEBT_CONCEPT.search(tag)) and not _NOT_A_LINE.search(tag))


def _debt_zeros_set_aside(us_gaap: Dict[str, Any], view: str) -> Dict[str, Any]:
    """*us_gaap* less the zero a filing tags under one of long-term debt's tags on a date where it tags a noncurrent
    debt figure above zero there (``_debt_beside_zero``) that is none of its current debt figures on the date
    (``_current_debt_concept``, within ``_AGREE``), and a figure above zero under one of long-term debt's tags (not a
    total with current debt) that is none of its filing's current debt figures stands on the date: in a filing of
    the view's records' forms, or in a vintage the zero's own filing. The zero is a line with nothing on it beside the
    debt, or a table's, which ranks ahead of that figure only by its tag. Tesla's FY2013 10-K tags
    LongTermDebtNoncurrent 0 beside its $586.1M of convertible notes (ConvertibleDebtNoncurrent), which its FY2014
    10-K tags as ConvertibleLongTermNotesPayable; Biogen's FY2015 10-K tags 2014's capital leases, none, as
    LongTermDebtAndCapitalLeaseObligations beside its $580.3M of notes (LongTermDebt), which BUG-141 then set aside
    beside the zero; Twilio's 2019 10-Qs tag 2018's LongTermNotesPayable 0 beside its $434.5M of converts, which its
    FY2018 10-K tags as ConvertibleLongTermNotesPayable (BUG-452). Where the figure beside the zero is the filing's
    current debt, the debt is all current and the zero stands (Western Digital's FY2026 LongTermDebt is its $1.052B
    of maturities); so it does where no figure the field reads stands on the date (CoStar's FY2019 10-K tags its
    LongTermDebt 0 beside $133.7M of OtherLongTermDebtNoncurrent), and where its own filing tags nothing beside it,
    which may restate the date (PG&E's later filings move 2019's debt into the liabilities subject to compromise) or
    be another entity's (T-Mobile's after the MetroPCS merger). A known limit: where the figure that stands is a
    LongTermDebt total holding the current maturities and the noncurrent debt is tagged only under a concept the field
    doesn't read (converts as ConvertibleDebtNoncurrent), the total is read beside the maturities, which count twice,
    as BUG-141 sets a total aside only beside a noncurrent figure the field reads (``_debt_totals_set_aside``). No
    cached filer tags that: the records reading a total on a date with such a zero are the zero itself, Biogen's notes
    and Ventas's FY2009 total beside no current debt (BUG-457)."""
    long_term = _FIELDS["long_term_debt"].tags
    forms = _QUARTERLY_FORMS if view == _QUARTERLY_VIEW else _ANNUAL_FORMS
    zeros: Dict[str, Set[Tuple[str, str]]] = defaultdict(set)
    beside: Dict[Tuple[str, str], List[float]] = defaultdict(list)
    read: Dict[Tuple[str, str], List[float]] = defaultdict(list)  # the figures above zero the field reads
    current: Dict[Tuple[str, str], List[float]] = defaultdict(list)
    form: Dict[str, str] = {}
    for tag, body in us_gaap.items():
        for e in body.get("units", {}).get("USD", []) if isinstance(body, dict) else ():
            value, key = e.get("val"), (e.get("accn"), e.get("end"))
            if e.get("start") or not isinstance(value, (int, float)) or not all(key):
                continue
            form[key[0]] = e.get("form") or ""
            if value == 0 and tag in long_term:
                zeros[tag].add(key)
            elif value > 0 and _debt_beside_zero(tag):
                beside[key].append(value)
                if tag in long_term:
                    read[key].append(value)
            elif value > 0 and _current_debt_concept(tag):
                current[key].append(value)

    def not_current(key: Tuple[str, str], value: float) -> bool:  # the debt isn't all current
        return not any(_agree(value, debt) for debt in current[key] + [sum(current[key])])
    standing = {key for key, values in read.items() if any(not_current(key, value) for value in values)}
    dates = {end for accn, end in standing if form[accn] in forms}

    def gives_way(key: Tuple[str, str]) -> bool:
        if not any(not_current(key, value) for value in beside.get(key, ())):
            return False
        return key in standing if view == _VINTAGE_VIEW else key[1] in dates
    aside = {tag: {key for key in keys if gives_way(key)} for tag, keys in zeros.items()}
    aside = {tag: keys for tag, keys in aside.items() if keys}
    if not aside:
        return us_gaap
    out = dict(us_gaap)
    for tag, keys in aside.items():
        units = us_gaap[tag].get("units", {})
        out[tag] = {**us_gaap[tag], "units": {**units, "USD": [
            e for e in units.get("USD", []) if not ((e.get("accn"), e.get("end")) in keys and e.get("val") == 0
                                                    and not e.get("start"))]}}
    return out


#: Concepts a balance sheet's noncurrent debt line can carry that long-term debt doesn't read (Corpay's and KMB's
#: LongTermNotesAndLoans, FICO's SeniorLongTermNotes, ADP's OtherLongTermDebtNoncurrent, JKHY's LongTermLoansPayable;
#: BUG-290); and the principal due within a year in a filing's maturity schedule, the current maturities of a filing
#: that tags them only there (FICO's FY2014: $71M inside its $170M of current debt).
_DEBT_LINES = ("LongTermNotesAndLoans", "SeniorLongTermNotes", "OtherLongTermDebtNoncurrent", "LongTermLoansPayable")
_NEXT_MATURITIES = "LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths"


def _debt_lines(us_gaap: Dict[str, Any], totals: Dict[Tuple[str, str], float],
                read: Set[Tuple[str, str]]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """``{(accn, end): its fact}``: the noncurrent line under a ``_DEBT_LINES`` concept on each filing date with a
    LongTermDebt total and no noncurrent figure long-term debt reads (*read*), the first that makes up the total with a
    current figure of the filing on the date: its DebtCurrent, its current maturities or its maturity schedule's next
    twelve months, within rounding (Corpay's FY2022 $4.723B and $2.314B of maturities, its $7.037B total). A line
    that makes up no total is a part of it (Equinix's FY2024 loans of $0.644B beside $15.334B; BUG-290)."""
    currents = [_by_filing(us_gaap, tag) for tag in ("DebtCurrent",) + _MATURITIES + (_NEXT_MATURITIES,)]
    lines: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for tag in _DEBT_LINES:
        for e in us_gaap.get(tag, {}).get("units", {}).get("USD", []):
            key = (e.get("accn"), e.get("end"))
            if key in lines or key in read or key not in totals or e.get("start") or not isinstance(
                    e.get("val"), (int, float)):
                continue
            if any(figures.get(key, 0) > 0 and _agree(e["val"] + figures[key], totals[key]) for figures in currents):
                lines[key] = e
    return lines


#: How closely a DebtCurrent must equal the noncurrent debt and a current figure together to be their total
#: (``_debt_current_totals_set_aside``): to the rounding of the figures summed, not ``_AGREE``'s 0.5%, within which
#: GOOGL's 2015 short-term debt ($3.225B) is its $1.995B of long-term debt and $1.225B of maturities by chance.
_SUMS_TO = 0.0005


def _debt_current_totals_set_aside(us_gaap: Dict[str, Any]) -> Dict[str, Any]:
    """*us_gaap* less the DebtCurrent a filing tags on a date where it is the noncurrent long-term debt the filing
    tags there and a current figure above zero it tags there (short-term borrowings or current maturities) together,
    within rounding (``_SUMS_TO``): the filer's total debt, which short-term debt would read beside the long-term debt
    it holds. HIG's FY2013 10-K tags $7.126B at 2012-12-31, its $6.806B of long-term debt and $0.320B of
    borrowings (its FY2014 10-K tags 2013's $6.544B as DebtLongtermAndShorttermCombinedAmount); CSCO's 10-Q for
    2011-01-29 $15.241B, $12.152B and $3.089B of maturities; Gartner's FY2011-13 10-Ks (BUG-254). Short-term debt
    then reads the current figure. A DebtCurrent equal to the noncurrent debt alone says nothing of a total."""
    if "DebtCurrent" not in us_gaap:
        return us_gaap
    noncurrent = _noncurrent_debt(us_gaap, ("LongTermDebtNoncurrent",) + _DEBT_NONCURRENT)
    currents = [_by_filing(us_gaap, tag) for tag in ("ShortTermBorrowings",) + _MATURITIES]
    aside = {key for key, value in _by_filing(us_gaap, "DebtCurrent").items()
             if value > 0 and noncurrent.get(key, 0) > 0 and any(
                 figures.get(key, 0) > 0 and abs(noncurrent[key] + figures[key] - value) <= _SUMS_TO * value
                 for figures in currents)}
    if not aside:
        return us_gaap
    units = us_gaap["DebtCurrent"].get("units", {})
    return {**us_gaap, "DebtCurrent": {**us_gaap["DebtCurrent"], "units": {**units, "USD": [
        e for e in units.get("USD", []) if (e.get("accn"), e.get("end")) not in aside]}}}


def _debt_totals_set_aside(us_gaap: Dict[str, Any], view: str) -> Dict[str, Any]:
    """*us_gaap* less the LongTermDebt a filing tags beside a noncurrent figure, where its current
    debt holds the current maturities, so the total would count them twice (BA's FY2025 $53.85B
    beside $8.46B of current debt, where its balance sheet has $45.64B), or where it is below the
    noncurrent figure, a note's narrower one (MU's notes without their finance leases; AMT's
    FY2019 $1.9M against $21.13B). Current debt holds them as DebtCurrent or as the maturities,
    above zero, or as short-term borrowings on the same line (AMT's); otherwise the total keeps
    them, as ABBV's FY2021 $75.96B does $12.48B due within a year (BUG-141). Short-term debt now
    reads the maturities beside the borrowings, or tagged LongTermDebtAndCapitalLeaseObligationsCurrent
    alone (BUG-159: ABBV's $12.48B), so they hold them there too, where the noncurrent figure and the
    current debt make up the total (``_MADE_UP``; EXC's FY2023 notes of $0.2B beside its $41.3B).
    A filing that tags no such figure there, nor LongTermDebtNoncurrent, weighs its noncurrent line under a concept
    long-term debt doesn't read (``_debt_lines``), which stands in the total's place as the date's
    LongTermDebtNoncurrent where the total gives way to it (Corpay's FY2021-25: $4.723B at FY2022, not its $7.037B
    total, which counted the $2.314B of current maturities twice; BUG-290). Outside a vintage the same figure on the
    date in any other filing goes with a total a filing of the view's records' forms sets aside as holding the
    maturities, where its noncurrent figure and current debt make it up (``_AGREE``): TRGP's 2020 10-Qs repeat its
    FY2019 10-K's $7.822B total at 2019-12-31 ($7.440B and $0.370B) without the current debt, which the year-end quarter
    read beside them, and its FY2022 10-K FY2021's $6.597B, which the year read beside $0.150B (BUG-382). Not a total
    the figures beside it don't make up, which a later filing can show to be the balance sheet's line: BIIB's FY2014
    10-K repeats FY2013's $0.592B of notes payable, its FY2013 10-K tagged them beside a $0.568B note and $3.5M of
    current debt; nor one below the noncurrent figure (its FY2016 10-K repeats FY2015's $6.522B without the $6.560B of
    notes). A vintage is its own filing's view, and an as-of snapshot reads the facts known on its day."""
    if _DEBT_TOTAL not in us_gaap:
        return us_gaap
    noncurrent = _noncurrent_debt(us_gaap)
    current, borrowings = _by_filing(us_gaap, "DebtCurrent"), _by_filing(us_gaap, "ShortTermBorrowings")
    maturities = _by_filing(us_gaap, "LongTermDebtCurrent")
    either = _maturities(us_gaap)
    totals = _by_filing(us_gaap, _DEBT_TOTAL)
    lines = _debt_lines(us_gaap, totals, set(noncurrent) | set(_by_filing(us_gaap, "LongTermDebtNoncurrent")))
    noncurrent.update({key: e["val"] for key, e in lines.items()})

    def holds_maturities(key: Tuple[str, str]) -> bool:
        if key in current:
            return current[key] > 0
        if key in borrowings and borrowings[key] > 0 and borrowings[key] == maturities.get(key):
            return True
        if key not in borrowings and maturities.get(key, 0) > 0:
            return True
        return either.get(key, 0) > 0 and (noncurrent[key] + borrowings.get(key, 0) + either[key]
                                           >= (1 - _MADE_UP) * totals[key])

    aside = {key for key, total in totals.items()
             if key in noncurrent and (total < noncurrent[key] or holds_maturities(key))}
    if not aside:
        return us_gaap
    if view != _VINTAGE_VIEW:  # the same total on the date in another filing holds them too (BUG-382)
        forms = _QUARTERLY_FORMS if view == _QUARTERLY_VIEW else _ANNUAL_FORMS
        form = {e.get("accn"): e.get("form") or "" for e in us_gaap[_DEBT_TOTAL].get("units", {}).get("USD", [])}
        figures = {(end, totals[key]) for key in aside for accn, end in (key,) if form.get(accn) in forms and _agree(
            totals[key], noncurrent[key] + max(current.get(key, 0), either.get(key, 0), borrowings.get(key, 0)))}
        aside |= {(accn, end) for (accn, end), value in totals.items() if (end, value) in figures}
    units = us_gaap[_DEBT_TOTAL].get("units", {})
    kept = [e for e in units.get("USD", []) if (e.get("accn"), e.get("end")) not in aside]
    out = {**us_gaap, _DEBT_TOTAL: {**us_gaap[_DEBT_TOTAL], "units": {**units, "USD": kept}}}
    placed = [dict(e) for key, e in sorted(lines.items()) if key in aside]
    if placed:
        body = us_gaap.get("LongTermDebtNoncurrent", {"units": {}})
        ltdnc = body.get("units", {})
        out["LongTermDebtNoncurrent"] = {**body, "units": {**ltdnc, "USD": ltdnc.get("USD", []) + placed}}
    return out


#: Short-term debt a refinancing reclassified to long-term debt (ASC 470-10-45-14).
_REFINANCED = "ShortTermDebtRefinancedAmount"
#: The current maturities of long-term debt: a DebtCurrent below them is a part of the
#: balance sheet's current debt, not its total (IFF's FY2022, PH's FY2023).
_MATURITIES = ("LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent")


def _maturities(us_gaap: Dict[str, Any]) -> Dict[Tuple[str, str], float]:
    """Each filing date's current maturities: the larger of its ``_MATURITIES`` figures."""
    out: Dict[Tuple[str, str], float] = {}
    for tag in _MATURITIES:
        for key, value in _by_filing(us_gaap, tag).items():
            out[key] = max(out.get(key, value), value)
    return out


#: Current debt lines under concepts short-term debt doesn't read: notes and loans payable, a balance sheet's
#: borrowings (CL's, ORCL's FY2009-10, KO's FY2017-19 with its paper); the current part of other or of convertible
#: debt, its current maturities (XYZ's, PNW's, AKAM's and CDNS's converts). KO's 10-Ks since FY2023 tag their
#: borrowings line NotesAndLoansPayable, its paper and other borrowings summed (BUG-415). CME's 10-Ks tag their
#: short-term notes as non-bank loans and notes payable, ADI's 10-Ks their current notes as the current part of
#: unsecured debt, whose noncurrent part long-term debt reads (UnsecuredLongTermDebt; BUG-453).
_BORROWING_LINES = ("NotesAndLoansPayableCurrent", "ShortTermNonBankLoansAndNotesPayable")
_BORROWINGS_SUMMED = "NotesAndLoansPayable"
_MATURITY_LINES = ("OtherLongTermDebtCurrent", "ConvertibleNotesPayableCurrent", "UnsecuredDebtCurrent")
_CONVERTIBLES = ("ConvertibleNotesPayableCurrent", "ConvertibleLongTermNotesPayable", "ConvertibleNotesPayable")


def _current_debt_lines(us_gaap: Dict[str, Any]) -> Dict[str, Any]:
    """*us_gaap* with the current debt lines a filing tags only under concepts short-term debt doesn't read placed as
    the figures it reads, on a balance sheet's date (one the filing tags LiabilitiesCurrent on) where the filing tags
    no DebtCurrent, and each above zero (BUG-415):

    - notes and loans payable (``_BORROWING_LINES``) as ShortTermBorrowings where it tags none, nor a larger
      NotesAndLoansPayable whose current part they are (Corpay's $1.027B for FY2022 of $5.750B, beside the $4.723B of
      long-term notes and loans, inside its $2.314B of current maturities; Equinix's loans), nor larger maturities
      that may hold them, its own or those a filing filed by then tags on the date (Corpay's FY2011 $140M beside
      $420M; its 10-Q's 2010 year end, $12M beside its 10-K's $156M): CL's FY2023 $310M
      beside its $20M of maturities; ORCL's FY2009-10 notes payable and other borrowings; KO's FY2017-19 $13.2B line,
      which holds its paper; and KO's NotesAndLoansPayable since FY2023 where the borrowing parts it tags there
      (``_BORROWING_PARTS``) make it up within rounding (``_SUMS_TO``): FY2024 $1.499B = $1.139B of paper and $0.360B
      of other borrowings;
    - the current part of other or of convertible debt (``_MATURITY_LINES``, the first tagged) as LongTermDebtCurrent
      where it tags no maturities above zero: XYZ's FY2024 $0.999B, AKAM's FY2024 converts of $1.149B. Convertible
      notes beside smaller maturities are a line of their own where they and the noncurrent converts make up the
      converts' total: CRM's FY2014 10-K, $0.542B beside its term loan's $0.030B ($1.589B = $0.542B + $1.047B),
      placed as the two summed, $0.572B in that 10-K's vintage. The annual record reads $0.542B for FY2014, the FY2015
      10-K's column, which tags the converts with no maturities beside them: it tags the $30M term loan as
      LoansPayableToBankCurrent, which isn't read (BUG-449).

    A filing's other ``_MATURITY_LINES`` beside its maturities are often the same line or a part of it (ETN's, STZ's):
    those stay unread. Each placed fact is marked with the source tag a figure read from it names (``_PLACED_FROM``:
    the concept the filing tagged, or ``_LINES_SUMMED_TAG`` for the converts summed; BUG-450). Not a line that is a
    noncurrent figure the filing tags on the date (``_AGREE``): the noncurrent debt tagged as current too (CME's 10-Q
    for 2014-03-31 tags 2013's $2.107B of notes as UnsecuredLongTermDebt and UnsecuredDebtCurrent; BUG-453)."""
    current = _by_filing(us_gaap, "LiabilitiesCurrent")
    if not current or not any(tag in us_gaap for tag in _BORROWING_LINES + (_BORROWINGS_SUMMED,) + _MATURITY_LINES):
        return us_gaap
    total, borrowings = _by_filing(us_gaap, "DebtCurrent"), _by_filing(us_gaap, "ShortTermBorrowings")
    maturities, with_leases = _maturities(us_gaap), _by_filing(us_gaap, _MATURITIES[1])
    parts, summed = [_by_filing(us_gaap, tag) for tag in _BORROWING_PARTS], _by_filing(us_gaap, _BORROWINGS_SUMMED)
    converts = [_by_filing(us_gaap, tag) for tag in _CONVERTIBLES[1:]]
    filed = {e["accn"]: e.get("filed") or "" for tag in _MATURITIES + _BORROWING_LINES
             for e in us_gaap.get(tag, {}).get("units", {}).get("USD", []) if e.get("accn")}
    by_end: Dict[str, List[Tuple[str, float]]] = defaultdict(list)
    for (accn, end), value in maturities.items():
        by_end[end].append((filed[accn], value))

    def known_maturities(key: Tuple[str, str]) -> float:
        # the largest maturities a filing filed by this one tags on its date (a 10-Q's column beside its 10-K's)
        return max([value for day, value in by_end[key[1]] if day <= filed[key[0]]], default=0.0)
    placed: Dict[str, Dict[Tuple[str, str], Dict[str, Any]]] = {"ShortTermBorrowings": {}, "LongTermDebtCurrent": {}}

    noncurrent: Dict[Tuple[str, str], List[float]] = defaultdict(list)
    for tag in ("LongTermDebtNoncurrent",) + _DEBT_NONCURRENT:
        for key, value in _by_filing(us_gaap, tag).items():
            noncurrent[key].append(value)

    def facts(tag: str) -> Iterable[Tuple[Tuple[str, str], Dict[str, Any]]]:
        for e in us_gaap.get(tag, {}).get("units", {}).get("USD", []):
            key = (e.get("accn"), e.get("end"))
            if (key in current and key not in total and not e.get("start") and isinstance(e.get("val"), (int, float))
                    and e["val"] > 0 and not any(_agree(e["val"], figure) for figure in noncurrent.get(key, ()))):
                yield key, e

    for tag in _BORROWING_LINES + (_BORROWINGS_SUMMED,):
        for key, e in facts(tag):
            if key in borrowings or key in placed["ShortTermBorrowings"] or (
                    tag != _BORROWINGS_SUMMED and max(summed.get(key, 0), known_maturities(key)) > e["val"]):
                continue  # the current part of a notes-and-loans total, or within larger maturities (CPAY's)
            if tag != _BORROWINGS_SUMMED or abs(sum(figures.get(key, 0) for figures in parts)
                                                - e["val"]) <= _SUMS_TO * e["val"]:
                placed["ShortTermBorrowings"][key] = {**e, _PLACED_FROM: tag}
    for tag in _MATURITY_LINES:
        for key, e in facts(tag):
            if key not in placed["LongTermDebtCurrent"] and maturities.get(key, 0) <= 0:
                placed["LongTermDebtCurrent"][key] = {**e, _PLACED_FROM: tag}
    for key, e in facts(_CONVERTIBLES[0]):
        if (key not in placed["LongTermDebtCurrent"] and key not in with_leases and maturities.get(key, 0) < e["val"]
                and abs(e["val"] + converts[0].get(key, 0) - converts[1].get(key, 0)) <= _SUMS_TO * e["val"]):
            placed["LongTermDebtCurrent"][key] = {**e, "val": maturities[key] + e["val"]}
            placed["LongTermDebtCurrent"][key][_PLACED_FROM] = _LINES_SUMMED_TAG  # a sum no filing tagged
    out = dict(us_gaap)
    for tag, lines in placed.items():
        if not lines:
            continue
        body = us_gaap.get(tag, {"units": {}})
        units = body.get("units", {})
        out[tag] = {**body, "units": {**units, "USD": [
            e for e in units.get("USD", []) if (e.get("accn"), e.get("end")) not in lines] + [
            dict(e) for _key, e in sorted(lines.items())]}}
    return out


#: How far a short-term total can fall short of the commercial paper it holds: a note can tag
#: the paper at its face value, above its carrying amount (FDX's $750M in $745M of borrowings).
#: The nearest figure below the paper otherwise is 5% short of it (IFF's FY2021, a line of its own).
_PAPER_ROUNDING = 0.02
#: The records the extractions build, each reading a commercial paper fact beside the short-term figure it reads
#: itself on the paper's date (``_current_debt_set_aside``): the annual record, from the annual reports; the
#: quarterly checkpoints, from the 10-Qs and 10-Ks; and each filing's vintage, from that filing (BUG-256, BUG-257).
_ANNUAL_VIEW, _QUARTERLY_VIEW, _VINTAGE_VIEW = "annual", "quarterly", "vintage"


def _current_debt_set_aside(us_gaap: Dict[str, Any], view: str,
                            combined: FrozenSet[Tuple[str, str]] = frozenset()) -> Dict[str, Any]:
    """*us_gaap* less a filing's DebtCurrent on a date where it is the short-term debt before a
    refinancing, and with 0.0 for the CommercialPaper the short-term total on its date holds, as
    the record of *view* reads them.

    CVX's DebtCurrent is its note's short-term debt before the part it reclassifies to long-term
    debt, which its long-term debt then holds: it tags that part ShortTermDebtRefinancedAmount, and
    its balance sheet's short-term debt, DebtCurrent less it, ShortTermBorrowings (FY2024: $12.656B
    less $8.25B, $4.406B; BUG-142). DebtCurrent and ShortTermBorrowings hold the paper, which total
    debt added again (PG's FY2026 $38.98B for $34.14B; BUG-143): held, it reads 0.0, no paper
    outside the short-term figure. The total that holds it is the one the record reads beside it,
    the latest-filed DebtCurrent on the paper's date, else ShortTermBorrowings: the annual reports'
    for the annual record (a later 10-K can show an earlier one's paper inside its borrowings: KO's
    FY2019 $10.0B), the 10-Qs' and 10-Ks' for a quarter (a 10-Q's comparative DebtCurrent can hold a
    10-K's paper: NEE's 2011-12-31; BUG-257), and a vintage's own filing's, as known then (KO's
    FY2019 10-K shows its paper apart; BUG-256). A vintage that shows no short-term figure on the
    date reads its paper beside the latest earlier annual report's (QCOM's FY2016 10-K tags as paper
    the line its FY2015 10-K tags as borrowings), and one that shows a short-term figure but no paper
    states the latest paper an earlier annual report filed there, against its own figure (HON's
    FY2015 10-K, whose borrowings hold its FY2014 10-K's paper: 0.0; AEP's FY2021 10-K, which shows
    only the maturities). A
    DebtCurrent below its filing's current maturities is a part that holds none (IFF's FY2022);
    DebtCurrent is read as filed, before a refinancing sets it aside. The borrowings and maturities
    *combined* into a DebtCurrent for that view's records (``_current_debt_combinations``) are among
    the DebtCurrent figures, held by their borrowings as filed: NEE's FY2012 10-K shows $0 of
    borrowings and $0.808B of maturities at 2011-12-31, after the 10-Qs whose DebtCurrent holds the
    paper, so the year end reads the paper beside that combination (BUG-267). Paper the total is
    smaller than (``_PAPER_ROUNDING``) is still added: a line of its own (AAPL's, beside its term
    debt), above the borrowings (HON's FY2013) or alone (WMB's). Where the record reads no DebtCurrent or borrowings
    on the date, the current maturities of the paper's filing hold it where they are its size or more and the current
    liabilities can't hold the paper beside them and the filing's other lines (``_beside_current_debt``, with its
    other accrued liabilities too: ``_OTHER_ACCRUALS``), but hold the maturities: CAH's FY2017 line of current
    maturities and other borrowings, $1.327B, holds its $855M of paper; PH's 10-Qs' notes payable and long-term debt
    payable within one year, UNP's debt due within one year (BUG-414). WMB's and HD's paper beside their
    maturities stays a line of its own."""
    if _REFINANCED not in us_gaap and "CommercialPaper" not in us_gaap:
        return us_gaap
    current, borrowings = _by_filing(us_gaap, "DebtCurrent"), _by_filing(us_gaap, "ShortTermBorrowings")
    maturities = _maturities(us_gaap)
    # the part refinanced as an instant on the date or a period ending on it (CVX tags the year's)
    refinanced = {(e["accn"], e["end"]): e["val"] for e in us_gaap.get(_REFINANCED, {}).get("units", {}).get("USD", [])
                  if e.get("accn") and e.get("end") and isinstance(e.get("val"), (int, float))}
    before = {key for key, debt in current.items() if refinanced.get(key, 0) > 0 and key in borrowings
              and _agree(debt - refinanced[key], borrowings[key])}
    # each filing's form and filing date, to read a date's short-term total as the records resolve it
    short_term = _FIELDS["short_term_debt"].tags
    filings = {e["accn"]: (e.get("form") or "", e.get("filed") or "")
               for tag in short_term + ("CommercialPaper",)
               for e in us_gaap.get(tag, {}).get("units", {}).get("USD", []) if e.get("accn")}

    def holder(key: Tuple[str, str]) -> Optional[float]:
        # DebtCurrent as filed: CVX's holds its paper, which the refinancing moves partly to long-term debt
        if key in current:
            return current[key] if current[key] >= maturities.get(key, 0) * (1 - _AGREE) else None
        return borrowings.get(key)

    besides = [_beside_current_debt(us_gaap), _beside_current_debt(us_gaap, (_OTHER_ACCRUALS,))]

    def in_maturities(key: Tuple[str, str], paper: float) -> bool:
        # the maturities alone, beside which the current liabilities hold no paper but hold the maturities (BUG-414)
        held = paper > 0 and maturities.get(key, 0) >= paper * (1 - _PAPER_ROUNDING)
        return held and any(key in beside and maturities[key] + paper + beside[key][1] > beside[key][0] * (1 + _AGREE)
                            >= maturities[key] + beside[key][1] for beside in besides)

    def holds(key: Optional[Tuple[str, str]], paper: float) -> bool:
        if key is None or paper <= 0:
            return False
        if key not in current and key not in borrowings:
            return in_maturities(key, paper)
        return (holder(key) or 0) >= paper * (1 - _PAPER_ROUNDING)

    def latest(end: str, forms: Set[str]) -> Optional[Tuple[str, str]]:
        # the latest-filed DebtCurrent on *end* among *forms*, combinations too, else their latest ShortTermBorrowings
        for figures in (current.keys() | combined, borrowings):
            keys = [key for key in figures if key[1] == end and filings[key[0]][0] in forms]
            if keys:
                return max(keys, key=lambda k: filings[k[0]][1])
        return None

    papers = _by_filing(us_gaap, "CommercialPaper")
    held: Set[Tuple[str, str]] = set()
    stated: List[Dict[str, Any]] = []
    if view != _VINTAGE_VIEW:
        forms = _ANNUAL_FORMS if view == _ANNUAL_VIEW else _QUARTERLY_FORMS
        held = {key for key, paper in papers.items() if holds(latest(key[1], forms), paper) or (latest(
            key[1], forms) is None and key not in current and key not in borrowings and in_maturities(key, paper))}
    else:
        # each annual report in filing order, on each date it shows a paper or a short-term figure
        shows = {key for tag in short_term for key in _by_filing(us_gaap, tag)}
        dates: Dict[str, Set[str]] = defaultdict(set)
        for accn, end in set(papers) | shows:
            if filings[accn][0] in _ANNUAL_FORMS:
                dates[end].add(accn)
        for end in sorted(dates):
            paper: Optional[float] = None  # the latest paper filed on the date
            source: Optional[Tuple[str, str]] = None  # and the latest short-term figure filed by then
            paper_key: Optional[Tuple[str, str]] = None  # the filing that paper is from
            for accn in sorted(dates[end], key=lambda a: (filings[a][1], a)):
                key = (accn, end)
                source = key if key in shows else source
                if key in papers:
                    if holds(source, papers[key]):
                        held.add(key)
                    paper, paper_key = papers[key], key
                elif key in shows and paper is not None and paper > 0:
                    stated.append({"accn": accn, "end": end, "form": filings[accn][0], "filed": filings[accn][1],
                                   "val": 0.0 if holds(key, paper) else paper,
                                   _PAPER_FROM: {"accn": paper_key[0], "filed": filings[paper_key[0]][1],
                                                 "form": filings[paper_key[0]][0]} if paper_key else None})
    if not before and not held and not stated:
        return us_gaap
    kept = dict(us_gaap)
    if before:
        units = us_gaap["DebtCurrent"].get("units", {})
        kept["DebtCurrent"] = {**us_gaap["DebtCurrent"], "units": {**units, "USD": [
            e for e in units.get("USD", []) if (e.get("accn"), e.get("end")) not in before]}}
    if held or stated:  # stated first: a filing's own paper in the same year, read after them, wins
        units = us_gaap["CommercialPaper"].get("units", {})
        kept["CommercialPaper"] = {**us_gaap["CommercialPaper"], "units": {**units, "USD": stated + [
            {**e, "val": 0.0} if (e.get("accn"), e.get("end")) in held else e for e in units.get("USD", [])]}}
    return kept


#: How much of a LongTermDebt total the noncurrent figure and the current debt must make up for the total to
#: give way to them (NRG's notes run 1-3% above its balance sheet's lines); else the noncurrent figure is a note's
#: (EXC's FY2023 LongTermNotesPayable, $0.2B beside $41.3B; OMC's FY2011 notes without its convertibles).
_MADE_UP = 0.05
#: Short-term borrowings' own parts a filing can tag beside them: borrowings that are the maturities and these
#: hold the maturities (IBM's short-term loans and paper, EBAY's other borrowings); borrowings that are these alone
#: are a line of their own (DOW's FY2022 notes payable, which equal its maturities), unless the maturities are the
#: same figure too: one line tagged three ways (ICE's FY2015 paper, AMD's 2016 line of credit; BUG-267).
_BORROWING_PARTS = ("CommercialPaper", "OtherShortTermBorrowings", "ShortTermBankLoansAndNotesPayable",
                    "ShortTermNonBankLoansAndNotesPayable", "LinesOfCreditCurrent", "BankOverdrafts")
#: The filer's own total debt; and its debt and lease obligations, often the long-term debt with its maturities
#: alone (PNW's, HSY's), so beside the borrowings it only ever tells that they are a line of their own (DUK's FY2018).
#: Long-term debt reads it as a total of LongTermDebt's kind, less its current part (BUG-331).
_OWN_TOTAL, _OWN_DEBT_AND_LEASES = "DebtLongtermAndShorttermCombinedAmount", "DebtAndCapitalLeaseObligations"
#: Borrowings at most this much above the maturities are the maturities and a little more (IBM's FY2024 $5.089B
#: beside $5.059B; the same figure tagged twice, APTV's), unless the current liabilities add up with the two apart
#: (ATO's FY2018 $576M and $575M; ``_current_liabilities_identity``, BUG-413).
_HOLD_MARGIN = 0.01
#: The current liabilities a balance sheet shows as lines apart from its debt, which the current-liabilities bound
#: reads beside the borrowings and the maturities: trade payables (the larger of these), accrued compensation and
#: income taxes (the larger of these), else the payables with accruals and income taxes; or the payables with
#: accruals alone (BUG-267).
_TRADE_PAYABLES = ("AccountsPayableCurrent", "AccountsPayableTradeCurrent")
_INCOME_TAXES = ("TaxesPayableCurrent", "AccruedIncomeTaxesCurrent")
_EMPLOYEE_ACCRUALS = "EmployeeRelatedLiabilitiesCurrent"
_PAYABLES_AND_ACCRUALS = "AccountsPayableAndAccruedLiabilitiesCurrent"
#: The other accrued liabilities, a line beside the trade payables where the lines stay within the current liabilities
#: with the maturities: CAH's FY2017 $1.988B, beside $17.906B of payables and the $1.327B line of current maturities
#: and other borrowings that holds its $855M of paper (BUG-414). Over the cached filings beside a DebtCurrent they
#: overflow the current liabilities with the trade payables on 20 of 2,467 dates (EL's).
_OTHER_ACCRUALS = "OtherAccruedLiabilitiesCurrent"
#: How far borrowings can fall short of the maturities they hold: a line rounded to a tenth of a million (BE's $1.4M
#: of borrowings beside its $1.424M of maturities, 1.7% less).
_MATURITIES_ROUNDING = 0.02


def _kept_totals(us_gaap: Dict[str, Any], view: str) -> Tuple[Set[Tuple[str, str]], Set[str]]:
    """Where long-term debt may read a LongTermDebt total that holds the maturities: the filing dates whose total
    BUG-141 keeps (no LongTermDebtNoncurrent there, and the total isn't the filing's noncurrent figure under the
    total's tag, as ODFL's FY2016 is), and the year ends where an annual report's is kept and no annual report tags
    LongTermDebtNoncurrent: the annual record and the quarterly checkpoints read their long-term and short-term debt
    from different filings (EXC's FY2023 10-K tags the total, its FY2024 10-K the borrowings and maturities; its 10-Qs'
    comparative LongTermDebtNoncurrent the annual record never reads; ADBE's 10-Q totals no annual record reads at all).
    A quarter reads a LongTermDebtNoncurrent of any of its forms on the year end before the total, so a year end where
    one tags it isn't kept for the quarterly checkpoints: EXC's 2023-12-31 quarter reads its 10-Qs' $39.692B beside its
    $2.523B of borrowings and $1.403B of maturities, not the borrowings alone (BUG-382).
    A vintage reads its own filing alone, so no year end is kept there: XEL's FY2024 10-K's vintage read $29.114B as
    known then and $28.011B once its FY2025 10-K had tagged the year end's noncurrent line as LongTermDebt (BUG-267).
    A filing whose LongTermDebt on a date is, to the rounding, the noncurrent figure an earlier filing tags there beside
    maturities above zero, nearer it than it and the maturities (DG's FY2020 10-K's $2.912B total is its FY2019 10-K's
    $2.911B and $0.555M of maturities), tags its noncurrent line so, and none of its LongTermDebt is a total: XEL's
    FY2025 10-K (2024's $27.316B, its FY2024 10-K's LongTermDebtAndCapitalLeaseObligations; FY2025's $31.832B beside
    $1.550B of borrowings and $501M of maturities; BUG-413)."""
    ltdnc = _by_filing(us_gaap, "LongTermDebtNoncurrent")
    read_forms = _QUARTERLY_FORMS if view == _QUARTERLY_VIEW else _ANNUAL_FORMS  # the forms the view's records read
    annual_ltdnc = {e["end"] for e in us_gaap.get("LongTermDebtNoncurrent", {}).get("units", {}).get("USD", [])
                    if e.get("end") and not e.get("start") and e.get("form") in read_forms}
    noncurrent = _noncurrent_debt(us_gaap)
    totals = [e for e in us_gaap.get(_DEBT_TOTAL, {}).get("units", {}).get("USD", []) if e.get("accn") and e.get(
        "end") and not e.get("start") and isinstance(e.get("val"), (int, float))]
    # the filings whose LongTermDebt is the noncurrent line an earlier filing tags beside its maturities (BUG-413)
    maturities, filed = _maturities(us_gaap), {}
    lines: Dict[str, List[Tuple[str, float, float]]] = defaultdict(list)
    for tag in ("LongTermDebtNoncurrent",) + _DEBT_NONCURRENT + (_DEBT_TOTAL,):
        for e in us_gaap.get(tag, {}).get("units", {}).get("USD", []):
            filed[e.get("accn")] = e.get("filed") or ""
            if tag != _DEBT_TOTAL and maturities.get((e.get("accn"), e.get("end")), 0) > 0 and not e.get("start"):
                lines[e.get("end")].append((e.get("filed") or "", e.get("val"), maturities[(e["accn"], e["end"])]))
    noncurrent_lines = {e["accn"] for e in totals if any(
        on < filed[e["accn"]] and isinstance(v, (int, float)) and abs(v - e["val"]) <= _SUMS_TO * abs(e["val"])
        and abs(v - e["val"]) < abs(v + m - e["val"]) for on, v, m in lines.get(e["end"], []))}
    keys: Set[Tuple[str, str]] = set()
    dates: Set[str] = set()
    for e in totals:
        key, form = (e["accn"], e["end"]), e.get("form") or ""
        if form not in _QUARTERLY_FORMS and form not in _ANNUAL_FORMS:
            continue  # (an 8-K's figures are no record's)
        if key in ltdnc or (key in noncurrent and _agree(e["val"], noncurrent[key])) or e["accn"] in noncurrent_lines:
            continue
        keys.add(key)
        if form in _ANNUAL_FORMS and e["end"] not in annual_ltdnc:
            dates.add(e["end"])
    if view == _VINTAGE_VIEW:
        dates.clear()
    return keys, dates


def _beside_current_debt(us_gaap: Dict[str, Any], others: Tuple[str, ...] = ()) -> Dict[
        Tuple[str, str], Tuple[float, float]]:
    """``{(accn, end): (its LiabilitiesCurrent, the least its other lines come to)}`` on each filing date that tags its
    current liabilities: its trade payables, accrued compensation and income taxes, else its payables with accruals
    and income taxes, or those payables alone (``_TRADE_PAYABLES``). Lines of the balance sheet apart from its debt:
    over the cached filings they never exceed the current liabilities on any of the 52,124 dates that tag them, nor
    beside a DebtCurrent on the 11,520 such dates but CVX's and CSCO's 18 (a DebtCurrent before a refinancing,
    BUG-142's, and a mis-tag). Lines above the current liabilities are no part of them (a tagging error). *others*
    are lines too beside the trade payables (``_OTHER_ACCRUALS``)."""
    figures = {tag: _by_filing(us_gaap, tag)
               for tag in _TRADE_PAYABLES + _INCOME_TAXES + (_EMPLOYEE_ACCRUALS, _PAYABLES_AND_ACCRUALS) + others}

    def line(tag: str, key: Tuple[str, str]) -> float:
        return max(figures[tag].get(key, 0.0), 0.0)

    out: Dict[Tuple[str, str], Tuple[float, float]] = {}
    for key, current in _by_filing(us_gaap, "LiabilitiesCurrent").items():
        trade, taxes = max(line(t, key) for t in _TRADE_PAYABLES), max(line(t, key) for t in _INCOME_TAXES)
        lines = max(trade + line(_EMPLOYEE_ACCRUALS, key) + taxes + sum(line(t, key) for t in others) if trade
                    else line(_PAYABLES_AND_ACCRUALS, key) + taxes, line(_PAYABLES_AND_ACCRUALS, key))
        if current > 0:
            out[key] = (current, lines if lines <= current else 0.0)
    return out


#: The other current liabilities the identity tries beside the payables with accruals: none, or one line of these
#: (``_current_liabilities_identity``).
_IDENTITY_LINES: Tuple[Tuple[str, ...], ...] = ((), _INCOME_TAXES, ("ContractWithCustomerLiabilityCurrent",),
                                                ("OtherLiabilitiesCurrent",))
#: The current debt issuance costs, which a filer's borrowings line can show its maturities net of (YUM's).
_ISSUANCE_COSTS = "DeferredFinanceCostsCurrentNet"


def _current_liabilities_identity(us_gaap: Dict[str, Any]) -> Dict[Tuple[str, str], bool]:
    """``{(accn, end): whether the borrowings hold the maturities}`` where the filing's current liabilities add up, to
    the dollar and in every balance-sheet column it shows, to its payables with accruals, at most one other line of
    ``_IDENTITY_LINES`` tagged in each column, and its borrowings alone (they hold the maturities) or with its current
    maturities (lines apart), one of the two. AMAT's FY2024 10-K: $8.468B = $4.820B + $2.849B of contract liabilities +
    its $799M of short-term debt, which hold the $700M of maturities, and FY2023's $7.372B the same way; PEP's FY2010
    10-K: $15.892B = $10.923B + $71M of income taxes + $4.898B of borrowings, and FY2009's (BUG-412). ATO's FY2018
    10-K: $1.915B = $217M + $547M of other current liabilities + $576M of short-term debt + $575M of maturities, and
    FY2017's: lines apart, though within ``_HOLD_MARGIN`` of each other (BUG-413). Two columns that add up by chance
    under one set of lines are as unlikely as a filing's own total debt is unlikely to be wrong."""
    current_liabilities = _by_filing(us_gaap, "LiabilitiesCurrent")
    payables = _by_filing(us_gaap, _PAYABLES_AND_ACCRUALS)
    borrowings = _by_filing(us_gaap, "ShortTermBorrowings")
    mats = [_by_filing(us_gaap, tag) for tag in _MATURITIES]
    others = {tag: _by_filing(us_gaap, tag) for lines in _IDENTITY_LINES for tag in lines}
    columns: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    for key in current_liabilities.keys() & payables.keys():
        columns[key[0]].append(key)

    def maturities(key: Tuple[str, str]) -> float:
        return max(m.get(key, 0.0) for m in mats)

    def foots(column: Tuple[str, str], lines: Tuple[str, ...], held: bool) -> bool:
        other = max((others[tag].get(column, 0.0) for tag in lines), default=0.0)
        debt = borrowings.get(column, 0.0) + (0.0 if held else maturities(column))
        return abs(current_liabilities[column] - payables[column] - other - debt) < 0.5

    out: Dict[Tuple[str, str], bool] = {}
    for key in borrowings:
        shown = columns.get(key[0], [])
        if maturities(key) <= 0 or key not in shown or len(shown) < 2:
            continue
        verdicts = {held for lines in _IDENTITY_LINES if all(any(c in others[t] for t in lines) or not lines
                                                             for c in shown)
                    for held in (True, False) if all(foots(c, lines, held) for c in shown)}
        if len(verdicts) == 1:
            out[key] = verdicts.pop()
    return out


def _current_debt_combinations(as_filed: Dict[str, Any], view: str) -> Tuple[
        Dict[Tuple[str, str], Dict[str, Any]], Set[Tuple[Any, Any]]]:
    """The DebtCurrent facts *view*'s records read where a filing tags short-term borrowings and current maturities on
    a date but no DebtCurrent *as_filed* (before BUG-142 sets CVX's aside, whose borrowings hold them): one of the two
    together, ``{(accn, end): fact}``, read first by short-term debt (VZ's FY2023 $12.973B of maturities beside $0 of
    borrowings, LIN's FY2025 $4.510B and $1.796B; BUG-159); and the filing dates whose
    LongTermDebtAndCapitalLeaseObligationsCurrent a long-term total holds (``_kept_totals``), which short-term debt
    doesn't read again. One maturities figure that is the other and the borrowings is the figure (VZ's FY2020
    LongTermDebtCurrent). Every figure is read as filed: BUG-143 sets aside IBM's paper inside its borrowings.

    Not where the borrowings hold the maturities: the filer's own total debt is the noncurrent figure and the borrowings
    alone (GL's); the current liabilities add up, in every column, with the borrowings alone
    (``_current_liabilities_identity``: AMAT's FY2024, PEP's FY2010 10-K; with both lines, apart: ATO's FY2018);
    the filing's LongTermDebt is its noncurrent figure and the borrowings above zero, to the rounding, nearer than with
    the maturities or both (not OKE's 10-Q for 2014-06-30, a rounded $7.2B beside $0 of borrowings; GEHC's FY2025
    $10.003B = $9.495B + $508M, beside $502M of maturities; BUG-412); the borrowings are the maturities less the current
    issuance costs the filing tags (YUM's 2016-09-03 $48M = $55M - $7M); the current liabilities can't hold both lines
    beside the filing's other ones
    (``_beside_current_debt``: COO's FY2016, PEP's and YUM's quarters, BUG-267), where they hold the borrowings beside
    them: other lines the borrowings alone overflow overlap (a payables line tagged AccountsPayableCurrent with its
    note's compensation and taxes inside it), and tell nothing (BUG-286); the borrowings are the maturities and
    their own parts (IBM's FY2021 $6.787B, $6.764B and $22M of loans) or the maturities and at most ``_HOLD_MARGIN``
    more (IBM's FY2024, and one line tagged as the borrowings, a part of them and the maturities: ICE's FY2015 paper,
    AMD's 2016 line of credit). Borrowings that are their own parts are a line of their own (DOW's FY2022 notes
    payable, $362M beside $362M due within one year, apart in its 10-K's other column). A quarter its own evidence
    leaves undecided takes the annual reports' word on the latest year end at or before its date (IBM's Q1 2026 10-Q):
    any annual report there shows the borrowings holding the maturities, or tags as DebtCurrent the line the 10-Q tags
    as its borrowings there (PEP's 10-Ks since FY2011). That year end is the latest annual balance-sheet date with those
    within ``_SAME_PERIOD_DAYS`` of it (BUG-359): an adoption day's opening balance sheet (BE's 2020-01-01) is no year
    of its own. No older year's word (PEP's quarters took its FY2010 10-K's undecided entry for "separate"), and only
    where the borrowings can hold them, at least the maturities less ``_MATURITIES_ROUNDING`` (ATO's Q1 FY2019: $0
    beside $575M).

    The annual record and the quarterly checkpoints read several filings: the latest one of the record's forms that
    tags a DebtCurrent, or borrowings with maturities, on a date decides it (HWM's FY2020 10-K, whose borrowings are its
    maturities, over its FY2019 10-K's combination: $5.940B, not $6.943B). A vintage reads its own filing's."""
    kept_keys, kept_dates = _kept_totals(as_filed, view)

    def total_holds(key: Tuple[str, str]) -> bool:
        return key in kept_keys or key[1] in kept_dates

    held_by_totals = {(e.get("accn"), e.get("end")) for e in as_filed.get(_MATURITIES[1], {}).get("units", {}).get(
        "USD", []) if total_holds((e.get("accn"), e.get("end")))} if kept_keys or kept_dates else set()
    current = _by_filing(as_filed, "DebtCurrent")
    mats = [_by_filing(as_filed, tag) for tag in _MATURITIES]
    parts: Dict[Tuple[str, str], float] = defaultdict(float)
    for tag in _BORROWING_PARTS:
        for key, value in _by_filing(as_filed, tag).items():
            parts[key] += max(value, 0)
    own, own_debt_and_leases = _by_filing(as_filed, _OWN_TOTAL), _by_filing(as_filed, _OWN_DEBT_AND_LEASES)
    noncurrent = _noncurrent_debt(as_filed, ("LongTermDebtNoncurrent",) + _DEBT_NONCURRENT)
    beside = _beside_current_debt(as_filed)
    borrowings = _by_filing(as_filed, "ShortTermBorrowings")
    long_term = _by_filing(as_filed, _DEBT_TOTAL)
    issuance_costs = _by_filing(as_filed, _ISSUANCE_COSTS)
    identity = _current_liabilities_identity(as_filed)

    def maturities(key: Tuple[str, str]) -> float:
        return max(m.get(key, 0.0) for m in mats)

    def apart(key: Tuple[str, str]) -> bool:
        # the same filing's other columns show the borrowings as their own parts beside other maturities
        return any(other[0] == key[0] and other[1] != key[1] and parts.get(other, 0.0) > 0 and _agree(b, parts[other])
                   and 0 < maturities(other) != b for other, b in borrowings.items())

    def holds(key: Tuple[str, str], b: float, m: float) -> Optional[bool]:
        """Whether the borrowings hold the maturities, where the filing tells (else None)."""
        if key in noncurrent:  # its own total debt, where it is one of the two within rounding: the nearer
            for total, both_only in ((own.get(key), False), (own_debt_and_leases.get(key), True)):
                if total is None:
                    continue
                alone, both = abs(total - noncurrent[key] - b), abs(total - noncurrent[key] - b - m)
                if min(alone, both) <= _AGREE * abs(total) and (both < alone or not both_only):
                    return alone < both
        if key in identity:  # the current liabilities add up with the borrowings alone, or with the maturities
            return identity[key]
        if b > 0 and key in noncurrent and key in long_term:  # the long-term debt, its current part the borrowings
            alone, beside_m, both = (abs(long_term[key] - noncurrent[key] - x) for x in (b, m, b + m))
            if alone <= _SUMS_TO * abs(long_term[key]) and alone < min(beside_m, both):
                return True
        if issuance_costs.get(key, 0) > 0 and b + issuance_costs[key] == m:
            return True  # the maturities less their issuance costs (BUG-412)
        if key in beside and b + m + beside[key][1] > beside[key][0] * (1 + _AGREE) >= b + beside[key][1]:
            return True  # the current liabilities can't hold both lines beside the filing's other ones, but hold one
        if parts[key] > 0 and _agree(b, parts[key]):
            if b != m or apart(key):
                return False  # its own parts: a line of their own
        if parts[key] > 0 and _agree(b, m + parts[key]):
            return True
        return True if 0 <= b - m <= _HOLD_MARGIN * b else None

    decided: Dict[Tuple[str, str], Tuple[Optional[bool], Dict[str, Any], float]] = {}
    for e in as_filed.get("ShortTermBorrowings", {}).get("units", {}).get("USD", []):
        if not e.get("accn") or not e.get("end") or e.get("start") or not isinstance(e.get("val"), (int, float)):
            continue
        key, b = (e["accn"], e["end"]), e["val"]
        ms = [m[key] for m in mats if m.get(key, 0) > 0]
        if key in decided or key in current or b < 0 or not ms or total_holds(key):
            continue
        hi, lo = max(ms), min(ms)
        decided[key] = (holds(key, b, hi), e, hi if lo != hi and _agree(hi, b + lo) else b + hi)
    filings = {e["accn"]: (e.get("form") or "", e.get("filed") or "") for tag in ("DebtCurrent", "ShortTermBorrowings")
               for e in as_filed.get(tag, {}).get("units", {}).get("USD", []) if e.get("accn")}
    # what the annual reports say on each year end, for the quarters that end on or after it
    year_ends = sorted({e["end"] for e in as_filed.get(_BALANCE_SHEET_TOTAL, {}).get("units", {}).get("USD", [])
                        if e.get("form") in _ANNUAL_FORMS and e.get("end") and not e.get("start")})
    annual_held = {key[1] for key, (held, e, _) in decided.items() if held is True and e.get("form") in _ANNUAL_FORMS}
    annual_current: Dict[str, List[float]] = defaultdict(list)
    for key, value in current.items():
        if filings[key[0]][0] in _ANNUAL_FORMS:
            annual_current[key[1]].append(value)

    def end_holds(key: Tuple[str, str], end: str) -> bool:
        line = borrowings.get((key[0], end))  # this 10-Q's borrowings on that year end
        return end in annual_held or (line is not None and any(_agree(v, line) for v in annual_current[end]))

    def year_end_holds(key: Tuple[str, str]) -> bool:
        ends = [end for end in year_ends if end <= key[1]]
        if not ends:
            return False
        latest = max(ends)  # with the dates days from it (an adoption day's opening balance sheet; BUG-359)
        return any(end_holds(key, end) for end in ends if _same_period(end, latest))

    combined: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for key, (held, e, value) in decided.items():
        if held is None and e.get("form") not in _ANNUAL_FORMS:
            held = e["val"] >= maturities(key) * (1 - _MATURITIES_ROUNDING) and year_end_holds(key)
        if not held:
            combined[key] = {**e, "val": value, _COMBINED: True}
    if view != _VINTAGE_VIEW:  # each date as the latest filing of the record's forms that tells it
        forms = _QUARTERLY_FORMS if view == _QUARTERLY_VIEW else _ANNUAL_FORMS
        latest: Dict[str, Tuple[str, str]] = {}
        for key in current.keys() | decided.keys():
            if filings[key[0]][0] in forms:
                latest[key[1]] = max(latest.get(key[1], ("", "")), (filings[key[0]][1], key[0]))
        combined = {key: fact for key, fact in combined.items() if latest.get(key[1], ("", ""))[1] == key[0]}
    return combined, held_by_totals


def _current_debt_combined(us_gaap: Dict[str, Any], combined: Dict[Tuple[str, str], Dict[str, Any]],
                           held_by_totals: Set[Tuple[Any, Any]]) -> Dict[str, Any]:
    """*us_gaap* with the borrowings and maturities *combined* into DebtCurrent facts, and less the
    LongTermDebtAndCapitalLeaseObligationsCurrent a long-term total holds (*held_by_totals*), so short-term debt
    doesn't read them again (``_current_debt_combinations``, BUG-159)."""
    out = dict(us_gaap)
    if _MATURITIES[1] in out and held_by_totals:
        units = out[_MATURITIES[1]].get("units", {})
        out[_MATURITIES[1]] = {**out[_MATURITIES[1]], "units": {**units, "USD": [
            e for e in units.get("USD", []) if (e.get("accn"), e.get("end")) not in held_by_totals]}}
    if combined:
        body = out.get("DebtCurrent", {"units": {}})
        units = body.get("units", {})
        out["DebtCurrent"] = {**body, "units": {**units, "USD": units.get("USD", []) + list(combined.values())}}
    return out


#: The depreciation alone, which D&A reads after its totals (``canonical.py``), and those totals in its order.
_DEPRECIATION = "Depreciation"
_DA_TOTALS = tuple(tag for tag in _FIELDS["depreciation_amortization"].tags if tag != _DEPRECIATION)
#: A filing's amortization of intangibles beside its depreciation: the cash flow statement's add-back, which can hold
#: the amortization in cost of revenue too (INTU's acquired technology), else the intangibles' own figure.
_AMORTIZATION = ("AdjustmentForAmortization", "AmortizationOfIntangibleAssets")
#: The tag the two enter as: the last-ranked total, so a filing's own total of another tag outranks it, and of two
#: filings' DepreciationAndAmortization for a year the later one stands, as for any restated figure.
_DA_COMBINED = "DepreciationAndAmortization"


def _by_period(us_gaap: Dict[str, Any], tag: str) -> Dict[Tuple[str, str, str], Dict[str, Any]]:
    """A tag's dollar facts over a period, by filing and period: ``{(accn, start, end): fact}``."""
    out: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for e in us_gaap.get(tag, {}).get("units", {}).get("USD", []):
        if e.get("accn") and e.get("start") and e.get("end") and isinstance(e.get("val"), (int, float)):
            out.setdefault((e["accn"], e["start"], e["end"]), e)
    return out


def _span_at_least_a_year(key: Tuple[str, str, str]) -> bool:
    """Whether a ``(accn, start, end)`` period is a year's (at least ``_FULL_YEAR_MIN_DAYS``), not a 10-Q's to date."""
    start, end = date.fromisoformat(key[1][:10]), date.fromisoformat(key[2][:10])
    return (end - start).days >= _FULL_YEAR_MIN_DAYS


def _below_zero(entry: Dict[str, Any]) -> bool:
    return isinstance(entry.get("val"), (int, float)) and entry["val"] < 0


def _da_signs_read(us_gaap: Dict[str, Any], view: str) -> Dict[str, Any]:
    """*us_gaap* with D&A's figures below zero (``canonical.py``'s tags) set aside, or read by magnitude where the
    filing is shown to have tagged them with the sign flipped (BUG-439).

    D&A is an add-back, above zero. A figure below it is no D&A: a total net of accretion (AES's 10-K of 2026 tags
    FY2025's DepreciationAmortizationAndAccretionNet -$1.457B beside its cash flow statement's
    DepreciationAndAmortization $1.457B; KKR's, WRB's and ALL's, their discounts' accretion beyond their D&A), a line
    negated beside the total (WTW's FY2012 -$79M, its depreciation, beside $138M), a net line (PRU's FY2010 -$104M):
    set aside, so the period's next tag is read, and with none it has no D&A. A filing whose figures under a tag are
    all below zero, where a later filing gives the tag at least one of them above zero, the same but for rounding, and
    none of them below, tagged its D&A with the sign flipped; outside a vintage (its own filing's view) its figures
    are read by magnitude: the first XBRL 10-Ks of LLY, LUV, FFIV, GEN, CSGP and GPC, whose next 10-Ks give the two
    later years above zero, and their earliest year only there (LLY's FY2007 $1.048B). Only filings filed by then are
    read."""
    tags = [tag for tag in _FIELDS["depreciation_amortization"].tags
            if any(_below_zero(e) for e in us_gaap.get(tag, {}).get("units", {}).get("USD", []))]
    if not tags:
        return us_gaap
    out = dict(us_gaap)
    for tag in tags:
        entries = us_gaap[tag]["units"]["USD"]
        flipped: Set[str] = set()
        if view != _VINTAGE_VIEW:
            by_accn: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
            for e in entries:
                if e.get("accn") and e.get("start") and isinstance(e.get("val"), (int, float)):
                    by_accn[e["accn"]].append(e)
            for accn, own in by_accn.items():
                if not all(e["val"] < 0 for e in own):
                    continue
                filed = min(e.get("filed") or "" for e in own)
                later = [(e, o) for e in own for o in entries if (o.get("filed") or "") > filed
                         and (o.get("start"), o.get("end")) == (e["start"], e.get("end"))
                         and isinstance(o.get("val"), (int, float))]
                if any(_agree(o["val"], -e["val"]) for e, o in later) and not any(o["val"] < 0 for _, o in later):
                    flipped.add(accn)
        read = [e if not _below_zero(e) else {**e, "val": -e["val"]} for e in entries
                if not _below_zero(e) or e.get("accn") in flipped]
        out[tag] = {**us_gaap[tag], "units": {**us_gaap[tag]["units"], "USD": read}}
    return out


def _da_totals_displaced(us_gaap: Dict[str, Any]) -> Dict[str, Any]:
    """*us_gaap* less the D&A totals under a tag the filer's filings show to carry a part of its D&A (BUG-327).

    A filing repeats a period's D&A as an earlier filing gave it, under the tag that filing used alone, and beside it
    tags a smaller figure under another total's tag: that figure is a part, another line (UPS's 10-K of 2026 repeats
    FY2023's $3.366B DepreciationAndAmortization and tags $2.8B, a note's rounded depreciation, as
    DepreciationDepletionAndAmortization, which ranks first; PACCAR's DDA, its property's depreciation beside the
    equipment it leases out). From that filing on, the tag is set aside in every period whose filing gives the D&A's
    tag beside it, larger, with no other total ranked above that tag (FY2025's $3.0B beside $3.746B), and the D&A
    enters under the part's tag too, so the latest filing's figure stands over an earlier filing's part; and where
    a filing tags the part alone, it is set aside beside a larger D&A a filing gave the period by then (TSLA's 10-K
    of 2019 repeats FY2017 as its $769.3M part; its 10-K of 2018 gave $1.636B). A year's 10-Qs are read so only where
    the latest figure of each of its periods to date under the tag is (TSLA's 2018). A larger figure under the new
    tag can hold more than the earlier D&A and stands. Only filings filed by then are read."""
    totals = {tag: _by_period(us_gaap, tag) for tag in _DA_TOTALS}
    periods: Dict[Tuple[str, str], Dict[str, Dict[str, Dict[str, Any]]]] = defaultdict(lambda: defaultdict(dict))
    for tag, by_key in totals.items():
        for (accn, start, end), e in by_key.items():
            periods[(start, end)][accn][tag] = e
    shown: Dict[Tuple[str, str], str] = {}  # (tag, the D&A's tag): the filings show the tag a part of it, from when
    for filings in periods.values():
        for accn, tagged in filings.items():
            filed = min(e.get("filed") or "" for e in tagged.values())
            for tag, e in tagged.items():
                for other, o in tagged.items():
                    if other != tag and e["val"] < o["val"] and not _agree(e["val"], o["val"]) and any(
                            (f.get("filed") or "") < filed and set(earlier) == {other} and _agree(f["val"], o["val"])
                            for earlier_accn, earlier in filings.items() if earlier_accn != accn
                            for f in earlier.values()):
                        shown[(tag, other)] = min(shown.get((tag, other), filed), filed)
    if not shown:
        return us_gaap
    amortized: Dict[Tuple[str, str, str], float] = {}
    for tag in _AMORTIZATION:
        for key, e in _by_period(us_gaap, tag).items():
            amortized[key] = max(amortized.get(key, 0.0), e["val"])
    aside: Dict[str, Set[Tuple[str, str, str]]] = defaultdict(set)
    copies: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for filings in periods.values():
        for accn, tagged in filings.items():
            filed = min(e.get("filed") or "" for e in tagged.values())
            for (tag, other), since in shown.items():
                e = tagged.get(tag)
                if e is None or since > filed or any(_DA_TOTALS.index(k) < _DA_TOTALS.index(other)
                                                     for k in tagged if k not in (tag, other)):
                    continue
                o = tagged.get(other)
                if o is not None:
                    # the D&A beside it, larger, enters under the part's tag too, so the latest filing's figure stands;
                    # where it is no larger than the amortization beside it, both are lines (BUG-170) and stay (BEN's
                    # FY2024 $116.5M and $129.9M beside $338.2M)
                    if e["val"] < o["val"] and not _agree(e["val"], o["val"]) and o["val"] > amortized.get(
                            (accn, e["start"], e["end"]), 0.0):
                        aside[tag].add((accn, e["start"], e["end"]))
                        copies[tag].append(dict(o))
                elif any((f.get("filed") or "") <= filed and other in earlier and e["val"] < earlier[other]["val"]
                         and not _agree(e["val"], earlier[other]["val"])
                         for earlier_accn, earlier in filings.items() if earlier_accn != accn
                         for f in earlier.values()):
                    # alone, it is the part still, beside the D&A a filing gave the period by then (TSLA's 10-Q of
                    # 2018 repeats six months of 2017 as its $336.7M line, its first 10-Q's D&A $765.8M)
                    aside[tag].add((accn, e["start"], e["end"]))
    # a year's 10-Qs are read so only where the latest figure of every one of its periods to date under the tag is, so
    # its quarters stay on one basis (TSLA's 2018: the first quarter's $245.2M beside $416.2M, but six and nine months
    # under the tag alone)
    for tag, keys in aside.items():
        latest: Dict[Tuple[str, str], Tuple[str, Tuple[str, str, str]]] = {}
        for key, e in totals[tag].items():
            when = e.get("filed") or ""
            if not _span_at_least_a_year(key) and when >= latest.get(key[1:], ("", key))[0]:
                latest[key[1:]] = (when, key)
        for (start, _), (_, key) in latest.items():
            if key not in keys:
                keys -= {k for k in keys if k[1] == start and not _span_at_least_a_year(k)}
        copies[tag] = [e for e in copies[tag] if (e.get("accn"), e.get("start"), e.get("end")) in keys]
    out = dict(us_gaap)
    for tag, keys in aside.items():
        units = out[tag].get("units", {})
        out[tag] = {**out[tag], "units": {**units, "USD": [
            e for e in units.get("USD", []) if (e.get("accn"), e.get("start"), e.get("end")) not in keys]
            + copies[tag]}}
    return out


#: A D&A line whose meaning varies by filer: its whole D&A (WDAY's, MET's, VEEV's), or a line beside its depreciation
#: (FLEX's amortization) (``_da_other_lines``, BUG-276).
_OTHER_DA = "OtherDepreciationAndAmortization"
#: An amortization line that is the cash flow statement's where it is the intangibles' and the capitalized software's
#: amortization together (MTD's), and those software figures.
_DEFERRED_CHARGES = "AmortizationOfDeferredCharges"
_SOFTWARE = ("CapitalizedComputerSoftwareAmortization1", "CapitalizedComputerSoftwareAmortization")


def _da_other_lines(us_gaap: Dict[str, Any]) -> Dict[str, Any]:
    """*us_gaap* with a DepreciationAndAmortization fact on each period a filing tags no D&A total but carries its D&A
    on a line the filing itself shows to be it, or to be the amortization beside its depreciation (BUG-276).

    OtherDepreciationAndAmortization no smaller than the filing's depreciation and its amortization of intangibles
    (``_AMORTIZATION``, where tagged) together holds them: it is the D&A (WDAY's FY2026 $347M beside $237M of
    depreciation; MET's $753M beside $117M and $83M). Below the depreciation and no smaller than that amortization, it
    is the amortization line beside the depreciation, and the D&A is the two (FLEX's FY2026 $457M and $106M, beside
    $68M of intangibles' amortization). Between the two, or below the depreciation with no amortization tagged, it shows
    nothing and stays unread. A filing that tags no depreciation has the line read as its D&A only where a filing of the
    filer filed by then showed it so and it is no smaller than the amortization (VEEV's FY2025 $39.4M beside $19M; not
    MTB's, never shown). AmortizationOfDeferredCharges equal to the intangibles' and the capitalized software's
    amortization together is the amortization line too (MTD's FY2025 $74.5M, $28.5M and $45.8M, beside $51.1M of
    depreciation). Each filing's periods are judged alone, as ``_depreciation_combined`` judges them; only filings
    filed by then are read."""
    other, charges = _by_period(us_gaap, _OTHER_DA), _by_period(us_gaap, _DEFERRED_CHARGES)
    if not other and not charges:
        return us_gaap
    totals: Set[Tuple[str, str, str]] = set()
    for tag in _DA_TOTALS:
        totals.update(_by_period(us_gaap, tag))
    depreciation = _by_period(us_gaap, _DEPRECIATION)
    amortization: Dict[Tuple[str, str, str], float] = {}
    for tag in _AMORTIZATION:
        for key, e in _by_period(us_gaap, tag).items():
            amortization.setdefault(key, e["val"])
    software: Dict[Tuple[str, str, str], float] = {}
    for tag in _SOFTWARE:
        for key, e in _by_period(us_gaap, tag).items():
            software.setdefault(key, e["val"])
    added: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    shown: List[str] = []  # the filing days the line was shown to be the D&A
    for key, e in other.items():
        dep, part = depreciation.get(key), max(amortization.get(key, 0.0), 0.0)
        if key in totals or e["val"] <= 0 or dep is None:
            continue
        both = dep["val"] + part
        if e["val"] >= both or _agree(e["val"], both):
            added[key] = dict(e)
            shown.append(e.get("filed") or "")
        elif part > 0 and e["val"] < dep["val"] and not _agree(e["val"], dep["val"]) and (
                e["val"] >= part or _agree(e["val"], part)):
            added[key] = {**e, "val": dep["val"] + e["val"]}
    since = min(shown, default=None)
    for key, e in other.items():
        part = amortization.get(key, 0.0)
        if key in totals or key in depreciation or since is None or (e.get("filed") or "") < since:
            continue
        if part > 0 and (e["val"] >= part or _agree(e["val"], part)):
            added[key] = dict(e)
    # the deferred charges' amortization shown to be the amortization line, the intangibles' and the software's
    # together (MTD's 10-Q to March 2019: $12.222M, $3.7M and $8.5M), is that line from then on wherever it holds the
    # intangibles' (the two are a note's, rounded: its 10-Q to June 2019 tags $24.548M, $7.4M and $17.0M; its 10-Q of
    # 2021 to September 2020 no software)
    since = min((e.get("filed") or "" for key, e in charges.items() if key in depreciation and key not in totals
                 and amortization.get(key, 0.0) > 0 and software.get(key, 0.0) > 0
                 and _agree(e["val"], amortization[key] + software[key])), default=None)
    for key, e in charges.items():
        dep, part = depreciation.get(key), amortization.get(key, 0.0)
        if key in totals or key in added or dep is None or part <= 0 or since is None or (e.get("filed") or "") < since:
            continue
        if e["val"] >= part or _agree(e["val"], part):
            added[key] = {**e, "val": dep["val"] + e["val"]}
    if not added:
        return us_gaap
    body = us_gaap.get(_DA_COMBINED, {"units": {}})
    units = body.get("units", {})
    return {**us_gaap, _DA_COMBINED: {**body, "units": {**units, "USD": units.get("USD", []) + list(added.values())}}}


def _depreciation_combined(us_gaap: Dict[str, Any]) -> Dict[str, Any]:
    """*us_gaap* with one DepreciationAndAmortization fact of a filing's depreciation and its amortization of
    intangibles on each period it tags them on lines of their own, with no total that can hold them.

    D&A reads a period's first total, else Depreciation, and AbbVie's cash flow statement shows its depreciation ($762M
    for FY2025) and its amortization of intangible assets ($7.377B) apart, with no total: its D&A was the depreciation
    alone (BUG-170). The amortization is the cash flow statement's (``_AMORTIZATION``); a figure at or below zero is
    none. A total at least as large as it is the filing's D&A and stays, as most are (DHR's FY2023 $2.166B, its $675M of
    depreciation and $1.491B of amortization). A total no larger can't hold it: it is the depreciation line under a
    total's tag (CME's $107.5M beside $223.4M of amortization; EME's, equal to its depreciation), and is set aside, so
    another total of the filing that can hold it is read (MCK's), and with none the D&A is the amortization plus the
    first of these, in this order (``dep or lines[0] or low[0]``): the filing's
    Depreciation fact, where it tags one, even where it is below the set-aside line (TTWO's FY2023: $90.3M beside a
    $122.3M total, so $90.3M + $1,506.7M = $1,597.0M, not $1,629.0M); else the first line the filings show; else the
    first total no larger than the amortization. The Depreciation fact is below the line in 40 annual periods at 8
    filers (TTWO, BMY's 2013, GPN's FY2023-24 in its FY2025 10-K, ALL, CSGP, FIX, MSCI, NDSN): which of the two is the
    cash flow statement's add-back isn't decided offline (code review 23, Minor 2; BUG-300). No other amortization
    joins: capitalized software's is inside the depreciation at one filer (EXPE's) and apart at another (it enters
    only inside a line the filing shows to hold it, ``_da_other_lines``). Each filing's periods are judged alone, so
    the annual record, the quarters
    (the 10-Qs' figures to date) and each vintage read the same figures.

    Where both amortizations are tagged and no total exceeds the cash flow statement's, the intangibles' is the test:
    a total holds it only as large as the depreciation and it together. ALL's FY2021 total ($1.086B) holds its
    depreciation ($411M) and its intangibles' amortization ($376M) beside the statement's broader $1.281B (BUG-299);
    CSGP's 2012 six months ($4.7M beside $4.5M and $4.2M) is its depreciation line.

    A total larger than the amortization is the depreciation line too where the filings show it (BUG-274). With the
    amortization it makes another total of the period: in the same filing (SWK's FY2023 $432.4M and $625.1M, with
    $192.7M), or in an earlier one on the same basis (the same revenue: HLT's 2016 restated after its spin-offs isn't)
    and for an amortization at least 5% of it, beyond what a restatement's change can match by chance (MRSH's FY2023
    10-K tagged $713M, its later 10-Ks $370M beside $343M; not DAL's FY2016 $1.886B and $17M beside $1.902B). Or it is
    below the filing's Depreciation, or below the depreciation and amortization its 10-Qs gave for part of the
    period (as first reported), and is no gross total; but a net add-back is the cash flow statement's own figure
    (BMY's "Depreciation and amortization, net", $382M beside $448M), so such a total is a line only where the
    filings, by then, show its tag to carry one (HUM's FY2024 $839M beside $908M) or the filing tags a total that
    holds the two (BA's FY2009 $1.066B beside $1.459B, $207M and $1.678B). Only filings filed by then are read, so a
    vintage reads what was known. Beside such a line another total holds the two only if it is as large as the
    depreciation and the amortization together (HD's FY2023 $2.455B, an income statement's line, doesn't hold its
    $2.796B line and $179M); with none, the two must come to more than the line, else it held them (LMT's FY2019
    $906M beside $794M and $111M).

    A total that with the amortization makes another is the depreciation line under its tag in the filing's other
    periods too, one line of its statements, where it doesn't differ from their Depreciation: HD's 10-K of March 2025
    tags FY2023's $2.796B and FY2025's $3.336B, beside $425M. Known only so, it sets aside the period's smaller totals
    (HD's $3.034B) and gives way to a larger one, which holds it (SBUX's FY2018 $1.306B beside its $1.247B line).

    Beside a line, the filing's D&A enters under the line's tag, so a later filing's figure stands over an earlier
    one's as for any restatement (DDOG's FY2021 $22.9M over its first 10-K's $18.5M line). A year's 10-Qs are read so
    only where its latest 10-K is, as that 10-K is finally read, so its quarters stay on one basis (PSTG's FY2022);
    a year with no 10-K yet, as the last 10-K before it was, so the trailing year stays on one basis too (SWK's 10-Q
    of April 2026: $113.0M, beside FY2025's quarters on its 10-K's total; BUG-332). A year whose 10-K tags its D&A
    but no amortization has a 10-K, read as tagged, so its 10-Qs aren't read so (BUG-338)."""
    amortization: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    figures: Dict[Tuple[str, str, str], List[float]] = defaultdict(list)
    for tag in _AMORTIZATION:
        for key, e in _by_period(us_gaap, tag).items():
            amortization.setdefault(key, e)
            if e["val"] > 0:
                figures[key].append(e["val"])
    amortization = {key: e for key, e in amortization.items() if e["val"] > 0}
    least = {key: min(figures[key]) for key in amortization}
    if not amortization:
        return us_gaap
    depreciation = _by_period(us_gaap, _DEPRECIATION)
    totals = {tag: _by_period(us_gaap, tag) for tag in _DA_TOTALS}
    # every filing's totals and its depreciation with the amortization, by period, with the filing's date
    filed_totals: Dict[Tuple[str, str], List[Tuple[str, str, float]]] = defaultdict(list)
    for by_key in totals.values():
        for (accn, start, end), e in by_key.items():
            filed_totals[(start, end)].append((accn, e.get("filed") or "", e["val"]))
    first: Dict[Tuple[str, str], str] = {}  # when a period was first reported: its own year's basis
    for by_key in (*totals.values(), depreciation, amortization):
        for (_, start, end), e in by_key.items():
            first[(start, end)] = min(first.get((start, end), e.get("filed") or ""), e.get("filed") or "")
    first_totals: Dict[Tuple[str, str], List[float]] = defaultdict(list)
    for span, entries in filed_totals.items():
        first_totals[span] = [val for _, when, val in entries if when == first[span]]
    to_date: Dict[str, List[Tuple[str, str, float]]] = defaultdict(list)
    for key in amortization:  # a depreciation tagged as a total too may hold the amortization (BBY's)
        d = depreciation.get(key)
        if d is not None and not any(key in t and _agree(t[key]["val"], d["val"]) for t in totals.values()):
            to_date[key[1]].append((key[2], d.get("filed") or "", d["val"] + least[key]))
    revenue = [_by_period(us_gaap, tag) for tag in _FIELDS["revenue"].tags]

    def revenue_of(key: Tuple[str, str, str]) -> Optional[float]:
        return next((by_key[key]["val"] for by_key in revenue if key in by_key), None)

    def same_basis(accn: str, key: Tuple[str, str, str]) -> bool:
        # another filing gives the period the revenue this one does: a restated period (HLT's 2016 after its spin-offs)
        # is on another basis, and its totals show nothing
        mine, theirs = revenue_of(key), revenue_of((accn, key[1], key[2]))
        return mine is not None and theirs is not None and _agree(mine, theirs)

    def a_part(key: Tuple[str, str, str], total: float) -> bool:
        # with the amortization it makes another total of the period filed by then: another filing's only on the same
        # basis and for an amortization well beyond the agreement's band, which a restatement's change can match
        # (DAL's FY2016 $1.886B and $17M make its first 10-K's $1.902B)
        filed = amortization[key].get("filed") or ""
        return any(when <= filed and _agree(other, total + a) and not _agree(total + a, total)
                   and (accn == key[0] or (a >= 10 * _AGREE * total and same_basis(accn, key)))
                   for accn, when, other in filed_totals[key[1:]] for a in figures[key])

    periods: Dict[Tuple[str, str, str], Tuple[List[Tuple[str, Dict[str, Any]]], float]] = {}
    tagged_lines: Dict[str, List[str]] = defaultdict(list)  # a total's tag the filings show to carry a line, when
    for key, fact in amortization.items():
        here = [(tag, by_key[key]) for tag, by_key in totals.items() if key in by_key]
        # the amortization a total must exceed to hold it: the cash flow statement's, unless no total does (ALL's)
        bar = fact["val"] if any(e["val"] > fact["val"] for _, e in here) else least[key]
        periods[key] = (here, bar)
        for tag, e in here:
            if e["val"] > bar and a_part(key, e["val"]):
                tagged_lines[tag].append(fact.get("filed") or "")
    shown: Set[Tuple[str, str]] = set()  # (filing, tag): a filing's total shown to be its depreciation line
    judged: List[Tuple[Tuple[str, str, str], float, Optional[Dict[str, Any]], List[Tuple[str, Dict[str, Any]]],
                       List[Tuple[str, Dict[str, Any]]], List[Tuple[str, Dict[str, Any]]]]] = []
    for key, fact in amortization.items():
        part, filed = fact["val"], fact.get("filed") or ""
        here, bar = periods[key]
        dep = depreciation.get(key)

        def a_line(tag: str, total: float) -> bool:
            if a_part(key, total):
                return True
            # below the filing's depreciation, or below the depreciation and amortization its 10-Qs gave for part of
            # the period (judged only as the report that first gave the period gave it: a later comparative can be on
            # another basis, GE's FY2013 after GE Capital left), it is no gross total
            short = (dep is not None and total < dep["val"] and not _agree(total, dep["val"])) or (
                any(_agree(total, val) for val in first_totals[key[1:]]) and not _agree(total + least[key], total)
                and any(end < key[2] and when <= filed and both > total and not _agree(both, total)
                        for end, when, both in to_date[key[1]]))
            # but a net add-back (BMY's "Depreciation and amortization, net") is the cash flow statement's own figure:
            # it is a line only where the filings, by then, show the tag to carry one (HUM's FY2024 $839M beside $908M:
            # its 10-K of 2024 shows FY2022's $709M the line of $845M) or the filing tags a total that holds the two
            # (BA's FY2009 $1.066B beside $1.459B of depreciation, $207M and a $1.678B total)
            base = (dep["val"] if dep is not None else total) + least[key]
            return short and (any(when <= filed for when in tagged_lines[tag]) or any(
                e["val"] > total and (e["val"] >= base or _agree(e["val"], base)) for _, e in here))

        low = [(tag, e) for tag, e in here if 0 < e["val"] <= bar]
        if bar < part and dep is not None:
            # against the intangibles' own figure a total holds it only as large as the depreciation and it together
            # (ALL's $1.086B beside $411M and $376M; CSGP's 2012 six months, $4.7M beside $4.5M and $4.2M, doesn't)
            both = dep["val"] + bar
            low += [(tag, e) for tag, e in here if bar < e["val"] < both and not _agree(e["val"], both)]
        lines = [(tag, e) for tag, e in here if (tag, e) not in low and e["val"] > bar and a_line(tag, e["val"])]
        # a total that with the amortization makes another is the line under its tag throughout its filing
        shown.update((key[0], tag) for tag, e in lines if a_part(key, e["val"]))
        judged.append((key, part, dep, here, low, lines))
    final: Dict[Tuple[str, str, str], Tuple[float, Optional[Dict[str, Any]], List[Tuple[str, Dict[str, Any]]],
                                            List[Tuple[str, Dict[str, Any]]], List[Tuple[str, Dict[str, Any]]]]] = {}
    for key, part, dep, here, low, lines in judged:
        # the filing's same line in its other periods (HD's FY2025), giving way to a larger total (SBUX's FY2018)
        same = [(tag, e) for tag, e in here if (key[0], tag) in shown and e["val"] > 0
                and (tag, e) not in low + lines and (dep is None or _agree(e["val"], dep["val"]))]
        if same and not lines:
            least_line = min(e["val"] for _, e in same)
            lines = same + [(tag, e) for tag, e in here if (tag, e) not in low + same and e["val"] < least_line
                            and not _agree(e["val"], least_line)]
        elif lines:
            lines += same
            base = (dep or lines[0][1])["val"] + least[key]
            lines += [(tag, e) for tag, e in here if (tag, e) not in low + lines
                      and e["val"] < base and not _agree(e["val"], base)]
        if lines and len(low) + len(lines) == len(here):
            # the depreciation and the amortization must come to more than the line they replace, else it held them
            # (LMT's FY2019: $794M and $111M beside a $906M line)
            both = (dep or lines[0][1])["val"] + part
            if any(e["val"] >= both or _agree(e["val"], both) for _, e in lines):
                lines = []
        final[key] = (part, dep, here, low, lines)
    # a year's 10-Qs are read so only where its latest 10-K is, so its quarters stay on one basis (PSTG's FY2022: nine
    # months of $47.2M and $12.4M make the 10-Q's $59.6M, but the 10-K's $65.9M beside $16.8M is no $83.2M); a year
    # with no 10-K yet, as the last 10-K before it was read, so the trailing year stays on one basis too (SWK's 10-Q of
    # April 2026: $84.4M + $28.6M = $113.0M, beside FY2025's quarters on its 10-K's total)
    latest: Dict[str, Tuple[str, bool]] = {}
    for key, (_, _, _, _, lines) in final.items():
        when = amortization[key].get("filed") or ""
        if _span_at_least_a_year(key) and when >= latest.get(key[1], ("", False))[0]:
            latest[key[1]] = (when, bool(lines))
    # a year whose 10-K tags its D&A but no amortization has its 10-K, read as tagged: not the year before's (BUG-338)
    for by_key in (*totals.values(), depreciation):
        for key in by_key:
            if _span_at_least_a_year(key):
                latest.setdefault(key[1], ("", False))

    def year_read_so(start: str) -> bool:
        if start in latest:
            return latest[start][1]
        before = [earlier for earlier in latest if earlier < start]
        return latest[max(before)][1] if before else True

    aside: Dict[str, Set[Tuple[str, str, str]]] = defaultdict(set)
    added: List[Dict[str, Any]] = []
    for key, (part, dep, here, low, lines) in final.items():
        if lines and not _span_at_least_a_year(key) and not year_read_so(key[1]):
            lines = []
        for tag, _ in low + lines:
            aside[tag].add(key)
        # beside a line the filings show, the filing's D&A enters under its tag too, so a later filing's figure stands
        # over an earlier one's as for any restated figure (DDOG's FY2021: not its first 10-K's $18.5M line)
        under = min((t for t, _ in lines), key=_DA_TOTALS.index) if lines else _DA_COMBINED
        if len(low) + len(lines) < len(here):
            held = [(tag, e) for tag, e in here if (tag, e) not in low + lines]
            if lines and _DA_TOTALS.index(under) < _DA_TOTALS.index(held[0][0]):
                added.append({**held[0][1], "_tag": under})
            continue  # a total that can hold the amortization
        line = dep or (lines[0][1] if lines else low[0][1] if low else None)
        if line is not None:
            added.append({**line, "val": line["val"] + part, "_tag": under})
    if not aside and not added:
        return us_gaap
    out = dict(us_gaap)
    for tag, keys in aside.items():
        units = out[tag].get("units", {})
        out[tag] = {**out[tag], "units": {**units, "USD": [
            e for e in units.get("USD", []) if (e.get("accn"), e.get("start"), e.get("end")) not in keys]}}
    by_tag: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for e in added:
        by_tag[e.pop("_tag")].append(e)
    for tag, entries in by_tag.items():
        body = out.get(tag, {"units": {}})
        units = body.get("units", {})
        out[tag] = {**body, "units": {**units, "USD": units.get("USD", []) + entries}}
    return out


#: The tag of a year's quarters spread onto its 10-K's D&A basis (BUG-275): each a figure of the filings' plus an
#: estimate, its share by days of the amortization the 10-Qs' D&A leaves out.
_DA_SPREAD = "derived:amortization_spread"
#: The tag of a quarter of a year with no 10-K yet that carries the last spread year's difference a day (BUG-275).
_DA_CARRIED = "derived:amortization_carried"
#: The tags a year's D&A and its spread are read from (BUG-170, BUG-275, BUG-276): a 10-K giving the year every figure
#: the latest 10-K gives under them supplies the spread (``_da_year_filings``, BUG-395).
_DA_INPUTS = (*_FIELDS["depreciation_amortization"].tags, *_AMORTIZATION, _OTHER_DA, _DEFERRED_CHARGES, *_SOFTWARE)


def _da_year_filings(us_gaap: Dict[str, Any]) -> Dict[Tuple[str, str], List[Tuple[Dict[str, str], Dict[str, float]]]]:
    """Each year's 10-Ks with their D&A figures for it as tagged (``_DA_INPUTS``), first filed first:
    ``{(start, end): [(filing, {tag: value})]}``, the filing as ``_filing_of`` names it."""
    views: Dict[Tuple[str, str, str], Tuple[Dict[str, str], Dict[str, float]]] = {}
    for tag in _DA_INPUTS:
        for key, e in _by_period(us_gaap, tag).items():
            if str(e.get("form", "")).startswith("10-K") and _span_at_least_a_year(key):
                views.setdefault(key, (_filing_of(e), {}))[1][tag] = e["val"]
    out: Dict[Tuple[str, str], List[Tuple[Dict[str, str], Dict[str, float]]]] = defaultdict(list)
    for (_, start, end), view in views.items():
        out[(start, end)].append(view)
    for filings in out.values():
        filings.sort(key=lambda view: (view[0]["filed"], view[0]["accn"]))
    return dict(out)


def _da_as_filed(us_gaap: Dict[str, Any]) -> Dict[Tuple[str, str, str], Dict[str, float]]:
    """Each filing's D&A figures and amortization as it tags them, by period: ``{(accn, start, end): {tag: value}}``,
    the facts before any of them is set aside or combined (``_da_totals_displaced``, ``_depreciation_combined``)."""
    out: Dict[Tuple[str, str, str], Dict[str, float]] = defaultdict(dict)
    for tag in (*_FIELDS["depreciation_amortization"].tags, *_AMORTIZATION):
        for key, e in _by_period(us_gaap, tag).items():
            out[key][tag] = e["val"]
    return out


@lru_cache(maxsize=None)
def _iso_date(value: str) -> Optional[date]:
    """``value`` (``YYYY-MM-DD``) as a date, or None if it doesn't parse: strptime's answer, kept per string. A
    filer's entries repeat a few thousand days, and the as-of snapshots parse them again on every filing day."""
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


#: The totals with current debt that long-term debt reads last (``canonical.py``; BUG-364, BUG-203), each with the
#: current figures it holds: the long-term debt with its current maturities (which a DebtCurrent holds too), and the
#: filer's own total of all its debt.
_WITH_MATURITIES = "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities"
_HELD_BY_TOTALS = ((_WITH_MATURITIES, ("DebtCurrent",) + _MATURITIES),
                   (_OWN_TOTAL, ("DebtCurrent", "ShortTermBorrowings", "CommercialPaper") + _MATURITIES),
                   (_OWN_DEBT_AND_LEASES, ("DebtCurrent", "ShortTermBorrowings", "CommercialPaper") + _MATURITIES))
#: The current part of each total, as the filing that tags the total tags it on the date (Q23): the long-term debt's
#: maturities (the lease-inclusive figure first, as the total is), and the filer's own total's short-term debt in
#: short_term_debt's order (``canonical.py``; a DebtCurrent here may be the borrowings and maturities combined,
#: ``_current_debt_combined``) with the commercial paper no short-term figure holds (0.0 where one does); the debt and
#: lease obligations', debt current and noncurrent, as the own total's (BUG-331).
_CURRENT_PARTS = {_WITH_MATURITIES: (("LongTermDebtAndCapitalLeaseObligationsCurrent", "LongTermDebtCurrent"),),
                  _OWN_TOTAL: (("DebtCurrent", "ShortTermBorrowings") + _MATURITIES, ("CommercialPaper",)),
                  _OWN_DEBT_AND_LEASES: (("DebtCurrent", "ShortTermBorrowings") + _MATURITIES, ("CommercialPaper",))}


def _current_part(figures: Dict[str, Dict[Tuple[str, str], float]], total: str, key: Tuple[str, str]
                  ) -> Optional[float]:
    """The current part of *total* (``_CURRENT_PARTS``) the filing tags on the date *key* (``(accn, end)``), from
    *figures* (``{tag: _by_filing}``): of each group of tags the first it tags there, summed (the paper only above
    zero: a 0.0 is paper another figure holds); None where it tags none (it shows no current part to take)."""
    groups = [next((figures[tag][key] for tag in group if key in figures[tag]), None)
              for group in _CURRENT_PARTS[total]]
    found = [figure for i, figure in enumerate(groups) if figure is not None and (i == 0 or figure > 0)]
    return sum(found) if found else None


def _narrower_debt_and_leases(us_gaap: Dict[str, Any], read: Dict[str, Dict[Tuple[str, str], Optional[float]]],
                              view: str) -> Set[Tuple[str, str]]:
    """The filing dates ``(accn, end)`` whose debt and lease obligations long-term debt doesn't read: where the filing
    tags its long-term debt with the current maturities there too and that, as long-term debt reads it (*read*: the
    totals less their current parts, ``_totals_beside_current_debt_set_aside``), is the larger, the debt and lease
    obligations leave some of the debt out. MetLife's FY2014 10-K tags $17.373B of them at 2013-12-31, its debt
    without the $1.455B of its consolidated securitization entities, beside the balance sheet's long-term debt,
    $18.653B, and $175M of short-term debt (BUG-411). Outside a vintage the same figure on the date in another filing
    goes with it (the FY2013 10-K's, which tags no long-term debt beside it); a vintage is its own filing's view, and
    an as-of snapshot reads the facts known on its day."""
    debt, with_maturities = _by_filing(us_gaap, _OWN_DEBT_AND_LEASES), _by_filing(us_gaap, _WITH_MATURITIES)

    def long_term(total: str, figures: Dict[Tuple[str, str], float], key: Tuple[str, str]) -> Optional[float]:
        return read[total][key] if key in read.get(total, {}) else figures[key]

    shown = {key for key in debt.keys() & with_maturities.keys()
             for own, other in ((long_term(_OWN_DEBT_AND_LEASES, debt, key),
                                 long_term(_WITH_MATURITIES, with_maturities, key)),)
             if own is not None and other is not None and own < other}
    if view == _VINTAGE_VIEW or not shown:
        return shown
    figures = {(end, debt[(accn, end)]) for accn, end in shown}
    return {(accn, end) for (accn, end), value in debt.items() if (end, value) in figures}


def _totals_beside_current_debt_set_aside(us_gaap: Dict[str, Any], view: str) -> Dict[str, Any]:
    """*us_gaap* with a total with current debt (``_HELD_BY_TOTALS``) tagged on a date beside a current figure above
    zero the total holds read as the total less its current part the same filing tags there (``_current_part``; Q23):
    read whole as long-term debt beside the short-term debt it would count that twice (Kenvue's FY2024 10-K: $7.805B
    with the $750M of maturities its $1.552B of DebtCurrent holds, read as $7.055B; TRV's FY2025 $9.267B of debt
    beside its $300M of DebtCurrent, read as $8.967B), so total debt is the filer's own total. Where the filing tags
    no current part, or one above the total, the total is set aside there (one equal to it leaves long-term debt 0).
    With no current figure beside it the total is the filer's debt: GM's $131.574B, PGR's $6.897B (FY2025), and
    JPM's long-term debt with its maturities beside its short-term borrowings, which it doesn't hold. A vintage judges
    by its own filing's figures, so it reads no later filing's; the annual record and the quarterly checkpoints, which
    can read the short-term debt from another filing, by any of their forms' on the date. Each reads only the facts
    it is given, so an as-of snapshot judges by the facts known on its day."""
    forms = _QUARTERLY_FORMS if view == _QUARTERLY_VIEW else _ANNUAL_FORMS
    aside: Dict[str, Dict[Tuple[str, str], Optional[float]]] = {}
    figures = {tag: _by_filing(us_gaap, tag) for tag in {tag for groups in _CURRENT_PARTS.values()
                                                         for group in groups for tag in group}}
    for total, held in _HELD_BY_TOTALS:
        if total in us_gaap:
            beside = {(e.get("accn"), e.get("end")) for tag in held
                      for e in us_gaap.get(tag, {}).get("units", {}).get("USD", [])
                      if e.get("form") in forms and not e.get("start") and isinstance(e.get("val"), (int, float))
                      and e["val"] > 0}
            ends = {end for _, end in beside}
            keys = {(accn, end): value for (accn, end), value in _by_filing(us_gaap, total).items()
                    if ((accn, end) in beside if view == _VINTAGE_VIEW else end in ends)}
            if keys:
                aside[total] = {key: (None if part is None or part > value else value - part)
                                for key, value in keys.items() for part in (_current_part(figures, total, key),)}
    narrower = _narrower_debt_and_leases(us_gaap, aside, view)
    if narrower:
        aside[_OWN_DEBT_AND_LEASES] = {**aside.get(_OWN_DEBT_AND_LEASES, {}), **dict.fromkeys(narrower)}
    if not aside:
        return us_gaap
    out = dict(us_gaap)
    for tag, keys in aside.items():
        units = us_gaap[tag].get("units", {})
        out[tag] = {**us_gaap[tag], "units": {**units, "USD": [
            e if (e.get("accn"), e.get("end")) not in keys else {**e, "val": keys[(e.get("accn"), e.get("end"))]}
            for e in units.get("USD", []) if keys.get((e.get("accn"), e.get("end")), 0.0) is not None]}}
    return out


#: The tags a sector's filers don't have read (Q20): a bank's MarketableSecurities is its whole securities book
#: (BAC's $925.6B for FY2025), not the short-term investments a general company's is (``canonical.py``, BUG-221).
_UNREAD_BY_SECTOR: Dict[str, Tuple[str, ...]] = {BANK: ("MarketableSecurities",)}


def _sector_tags_set_aside(us_gaap: Dict[str, Any], sector: Optional[str]) -> Dict[str, Any]:
    """*us_gaap* less the tags *sector*'s filers don't have read (``_UNREAD_BY_SECTOR``); as given for any other
    sector or none."""
    unread = [tag for tag in _UNREAD_BY_SECTOR.get(sector or "", ()) if tag in us_gaap]
    if not unread:
        return us_gaap
    return {tag: body for tag, body in us_gaap.items() if tag not in unread}


#: The noncurrent debt lines a balance sheet can show side by side, in the order long-term debt reads them (its
#: noncurrent figures, then the lines it doesn't read, ``_DEBT_LINES``); and the totals of its debt a filing can tag
#: beside them, each with the current debt it can hold: a long-term debt total its maturities (or the DebtCurrent that
#: is them), a total of all its debt any short-term debt, the borrowings and maturities together among it
#: (``_debt_lines_summed``; BUG-330).
_SIDE_BY_SIDE = ("LongTermDebtNoncurrent",) + _DEBT_NONCURRENT + _DEBT_LINES
_LONG_TERM_CURRENT = ("DebtCurrent",) + _MATURITIES
_ALL_CURRENT = ("DebtCurrent", "ShortTermBorrowings") + _MATURITIES
_DEBT_TOTALS = {_DEBT_TOTAL: _LONG_TERM_CURRENT, "NotesPayable": _LONG_TERM_CURRENT,
                _WITH_MATURITIES: _LONG_TERM_CURRENT, _OWN_TOTAL: _ALL_CURRENT, _OWN_DEBT_AND_LEASES: _ALL_CURRENT,
                "DebtInstrumentCarryingAmount": _ALL_CURRENT}


def _debt_lines_summed(us_gaap: Dict[str, Any]) -> Dict[str, Any]:
    """*us_gaap* with the noncurrent debt lines a filing tags on a date (``_SIDE_BY_SIDE``, different figures) read as
    one figure where the filer's own evidence shows neither is a part of the other: a total of its debt it tags there
    (``_DEBT_TOTALS``) is those lines and the current debt it can hold there, and no fewer of the lines, to the
    rounding of the figures (``_SUMS_TO``). That current debt is one of those current figures above zero the filing
    tags there, or its borrowings and maturities together; none where it tags no such figure (a long-term debt total
    and the short-term borrowings alone: EXC's FY2013 10-K's $17.325B of long-term debt, $1.750B of unsecured notes and
    $0.341B of borrowings come within 0.05% of its LongTermDebt by chance). One such set of lines alone is summed, and
    the sum takes the place of its first line in long-term debt's order (a line long-term debt doesn't read stands as
    the date's LongTermDebtNoncurrent, as BUG-290's does); the other lines stay, ranked after it, and a figure outside
    the set that ranks before it is read unless BUG-319 finds it a part of the sum. Dominion's FY2020 10-K tags 2019's
    $28.998B of long-term debt and $0.100B of other long-term debt beside $2.462B of maturities, which make up its
    $31.557B of DebtInstrumentCarryingAmount. Without such a total the lines stay as filed, and BUG-319 reads the line
    beside a part: CRM's FY2014 term loan of $255M and convertible notes of $1.047B, which no total of its FY2014 10-K
    makes up, read as the notes alone (BUG-330)."""
    figures = {tag: _by_filing(us_gaap, tag) for tag in _SIDE_BY_SIDE if tag in us_gaap}
    totals = {tag: _by_filing(us_gaap, tag) for tag in _DEBT_TOTALS if tag in us_gaap}
    if len(figures) < 2 or not totals:
        return us_gaap
    currents = {tag: _by_filing(us_gaap, tag) for tag in _ALL_CURRENT}
    tagged: Dict[Tuple[str, str], int] = defaultdict(int)
    for by_key in figures.values():
        for key in by_key:
            tagged[key] += 1
    summed: Dict[Tuple[str, str], Tuple[Tuple[str, float], ...]] = {}
    for key in [key for key, n in tagged.items() if n > 1]:
        lines: List[Tuple[str, float]] = []
        for tag in _SIDE_BY_SIDE:
            value = figures.get(tag, {}).get(key)
            if value is not None and value > 0 and value not in {v for _, v in lines}:
                lines.append((tag, value))
        current = {tag: by_key[key] for tag, by_key in currents.items() if by_key.get(key, 0) > 0}
        found: List[Tuple[float, List[float]]] = []  # each total on the date, with the current debt it can hold there
        for total, by_key in totals.items():
            held = [tag for tag in _DEBT_TOTALS[total] if tag in current]
            parts = [current[tag] for tag in held] + [
                current["ShortTermBorrowings"] + current[tag] for tag in _MATURITIES
                if "ShortTermBorrowings" in held and tag in held]
            if by_key.get(key, 0) > 0:
                found.append((by_key[key], parts or [0.0]))
        if len(lines) < 2 or not found:
            continue

        def makes_up(values: Sequence[float]) -> bool:
            return any(abs(sum(values) + part - total) <= _SUMS_TO * total for total, parts in found for part in parts)

        proven = [chosen for n in range(2, len(lines) + 1) for chosen in combinations(lines, n)
                  if makes_up([v for _, v in chosen])
                  and not any(makes_up([v for _, v in fewer])
                              for m in range(1, n) for fewer in combinations(chosen, m))]
        if len(proven) == 1:
            summed[key] = proven[0]
    if not summed:
        return us_gaap
    values: Dict[str, Dict[Tuple[str, str], float]] = defaultdict(dict)  # {tag: {key: the sum it reads there}}
    placed: List[Dict[str, Any]] = []
    for key, chosen in sorted(summed.items()):
        total, first = sum(v for _, v in chosen), chosen[0][0]
        if first in _FIELDS["long_term_debt"].tags:
            values[first][key] = total
        else:
            placed.append({**next(e for e in us_gaap[first]["units"]["USD"]
                                  if (e.get("accn"), e.get("end")) == key and not e.get("start")), "val": total})
    out = dict(us_gaap)
    for tag, sums in values.items():
        units = us_gaap[tag].get("units", {})
        out[tag] = {**us_gaap[tag], "units": {**units, "USD": [
            {**e, "val": sums[(e.get("accn"), e.get("end"))]} if (e.get("accn"), e.get("end")) in sums
            and not e.get("start") else e for e in units.get("USD", [])]}}
    if placed:
        body = out.get("LongTermDebtNoncurrent", {"units": {}})
        ltdnc = body.get("units", {})
        out["LongTermDebtNoncurrent"] = {**body, "units": {**ltdnc, "USD": ltdnc.get("USD", []) + placed}}
    return out


#: An instrument's carrying amount: a later annual report can re-tag under it a figure an earlier one tagged as
#: LongTermDebt (``_debt_retagged_set_aside``; BUG-255).
_CARRYING_AMOUNT = "DebtInstrumentCarryingAmount"


def _debt_retagged_set_aside(us_gaap: Dict[str, Any], view: str) -> Dict[str, Any]:
    """*us_gaap* less the LongTermDebt an annual report tags on a date where a later annual report re-tags that figure
    as DebtInstrumentCarryingAmount and tags its noncurrent debt there (LongTermDebtNoncurrent or
    ``_DEBT_NONCURRENT``), which then outranks it: the later report shows the figure as an instrument's, beside the
    balance sheet's. CVX's FY2018 10-K tags LongTermDebt $23.730B at 2018-12-31, a note's figure, and the balance
    sheet's $28.733B only with the current maturities (LongTermDebtAndCapitalLeaseObligationsIncludingCurrent-
    Maturities); its FY2019 10-K re-tags the $23.730B as DebtInstrumentCarryingAmount and the $28.733B as
    LongTermDebtAndCapitalLeaseObligations (BUG-255). For the annual record and the quarterly checkpoints, which read
    later filings; a vintage is its own filing's view and keeps the figure, and an as-of snapshot reads the later
    report only from its filing day (each day's record reads the facts known that day)."""
    if view == _VINTAGE_VIEW or _DEBT_TOTAL not in us_gaap or _CARRYING_AMOUNT not in us_gaap:
        return us_gaap

    def annual(tag: str) -> List[Dict[str, Any]]:
        return [e for e in us_gaap.get(tag, {}).get("units", {}).get("USD", [])
                if e.get("form") in _ANNUAL_FORMS and e.get("accn") and e.get("end") and not e.get("start")
                and isinstance(e.get("val"), (int, float))]

    noncurrent = {(e["accn"], e["end"]) for tag in ("LongTermDebtNoncurrent",) + _DEBT_NONCURRENT for e in annual(tag)}
    retagged: Dict[Tuple[str, float], str] = {}  # (end, figure): the first report that re-tags it beside its own
    for e in annual(_CARRYING_AMOUNT):
        if (e["accn"], e["end"]) in noncurrent:
            key = (e["end"], e["val"])
            retagged[key] = min(retagged.get(key, e.get("filed") or ""), e.get("filed") or "")
    aside = {id(e) for e in annual(_DEBT_TOTAL)
             if (e["end"], e["val"]) in retagged and (e.get("filed") or "") < retagged[(e["end"], e["val"])]}
    if not aside:
        return us_gaap
    units = us_gaap[_DEBT_TOTAL].get("units", {})
    return {**us_gaap, _DEBT_TOTAL: {**us_gaap[_DEBT_TOTAL], "units": {**units, "USD": [
        e for e in units.get("USD", []) if id(e) not in aside]}}}


def _filer_facts(facts: Dict[str, Any], view: str, sector: Optional[str] = None) -> Dict[str, Any]:
    """A filer's us-gaap facts as the extractions of *view* read them, in this order: its dollar filings' less the tags
    its *sector* doesn't have read (``_sector_tags_set_aside``), with the cost of goods and of services a filing's
    income statement shows as its cost of revenue summed (``_cost_parts_summed``), the direct cost lines it shows beside
    its cost of revenue in it (``_cost_lines_in_cost_of_revenue``), the non-controlling
    interests a filing gives only as the difference of its two equities (``_noncontrolling_interest_derived``), the
    balance-sheet-only tags on their balance sheets' dates, the current debt lines under concepts short-term debt
    doesn't read placed as those it reads (``_current_debt_lines``), the noncurrent debt lines a total proves side by
    side summed (``_debt_lines_summed``), and long-term debt's on its filing's (where it tags its balance sheet,
    ``_debt_on_balance_sheet_dates``), less the total with restricted cash where a filing's cash equivalents and
    restricted cash make it up, less Cash where it is a part of a total without restricted cash, net
    outflows as paid, a DebtCurrent that is the filing's total debt set aside (``_debt_current_totals_set_aside``),
    long-term debt's parts set aside where a filing tags its line beside them
    (``_debt_parts_set_aside``), LongTermDebt set aside where its noncurrent
    figure should stand (judged on DebtCurrent as filed); then, judged on those facts as filed, the borrowings and the
    maturities that view's records read as one DebtCurrent where a filing tags none (``_current_debt_combinations``),
    DebtCurrent before a refinancing set aside, 0.0 for the CommercialPaper the short-term total that view's record
    reads on its date holds (those combinations among them), the combinations themselves, a D&A total a filing shows
    to be another line set aside (``_da_totals_displaced``), a D&A the filing carries on a line it shows to be its
    D&A or its amortization line (``_da_other_lines``), the depreciation and the amortization of intangibles as
    one D&A figure where the filing tags no total that can hold them, and last the totals with current debt set aside
    beside the current figures they hold (``_totals_beside_current_debt_set_aside``). Outside a vintage, an annual
    report's LongTermDebt a later one re-tags as an instrument's beside its noncurrent debt is set aside first
    (``_debt_retagged_set_aside``)."""
    totals = _debt_totals_set_aside(_debt_parts_set_aside(_debt_zeros_set_aside(_debt_current_totals_set_aside(
        _net_outflows_as_paid(
        _cash_parts_set_aside(_cash_totals_set_aside(_debt_retagged_set_aside(_debt_on_balance_sheet_dates(
            _debt_lines_summed(_current_debt_lines(_on_balance_sheet_dates(
                _noncontrolling_interest_derived(_cost_lines_in_cost_of_revenue(
                _cost_parts_summed(_dollar_filings(
                    _sector_tags_set_aside(facts.get("facts", {}).get("us-gaap", {}), sector))))))))),
            view))))), view)), view)
    combined, held_by_totals = _current_debt_combinations(totals, view)
    return _totals_beside_current_debt_set_aside(_depreciation_combined(_da_other_lines(_da_totals_displaced(
        _da_signs_read(_current_debt_combined(_current_debt_set_aside(totals, view, frozenset(combined)), combined,
                                              held_by_totals), view)))), view)


#: The quarterly reports, whose balance sheets are a quarter's: a 10-K's year end is the annual record's.
_QUARTERLY_REPORTS = {"10-Q", "10-Q/A"}
#: The concepts a 10-Q's long-term debt line can carry that long-term debt's own don't (``_long_term_debt_lines``): a
#: debt concept, but no current or short-term one, and none of these figures about the debt: its fair value, face or
#: principal, repayments and capacity, issuance costs, discounts and premiums, a receivable, an asset, an equity
#: component, an acquisition's, the liabilities other than it.
_DEBT_CONCEPT = re.compile(r"(Debt|Notes|Loans?|Borrowing|Bonds?|Debenture|LineOfCredit|CapitalLease|FinanceLease)")
_NOT_A_LINE = re.compile(r"(Receivable|FairValue|Face|Principal|Repayment|Capacity|Available|Unused|Remaining|"
                         r"Acquired|Assumed|Asset|Investment|Securities|OperatingLease|Lessee|Equity|Component|"
                         r"Interest|Issuance|Discount|Premium|Unamortized|LiabilitiesOtherThan)")
#: Debt figures that are no long-term debt line: the filer's own totals with its short-term debt, and an
#: instrument's carrying amount, often one note's (SLB's $0.5B at 2020-12-31; BUG-125).
_NOT_LONG_TERM = (_OWN_TOTAL, _OWN_DEBT_AND_LEASES, "DebtInstrumentCarryingAmount")


def _line_concept(tag: str) -> bool:
    """Whether *tag* can carry a 10-Q's long-term debt line (``_DEBT_CONCEPT``). "...Current" isn't "...Noncurrent"."""
    if tag in _NOT_LONG_TERM or tag.startswith("ShortTerm") or tag.endswith("Current"):
        return False
    return bool(_DEBT_CONCEPT.search(tag)) and not _NOT_A_LINE.search(tag)


def _noncurrent_concept(tag: str) -> bool:
    """Whether *tag* names a noncurrent figure, which holds no current maturities: "...Noncurrent", or "LongTerm..." but
    not one including them (LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities)."""
    return tag.endswith("Noncurrent") or (tag.startswith("LongTerm") and "IncludingCurrent" not in tag)


def _long_term_debt_lines(us_gaap: Dict[str, Any], annual: Dict[Any, Dict[str, Any]],
                          quarters: Dict[str, Dict[str, Any]]) -> Dict[str, Tuple[float, str]]:
    """``{quarter end: (long-term debt, tag)}`` for the quarterly checkpoints with no long-term debt, from a 10-Q's line
    under a concept long-term debt's own don't include (``_line_concept``): one it tags at its year-end column with the
    figure an annual report filed there under the tag the annual record reads, which makes it the same line (ORCL's
    10-Qs tag their notes as LongTermNotesAndLoans, its 10-Ks as LongTermNotesPayable; CVX's 10-Qs as
    LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities; BUG-171). Beside the quarter's short-term debt a
    line is read only where it holds no current maturities: a noncurrent concept (``_noncurrent_concept``), or the
    annual record's noncurrent figure at a year end where an annual report shows current maturities above zero (CVX's
    FY2024 $20.135B beside $4.012B); Kenvue's line, its 10-K's total at a year end without maturities, holds the $750M
    its DebtCurrent holds too on 2024-09-29. A year end the annual record has no long-term debt on carries no line.
    Lines that disagree on the date are no line, and the latest 10-Q whose line shows the date decides it (TGT's 10-Qs
    show the year-earlier quarter). A 10-Q whose line is under its own concept, which the company facts don't carry,
    has none to read (TMUS's since 2024, CAT's). The annual record's own figure is an annual report's too where it reads
    a total less its current part (Q23): ILMN's FY2012, $0.842B less $0.037B, is its 10-Qs' ConvertibleDebtNoncurrent
    $0.805406B at 2012-12-30 (BUG-420). A 10-Q with no such line can tag the year end's figure as several lines
    (``_lines_making_up``): those lines, summed on the quarter's date, are its long-term debt, under the same guard
    beside short-term debt (INCY's convertible and subordinated convertible notes, UDR's secured and unsecured debt,
    MCHP's line of credit and two converts; BUG-420)."""
    # the figures the rule reads: debt concepts (long-term debt's own among them) and the current maturities
    read = [tag for tag in us_gaap if _line_concept(tag) or tag in _MATURITIES]
    columns: Dict[str, Dict[str, Dict[str, float]]] = defaultdict(dict)  # {accn: {end: {tag: figure}}}
    for tag in read:
        for (accn, end), value in _by_filing(us_gaap, tag).items():
            columns[accn].setdefault(end, {})[tag] = value
    filings = {e["accn"]: (e.get("form") or "", e.get("filed") or "") for tag in read
               for e in us_gaap[tag].get("units", {}).get("USD", []) if e.get("accn")}
    figures: Dict[str, Set[float]] = {}  # each year end's long-term debt as the annual reports filed it
    without_maturities: Set[str] = set()  # year ends where it is a noncurrent figure beside maturities above zero
    for period in annual.values():
        if not period.get("long_term_debt"):
            continue  # no line carries a year's debt that the annual record has none of (NVDA's FY2016, restated to 0)
        end, tag = period["period_end"], period["_source_tags"]["long_term_debt"]
        filed = [cols[end] for accn, cols in columns.items() if filings[accn][0] in _ANNUAL_FORMS and end in cols]
        figures[end] = {col[tag] for col in filed if col.get(tag, 0) > 0} | {period["long_term_debt"]}
        if tag in ("LongTermDebtNoncurrent",) + _DEBT_NONCURRENT and any(
                col.get(m, 0) > 0 for col in filed for m in _MATURITIES):
            without_maturities.add(end)
    found: Dict[str, Tuple[Tuple[str, str], float, str]] = {}
    for accn, cols in columns.items():
        if filings[accn][0] not in _QUARTERLY_REPORTS:
            continue
        lines: Dict[str, Set[str]] = defaultdict(set)  # {tag: the year ends it carries the annual figure on}
        for end, col in cols.items():
            for tag, value in col.items():
                if value in figures.get(end, ()) and _line_concept(tag):
                    lines[tag].add(end)
        # the lines the 10-Q's latest year-end column shows making up the annual figure, where no one line is it
        summed = next(((end, made_up) for end, made_up in (
            (end, _lines_making_up(cols[end], figures[end])) for end in sorted(cols, reverse=True)
            if end in figures and not any(end in ends for ends in lines.values())) if made_up), None)
        for end in cols.keys() & quarters.keys():
            col, quarter = cols[end], quarters[end]
            if quarter.get("long_term_debt") is not None:
                continue
            short_term = quarter.get("short_term_debt")
            tags = sorted(tag for tag, ends in lines.items() if tag in col and (
                not short_term or _noncurrent_concept(tag) or ends & without_maturities))
            filing = (filings[accn][1], accn)
            if filing <= found.get(end, (("", ""),))[0]:
                continue
            if len({col[tag] for tag in tags}) == 1:
                found[end] = (filing, col[tags[0]], tags[0])
            elif summed is not None and all(tag in col for tag in summed[1][0]) and (
                    not short_term or summed[0] in without_maturities
                    or all(_noncurrent_concept(tag) for tag in summed[1][0] + summed[1][1])):
                found[end] = (filing, sum(col.get(tag, 0.0) for tag in summed[1][0] + summed[1][1]), summed[1][0][0])
    return {end: (value, tag) for end, (_, value, tag) in found.items()}


#: The most lines a 10-Q's year-end column is searched for that make up the annual figure (``_lines_making_up``).
_MOST_LINES = 5


def _lines_making_up(column: Dict[str, float],
                     figures: Set[float]) -> Optional[Tuple[Tuple[str, ...], Tuple[str, ...]]]:
    """The lines (``_line_concept``, figures above zero and all different, long-term debt's totals
    (``_LONG_TERM_TOTALS``) not among them) of a 10-Q's year-end *column* that make up one of the year end's
    *figures* to the rounding of the figures (``_SUMS_TO``), where one set alone does with no fewer of them; and the
    lines it tags 0.0 there, which its balance sheet shows empty (EQT's credit facility at 2021-12-31), read beside them
    where the quarter tags them. None where no set or several do."""
    lines = [(tag, value) for tag, value in sorted(column.items())
             if value > 0 and _line_concept(tag) and tag not in _LONG_TERM_TOTALS]
    proven: List[Tuple[str, ...]] = []
    for n in range(2, min(len(lines), _MOST_LINES) + 1):
        for chosen in combinations(lines, n):
            total = sum(value for _, value in chosen)
            if len({value for _, value in chosen}) == n and any(
                    abs(total - figure) <= _SUMS_TO * figure for figure in figures) and not any(
                    set(fewer) <= {tag for tag, _ in chosen} for fewer in proven):
                proven.append(tuple(tag for tag, _ in chosen))
    if len(proven) != 1:
        return None
    return proven[0], tuple(tag for tag, value in sorted(column.items()) if value == 0 and _line_concept(tag)
                            and tag not in _LONG_TERM_TOTALS)


#: The totals with current debt long-term debt reads last (``_HELD_BY_TOTALS``): a quarter that reads one reads no
#: current line beside it (``_short_term_debt_lines``).
_TOTALS_WITH_CURRENT_DEBT = (_WITH_MATURITIES, _OWN_TOTAL, _OWN_DEBT_AND_LEASES)
#: Long-term debt's totals that can hold the current debt beside a noncurrent figure (LongTermDebt and NotesPayable,
#: ``_DEBT_KINDS``), and the figures a filing can tag beside one as its noncurrent debt: long-term debt's other figures
#: and the lines it doesn't read (``_DEBT_LINES``). A quarter reading such a total reads no current line its 10-Q shows
#: inside it (``_short_term_debt_lines``; BUG-383).
_LONG_TERM_TOTALS = (_DEBT_TOTAL, "NotesPayable")
_BESIDE_TOTALS = _DEBT_KINDS[0] + _LONG_TERM_TOTALS + _DEBT_LINES


def _current_line_concept(tag: str) -> bool:
    """Whether *tag* can carry a 10-Q's short-term debt line that short-term debt doesn't read: a current debt concept
    (``_DEBT_CONCEPT``, "...Current", which "...Noncurrent" isn't), none of the figures about the debt
    (``_NOT_A_LINE``), and none of short-term debt's own tags. CommercialPaper names no current figure (BUG-143
    weighs it)."""
    if tag in _FIELDS["short_term_debt"].tags:
        return False
    return tag.endswith("Current") and bool(_DEBT_CONCEPT.search(tag)) and not _NOT_A_LINE.search(tag)


def _short_term_debt_lines(us_gaap: Dict[str, Any], annual: Dict[Any, Dict[str, Any]],
                           quarters: Dict[str, Dict[str, Any]]) -> Dict[str, Tuple[float, str]]:
    """``{quarter end: (short-term debt, tag)}`` for the quarterly checkpoints with no short-term debt and no commercial
    paper above zero, and whose long-term debt is no total with current debt that holds the line (ILMN's 10-Qs for
    2015: its own total, $1.301B, holds the $0.307B of ConvertibleDebtCurrent), from a 10-Q's line under a current
    debt concept short-term debt doesn't read (``_current_line_concept``): one it tags at its year-end column with the
    figure an annual report filed there under the tag the annual record reads, which makes it the same line. ORCL's
    10-Ks tag their current notes as DebtCurrent and NotesPayableCurrent ($7.271B at 2025-05-31), its 10-Qs as
    NotesPayableCurrent alone ($7.625B at 2026-08-31), so its quarters had no short-term debt (BUG-292).
    Lines that disagree on the date are no line, and the latest 10-Q whose line shows the date decides it. A year end
    the annual record has no short-term debt on carries no line. Nor does a quarter whose long-term debt is a
    LongTermDebt or NotesPayable total (``_LONG_TERM_TOTALS``) that its 10-Q shows holds the line: the line and the
    largest other debt figure the 10-Q tags there (``_BESIDE_TOTALS``) fit inside the total, within ``_AGREE``
    (BUG-383: AMGN's 10-Q for 2014-03-31, LongTermDebt $32.024B, its $29.519B of LongTermNotesPayable and the $2.505B
    of NotesPayableCurrent; EQIX's 2024-26, $17.328B at 2025-09-30 beside $15.789B of SeniorLongTermNotes and
    $0.699B of SeniorNotesCurrent). The total keeps the line, as BUG-141 keeps a total's maturities where no
    noncurrent figure stands in its place. One that a figure and the line overflow is a noncurrent figure (BIIB's
    LongTermDebt, which its NotesPayable total and the current notes make up), and one the 10-Q tags no other figure
    beside tells nothing: those quarters read the line. A figure equal to the total (within ``_AGREE``) is the total
    tagged twice, no other figure (BUG-384: ORCL's shape with its total also tagged NotesPayable), unless it is a
    noncurrent figure the line makes up to the total, missing it by under half the line (BUG-387: the total less a
    line under ``_AGREE`` of it); one equal to the total holds no current debt, so the line is outside it (BUG-389)."""
    read = [tag for tag in us_gaap if _current_line_concept(tag)] + [
        tag for tag in _FIELDS["short_term_debt"].tags if tag in us_gaap]
    columns: Dict[str, Dict[str, Dict[str, float]]] = defaultdict(dict)  # {accn: {end: {tag: figure}}}
    for tag in read:
        for (accn, end), value in _by_filing(us_gaap, tag).items():
            columns[accn].setdefault(end, {})[tag] = value
    filings = {e["accn"]: (e.get("form") or "", e.get("filed") or "") for tag in read
               for e in us_gaap[tag].get("units", {}).get("USD", []) if e.get("accn")}
    beside = {tag: _by_filing(us_gaap, tag) for tag in _BESIDE_TOTALS if tag in us_gaap}

    def twice(other: str, value: float, total: float, line: float) -> bool:
        # a figure equal to the total (within _AGREE) is the total tagged twice, no other figure beside it: another
        # total always (BUG-384: ORCL's shape with NotesPayable = LongTermDebt); a noncurrent figure unless the line
        # makes it up to the total, missing it by under half the line (BUG-387: LongTermNotesPayable $90.915B and
        # $0.400B of current notes make LongTermDebt's $91.315B; ORLY's 10-Q for 2014-03-31 doesn't:
        # LongTermDebtAndCapitalLeaseObligations $1.396242B and $74K of current leases are $3.7M short of its $1.4B).
        # A figure equal to the total misses it by the whole line: no current debt in it, so the line is read (BUG-389)
        return _agree(value, total) and (other in _LONG_TERM_TOTALS or abs(total - value - line) > line / 2)

    def holds(key: Tuple[str, str], quarter: Dict[str, Any], line: float) -> bool:
        # the quarter's long-term debt is a total the 10-Q *key* shows holding the line beside its other debt figure (a
        # line of 0.0 counts nothing twice: BIIB's quarters with no current notes keep it)
        tag = quarter.get("_source_tags", {}).get("long_term_debt")
        total = quarter.get("long_term_debt") or 0
        others = [values[key] for other, values in beside.items() if other != tag and values.get(key, 0) > 0
                  and not twice(other, values[key], total, line)]
        return line > 0 and tag in _LONG_TERM_TOTALS and bool(others) and (
            max(others) + line <= (1 + _AGREE) * total)

    figures: Dict[str, Set[float]] = {}  # each year end's short-term debt as the annual reports filed it
    for period in annual.values():
        tag = _real_tag(period.get("_source_tags", {}).get("short_term_debt") or "")
        if not period.get("short_term_debt") or not tag:
            continue
        end = period["period_end"]
        figures[end] = {cols[end][tag] for accn, cols in columns.items()
                        if filings[accn][0] in _ANNUAL_FORMS and cols.get(end, {}).get(tag, 0) > 0}
    found: Dict[str, Tuple[Tuple[str, str], float, str]] = {}
    for accn in [accn for accn in columns if filings[accn][0] in _QUARTERLY_REPORTS]:
        cols = columns[accn]
        lines = {tag for end, col in cols.items() for tag, value in col.items()
                 if _current_line_concept(tag) and value in figures.get(end, ())}
        for end in cols.keys() & quarters.keys():
            col, quarter = cols[end], quarters[end]
            if quarter.get("short_term_debt") is not None or (quarter.get("commercial_paper") or 0) > 0 or (
                    quarter.get("_source_tags", {}).get("long_term_debt") in _TOTALS_WITH_CURRENT_DEBT):
                continue
            tags = sorted(tag for tag in lines if tag in col)
            values, filing = {col[tag] for tag in tags}, (filings[accn][1], accn)
            if len(values) == 1 and filing > found.get(end, (("", ""),))[0] and not holds(
                    (accn, end), quarter, col[tags[0]]):
                found[end] = (filing, col[tags[0]], tags[0])
    return {end: (value, tag) for end, (_, value, tag) in found.items()}


#: A later filing's figure for a year can be a tagging error of the figure the earlier
#: filings agree on: its negative, a zero, or it times 10^3 or more (STX's FY2024 10-K put
#: FY2022's 2.77 dividend a share at 2,770,000; BUG-061). x10 and x100 are left alone, as
#: a 10:1 split restates by exactly that.
_MIN_SCALE_ERROR = 3
#: Years on each side whose figures decide between the later filing and the earlier ones.
_NEIGHBOUR_YEARS = 2
#: Figures within this fraction of each other agree (filings round differently).
_AGREE = 0.005
#: The identities whose figures of a year are read from filings on one basis (``XBRLParser._read_together``;
#: BUG-062): each one's lead, the fields that read a figure only where their filing gives the lead as the record
#: keeps it, and whether the lead itself is read from a filing that gives one of them, where one does (a balance
#: sheet: a later report gives an old year's assets alone in its notes) or as every field is (an income statement:
#: a later report restates its years' whole, and one without a cost line has none). Revenue - cost of revenue =
#: gross profit; assets = liabilities + equity + the non-controlling interests.
_TOGETHER = (("revenue", ("cost_of_revenue", "gross_profit"), False),
             ("total_assets", ("total_liabilities", "total_equity", "minority_interest"), True))
#: A year's cash-flow sections, which its net change in cash checks.
_CASH_SECTIONS = ("operating_cash_flow", "investing_cash_flow", "financing_cash_flow")
#: Totals no company reports as zero (BAC's 2011 10-K put FY2008's total assets at 0).
#: A later zero for a line item can be a restatement: T-Mobile's history replaced
#: MetroPCS's after the reverse merger, and Prologis's FY2018 lease liability was off the
#: balance sheet before ASC 842.
_NEVER_ZERO = frozenset({"total_assets", "current_assets", "total_liabilities",
                         "current_liabilities", "total_equity"})
#: Two of a year's revenue figures this far apart can't both be its revenue (BUG-099); closer
#: ones are a restatement or a presentation, which the tag order settles.
_REVENUE_GAP = 1.25
#: Contract revenue including excise taxes isn't weighed against a year's other revenue figures, nor they against it:
#: the tag order settles it, after the contract revenue net of the taxes (PM's $26.7B for FY2016 beside $75.0B) and
#: before the sales tags (BUG-119), where later 10-Ks tag recast revenue beside the net sales first reported (KHC's
#: 10-K of 2019: $26.300B for FY2016 beside $26.487B).
_REVENUE_WITH_TAXES = "RevenueFromContractWithCustomerIncludingAssessedTax"


def _agree(a: float, b: float) -> bool:
    return abs(a - b) <= _AGREE * max(abs(a), abs(b))


def _filing_of(entry: Dict[str, Any]) -> Dict[str, str]:
    """The filing a fact came from, as a period's ``_source_filings`` names it: its accession, filing day and form."""
    return {"accn": entry.get("accn") or "", "filed": entry.get("filed") or "", "form": entry.get("form") or ""}


def _filed_ahead(entry: Dict[str, Any]) -> bool:
    """Whether a figure was filed before its date: no figure of that period, which wasn't over (BUG-370), nor a
    balance at that day, which hadn't come (BUG-113, as a quarter's checkpoint, BUG-386).
    BAC's FY2010 10-K (filed 2011-02-25) tags a $0.01 dividend for 2011-01-01..2011-12-31, FAST's (2011-02-09) $0.50:
    under the higher-ranked tag, each outranked the year's own 10-K figure ($0.04, $0.65). The census of the cached
    filings finds such flows at 49 filers, nearly all dividends declared for the period ahead, the rest misdated.
    LLY's FY2013 10-K (filed 2014-02-19) tags short-term borrowings at 2014-03-31, which opened FY2014 with that
    figure alone once its day had passed; 5 such balances at 4 of the 502 filers.
    A fact without a filing day decides nothing here; one filed on its last day (or its day) is over."""
    filed, end = entry.get("filed"), entry.get("end")
    return bool(filed and end and filed < end)


def _read_by(history: List[Tuple[int, str, Any]], day: str) -> Optional[Tuple[int, str, Any]]:
    """A rung's figure as the filings by *day* give it, ``(rank, filed, value)``: the ladder's own choice, the
    highest-ranked tag, then the latest filing, among the facts (*history*: ``(rank, filed, value)`` in the ladder's
    order) filed then; None where none was, or where that tag's filings of that day give two figures (PPG's 10-Q of
    2018-06-28 tags its first quarter's revenue for the year beside its 10-K/A's figure)."""
    best: Optional[Tuple[int, str, Any]] = None
    for rank, filed, val in history:
        if filed <= day and (best is None or rank < best[0] or (rank == best[0] and filed >= best[1])):
            best = (rank, filed, val)
    if best is None or any(rank == best[0] and filed == best[1] and val != best[2] for rank, filed, val in history):
        return None
    return best


def _on_one_vintage(history: Dict[Tuple[str, str], List[Tuple[int, str, Any]]],
                    chosen: Dict[Tuple[str, str], Tuple[int, str, Any]],
                    earlier: Tuple[str, str], later: Tuple[str, str],
                    ) -> Optional[Tuple[Tuple[str, str], float, str]]:
    """The figure that puts two rungs of a year (*earlier*, *later*: ``(start, end)``) on one vintage
    (BUG-430): ``(rung, figure, filed)`` where the rung last filed after the other reads otherwise as of that one's
    last filing day *T*, else None. A year's figure restated in a later 10-K, less the nine months as first filed, made
    a fourth quarter on two bases (HPQ's FY2014 revenue, $56.65B after its separation, less $83.05B: -$26.4B; CBRE's
    FY2016, $17.37B after ASC 606, less $9.25B). The rung is read as the ladder would read it from the filings by *T*
    where one of its filings is of that day; else as the last before *T* or the first after: the same where they
    agree (no restatement between), else the one on the other's side of the restatement: the first after where the
    other's figure changed since the last before (GE's nine months of 2014 recast on 2015-11-02 for GE Capital, beside
    FY2014 recast on 2016-02-26), the last before where it didn't (INTU's nine months of FY2011, $494M in 2011 and
    2012, beside FY2011's $654M of 2011, $638M of 2012 and $481M of 2013). The first after, too, where the last
    before was a slip between two figures that agree (a quarter's figure under the period's dates, as NVDA's 10-K
    of 2018 tags its half year). None where the figure read isn't under the other rung's tag (RSG's FY2017 net revenue
    beside nine months of gross revenue), is zero (filed as 0 and then restated) or is one day's two figures, or where
    the other rung wasn't filed by the last before (its side unknown: first tagged after the restatement). Every
    figure read was filed by the rung's own latest filing, so no view reads a later filing."""
    (_, day_a, value_a), (_, day_b, value_b) = chosen[earlier], chosen[later]
    if day_a == day_b or not isinstance(value_a, (int, float)) or not isinstance(value_b, (int, float)) \
            or not history.get(earlier) or not history.get(later):
        return None
    other, rung = (earlier, later) if day_a < day_b else (later, earlier)
    day, filings = chosen[other][1], history[rung]
    read = _read_by(filings, day)
    if not any(filed == day for _, filed, _ in filings):  # else that day's filings give both
        after = _read_by(filings, min(filed for _, filed, _ in filings if filed > day))
        if read is None or after is None or not isinstance(read[2], (int, float)) \
                or not isinstance(after[2], (int, float)) or _agree(read[2], after[2]):
            read = after
        elif any(filed < read[1] and isinstance(val, (int, float)) and _agree(val, after[2])
                 for _, filed, val in filings):
            read = after  # the figure then was a slip
        else:  # a restatement between: the side of it the other rung's figure is on
            other_then = _read_by(history[other], read[1])
            if other_then is None or not isinstance(other_then[2], (int, float)):
                return None  # the other rung wasn't filed by then: its side is unknown
            if not _agree(other_then[2], chosen[other][2]):
                read = after
    if read is None or read[0] != chosen[other][0] or not isinstance(read[2], (int, float)) or not read[2] \
            or _agree(read[2], chosen[rung][2]):
        return None
    return rung, float(read[2]), read[1]


def _restated_on(history: List[Tuple[int, str, Any]], read: Tuple[int, str, float]) -> Optional[str]:
    """The first filing day after a rung's figure *read* (``(rank, filed, value)``) on which the ladder reads the rung
    otherwise (*history*: its figures, ``(rank, filed, value)``), or None."""
    for day in sorted({filed for _, filed, _ in history if filed > read[1]}):
        now = _read_by(history, day)
        if now is None or now[0] != read[0] or not isinstance(now[2], (int, float)) or not _agree(now[2], read[2]):
            return day
    return None


def _filed_before(history: List[Tuple[int, str, Any]], figure: Tuple[int, str, Any], day: str) -> bool:
    """Whether the ladder read a rung's *figure* (``(rank, filed, value)``) from its filings before *day*."""
    then = _read_by([fact for fact in history if fact[1] < day], day)
    return then is not None and then[0] == figure[0] and isinstance(then[2], (int, float)) \
        and isinstance(figure[2], (int, float)) and _agree(then[2], figure[2])


def _same_period(end: Optional[str], year_end: Optional[str]) -> bool:
    """Whether a figure ending *end* is of the period ending *year_end* (``_SAME_PERIOD_DAYS``); a missing date
    decides nothing."""
    if not end or not year_end:
        return True
    try:
        return abs((date.fromisoformat(end) - date.fromisoformat(year_end)).days) <= _SAME_PERIOD_DAYS
    except ValueError:
        return True


def _year_end(ends: Dict[str, Tuple[Set[str], Set[str]]]) -> str:
    """The end of the one period a fiscal-year key's record holds, from its figures' *ends*
    (``{end: (flow fields, instant fields)}``): the end most flow fields share, the later on a tie (BUG-341). GPN's key
    2016 is its year to 2016-05-31 (25 flow fields), not the calendar 2016 its 10-K for 2017 recasts (9, no cash
    flows), nor its transition period's balance sheet at 2016-12-31; KDP's 2017 is its accounting predecessor's year
    to 2017-09-30 as its later 10-Ks present it, not Dr Pepper Snapple's calendar 2017. With no flow figure (EXE's 2021
    after its fresh start), the latest end.
    """
    flows = [e for e in ends if ends[e][0]]
    if not flows:
        return max(ends)
    return max(flows, key=lambda e: (len(ends[e][0]), e))


def _tagging_error(earlier: float, latest: float, key: str) -> Optional[str]:
    """What a later filing's figure for *key* is of the one the earlier filings agree
    on, when it can be a tagging error: "sign flip", "zero" (of a total) or
    "scale x10^k"; else None."""
    if earlier == 0 or _agree(earlier, latest):
        return None
    if latest == 0:
        return "zero" if key in _NEVER_ZERO else None
    if _agree(earlier, -latest):
        return "sign flip"
    ratio = latest / earlier
    if ratio > 0:
        k = round(math.log10(ratio))
        if abs(k) >= _MIN_SCALE_ERROR and _agree(ratio, 10.0 ** k):
            return f"scale x10^{k}"
    return None


def _years_side_with_earlier(kind: str, earlier: float, latest: float,
                             neighbours: List[float]) -> bool:
    """Whether the years around a conflicting figure side with the earlier filings.

    For a sign flip, every one of them has the earlier figure's sign; for a zero or a
    scale, the earlier figure is within a factor of ten of their median and the later
    one isn't. Fewer than two years decide nothing.
    """
    if len(neighbours) < 2:
        return False
    if kind == "sign flip":
        return all(v != 0 and (v > 0) == (earlier > 0) for v in neighbours)
    if kind == "zero" and 0 in neighbours:
        return False  # the figure is zero in other years too
    logs = [math.log10(abs(v)) for v in neighbours if v != 0]
    if len(logs) < 2:
        return False
    mid = statistics.median(logs)
    return abs(math.log10(abs(earlier)) - mid) <= 1 and (
        latest == 0 or abs(math.log10(abs(latest)) - mid) > 1)


#: The weighted-average counts, whose scale the year's shares outstanding can decide where a later filing gives a
#: count a power of 1000 smaller, as in thousands or millions (BUG-329). A larger one is left to the years around:
#: GRMN's 10-Ks of 2018-19 tag FY2017's counts and shares outstanding in thousands, and its 10-K of 2020 the count
#: in units.
_WEIGHTED_COUNTS = ("weighted_avg_shares_basic", "weighted_avg_shares_diluted")


def _outstanding_sides_with(period: Dict[str, Any], earlier: float) -> bool:
    """Whether the year's shares outstanding side with the earlier filings' weighted count
    over a later filing's figure a power of 1000 below it: within share_scale's 10% of the
    earlier one. HSY's FY2011 10-K tags FY2009's and FY2010's basic counts in thousands
    (227,845 for 227,845,000) and FY2011's too, so the years around side with it; FY2009's
    227,998,276 shares outstanding don't."""
    outstanding = period.get("shares_outstanding")
    if not isinstance(outstanding, (int, float)) or outstanding <= 0:
        return False
    return abs(earlier / outstanding - 1.0) <= _SCALE_TOLERANCE


def _cash_adds_up(sections: List[float], period: Dict[str, Any]) -> bool:
    """Whether a year's cash-flow sections sum to its net change in cash, within 1% of
    the largest, with or without the FX effect and discontinued operations (filers
    differ on which the sections include)."""
    fx = period.get("fx_effect_on_cash") or 0.0
    discontinued = period.get("cash_from_discontinued_operations") or 0.0
    scale = max(abs(s) for s in sections) or 1.0
    return any(abs(sum(sections) + extra - period["net_change_in_cash"]) <= 0.01 * scale
               for extra in (0.0, fx, discontinued, fx + discontinued))


#: Units a share split restates: per-share figures and share counts (BUG-082).
_SPLIT_UNITS = ("USD/shares", "shares")
#: The EPS whose rungs, with net income's, tell a weighted count's scale (BUG-092).
_SCALE_ORACLES = {"weighted_avg_shares_diluted": "eps_diluted", "weighted_avg_shares_basic": "eps_basic"}
#: A split's ratio, new shares per old, is a simple fraction of 3:2 or more either way,
#: up to 50:1 (CMG's of 2024). A split restates each count by it exactly, so two filings'
#: counts for a period give it within 0.5%, their rounding; a reverse merger's restated
#: history doesn't (TMUS's, 1.46 to 1.49 times MetroPCS's counts, isn't 3:2).
_SPLIT_RANGE = (1.45, 52.0)
_SPLIT_TOLERANCE = 0.005


def _split_ratio(ratio: float) -> Optional[float]:
    """The share split a later filing's count over an earlier one's for the same period
    reads as (new shares per old), or None."""
    for x, inverse in ((ratio, False), (1 / ratio, True)):
        if _SPLIT_RANGE[0] <= x <= _SPLIT_RANGE[1]:
            fraction = float(Fraction(x).limit_denominator(4))
            if abs(fraction / x - 1) <= _SPLIT_TOLERANCE:
                return 1 / fraction if inverse else fraction
    return None


def _split_restatements(us_gaap: Dict[str, Any]) -> List[Tuple[str, str, float]]:
    """The share splits the filer's own filings restated: ``[(the last filing date on the
    old basis, the first on the new one, new shares per old share)]``.

    A split restates every share count and per-share figure the filings after it report,
    so a count two filings give for one period at a split's ratio shows one between them.
    Two such figures in overlapping windows make a split, one of them a count: on the cached
    filers, 37 of the 38 the counts alone found are Yahoo's splits, and the other is Arconic's
    1-for-3 of 2016, which Yahoo's history lacks. A lone ratio is a correction or a mis-tag,
    which restates nothing else. A per-share figure restated at a split's ratio counts beside
    a count (GOOGL's 20:1 of 2022 restated one count pair and seven of its diluted EPS, BUG-105),
    never alone: a restated EPS of a few cents can read as any simple fraction. A later filing
    that repeats a figure an earlier one gave for its period restated nothing
    (``_first_filed``): ISRG's FY2021 10-K tags its 2020 quarters' EPS as first filed, before
    its 3:1 split, beside its 10-Q's restated third quarter, which read as a 1-for-3 after it. Nor is an amendment
    that repeats the figure before it the last filing on the old basis: a 10-K/A can be filed after the split
    (BUG-381's), and a window starting on it would miss the split's day (BUG-451).
    """
    pairs: List[Tuple[str, str, float, bool]] = []
    for field in CANONICAL_FIELDS:
        if field.xbrl_unit not in _SPLIT_UNITS:
            continue
        count = field.xbrl_unit == "shares"
        for tag in field.tags:
            by_period: Dict[Tuple[Any, Any], Dict[str, Tuple[float, bool]]] = defaultdict(dict)
            for entry in us_gaap.get(tag, {}).get("units", {}).get(field.xbrl_unit, []):
                val, filed = entry.get("val"), entry.get("filed")
                if entry.get("form", "") in _QUARTERLY_FORMS and filed and isinstance(val, (int, float)) \
                        and (val > 0 if count else val != 0):
                    by_period[(entry.get("start"), entry.get("end"))].setdefault(
                        filed, (float(val), entry.get("form", "").endswith("/A")))
            for by_filed in by_period.values():
                history: List[Tuple[str, float]] = []
                for filed, (val, amended) in sorted(by_filed.items()):
                    if history and amended and val == history[-1][1]:
                        continue  # an amendment repeating its figure can be filed after the split (BUG-451)
                    # a figure an earlier filing gave, after another, is on that filing's basis: no restatement
                    if not history or val == history[-1][1] or all(val != seen for _, seen in history):
                        history.append((filed, val))
                for (before, old), (after, new) in zip(history, history[1:]):
                    ratio = _split_ratio(new / old if count else old / new)
                    if ratio:
                        pairs.append((before, after, ratio, count))
    splits: List[List[Any]] = []  # [last old-basis filing, first new-basis filing, ratio, figures, counts]
    for before, after, ratio, count in sorted(pairs, key=lambda p: (p[1], p[0])):
        for split in splits:
            if split[2] == ratio and before < split[1] and split[0] < after:
                split[0], split[1], split[3] = max(split[0], before), min(split[1], after), split[3] + 1
                split[4] += count
                break
        else:
            splits.append([before, after, ratio, 1, int(count)])
    found = [(before, after, ratio) for before, after, ratio, figures, counts in splits if figures >= 2 and counts]
    # Two filings' views of a period with two splits between them are their product apart (CPRT's FY2022 and FY2023
    # 10-Ks, 4x across its 2:1s of 2022 and 2023): that is no third split where those two show apart (BUG-265).
    return [split for split in found if not _composite(split, [other for other in found if other is not split])]


def _composite(split: Tuple[str, str, float], others: Sequence[Tuple[str, str, float]]) -> bool:
    """Whether two or more of *others* (splits as ``_split_restatements`` gives them), each in a window overlapping
    *split*'s, multiply to its ratio: then *split* is those splits read across both windows at once."""
    before, after, ratio = split
    inside = [other_ratio for other_before, other_after, other_ratio in others
              if other_before < after and before < other_after]
    return any(abs(math.prod(run) / ratio - 1.0) <= 1e-9
               for size in range(2, len(inside) + 1) for run in combinations(inside, size))


def _first_filed(us_gaap: Dict[str, Any], field: Any) -> Dict[Tuple[str, Any, Any, float], str]:
    """The day each figure of *field* was first filed for its period under each of its tags, in a 10-Q or 10-K:
    ``{(tag, start, end, value): filed}``. A later filing that repeats it is on that day's split basis, not its own
    (BUG-105): ISRG's FY2021 10-K, after its 3:1 split, tags Q1 2020's diluted EPS at 2.62 as its 10-Q of 2020-04-17
    did, where the restated figure is 0.87. Another tag's equal figure is no repeat: BF-B's dividends declared in its
    first quarter of FY2016, 0.315 as restated for its 2:1 split, are the dividends paid as first filed."""
    first: Dict[Tuple[str, Any, Any, float], str] = {}
    for tag in field.tags:
        for entry in us_gaap.get(tag, {}).get("units", {}).get(field.xbrl_unit, []):
            val, filed = entry.get("val"), entry.get("filed")
            if entry.get("form", "") in _QUARTERLY_FORMS and filed and isinstance(val, (int, float)):
                key = (tag, entry.get("start"), entry.get("end"), float(val))
                if filed < first.get(key, "9999"):
                    first[key] = filed
    return first


#: A per-share figure the splits between two filings move by half a cent or less reads the same restated.
_SPLIT_UNSEEN = 0.005 + 1e-9


def _basis_day(first: Dict[Tuple[str, Any, Any, float], str], tag: str, key: Tuple[Any, Any], filed: str, val: Any,
               level: Callable[[str], float], windows: Sequence[Tuple[str, str]]) -> str:
    """The filing day whose split basis a figure filed on *filed* under *tag* for the period *key* (start, end) is
    on: its first filing's where a later filing repeats it (``_first_filed``, BUG-105), unless that day falls inside
    a split's window (*windows*: its last filing on the old basis and first on the new, exclusive), whose basis is
    unknown (NDSN's 10-Q of 2011-06-03 is on the basis after its 2:1 split, which the counts date by 2011-09-09), or
    the splits since move it by half a cent or less, as they can a per-share figure, which then reads the same restated
    (SBUX's FY2013 EPS of 0.01, 0.005 after its 2:1)."""
    if not isinstance(val, (int, float)):
        return filed
    day = first.get((tag, key[0], key[1], float(val)), filed)
    if any(before < day < after for before, after in windows):
        return filed
    if abs(val) * abs(1 - level(day) / level(filed)) <= _SPLIT_UNSEEN:
        return filed
    return day


def explain_no_annual_financials(facts: Optional[Dict[str, Any]],
                                 first_filing: Optional[str] = None) -> str:
    """Why a filer's SEC data yields no annual financials, for the run's warnings.

    An empty record otherwise reads like a short history: XOM's new holding
    company had filed only 10-Qs, and TSM reports in IFRS. ``first_filing`` is
    the date its filings are listed from, when that is known.
    """
    taxonomies = (facts or {}).get("facts", {})

    def forms(taxonomy: str) -> List[str]:
        return sorted({entry["form"] for tag in taxonomies.get(taxonomy, {}).values()
                       for unit in tag.get("units", {}).values() for entry in unit if entry.get("form")})

    if not taxonomies.get("us-gaap"):
        if taxonomies.get("ifrs-full"):
            return f"it reports in IFRS ({', '.join(forms('ifrs-full'))}), which isn't mapped"
        return "SEC has no XBRL financial statements for it"
    us_gaap_forms = set(forms("us-gaap"))
    if not us_gaap_forms & _ANNUAL_FORMS:
        report = "20-F" if us_gaap_forms & _FOREIGN_FORMS else "10-K"
        since = f" (its filings listed from {first_filing})" if first_filing else ""
        return f"it has filed no annual report ({report}) yet{since}"
    # Every annual report in another currency (BUG-097): a dollar 6-K or a filing of share counts alone beside them
    # leaves no dollar record either.
    us_gaap = taxonomies["us-gaap"]
    foreign = _foreign_filings(us_gaap)
    annual = {entry.get("accn") or "" for tag in us_gaap.values() for unit in tag.get("units", {}).values()
              for entry in unit if entry.get("form") in _ANNUAL_FORMS}
    if annual <= foreign.keys():
        currencies = sorted({foreign[accn] for accn in annual})
        return (f"it reports in {', '.join(currencies)} ({', '.join(sorted(us_gaap_forms))}), "
                "which isn't converted to dollars")
    return "its annual-report facts give no full fiscal year of a mapped concept"


def explain_stale_annual_financials(facts: Optional[Dict[str, Any]],
                                    latest_period_end: Optional[str]) -> Optional[str]:
    """Why a filer's annual record stops at the period ending *latest_period_end*,
    when its later annual reports are in IFRS (a US-GAAP 20-F filer like TSM, or a
    10-K filer, that moved to IFRS) or in another currency (BUG-077): the record
    otherwise reads as current. None when no such annual report covers a later period
    (comparatives don't count)."""
    if not latest_period_end:
        return None
    taxonomies = (facts or {}).get("facts", {})

    def later(entries: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [e for e in entries if e.get("form") in _ANNUAL_FORMS and str(e.get("end") or "") > latest_period_end]

    ifrs = sorted({e["form"] for tag in taxonomies.get("ifrs-full", {}).values()
                   for unit in tag.get("units", {}).values() for e in later(unit)})
    if ifrs:
        return f"later annual reports are in IFRS ({', '.join(ifrs)}), which isn't mapped"
    us_gaap = taxonomies.get("us-gaap", {})
    foreign = _foreign_filings(us_gaap)
    reports = {(e["form"], foreign[e.get("accn") or ""]) for tag in us_gaap.values()
               for unit in tag.get("units", {}).values() for e in later(unit) if (e.get("accn") or "") in foreign}
    if not reports:
        return None
    currencies = sorted({currency for _, currency in reports})
    forms = sorted({form for form, _ in reports})
    return f"later annual reports are in {', '.join(currencies)} ({', '.join(forms)}), which isn't converted to dollars"


class XBRLParser:
    """
    Parser for XBRL financial data from SEC EDGAR Company Facts API.

    Converts raw XBRL data to structured, human-readable format.
    """

    def __init__(self, logger: Optional[logging.Logger] = None):
        """
        Initialize XBRL parser.

        Args:
            logger: Optional logger instance
        """
        self.logger = logger or logging.getLogger(__name__)

    # ========== Period helpers ==========

    @staticmethod
    def _day_after(value: Optional[str]) -> Optional[str]:
        """The ISO day after *value* (``None`` if it doesn't parse)."""
        day = XBRLParser._parse_iso_date(value)
        return (day + timedelta(days=1)).isoformat() if day is not None else None

    @staticmethod
    def _parse_iso_date(value: Optional[str]) -> Optional[date]:
        """Parse an ISO ``YYYY-MM-DD`` string into a date, or None."""
        if not value:
            return None
        if isinstance(value, str):
            return _iso_date(value)
        try:
            return datetime.strptime(value, "%Y-%m-%d").date()
        except (ValueError, TypeError):
            return None

    def _period_year(self, entry: Dict[str, Any]) -> Optional[int]:
        """Determine the fiscal year a fact *covers*, from the period-**end** year.

        In SEC ``companyfacts`` each fact carries the ``fy`` of the *filing*, not the
        period it represents, so we must derive the year from the fact itself. We use
        the ``end`` date's year because it is consistent across income-statement
        (duration) and balance-sheet (instant) facts of the same fiscal year — both
        end on the fiscal-year-end date. The ``frame`` (e.g. ``CY2025``) is *not*
        used as the primary signal: SEC assigns frames by calendar year, so a
        non-December fiscal year (e.g. a retailer ending Jan 31) would split its
        income statement (``CY2025``) from its balance sheet into different buckets.
        ``frame`` is only a fallback when ``end`` is missing.
        """
        end = self._parse_iso_date(entry.get("end"))
        if end is not None:
            return end.year

        frame = entry.get("frame")
        if frame:
            match = _FRAME_YEAR_RE.search(frame)
            if match:
                return int(match.group(1))
        return None

    def _fiscal_year_from_end(self, end_iso: Optional[str]) -> Optional[int]:
        """Fiscal year a period belongs to, from its period-end date.

        A period's fiscal year is its period-end calendar year, except for a 52/53-week
        filer whose year-end lands in early January (month == 1, day <= 7): that belongs
        to the prior (December) fiscal year. January-end retailers (day 28-31) keep the
        end year. SEC's ``fy`` field is deliberately NOT used — filers mis-stamp it (e.g.
        HON tagged its FY2021 facts as fy=2020).
        """
        end = self._parse_iso_date(end_iso)
        if end is None:
            return None
        if end.month == 1 and end.day <= 7:
            return end.year - 1
        return end.year

    def _span_days(self, entry: Dict[str, Any]) -> Optional[int]:
        """Number of days the fact spans, or None for instant facts (no ``start``)."""
        start = self._parse_iso_date(entry.get("start"))
        end = self._parse_iso_date(entry.get("end"))
        if start is None or end is None:
            return None
        return (end - start).days

    def _is_full_year(self, entry: Dict[str, Any]) -> bool:
        """True for instant facts and for duration facts spanning ~one year.

        Instant facts (balance sheet - no ``start``) always belong to their period
        end year. Duration facts (income/cash flow) are kept only when they cover a
        full year, which excludes the quarterly sub-periods also present in 10-Ks.
        """
        span = self._span_days(entry)
        if span is None:
            return True  # instant fact
        return _FULL_YEAR_MIN_DAYS <= span <= _FULL_YEAR_MAX_DAYS

    @staticmethod
    def _matches_kind(field: Any, entry: Dict[str, Any]) -> bool:
        """A flow (duration) field needs a fact that covers a period, and any field one filed once its date came.

        ``_is_full_year`` accepts instant facts for the balance sheet, but under a
        duration tag an instant is a single event, not the year's value: BAC tags
        each quarterly dividend declaration that way, and the last one (0.24)
        outranked the full-year 0.92 filed under the fallback tag. A period filed
        before its end wasn't over, and a balance filed before its day hadn't come (``_filed_ahead``).
        """
        return (field.kind != DURATION or bool(entry.get("start"))) and not _filed_ahead(entry)

    def _is_quarter(self, entry: Dict[str, Any]) -> bool:
        """True for instant facts and for duration facts spanning ~one quarter."""
        span = self._span_days(entry)
        if span is None:
            return True  # instant fact
        return _QUARTER_MIN_DAYS <= span <= _QUARTER_MAX_DAYS

    def extract_annual_financials(
        self,
        facts: Dict[str, Any],
        years_back: Optional[int] = None,
        sector: Optional[str] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """
        Extract standardized annual (10-K, 20-F or 40-F) financials, keyed by fiscal year.

        Each period dict uses canonical keys (see ``mappings/canonical.py``) so the
        same concept is comparable across companies regardless of which XBRL tag a
        filer used. A ``_source_tags`` map records the tag each value came from, a
        ``_source_filings`` map the filing (``{"accn", "filed", "form"}``), and
        a ``_repairs`` list any later filing's tagging error put right (see
        ``_restore_agreed_figures``).

        Args:
            facts: Raw company facts
            years_back: Number of fiscal years to keep (most recent first).
                ``None`` (default) keeps all available history.
            sector: The filer's sector class (``mappings.sectors``): a bank's has tags left unread
                (``_UNREAD_BY_SECTOR``). ``None`` (default) reads every tag.

        Returns:
            Dictionary organized by fiscal year (string keys).
        """
        us_gaap = _filer_facts(facts, _ANNUAL_VIEW, sector)
        if not us_gaap:
            return {}

        data = self._annual_periods(us_gaap)
        if not _in_dollars(data.values()):
            return {}  # share counts alone aren't a record; the run explains the gap

        sorted_years = sorted(data.keys(), reverse=True)
        if years_back:
            sorted_years = sorted_years[:years_back]
        return {str(y): data[y] for y in sorted_years}

    def extract_annual_vintages(
        self,
        facts: Dict[str, Any],
        years_back: Optional[int] = None,
        keep_year_end: bool = False,
        sector: Optional[str] = None,
    ) -> Dict[str, Dict[str, Dict[str, Any]]]:
        """Every filing's view of each annual period: ``{fiscal_year: {accn: period}}``.

        Unlike :meth:`extract_annual_financials` (which collapses to one value per field
        and period, the latest filed under the best tag, an identity's figures read on one
        basis), this keeps one period dict per *filing* (accession), so a
        restated year retains both its original and restated vintages. Reads the
        already-fetched ``companyfacts`` (every historical instance carries its own
        ``accn``/``filed``); no extra network. Annual reports (10-K, 20-F, 40-F) only.
        With *keep_year_end* each view keeps its year's end (``_year_end``, ``_apply_calendar``), so the snapshot
        builder can drop a view of a year not yet over on its filing's day (BUG-113). *sector* as
        :meth:`extract_annual_financials` reads it.
        """
        us_gaap = _filer_facts(facts, _VINTAGE_VIEW, sector)
        if not us_gaap:
            return {}

        data: Dict[Any, Dict[str, Any]] = {}
        best: Dict[Any, Tuple[int, str]] = {}
        period_frames: Dict[Any, Set[Tuple[str, str]]] = {}
        flow_ends: Dict[Any, Dict[str, str]] = {}  # period -> {flow field: the end of the figure it holds}
        set_aside = self._aside(us_gaap)
        year_ends = self._year_ends(us_gaap)[1]  # each view holds its year's own period alone (BUG-341)

        for field in CANONICAL_FIELDS:
            for priority, tag in enumerate(field.tags):
                tag_data = us_gaap.get(tag)
                if not tag_data:
                    continue
                for entry in tag_data.get("units", {}).get(field.xbrl_unit, []):
                    if entry.get("form", "") not in _ANNUAL_FORMS:
                        continue
                    if not self._matches_kind(field, entry) or not self._is_full_year(entry):
                        continue
                    if _unread(set_aside, field, tag, entry):
                        continue
                    fy = self._fiscal_year_from_end(entry.get("end")) or self._period_year(entry)
                    accn = entry.get("accn")
                    if fy is None or not accn:
                        continue
                    period = (fy, accn)
                    if not _same_period(entry.get("end"), year_ends.get(period)):
                        continue
                    frame = entry.get("frame")
                    if frame:
                        period_frames.setdefault(period, set()).add((entry.get("end"), frame))
                    seed = {
                        "fiscal_year": fy, "accn": accn,
                        "filed_date": entry.get("filed"), "period_end": entry.get("end"),
                        "form": entry.get("form"),
                    }
                    rank = priority + len(field.tags) if _ranks_last(set_aside, field, tag, fy, entry) else priority
                    if self._assign_if_better(data, best, period, seed, field,
                                              rank, tag, entry) and field.kind == DURATION:
                        flow_ends.setdefault(period, {})[field.key] = entry.get("end")

        self._apply_calendar(data, period_frames, flow_ends)
        _mark_summed_costs(us_gaap, data.values())
        _mark_combined_debt(us_gaap, data.values())
        if not keep_year_end:
            for period_dict in data.values():
                period_dict.pop("_year_end", None)  # the annual record's and the snapshots' alone
        if not _in_dollars(data.values()):
            return {}

        nested: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for (fy, accn), period_dict in data.items():
            nested.setdefault(str(fy), {})[accn] = period_dict
        if years_back:
            keep = sorted(nested.keys(), reverse=True)[:years_back]
            nested = {y: nested[y] for y in keep}
        return nested

    def extract_quarterly_financials(
        self,
        facts: Dict[str, Any],
        quarters_back: Optional[int] = None,
        sector: Optional[str] = None,
        splits_found: Optional[List[Tuple[str, str, float]]] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """
        Extract standardized **discrete** quarterly financials, keyed by period-end.

        Income statements and cash-flow statements are reported cumulative-to-date in
        10-Qs (and full-year in the 10-K). We recover true 3-month figures by
        differencing the cumulative ladder anchored at the fiscal-year start
        (``discrete[k] = YTD[k] - YTD[k-1]``), which also yields Q4
        (annual - 9-month YTD). Balance-sheet (instant) facts are captured as
        per-quarter checkpoints. See :meth:`_collect_discrete_flows` /
        :meth:`_collect_instant_checkpoints`. A quarter whose 10-Q tags its long-term
        debt under a concept the field doesn't map reads the 10-Q's line where its
        year-end column is the annual record's figure (``_long_term_debt_lines``, BUG-171), and one whose 10-Q
        tags its short-term debt so likewise (``_short_term_debt_lines``, BUG-292).

        Args:
            facts: Raw company facts
            quarters_back: Number of quarters to keep (most recent first).
                ``None`` (default) keeps all available history.
            sector: as :meth:`extract_annual_financials` reads it.
            splits_found: a list the share splits the filer's own filings restated
                (``_split_restatements``: last old-basis filing, first new-basis filing, ratio)
                are added to, for the store's ``filing_splits`` (BUG-184).

        Returns:
            Dictionary organized by period end date.
        """
        us_gaap = _filer_facts(facts, _QUARTERLY_VIEW, sector)
        if not us_gaap:
            return {}

        periods: Dict[str, Dict[str, Any]] = {}
        frames: Dict[str, set] = {}
        # A year-end figure the annual record puts back (see _restore_agreed_figures) is
        # read the same here: {(field, period end): (the later filing's figure, the one kept)}.
        annual = self._annual_periods(us_gaap)
        restored = {(r["field"], r["period_end"]): (r["dropped"], r["kept"])
                    for period in annual.values() for r in period.get("_repairs", [])}
        # The split basis a filing's figures are on: the product of the splits it came
        # after. Each quarter's per-share figures and counts go onto their year's, and
        # its basis is kept in ``_split_levels`` for the trailing years (BUG-082).
        splits = _split_restatements(us_gaap)
        if splits_found is not None:
            splits_found.extend(splits)
        level: Optional[Callable[[str], float]] = (
            (lambda filed: math.prod(ratio for _, after, ratio in splits if after <= filed)) if splits else None)

        windows = [(before, after) for before, after, _ in splits]
        instants_filed = self._collect_instant_checkpoints(us_gaap, periods, frames, restored, windows)
        for end, (value, tag) in _long_term_debt_lines(us_gaap, annual, periods).items():
            periods[end]["long_term_debt"] = value
            periods[end]["_source_tags"]["long_term_debt"] = tag
        for end, (value, tag) in _short_term_debt_lines(us_gaap, annual, periods).items():
            periods[end]["short_term_debt"] = value
            periods[end]["_source_tags"]["short_term_debt"] = tag
        dollars = _dollar_filings(facts.get("facts", {}).get("us-gaap", {}))
        self._collect_discrete_flows(us_gaap, periods, frames, restored, level, self._aside(us_gaap),
                                     _da_as_filed(dollars), windows, _da_year_filings(dollars))
        if level is not None:
            self._instants_on_year_basis(periods, instants_filed, level)
        self._apply_quarter_calendar(periods, frames)
        _mark_summed_costs(us_gaap, periods.values())  # a quarter read from its own summed figure (BUG-440)
        _mark_combined_debt(us_gaap, periods.values())

        sorted_ends = sorted(periods.keys(), reverse=True)
        if quarters_back:
            sorted_ends = sorted_ends[:quarters_back]
        return {e: periods[e] for e in sorted_ends}

    def _collect_instant_checkpoints(
        self, us_gaap: Dict[str, Any], periods: Dict[str, Dict[str, Any]],
        frames: Dict[str, set], restored: Dict[Tuple[str, str], Tuple[float, float]],
        windows: Sequence[Tuple[str, str]] = (),
    ) -> Dict[Tuple[str, str], str]:
        """Balance-sheet (instant) values at every quarter-end (10-Q and 10-K), with the
        year-end figures the annual record puts back (*restored*). A figure dated after its
        filing's day is no checkpoint: that date hadn't come (CCI's 10-Qs for 2026 tag treasury
        stock of 0 at 2026-12-31, which made an empty quarter; BUG-386, as ``_filed_ahead`` for
        a flow). Returns when each share count was filed, the day it was first filed where a later filing repeats
        it (``_first_filed``) and that day is in no split's window (*windows*, ``_basis_day``):
        ``{(period end, field): filed}``."""
        best: Dict[Tuple[str, str], Tuple[int, str]] = {}
        for field in CANONICAL_FIELDS:
            if field.kind != INSTANT:
                continue
            for priority, tag in enumerate(field.tags):
                for entry in us_gaap.get(tag, {}).get("units", {}).get(field.xbrl_unit, []):
                    if entry.get("form", "") not in _QUARTERLY_FORMS:
                        continue
                    if entry.get("start"):  # instant facts have no start
                        continue
                    end = entry.get("end")
                    filed = entry.get("filed") or ""
                    if not end or (filed and end > filed):
                        continue
                    if entry.get("frame"):
                        frames.setdefault(end, set()).add(entry["frame"])
                    bkey = (end, field.key)
                    cur = best.get(bkey)
                    if cur is not None and not (
                        priority < cur[0] or (priority == cur[0] and filed >= cur[1])
                    ):
                        continue
                    best[bkey] = (priority, filed)
                    pd_ = periods.setdefault(end, {"period_end": end})
                    pd_[field.key] = entry.get("val")
                    pd_.setdefault("_source_tags", {})[field.key] = tag
        for (key, end), (dropped, kept) in restored.items():
            value = periods.get(end, {}).get(key)
            if isinstance(value, (int, float)) and _agree(value, dropped):
                periods[end][key] = kept
        # a count a later filing repeats is on its first filing's split basis (_first_filed, BUG-105)
        split_fields = [f for f in CANONICAL_FIELDS if f.kind == INSTANT and f.xbrl_unit == "shares"]
        first = {f.key: _first_filed(us_gaap, f) for f in split_fields}
        out: Dict[Tuple[str, str], str] = {}
        for (end, key), (_, filed) in best.items():
            if key in first:
                value, tag = periods[end].get(key), periods[end]["_source_tags"][key]
                day = first[key].get((tag, None, end, float(value)), filed) \
                    if isinstance(value, (int, float)) else filed
                out[(end, key)] = filed if any(before < day < after for before, after in windows) else day
        return out

    def _instants_on_year_basis(self, periods: Dict[str, Dict[str, Any]],
                                filed_at: Dict[Tuple[str, str], str], level: Callable[[str], float]) -> None:
        """Put each quarter-end share count on its year's split basis, that of the year's
        latest-filed one: its year end's, which the annual record has (BUG-082)."""
        years: Dict[Tuple[Any, str], List[str]] = defaultdict(list)
        for (end, key) in filed_at:
            fy = periods.get(end, {}).get("fiscal_year")
            if fy is not None:
                years[(fy, key)].append(end)
        for (_, key), ends in years.items():
            basis = level(max(filed_at[(end, key)] for end in ends))
            for end in ends:
                value = periods[end].get(key)
                if isinstance(value, (int, float)):
                    periods[end][key] = value * basis / level(filed_at[(end, key)])
                    periods[end].setdefault("_split_levels", {})[key] = basis

    def _year_basis(self, chosen: Dict[Tuple[str, str], Tuple[int, str, Any]],
                    level: Callable[[str], float]) -> Dict[Tuple[str, str], float]:
        """The split basis each of a field's figures goes onto: its year's, that of the
        latest filing of the year's full-year figure (else of its latest), which is the
        annual record's (BUG-082). A figure no year-to-date ladder reaches keeps its own."""
        ladders: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
        for (start, end), (_p, filed, _v) in chosen.items():
            ladders[start].append((end, filed))
        year_filed: Dict[str, str] = {}  # period end -> its year's latest filing
        for start, rungs in ladders.items():
            if len(rungs) < 2:
                continue
            full_year = [filed for end, filed in rungs if (self._span(start, end) or 0) >= _FULL_YEAR_MIN_DAYS]
            anchor = max(full_year) if full_year else max(filed for _, filed in rungs)
            for end, _ in rungs:
                year_filed[end] = max(year_filed.get(end, ""), anchor)
        return {(start, end): level(year_filed.get(end, filed)) for (start, end), (_p, filed, _v) in chosen.items()}

    @staticmethod
    def _rungs_on_one_scale(chosen: Dict[Tuple[str, str], Tuple[int, str, Any]],
                            income: Dict[Tuple[str, str], Any], eps: Dict[Tuple[str, str], Any]) -> None:
        """Put a weighted count's rungs on one scale (BUG-092): a rung whose own net income
        over EPS implies it times a power of 1000 is rescaled by that power (share_scale's
        rule) when another rung of its year, as filed, is near the result, since an EPS
        can be the mis-scaled figure (TMO's nine months of 2008 at 1,580,000 a share); a
        rung without a usable EPS takes the scale its year's checked rungs have. A rung no
        year checks is left as filed."""
        ladder_of_end: Dict[str, str] = {}  # a period end -> its year's ladder (start)
        ends_by_start: Dict[str, List[str]] = defaultdict(list)
        for start, end in chosen:
            ends_by_start[start].append(end)
        for start, ends in ends_by_start.items():
            if len(ends) >= 2:
                for end in ends:
                    ladder_of_end.setdefault(end, start)
        filed_by_year: Dict[str, List[Tuple[Tuple[str, str], float]]] = defaultdict(list)
        for key, (_p, _f, val) in chosen.items():
            if isinstance(val, (int, float)) and val > 0:
                filed_by_year[ladder_of_end.get(key[1], key[0])].append((key, val))
        checked: Dict[str, List[float]] = defaultdict(list)
        unchecked: List[Tuple[str, str]] = []
        for key, (priority, filed, val) in list(chosen.items()):
            if not isinstance(val, (int, float)) or val <= 0:
                continue
            year = ladder_of_end.get(key[1], key[0])
            net_income, per_share = income.get(key), eps.get(key)
            if isinstance(net_income, (int, float)) and isinstance(per_share, (int, float)) \
                    and net_income and per_share:
                implied = abs(net_income / per_share)
                scale = _best_scale(val, implied)
                if scale is not None and any(0.5 <= val * scale / other <= 2.0
                                             for other_key, other in filed_by_year[year] if other_key != key):
                    val *= scale
                    chosen[key] = (priority, filed, val)
                if abs(val / implied - 1.0) <= _SCALE_TOLERANCE:
                    checked[year].append(val)
                    continue
            unchecked.append(key)
        for key in unchecked:
            reference = checked.get(ladder_of_end.get(key[1], key[0]))
            priority, filed, val = chosen[key]
            if reference:
                scale = _best_scale(val, statistics.median(reference))
                if scale is not None:
                    chosen[key] = (priority, filed, val * scale)

    def _da_bases(self, start: str, points: List[Tuple[str, Any]],
                  picked: Dict[Tuple[str, str], Tuple[Dict[str, Any], str]],
                  as_filed: Dict[Tuple[str, str, str], Dict[str, float]],
                  year_filings: Optional[Dict[Tuple[str, str], List[Tuple[Dict[str, str], Dict[str, float]]]]] = None
                  ) -> Tuple[Optional[List[Tuple[str, Any]]], Optional[Tuple[float, Optional[str], str]],
                             Optional[Dict[str, str]]]:
        """Whether a year's D&A ladder (*points*, sorted, from *start*) sits on two bases, its 10-K's holding an
        amortization its 10-Qs' leave out (BUG-275): ``(the ladder on the 10-K's basis, carry, supplier)``, else
        ``(None, None, None)``; *carry*, for the year after it (``_da_carried``), is the difference a day, the line's
        tag (None for the depreciation and an amortization read together) and the 10-K's filing day. *supplier* is the
        10-K that supplies the spread (BUG-395): the first of the year's 10-Ks (*year_filings*, ``_da_year_filings``)
        to give the year every D&A figure the 10-K read gives it, so the amortization or the line one first tags (AVGO's
        FY2024 amortization, first in its 10-K of 2025-12-18; SWK's FY2020 DepreciationDepletionAndAmortization line,
        first in its 10-K of 2023-02-23) and not merely the year's first 10-K; that 10-K's filing where none is listed.
        The fourth quarter is the year less nine months, so a basis apart puts the whole difference in it (AVGO's
        FY2024: $9.42B beside quarters of $0.14B).

        The test is the filings' tags, never the figures' size, so seasonality and an acquisition move nothing. The
        10-K tags the year under the nine months' tag (*as_filed*, the facts before D&A's rules set any aside or
        combine them), below the year's D&A, and at or above the nine months, which the 10-Q tags so: the 10-Qs'
        figures are that line's, the difference what they leave out. That needs the tag to be the depreciation alone
        (AVGO's 10-Qs tag Depreciation, its 10-K the amortization of intangibles too), or the 10-Q to tag an
        amortization apart, with the difference one the 10-K tags for the year or the 10-K's own figure under the tag
        its depreciation line (BUG-274: SWK's FY2023 $432.4M beside $625.1M, HD's FY2026). Each rung to date goes onto
        its filing's figure under the tag (HD's FY2025 first quarter, combined with its amortization, onto its line)
        plus the difference's share by days to its end, so the quarters sum to the year. The reverse, 10-Qs whose D&A
        holds more than the 10-K's year (GOOGL's 2025: the 10-Qs combined with their amortization, the 10-K tags none),
        is left as it is: its fourth quarter the year less nine months. Read from the facts given, so a year whose 10-K
        isn't filed yet has no year here (``_da_carried`` carries the last one's difference)."""
        if len(points) < 2 or not all(isinstance(val, (int, float)) for _, val in points):
            return None, None, None
        (end_y, year), (end_9, nine) = points[-1], points[-2]
        (fact_y, _), (fact_9, tag_9) = picked[(start, end_y)], picked[(start, end_9)]
        if (self._span(start, end_y) or 0) < _FULL_YEAR_MIN_DAYS or not str(fact_y.get("form", "")).startswith("10-K"):
            return None, None, None
        year_filed = as_filed.get((fact_y.get("accn"), start, end_y), {})
        nine_filed = as_filed.get((fact_9.get("accn"), start, end_9), {})

        def as_tagged(end: str, val: float) -> bool:  # a rung its filing tags so, not one D&A's rules made
            fact, tag = picked[(start, end)]
            filed = as_filed.get((fact.get("accn"), start, end), {}).get(tag)
            return filed is not None and _agree(val, filed)

        def filed(end: str, tag: str) -> Optional[float]:  # a rung's filing's figure under *tag*
            return as_filed.get((picked[(start, end)][0].get("accn"), start, end), {}).get(tag)

        depreciation_9, depreciation_y = nine_filed.get(_DEPRECIATION), year_filed.get(_DEPRECIATION)
        line: Optional[float] = None
        lines: List[Optional[float]] = []
        basis: Optional[str] = None
        if as_tagged(end_9, nine):
            # the 10-Qs' figure under its tag; the depreciation alone where it is the 10-Q's Depreciation too (F's)
            basis = _DEPRECIATION if depreciation_9 is not None and _agree(nine, depreciation_9) else tag_9
            line = year_filed.get(basis)
            lines = [filed(end, basis) for end, _ in points[:-1]]
        elif depreciation_9 is not None and depreciation_y is not None:
            # the 10-Qs' depreciation and amortization read together (BUG-170) beside a 10-K total larger than its own
            # two (SYK's)
            both = [tag for tag in _AMORTIZATION if tag in nine_filed and tag in year_filed
                    and _agree(depreciation_9 + nine_filed[tag], nine)]
            if both:
                line = depreciation_y + year_filed[both[0]]
                lines = [val for _, val in points[:-1]]
        # and the fourth quarter on the 10-Qs' basis no further below the first three's mean than half the difference,
        # else the 10-Qs were on the 10-K's basis after all (KEY's FY2024: nine months of $68M beside $73M and $91M)
        if line is not None and None not in lines and year > line and not _agree(year, line) \
                and (nine <= line or _agree(nine, line)) and line - nine - nine / 3 > -(year - line) / 2:
            gap, year_days = year - line, self._span(start, end_y) or 1
            filings = (year_filings or {}).get((start, end_y), [])
            read = next((view for filing, view in filings if filing["accn"] == fact_y.get("accn")), None)
            supplier = next((filing for filing, view in filings if read is not None and all(
                tag in view and _agree(view[tag], value) for tag, value in read.items())), _filing_of(fact_y))
            return ([(end, figure + gap * (self._span(start, end) or 0) / year_days)
                     for (end, _), figure in zip(points[:-1], lines) if figure is not None] + points[-1:],
                    (gap / year_days, basis, fact_y.get("filed") or ""), supplier)
        return None, None, None

    def _da_carried(self, start: str, points: List[Tuple[str, Any]],
                    picked: Dict[Tuple[str, str], Tuple[Dict[str, Any], str]],
                    as_filed: Dict[Tuple[str, str, str], Dict[str, float]],
                    carry: Tuple[float, Optional[str], str]) -> Optional[List[Tuple[str, Any]]]:
        """A year with no 10-K yet after a year ``_da_bases`` spread onto its 10-K's basis (BUG-275): each rung to date
        (*points*, sorted, from *start*) on that year's line plus the last 10-K's difference a day (*carry*), as a
        year with no 10-K yet is read as the last 10-K was (BUG-332), so the trailing years stay on one basis (BR's,
        F's, TTWO's latest). None where a rung's filing came before that 10-K's, so a quarter never reads a 10-K
        filed after it, or tags no figure on the line."""
        per_day, basis, since = carry
        out: List[Tuple[str, Any]] = []
        for end, val in points:
            fact, _ = picked[(start, end)]
            here = as_filed.get((fact.get("accn"), start, end), {})
            if not isinstance(val, (int, float)) or (fact.get("filed") or "") < since:
                return None
            if basis is not None:
                line = here.get(basis)
            else:  # the depreciation and an amortization read together (SYK's)
                depreciation = here.get(_DEPRECIATION)
                line = val if depreciation is not None and any(
                    _agree(depreciation + here[tag], val) for tag in _AMORTIZATION if tag in here) else None
            if line is None:
                return None
            out.append((end, line + per_day * (self._span(start, end) or 0)))
        return out

    def _collect_discrete_flows(
        self, us_gaap: Dict[str, Any], periods: Dict[str, Dict[str, Any]],
        frames: Dict[str, set], restored: Dict[Tuple[str, str], Tuple[float, float]],
        level: Optional[Callable[[str], float]] = None,
        set_aside: FrozenSet[Tuple[str, str, Any]] = frozenset(),
        as_filed: Optional[Dict[Tuple[str, str, str], Dict[str, float]]] = None,
        windows: Sequence[Tuple[str, str]] = (),
        year_filings: Optional[Dict[Tuple[str, str], List[Tuple[Dict[str, str], Dict[str, float]]]]] = None,
    ) -> None:
        """Discrete quarterly flows via cumulative-ladder differencing.

        For each flow (duration) field, dedup facts per (start, end), then group by
        the fiscal-period ``start``. Within each cumulative ladder (a start group with
        >= 2 points) difference consecutive year-to-date values into 3-month figures,
        guarding that each increment spans ~one quarter so missing rungs don't produce
        multi-quarter blobs. A full-year rung reads the figure the annual record puts
        back (*restored*), so the fourth quarter is the restored year less nine months.
        With *level* (the split basis of a filing date), per-share figures and counts go
        onto their year's basis first. A full-year figure in *set_aside* (``(field, tag,
        fiscal year)``, see ``_revenue_set_aside``) ranks after every other tag. An outflow
        stored as a size differences the totals' sizes, and a total that shrinks gives no
        quarter (BUG-111); a net outflow's totals, as paid, difference as filed (BUG-127), but
        a total of payments that falls by half or more gives none (BUG-140). A
        year's ladder is one rung until its second 10-Q, its first quarter's own 3-month
        figure, which fills that quarter after every ladder (BUG-124). A figure filed before its
        period ended is no rung (``_filed_ahead``, BUG-370). A year whose 10-K's D&A and 10-Qs' sit
        on two bases (*as_filed*, ``_da_bases``) has its quarters on the 10-K's, each naming the
        10-K that supplies the spread (*year_filings*) in its ``_source_filings`` (BUG-395), and
        the year after one so spread, with no 10-K yet, carries its difference
        (``_da_carried``) (BUG-275). A fourth quarter whose year and nine months were last filed in two vintages
        (a year a later 10-K restated beside nine months filed before it) is differenced on one
        (``_on_one_vintage``, BUG-430); a second or third quarter's rung is read so where a filing of that vintage
        states the quarter and the rung's other neighbour stood beside it before it was restated
        (``_rungs_on_one_vintage``, BUG-448), unless that moves the rung's other quarter off a figure a filing states
        onto one none states (BUG-455).
        """
        oracle_rungs: Dict[str, Dict[Tuple[str, str], Any]] = {}  # net income's and EPS's, for the counts' scale
        # the years a 10-K closes, in any field (BUG-146): a 10-Q's span of a year is one only where a 10-K reports it
        years_closed = {(entry.get("start"), entry.get("end")) for field in CANONICAL_FIELDS if field.kind == DURATION
                        for tag in field.tags
                        for entry in us_gaap.get(tag, {}).get("units", {}).get(field.xbrl_unit, [])
                        if str(entry.get("form", "")).startswith("10-K")}
        for field in CANONICAL_FIELDS:
            if field.kind != DURATION:
                continue
            # Dedup per (start, end): higher-priority tag, then most-recently-filed.
            chosen: Dict[Tuple[str, str], Tuple[int, str, Any]] = {}
            picked: Dict[Tuple[str, str], Tuple[Dict[str, Any], str]] = {}  # each figure's fact and tag
            closed: Set[Tuple[str, str]] = set()  # the spans a 10-K reports: periods that are over
            # every figure of each span the ladder could read, (rank, filed, value) in its order (BUG-430)
            history: Dict[Tuple[str, str], List[Tuple[int, str, Any]]] = defaultdict(list)
            for priority, tag in enumerate(field.tags):
                for entry in us_gaap.get(tag, {}).get("units", {}).get(field.xbrl_unit, []):
                    if entry.get("form", "") not in _QUARTERLY_FORMS:
                        continue
                    start, end = entry.get("start"), entry.get("end")
                    if not start or not end or _unread(set_aside, field, tag, entry) or _filed_ahead(entry):
                        continue
                    span = self._span(start, end)
                    if span is None or span > _FULL_YEAR_MAX_DAYS:
                        continue  # ignore multi-year facts
                    if entry.get("frame"):
                        frames.setdefault(end, set()).add(entry["frame"])
                    rank = priority
                    if span >= _FULL_YEAR_MIN_DAYS and (field.key, tag, self._annual_fy(entry)) in set_aside:
                        rank += len(field.tags)  # a revenue figure that isn't the year's (never a count)
                    elif (field.key, tag, _fact_key(entry)) in set_aside:
                        rank += len(field.tags)  # a to-common figure its filing's EPS doesn't divide
                    filed = entry.get("filed") or ""
                    key = (start, end)
                    if entry.get("form", "").startswith("10-K"):
                        closed.add(key)
                    history[key].append((rank, filed, entry.get("val")))
                    cur = chosen.get(key)
                    if cur is not None and not (
                        rank < cur[0] or (rank == cur[0] and filed >= cur[1])
                    ):
                        continue
                    chosen[key] = (rank, filed, entry.get("val"))
                    picked[key] = (entry, tag)
            for (start, end), (priority, filed, val) in list(chosen.items()):
                fix = restored.get((field.key, end))
                span = self._span(start, end)
                if fix is None or not isinstance(val, (int, float)) or span is None or span < _FULL_YEAR_MIN_DAYS:
                    continue
                dropped, kept = fix  # magnitudes for a SIGN_ABS field; the rung keeps its sign
                if field.sign == SIGN_ABS and _agree(abs(val), dropped):
                    chosen[(start, end)] = (priority, filed, math.copysign(kept, val))
                elif field.sign != SIGN_ABS and _agree(val, dropped):
                    chosen[(start, end)] = (priority, filed, kept)

            # A split restates only the filings after it, so a year's rungs can sit on two
            # bases: AMZN's FY2020 from a 10-K after its 20:1 split, its nine months from a
            # 10-Q before, and Q4 read -25.63 (BUG-082). Each goes onto its year's basis.
            # A figure a later filing repeats is on its first filing's basis (_first_filed, BUG-105).
            shares = field.xbrl_unit == "shares"
            basis: Dict[Tuple[str, str], float] = {}
            if level is not None and field.xbrl_unit in _SPLIT_UNITS:
                first = _first_filed(us_gaap, field)
                on_basis = {key: (p, _basis_day(first, picked[key][1], key, f, v, level, windows), v)
                            for key, (p, f, v) in chosen.items()}
                basis = self._year_basis(on_basis, level)
                for key, year_level in basis.items():
                    priority, filed, val = chosen[key]
                    if isinstance(val, (int, float)):
                        moved = year_level / level(on_basis[key][1])
                        chosen[key] = (priority, filed, val * moved if shares else val / moved)

            # A later filing can re-tag a year's count in thousands or millions beside its
            # other rungs in units (MCD's FY2021 as 751.8, its nine months 751.9M), and the
            # fourth quarter, the year's share-days less the nine months', read -2,223.0M
            # (BUG-092): each rung goes onto the scale its own net income and EPS imply
            # (share_scale's rule), and one without them onto its year's.
            if field.key in _SCALE_ORACLES:
                self._rungs_on_one_scale(chosen, oracle_rungs.get("net_income", {}),
                                         oracle_rungs.get(_SCALE_ORACLES[field.key], {}))
            if field.key in ("net_income", "eps_basic", "eps_diluted"):
                oracle_rungs[field.key] = {key: val for key, (_p, _f, val) in chosen.items()}
            if shares:  # a count at or below zero (a filed zero) is no count, and no baseline
                chosen = {key: rung for key, rung in chosen.items()
                          if not isinstance(rung[2], (int, float)) or rung[2] > 0}

            # a second or third quarter's two rungs on one vintage, where a filing of it states the quarter and the
            # rung read as then leaves its other quarter on one vintage too (BUG-448); the fourth quarter's are
            # paired below (BUG-430)
            if field.xbrl_unit not in _SPLIT_UNITS and field.key != "depreciation_amortization":
                self._rungs_on_one_vintage(chosen, history, field.sign)

            # Group by fiscal-period start -> cumulative ladders.
            ladders: Dict[str, List[Tuple[str, Any]]] = defaultdict(list)
            for (start, end), (_p, _f, val) in chosen.items():
                ladders[start].append((end, val))

            # A weighted-average share count isn't additive (BUG-074): a quarter's is its
            # own 3-month figure, which 10-Qs tag, and otherwise (Q4: 10-Ks don't tag it)
            # the year-to-date share-days less the previous rung's, over the quarter's days.
            own: Dict[str, Tuple[Any, str, Optional[float]]] = {}
            for (start, end), (priority, _f, val) in chosen.items() if shares else ():
                days = self._span(start, end)
                if isinstance(val, (int, float)) and val > 0 and days is not None \
                        and _QUARTER_MIN_DAYS <= days <= _QUARTER_MAX_DAYS:
                    own[end] = (val, field.tags[priority], basis.get((start, end)))

            # A quarter's own EPS, the figure its derived one rounds to (BUG-335): {end: (value, tag)}.
            own_eps: Dict[str, Tuple[float, str]] = {}
            for (start, end), (priority, _f, val) in chosen.items() if field.key in _OWN_QUARTER_EPS else ():
                days = self._span(start, end)
                if isinstance(val, (int, float)) and days is not None \
                        and _QUARTER_MIN_DAYS <= days <= _QUARTER_MAX_DAYS:
                    own_eps[end] = (val, field.tags[priority])

            def assign(end: str, value: Any, source: str, start: str, ladder_fy: Optional[int],
                       split_level: Optional[float], filing: Optional[Dict[str, str]] = None) -> None:
                pd_ = periods.setdefault(end, {"period_end": end})
                if field.key not in pd_:
                    pd_[field.key] = value
                    pd_.setdefault("_source_tags", {})[field.key] = source
                    if split_level is not None:
                        pd_.setdefault("_split_levels", {})[field.key] = split_level
                    if filing is not None:  # a spread's supplying 10-K, which dates it in the history (BUG-395)
                        pd_.setdefault("_source_filings", {})[field.key] = dict(filing)
                pd_.setdefault("fiscal_quarter", self._fiscal_quarter_from_span(self._span(start, end)))
                pd_.setdefault("fiscal_year", ladder_fy)

            # A year still open belongs to the year starting on its start day: as its own full-year
            # figure dates it, or the year after the one ending the day before. Its latest end's
            # calendar year put a January year's quarters before its 10-K in the year before theirs,
            # beside that year's own (BUG-124). A period a 10-K closes keeps its end's year, as
            # before: NOW's July-December 2011 between its June and calendar years. A year is one a
            # 10-K closes (in any field: BXP's 10-Q tags its 2010 dividends a share for the year its 10-K
            # reports): a 10-Q's trailing twelve months (AMZN's) are no year, and the quarter after them no
            # year's first (BUG-146).
            year_of_start: Dict[str, Optional[int]] = {}
            year_spans = [(start, end) for start, end in chosen
                          if (self._span(start, end) or 0) >= _FULL_YEAR_MIN_DAYS and (start, end) in years_closed]
            for start, end in year_spans:
                year_of_start[start] = self._fiscal_year_from_end(end)
            for start, end in year_spans:
                year, after = self._fiscal_year_from_end(end), self._day_after(end)
                if year is not None and after is not None:
                    year_of_start.setdefault(after, year + 1)

            # D&A's years on two bases (BUG-275), and the year after each one spread, which carries its difference
            bases: Dict[str, Tuple[Optional[List[Tuple[str, Any]]], Optional[Tuple[float, Optional[str], str]],
                                   Optional[Dict[str, str]]]] = {}
            if field.key == "depreciation_amortization" and as_filed:
                for start, points in ladders.items():
                    points.sort()
                    bases[start] = self._da_bases(start, points, picked, as_filed, year_filings)
            carried = {self._day_after(ladders[start][-1][0]): carry for start, (_, carry, _) in bases.items()
                       if carry is not None}
            for start, points in ladders.items():
                if len(points) < 2:
                    continue  # not a cumulative ladder (isolated 3-month fact)
                points.sort()
                # The fiscal year this ladder belongs to: a closed period's latest end's (the date
                # rule), an open one's start's.
                ladder_fy = None if (start, points[-1][0]) in closed else year_of_start.get(start)
                if ladder_fy is None:
                    ladder_fy = self._fiscal_year_from_end(points[-1][0])
                # the year's 10-K holds an amortization its 10-Qs' D&A leaves out: each rung to date, on the 10-Qs'
                # line, takes its share by days, so Q1-Q3 hold their estimate and the fourth quarter the rest
                spread, _, supplier = bases.get(start, (None, None, None))
                derived = _DA_SPREAD
                if spread is None and start in carried \
                        and (self._span(start, points[-1][0]) or 0) < _FULL_YEAR_MIN_DAYS:
                    # a year with no 10-K yet after a spread one: its rungs carry the last 10-K's difference a day
                    spread, derived = self._da_carried(start, points, picked, as_filed, carried[start]), _DA_CARRIED
                if spread is not None:
                    points = spread
                prev_end, prev_val = start, 0.0
                for end, val in points:
                    inc_span = self._span(prev_end, end)
                    if end in own:
                        # an own count makes a quarter where the ladder steps one quarter, as a derived one does,
                        # else fills (and dates) only one the filings hold: a 10-K re-dating a year's first quarter
                        # six days after its 10-Q's (ADI's 2011-02-04 beside 2011-01-29) makes none (BUG-096)
                        if end in periods or (inc_span is not None
                                              and _QUARTER_MIN_DAYS <= inc_span <= _QUARTER_MAX_DAYS):
                            own_val, own_tag, own_level = own[end]
                            assign(end, own_val, own_tag, start, ladder_fy, own_level)
                    elif isinstance(val, (int, float)) and inc_span is not None \
                            and _QUARTER_MIN_DAYS <= inc_span <= _QUARTER_MAX_DAYS:
                        prev = prev_val if isinstance(prev_val, (int, float)) else 0.0
                        # the fourth quarter, the year less the nine months (the first three's rungs are read on
                        # one vintage before, BUG-448). Not D&A: its rungs are read as the year's latest 10-K reads
                        # the line (BUG-338), and its years on two bases are spread (BUG-275)
                        paired = None if (prev_end == start or field.xbrl_unit in _SPLIT_UNITS
                                          or field.key == "depreciation_amortization"
                                          or (self._span(start, end) or 0) < _FULL_YEAR_MIN_DAYS) \
                            else _on_one_vintage(history, chosen, (start, prev_end), (start, end))
                        if paired is not None:  # the year and the nine months on one vintage (BUG-430)
                            to, since = (paired[1], prev) if paired[0] == (start, end) else (val, paired[1])
                            size = abs if field.sign == SIGN_ABS else (lambda x: x)
                            # never where it would take a quarter below zero the latest figures keep at or above it:
                            # the figure as then was the error a later filing corrected (HAS's FY2016 revenue $2.19B
                            # beside nine months of $3.4B)
                            if not size(to) - size(since) < 0 <= size(val) - size(prev):
                                val, prev = to, since
                        if shares:
                            ytd_days, prev_days = self._span(start, end) or 0, self._span(start, prev_end) or 0
                            discrete = (val * ytd_days - prev * prev_days) / inc_span
                            keep = discrete > 0  # never a count at or below zero (BUG-092)
                        elif field.sign == SIGN_ABS:
                            # An outflow can be tagged either sign, even within one year (LLY's 10-Qs
                            # negative, its 10-K positive), so its quarter is what the year-to-date
                            # total's size grew by. A total that shrinks is a later filing's other
                            # basis (INTU's 10-K puts capitalized software apart): no quarter (BUG-111).
                            discrete = abs(val) - abs(prev)
                            keep = discrete >= 0
                        elif field.sign == SIGN_NET and 0 <= val < prev / 2:
                            # A net outflow differences as filed, a total below zero an inflow (BUG-127),
                            # but a total of payments that falls by half or more is two bases (GE's FY2017,
                            # restated to $2,722M, beside nine months as first filed, $6,053M) or a
                            # filing's own rungs (JNJ's Q1 2026 $17,500M, six months $263M): no quarter,
                            # as BUG-111 left it. A smaller fall is a true-up (ABBV's 2012) (BUG-140).
                            discrete, keep = val - prev, False
                        else:
                            discrete, keep = val - prev, True
                        source = "derived:ytd_diff" if spread is None else derived
                        if end in own_eps and abs(own_eps[end][0] - discrete) <= _EPS_ROUNDING:
                            discrete, source = own_eps[end]
                        if keep:
                            assign(end, discrete, source, start, ladder_fy, basis.get((start, end)), supplier)
                    prev_end, prev_val = end, val  # (a gap resets the baseline)
            if not shares:
                # A year's ladder is one rung until its second 10-Q: the first quarter's own
                # 3-month figure, from the day a year starts. It fills that quarter where the
                # filings hold it (its balance sheet), after every ladder, so it displaces no
                # derived figure (BUG-124); other lone 3-month figures stay unread.
                for start, points in ladders.items():
                    if len(points) != 1 or year_of_start.get(start) is None:
                        continue
                    end, val = points[0]
                    span = self._span(start, end)
                    if end in periods and isinstance(val, (int, float)) and span is not None \
                            and _QUARTER_MIN_DAYS <= span <= _QUARTER_MAX_DAYS:
                        source = field.tags[chosen[(start, end)][0]]
                        first = self._da_carried(start, points, picked, as_filed, carried[start]) \
                            if start in carried and as_filed else None
                        if first is not None:  # a first quarter after a spread year carries its difference too
                            val, source = first[0][1], _DA_CARRIED
                        assign(end, abs(val) if field.sign == SIGN_ABS else val, source,
                               start, year_of_start[start], basis.get((start, end)))
            for end, (value, tag, own_level) in own.items():  # quarters no year-to-date ladder reaches
                if end in periods and field.key not in periods[end]:
                    periods[end][field.key] = value
                    periods[end].setdefault("_source_tags", {})[field.key] = tag
                    if own_level is not None:
                        periods[end].setdefault("_split_levels", {})[field.key] = own_level

    def _rungs_on_one_vintage(self, chosen: Dict[Tuple[str, str], Tuple[int, str, Any]],
                              history: Dict[Tuple[str, str], List[Tuple[int, str, Any]]], sign: str) -> None:
        """Reads a rung of a second or third quarter's step as of the other rung's last filing (``_on_one_vintage``),
        in *chosen*, where a filing of that vintage states the quarter so and the rung's other neighbour, as kept, was
        filed before the rung was restated (BUG-448). A rung is one figure in both its steps, so a year's quarters
        still sum to a filing's view of it. GE's first quarter of 2009, $14.3B in its 10-K of 2011 (its goods alone),
        beside the half year's $77.5B of its 10-Q of 2010, made a second
        quarter of $63.3B: the first quarter as that 10-Q's year read it, $38.4B, gives the $39.1B the 10-Q states.
        The quarter as then is the figure the re-read rung's filing or the other rung's tags for it, under their tag:
        AEP's 10-Q of 2023-11-02 tags its nine months' net income as the half year's $916.5M, a third quarter of $0
        no filing states. Not where the other neighbour was restated with the rung or first filed after: WY's half
        year of 2015 as first filed, $2.86B, beside nine months restated with it for the cellulose fibers it sold
        ($3.12B); OXY's nine months of 2019 as filed in 2019 beside its year as restated in 2021. Nor where the
        rung's other quarter, at or above zero as last filed, would go below it; nor where that quarter, as last filed,
        is a figure a filing states for it (under any of the field's tags) and the rung as then would make it one no
        filing states: a neighbour filed before the rung was restated can be on the restated basis already. HWM's
        nine months of 2021 interest expense, $201M in both years' 10-Qs, which state the third quarter as $63M both
        times, beside a half year of $161M restated to $138M: the half year as then gave the $89M second quarter its
        first 10-Q states, and a third quarter of $40M (BUG-455)."""
        size: Callable[[float], float] = abs if sign == SIGN_ABS else (lambda x: x)
        ladders: Dict[str, List[str]] = defaultdict(list)
        for start, end in chosen:
            ladders[start].append(end)
        for start, ends in ladders.items():
            keys = [(start, end) for end in sorted(ends)]

            def step(rungs: Dict[Tuple[str, str], Tuple[int, str, Any]], to: int) -> Optional[float]:
                top, bottom = rungs[keys[to]][2], rungs[keys[to - 1]][2] if to else 0.0
                if not isinstance(top, (int, float)) or not isinstance(bottom, (int, float)):
                    return None
                return size(top) - size(bottom)
            for i in range(1, len(keys)):
                inc_span = self._span(keys[i - 1][1], keys[i][1])
                if (self._span(start, keys[i][1]) or 0) >= _FULL_YEAR_MIN_DAYS or inc_span is None \
                        or not _QUARTER_MIN_DAYS <= inc_span <= _QUARTER_MAX_DAYS:
                    continue  # a fourth quarter's rungs are paired as it is differenced (BUG-430)
                paired = _on_one_vintage(history, chosen, keys[i - 1], keys[i])
                if paired is None:
                    continue
                rung, value, filed = paired
                at = keys.index(rung)
                other = chosen[keys[i - 1 if at == i else i]]
                figure = (other[0], filed, value)
                restated = _restated_on(history[rung], figure)
                # the rung's other neighbour: the year's start (none), or a rung that must stand beside it as then
                neighbour = at + 1 if at == i else at - 1
                if restated is None or (0 <= neighbour < len(keys) and not _filed_before(
                        history[keys[neighbour]], chosen[keys[neighbour]], restated)):
                    continue
                trial = dict(chosen)
                trial[rung] = figure
                quarter, stated = step(trial, i), (self._day_after(keys[i - 1][1]) or "", keys[i][1])
                if quarter is None or not any(
                        rank == figure[0] and day in (filed, other[1]) and isinstance(val, (int, float))
                        and _agree(size(val), quarter) for rank, day, val in history.get(stated, [])):
                    continue  # no filing of that vintage states the quarter so
                # the rung's other quarter, which no filing need state: never below zero where it was at or above,
                # nor off a figure a filing states for it as last filed onto one no filing states (BUG-455)
                beside = at + 1 if at == i else at
                now, was = (step(trial, beside), step(chosen, beside)) if beside < len(keys) else (0.0, 0.0)
                if now is None or was is None or now < 0 <= was:
                    continue
                # (a first quarter as then is a figure its own filings state)
                beside_stated = (self._day_after(keys[beside - 1][1]) or "", keys[beside][1]) \
                    if 0 < beside < len(keys) else None
                told = [size(val) for _, _, val in history.get(beside_stated, [])
                        if isinstance(val, (int, float))] if beside_stated else []
                if not any(_agree(val, was) for val in told) or any(_agree(val, now) for val in told):
                    chosen[rung] = figure

    def _apply_quarter_calendar(
        self, periods: Dict[str, Dict[str, Any]], frames: Dict[str, set],
    ) -> None:
        """Attach calendar_year/calendar_quarter (+frame) to each quarter-end (see ``_calendar_from_frames``)."""
        for end, pd_ in periods.items():
            year, quarter, chosen = self._calendar_from_frames(frames.get(end, set()), end, quarterly=True)
            pd_["calendar_year"] = year
            pd_["calendar_quarter"] = quarter
            if chosen:
                pd_["frame"] = chosen

    @staticmethod
    def _fiscal_quarter_from_span(cum_span: Optional[int]) -> Optional[int]:
        """Fiscal quarter (1-4) from a cumulative period's day span (~91/182/273/365)."""
        if cum_span is None:
            return None
        return max(1, min(4, round(cum_span / 91.31)))

    def _span(self, start: Optional[str], end: Optional[str]) -> Optional[int]:
        """Day count between two ISO dates, or None."""
        s, e = self._parse_iso_date(start), self._parse_iso_date(end)
        if s is None or e is None:
            return None
        return (e - s).days

    def _assign_if_better(
        self,
        data: Dict[Any, Dict[str, Any]],
        best: Dict[Any, Tuple[int, str]],
        period: Any,
        seed: Dict[str, Any],
        field: Any,
        priority: int,
        tag: str,
        entry: Dict[str, Any],
    ) -> bool:
        """Store ``entry``'s value for ``field`` under ``period`` iff it beats the
        current best (higher-priority tag, or the same tag filed at least as late).
        Seeds a new period dict from ``seed``, and records the value's tag (``_source_tags``)
        and filing (``_source_filings``). Returns True when it won, so the caller
        can run any period-level metadata update."""
        filed = entry.get("filed") or ""
        bkey = (period, field.key)
        cur = best.get(bkey)
        if cur is not None and not (
            priority < cur[0] or (priority == cur[0] and filed >= cur[1])
        ):
            return False
        best[bkey] = (priority, filed)
        value = entry.get("val")
        if field.sign == SIGN_ABS and isinstance(value, (int, float)):
            value = abs(value)
        period_dict = data.setdefault(period, dict(seed))
        period_dict[field.key] = value
        period_dict.setdefault("_source_tags", {})[field.key] = tag
        period_dict.setdefault("_source_filings", {})[field.key] = _filing_of(entry)
        return True

    def _resolve_canonical(
        self,
        us_gaap: Dict[str, Any],
        form_set: set,
        valid_fn,
        period_key_fn,
        quarterly: bool,
        set_aside: FrozenSet[Tuple[str, str, Any]] = frozenset(),
    ) -> Dict[Any, Dict[str, Any]]:
        """Resolve every canonical field for every period from raw us-gaap facts.

        For each canonical field, candidate tags are tried in priority order; the
        highest-priority tag with data for a period wins, and within a tag the
        most-recently-filed value wins (so restatements supersede originals). A
        ``(field, tag, period)`` in *set_aside* ranks after every other tag.
        """
        data: Dict[Any, Dict[str, Any]] = {}
        # (period, canonical_key) -> (tag_priority, filed). Tracks the basis for the
        # currently stored value so a better candidate can replace it.
        best: Dict[Any, tuple] = {}
        # period -> filed date of the entry that set period-level metadata.
        meta_filed: Dict[Any, str] = {}
        # period -> {(end, SEC calendar `frame`)} seen across all of the period's facts,
        # and {flow field: the end of the figure it holds} (see _apply_calendar).
        period_frames: Dict[Any, Set[Tuple[str, str]]] = {}
        flow_ends: Dict[Any, Dict[str, str]] = {}

        for field in CANONICAL_FIELDS:
            unit_key = field.xbrl_unit
            for priority, tag in enumerate(field.tags):
                tag_data = us_gaap.get(tag)
                if not tag_data:
                    continue

                for entry in tag_data.get("units", {}).get(unit_key, []):
                    if entry.get("form", "") not in form_set:
                        continue
                    if not self._matches_kind(field, entry) or not valid_fn(entry):
                        continue
                    if _unread(set_aside, field, tag, entry):
                        continue

                    period = period_key_fn(entry)
                    if period is None:
                        continue

                    # Capture the SEC frame from every contributing fact (it may be
                    # present only on a comparative instance, not the one that wins).
                    frame = entry.get("frame")
                    if frame:
                        period_frames.setdefault(period, set()).add((entry.get("end"), frame))

                    seed = self._init_period_meta(period, quarterly)
                    rank = priority + len(field.tags) if _ranks_last(set_aside, field, tag, period, entry) else priority
                    if not self._assign_if_better(
                        data, best, period, seed, field, rank, tag, entry
                    ):
                        continue
                    if field.kind == DURATION:
                        flow_ends.setdefault(period, {})[field.key] = entry.get("end")

                    # Period-level metadata follows the latest-filed contributing entry.
                    period_dict = data[period]
                    filed = entry.get("filed") or ""
                    if filed >= meta_filed.get(period, ""):
                        meta_filed[period] = filed
                        period_dict["filed_date"] = entry.get("filed")
                        period_dict["period_end"] = entry.get("end")
                        period_dict["form"] = entry.get("form")
                        period_dict["fiscal_period"] = entry.get("fp")
                        if quarterly:
                            period_dict["fiscal_year"] = entry.get("fy")

        self._apply_calendar(data, period_frames, flow_ends)
        return data

    def _annual_fy(self, entry: Dict[str, Any]) -> Optional[int]:
        """The fiscal year an annual report's fact covers (see ``_fiscal_year_from_end``)."""
        return self._fiscal_year_from_end(entry.get("end")) or self._period_year(entry)

    def _year_ends(self, us_gaap: Dict[str, Any]) -> Tuple[Dict[int, str], Dict[Tuple[int, str], str]]:
        """The end of the one period each fiscal-year key holds (``_year_end``; BUG-341): ``({fiscal year: end}``
        for the annual record, from every annual report, ``{(fiscal year, accn): end})`` for each report's view (a
        vintage): the period the annual record held on its filing day, from the reports filed by then, so a view
        never reads a later filing and replays as the facts known that day do."""
        ends: Dict[Tuple[int, str], Dict[str, Tuple[Set[str], Set[str]]]] = defaultdict(dict)
        filed: Dict[str, str] = {}
        for field in CANONICAL_FIELDS:
            for tag in field.tags:
                for entry in us_gaap.get(tag, {}).get("units", {}).get(field.xbrl_unit, []):
                    end, accn = entry.get("end"), entry.get("accn")
                    if (entry.get("form", "") not in _ANNUAL_FORMS or not end or not accn
                            or not self._matches_kind(field, entry) or not self._is_full_year(entry)):
                        continue
                    fy = self._annual_fy(entry)
                    if fy is None:
                        continue
                    flow = bool(entry.get("start"))
                    ends[(fy, accn)].setdefault(end, (set(), set()))[0 if flow else 1].add(field.key)
                    filed[accn] = entry.get("filed") or ""

        def year_end(fy: int, by: str) -> str:  # the year's end from the reports filed by *by*
            merged: Dict[str, Tuple[Set[str], Set[str]]] = {}
            for (year, accn), by_end in ends.items():
                if year == fy and filed[accn] <= by:
                    for end, (flows, instants) in by_end.items():
                        fields = merged.setdefault(end, (set(), set()))
                        fields[0].update(flows)
                        fields[1].update(instants)
            return _year_end(merged)

        views = {(fy, accn): year_end(fy, filed[accn]) for fy, accn in ends}
        last = max(filed.values(), default="")
        annual = {fy: year_end(fy, last) for fy in {fy for fy, _ in ends}}
        return annual, views

    def _annual_key(self, us_gaap: Dict[str, Any]) -> Callable[[Dict[str, Any]], Optional[int]]:
        """``_annual_fy`` for the figures of each fiscal year's own period (``_year_ends``); None for another's."""
        year_ends = self._year_ends(us_gaap)[0]

        def key(entry: Dict[str, Any]) -> Optional[int]:
            fy = self._annual_fy(entry)
            return fy if fy is None or _same_period(entry.get("end"), year_ends.get(fy)) else None
        return key

    def _annual_periods(self, us_gaap: Dict[str, Any]) -> Dict[Any, Dict[str, Any]]:
        """Every fiscal year's figures from the annual reports, keyed by fiscal year,
        with a later filing's tagging errors put right. A year holds its own period's
        figures alone (``_year_ends``, BUG-341)."""
        key = self._annual_key(us_gaap)
        aside = self._aside(us_gaap)
        data = self._resolve_canonical(
            us_gaap,
            form_set=_ANNUAL_FORMS,
            valid_fn=self._is_full_year,
            period_key_fn=key,
            quarterly=False,
            set_aside=aside,
        )
        self._restore_agreed_figures(us_gaap, data, key)
        self._read_together(us_gaap, data, key, aside)
        _mark_summed_costs(us_gaap, data.values())
        _mark_combined_debt(us_gaap, data.values())
        return data

    def _read_together(self, us_gaap: Dict[str, Any], data: Dict[Any, Dict[str, Any]], period_key_fn,
                       unread: FrozenSet[Tuple[str, str, Any]]) -> None:
        """Read the figures of each identity (``_TOGETHER``) of a year from filings on one basis (BUG-062).

        Each field takes its own best figure (tag rank, then the latest filing), so a year could pair a restated
        figure with others its restating filing doesn't give: MSFT's FY2016 equity of $83.090B restated for ASC 606
        (the opening balance of its FY2018 10-K's equity statement) beside the $193.468B of assets and $121.471B of
        liabilities its FY2017 10-K gave last, which then missed assets = liabilities + equity by $11.1B; YUM's FY2015
        revenue as its 2018 10-K restated it after the Yum China spin-off (6.418B) beside the pre-spin cost of revenue
        of its 2016 10-K (9.359B): a gross margin of -45.8%.

        So an identity's other fields read a year's figure only from a filing whose own figure for the identity's
        lead agrees (``_AGREE``) with the one the record keeps, the filing then standing on the lead's basis; among
        those filings, by tag rank and then the latest, as every field is read (MSFT's FY2016 equity is its FY2017
        10-K's $71.997B, which closes the balance sheet). Where none of them gives the field, the year has none, and a
        derivation may make it from the figures kept (YUM's FY2015 cost of revenue: none of the filings that give
        6.418B gives one). Total assets, the balance sheet's lead, are read first from the filings that give one of
        its other fields for the year, where one does: a later 10-K gives an old year's assets alone in its notes
        (UPS's of 2016, FY2013's $35.553B, beside the $36.212B its 10-Ks of 2014 and 2015 gave with their equity and
        non-controlling interests). A figure from such a filing stays as read, a repair included, and so does one
        that agrees with the figure they give (a later equity statement's $5,131M for LRCX's FY2012 beside its
        10-K's $5,132M), or a repaired one where the figure they give is the tagging error the repair put right
        (BUG-061: the filing that tagged FY2016's cost at 1,000 times the earlier ones' may restate the year's revenue
        too; BUG-402); a year without the lead, or whose lead no filing gives as kept, reads its fields as before.
        A year whose figures are so read anew or dropped names, as its filing day and form, the latest filing they
        come from, as its as-of record does (MSFT's FY2016: its FY2017 10-K, not its FY2018 10-K; BUG-403)."""
        def by_tag(key: str) -> List[Tuple[str, Dict[Any, List[Tuple[str, float, str, Dict[str, str]]]]]]:
            return [(tag, self._annual_filings(us_gaap, _FIELDS[key], tag, period_key_fn, unread))
                    for tag in _FIELDS[key].tags]

        def read_from(key: str, figures: List[Tuple[str, Dict[Any, List[Tuple[str, float, str, Dict[str, str]]]]]],
                      fy: Any, accns: Set[str], drop: bool) -> None:
            """Read *fy*'s *key* from the filings *accns* where its figure's filing is none of them: by tag rank,
            then the latest; with none of them giving it, none if *drop*, else the figure as read."""
            period = data[fy]
            source = period.get("_source_filings", {}).get(key)
            if not accns or source is None or source.get("accn") in accns:
                return
            read = next(((tag, on_basis[-1]) for tag, filings in figures
                         for on_basis in [[f for f in filings.get(fy, []) if f[3]["accn"] in accns]] if on_basis),
                        None)
            if read is not None and _agree(read[1][1], float(period[key])):
                return  # the same figure on that basis, but for rounding: it stays as read
            dropped = {r["field"]: r["dropped"] for r in period.get("_repairs", ())}
            if read is not None and key in dropped and _agree(read[1][1], dropped[key]):
                return  # the tagging error a repair put right (BUG-061): the figure stays repaired, and so said
            if read is None and not drop:
                return
            if read is None:
                del period[key], period["_source_tags"][key], period["_source_filings"][key]
            else:
                tag, (_, value, _, filing) = read
                period[key], period["_source_tags"][key], period["_source_filings"][key] = value, tag, filing
            if period.get("_repairs"):
                period["_repairs"] = [r for r in period["_repairs"] if r["field"] != key]
            changed.add(fy)

        changed: Set[Any] = set()  # the years a figure was read anew or dropped in
        for lead, others, whole in _TOGETHER:
            if whole:
                giving: Dict[Any, Set[str]] = defaultdict(set)  # each year's filings that give one of *others*
                for key in others:
                    for _, filings_by_year in by_tag(key):
                        for fy, filings in filings_by_year.items():
                            giving[fy].update(filing["accn"] for *_, filing in filings)
                figures = by_tag(lead)
                for fy, accns in giving.items():
                    if fy in data:
                        read_from(lead, figures, fy, accns, drop=False)
            agreeing: Dict[Any, Set[str]] = defaultdict(set)
            for _, filings_by_year in by_tag(lead):
                for fy, filings in filings_by_year.items():
                    kept = data.get(fy, {}).get(lead)
                    if isinstance(kept, (int, float)):
                        agreeing[fy].update(filing["accn"] for _, value, _, filing in filings
                                            if _agree(value, float(kept)))
            for key in others:
                figures = by_tag(key)
                for fy, accns in agreeing.items():
                    read_from(key, figures, fy, accns, drop=True)
        for fy in changed:  # the year's filing day and form: the latest filing its figures come from (BUG-403)
            sources = list(data[fy].get("_source_filings", {}).values())
            if sources:
                latest = max(sources, key=lambda source: (source["filed"], source["accn"]))
                data[fy]["filed_date"], data[fy]["form"] = latest["filed"], latest["form"]

    def _annual_filings(self, us_gaap: Dict[str, Any], field: Any, tag: str, period_key_fn,
                        unread: FrozenSet[Tuple[str, str, Any]] = frozenset()
                        ) -> Dict[Any, List[Tuple[str, float, str, Dict[str, str]]]]:
        """Each annual report's figure for *field* under *tag*, as ``_resolve_canonical``
        reads them: ``{period: [(filed, value, end, filing), ...]}`` in filing order (*filing*:
        ``_filing_of``), without the facts *unread* names (``_to_common_contradicted``; BUG-316)."""
        filings: Dict[Any, List[Tuple[str, float, str, Dict[str, str]]]] = defaultdict(list)
        for entry in us_gaap.get(tag, {}).get("units", {}).get(field.xbrl_unit, []):
            value = entry.get("val")
            if entry.get("form", "") not in _ANNUAL_FORMS or not isinstance(value, (int, float)):
                continue
            if _unread(unread, field, tag, entry):
                continue
            if not self._matches_kind(field, entry) or not self._is_full_year(entry):
                continue
            period = period_key_fn(entry)
            if period is not None:
                filings[period].append((entry.get("filed") or "",
                                        float(abs(value) if field.sign == SIGN_ABS else value),
                                        entry.get("end") or "", _filing_of(entry)))
        for values in filings.values():
            values.sort(key=lambda filing: filing[0])
        return filings

    def _aside(self, us_gaap: Dict[str, Any]) -> FrozenSet[Tuple[str, str, Any]]:
        """``_set_aside``'s figures and the ones not read at all (``_to_common_contradicted``,
        ``_bank_revenue_parts``, ``_revenue_parts_shown``, ``_stray_costs``)."""
        return (self._set_aside(us_gaap) | _to_common_contradicted(us_gaap) | _bank_revenue_parts(us_gaap)
                | _revenue_parts_shown(us_gaap) | _stray_costs(us_gaap))

    def _set_aside(self, us_gaap: Dict[str, Any]) -> FrozenSet[Tuple[str, str, Any]]:
        """The figures that rank after every other tag of their field: ``_revenue_set_aside``'s and
        ``_to_common_set_aside``'s."""
        return self._revenue_set_aside(us_gaap) | _to_common_set_aside(us_gaap)

    def _revenue_set_aside(self, us_gaap: Dict[str, Any]) -> FrozenSet[Tuple[str, str, Any]]:
        """The revenue figures, as ``("revenue", tag, fiscal year)``, that aren't the year's
        revenue (BUG-099).

        Revenue takes a year's first tag, and a figure named here ranks after every other. It gives
        way to one 25% or more away from it that the year's income statement adds up to while
        it doesn't (operating income plus operating expenses, or cost of revenue plus gross
        profit): BLK's FY2022-24 ``Revenues``, $11-13B, beside the $17.9-20.4B its operating
        income and expenses make, while MA's net revenue stays beside the gross it tags as
        contract revenue. Where the statement adds up to none of the year's figures, one at or
        below zero gives way to a positive one (ETN's FY2011-16 zeros), and one below the year's
        cost of revenue to one that isn't (PG's FY2012-14 ``Revenues`` of $28-29B beside net
        sales of $74-82B and a cost of sales of $39-41B). Figures closer than that are a
        restatement or a presentation, which the tag order settles.
        """
        year_key = self._annual_key(us_gaap)

        def year_figures(key: str, tags: Iterable[str]) -> Dict[Any, Dict[str, float]]:
            figures: Dict[Any, Dict[str, float]] = defaultdict(dict)
            for tag in tags:
                for fy, filings in self._annual_filings(us_gaap, _FIELDS[key], tag, year_key).items():
                    figures[fy][tag] = filings[-1][1]  # the latest filing's
            return figures

        def first(key: str) -> Dict[Any, float]:  # each year's figure under its first tag
            return {fy: next(iter(by_tag.values())) for fy, by_tag in year_figures(key, _FIELDS[key].tags).items()}

        revenue = year_figures("revenue", (t for t in _FIELDS["revenue"].tags if t != _REVENUE_WITH_TAXES))
        cost, gross, income, expenses = (first(key) for key in ("cost_of_revenue", "gross_profit",
                                                                "operating_income", "operating_expenses"))
        aside: Set[Tuple[str, str, Any]] = set()
        for fy, figures in revenue.items():
            totals = [a + b for a, b in ((income.get(fy), expenses.get(fy)), (cost.get(fy), gross.get(fy)))
                      if a is not None and b is not None]
            adds_up = {tag for tag, value in figures.items() if any(_agree(value, total) for total in totals)}
            floor = cost.get(fy)
            for tag, value in figures.items():
                for other, against in figures.items():
                    if not (value <= 0 < against or 0 < value * _REVENUE_GAP <= against
                            or 0 < against * _REVENUE_GAP <= value):
                        continue
                    if (other in adds_up and tag not in adds_up if adds_up else
                            value <= 0 < against or (floor is not None and value < floor <= against)):
                        aside.add(("revenue", tag, fy))
        return frozenset(aside)

    def _restore_agreed_figures(self, us_gaap: Dict[str, Any],
                                data: Dict[Any, Dict[str, Any]], period_key_fn) -> None:
        """Put back the figure the earlier filings agree on where a later filing's
        comparative reads as a tagging error of it (see ``_tagging_error``), and record
        each in the period's ``_repairs``; its ``_source_filings`` names the latest of
        those earlier filings.

        The latest filing wins otherwise, as a restatement should. A year's own net
        change in cash decides for its cash-flow sections (AMD's 2024 10-K flipped
        FY2021's investing and financing cash flows, and the year no longer added up);
        the years around it decide the rest, so a later filing that corrects an earlier
        error keeps its figure (BRK-B's FY2010 share count, LLY's FY2008 D&A).
        """
        conflicts: List[Tuple[Any, str, str, float, float, str, str, Dict[str, str]]] = []
        unread = _to_common_contradicted(us_gaap)  # a figure no record reads can't be put back either (BUG-316)
        for field in CANONICAL_FIELDS:
            years_by_tag: Dict[str, List[Any]] = defaultdict(list)
            for fy, period in data.items():
                if isinstance(period.get(field.key), (int, float)):
                    years_by_tag[period["_source_tags"][field.key]].append(fy)
            for tag, years in years_by_tag.items():
                filings = self._annual_filings(us_gaap, field, tag, period_key_fn, unread)
                for fy in years:
                    history = filings.get(fy, [])
                    latest = float(data[fy][field.key])
                    filed, _, end, _ = history[-1] if history else ("", 0.0, "", {})
                    before = [filing for filing in history if filing[0] < filed]
                    earlier = [value for _, value, _, _ in before]
                    if not earlier or not all(_agree(value, latest) for when, value, _, _ in history
                                              if when == filed):
                        continue
                    if not all(_agree(value, earlier[-1]) for value in earlier):
                        continue  # the earlier filings disagree among themselves
                    kind = _tagging_error(earlier[-1], latest, field.key)
                    if kind:  # the figure put back is the latest earlier filing's
                        conflicts.append((fy, field.key, kind, earlier[-1], latest, filed, end, before[-1][3]))

        agreed_cash: Dict[Any, Dict[str, float]] = defaultdict(dict)
        for fy, key, _, earlier_value, *_ in conflicts:
            if key in _CASH_SECTIONS:
                agreed_cash[fy][key] = earlier_value
        restored = []
        for conflict in conflicts:
            fy, key, kind, earlier_value, latest, *_ = conflict
            period = data[fy]
            sections = [period.get(k) for k in _CASH_SECTIONS]
            if key in _CASH_SECTIONS and all(isinstance(v, (int, float))
                                             for v in sections + [period.get("net_change_in_cash")]):
                agreed = [agreed_cash[fy].get(k, v) for k, v in zip(_CASH_SECTIONS, sections)]
                if not _cash_adds_up(sections, period) and _cash_adds_up(agreed, period):
                    restored.append(conflict)
                continue
            if (key in _WEIGHTED_COUNTS and kind.startswith("scale x10^-")
                    and _outstanding_sides_with(period, earlier_value)):
                restored.append(conflict)
                continue
            neighbours = [data[y][key] for y in range(fy - _NEIGHBOUR_YEARS, fy + _NEIGHBOUR_YEARS + 1)
                          if y != fy and isinstance(data.get(y, {}).get(key), (int, float))]
            if _years_side_with_earlier(kind, earlier_value, latest, neighbours):
                restored.append(conflict)
        for fy, key, kind, earlier_value, latest, filed, end, kept_from in restored:
            data[fy][key] = earlier_value
            data[fy].setdefault("_source_filings", {})[key] = kept_from
            data[fy].setdefault("_repairs", []).append({"field": key, "kind": kind, "kept": earlier_value,
                                                        "dropped": latest, "filed": filed, "period_end": end})

    @staticmethod
    def _init_period_meta(period: Any, quarterly: bool) -> Dict[str, Any]:
        """Seed a period dict with its identifying metadata."""
        if quarterly:
            return {"period_end": period}
        return {"fiscal_year": period}

    def _apply_calendar(self, data: Dict[Any, Dict[str, Any]],
                        period_frames: Dict[Any, Set[Tuple[str, str]]],
                        flow_ends: Dict[Any, Dict[str, str]]) -> None:
        """Set SEC-authoritative ``calendar_year`` (+frame) and the ``period_end`` on each annual period.

        A year's calendar is that of the fiscal year its figures cover: the end most of its
        full-year flow figures share (*flow_ends*: ``{field: end}``; the later end on a tie),
        else, with none (a balance sheet can stand on any day: EXE's fresh start of
        2021-02-09), the end of its latest filed figure. That end is the period's ``period_end``
        too, not a stray later filed figure's (LRCX's FY2012 is its year to 2012-06-24, not the
        2012-06-30 of the cash and equity its 10-K of 2015 tags; BUG-342). It
        takes the SEC's full-year frame on a fact ending there (a January year-end maps to the
        prior calendar year), else the frame SEC's rule gives that end (``_frame_of_end``);
        never a frame of another end (a 52-week figure to March in TEL's September year), nor
        an instant's (a March year-end's balance sheet is CY####Q1I of the year the fiscal
        year mostly isn't in). BUG-057, BUG-123, BUG-277. That end is kept as ``_year_end``, the
        day the year is over (``build_annual_record`` drops a year not yet ended, BUG-113).
        """
        for period, period_dict in data.items():
            ends = Counter(e for e in flow_ends.get(period, {}).values() if e)
            end = max(ends, key=lambda e: (ends[e], e)) if ends else period_dict.get("period_end")
            period_dict["_year_end"] = end
            period_dict["period_end"] = end
            year, _, chosen = self._calendar_from_frames(
                {frame for at, frame in period_frames.get(period, set()) if at == end}, end, quarterly=False)
            period_dict["calendar_year"] = year
            if chosen:
                period_dict["frame"] = chosen

    @staticmethod
    def _parse_frame(frame: str):
        """Parse an SEC frame like ``CY2024`` / ``CY2024Q4I`` -> (year, quarter|None)."""
        match = re.match(r"^CY(\d{4})(?:Q(\d))?I?$", frame or "")
        if not match:
            return None, None
        year = int(match.group(1))
        quarter = int(match.group(2)) if match.group(2) else None
        return year, quarter

    def _calendar_from_frames(self, frames: Iterable[str], end: Optional[str], quarterly: bool):
        """The frame of a period ending *end*, from its facts' SEC *frames* at that end -> (year, quarter, frame).

        A year takes a full-year frame (``CY2024``); a quarter a quarter's (``CY2024Q4``), else
        its end's (``CY2024Q4I``), never the year's. Several of one kind: the first in sort
        order, so no run's hash order decides (BUG-057, BUG-123, BUG-277; SEC's frames at one
        end agree, as all 5.2 million cached ones follow ``_frame_of_end``). None of the kind:
        the frame SEC's rule gives *end*; (None, None, None) without a date.
        """
        parsed = [(year, quarter, frame) for frame in sorted(frames)
                  for year, quarter in [self._parse_frame(frame)] if year is not None]
        if quarterly:
            kinds = ([p for p in parsed if p[1] is not None and not p[2].endswith("I")],
                     [p for p in parsed if p[1] is not None and p[2].endswith("I")])
        else:
            kinds = ([p for p in parsed if p[1] is None],)
        for kind in kinds:
            if kind:
                return kind[0]
        own = self._frame_of_end(end, quarterly)
        return own if own is not None else (None, None, None)

    def _frame_of_end(self, end: Optional[str], quarterly: bool) -> Optional[Tuple[int, Optional[int], str]]:
        """The frame SEC's rule gives a period ending *end* (as ``xbrl_instance.frame_of``):
        a year the calendar year holding its end less 180 days (a year to 2012-01-31 is
        CY2011, to 2012-03-31 CY2011, to 2025-06-30 CY2025); a quarter the calendar quarter
        holding its end less 45 days (to 2024-10-05 CY2024Q3, to 2025-03-31 CY2025Q1). It gives
        every frame of the 504 cached companyfacts (2026-11-18: 1.17 million annual, 1.47 million
        quarterly, 2.57 million instant); the end-month rule it replaces missed 8,196, 174,321 and
        329,156 of them (Seagate's year to 2019-06-28 is CY2018, Intel's to 2011-06-25 CY2010)."""
        day = self._parse_iso_date(end)
        if day is None:
            return None
        if quarterly:
            at = day - timedelta(days=45)
            quarter = (at.month - 1) // 3 + 1
            return at.year, quarter, f"CY{at.year}Q{quarter}"
        year = (day - timedelta(days=180)).year
        return year, None, f"CY{year}"

    def _calendar_year_from_end(self, end: Optional[str]) -> Optional[int]:
        """The calendar year SEC's rule gives a year ending *end* (``_frame_of_end``)."""
        own = self._frame_of_end(end, quarterly=False)
        return own[0] if own is not None else None
