"""A fourth quarter's year and nine months differenced on one vintage (BUG-430): a year's figure restated in a later
10-K, less the nine months as first filed, made a fourth quarter on two bases (HPQ's FY2014 revenue, restated after
its separation, less the nine months as filed before it: -$26.4B). A second or third quarter's rungs go on one vintage
where a filing of that vintage states the quarter so and the rung read as then leaves its other quarter on one
vintage too (BUG-448); else they difference as last filed."""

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


# the quarters of 2010 a 10-Q states beside its year to date
_Q2, _Q3 = ("2010-04-01", "2010-06-30"), ("2010-07-01", "2010-09-30")


def test_nine_months_restated_after_the_years_last_filing_are_read_as_then():
    # the nine months restated (280) by a filing of 2012-05-01 after the year's last filing (2012-02-01): the fourth
    # quarter differences the year with the nine months as then (300), and so does the third, as their 10-Qs state it
    # (BUG-448)
    h1, nine, year = (("2010-01-01", e) for e in ("2010-06-30", "2010-09-30", "2010-12-31"))
    quarters = _quarters(("2010-08-01", "10-Q", h1, 190.0e6), ("2010-11-01", "10-Q", nine, 300.0e6),
                         ("2010-11-01", "10-Q", _Q3, 110.0e6), ("2011-02-01", "10-K", year, 400.0e6),
                         ("2011-08-01", "10-Q", h1, 190.0e6), ("2011-11-01", "10-Q", nine, 300.0e6),
                         ("2011-11-01", "10-Q", _Q3, 110.0e6), ("2012-02-01", "10-K", year, 400.0e6),
                         ("2012-05-01", "10-Q", nine, 280.0e6), ("2012-05-01", "10-Q", _Q3, 90.0e6))
    assert quarters["2010-12-31"]["revenue"] == pytest.approx(100.0e6)  # not 120
    assert quarters["2010-09-30"]["revenue"] == pytest.approx(110.0e6)  # not 280 less 190: the year sums to 400


def test_a_first_quarter_restated_alone_is_read_as_the_half_years_filings_read_it():
    # a first quarter restated by a 10-K of 2012 (80) after the half year's last filing (2011-08-01), which nothing
    # else restates: the first quarter as then (100), so the second is the half year less it, as its 10-Qs state it
    q1, h1 = ("2010-01-01", "2010-03-31"), ("2010-01-01", "2010-06-30")
    filings = [("2010-05-01", "10-Q", q1, 100.0e6), ("2010-08-01", "10-Q", h1, 210.0e6),
               ("2010-08-01", "10-Q", _Q2, 110.0e6), ("2011-05-01", "10-Q", q1, 100.0e6),
               ("2011-08-01", "10-Q", h1, 210.0e6), ("2011-08-01", "10-Q", _Q2, 110.0e6),
               ("2012-02-01", "10-K", q1, 80.0e6)]
    quarters = _quarters(*filings)
    assert [quarters[e]["revenue"] for e in ("2010-03-31", "2010-06-30")] == [100.0e6, pytest.approx(110.0e6)]
    # its only neighbour is the year's start: nine months restated after the 10-K (290) don't hold it back, and are
    # read with the half year as then (300) in their own step
    nine = ("2010-01-01", "2010-09-30")
    quarters = _quarters(*filings, ("2010-11-01", "10-Q", nine, 300.0e6), ("2010-11-01", "10-Q", _Q3, 90.0e6),
                         ("2012-05-01", "10-Q", nine, 290.0e6), ("2012-05-01", "10-Q", _Q3, 80.0e6))
    assert [quarters[e]["revenue"] for e in ("2010-03-31", "2010-06-30", "2010-09-30")] == \
        [100.0e6, pytest.approx(110.0e6), pytest.approx(90.0e6)]


def test_a_quarter_no_filing_of_the_vintage_states_differences_as_last_filed():
    # the same first quarter restated alone, its 10-Qs stating a second quarter of 130 (the half year less 80):
    # no filing states the 110 the first quarter as then would give
    q1, h1 = ("2010-01-01", "2010-03-31"), ("2010-01-01", "2010-06-30")
    quarters = _quarters(("2010-05-01", "10-Q", q1, 100.0e6), ("2010-08-01", "10-Q", h1, 210.0e6),
                         ("2010-08-01", "10-Q", _Q2, 130.0e6), ("2011-05-01", "10-Q", q1, 100.0e6),
                         ("2011-08-01", "10-Q", h1, 210.0e6), ("2012-02-01", "10-K", q1, 80.0e6),
                         ("2012-02-01", "10-K", _Q2, 110.0e6))  # a later filing's quarter is no vintage's
    assert [quarters[e]["revenue"] for e in ("2010-03-31", "2010-06-30")] == [80.0e6, pytest.approx(130.0e6)]
    # AEP's 2023 net income in $M: its 10-Q of 2023-11-02 tags the nine months as the half year's 916.5 and the third
    # quarter as the second's 516.1; its 10-Q of 2024 gives 1,874.8 and 958.3. The nine months as then would make a
    # third quarter of 0, which no filing states
    h1, nine, year = (("2023-01-01", e) for e in ("2023-06-30", "2023-09-30", "2023-12-31"))
    q3 = ("2023-07-01", "2023-09-30")
    quarters = _quarters(("2023-07-27", "10-Q", h1, 916.5e6), ("2023-11-02", "10-Q", nine, 916.5e6),
                         ("2023-11-02", "10-Q", q3, 516.1e6), ("2024-02-26", "10-K", year, 2212.6e6),
                         ("2024-07-30", "10-Q", h1, 916.5e6), ("2024-11-06", "10-Q", nine, 1874.8e6),
                         ("2024-11-06", "10-Q", q3, 958.3e6), tag="NetIncomeLoss")
    assert quarters["2023-09-30"]["net_income"] == pytest.approx(958.3e6)  # not 0


def test_a_rung_repeated_as_then_stands_beside_a_neighbour_filed_before_its_restatement():
    # the nine months filed as 300 in 2010, again in 2011 and in a 10-Q/A of 2012-01-15, restated (280) only on
    # 2012-05-01; the year first filed on 2012-02-01, between the repeats and the restatement: the nine months as then
    # in the third quarter and the fourth
    h1, nine, year = (("2010-01-01", e) for e in ("2010-06-30", "2010-09-30", "2010-12-31"))
    quarters = _quarters(("2010-08-01", "10-Q", h1, 190.0e6), ("2010-11-01", "10-Q", nine, 300.0e6),
                         ("2011-08-01", "10-Q", h1, 190.0e6), ("2011-11-01", "10-Q", nine, 300.0e6),
                         ("2011-11-01", "10-Q", _Q3, 110.0e6), ("2012-01-15", "10-Q/A", nine, 300.0e6),
                         ("2012-01-15", "10-Q/A", _Q3, 110.0e6), ("2012-02-01", "10-K", year, 400.0e6),
                         ("2012-05-01", "10-Q", nine, 280.0e6), ("2012-05-01", "10-Q", _Q3, 90.0e6))
    assert [quarters[e]["revenue"] for e in ("2010-09-30", "2010-12-31")] == \
        [pytest.approx(110.0e6), pytest.approx(100.0e6)]


def test_a_half_year_restated_with_the_nine_months_differences_as_last_filed():
    # the half year restated (180) in a 10-K/A of 2012-02-01 that also gives the nine months (280): the half year as
    # then (200) would put the third quarter on two vintages (280 less 200), so both difference as last filed
    q1, h1, nine = (("2010-01-01", e) for e in ("2010-03-31", "2010-06-30", "2010-09-30"))
    quarters = _quarters(("2010-05-01", "10-Q", q1, 100.0e6), ("2010-08-01", "10-Q", h1, 200.0e6),
                         ("2010-08-01", "10-Q", _Q2, 100.0e6), ("2010-11-01", "10-Q", nine, 300.0e6),
                         ("2010-11-01", "10-Q", _Q3, 100.0e6), ("2011-05-01", "10-Q", q1, 100.0e6),
                         ("2012-02-01", "10-K", h1, 180.0e6), ("2012-02-01", "10-K", nine, 280.0e6))
    assert [quarters[e]["revenue"] for e in ("2010-06-30", "2010-09-30")] == \
        [pytest.approx(80.0e6), pytest.approx(100.0e6)]


def test_a_half_year_restated_with_the_nine_months_differences_as_last_filed_where_no_filing_states_the_third():
    # the same, with no third quarter stated: the nine months filed with the restatement (280) weren't filed before
    # it, so the half year isn't read as then, whatever the third quarter would read (BUG-455 leaves this to R1)
    q1, h1, nine = (("2010-01-01", e) for e in ("2010-03-31", "2010-06-30", "2010-09-30"))
    quarters = _quarters(("2010-05-01", "10-Q", q1, 100.0e6), ("2010-08-01", "10-Q", h1, 200.0e6),
                         ("2010-08-01", "10-Q", _Q2, 100.0e6), ("2010-11-01", "10-Q", nine, 300.0e6),
                         ("2011-05-01", "10-Q", q1, 100.0e6), ("2012-02-01", "10-K", h1, 180.0e6),
                         ("2012-02-01", "10-K", nine, 280.0e6))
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


# GE's 2009 revenue in $M: its 10-Qs of 2009 and 2010 give the first quarter, half year and nine months, and the
# second quarter beside them; its 10-K of 2011 tags the first and second quarters' goods alone (14,278, 12,943) as
# their revenue, after the half year's last filing (2010-08-02)
_G1, _G2, _G9, _GY = (("2009-01-01", e) for e in ("2009-03-31", "2009-06-30", "2009-09-30", "2009-12-31"))
_GQ2 = ("2009-04-01", "2009-06-30")
_GE09 = [("2009-05-01", "10-Q", _G1, 38411.0e6), ("2009-08-03", "10-Q", _G2, 77493.0e6),
         ("2009-08-03", "10-Q", _GQ2, 39082.0e6), ("2009-11-02", "10-Q", _G9, 115345.0e6),
         ("2010-02-19", "10-K", _GY, 156783.0e6), ("2010-05-07", "10-Q", _G1, 38438.0e6),
         ("2010-08-02", "10-Q", _G2, 77546.0e6), ("2010-08-02", "10-Q", _GQ2, 39108.0e6),
         ("2010-11-03", "10-Q", _G9, 115345.0e6), ("2011-02-25", "10-K", _G1, 14278.0e6),
         ("2011-02-25", "10-K", _GQ2, 12943.0e6)]


def test_a_first_quarter_restated_after_the_half_year_is_read_as_then_in_both_quarters():
    quarters = _quarters(*_GE09)
    assert [quarters[e]["revenue"] for e in ("2009-03-31", "2009-06-30", "2009-09-30", "2009-12-31")] == \
        [38438.0e6, pytest.approx(39108.0e6), pytest.approx(37799.0e6), pytest.approx(41438.0e6)]
    # one figure for the first quarter in both its quarters: the four sum to the year the 10-K of 2010 gives
    assert sum(quarters[e]["revenue"] for e in ("2009-03-31", "2009-06-30", "2009-09-30", "2009-12-31")) == \
        pytest.approx(156783.0e6)


def test_a_half_year_restated_alone_is_read_as_then_in_both_its_quarters():
    # the half year amended to 190 (a 10-Q/A of 2011-09-15) after the first quarter's last filing, the nine months
    # never restated: the half year as then (210) in the second quarter and the third
    q1, h1, nine = (("2010-01-01", e) for e in ("2010-03-31", "2010-06-30", "2010-09-30"))
    quarters = _quarters(("2010-05-01", "10-Q", q1, 100.0e6), ("2010-08-01", "10-Q", h1, 210.0e6),
                         ("2010-08-01", "10-Q", _Q2, 110.0e6), ("2010-11-01", "10-Q", nine, 300.0e6),
                         ("2011-05-01", "10-Q", q1, 100.0e6), ("2011-09-15", "10-Q/A", h1, 190.0e6),
                         ("2011-09-15", "10-Q/A", _Q2, 90.0e6), ("2011-11-01", "10-Q", nine, 300.0e6))
    assert [quarters[e]["revenue"] for e in ("2010-06-30", "2010-09-30")] == \
        [pytest.approx(110.0e6), pytest.approx(90.0e6)]  # not 90 and 110


# WY's 2015 cost of revenue in $M: the first quarter's 1,385 in its 10-Qs of 2015 and 2016; the half year (2,859 ->
# 2,050), second quarter (1,474 -> 1,057), nine months (4,304 -> 3,123) and year (5,694 -> 4,121) restated for the
# cellulose fibers it sold in 2016
_W1, _W2, _W9, _WY = (("2015-01-01", e) for e in ("2015-03-31", "2015-06-30", "2015-09-30", "2015-12-31"))
_WQ2 = ("2015-04-01", "2015-06-30")
_WY15 = [("2015-05-01", "10-Q", _W1, 1385.0e6), ("2015-07-31", "10-Q", _W2, 2859.0e6),
         ("2015-07-31", "10-Q", _WQ2, 1474.0e6), ("2015-10-30", "10-Q", _W9, 4304.0e6),
         ("2016-02-17", "10-K", _WY, 5694.0e6), ("2016-05-06", "10-Q", _W1, 1385.0e6),
         ("2016-08-05", "10-Q", _W2, 2050.0e6), ("2016-08-05", "10-Q", _WQ2, 1057.0e6),
         ("2016-10-28", "10-Q", _W9, 3123.0e6), ("2017-02-24", "10-K", _WY, 4121.0e6)]


def test_a_rung_read_as_then_that_puts_its_other_quarter_on_two_vintages_is_left_as_last_filed():
    # the half year as then (2,859), the second quarter its 10-Q states, would leave the third quarter the restated
    # nine months less it: as last filed
    quarters = _quarters(*_WY15, tag="CostOfGoodsSold")
    assert [quarters[e]["cost_of_revenue"] for e in ("2015-06-30", "2015-09-30", "2015-12-31")] == \
        [pytest.approx(665.0e6), pytest.approx(1073.0e6), pytest.approx(998.0e6)]


def test_nine_months_as_then_beside_a_year_restated_since_are_left_as_last_filed():
    # OXY's 2019 revenue in $M: the nine months as filed in 2019 (12,397) beside the half year's 10-Q of 2020 would
    # leave the fourth quarter the year as restated in 2021 (20,911) less them, where the year as then was 20,393
    h1, nine, year = (("2019-01-01", e) for e in ("2019-06-30", "2019-09-30", "2019-12-31"))
    q3 = ("2019-07-01", "2019-09-30")
    filings = [("2019-07-31", "10-Q", h1, 8424.0e6), ("2019-11-04", "10-Q", nine, 12397.0e6),
               ("2020-02-28", "10-K", year, 20393.0e6), ("2020-08-10", "10-Q", h1, 8424.0e6),
               ("2020-11-09", "10-Q", nine, 14283.0e6), ("2020-11-09", "10-Q", q3, 5859.0e6)]
    stated = ("2019-11-04", "10-Q", q3, 3973.0e6)  # as if the 10-Q of 2019 stated the quarter so
    quarters = _quarters(*filings, stated, ("2021-02-26", "10-K", year, 20911.0e6))
    assert quarters["2019-09-30"]["revenue"] == pytest.approx(5859.0e6)  # not 3,973
    # with the year never restated, the nine months as then go in the third quarter and the fourth
    quarters = _quarters(*filings, stated)
    assert [quarters[e]["revenue"] for e in ("2019-09-30", "2019-12-31")] == \
        [pytest.approx(3973.0e6), pytest.approx(7996.0e6)]
    # but not as filed: the 10-Q of 2019 states a third quarter of 5,231 (it tags the two revenue lines the other way
    # round), so no filing of that vintage states 3,973 under the rungs' tag
    quarters = _quarters(*filings, ("2019-11-04", "10-Q", q3, {"Revenues": 5231.0e6, "SalesRevenueNet": 3973.0e6}))
    assert quarters["2019-09-30"]["revenue"] == pytest.approx(5859.0e6)


def test_a_rung_as_then_that_would_take_its_other_quarter_below_zero_is_left_as_last_filed():
    # the half year as then (210, its second quarter stated) above the nine months (200): the third quarter below zero
    q1, h1, nine = (("2010-01-01", e) for e in ("2010-03-31", "2010-06-30", "2010-09-30"))
    quarters = _quarters(("2010-05-01", "10-Q", q1, 100.0e6), ("2010-08-01", "10-Q", h1, 210.0e6),
                         ("2010-08-01", "10-Q", _Q2, 110.0e6), ("2010-11-01", "10-Q", nine, 200.0e6),
                         ("2011-05-01", "10-Q", q1, 100.0e6), ("2011-09-15", "10-Q/A", h1, 190.0e6),
                         ("2011-11-01", "10-Q", nine, 200.0e6))
    assert [quarters[e]["revenue"] for e in ("2010-06-30", "2010-09-30")] == \
        [pytest.approx(90.0e6), pytest.approx(10.0e6)]


def test_a_rung_as_then_never_moves_its_other_quarter_off_the_figure_its_filings_state():
    # HWM's 2021 interest expense in $M: the first quarter 72 (10-Qs of 2021 and 2022), the half year 161 (2021) ->
    # 138 (2022-08-04), its second quarter 89 -> 66, the nine months 201 in both years' 10-Qs, which state the third
    # quarter as 63 both times: the nine months of 2021 were already on the half year's later basis. The half year as
    # then (161) gives the 89 its 10-Q states, but a third quarter of 40, which no filing states (BUG-455)
    q1, h1, nine, year = (("2021-01-01", e) for e in ("2021-03-31", "2021-06-30", "2021-09-30", "2021-12-31"))
    q2, q3 = ("2021-04-01", "2021-06-30"), ("2021-07-01", "2021-09-30")
    quarters = _quarters(("2021-05-06", "10-Q", q1, 72.0e6), ("2021-08-04", "10-Q", h1, 161.0e6),
                         ("2021-08-04", "10-Q", q2, 89.0e6), ("2021-11-04", "10-Q", nine, 201.0e6),
                         ("2021-11-04", "10-Q", q3, 63.0e6), ("2022-02-14", "10-K", year, 259.0e6),
                         ("2022-05-03", "10-Q", q1, 72.0e6), ("2022-08-04", "10-Q", h1, 138.0e6),
                         ("2022-08-04", "10-Q", q2, 66.0e6), ("2022-10-31", "10-Q", nine, 201.0e6),
                         ("2022-10-31", "10-Q", q3, 63.0e6), tag="InterestExpense")
    assert [quarters[e]["interest_expense"] for e in ("2021-06-30", "2021-09-30")] == \
        [pytest.approx(66.0e6), pytest.approx(63.0e6)]  # not 89 and 40


def test_an_outflows_other_quarter_is_weighed_by_its_size():
    # the same shape for capex, stored as a size, its third quarter stated as -63 (an outflow tagged negative)
    q1, h1, nine = (("2021-01-01", e) for e in ("2021-03-31", "2021-06-30", "2021-09-30"))
    q2, q3 = ("2021-04-01", "2021-06-30"), ("2021-07-01", "2021-09-30")
    quarters = _quarters(("2021-05-06", "10-Q", q1, 72.0e6), ("2021-08-04", "10-Q", h1, 161.0e6),
                         ("2021-08-04", "10-Q", q2, 89.0e6), ("2021-11-04", "10-Q", nine, 201.0e6),
                         ("2021-11-04", "10-Q", q3, -63.0e6), ("2022-05-03", "10-Q", q1, 72.0e6),
                         ("2022-08-04", "10-Q", h1, 138.0e6), ("2022-08-04", "10-Q", q2, 66.0e6),
                         ("2022-10-31", "10-Q", nine, 201.0e6), ("2022-10-31", "10-Q", q3, -63.0e6),
                         tag="PaymentsToAcquirePropertyPlantAndEquipment")
    assert quarters["2021-09-30"]["capex"] == pytest.approx(63.0e6)  # not 40


def test_a_first_quarter_restated_within_rounding_leaves_both_its_neighbours_quarters_as_filed():
    # LHX's 2020 SG&A in $M: the first quarter 815 -> 812 (a restatement within _AGREE, so no change as then), the half
    # year 1,719 -> 1,667 and its second quarter 904 -> 855, the nine months 2,484 and the third quarter 817 in both
    # years' 10-Qs. The half year as then would give a second quarter of 907 (1,719 less the 812 restated) and a third
    # of 765, which no filing states (BUG-455)
    q1, h1, nine = (("2020-01-01", e) for e in ("2020-03-31", "2020-06-30", "2020-09-30"))
    q2, q3 = ("2020-04-01", "2020-06-30"), ("2020-07-01", "2020-09-30")
    quarters = _quarters(("2020-05-07", "10-Q", q1, 815.0e6), ("2020-08-04", "10-Q", h1, 1719.0e6),
                         ("2020-08-04", "10-Q", q2, 904.0e6), ("2020-11-02", "10-Q", nine, 2484.0e6),
                         ("2020-11-02", "10-Q", q3, 817.0e6), ("2021-05-03", "10-Q", q1, 812.0e6),
                         ("2021-08-04", "10-Q", h1, 1667.0e6), ("2021-08-04", "10-Q", q2, 855.0e6),
                         ("2021-10-29", "10-Q", nine, 2484.0e6), ("2021-10-29", "10-Q", q3, 817.0e6),
                         tag="SellingGeneralAndAdministrativeExpense")
    assert [quarters[e]["sga_expense"] for e in ("2020-03-31", "2020-06-30", "2020-09-30")] == \
        [812.0e6, pytest.approx(855.0e6), pytest.approx(817.0e6)]


def test_a_rung_as_then_moves_its_other_quarter_onto_another_figure_a_filing_states():
    # the half year amended 210 -> 190 after the first quarter's last filing, the nine months 300 throughout; the
    # third quarter stated 90 by the 10-Q of 2010 and 110 by the 10-Q of 2011: the half year as then puts both its
    # quarters on figures the first vintage states
    q1, h1, nine = (("2010-01-01", e) for e in ("2010-03-31", "2010-06-30", "2010-09-30"))
    quarters = _quarters(("2010-05-01", "10-Q", q1, 100.0e6), ("2010-08-01", "10-Q", h1, 210.0e6),
                         ("2010-08-01", "10-Q", _Q2, 110.0e6), ("2010-11-01", "10-Q", nine, 300.0e6),
                         ("2010-11-01", "10-Q", _Q3, 90.0e6), ("2011-05-01", "10-Q", q1, 100.0e6),
                         ("2011-09-15", "10-Q/A", h1, 190.0e6), ("2011-09-15", "10-Q/A", _Q2, 90.0e6),
                         ("2011-11-01", "10-Q", nine, 300.0e6), ("2011-11-01", "10-Q", _Q3, 110.0e6))
    assert [quarters[e]["revenue"] for e in ("2010-06-30", "2010-09-30")] == \
        [pytest.approx(110.0e6), pytest.approx(90.0e6)]


def test_a_quarter_stated_at_neither_figure_doesnt_hold_its_rung():
    # the same half year amended alone, its third quarter stated only as 95 (neither 300 less 190 nor 300 less 210):
    # the quarter as last filed is no figure a filing states, so the half year is read as then
    q1, h1, nine = (("2010-01-01", e) for e in ("2010-03-31", "2010-06-30", "2010-09-30"))
    quarters = _quarters(("2010-05-01", "10-Q", q1, 100.0e6), ("2010-08-01", "10-Q", h1, 210.0e6),
                         ("2010-08-01", "10-Q", _Q2, 110.0e6), ("2010-11-01", "10-Q", nine, 300.0e6),
                         ("2010-11-01", "10-Q", _Q3, 95.0e6), ("2011-05-01", "10-Q", q1, 100.0e6),
                         ("2011-09-15", "10-Q/A", h1, 190.0e6), ("2011-09-15", "10-Q/A", _Q2, 90.0e6),
                         ("2011-11-01", "10-Q", nine, 300.0e6))
    assert [quarters[e]["revenue"] for e in ("2010-06-30", "2010-09-30")] == \
        [pytest.approx(110.0e6), pytest.approx(90.0e6)]


def test_an_outflow_as_then_is_weighed_by_its_size():
    # capex, stored as a size: the first quarter last tagged -$250M (a 10-K), as then $100M, the half year -$210M and
    # its second quarter -$110M: sizes $100M and $110M, though the half year less the first quarter as then is below
    # zero as tagged
    q1, h1 = ("2010-01-01", "2010-03-31"), ("2010-01-01", "2010-06-30")
    quarters = _quarters(("2010-05-01", "10-Q", q1, 100.0e6), ("2010-08-01", "10-Q", h1, -210.0e6),
                         ("2011-05-01", "10-Q", q1, 100.0e6), ("2011-08-01", "10-Q", h1, -210.0e6),
                         ("2011-08-01", "10-Q", _Q2, -110.0e6), ("2012-02-01", "10-K", q1, -250.0e6),
                         tag="PaymentsToAcquirePropertyPlantAndEquipment")
    assert [quarters[e]["capex"] for e in ("2010-03-31", "2010-06-30")] == [100.0e6, pytest.approx(110.0e6)]


def test_a_step_of_two_quarters_reads_no_rung_as_then():
    # the first quarter restated by a 10-K (80) beside nine months with no half year between (a filing stating the
    # six months after the first quarter): no quarter is differenced from the two, so the first stays as last filed
    q1, nine = ("2010-01-01", "2010-03-31"), ("2010-01-01", "2010-09-30")
    quarters = _quarters(("2010-05-01", "10-Q", q1, 100.0e6), ("2010-11-01", "10-Q", nine, 300.0e6),
                         ("2011-05-01", "10-Q", q1, 100.0e6), ("2011-11-01", "10-Q", nine, 300.0e6),
                         ("2011-11-01", "10-Q", ("2010-04-01", "2010-09-30"), 200.0e6),
                         ("2012-02-01", "10-K", q1, 80.0e6))
    assert quarters["2010-03-31"]["revenue"] == 80.0e6


@pytest.mark.parametrize("tag, key", [("EarningsPerShareDiluted", "eps_diluted"),
                                      ("DepreciationDepletionAndAmortization", "depreciation_amortization")])
def test_per_share_figures_and_d_and_a_difference_their_rungs_as_last_filed(tag, key):
    # per-share figures and counts go onto their year's split basis, and D&A's rungs are read as the year's 10-K reads
    # the line (BUG-338): neither reads a rung as then
    q1, h1 = ("2010-01-01", "2010-03-31"), ("2010-01-01", "2010-06-30")
    unit = 1.0 if key == "eps_diluted" else 1.0e6
    filings = [(f, form, span, v * unit) for f, form, span, v in (
        ("2010-05-01", "10-Q", q1, 100.0), ("2010-08-01", "10-Q", h1, 210.0), ("2010-08-01", "10-Q", _Q2, 110.0),
        ("2011-05-01", "10-Q", q1, 100.0), ("2011-08-01", "10-Q", h1, 210.0), ("2011-08-01", "10-Q", _Q2, 110.0),
        ("2012-02-01", "10-K", q1, 80.0))]
    facts = _facts(*filings, tag=tag)
    if key == "eps_diluted":
        for entry in facts["facts"]["us-gaap"][tag]["units"].pop("USD"):
            facts["facts"]["us-gaap"][tag]["units"].setdefault("USD/shares", []).append(entry)
    quarters = XBRLParser().extract_quarterly_financials(facts)
    assert [quarters[e][key] for e in ("2010-03-31", "2010-06-30")] == [80.0 * unit, pytest.approx(130.0 * unit)]


def test_a_fourth_quarters_nine_months_as_then_stay_its_own():
    # the nine months 300 (2010), 310 (2011), 280 (2012-05-01, after the year's last filing). The third quarter as
    # its 10-Q's day read them (300) is a quarter no filing states (its 10-Q states 100), so it differences as last
    # filed; the fourth pairs the year with the nine months its own day read (310, BUG-430), the 90 the 10-K states,
    # and leaves the third alone
    h1, nine, year, q4 = (("2010-01-01", "2010-06-30"), ("2010-01-01", "2010-09-30"), ("2010-01-01", "2010-12-31"),
                          ("2010-10-01", "2010-12-31"))
    quarters = _quarters(("2010-08-01", "10-Q", h1, 190.0e6), ("2010-11-01", "10-Q", nine, 300.0e6),
                         ("2010-11-01", "10-Q", _Q3, 100.0e6), ("2011-02-01", "10-K", year, 400.0e6),
                         ("2011-08-01", "10-Q", h1, 190.0e6), ("2011-11-01", "10-Q", nine, 310.0e6),
                         ("2011-11-01", "10-Q", _Q3, 120.0e6), ("2012-02-01", "10-K", year, 400.0e6),
                         ("2012-02-01", "10-K", q4, 90.0e6), ("2012-05-01", "10-Q", nine, 280.0e6),
                         ("2012-05-01", "10-Q", _Q3, 90.0e6))
    assert [quarters[e]["revenue"] for e in ("2010-09-30", "2010-12-31")] == \
        [pytest.approx(90.0e6), pytest.approx(90.0e6)]


def test_a_rung_as_then_never_takes_a_zero_quarter_below_zero():
    # the half year amended 210 -> 190 with nine months of 190: the third quarter is 0 as last filed, and the half
    # year as then (its second quarter of 110 stated) would make it -20 (BUG-456)
    q1, h1, nine = (("2010-01-01", e) for e in ("2010-03-31", "2010-06-30", "2010-09-30"))
    quarters = _quarters(("2010-05-01", "10-Q", q1, 100.0e6), ("2010-08-01", "10-Q", h1, 210.0e6),
                         ("2010-08-01", "10-Q", _Q2, 110.0e6), ("2010-11-01", "10-Q", nine, 190.0e6),
                         ("2011-05-01", "10-Q", q1, 100.0e6), ("2011-09-15", "10-Q/A", h1, 190.0e6),
                         ("2011-09-15", "10-Q/A", _Q2, 90.0e6), ("2011-11-01", "10-Q", nine, 190.0e6))
    assert [quarters[e]["revenue"] for e in ("2010-06-30", "2010-09-30")] == [pytest.approx(90.0e6), 0.0]


def _retagged(nine):
    # the half year filed as net revenue (SalesRevenueNet, 210, its second quarter 110) in 2010 and 2011, re-tagged
    # as Revenues (a higher-ranked tag) at the same 210 by a 10-K of 2012-02-01, restated as Revenues (190) on
    # 2012-05-01; the first quarter net revenue throughout. *nine*: the nine months' (filed, value) filings
    q1, h1, span = (("2010-01-01", e) for e in ("2010-03-31", "2010-06-30", "2010-09-30"))
    net = "SalesRevenueNet"
    return _quarters(("2010-05-01", "10-Q", q1, {net: 100.0e6}), ("2010-08-01", "10-Q", h1, {net: 210.0e6}),
                     ("2010-08-01", "10-Q", _Q2, {net: 110.0e6}), ("2011-05-01", "10-Q", q1, {net: 100.0e6}),
                     ("2011-08-01", "10-Q", h1, {net: 210.0e6}), ("2011-08-01", "10-Q", _Q2, {net: 110.0e6}),
                     ("2012-02-01", "10-K", h1, {"Revenues": 210.0e6}),
                     ("2012-05-01", "10-Q", h1, {"Revenues": 190.0e6}),
                     *((filed, "10-Q", span, {net: val}) for filed, val in nine))


def test_a_rung_as_then_is_weighed_under_the_other_rungs_tag_not_its_own_latest():
    # the half year as the first quarter's last filing read it is its net revenue (210): its 10-Qs state the second
    # quarter (110) under that tag, though the half year's latest filing tags Revenues (BUG-456)
    quarters = _retagged([("2010-11-01", 300.0e6), ("2011-11-01", 300.0e6)])
    assert [quarters[e]["revenue"] for e in ("2010-06-30", "2010-09-30")] == \
        [pytest.approx(110.0e6), pytest.approx(90.0e6)]


def test_a_rung_retagged_under_a_higher_ranked_tag_is_restated_from_that_day():
    # the re-tag of 2012-02-01 is the day the ladder first reads the half year otherwise: the nine months as kept (300,
    # a 10-Q/A of 2012-03-01) weren't filed before it (320 then), so the rung stays as last filed (BUG-456)
    quarters = _retagged([("2010-11-01", 320.0e6), ("2011-11-01", 320.0e6), ("2012-03-01", 300.0e6)])
    assert [quarters[e]["revenue"] for e in ("2010-06-30", "2010-09-30")] == \
        [pytest.approx(90.0e6), pytest.approx(110.0e6)]
