"""Notes payable beside the debt and lease obligations (BUG-409, a residual of BUG-331): HST's FY2014-15 10-Ks tag
NotesPayable on their senior notes ($2.647B, $2.472B, $2.376B for FY2013-15) beside the balance sheet's debt with the
credit facility and the mortgages, DebtAndCapitalLeaseObligations ($4.759B, $3.957B, $4.017B). Over half of it, the
notes weren't a part (BUG-319's rule), and long-term debt read them ahead of it. Notes 95% or less of the obligations
beside them are a part; above that they are the same debt with a lease line (AFL's)."""

import pytest

from src.parsers.annual_snapshots import build_snapshots
from src.parsers.calculated_metrics import CalculatedMetrics
from src.parsers.xbrl_parser import XBRLParser
from tests.conftest import usd

_K10 = dict(fy=2015, fp="FY", form="10-K", filed="2016-02-22")
_LATER = dict(fy=2016, fp="FY", form="10-K", filed="2017-02-24")
_Q10 = dict(fy=2016, fp="Q1", form="10-Q", filed="2016-04-28")
_END = "2015-12-31"


def _facts(end=_END, filing=_K10, **tagged):
    """A balance sheet on *end* (its total tagged beside) holding the given tags (tag=value)."""
    us_gaap = {tag: {"units": {"USD": [usd(val, None, end, **filing)]}} for tag, val in tagged.items()}
    for tag in ("LiabilitiesAndStockholdersEquity", "Assets"):
        us_gaap[tag] = {"units": {"USD": [usd(12.0e9, None, end, **filing)]}}
    return {"facts": {"us-gaap": us_gaap}}


def _add(facts, filing, end=_END, **tagged):
    for tag, val in dict(tagged, LiabilitiesAndStockholdersEquity=12.0e9, Assets=12.0e9).items():
        facts["facts"]["us-gaap"].setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(
            usd(val, None, end, **filing))
    return facts


def _ltd(period):
    return period.get("long_term_debt"), period.get("_source_tags", {}).get("long_term_debt")


def _year(facts, fy="2015"):
    return XBRLParser().extract_annual_financials(facts)[fy]


def _hst_fy2015(**more):
    # HST's FY2015 10-K at 2015-12-31: the facility's LongTermDebt, the senior notes, the balance sheet's debt
    return _facts(LongTermDebt=1.120e9, NotesPayable=2.376e9, DebtAndCapitalLeaseObligations=4.017e9,
                  SeniorNotes=2.376e9, SecuredDebt=0.350e9, **more)


def test_hsts_senior_notes_beside_its_debt_are_a_part_of_it():
    year = _year(_hst_fy2015())
    assert _ltd(year) == (4.017e9, "DebtAndCapitalLeaseObligations")
    assert CalculatedMetrics().calculate_all(year)["total_debt"] == pytest.approx(4.017e9)


def test_notes_of_95_percent_of_it_are_the_same_debt():
    # AFL's FY2024: notes payable $7.402B on its $7.498B line of notes payable and lease obligations (98.7%)
    assert _ltd(_year(_facts(NotesPayable=7.402e9, DebtAndCapitalLeaseObligations=7.498e9))) == (
        7.402e9, "NotesPayable")
    assert _ltd(_year(_facts(NotesPayable=0.95e9, DebtAndCapitalLeaseObligations=1.0e9))) == (0.95e9, "NotesPayable")


def test_notes_just_under_95_percent_of_it_are_a_part():
    assert _ltd(_year(_facts(NotesPayable=0.9499e9, DebtAndCapitalLeaseObligations=1.0e9))) == (
        1.0e9, "DebtAndCapitalLeaseObligations")


def test_a_long_term_debt_total_over_half_of_it_is_still_read():
    # the 95% is notes payable's alone: a LongTermDebt at half or more stays BUG-319's (RF's FY2024 $5.993B, $6.493B)
    assert _ltd(_year(_facts(LongTermDebt=2.5415e9, DebtAndCapitalLeaseObligations=5.083e9))) == (
        2.5415e9, "LongTermDebt")


def test_notes_beside_it_in_another_filing_only_are_read():
    # the obligations a later report tags on the date say nothing of this filing's notes (a different figure)
    facts = _add(_facts(NotesPayable=2.376e9), _LATER, DebtAndCapitalLeaseObligations=3.867e9)
    assert _ltd(_year(facts)) == (2.376e9, "NotesPayable")


def test_the_later_filings_same_notes_go_with_them():
    # HST's 10-Q of 2016-04-28 tags the year end's $2.376B of notes beside $3.867B of obligations
    facts = _add(_hst_fy2015(), _Q10, NotesPayable=2.376e9, DebtAndCapitalLeaseObligations=3.867e9)
    quarter = XBRLParser().extract_quarterly_financials(facts)[_END]
    assert _ltd(quarter)[1] == "DebtAndCapitalLeaseObligations"


def test_the_filings_vintage_reads_its_obligations():
    views = XBRLParser().extract_annual_vintages(_hst_fy2015())["2015"]
    assert _ltd(views["2016-02-22"]) == (4.017e9, "DebtAndCapitalLeaseObligations")


def test_a_quarter_reads_its_obligations_beside_its_notes():
    # HST's 10-Q at 2015-09-30: notes $2.499B beside $4.278B
    facts = _hst_fy2015()
    _add(facts, _Q10, end="2016-03-31", NotesPayable=2.377e9, DebtAndCapitalLeaseObligations=3.961e9)
    quarter = XBRLParser().extract_quarterly_financials(facts)["2016-03-31"]
    assert _ltd(quarter) == (3.961e9, "DebtAndCapitalLeaseObligations")


def test_the_as_of_record_reads_the_obligations_from_its_filing_day():
    rows = [row for row in build_snapshots(XBRLParser(), _hst_fy2015(), ticker="X", years_back=None).rows
            if row["fiscal_year"] == 2015]
    assert [(row["known_from"], row.get("long_term_debt")) for row in rows] == [("2016-02-22", 4.017e9)]
