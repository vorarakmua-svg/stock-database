"""DebtAndCapitalLeaseObligations as a long-term debt total of LongTermDebt's kind (BUG-331, the decided option A):
HST's 10-Ks tag LongTermDebt on their credit facility's loans ($0.896B for FY2024) and the balance sheet's debt
($5.083B) only as DebtAndCapitalLeaseObligations, so long-term debt read the facility. A LongTermDebt under half of it
is a part; it is read less the current part the same filing tags (Q23's rule)."""

import pytest

from src.parsers.annual_snapshots import build_snapshots
from src.parsers.calculated_metrics import CalculatedMetrics
from src.parsers.xbrl_parser import XBRLParser
from tests.conftest import usd

_K10 = dict(fy=2024, fp="FY", form="10-K", filed="2025-02-26")
_LATER = dict(fy=2025, fp="FY", form="10-K", filed="2026-02-25")
_Q10 = dict(fy=2025, fp="Q1", form="10-Q", filed="2025-05-01")
_END = "2024-12-31"


def _facts(end=_END, filing=_K10, **tagged):
    """A balance sheet on *end* (its total tagged beside) holding the given tags (tag=value)."""
    us_gaap = {tag: {"units": {"USD": [usd(val, None, end, **filing)]}} for tag, val in tagged.items()}
    for tag in ("LiabilitiesAndStockholdersEquity", "Assets"):
        us_gaap[tag] = {"units": {"USD": [usd(13.0e9, None, end, **filing)]}}
    return {"facts": {"us-gaap": us_gaap}}


def _add(facts, filing, end=_END, **tagged):
    for tag, val in dict(tagged, LiabilitiesAndStockholdersEquity=13.0e9, Assets=13.0e9).items():
        facts["facts"]["us-gaap"].setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(
            usd(val, None, end, **filing))
    return facts


def _ltd(period):
    return period.get("long_term_debt"), period.get("_source_tags", {}).get("long_term_debt")


def _year(facts, fy="2024"):
    return XBRLParser().extract_annual_financials(facts)[fy]


def test_hsts_debt_and_lease_obligations_beside_its_facilitys_long_term_debt():
    # HST's FY2024 10-K: LongTermDebt $0.896B (the facility's term loans), DebtAndCapitalLeaseObligations $5.083B
    # (senior notes $3.993B, the facility $0.992B, mortgage $0.098B), DebtInstrumentCarryingAmount $5.146B (principal)
    year = _year(_facts(LongTermDebt=0.896e9, DebtAndCapitalLeaseObligations=5.083e9,
                        DebtInstrumentCarryingAmount=5.146e9, SeniorNotes=3.993e9, LineOfCredit=0.992e9))
    assert _ltd(year) == (5.083e9, "DebtAndCapitalLeaseObligations")
    assert CalculatedMetrics().calculate_all(year)["total_debt"] == pytest.approx(5.083e9)


def test_the_debt_and_lease_obligations_alone_are_read():
    assert _ltd(_year(_facts(DebtAndCapitalLeaseObligations=5.083e9))) == (5.083e9, "DebtAndCapitalLeaseObligations")


@pytest.mark.parametrize("total", ["LongTermDebt"])
def test_a_total_of_its_kind_at_half_of_it_or_more_is_read(total):
    # RF's FY2024: LongTermDebt $5.993B beside $6.493B (notes payable 95% or less of it are a part: BUG-409,
    # tests/test_notes_in_debt_and_leases.py)
    assert _ltd(_year(_facts(**{total: 2.5415e9, "DebtAndCapitalLeaseObligations": 5.083e9}))) == (2.5415e9, total)


@pytest.mark.parametrize("total", ["LongTermDebt", "NotesPayable"])
def test_a_total_of_its_kind_under_half_of_it_is_a_part(total):
    assert _ltd(_year(_facts(**{total: 2.5414e9, "DebtAndCapitalLeaseObligations": 5.083e9}))) == (
        5.083e9, "DebtAndCapitalLeaseObligations")


@pytest.mark.parametrize("noncurrent", ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"])
def test_a_noncurrent_figure_beside_it_is_read_first(noncurrent):
    year = _year(_facts(DebtAndCapitalLeaseObligations=5.083e9, LongTermDebtCurrent=0.2e9, **{noncurrent: 0.5e9}))
    assert _ltd(year) == (0.5e9, noncurrent)


def test_read_less_the_short_term_debt_the_same_filing_tags():
    year = _year(_facts(DebtAndCapitalLeaseObligations=5.083e9, DebtCurrent=0.583e9))
    assert _ltd(year) == (4.5e9, "DebtAndCapitalLeaseObligations")
    assert CalculatedMetrics().calculate_all(year)["total_debt"] == pytest.approx(5.083e9)


def test_read_less_the_borrowings_and_maturities_together():
    # no DebtCurrent: the record reads the two as one DebtCurrent (BUG-159), and so does the current part
    year = _year(_facts(DebtAndCapitalLeaseObligations=5.083e9, ShortTermBorrowings=0.083e9,
                        LongTermDebtCurrent=0.5e9))
    assert _ltd(year) == (4.5e9, "DebtAndCapitalLeaseObligations")
    assert CalculatedMetrics().calculate_all(year)["total_debt"] == pytest.approx(5.083e9)


def test_read_less_the_commercial_paper_no_short_term_figure_holds():
    year = _year(_facts(DebtAndCapitalLeaseObligations=5.083e9, CommercialPaper=0.583e9))
    assert _ltd(year) == (4.5e9, "DebtAndCapitalLeaseObligations")


def test_beside_another_filings_current_debt_alone_it_isnt_read():
    # the current part is the one the same filing tags: a later report's DebtCurrent on the date isn't it
    facts = _add(_facts(DebtAndCapitalLeaseObligations=5.083e9), _LATER, DebtCurrent=0.583e9)
    assert _ltd(_year(facts)) == (None, None)


def test_the_filings_own_vintage_reads_it_whole_beside_another_filings_current_debt():
    facts = _add(_facts(DebtAndCapitalLeaseObligations=5.083e9), _LATER, DebtCurrent=0.583e9)
    views = XBRLParser().extract_annual_vintages(facts)["2024"]
    assert _ltd(views["2025-02-26"]) == (5.083e9, "DebtAndCapitalLeaseObligations")


def test_a_quarter_reads_it_and_no_current_line_its_10q_shows():
    # the 10-Q tags its current notes under a concept short-term debt doesn't read, at its year-end column with the
    # 10-K's short-term debt (BUG-292's line); the quarter's debt and lease obligations hold them
    facts = _facts(DebtAndCapitalLeaseObligations=5.083e9, DebtCurrent=0.4e9)
    _add(facts, _Q10, NotesPayableCurrent=0.4e9)
    _add(facts, _Q10, end="2025-03-31", LongTermDebt=0.9e9, DebtAndCapitalLeaseObligations=5.1e9,
         NotesPayableCurrent=0.45e9)
    quarter = XBRLParser().extract_quarterly_financials(facts)["2025-03-31"]
    assert _ltd(quarter) == (5.1e9, "DebtAndCapitalLeaseObligations")
    assert quarter.get("short_term_debt") is None
    assert CalculatedMetrics().calculate_all(quarter)["total_debt"] == pytest.approx(5.1e9)


def test_the_as_of_record_reads_it_from_its_filing_day():
    rows = [row for row in build_snapshots(XBRLParser(), _facts(LongTermDebt=0.896e9,
                                                                 DebtAndCapitalLeaseObligations=5.083e9),
                                           ticker="X", years_back=None).rows if row["fiscal_year"] == 2024]
    assert [(row["known_from"], row.get("long_term_debt")) for row in rows] == [("2025-02-26", 5.083e9)]


def test_a_10q_that_tags_them_alone_reads_them():
    # (BUG-171's not-a-line case for this concept: a long-term debt figure of its own now)
    facts = _facts(LongTermDebtNoncurrent=0.250e9)
    _add(facts, _Q10, DebtAndCapitalLeaseObligations=0.250e9)
    _add(facts, _Q10, end="2025-03-31", DebtAndCapitalLeaseObligations=0.300e9)
    quarter = XBRLParser().extract_quarterly_financials(facts)["2025-03-31"]
    assert _ltd(quarter) == (0.300e9, "DebtAndCapitalLeaseObligations")
