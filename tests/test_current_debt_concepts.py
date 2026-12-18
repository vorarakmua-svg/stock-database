"""Two more current debt lines under concepts short-term debt didn't read (BUG-453): CME's 10-Ks tag their short-term
notes ($749.7M at 2012-12-31) as ShortTermNonBankLoansAndNotesPayable, ADI's 10-Ks their current notes ($300M at
2017-10-28) as UnsecuredDebtCurrent, beside the UnsecuredLongTermDebt long-term debt reads; their 10-Qs re-tag the
year end as ShortTermBorrowings or DebtCurrent, so the year-end quarter had short-term debt and the annual record none.
Read as BUG-415 reads notes and loans payable (the borrowings) and the current part of other debt (the maturities); not
a line that is a noncurrent figure the filing tags on the date (CME's 10-Q for 2014-03-31 tags 2013's $2.107B of notes
as both UnsecuredLongTermDebt and UnsecuredDebtCurrent)."""

from src.parsers.xbrl_parser import XBRLParser
from tests.conftest import usd


def _filings(*filings):
    """Company facts of filings, each ``(form, filed, end, {tag: value})``: what that filing tags on *end*."""
    us_gaap = {}
    for form, filed, end, tagged in filings:
        filing = dict(fy=int(filed[:4]), fp="FY" if form.startswith("10-K") else "Q1", form=form, filed=filed)
        for tag, val in tagged.items():
            us_gaap.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(usd(val, None, end, **filing))
    return {"facts": {"us-gaap": us_gaap}}


def _read(period, field):
    return period.get(field), period.get("_source_tags", {}).get(field)


_BS = {"LiabilitiesAndStockholdersEquity": 1.0e11, "Assets": 1.0e11, "LiabilitiesCurrent": 3.0e10}


def _adi(**more):
    ten_k = {**_BS, "UnsecuredLongTermDebt": 7.551084e9, "UnsecuredDebtCurrent": 0.300e9, **more}
    return _filings(("10-K", "2017-11-22", "2017-10-28", {k: v for k, v in ten_k.items() if v is not None}),
                    ("10-Q", "2018-02-28", "2017-10-28", {**_BS, "UnsecuredLongTermDebt": 7.551084e9,
                                                          "DebtCurrent": 0.300e9}))


def test_the_current_part_of_unsecured_debt_is_read_as_the_maturities():
    year = XBRLParser().extract_annual_financials(_adi())["2017"]
    assert _read(year, "short_term_debt") == (0.300e9, "UnsecuredDebtCurrent")
    assert _read(year, "long_term_debt") == (7.551084e9, "UnsecuredLongTermDebt")


def test_the_year_end_quarter_and_the_annual_record_then_agree():
    parser = XBRLParser()
    year = parser.extract_annual_financials(_adi())["2017"]
    quarter = parser.extract_quarterly_financials(_adi())["2017-10-28"]
    assert year["short_term_debt"] == quarter["short_term_debt"] == 0.300e9


def test_beside_maturities_the_unsecured_line_stays_unread():
    year = XBRLParser().extract_annual_financials(_adi(LongTermDebtCurrent=0.250e9))["2017"]
    assert _read(year, "short_term_debt") == (0.250e9, "LongTermDebtCurrent")


def test_beside_a_total_of_current_debt_the_unsecured_line_stays_unread():
    year = XBRLParser().extract_annual_financials(_adi(DebtCurrent=0.320e9))["2017"]
    assert _read(year, "short_term_debt") == (0.320e9, "DebtCurrent")


def test_a_current_line_that_is_the_noncurrent_figure_is_not_read():
    # CME's 10-Q tags the year end's notes as both UnsecuredLongTermDebt and UnsecuredDebtCurrent
    year = XBRLParser().extract_annual_financials(_adi(UnsecuredDebtCurrent=7.551084e9))["2017"]
    assert year.get("short_term_debt") is None


def test_a_current_line_within_rounding_of_the_noncurrent_figure_is_not_read():
    year = XBRLParser().extract_annual_financials(_adi(UnsecuredDebtCurrent=7.551084e9 * 0.996))["2017"]
    assert year.get("short_term_debt") is None


def _cme(**more):
    ten_k = {**_BS, "UnsecuredLongTermDebt": 2.1068e9, "ShortTermNonBankLoansAndNotesPayable": 0.7497e9, **more}
    return _filings(("10-K", "2013-03-01", "2012-12-31", {k: v for k, v in ten_k.items() if v is not None}))


def test_non_bank_loans_and_notes_are_read_as_the_borrowings():
    year = XBRLParser().extract_annual_financials(_cme())["2012"]
    assert _read(year, "short_term_debt") == (0.7497e9, "ShortTermNonBankLoansAndNotesPayable")


def test_beside_borrowings_the_non_bank_notes_stay_unread():
    year = XBRLParser().extract_annual_financials(_cme(ShortTermBorrowings=0.80e9))["2012"]
    assert _read(year, "short_term_debt") == (0.80e9, "ShortTermBorrowings")


def test_non_bank_notes_within_larger_maturities_stay_unread():
    year = XBRLParser().extract_annual_financials(_cme(LongTermDebtCurrent=0.90e9))["2012"]
    assert _read(year, "short_term_debt") == (0.90e9, "LongTermDebtCurrent")


def test_without_a_balance_sheet_the_line_is_a_notes():
    facts = _filings(("10-K", "2013-03-01", "2012-12-31", {"UnsecuredLongTermDebt": 2.1068e9,
                                                           "ShortTermNonBankLoansAndNotesPayable": 0.7497e9,
                                                           "LiabilitiesAndStockholdersEquity": 1.0e11}))
    year = XBRLParser().extract_annual_financials(facts)["2012"]
    assert year.get("short_term_debt") is None


def test_the_guard_reaches_the_lines_read_before():
    # BUG-415's lines too: a current line that is the noncurrent figure is that figure tagged twice
    facts = _filings(("10-K", "2025-02-20", "2024-12-31", {**_BS, "LongTermDebtNoncurrent": 1.0e9,
                                                           "OtherLongTermDebtCurrent": 1.0e9}))
    year = XBRLParser().extract_annual_financials(facts)["2024"]
    assert year.get("short_term_debt") is None
