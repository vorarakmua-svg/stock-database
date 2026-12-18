"""A quarter on a fiscal year end reads its debt from several filings, the 10-K's and the later 10-Qs' comparative
columns: a total one filing's current debt shows holding the maturities goes with the same figure in the other filings
on that date, outside a vintage (TRGP's 2019-12-31; BUG-382)."""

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


# ---------------- (b) TRGP: the 10-K's set-aside total repeated by the 10-Qs ----------------

def _trgp(ten_q_total=7.8224e9, ten_q_filed="2020-05-07", ten_k_current=0.370e9):
    # TRGP's FY2019 10-K tags LongTermDebt $7.8224B (its $0.370B of current debt within it) beside its noncurrent
    # LongTermDebtAndCapitalLeaseObligations $7.4402B and DebtCurrent $0.370B; its 2020 10-Qs' comparative column the
    # same total and noncurrent figure, but no current debt.
    ten_k = {**_BS, "LongTermDebt": 7.8224e9, "LongTermDebtAndCapitalLeaseObligations": 7.4402e9}
    if ten_k_current is not None:
        ten_k["DebtCurrent"] = ten_k_current
    return _filings(
        ("10-K", "2020-02-20", "2019-12-31", ten_k),
        ("10-Q", ten_q_filed, "2019-12-31", {**_BS, "LongTermDebt": ten_q_total,
                                             "LongTermDebtAndCapitalLeaseObligations": 7.4402e9}),
        ("10-Q", "2020-05-07", "2020-03-31", {**_BS, "LongTermDebt": 7.92e9}))


def test_a_total_the_10ks_current_debt_holds_is_set_aside_in_the_10qs_on_that_date_too():
    quarter = XBRLParser().extract_quarterly_financials(_trgp())["2019-12-31"]
    assert _read(quarter, "long_term_debt") == (7.4402e9, "LongTermDebtAndCapitalLeaseObligations")
    assert _read(quarter, "short_term_debt") == (0.370e9, "DebtCurrent")


def test_the_year_end_quarter_then_reads_the_annual_records_debt():
    parser = XBRLParser()
    quarter = parser.extract_quarterly_financials(_trgp())["2019-12-31"]
    year = parser.extract_annual_financials(_trgp())["2019"]
    for field in ("long_term_debt", "short_term_debt"):
        assert _read(quarter, field) == _read(year, field)


def test_an_earlier_filings_same_total_goes_with_a_later_filings_verdict():
    # the date's verdict, whichever filing tells it: a 10-Q filed before the 10-K repeats the total
    quarter = XBRLParser().extract_quarterly_financials(_trgp(ten_q_filed="2020-01-15"))["2019-12-31"]
    assert _read(quarter, "long_term_debt") == (7.4402e9, "LongTermDebtAndCapitalLeaseObligations")


def test_another_figure_on_the_date_is_not_set_aside():
    # a filing that restates the total is its own: kept
    quarter = XBRLParser().extract_quarterly_financials(_trgp(ten_q_total=7.9e9))["2019-12-31"]
    assert _read(quarter, "long_term_debt") == (7.9e9, "LongTermDebt")


def test_without_current_debt_the_total_stays_everywhere():
    quarter = XBRLParser().extract_quarterly_financials(_trgp(ten_k_current=None))["2019-12-31"]
    assert _read(quarter, "long_term_debt") == (7.8224e9, "LongTermDebt")


def test_a_quarter_of_its_own_keeps_its_total():
    quarter = XBRLParser().extract_quarterly_financials(_trgp())["2020-03-31"]
    assert _read(quarter, "long_term_debt") == (7.92e9, "LongTermDebt")


def test_a_10qs_verdict_doesnt_reach_the_annual_record():
    # a 10-Q's comparative column shows the year end's total holding the maturities; the 10-K tags the total alone:
    # the annual record reads its annual reports, so the 10-K's total stands there
    facts = _filings(
        ("10-K", "2020-02-20", "2019-12-31", {**_BS, "LongTermDebt": 7.8224e9}),
        ("10-Q", "2020-05-07", "2019-12-31", {**_BS, "LongTermDebt": 7.8224e9,
                                              "LongTermDebtAndCapitalLeaseObligations": 7.4402e9,
                                              "DebtCurrent": 0.370e9}))
    year = XBRLParser().extract_annual_financials(facts)["2019"]
    assert _read(year, "long_term_debt") == (7.8224e9, "LongTermDebt")
    quarter = XBRLParser().extract_quarterly_financials(facts)["2019-12-31"]
    assert _read(quarter, "long_term_debt") == (7.4402e9, "LongTermDebtAndCapitalLeaseObligations")


def test_a_vintage_reads_its_own_filings_total():
    # a vintage is its own filing's view: the FY2019 10-K's verdict doesn't reach a later 10-K's vintage that
    # repeats the total alone
    facts = _filings(
        ("10-K", "2020-02-20", "2019-12-31", {**_BS, "LongTermDebt": 7.8224e9,
                                              "LongTermDebtAndCapitalLeaseObligations": 7.4402e9,
                                              "DebtCurrent": 0.370e9}),
        ("10-K", "2021-02-18", "2019-12-31", {**_BS, "LongTermDebt": 7.8224e9}))
    vintages = XBRLParser().extract_annual_vintages(facts)
    later = vintages["2019"]["2021-02-18"]
    assert _read(later, "long_term_debt") == (7.8224e9, "LongTermDebt")


def test_a_total_its_figures_dont_make_up_doesnt_reach_a_later_filings_copy():
    # BIIB's FY2013 10-K tags its balance sheet's $592.4M of notes payable as LongTermDebt beside a $567.9M note
    # (LongTermNotesPayable) and $3.5M of current debt, which don't make it up; its FY2014 10-K repeats the $592.4M
    facts = _filings(
        ("10-K", "2014-02-06", "2013-12-31", {**_BS, "LongTermDebt": 592.433e6, "LongTermNotesPayable": 567.9e6,
                                              "DebtCurrent": 3.494e6}),
        ("10-K", "2015-02-04", "2013-12-31", {**_BS, "LongTermDebt": 592.433e6, "DebtCurrent": 3.494e6}))
    assert _read(XBRLParser().extract_annual_financials(facts)["2013"], "long_term_debt") == (592.433e6, "LongTermDebt")
    quarter = XBRLParser().extract_quarterly_financials(facts)["2013-12-31"]
    assert _read(quarter, "long_term_debt") == (592.433e6, "LongTermDebt")


def test_a_later_10ks_copy_of_a_total_its_filing_made_up_is_set_aside_in_the_annual_record():
    # TRGP's FY2022 10-K repeats FY2021's $6.597B total ($6.434B and $0.150B of current debt) alone
    facts = _filings(
        ("10-K", "2022-02-24", "2021-12-31", {**_BS, "LongTermDebt": 6.5972e9,
                                              "LongTermDebtAndCapitalLeaseObligations": 6.4344e9,
                                              "DebtCurrent": 0.150e9}),
        ("10-K", "2023-02-22", "2021-12-31", {**_BS, "LongTermDebt": 6.5972e9,
                                              "LongTermDebtAndCapitalLeaseObligations": 6.4344e9}))
    year = XBRLParser().extract_annual_financials(facts)["2021"]
    assert _read(year, "long_term_debt") == (6.4344e9, "LongTermDebtAndCapitalLeaseObligations")
    assert _read(year, "short_term_debt") == (0.150e9, "DebtCurrent")


def test_the_same_total_on_another_date_is_not_set_aside():
    # the 10-K's set-aside 2019-12-31 total, repeated as the next quarter's own figure (the debt unchanged), stays that
    # quarter's long-term debt: the total goes with its date, not its value (BUG-456)
    facts = _filings(
        ("10-K", "2020-02-20", "2019-12-31", {**_BS, "LongTermDebt": 7.8224e9,
                                              "LongTermDebtAndCapitalLeaseObligations": 7.4402e9,
                                              "DebtCurrent": 0.370e9}),
        ("10-Q", "2020-05-07", "2020-03-31", {**_BS, "LongTermDebt": 7.8224e9}))
    quarter = XBRLParser().extract_quarterly_financials(facts)["2020-03-31"]
    assert _read(quarter, "long_term_debt") == (7.8224e9, "LongTermDebt")
