"""A zero a filing tags under one of long-term debt's tags, beside a noncurrent debt figure above zero the same filing
tags on the date that isn't its current debt, is a line with nothing on it, not the filer's long-term debt: it no
longer stands over the debt by its tag's rank (TSLA FY2013, BIIB FY2014, TWLO's 2018-12-31 quarter; BUG-452)."""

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


_BS = {"LiabilitiesAndStockholdersEquity": 1.0e10, "Assets": 1.0e10, "LiabilitiesCurrent": 0.675e9}


# ---------------- TSLA FY2013: LongTermDebtNoncurrent 0 beside unmapped ConvertibleDebtNoncurrent ----------------

def _tsla(beside="ConvertibleDebtNoncurrent", current=0.182e6, later=True):
    # TSLA's FY2013 10-K tags LongTermDebtNoncurrent 0 (its repaid DOE loan's line) beside its $586.1M of convertible
    # notes as ConvertibleDebtNoncurrent, and ConvertibleDebtCurrent $0.182M; its FY2014 10-K tags the 2013 notes
    # as ConvertibleLongTermNotesPayable.
    ten_k = {**_BS, "LongTermDebtNoncurrent": 0.0, beside: 586.119e6}
    if current is not None:
        ten_k["ConvertibleDebtCurrent"] = current
    filings = [("10-K", "2014-02-26", "2013-12-31", ten_k)]
    if later:
        filings.append(("10-K", "2015-02-26", "2013-12-31", {**_BS, "ConvertibleLongTermNotesPayable": 586.119e6}))
    return _filings(*filings)


def test_a_zero_beside_the_filings_own_noncurrent_debt_gives_way():
    year = XBRLParser().extract_annual_financials(_tsla())["2013"]
    assert _read(year, "long_term_debt") == (586.119e6, "ConvertibleLongTermNotesPayable")


def test_with_no_figure_the_field_reads_the_zero_stands():
    # nothing the zero would outrank: CoStar's FY2019 10-K tags LongTermDebt 0 beside $133.7M of
    # OtherLongTermDebtNoncurrent, and the field reads no other figure there
    year = XBRLParser().extract_annual_financials(_tsla(later=False))["2013"]
    assert _read(year, "long_term_debt") == (0.0, "LongTermDebtNoncurrent")


def test_a_vintage_weighs_its_own_filing_alone():
    # the FY2013 10-K's vintage knows nothing of the FY2014 10-K's figure: its zero stands there
    parser = XBRLParser()
    vintage = parser.extract_annual_vintages(_tsla())["2013"]
    assert _read(vintage["2014-02-26"], "long_term_debt") == (0.0, "LongTermDebtNoncurrent")
    assert _read(parser.extract_annual_financials(_tsla())["2013"], "long_term_debt")[0] == 586.119e6


def test_a_figure_only_a_10q_tags_doesnt_reach_the_annual_record():
    facts = _tsla(later=False)
    facts["facts"]["us-gaap"]["ConvertibleLongTermNotesPayable"] = {"units": {"USD": [
        usd(586.119e6, None, "2013-12-31", fy=2014, fp="Q1", form="10-Q", filed="2014-05-09")]}}
    year = XBRLParser().extract_annual_financials(facts)["2013"]
    assert _read(year, "long_term_debt") == (0.0, "LongTermDebtNoncurrent")


def test_a_figure_the_field_reads_that_is_its_filings_current_debt_doesnt_stand():
    # NTAP's FY2012: LongTermDebt $1.2023B is its current converts; its $3.5M of other debt is unread
    facts = _filings(("10-K", "2013-06-17", "2012-04-27", {
        **_BS, "LongTermDebtNoncurrent": 0.0, "LongTermDebt": 1.2023e9, "LongTermDebtCurrent": 1.2023e9,
        "OtherLongTermDebtNoncurrent": 3.5e6}))
    year = XBRLParser().extract_annual_financials(facts)["2012"]
    assert _read(year, "long_term_debt") == (0.0, "LongTermDebtNoncurrent")


def test_a_zero_beside_a_figure_that_is_the_current_debt_stands():
    # all the debt is current: the converts' total is the current debt (AXON's, WDC's shape)
    year = XBRLParser().extract_annual_financials(_tsla(current=586.119e6))["2013"]
    assert _read(year, "long_term_debt") == (0.0, "LongTermDebtNoncurrent")


def test_a_zero_beside_a_figure_that_is_the_current_debt_within_rounding_stands():
    year = XBRLParser().extract_annual_financials(_tsla(current=586.119e6 * 1.004))["2013"]
    assert _read(year, "long_term_debt") == (0.0, "LongTermDebtNoncurrent")


def test_a_zero_beside_a_figure_the_current_lines_make_up_together_stands():
    facts = _filings(("10-K", "2014-02-26", "2013-12-31", {
        **_BS, "LongTermDebtNoncurrent": 0.0, "LongTermDebt": 1.0e9, "ShortTermBorrowings": 0.4e9,
        "LongTermDebtCurrent": 0.6e9}))
    year = XBRLParser().extract_annual_financials(facts)["2013"]
    assert _read(year, "long_term_debt") == (0.0, "LongTermDebtNoncurrent")


def test_a_lease_line_says_nothing_of_the_debt():
    # NVDA's FY2017 10-K: LongTermDebt 0 at 2016-01-31 beside $10M of capital leases; its debt was current
    facts = _tsla(beside="CapitalLeaseObligationsNoncurrent")
    year = XBRLParser().extract_annual_financials(facts)["2013"]
    assert _read(year, "long_term_debt") == (0.0, "LongTermDebtNoncurrent")


def test_a_figure_about_the_debt_is_no_line():
    # its face value or fair value isn't a balance sheet's line
    for tag in ("DebtInstrumentFaceAmount", "LongTermDebtFairValue", "DebtInstrumentCarryingAmount"):
        year = XBRLParser().extract_annual_financials(_tsla(beside=tag))["2013"]
        assert _read(year, "long_term_debt") == (0.0, "LongTermDebtNoncurrent"), tag


def test_a_total_with_current_debt_says_nothing_of_the_noncurrent_debt():
    year = XBRLParser().extract_annual_financials(
        _tsla(beside="DebtLongtermAndShorttermCombinedAmount"))["2013"]
    assert _read(year, "long_term_debt") == (0.0, "LongTermDebtNoncurrent")


def test_a_zero_in_another_filing_stands():
    # TMUS: the later filings' zero is the merged entity's; PCG: the later filings restate the date. The rule judges
    # each filing on its own figures.
    facts = _filings(
        ("10-K", "2013-03-01", "2012-12-31", {**_BS, "LongTermDebtAndCapitalLeaseObligations": 4.724e9}),
        ("10-K", "2014-02-25", "2012-12-31", {**_BS, "LongTermDebtNoncurrent": 0.0, "DebtCurrent": 0.0}))
    year = XBRLParser().extract_annual_financials(facts)["2012"]
    assert _read(year, "long_term_debt") == (0.0, "LongTermDebtNoncurrent")


# ---------------- BIIB FY2014: a zero under a noncurrent tag beside the filing's LongTermDebt ----------------

def _biib():
    # BIIB's FY2015 10-K tags 2014-12-31's capital leases, none, as LongTermDebtAndCapitalLeaseObligations (0) beside
    # its notes as LongTermDebt $580.3M and DebtCurrent $3.1M; BUG-141 set the total aside beside the zero, so the
    # year read 0. Its FY2014 10-K tags LongTermDebt $582.061M beside LongTermNotesPayable $562.7M and $3.136M.
    return _filings(
        ("10-K", "2015-02-04", "2014-12-31", {**_BS, "LongTermDebt": 582.061e6, "LongTermNotesPayable": 562.7e6,
                                              "DebtCurrent": 3.136e6}),
        ("10-K", "2016-02-03", "2014-12-31", {**_BS, "LongTermDebt": 580.3e6, "DebtCurrent": 3.1e6,
                                              "LongTermDebtAndCapitalLeaseObligations": 0.0,
                                              "LongTermDebtAndCapitalLeaseObligationsCurrent": 0.0}))


def test_a_zero_table_line_no_longer_sets_the_filings_total_aside():
    year = XBRLParser().extract_annual_financials(_biib())["2014"]
    assert _read(year, "long_term_debt") == (580.3e6, "LongTermDebt")
    assert _read(year, "short_term_debt") == (3.1e6, "DebtCurrent")


def test_the_year_end_quarter_reads_the_same():
    parser = XBRLParser()
    quarter = parser.extract_quarterly_financials(_biib())["2014-12-31"]
    assert _read(quarter, "long_term_debt") == (580.3e6, "LongTermDebt")


def test_the_filings_own_vintage_reads_its_own_figure():
    vintage = XBRLParser().extract_annual_vintages(_biib())["2014"]
    assert _read(vintage["2016-02-03"], "long_term_debt") == (580.3e6, "LongTermDebt")


# ---------------- TWLO 2018-12-31: a 10-Q's zero over the 10-K's converts ----------------

def _twlo(beside=True):
    # TWLO's FY2018 10-K tags its $434.5M of converts as ConvertibleLongTermNotesPayable; its 2019 10-Qs' comparative
    # column LongTermNotesPayable 0 and NotesPayableCurrent 0 beside the converts as ConvertibleDebtNoncurrent.
    ten_q = {**_BS, "LongTermNotesPayable": 0.0, "NotesPayableCurrent": 0.0}
    if beside:
        ten_q["ConvertibleDebtNoncurrent"] = 434.496e6
    return _filings(
        ("10-K", "2019-03-01", "2018-12-31", {**_BS, "ConvertibleLongTermNotesPayable": 434.496e6}),
        ("10-Q", "2019-05-09", "2018-12-31", ten_q),
        ("10-Q", "2019-05-09", "2019-03-31", {**_BS, "ConvertibleLongTermNotesPayable": 441.0e6}))


def test_a_10qs_zero_beside_its_converts_doesnt_stand_over_the_10ks_figure():
    quarter = XBRLParser().extract_quarterly_financials(_twlo())["2018-12-31"]
    assert _read(quarter, "long_term_debt") == (434.496e6, "ConvertibleLongTermNotesPayable")


def test_a_10qs_zero_with_nothing_beside_it_stands():
    quarter = XBRLParser().extract_quarterly_financials(_twlo(beside=False))["2018-12-31"]
    assert _read(quarter, "long_term_debt") == (0.0, "LongTermNotesPayable")


def test_a_zero_and_a_figure_on_other_dates_are_apart():
    # the converts on another date of the same filing say nothing of the zero's date
    facts = _filings(
        ("10-Q", "2019-05-09", "2018-12-31", {**_BS, "LongTermNotesPayable": 0.0}),
        ("10-Q", "2019-05-09", "2019-03-31", {**_BS, "ConvertibleDebtNoncurrent": 441.0e6}))
    quarter = XBRLParser().extract_quarterly_financials(facts)["2018-12-31"]
    assert _read(quarter, "long_term_debt") == (0.0, "LongTermNotesPayable")


# ---------------- a zero beside a total that holds the maturities, its noncurrent line unread (BUG-457) ---------------

def test_a_zero_beside_a_total_holding_the_maturities_leaves_the_total_beside_them():
    # constructed (no cached filer tags it): a 10-K tags LongTermDebtNoncurrent 0 beside its $500M of converts as
    # ConvertibleDebtNoncurrent (a concept long-term debt doesn't read), a LongTermDebt total of $600M and $100M of
    # LongTermDebtCurrent within it. The zero gives way (BUG-452), and BUG-141 sets a total aside only beside a
    # noncurrent figure the field reads, so the total is read beside the maturities, which count twice: the known
    # limit the README documents. A change that reads the converts instead updates it.
    facts = _filings(("10-K", "2014-02-26", "2013-12-31", {
        **_BS, "LongTermDebtNoncurrent": 0.0, "ConvertibleDebtNoncurrent": 500.0e6, "LongTermDebt": 600.0e6,
        "LongTermDebtCurrent": 100.0e6}))
    year = XBRLParser().extract_annual_financials(facts)["2013"]
    assert _read(year, "long_term_debt") == (600.0e6, "LongTermDebt")
    assert _read(year, "short_term_debt") == (100.0e6, "LongTermDebtCurrent")
