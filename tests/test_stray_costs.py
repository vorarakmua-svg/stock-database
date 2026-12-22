"""A cost-of-revenue figure under a tenth of the year to date its 10-Qs gave is no cost of the year where its filing
tags another that isn't below it (BUG-405): SBAC's 10-Ks of 2012-13 tag `CostOfRevenue` of $0.187-0.192M for FY2009-12
beside their cost of revenues of $180.5-279.5M, and its gross margin read about 100%."""

import pytest

from src.parsers.annual_snapshots import build_snapshots
from src.parsers.xbrl_parser import XBRLParser, _stray_costs
from tests.conftest import usd

_YEAR = ("2011-01-01", "2011-12-31")


def _facts(*facts):
    """Companyfacts of (tag, value, (start, end), form, filed); each filing's accession is its filing day."""
    us_gaap = {}
    for tag, value, (start, end), form, filed in facts:
        fp = "FY" if form == "10-K" else "Q3"
        entry = usd(value, start, end, fy=int(filed[:4]), fp=fp, form=form, filed=filed)
        us_gaap.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(entry)
    return {"facts": {"us-gaap": us_gaap}}


# SBAC: its 10-Q of 2011-11-04 gives nine months' cost of revenues of 152.658M; its 10-K of 2012-02-27 FY2011's
# 202.922M beside `CostOfRevenue` of 0.187M, and revenue of 698.170M.
_NINE_MONTHS = ("CostOfGoodsAndServicesSold", 152.658e6, ("2011-01-01", "2011-09-30"), "10-Q", "2011-11-04")
_TEN_K = (("Revenues", 698.170e6, _YEAR, "10-K", "2012-02-27"),
          ("CostOfRevenue", 0.187e6, _YEAR, "10-K", "2012-02-27"),
          ("CostOfGoodsAndServicesSold", 202.922e6, _YEAR, "10-K", "2012-02-27"))


def _cost(*facts):
    return XBRLParser().extract_annual_financials(_facts(*facts))["2011"]["cost_of_revenue"]


def test_a_stray_under_its_years_nine_months_isnt_read_beside_the_cost():
    facts = _facts(_NINE_MONTHS, *_TEN_K)
    year = XBRLParser().extract_annual_financials(facts)["2011"]
    assert (year["cost_of_revenue"], year["_source_tags"]["cost_of_revenue"]) == (
        202.922e6, "CostOfGoodsAndServicesSold")
    # The 10-K's own view, and the as-of record from its filing day, read it alike.
    assert XBRLParser().extract_annual_vintages(facts)["2011"]["2012-02-27"]["cost_of_revenue"] == 202.922e6
    rows = {(r["fiscal_year"], r["known_from"]): r for r in build_snapshots(XBRLParser(), facts, ticker="SBAC",
                                                                             years_back=None).rows}
    assert rows[(2011, "2012-02-27")]["cost_of_revenue"] == 202.922e6


def test_the_fourth_quarter_is_the_years_cost_less_the_nine_months():
    ladder = [("CostOfGoodsAndServicesSold", value, ("2011-01-01", end), "10-Q", filed) for value, end, filed in (
        (50.704e6, "2011-03-31", "2011-05-06"), (100.811e6, "2011-06-30", "2011-08-05"))]
    quarter = XBRLParser().extract_quarterly_financials(_facts(*ladder, _NINE_MONTHS, *_TEN_K))["2011-12-31"]
    assert quarter["cost_of_revenue"] == pytest.approx(50.264e6)  # not 0.187M less 152.658M


def test_a_year_whose_cost_is_read_with_its_revenue_reads_it_not_either():
    # A later report gives the year's cost alone (no revenue): the cost is read from the filing of the year's revenue,
    # by tag rank, and the stray isn't one of its figures.
    later = ("CostOfGoodsAndServicesSold", 205.0e6, _YEAR, "10-K", "2013-02-27")
    year = XBRLParser().extract_annual_financials(_facts(_NINE_MONTHS, *_TEN_K, later))["2011"]
    assert (year["cost_of_revenue"], year["_source_filings"]["cost_of_revenue"]["filed"]) == (202.922e6, "2012-02-27")


def test_an_earlier_filings_figure_for_the_whole_year_is_no_part_of_it():
    # An earlier report's 250M for the year (under a later-ranked tag) is the year, not a part: the nine months decide.
    earlier = ("CostOfGoodsSold", 250.0e6, _YEAR, "10-K", "2012-01-30")
    assert _cost(_NINE_MONTHS, earlier, *_TEN_K) == 202.922e6


def test_a_stray_at_a_hundredth_of_the_nine_months_isnt_read_either():
    # CBRE's 10-K of 2017: `CostOfRevenue` of 40.439M for FY2015 beside cost of services of 7,082.932M; its 10-Q's
    # nine months 4,552.411M.
    cbre = (("CostOfServices", 4552.411e6, ("2015-01-01", "2015-09-30"), "10-Q", "2015-11-09"),
            ("CostOfRevenue", 40.439e6, ("2015-01-01", "2015-12-31"), "10-K", "2017-03-01"),
            ("CostOfServices", 7082.932e6, ("2015-01-01", "2015-12-31"), "10-K", "2017-03-01"))
    assert XBRLParser().extract_annual_financials(_facts(*cbre))["2015"]["cost_of_revenue"] == 7082.932e6


def test_a_cost_within_rounding_of_the_nine_months_isnt_below_them():
    # The cost 0.4% under the nine months' (as rounded) still stands beside the stray.
    ten_k = _TEN_K[:2] + (("CostOfGoodsAndServicesSold", 152.05e6, _YEAR, "10-K", "2012-02-27"),)
    assert _cost(_NINE_MONTHS, *ten_k) == 152.05e6


@pytest.mark.parametrize("part", [30.0e6, 15.3e6])
def test_a_part_of_a_cost_filed_in_parts_is_left_to_the_tag_order(part):
    # WM's 10-K of 2014 tags FY2011's cost of goods sold (1.287B) beside its cost of services (7.254B), parts of its
    # whole cost, its 10-Qs' nine months 6.396B: 0.20 of them. A tenth of them or more is a part, not a stray.
    ten_k = (_TEN_K[0], ("CostOfRevenue", part, _YEAR, "10-K", "2012-02-27"), _TEN_K[2])
    assert _cost(_NINE_MONTHS, *ten_k) == part


@pytest.mark.parametrize("facts", [
    _TEN_K,                                                                                   # no 10-Q
    (_NINE_MONTHS[:4] + ("2012-11-08",),) + _TEN_K,                                           # a 10-Q filed after it
    (_NINE_MONTHS[:2] + (("2010-12-31", "2011-09-30"),) + _NINE_MONTHS[3:],) + _TEN_K,       # another start
    (_NINE_MONTHS, ("CostOfRevenue", 100.0e6, ("2011-01-01", "2011-09-30"), "10-Q", "2011-11-04")) + _TEN_K,
    (_NINE_MONTHS,) + _TEN_K[:2],                                                             # one cost figure alone
    (_NINE_MONTHS, _TEN_K[0], _TEN_K[1], ("CostOfGoodsAndServicesSold", 100.0e6, _YEAR, "10-K", "2012-02-27")),
])
def test_without_a_year_to_date_it_is_under_beside_one_that_isnt_the_tag_order_reads(facts):
    # The 10-Q's two disagreeing figures show no nine months; a 10-K's two both below them, none it holds.
    assert _cost(*facts) == 0.187e6


# CBRE: its 10-Qs of 2016 give its first quarter's cost of services, 2,013.613M, and six months' 4,267.846M; its 10-Qs
# of 2017 give them again beside `CostOfRevenue` of 12.403M and 39.579M (BUG-408).
_Q1, _H1 = ("2016-01-01", "2016-03-31"), ("2016-01-01", "2016-06-30")
_CBRE = (("CostOfServices", 2013.613e6, _Q1, "10-Q", "2016-05-10"),
         ("CostOfServices", 4267.846e6, _H1, "10-Q", "2016-08-09"),
         ("CostOfRevenue", 12.403e6, _Q1, "10-Q", "2017-05-10"),
         ("CostOfServices", 2013.613e6, _Q1, "10-Q", "2017-05-10"),
         ("CostOfRevenue", 39.579e6, _H1, "10-Q", "2017-08-09"),
         ("CostOfServices", 4267.846e6, _H1, "10-Q", "2017-08-09"))


def test_a_stray_under_the_cost_an_earlier_filing_gave_its_period_isnt_read():
    quarters = XBRLParser().extract_quarterly_financials(_facts(*_CBRE))
    assert quarters["2016-03-31"]["cost_of_revenue"] == 2013.613e6           # not 12.403M
    assert quarters["2016-06-30"]["cost_of_revenue"] == pytest.approx(2254.233e6)  # not 4,267.846M less 12.403M


def test_a_years_stray_under_an_earlier_reports_cost_of_it_isnt_read():
    # A 10-K gives the year's 202.922M alone; a later one again beside the stray, with no 10-Q to compare.
    earlier = ("CostOfGoodsAndServicesSold", 202.922e6, _YEAR, "10-K", "2012-01-30")
    assert _cost(earlier, *_TEN_K) == 202.922e6


@pytest.mark.parametrize("facts", [
    (("CostOfGoodsAndServicesSold", 202.922e6, _YEAR, "10-K", "2012-03-30"),) + _TEN_K,     # a report filed after it
    (("CostOfGoodsAndServicesSold", 250.0e6, _YEAR, "10-K", "2012-01-30"),) + _TEN_K,       # its other figure below
    (("CostOfGoodsAndServicesSold", 202.922e6, _YEAR, "10-K", "2012-01-30"),                # two figures: no cost
     ("CostOfRevenue", 3.0e6, _YEAR, "10-K", "2012-01-30")) + _TEN_K,
])
def test_without_an_earlier_cost_of_its_period_it_is_under_the_tag_order_reads(facts):
    assert _cost(*facts) == 0.187e6


def test_a_filings_own_figure_is_no_other_report_of_its_period():
    # BALL's 10-Q of 2011 tags its first quarter of 2010's cost of goods sold below zero (-1,318.2M), alone: it is no
    # stray under a tenth of itself.
    ball = _facts(("CostOfGoodsSold", -1318.2e6, ("2010-01-01", "2010-03-28"), "10-Q", "2011-05-10"))
    assert _stray_costs(ball["facts"]["us-gaap"]) == frozenset()
