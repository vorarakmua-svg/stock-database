"""Commercial paper inside a line of current maturities (BUG-414, a residual of BUG-259(c)): Cardinal Health's FY2017
10-K tags its balance sheet's "current portion of long-term obligations and other short-term borrowings", $1.327B, as
LongTermDebtAndCapitalLeaseObligationsCurrent, and the $855M of commercial paper that line holds as CommercialPaper,
with no DebtCurrent or ShortTermBorrowings. BUG-143's rule judges a paper only by a DebtCurrent or borrowings, so the
paper was added again: total debt $11.250B where the balance sheet's is $10.395B. Its current liabilities, $21.221B,
are its payables ($17.906B), its other accrued liabilities ($1.988B) and the $1.327B line exactly: no room for the
paper beside them. Where the current liabilities can't hold the paper beside the maturities and the filing's other
lines, but hold the maturities, the maturities hold it."""

import pytest

from src.parsers.annual_snapshots import build_snapshots
from src.parsers.calculated_metrics import CalculatedMetrics
from src.parsers.xbrl_parser import XBRLParser
from tests.conftest import usd

_MATS = "LongTermDebtAndCapitalLeaseObligationsCurrent"
_K17 = dict(fy=2017, fp="FY", form="10-K", filed="2017-08-10")
_K18 = dict(fy=2018, fp="FY", form="10-K", filed="2018-08-22")
_END = "2017-06-30"


def _add(facts, filing, end=_END, **tagged):
    for tag, val in dict(tagged, LiabilitiesAndStockholdersEquity=40.0e9, Assets=40.0e9).items():
        facts["facts"]["us-gaap"].setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(
            usd(val, None, end, **filing))
    return facts


def _cah(filing=_K17, **more):
    # Cardinal Health at 2017-06-30 as its FY2017 10-K tags it
    tagged = dict(LiabilitiesCurrent=21.221e9, AccountsPayableCurrent=17.906e9,
                  OtherAccruedLiabilitiesCurrent=1.988e9, LongTermDebtAndCapitalLeaseObligations=9.068e9,
                  CommercialPaper=0.855e9, **{_MATS: 1.327e9})
    tagged.update(more)
    return _add({"facts": {"us-gaap": {}}}, filing, **{k: v for k, v in tagged.items() if v is not None})


def _debt(period):
    return period.get("short_term_debt"), period.get("commercial_paper")


def _year(facts, fy="2017"):
    return XBRLParser().extract_annual_financials(facts)[fy]


def test_cahs_paper_inside_its_maturities_is_counted_once():
    year = _year(_cah())
    assert _debt(year) == (1.327e9, 0.0)
    assert CalculatedMetrics().calculate_all(year)["total_debt"] == pytest.approx(10.395e9)


def test_a_quarter_and_the_vintage_count_it_once():
    facts = _cah()
    assert _debt(XBRLParser().extract_quarterly_financials(facts)[_END]) == (1.327e9, 0.0)
    assert _debt(XBRLParser().extract_annual_vintages(facts)["2017"]["2017-08-10"]) == (1.327e9, 0.0)


def test_a_later_10ks_vintage_that_shows_the_maturities_alone_states_no_paper():
    # CAH's FY2018 10-K repeats 2017's lines but no paper: its vintage of 2017 states the FY2017 10-K's, held
    facts = _cah()
    _add(facts, _K18, LiabilitiesCurrent=21.221e9, AccountsPayableCurrent=17.906e9,
         OtherAccruedLiabilitiesCurrent=1.988e9, LongTermDebtAndCapitalLeaseObligations=9.068e9, **{_MATS: 1.327e9})
    assert _debt(XBRLParser().extract_annual_vintages(facts)["2017"]["2018-08-22"]) == (1.327e9, 0.0)


def test_the_as_of_record_counts_it_once_from_the_10ks_day():
    rows = [row for row in build_snapshots(XBRLParser(), _cah(), ticker="X", years_back=None).rows
            if row["fiscal_year"] == 2017]
    assert [(row["known_from"], row.get("commercial_paper")) for row in rows] == [("2017-08-10", 0.0)]


def test_parkers_10q_holds_it_by_its_payables_compensation_and_taxes():
    # PH's 10-Q for 2025-09-30: $6.779B = $2.150B + $0.432B + $0.411B + $0.938B of other lines + $2.848B, which hold
    # the $2.800B of paper
    q10 = dict(fy=2026, fp="Q1", form="10-Q", filed="2025-11-06")
    facts = _add({"facts": {"us-gaap": {}}}, q10, end="2025-09-30", LiabilitiesCurrent=6.779e9,
                 AccountsPayableCurrent=2.150e9, EmployeeRelatedLiabilitiesCurrent=0.432e9,
                 AccruedIncomeTaxesCurrent=0.411e9, OtherLiabilitiesCurrent=0.938e9, CommercialPaper=2.8e9,
                 LongTermDebtAndCapitalLeaseObligations=7.485e9, **{_MATS: 2.848e9})
    assert _debt(XBRLParser().extract_quarterly_financials(facts)["2025-09-30"]) == (2.848e9, 0.0)


def test_maturities_the_paper_rounds_above_hold_it():
    # PH's 2025-12-31: $2.386B of maturities beside $2.400B of paper at its face
    year = _year(_cah(CommercialPaper=1.35e9, LiabilitiesCurrent=21.221e9))
    assert _debt(year) == (1.327e9, 0.0)


def test_maturities_well_below_the_paper_dont_hold_it():
    # DHR's 2009-10 shape: $44M of maturities beside $180M of paper, which its long-term debt holds (BUG-253)
    year = _year(_cah(CommercialPaper=1.4e9))
    assert _debt(year) == (1.327e9, 1.4e9)


def test_paper_the_current_liabilities_hold_beside_the_maturities_is_a_line_of_its_own():
    # WMB's, HD's: the paper and the maturities are both lines of the balance sheet
    year = _year(_cah(LiabilitiesCurrent=22.076e9))
    assert _debt(year) == (1.327e9, 0.855e9)


def test_paper_within_the_bounds_half_percent_stays():
    # the lines with both are $22.076B, 0.35% above $22.0B: within the bound, so the paper is still a line
    year = _year(_cah(LiabilitiesCurrent=22.0e9))
    assert _debt(year) == (1.327e9, 0.855e9)


def test_without_the_other_accruals_the_payables_alone_dont_tell():
    year = _year(_cah(OtherAccruedLiabilitiesCurrent=None))
    assert _debt(year) == (1.327e9, 0.855e9)


def test_lines_above_the_current_liabilities_with_the_maturities_tell_nothing():
    # the other accruals overlap the payables: $17.906B + $2.5B + $1.327B is above $21.221B with the maturities alone
    year = _year(_cah(OtherAccruedLiabilitiesCurrent=2.5e9))
    assert _debt(year) == (1.327e9, 0.855e9)


def test_the_payables_compensation_and_taxes_tell_where_the_other_accruals_overlap_them():
    # UNP's shape: its payables and other current liabilities with the maturities are its current liabilities; an
    # other-accruals figure inside them would overflow, so the lines without it decide
    year = _year(_cah(AccountsPayableCurrent=19.894e9, OtherAccruedLiabilitiesCurrent=1.988e9))
    assert _debt(year) == (1.327e9, 0.0)


def test_a_debt_current_the_record_reads_decides_instead():
    # a later 10-K tags 2017's current debt as DebtCurrent without the paper: the record reads it and the paper beside
    facts = _cah()
    _add(facts, _K18, DebtCurrent=0.472e9)
    assert _debt(_year(facts)) == (0.472e9, 0.855e9)


def test_a_paper_of_nothing_beside_no_maturities_reads_nothing():
    # ADP's 2013-06-30: CommercialPaper $0 with no short-term figure on the date
    facts = _add({"facts": {"us-gaap": {}}}, _K17, LiabilitiesCurrent=21.221e9, AccountsPayableCurrent=17.906e9,
                 CommercialPaper=0.0)
    assert _debt(_year(facts)) == (None, 0.0)
