"""Debt and lease obligations that leave some of the debt out (BUG-411, a residual of BUG-331): MetLife's FY2014 10-K
tags DebtAndCapitalLeaseObligations $17.373B at 2013-12-31 (its debt without the $1.455B of its consolidated
securitization entities, with $175M of short-term debt) beside the balance sheet's long-term debt with its current
maturities, $18.653B. Read less its short-term debt ($17.198B), the obligations outranked the long-term debt. Where a
filing tags both and the long-term debt, as read, is the larger, it is read."""

import pytest

from src.parsers.annual_snapshots import build_snapshots
from src.parsers.calculated_metrics import CalculatedMetrics
from src.parsers.xbrl_parser import XBRLParser
from tests.conftest import usd

_WITH = "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities"
_OWN = "DebtAndCapitalLeaseObligations"
_K10 = dict(fy=2013, fp="FY", form="10-K", filed="2014-02-27")
_LATER = dict(fy=2014, fp="FY", form="10-K", filed="2015-02-27")
_Q10 = dict(fy=2014, fp="Q1", form="10-Q", filed="2014-05-07")
_END = "2013-12-31"


def _facts(end=_END, filing=_K10, **tagged):
    """A balance sheet on *end* (its total tagged beside) holding the given tags (tag=value)."""
    us_gaap = {tag: {"units": {"USD": [usd(val, None, end, **filing)]}} for tag, val in tagged.items()}
    for tag in ("LiabilitiesAndStockholdersEquity", "Assets"):
        us_gaap[tag] = {"units": {"USD": [usd(900.0e9, None, end, **filing)]}}
    return {"facts": {"us-gaap": us_gaap}}


def _add(facts, filing, end=_END, **tagged):
    for tag, val in dict(tagged, LiabilitiesAndStockholdersEquity=900.0e9, Assets=900.0e9).items():
        facts["facts"]["us-gaap"].setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(
            usd(val, None, end, **filing))
    return facts


def _ltd(period):
    return period.get("long_term_debt"), period.get("_source_tags", {}).get("long_term_debt")


def _year(facts, fy="2013"):
    return XBRLParser().extract_annual_financials(facts)[fy]


def _met(filing=_K10, **more):
    # MetLife at 2013-12-31 as its FY2014 10-K tags it
    return _facts(filing=filing, **{_OWN: 17.373e9, _WITH: 18.653e9, "ShortTermBorrowings": 0.175e9,
                                    "CommercialPaper": 0.175e9}, **more)


def test_mets_long_term_debt_beside_its_narrower_obligations_is_read():
    year = _year(_met())
    assert _ltd(year) == (18.653e9, _WITH)
    assert year.get("short_term_debt") == 0.175e9
    assert CalculatedMetrics().calculate_all(year)["total_debt"] == pytest.approx(18.828e9)


def test_a_few_millions_short_are_enough():
    # MET's FY2016 10-K: $16.709B less $242M of short-term debt, $16.467B, beside $16.502B
    year = _year(_facts(**{_OWN: 16.709e9, _WITH: 16.502e9, "ShortTermBorrowings": 0.242e9}))
    assert _ltd(year) == (16.502e9, _WITH)


def test_equal_to_the_long_term_debt_the_obligations_stay():
    # MET's FY2021: $14.274B less $341M is $13.933B, the long-term debt's own figure
    year = _year(_facts(**{_OWN: 14.274e9, _WITH: 13.933e9, "ShortTermBorrowings": 0.341e9}))
    assert _ltd(year) == (13.933e9, _OWN)


def test_larger_than_the_long_term_debt_the_obligations_stay():
    assert _ltd(_year(_facts(**{_OWN: 5.083e9, _WITH: 4.9e9}))) == (5.083e9, _OWN)


def test_beside_a_long_term_debt_set_aside_the_obligations_stay():
    # the long-term debt beside a DebtCurrent with no maturities tagged is set aside (Q20, Q23): nothing to weigh
    year = _year(_facts(**{_OWN: 5.0e9, _WITH: 4.9e9, "DebtCurrent": 0.5e9}))
    assert _ltd(year) == (4.5e9, _OWN)


def test_the_long_term_debt_is_weighed_less_its_maturities():
    # $5.0B less $0.3B of borrowings and $0.2B of maturities is $4.5B; $4.8B less the $0.2B is $4.6B, the larger
    year = _year(_facts(**{_OWN: 5.0e9, _WITH: 4.8e9, "DebtCurrent": 0.5e9, "LongTermDebtCurrent": 0.2e9}))
    assert _ltd(year) == (4.6e9, _WITH)


def test_beside_another_filings_long_term_debt_only_they_are_read():
    facts = _add(_facts(**{_OWN: 17.373e9, "ShortTermBorrowings": 0.175e9}), _LATER, **{_WITH: 18.0e9})
    assert _ltd(_year(facts)) == (17.198e9, _OWN)


def test_the_earlier_reports_same_figure_goes_with_them():
    # MET's FY2013 10-K tags the $17.373B alone; its FY2014 10-K tags it again beside the $18.653B
    facts = _facts(**{_OWN: 17.373e9, "ShortTermBorrowings": 0.175e9})
    _add(facts, _LATER, **{_OWN: 17.373e9, _WITH: 18.653e9, "ShortTermBorrowings": 0.175e9})
    assert _ltd(_year(facts)) == (18.653e9, _WITH)
    views = XBRLParser().extract_annual_vintages(facts)["2013"]
    assert _ltd(views["2014-02-27"]) == (17.198e9, _OWN)
    assert _ltd(views["2015-02-27"]) == (18.653e9, _WITH)


def test_the_as_of_record_reads_the_long_term_debt_from_the_later_reports_day():
    facts = _facts(**{_OWN: 17.373e9, "ShortTermBorrowings": 0.175e9})
    _add(facts, _LATER, **{_OWN: 17.373e9, _WITH: 18.653e9, "ShortTermBorrowings": 0.175e9})
    rows = [row for row in build_snapshots(XBRLParser(), facts, ticker="X", years_back=None).rows
            if row["fiscal_year"] == 2013]
    assert [(row["known_from"], row.get("long_term_debt")) for row in rows] == [
        ("2014-02-27", 17.198e9), ("2015-02-27", 18.653e9)]


def test_a_quarter_reads_the_long_term_debt():
    facts = _met()
    _add(facts, _Q10, end="2014-03-31", **{_OWN: 17.0e9, _WITH: 18.2e9, "ShortTermBorrowings": 0.1e9})
    quarter = XBRLParser().extract_quarterly_financials(facts)["2014-03-31"]
    assert _ltd(quarter) == (18.2e9, _WITH)


def test_an_earlier_reports_other_figure_stays():
    # as BUG-319's parts: only the figure the later report shows narrower goes; another is that report's own
    facts = _facts(**{_OWN: 17.0e9, "ShortTermBorrowings": 0.175e9})
    _add(facts, _LATER, **{_OWN: 17.373e9, _WITH: 18.653e9, "ShortTermBorrowings": 0.175e9})
    assert _ltd(_year(facts)) == (16.825e9, _OWN)
