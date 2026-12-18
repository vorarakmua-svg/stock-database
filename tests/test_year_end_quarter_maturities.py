"""A quarter on a fiscal year end reads its debt from several filings, the 10-K's and the later 10-Qs' comparative
columns: the annual report's total that holds the maturities doesn't keep them out of a quarter whose long-term debt
is the 10-Qs' noncurrent line (EXC's year ends; BUG-382)."""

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


_BS = {"LiabilitiesAndStockholdersEquity": 1.0e11, "Assets": 1.0e11, "LiabilitiesCurrent": 9.591e9}


# ---------------- (a) EXC: the 10-K's total, the 10-Qs' noncurrent line ----------------

def _exc(ten_q_noncurrent=39.692e9, later_10k=False):
    # EXC's FY2023 10-K tags its debt note's LongTermDebt $41.279B, its maturities $1.403B (as LongTermDebtCurrent and
    # LongTermDebtAndCapitalLeaseObligationsCurrent) and its $2.523B of borrowings at 2023-12-31, no noncurrent line;
    # its 2024 10-Qs' comparative column tags LongTermDebtNoncurrent $39.692B beside the same maturities and borrowings.
    ten_q = {**_BS, "LongTermDebtAndCapitalLeaseObligationsCurrent": 1.403e9, "ShortTermBorrowings": 2.523e9}
    if ten_q_noncurrent is not None:
        ten_q["LongTermDebtNoncurrent"] = ten_q_noncurrent
    filings = [
        ("10-K", "2024-02-21", "2023-12-31", {**_BS, "LongTermDebt": 41.279e9, "LongTermDebtCurrent": 1.403e9,
                                              "LongTermDebtAndCapitalLeaseObligationsCurrent": 1.403e9,
                                              "ShortTermBorrowings": 2.523e9}),
        ("10-Q", "2024-05-02", "2023-12-31", ten_q),
        ("10-Q", "2024-05-02", "2024-03-31", {**_BS, "LongTermDebtNoncurrent": 42.271e9,
                                              "LongTermDebtAndCapitalLeaseObligationsCurrent": 1.509e9,
                                              "ShortTermBorrowings": 1.2e9})]
    if later_10k:  # its FY2024 10-K's comparative column: the borrowings and maturities, no total
        filings.append(("10-K", "2025-02-12", "2023-12-31", {**_BS, "LongTermDebtCurrent": 1.403e9,
                                                            "ShortTermBorrowings": 2.523e9}))
    return _filings(*filings)


def test_a_year_end_quarter_on_the_10qs_noncurrent_line_reads_the_maturities_beside_the_borrowings():
    quarter = XBRLParser().extract_quarterly_financials(_exc())["2023-12-31"]
    assert _read(quarter, "long_term_debt") == (39.692e9, "LongTermDebtNoncurrent")
    assert quarter["short_term_debt"] == 2.523e9 + 1.403e9


def test_the_year_end_quarters_total_debt_is_the_annual_records():
    parser = XBRLParser()
    quarter = parser.extract_quarterly_financials(_exc())["2023-12-31"]
    year = parser.extract_annual_financials(_exc())["2023"]
    assert abs((quarter["long_term_debt"] + quarter["short_term_debt"])
               - (year["long_term_debt"] + year["short_term_debt"])) <= 0.005 * 43.802e9


def test_the_annual_record_keeps_its_total_with_the_maturities_and_the_borrowings_alone():
    # BUG-141 / BUG-267: no annual report tags a noncurrent line there, so the year reads the total holding them
    year = XBRLParser().extract_annual_financials(_exc())["2023"]
    assert _read(year, "long_term_debt") == (41.279e9, "LongTermDebt")
    assert _read(year, "short_term_debt") == (2.523e9, "ShortTermBorrowings")


def test_the_annual_record_keeps_the_total_holding_a_later_10ks_maturities():
    # the year end's total is kept for the annual record, which no 10-Q's noncurrent line reaches (BUG-267)
    year = XBRLParser().extract_annual_financials(_exc(later_10k=True))["2023"]
    assert _read(year, "long_term_debt") == (41.279e9, "LongTermDebt")
    assert _read(year, "short_term_debt") == (2.523e9, "ShortTermBorrowings")


def test_a_year_end_quarter_reads_a_later_10ks_maturities_beside_the_10qs_noncurrent_line():
    quarter = XBRLParser().extract_quarterly_financials(_exc(later_10k=True))["2023-12-31"]
    assert _read(quarter, "long_term_debt") == (39.692e9, "LongTermDebtNoncurrent")
    assert quarter["short_term_debt"] == 2.523e9 + 1.403e9


def test_a_year_end_quarter_that_reads_the_10ks_total_still_doesnt_read_the_maturities_again():
    # no 10-Q tags a noncurrent line on the year end: the quarter reads the total, which holds them
    quarter = XBRLParser().extract_quarterly_financials(_exc(ten_q_noncurrent=None))["2023-12-31"]
    assert _read(quarter, "long_term_debt") == (41.279e9, "LongTermDebt")
    assert _read(quarter, "short_term_debt") == (2.523e9, "ShortTermBorrowings")


def test_a_quarter_of_its_own_still_reads_its_10qs_lines_together():
    quarter = XBRLParser().extract_quarterly_financials(_exc())["2024-03-31"]
    assert _read(quarter, "long_term_debt") == (42.271e9, "LongTermDebtNoncurrent")
    assert quarter["short_term_debt"] == 1.2e9 + 1.509e9
