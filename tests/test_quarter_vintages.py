"""A fourth quarter's year and nine months differenced on one vintage (BUG-430): a year's figure restated in a later
10-K, less the nine months as first filed, made a fourth quarter on two bases (HPQ's FY2014 revenue, restated after
its separation, less the nine months as filed before it: -$26.4B). The first three quarters difference their rungs as
last filed."""

import pytest

from src.parsers.xbrl_parser import XBRLParser
from tests.conftest import usd


def _facts(*filings, tag="Revenues"):
    """Companyfacts of (filed, form, (start, end), value) for one tag (or {tag: value}); accession: filing day."""
    us_gaap = {}
    for filed, form, (start, end), value in filings:
        for name, val in (value if isinstance(value, dict) else {tag: value}).items():
            entry = usd(val, start, end, fy=int(filed[:4]), fp="FY" if form == "10-K" else "Q3", form=form,
                        filed=filed)
            us_gaap.setdefault(name, {"units": {"USD": []}})["units"]["USD"].append(entry)
    return {"facts": {"us-gaap": us_gaap}}


def _quarters(*filings, tag="Revenues"):
    return XBRLParser().extract_quarterly_financials(_facts(*filings, tag=tag))


# HPQ's FY2014 (2013-11-01..2014-10-31), revenue in $M: its 10-Qs and the next year's repeat the year to date; its
# 10-Ks of 2014 and 2015 give the year as 111,454; its 10-K of 2016, after the separation, 56,651.
_Q1, _H1, _9M, _FY = (("2013-11-01", e) for e in ("2014-01-31", "2014-04-30", "2014-07-31", "2014-10-31"))
_HPQ = [("2014-03-11", "10-Q", _Q1, 28154.0e6), ("2014-06-09", "10-Q", _H1, 55463.0e6),
        ("2014-09-09", "10-Q", _9M, 83048.0e6), ("2014-12-18", "10-K", _FY, 111454.0e6),
        ("2015-03-11", "10-Q", _Q1, 28154.0e6), ("2015-06-08", "10-Q", _H1, 55463.0e6),
        ("2015-09-08", "10-Q", _9M, 83048.0e6), ("2015-12-16", "10-K", _FY, 111454.0e6)]


def test_a_year_restated_after_the_nine_months_last_filed_is_read_as_then():
    quarters = _quarters(*_HPQ, ("2016-12-15", "10-K", _FY, 56651.0e6))
    assert quarters["2014-10-31"]["revenue"] == pytest.approx(28406.0e6)  # not 56,651 less 83,048: -26,397
    assert quarters["2014-10-31"]["_source_tags"]["revenue"] == "derived:ytd_diff"
    assert [quarters[e]["revenue"] for e in ("2014-01-31", "2014-04-30", "2014-07-31")] == \
        [28154.0e6, 27309.0e6, 27585.0e6]


def test_the_annual_record_keeps_the_restated_year():
    annual = XBRLParser().extract_annual_financials(_facts(*_HPQ, ("2016-12-15", "10-K", _FY, 56651.0e6)))
    assert annual["2014"]["revenue"] == 56651.0e6


def test_a_year_never_restated_is_read_as_before():
    assert _quarters(*_HPQ)["2014-10-31"]["revenue"] == pytest.approx(28406.0e6)
    # a 10-K of the year alone, after the 10-Q
    assert _quarters(*_HPQ[:4])["2014-10-31"]["revenue"] == pytest.approx(28406.0e6)


# GE's 2014 revenue in $M: the 10-Q of 2015-11-02 recasts the nine months for GE Capital (106,585 -> 94,595), its 10-K
# of 2016-02-26 the year (148,589 -> 117,184).
_GE9, _GEY = ("2014-01-01", "2014-09-30"), ("2014-01-01", "2014-12-31")
_GE = [("2014-11-04", "10-Q", _GE9, 106585.0e6), ("2015-02-27", "10-K", _GEY, 148589.0e6),
       ("2015-11-02", "10-Q", _GE9, 94595.0e6), ("2016-02-26", "10-K", _GEY, 117184.0e6)]


@pytest.mark.parametrize("latest", [117184.0e6, 120000.0e6])
def test_nine_months_recast_read_with_the_year_first_filed_after_them(latest):
    # the recast nine months go with the first year after them, 117,184 (the year of 2015-02-27 is before the recast);
    # a later 10-K restating the year again is another vintage
    quarters = _quarters(*_GE, ("2017-02-24", "10-K", _GEY, latest))
    assert quarters["2014-12-31"]["revenue"] == pytest.approx(22589.0e6)


# INTU's FY2011 (2010-08-01..2011-07-31) cost of revenue in $M: nine months of 494 in its 10-Qs of 2011 and 2012; the
# year 654 in its 10-K of 2011, 638 in that of 2012 (filed after the 10-Q of 2012) and 481 in that of 2013.
_I9, _IY = ("2010-08-01", "2011-04-30"), ("2010-08-01", "2011-07-31")
_INTU = [("2011-06-01", "10-Q", _I9, 494.0e6), ("2011-09-14", "10-K", _IY, 654.0e6),
         ("2012-05-25", "10-Q", _I9, 494.0e6), ("2012-09-13", "10-K", _IY, 638.0e6),
         ("2013-09-13", "10-K", _IY, 481.0e6)]


def test_nine_months_not_recast_read_with_the_year_last_filed_before_them():
    # the nine months filed again on 2012-05-25 as before: the year as then, 654, not 638 (restated after them)
    quarters = _quarters(*_INTU, tag="CostOfRevenue")
    assert quarters["2011-07-31"]["cost_of_revenue"] == pytest.approx(160.0e6)  # not 481 less 494: -13


def test_a_rung_read_as_then_is_the_ladders_own_choice_of_tag():
    # CBRE's 2016 cost of revenue in $M: its 10-Ks of 2017 and 2018 tag the year's cost of services, 9,123.7; its 10-K
    # of 2019, after ASC 606, the higher-ranked cost of goods and services sold, 13,420.9
    nine, year = ("2016-01-01", "2016-09-30"), ("2016-01-01", "2016-12-31")
    quarters = _quarters(("2016-11-09", "10-Q", nine, {"CostOfServices": 6520.6e6}),
                         ("2017-03-01", "10-K", year, {"CostOfServices": 9123.7e6}),
                         ("2017-11-09", "10-Q", nine, {"CostOfServices": 6520.6e6}),
                         ("2018-03-01", "10-K", year, {"CostOfServices": 9123.7e6}),
                         ("2019-03-01", "10-K", year, {"CostOfGoodsAndServicesSold": 13420.9e6}))
    assert quarters["2016-12-31"]["cost_of_revenue"] == pytest.approx(2603.1e6)  # not 6,900.3


def test_nine_months_restated_after_the_years_last_filing_are_read_as_then():
    # the nine months restated (280) by a filing of 2012-05-01 after the year's last filing (2012-02-01): the fourth
    # quarter differences the year with the nine months as then (300); the third quarter reads them as last filed
    h1, nine, year = (("2010-01-01", e) for e in ("2010-06-30", "2010-09-30", "2010-12-31"))
    quarters = _quarters(("2010-08-01", "10-Q", h1, 190.0e6), ("2010-11-01", "10-Q", nine, 300.0e6),
                         ("2011-02-01", "10-K", year, 400.0e6), ("2011-08-01", "10-Q", h1, 190.0e6),
                         ("2011-11-01", "10-Q", nine, 300.0e6), ("2012-02-01", "10-K", year, 400.0e6),
                         ("2012-05-01", "10-Q", nine, 280.0e6))
    assert quarters["2010-12-31"]["revenue"] == pytest.approx(100.0e6)  # not 120
    assert quarters["2010-09-30"]["revenue"] == pytest.approx(90.0e6)  # 280 less 190, as before


def test_a_quarter_before_the_fourth_differences_its_rungs_as_last_filed():
    # a first quarter restated by a 10-K of 2012 (80) after the half year's last filing (2011-08-01): the second quarter
    # differences the half year with the first quarter as last filed, as before the rule
    q1, h1 = ("2010-01-01", "2010-03-31"), ("2010-01-01", "2010-06-30")
    quarters = _quarters(("2010-05-01", "10-Q", q1, 100.0e6), ("2010-08-01", "10-Q", h1, 210.0e6),
                         ("2011-05-01", "10-Q", q1, 100.0e6), ("2011-08-01", "10-Q", h1, 210.0e6),
                         ("2012-02-01", "10-K", q1, 80.0e6))
    assert quarters["2010-06-30"]["revenue"] == pytest.approx(130.0e6)
    assert quarters["2010-03-31"]["revenue"] == 80.0e6
    # the half year restated (180) in a 10-K/A of 2012-02-01 that also gives the nine months (280)
    q1, h1, nine = (("2010-01-01", e) for e in ("2010-03-31", "2010-06-30", "2010-09-30"))
    quarters = _quarters(("2010-05-01", "10-Q", q1, 100.0e6), ("2010-08-01", "10-Q", h1, 200.0e6),
                         ("2010-11-01", "10-Q", nine, 300.0e6), ("2011-05-01", "10-Q", q1, 100.0e6),
                         ("2012-02-01", "10-K", h1, 180.0e6), ("2012-02-01", "10-K", nine, 280.0e6))
    assert [quarters[e]["revenue"] for e in ("2010-06-30", "2010-09-30")] == \
        [pytest.approx(80.0e6), pytest.approx(100.0e6)]


def test_a_rung_whose_filings_include_the_others_day_reads_that_days_figure():
    # the 10-K of 2015-12-16 gives the year beside the nine months' last filing that day (a 10-K/A's comparative):
    # the year as that day gives it
    quarters = _quarters(*_HPQ[:6], ("2015-12-16", "10-Q", _9M, 83048.0e6), ("2015-12-16", "10-K", _FY, 111000.0e6),
                         ("2016-12-15", "10-K", _FY, 56651.0e6))
    assert quarters["2014-10-31"]["revenue"] == pytest.approx(111000.0e6 - 83048.0e6)


def test_a_later_restatement_of_the_year_leaves_its_fourth_quarter():
    # the fourth quarter as the 10-K of 2015-12-16 left it, whatever the 10-K of 2016 says
    early = _quarters(*_HPQ)
    late = _quarters(*_HPQ, ("2016-12-15", "10-K", _FY, 56651.0e6))
    assert early["2014-10-31"]["revenue"] == late["2014-10-31"]["revenue"]


def test_a_figure_as_then_that_would_take_the_quarter_below_zero_is_a_corrected_error():
    # HAS's FY2016 revenue: its 10-K of 2017 tags $2,194.7M, its 10-K of 2019 $5,019.8M; the nine months $3,390.6M
    nine, year = ("2015-12-28", "2016-09-25"), ("2015-12-28", "2016-12-25")
    filings = [("2016-10-25", "10-Q", nine, 3390.6e6), ("2017-02-22", "10-K", year, 2194.7e6),
               ("2017-10-25", "10-Q", nine, 3390.6e6), ("2019-02-26", "10-K", year, 5019.8e6)]
    assert _quarters(*filings)["2016-12-25"]["revenue"] == pytest.approx(1629.2e6)
    # a cost year tagged negative as then (-$12,000M, later $12,000M; as CAT tagged its half year of 2009) likewise
    nine, year = ("2009-01-01", "2009-09-30"), ("2009-01-01", "2009-12-31")
    costs = [("2009-11-01", "10-Q", nine, 9000.0e6), ("2010-02-20", "10-K", year, -12000.0e6),
             ("2010-11-01", "10-Q", nine, 9000.0e6), ("2011-02-20", "10-K", year, 12000.0e6)]
    assert _quarters(*costs, tag="CostOfRevenue")["2009-12-31"]["cost_of_revenue"] == pytest.approx(3000.0e6)


def test_two_figures_of_one_day_under_one_tag_read_nothing_as_then():
    # PPG's 10-Q of 2018-06-28 tags its first quarter's $3,486M for the year beside its 10-K/A's $14,748M that day
    nine, year = ("2017-01-01", "2017-09-30"), ("2017-01-01", "2017-12-31")
    filings = [("2017-10-20", "10-Q", nine, 11068.0e6), ("2018-02-15", "10-K", year, 14750.0e6),
               ("2018-06-28", "10-Q", nine, 11066.0e6), ("2018-06-28", "10-Q", year, 3486.0e6),
               ("2018-06-28", "10-K", year, 14748.0e6), ("2019-02-21", "10-K", year, 15200.0e6)]
    quarters = _quarters(*filings)
    assert quarters["2017-12-31"]["revenue"] == pytest.approx(15200.0e6 - 11066.0e6)


def test_a_rung_first_filed_after_the_restatement_leaves_its_side_unknown():
    # the nine months first tagged in the next year's 10-Q (750), between the year as first filed (1,000) and as
    # restated (1,200): their side unknown, as filed (as AAPL first tagged its FY2009 half year after the restatement)
    nine, year = ("2009-01-01", "2009-09-30"), ("2009-01-01", "2009-12-31")
    filings = [("2010-02-20", "10-K", year, 1000.0e6), ("2010-11-01", "10-Q", nine, 750.0e6),
               ("2011-02-20", "10-K", year, 1200.0e6)]
    assert _quarters(*filings)["2009-12-31"]["revenue"] == pytest.approx(450.0e6)


def test_a_slip_between_two_figures_that_agree_is_no_vintage():
    # the year 400 in the 10-Ks of 2018 and 2019, the nine months' 300 under the year's dates in a 10-K/A between
    # (as NVDA's 10-K of 2018 tags its half year); the nine months last filed after the slip
    nine, year = ("2017-01-01", "2017-09-30"), ("2017-01-01", "2017-12-31")
    filings = [("2017-11-01", "10-Q", nine, 300.0e6), ("2018-02-20", "10-K", year, 400.0e6),
               ("2018-06-28", "10-K/A", year, 300.0e6), ("2018-11-01", "10-Q", nine, 300.0e6),
               ("2019-02-20", "10-K", year, 400.0e6)]
    assert _quarters(*filings)["2017-12-31"]["revenue"] == pytest.approx(100.0e6)  # not 0


def test_a_figure_as_then_under_another_tag_than_the_other_rungs_is_no_vintage():
    # RSG's 2017: nine months of gross revenue (Revenues) $9,010.6M; the year first only as net revenue
    # (SalesRevenueNet) $10,041.5M, then as Revenues $12,071.1M
    nine, year = ("2017-01-01", "2017-09-30"), ("2017-01-01", "2017-12-31")
    filings = [("2017-11-03", "10-Q", nine, {"Revenues": 9010.6e6}),
               ("2018-02-09", "10-K", year, {"SalesRevenueNet": 10041.5e6}),
               ("2018-10-26", "10-Q", nine, {"Revenues": 9010.6e6}),
               ("2019-02-08", "10-K", year, {"Revenues": 12071.1e6, "SalesRevenueNet": 10041.5e6})]
    assert _quarters(*filings)["2017-12-31"]["revenue"] == pytest.approx(3060.5e6)  # not 1,030.9


def test_an_outflow_tagged_negative_as_then_is_read_by_its_size():
    # capex, stored as a size: the year first tagged -$400M, later $420M; the nine months $300M
    nine, year = ("2010-01-01", "2010-09-30"), ("2010-01-01", "2010-12-31")
    filings = [("2010-11-01", "10-Q", nine, 300.0e6), ("2011-02-01", "10-K", year, -400.0e6),
               ("2011-11-01", "10-Q", nine, 300.0e6), ("2012-02-01", "10-K", year, 420.0e6)]
    quarters = _quarters(*filings, tag="PaymentsToAcquirePropertyPlantAndEquipment")
    assert quarters["2010-12-31"]["capex"] == pytest.approx(100.0e6)  # the year as then, 400, less 300


def test_the_tag_ranked_first_by_then_is_the_rung_as_then():
    # the year as then is its Revenues of 2018-02-09 (12,000), not the lower-ranked net revenue filed after (11,000)
    nine, year = ("2017-01-01", "2017-09-30"), ("2017-01-01", "2017-12-31")
    filings = [("2017-11-03", "10-Q", nine, {"Revenues": 9000.0e6}),
               ("2018-02-09", "10-K", year, {"Revenues": 12000.0e6}),
               ("2018-06-01", "10-K", year, {"SalesRevenueNet": 11000.0e6}),
               ("2018-10-26", "10-Q", nine, {"Revenues": 9000.0e6}),
               ("2019-02-08", "10-K", year, {"Revenues": 12500.0e6})]
    assert _quarters(*filings)["2017-12-31"]["revenue"] == pytest.approx(3000.0e6)


def test_a_figure_filed_the_other_rungs_day_is_the_rung_as_then_whatever_came_before():
    # the year filed as 90 the day the nine months were last filed, between two filings of 100: that day's figure
    nine, year = ("2014-01-01", "2014-09-30"), ("2014-01-01", "2014-12-31")
    filings = [("2014-11-01", "10-Q", nine, 70.0e6), ("2015-02-01", "10-K", year, 100.0e6),
               ("2015-11-01", "10-Q", nine, 70.0e6), ("2015-11-01", "10-K/A", year, 90.0e6),
               ("2016-02-01", "10-K", year, 100.0e6)]
    assert _quarters(*filings)["2014-12-31"]["revenue"] == pytest.approx(20.0e6)


def test_a_zero_as_then_never_reads_even_where_the_quarter_stays_above_zero():
    # net income: nine months -50, the year first tagged 0, then -80
    nine, year = ("2010-01-01", "2010-09-30"), ("2010-01-01", "2010-12-31")
    filings = [("2010-11-01", "10-Q", nine, -50.0e6), ("2011-02-01", "10-K", year, 0.0),
               ("2011-11-01", "10-Q", nine, -50.0e6), ("2012-02-01", "10-K", year, -80.0e6)]
    assert _quarters(*filings, tag="NetIncomeLoss")["2010-12-31"]["net_income"] == pytest.approx(-30.0e6)
