"""Short-term borrowings and current maturities that are lines apart where the filing says so (BUG-413, a residual of
BUG-259(b)): Xcel's FY2025 10-K tags its noncurrent long-term debt as LongTermDebt (2024's $27.316B, which its FY2024
10-K tagged as LongTermDebtAndCapitalLeaseObligations beside $1.103B of maturities), so the kept-total rule took its
year ends' maturities for a total's and read the borrowings alone. A filing whose LongTermDebt is the noncurrent figure
an earlier filing tags beside maturities has no such total. (Atmos Energy's FY2018, the other case, is decided by the
current-liabilities identity: tests/test_borrowings_holding_maturities_told.py.)"""

from src.parsers.xbrl_parser import XBRLParser
from tests.conftest import usd


def _add(facts, filing, end, **tagged):
    for tag, val in dict(tagged, LiabilitiesAndStockholdersEquity=40.0e9, Assets=40.0e9).items():
        if val is not None:
            facts["facts"]["us-gaap"].setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(
                usd(val, None, end, **filing))
    return facts


def _std(facts, fy):
    return XBRLParser().extract_annual_financials(facts)[fy].get("short_term_debt")


_K24 = dict(fy=2024, fp="FY", form="10-K", filed="2025-02-27")
_K25 = dict(fy=2025, fp="FY", form="10-K", filed="2026-02-25")
_MATS = "LongTermDebtAndCapitalLeaseObligationsCurrent"


def _xel(earlier=True, earlier_maturities=1.103e9):
    facts = {"facts": {"us-gaap": {}}}
    if earlier:
        _add(facts, _K24, "2024-12-31", ShortTermBorrowings=0.695e9, LongTermDebtAndCapitalLeaseObligations=27.316e9,
             **{_MATS: earlier_maturities})
    _add(facts, _K25, "2024-12-31", ShortTermBorrowings=0.695e9, LongTermDebt=27.316e9, **{_MATS: 1.103e9})
    return _add(facts, _K25, "2025-12-31", ShortTermBorrowings=1.550e9, LongTermDebt=31.832e9, **{_MATS: 0.501e9})


def test_xels_long_term_debt_is_its_noncurrent_line():
    facts = _xel()
    assert _std(facts, "2025") == 2.051e9
    assert _std(facts, "2024") == 1.798e9
    assert XBRLParser().extract_annual_vintages(facts)["2025"]["2026-02-25"].get("short_term_debt") == 2.051e9


def test_the_earlier_10ks_vintage_reads_its_own_lines():
    facts = _xel()
    assert XBRLParser().extract_annual_vintages(facts)["2024"]["2025-02-27"].get("short_term_debt") == 1.798e9


def test_with_no_earlier_filing_the_total_holds_the_maturities():
    assert _std(_xel(earlier=False), "2025") == 1.550e9


def test_an_earlier_figure_beside_no_maturities_says_nothing():
    # the long-term debt equal to a noncurrent figure where there were no maturities is that total
    assert _std(_xel(earlier_maturities=0.0), "2025") == 1.550e9


def test_an_earlier_figure_off_by_more_than_the_rounding_says_nothing():
    facts = {"facts": {"us-gaap": {}}}
    _add(facts, _K24, "2024-12-31", ShortTermBorrowings=0.695e9, LongTermDebtAndCapitalLeaseObligations=27.2e9,
         **{_MATS: 1.103e9})
    _add(facts, _K25, "2024-12-31", ShortTermBorrowings=0.695e9, LongTermDebt=27.316e9, **{_MATS: 1.103e9})
    _add(facts, _K25, "2025-12-31", ShortTermBorrowings=1.550e9, LongTermDebt=31.832e9, **{_MATS: 0.501e9})
    assert _std(facts, "2025") == 1.550e9


def test_a_later_filings_noncurrent_figure_says_nothing_of_an_earlier_total():
    # no look-ahead: the FY2025 10-K's LongTermDebt is judged by the filings before it, not after
    facts = {"facts": {"us-gaap": {}}}
    _add(facts, _K24, "2024-12-31", ShortTermBorrowings=0.695e9, LongTermDebt=27.316e9, **{_MATS: 1.103e9})
    _add(facts, _K25, "2024-12-31", ShortTermBorrowings=0.695e9, LongTermDebtAndCapitalLeaseObligations=27.316e9,
         **{_MATS: 1.103e9})
    assert XBRLParser().extract_annual_vintages(facts)["2024"]["2025-02-27"].get("short_term_debt") == 0.695e9


def test_a_total_that_is_the_earlier_noncurrent_figure_and_its_maturities_stays_a_total():
    # DG's FY2020 10-K: $2.911993B at 2020-01-31, its FY2019 10-K's $2.911438B and $0.555M of maturities
    facts = {"facts": {"us-gaap": {}}}
    _add(facts, _K24, "2024-12-31", LongTermDebtAndCapitalLeaseObligations=2.911438e9, **{_MATS: 0.000555e9})
    _add(facts, _K25, "2024-12-31", LongTermDebt=2.911993e9)
    _add(facts, _K25, "2025-12-31", ShortTermBorrowings=0.1e9, LongTermDebt=4.130975e9, **{_MATS: 0.05e9})
    assert _std(facts, "2024") is None
    assert _std(facts, "2025") == 0.1e9


def test_an_earlier_figure_with_no_maturities_tagged_says_nothing():
    facts = _xel()
    facts["facts"]["us-gaap"]["LongTermDebtAndCapitalLeaseObligations"]["units"]["USD"].append(
        usd(31.832e9, None, "2025-12-31", fy=2025, fp="Q3", form="10-Q", filed="2025-11-01"))
    assert _std(facts, "2025") == 2.051e9
