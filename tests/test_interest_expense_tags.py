"""BUG-431: the 2024 US-GAAP taxonomy split InterestExpense into InterestExpenseNonoperating and
InterestExpenseOperating, and filers moved their income statement's interest expense to them from FY2024 on (JNJ,
LLY, MRK, KLAC, BMY: the nonoperating one; COHR, IBKR and the banks: the operating one). Neither was mapped, so
those years read no interest expense, and BUG-374's derived EBIT (pretax income + interest expense) counted it as 0.
Each is the InterestExpense figure its filer tagged in the years both are tagged (JNJ FY2023: $772M under both), the
income statement's line, so they come right after it, before a note's parts and the interest incurred: a 10-Q tags
the line alone, and a fourth quarter, the year less nine months, would take two bases. The net tags (interest income
less expense) stay unmapped.
"""
from datetime import date, timedelta

from src.mappings.canonical import CANONICAL_FIELDS
from src.parsers import calculated_metrics
from src.parsers.calculated_metrics import CalculatedMetrics
from src.parsers.xbrl_parser import XBRLParser
from tests.conftest import usd

NONOP, OP = "InterestExpenseNonoperating", "InterestExpenseOperating"
PRETAX = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"


def _years(tag, by_fy, year_end="12-31"):
    """One tag's 10-K facts: {fiscal year: [(filed, value), ...]}."""
    def start(fy):
        return (date.fromisoformat(f"{fy - 1}-{year_end}") + timedelta(days=1)).isoformat()

    return {tag: {"units": {"USD": [usd(v, start=start(fy), end=f"{fy}-{year_end}", fy=fy, filed=filed)
                                    for fy, filings in by_fy.items() for filed, v in filings]}}}


def _annual(*tags):
    return XBRLParser().extract_annual_financials({"facts": {"us-gaap": {k: v for t in tags for k, v in t.items()}}})


def test_the_split_tags_follow_interest_expense_nonoperating_first():
    tags = next(f for f in CANONICAL_FIELDS if f.key == "interest_expense").tags
    assert tags == ("InterestExpense", NONOP, OP, "InterestExpenseDebt", "InterestAndDebtExpense",
                    "InterestExpenseBorrowings", "InterestExpenseOther", "InterestCostsIncurred")
    assert "InterestIncomeExpenseNonoperatingNet" not in tags and "InterestIncomeExpenseNet" not in tags


def test_a_year_tagged_only_nonoperating_reads_it():
    # JNJ: InterestExpense to FY2023 (its 10-K of 2024 tags FY2022-23 under both), InterestExpenseNonoperating since.
    annual = _annual(
        _years("InterestExpense", {2022: [("2023-02-16", 276.0e6)], 2023: [("2024-02-16", 772.0e6)]}),
        _years(NONOP, {2022: [("2024-02-16", 276.0e6)], 2023: [("2024-02-16", 772.0e6), ("2025-02-13", 772.0e6)],
                       2024: [("2025-02-13", 755.0e6), ("2026-02-11", 755.0e6)], 2025: [("2026-02-11", 971.0e6)]}))
    assert {fy: annual[fy]["interest_expense"] for fy in ("2022", "2023", "2024", "2025")} == {
        "2022": 276.0e6, "2023": 772.0e6, "2024": 755.0e6, "2025": 971.0e6}
    assert annual["2023"]["_source_tags"]["interest_expense"] == "InterestExpense"
    assert annual["2024"]["_source_tags"]["interest_expense"] == NONOP


def test_interest_expense_itself_stays_first():
    # F FY2023: InterestExpense $7,613M (with Ford Credit's) beside InterestExpenseNonoperating $1,302M. Never added.
    annual = _annual(_years("InterestExpense", {2023: [("2024-02-06", 7613.0e6)]}),
                     _years(NONOP, {2023: [("2024-02-06", 1302.0e6)]}))
    assert annual["2023"]["interest_expense"] == 7613.0e6
    assert annual["2023"]["_source_tags"]["interest_expense"] == "InterestExpense"


def test_the_line_comes_before_a_notes_part_or_the_interest_incurred():
    # SHW FY2024: InterestExpenseDebt $354.7M (a note's interest on debt) beside its line, $415.7M; APD FY2025:
    # InterestCostsIncurred $615.8M (with the capitalized interest) beside $214.0M expensed. Never the two added.
    annual = _annual(_years("InterestExpenseDebt", {2024: [("2025-02-20", 354.7e6)]}),
                     _years(NONOP, {2024: [("2025-02-20", 415.7e6)]}))
    assert annual["2024"]["interest_expense"] == 415.7e6
    assert annual["2024"]["_source_tags"]["interest_expense"] == NONOP
    annual = _annual(_years("InterestCostsIncurred", {2025: [("2025-11-20", 615.8e6)]}, "09-30"),
                     _years(NONOP, {2025: [("2025-11-20", 214.0e6)]}, "09-30"))
    assert annual["2025"]["interest_expense"] == 214.0e6


def test_the_operating_line_comes_before_a_part():
    # PNC FY2024: InterestExpenseBorrowings $4,484M (its borrowings' part) beside InterestExpenseOperating $12,885M,
    # the total its InterestExpense gave before 2024.
    annual = _annual(_years("InterestExpenseBorrowings", {2024: [("2025-02-28", 4484.0e6)]}),
                     _years(OP, {2024: [("2025-02-28", 12885.0e6)]}))
    assert annual["2024"]["interest_expense"] == 12885.0e6


def test_a_fourth_quarter_is_the_line_less_nine_months_of_it():
    # APD FY2025: its 10-K tags the interest incurred ($615.8M) and the line ($214.0M), its 10-Qs the line alone
    # ($146.2M for nine months): Q4 would read $469.6M with the incurred figure for the year.
    s = "2024-10-01"
    facts = {"facts": {"us-gaap": {
        NONOP: {"units": {"USD": [
            usd(42.6e6, s, "2024-12-31", fy=2025, fp="Q1", form="10-Q", filed="2025-02-06"),
            usd(84.8e6, s, "2025-03-31", fy=2025, fp="Q2", form="10-Q", filed="2025-05-01"),
            usd(146.2e6, s, "2025-06-30", fy=2025, fp="Q3", form="10-Q", filed="2025-07-31"),
            usd(214.0e6, s, "2025-09-30", fy=2025, fp="FY", form="10-K", filed="2025-11-20")]}},
        "InterestCostsIncurred": {"units": {"USD": [
            usd(615.8e6, s, "2025-09-30", fy=2025, fp="FY", form="10-K", filed="2025-11-20")]}}}}}
    quarters = XBRLParser().extract_quarterly_financials(facts)
    assert quarters["2025-09-30"]["interest_expense"] == 214.0e6 - 146.2e6


def test_a_year_tagged_only_operating_reads_it():
    # COHR: InterestExpense to FY2023 ($286.9M under both), InterestExpenseOperating since.
    annual = _annual(_years("InterestExpense", {2023: [("2023-08-18", 286.9e6)]}, "06-30"),
                     _years(OP, {2023: [("2024-08-16", 286.9e6)], 2024: [("2024-08-16", 288.5e6)]}, "06-30"))
    assert (annual["2023"]["interest_expense"], annual["2024"]["interest_expense"]) == (286.9e6, 288.5e6)
    assert annual["2024"]["_source_tags"]["interest_expense"] == OP


def test_nonoperating_before_operating_never_both():
    # ETN's 10-K of 2025 tags FY2023-24 under both, the same figure; were they two parts, the nonoperating one is the
    # one pretax income is after.
    annual = _annual(_years(NONOP, {2024: [("2025-02-27", 130.0e6)]}), _years(OP, {2024: [("2025-02-27", 90.0e6)]}))
    assert annual["2024"]["interest_expense"] == 130.0e6
    assert annual["2024"]["_source_tags"]["interest_expense"] == NONOP


def test_a_net_interest_figure_is_no_interest_expense():
    # NKE, NWSA, EMR, NEM tag only interest income less expense: no gross figure to read.
    annual = _annual(_years("InterestIncomeExpenseNonoperatingNet", {2025: [("2025-07-24", -50.0e6)]}, "05-31"),
                     _years("Revenues", {2025: [("2025-07-24", 46.3e9)]}, "05-31"))
    assert "interest_expense" not in annual["2025"]


def test_a_quarter_tagged_nonoperating_reads_it():
    # The 10-Qs and the 10-K of FY2024 on: the year-to-date ladder differenced, Q4 the year less nine months.
    s = "2024-01-01"
    ladder = [usd(180.0e6, s, "2024-03-31", fy=2024, fp="Q1", form="10-Q", filed="2024-04-25"),
              usd(370.0e6, s, "2024-06-30", fy=2024, fp="Q2", form="10-Q", filed="2024-07-25"),
              usd(560.0e6, s, "2024-09-29", fy=2024, fp="Q3", form="10-Q", filed="2024-10-24"),
              usd(755.0e6, s, "2024-12-29", fy=2024, fp="FY", form="10-K", filed="2025-02-13")]
    quarters = XBRLParser().extract_quarterly_financials({"facts": {"us-gaap": {NONOP: {"units": {"USD": ladder}}}}})
    assert {end: quarters[end]["interest_expense"] for end in ("2024-03-31", "2024-06-30", "2024-09-29",
                                                               "2024-12-29")} == {
        "2024-03-31": 180.0e6, "2024-06-30": 190.0e6, "2024-09-29": 190.0e6, "2024-12-29": 195.0e6}


def test_the_derived_ebit_adds_the_nonoperating_interest():
    # JNJ FY2025 states no operating income: EBIT was its $32,581M pretax income alone; now plus its $971M interest.
    annual = _annual(_years(PRETAX, {2025: [("2026-02-11", 32581.0e6)]}),
                     _years(NONOP, {2025: [("2026-02-11", 971.0e6)]}))
    m = CalculatedMetrics().calculate_all(annual["2025"])
    assert (m["ebit"], m["ebit_basis"]) == (33552.0e6, calculated_metrics.EBIT_FROM_PRETAX)
