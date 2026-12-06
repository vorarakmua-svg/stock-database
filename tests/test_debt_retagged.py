"""A LongTermDebt a later annual report re-tags as an instrument's carrying amount (BUG-255): CVX's FY2018 10-K tags a
note's $23.730B as LongTermDebt and its balance sheet's $28.733B only with the current maturities; its FY2019 10-K
re-tags the $23.730B as DebtInstrumentCarryingAmount and the $28.733B as LongTermDebtAndCapitalLeaseObligations, which
the annual record reads (the decided rule: not the FY2018 10-K's own vintage)."""

from src.parsers.annual_snapshots import build_snapshots
from src.parsers.xbrl_parser import XBRLParser
from tests.conftest import usd

_FY2018 = dict(fy=2018, fp="FY", form="10-K", filed="2019-02-22")
_FY2019 = dict(fy=2019, fp="FY", form="10-K", filed="2020-02-21")
_END = "2018-12-31"


def _facts(first=None, later=None, end=_END):
    """The FY2018 10-K's tags (*first*) and the FY2019 10-K's (*later*) on *end*, each beside its balance sheet's
    total; the FY2019 10-K's own year too, so it is an annual report of its year."""
    us_gaap = {}
    for filing, tagged in ((_FY2018, first or {}), (_FY2019, later or {})):
        for tag, val in dict(tagged, LiabilitiesAndStockholdersEquity=253.863e9).items():
            us_gaap.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(usd(val, None, end, **filing))
    us_gaap["LiabilitiesAndStockholdersEquity"]["units"]["USD"].append(usd(237.428e9, None, "2019-12-31", **_FY2019))
    return {"facts": {"us-gaap": us_gaap}}


_CVX_2018 = {"LongTermDebt": 23.730e9,
             "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities": 28.733e9,
             "LongTermDebtCurrent": 4.999e9}
_CVX_2019 = {"DebtInstrumentCarryingAmount": 23.730e9, "LongTermDebtAndCapitalLeaseObligations": 28.733e9,
             "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities": 28.733e9,
             "LongTermDebtCurrent": 5.000e9}


def _ltd(period):
    return period.get("long_term_debt"), period.get("_source_tags", {}).get("long_term_debt")


def _year(facts, fy="2018"):
    return XBRLParser().extract_annual_financials(facts)[fy]


def test_cvx_fy2018_reads_the_balance_sheets_figure_a_later_report_tags_noncurrent():
    assert _ltd(_year(_facts(_CVX_2018, _CVX_2019))) == (28.733e9, "LongTermDebtAndCapitalLeaseObligations")


def test_the_year_end_checkpoint_of_the_quarterly_record_reads_it_too():
    quarter = XBRLParser().extract_quarterly_financials(_facts(_CVX_2018, _CVX_2019))[_END]
    assert _ltd(quarter) == (28.733e9, "LongTermDebtAndCapitalLeaseObligations")


def test_the_earlier_reports_vintage_keeps_its_own_figure():
    views = XBRLParser().extract_annual_vintages(_facts(_CVX_2018, _CVX_2019))["2018"]
    assert _ltd(views["2019-02-22"]) == (23.730e9, "LongTermDebt")
    assert _ltd(views["2020-02-21"]) == (28.733e9, "LongTermDebtAndCapitalLeaseObligations")


def test_the_as_of_record_reads_the_later_report_from_its_filing_day():
    rows = [row for row in build_snapshots(XBRLParser(), _facts(_CVX_2018, _CVX_2019), ticker="X",
                                           years_back=None).rows if row["fiscal_year"] == 2018 and row["present"]]
    assert [(row["known_from"], row.get("long_term_debt")) for row in rows] == [
        ("2019-02-22", 23.730e9), ("2020-02-21", 28.733e9)]


def test_a_report_alone_keeps_its_long_term_debt():
    assert _ltd(_year(_facts(_CVX_2018))) == (23.730e9, "LongTermDebt")


def test_a_carrying_amount_of_another_figure_leaves_the_long_term_debt_read():
    later = dict(_CVX_2019, DebtInstrumentCarryingAmount=23.731e9)
    assert _ltd(_year(_facts(_CVX_2018, later))) == (23.730e9, "LongTermDebt")


def test_a_later_report_with_no_noncurrent_figure_beside_the_carrying_amount_leaves_it_read():
    later = {"DebtInstrumentCarryingAmount": 23.730e9,
             "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities": 28.733e9}
    assert _ltd(_year(_facts(_CVX_2018, later))) == (23.730e9, "LongTermDebt")


def test_the_carrying_amount_in_the_same_report_says_nothing_of_a_re_tagging():
    # a noncurrent figure below the total, and no maturities: BUG-141 keeps the total, which ranks first; the same
    # report's carrying amount is no later report's
    first = {"LongTermDebt": 23.730e9, "DebtInstrumentCarryingAmount": 23.730e9,
             "LongTermDebtAndCapitalLeaseObligations": 20.0e9}
    assert _ltd(_year(_facts(first))) == (23.730e9, "LongTermDebt")


def test_a_later_reports_carrying_amount_in_a_10q_says_nothing():
    facts = _facts(_CVX_2018)
    quarterly = dict(fy=2019, fp="Q1", form="10-Q", filed="2019-05-02")
    for tag, val in (("DebtInstrumentCarryingAmount", 23.730e9), ("LongTermDebtAndCapitalLeaseObligations", 28.733e9),
                     ("LiabilitiesAndStockholdersEquity", 253.863e9)):
        facts["facts"]["us-gaap"].setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(
            usd(val, None, _END, **quarterly))
    assert _ltd(_year(facts)) == (23.730e9, "LongTermDebt")
