"""Data-quality checks over standardized (canonical) financials.

Validates the comparability the standardization layer promises: required line
items are present, accounting identities hold, sign conventions are respected,
and year-over-year values are continuous. Produces structured findings plus a
0-100 quality score so low-confidence company data can be spotted before it is
used for cross-company comparison.
"""

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from ..mappings.canonical import CANONICAL_FIELDS, DURATION
from ..mappings.sectors import BANK, GENERAL, INSURANCE, REIT
from ..parsers.xbrl_parser import _ANNUAL_FORMS, _FULL_YEAR_MAX_DAYS, _FULL_YEAR_MIN_DAYS, temporary_equity

# Severities and the score penalty each carries.
HIGH = "high"
MEDIUM = "medium"
LOW = "low"
INFO = "info"

_PENALTY = {HIGH: 25, MEDIUM: 10, LOW: 3, INFO: 0}

# Required canonical fields per sector — banks/insurers/REITs report different
# statements, so they must not be penalized for missing operating-company lines.
_GENERAL_REQUIRED = (
    "revenue", "net_income",
    "total_assets", "total_liabilities", "total_equity", "operating_cash_flow",
)
REQUIRED_BY_SECTOR: Dict[str, tuple] = {
    GENERAL: _GENERAL_REQUIRED,
    BANK: (
        "revenue", "net_income", "net_interest_income",
        "total_assets", "total_liabilities", "total_equity", "total_deposits",
        "operating_cash_flow",
    ),
    INSURANCE: (
        "revenue", "net_income", "premiums_earned",
        "total_assets", "total_liabilities", "total_equity", "operating_cash_flow",
    ),
    # REIT sub-types tag real estate very differently (property REITs vs tower/data-
    # center REITs that use PP&E), so beyond the universal core we only require the
    # anchors that are genuinely universal.
    REIT: (
        "revenue", "net_income",
        "total_assets", "total_liabilities", "total_equity", "operating_cash_flow",
    ),
}

# Tolerances for accounting-identity checks (fraction of the reference figure).
_BALANCE_TOL = 0.02
_GROSS_PROFIT_TOL = 0.01

# Lines no canonical field holds, which the identities read from the run's companyfacts as the latest annual report
# giving the year's end gives them (``_filed``), where the record's figures alone miss: temporary equity between
# liabilities and equity (``xbrl_parser.temporary_equity``, BUG-114), and a cost a filer deducts from revenue beside
# its cost of revenue to reach gross profit: MO's excise taxes on products (BUG-115: $3.574B for 2024 beside its
# $6.077B cost of sales).
_OTHER_COST_OF_REVENUE = ("OtherCostOfOperatingRevenue",)
# And managed care's medical costs, net of reinsurance (BUG-393): its gross profit is its premium and service revenue
# less medical costs and its cost of revenue (cost of services). CNC's 10-K for 2023: $140.095B of contract revenue
# less $118.894B of medical costs and $3.564B of cost of services is its $17.637B, where its revenue ($153.999B) also
# holds premium tax revenue. Against the revenue or any revenue figure that annual report gives.
_MEDICAL_COSTS = ("PolicyholderBenefitsAndClaimsIncurredNet", "PolicyholderBenefitsAndClaimsIncurredHealthCare")
_REVENUE_TAGS = next(f.tags for f in CANONICAL_FIELDS if f.key == "revenue")

# Cash-outflow fields the extractor normalizes to positive magnitudes.
_NONNEGATIVE_FIELDS = ("capex", "dividends_paid", "share_repurchases", "debt_repaid")

# The figures for a span of time: a year before the first with one is known only from opening balances (BUG-112).
_FLOW_FIELDS = tuple(f.key for f in CANONICAL_FIELDS if f.kind == DURATION)

#: The fiscal years the score reads.
RECENT_YEARS = 5


@dataclass
class Finding:
    """A single data-quality observation about one fiscal period."""

    severity: str
    code: str
    message: str
    period: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "period": self.period,
        }


@dataclass
class QualityReport:
    score: int = 100
    findings: List[Finding] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {"score": self.score, "findings": [f.as_dict() for f in self.findings]}

    def warning_messages(self) -> List[str]:
        """MEDIUM+ findings rendered as warning strings for StockData.warnings."""
        return [
            f"[data-quality/{f.severity}] {f.message}"
            for f in self.findings
            if f.severity in (HIGH, MEDIUM)
        ]


def _num(period: Dict[str, Any], key: str) -> Optional[float]:
    val = period.get(key)
    return val if isinstance(val, (int, float)) else None


def _filed(facts: Optional[Dict[str, Any]], tags: Tuple[str, ...], end: Optional[str],
           year: bool = False) -> Optional[float]:
    """The figure in dollars an annual report (the latest filed) gives on *end* under the first of *tags* with one: a
    balance on that day, or with *year* a figure for the year to it."""
    us_gaap = ((facts or {}).get("facts") or {}).get("us-gaap") or {}
    for tag in tags:
        best: Optional[Dict[str, Any]] = None
        for entry in us_gaap.get(tag, {}).get("units", {}).get("USD", []):
            if (entry.get("end") != end or entry.get("form") not in _ANNUAL_FORMS
                    or not isinstance(entry.get("val"), (int, float)) or bool(entry.get("start")) is not year):
                continue
            if year:
                try:
                    days = (date.fromisoformat(entry["end"]) - date.fromisoformat(entry["start"])).days
                except (TypeError, ValueError):
                    continue
                if not _FULL_YEAR_MIN_DAYS <= days <= _FULL_YEAR_MAX_DAYS:
                    continue
            if best is None or (entry.get("filed") or "") >= (best.get("filed") or ""):
                best = entry
        if best is not None:
            return float(best["val"])
    return None


def scored_years(annual: Dict[str, Dict[str, Any]], recent_years: int = RECENT_YEARS) -> List[str]:
    """The latest *recent_years* fiscal years of *annual*, latest first, from its first year with a figure for a
    span of time on.

    A year before that one is known only from opening balances: the earliest 10-K's equity and cash-flow statements
    open with the balances three years back, so the record holds that year's total equity and/or cash alone (GEV's
    FY2021, SNDK's FY2022), and its missing statements aren't missing data (BUG-112). A later year with balances
    alone stays (EXE's fresh-start FY2021, its flows in two stub periods): its gap is the record's. With no such
    figure in any year, every year counts.
    """
    reported = [year for year, period in annual.items()
                if any(_num(period, key) is not None for key in _FLOW_FIELDS)]
    first = min(reported) if reported else None
    return sorted((year for year in annual if first is None or year >= first), reverse=True)[:recent_years]


def score_for(findings: List[Finding]) -> int:
    """0-100 quality score: 100 minus summed severity penalties, clamped at 0."""
    penalty = sum(_PENALTY.get(f.severity, 0) for f in findings)
    return max(0, 100 - penalty)


def assess_annual(annual: Dict[str, Dict[str, Any]],
                  sector: Optional[str] = None,
                  recent_years: int = RECENT_YEARS,
                  facts: Optional[Dict[str, Any]] = None) -> QualityReport:
    """Assess a company's canonical annual financials.

    Args:
        annual: ``{fiscal_year: {canonical_field: value, ...}}`` as produced by
            ``XBRLParser.extract_annual_financials``.
        sector: Sector class (bank/insurance/reit/...) selecting which fields are
            required, so e.g. a bank isn't penalized for lacking operating_income.
        recent_years: Score only the most recent N fiscal years (``scored_years``:
            those reporting a figure for the year). Early XBRL filings (~2009-2014)
            are sparse and shouldn't drag down a company's current data-quality
            score now that full history is retained.
        facts: The run's SEC companyfacts, where the identities read the lines no canonical field holds
            (temporary equity, a cost deducted beside cost of revenue) when the record's figures alone miss. Read,
            never stored; without them the identities read the record alone.

    Returns:
        A :class:`QualityReport` with a 0-100 score and structured findings.
    """
    report = QualityReport()
    required_fields = REQUIRED_BY_SECTOR.get(sector or GENERAL, _GENERAL_REQUIRED)

    if not annual:
        report.findings.append(
            Finding(HIGH, "no_financials", "No annual financial data extracted.")
        )
        report.score = 0
        return report

    scored = scored_years(annual, recent_years)
    for year in scored:
        period = annual[year]
        source_tags = period.get("_source_tags", {})

        # Required fields present for this sector
        for key in required_fields:
            if _num(period, key) is None:
                report.findings.append(
                    Finding(MEDIUM, "missing_field",
                            f"Missing required field '{key}'.", year)
                )

        # Accounting identity: Assets == Liabilities + Equity + Non-controlling
        # interest. NCI matters for REITs (operating partnerships) and any group with
        # minority interests, since total_equity is parent-only. Only meaningful when
        # liabilities is *reported* — when derived (A - E - NCI) it balances by construction.
        assets = _num(period, "total_assets")
        liabilities = _num(period, "total_liabilities")
        equity = _num(period, "total_equity")
        nci = _num(period, "minority_interest") or 0.0
        # Where they miss, the temporary equity the latest annual report giving the year's end gives between
        # liabilities and equity counts too (BUG-114).
        liabilities_reported = source_tags.get("total_liabilities") != "derived"
        if (liabilities_reported and assets and liabilities is not None
                and equity is not None and assets != 0):
            right = liabilities + equity + nci
            temporary = 0.0
            if abs(assets - right) / abs(assets) > _BALANCE_TOL:
                end = period.get("period_end")
                temporary = temporary_equity(lambda tags: _filed(facts, tags, end))
                right += temporary
            if abs(assets - right) / abs(assets) > _BALANCE_TOL:
                report.findings.append(
                    Finding(MEDIUM, "balance_sheet_imbalance",
                            f"Assets ({assets:,.0f}) != Liabilities + Equity + NCI"
                            f"{' + temporary equity' if temporary else ''} ({right:,.0f}).", year)
                )

        # Gross profit consistency; where it misses, a cost line the latest annual report giving the year deducts
        # beside cost of revenue counts too (BUG-115).
        revenue = _num(period, "revenue")
        cogs = _num(period, "cost_of_revenue")
        gross = _num(period, "gross_profit")
        if revenue and cogs is not None and gross is not None and revenue != 0:
            missed = abs(gross - (revenue - cogs)) / abs(revenue) > _GROSS_PROFIT_TOL
            if missed:
                other = _filed(facts, _OTHER_COST_OF_REVENUE, period.get("period_end"), year=True)
                missed = other is None or abs(gross - (revenue - cogs - other)) / abs(revenue) > _GROSS_PROFIT_TOL
            if missed:
                medical = _filed(facts, _MEDICAL_COSTS, period.get("period_end"), year=True)
                if medical is not None:
                    # Beside the cost of revenue, or in it where the filing's statement shows them beside it
                    # (``xbrl_parser._cost_lines_in_cost_of_revenue``, BUG-397).
                    figures = [revenue] + [_filed(facts, (tag,), period.get("period_end"), year=True)
                                           for tag in _REVENUE_TAGS]
                    missed = not any(figure is not None and abs(gross - (figure - cost)) / abs(revenue)
                                     <= _GROSS_PROFIT_TOL for figure in figures for cost in (cogs + medical, cogs))
            if missed:
                report.findings.append(
                    Finding(LOW, "gross_profit_mismatch",
                            "Gross profit != revenue - cost of revenue.", year)
                )

        # Sign conventions: normalized outflows should be non-negative
        for key in _NONNEGATIVE_FIELDS:
            val = _num(period, key)
            if val is not None and val < 0:
                report.findings.append(
                    Finding(LOW, "unexpected_sign",
                            f"'{key}' is negative ({val:,.0f}); expected a magnitude.",
                            year)
                )

        # Plausibility: revenue and assets should be non-negative
        if revenue is not None and revenue < 0:
            report.findings.append(
                Finding(LOW, "negative_revenue", f"Revenue is negative ({revenue:,.0f}).", year)
            )

        # Per-share sanity
        for key in ("eps_basic", "eps_diluted"):
            eps = _num(period, key)
            if eps is not None and abs(eps) > 1000:
                report.findings.append(
                    Finding(LOW, "implausible_eps",
                            f"'{key}' = {eps} is outside a plausible range.", year)
                )

    # Year-over-year revenue continuity (within the scored window)
    years = sorted(scored)
    for prev, curr in zip(years, years[1:]):
        r0 = _num(annual[prev], "revenue")
        r1 = _num(annual[curr], "revenue")
        if r0 and r1 and r0 > 0:
            change = (r1 - r0) / r0
            if change < -0.9 or change > 5.0:
                report.findings.append(
                    Finding(INFO, "revenue_discontinuity",
                            f"Revenue changed {change:+.0%} from {prev} to {curr}.", curr)
                )

    report.score = score_for(report.findings)
    return report
