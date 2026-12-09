"""A cost of revenue filed in two parts, the cost of goods and the cost of services, with no whole tagged, is their
sum where the filing's income statement shows them as its cost of revenue (BUG-407): INTU's 10-K of 2015 tags its
product cost ($139M) beside its service cost ($556M), and the product cost alone was read (a gross margin of 96.7%)."""

import pytest

from src.parsers.annual_snapshots import build_snapshots
from src.parsers.xbrl_parser import XBRLParser, _cost_parts_summed
from tests.conftest import usd


def _facts(*filings):
    """Companyfacts of (filed, form, (start, end), {tag: value}); each filing's accession is its filing day."""
    us_gaap = {}
    for filed, form, (start, end), tagged in filings:
        for tag, value in tagged.items():
            entry = usd(value, start, end, fy=int(filed[:4]), fp="FY" if form == "10-K" else "Q3", form=form,
                        filed=filed)
            us_gaap.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(entry)
    return {"facts": {"us-gaap": us_gaap}}


_FY2015 = ("2014-08-01", "2015-07-31")
# INTU's 10-K of 2015-09-01: total revenue 4,192M, product revenue 1,146M, service revenue 3,046M; cost of product
# revenue 139M, cost of service revenue 556M; no gross profit, no total cost of revenue tagged.
_INTU = {"SalesRevenueNet": 4192.0e6, "SalesRevenueGoodsNet": 1146.0e6, "SalesRevenueServicesNet": 3046.0e6,
         "CostOfGoodsSold": 139.0e6, "CostOfServices": 556.0e6}


def _year(*filings, fy="2015"):
    return XBRLParser().extract_annual_financials(_facts(*filings))[fy]


def test_intus_goods_and_services_costs_are_its_cost_of_revenue():
    year = _year(("2015-09-01", "10-K", _FY2015, _INTU))
    assert year["cost_of_revenue"] == pytest.approx(695.0e6)  # not the product cost alone, 139M
    assert year["_source_filings"]["cost_of_revenue"]["accn"] == "2015-09-01"


def test_wms_parts_are_summed_where_its_revenue_parts_make_its_revenue():
    # WM's 10-K of 2014 for FY2011: revenues 13,378M of 1,526M goods and 11,852M services; cost of goods sold 1,287M
    # and cost of services 7,254M (its 10-K of 2015 tags the whole for FY2012-13 as their sum).
    wm = {"Revenues": 13378.0e6, "SalesRevenueGoodsNet": 1526.0e6, "SalesRevenueServicesNet": 11852.0e6,
          "CostOfGoodsSold": 1287.0e6, "CostOfServices": 7254.0e6}
    assert _year(("2014-02-18", "10-K", ("2011-01-01", "2011-12-31"), wm), fy="2011")["cost_of_revenue"] == \
        pytest.approx(8541.0e6)


def test_a_gross_profit_of_revenue_less_the_sum_proves_it():
    # MTD's 10-K of 2017 for FY2016: revenue 2,508.257M less gross profit 1,435.587M is its two costs' 1,072.670M.
    mtd = {"Revenues": 2508.257e6, "CostOfGoodsSold": 767.753e6, "CostOfServices": 304.917e6,
           "GrossProfit": 1435.587e6}
    year = _year(("2017-02-02", "10-K", ("2016-01-01", "2016-12-31"), mtd), fy="2016")
    assert year["cost_of_revenue"] == pytest.approx(1072.670e6)


@pytest.mark.parametrize("profit", [67.715e6, 60.0e6])
def test_a_gross_profit_that_isnt_revenue_less_the_sum_leaves_them_as_filed(profit):
    # AXON's 10-K of 2013 for FY2012: its cost of products sold, 47.038M, already holds the 3.915M of services
    # (revenue 114.753M less gross profit 67.715M); its revenue parts make its revenue too. A gross profit that is
    # revenue less neither leaves them as filed as well.
    axon = {"SalesRevenueNet": 114.753e6, "SalesRevenueGoodsNet": 110.0e6, "SalesRevenueServicesNet": 4.753e6,
            "CostOfGoodsSold": 47.038e6, "CostOfServices": 3.915e6, "GrossProfit": profit}
    assert _year(("2013-03-08", "10-K", ("2012-01-01", "2012-12-31"), axon), fy="2012")["cost_of_revenue"] == \
        47.038e6


@pytest.mark.parametrize("tagged", [
    # DE's 10-K of 2013: net sales 34,997.9M and 256M of services are not its 37,795.4M of revenues (finance income
    # beside them); its cost of services, 143M, is no line of its statement.
    {"Revenues": 37795.4e6, "SalesRevenueGoodsNet": 34997.9e6, "SalesRevenueServicesNet": 256.0e6,
     "CostOfGoodsSold": 25667.3e6, "CostOfServices": 143.0e6},
    {k: v for k, v in _INTU.items() if k != "SalesRevenueServicesNet"},                    # no service revenue
    {k: v for k, v in _INTU.items() if k != "SalesRevenueNet"},                            # no revenue but the parts
    {**_INTU, "SalesRevenueNet": 4300.0e6},                                                 # parts not the revenue
    {"SalesRevenueGoodsNet": 4192.0e6, "SalesRevenueServicesNet": 5.0e6,                    # a revenue part is no
     "CostOfGoodsSold": 139.0e6, "CostOfServices": 556.0e6},                                # revenue they make
])
def test_without_the_statements_proof_the_tag_order_reads(tagged):
    year = _year(("2015-09-01", "10-K", _FY2015, tagged))
    assert year["cost_of_revenue"] == tagged["CostOfGoodsSold"]


@pytest.mark.parametrize("whole", ["CostOfRevenue", "CostOfGoodsAndServicesSold"])
def test_a_whole_tagged_beside_the_parts_is_read_as_filed(whole):
    assert _year(("2015-09-01", "10-K", _FY2015, {**_INTU, whole: 720.0e6}))["cost_of_revenue"] == 720.0e6


def test_one_part_alone_is_read_as_filed():
    tagged = {k: v for k, v in _INTU.items() if k != "CostOfGoodsSold"}
    assert _year(("2015-09-01", "10-K", _FY2015, tagged))["cost_of_revenue"] == 556.0e6


_LATER = {k: v for k, v in _INTU.items() if k not in ("SalesRevenueGoodsNet", "SalesRevenueServicesNet")}


def test_a_later_report_repeating_a_proven_periods_parts_reads_their_sum():
    # The 10-K of 2016 gives FY2015 again without its revenue parts (BUG-432): its own figures prove nothing, but they
    # are the two lines the 10-K of 2015 proved for the year, and it is the latest report of the year's revenue.
    assert _year(("2015-09-01", "10-K", _FY2015, _INTU),
                 ("2016-09-01", "10-K", _FY2015, _LATER))["cost_of_revenue"] == pytest.approx(695.0e6)
    # Its gross profit beside its revenue is no proof either, until there is a revenue figure to judge it by.
    no_revenue = {k: v for k, v in _LATER.items() if k != "SalesRevenueNet"}
    facts = _facts(("2015-09-01", "10-K", _FY2015, _INTU),
                   ("2016-09-01", "10-K", _FY2015, {**no_revenue, "GrossProfit": 3497.0e6}))
    later = [e for e in _cost_parts_summed(facts["facts"]["us-gaap"])["CostOfGoodsSold"]["units"]["USD"]
             if e["accn"] == "2016-09-01"]
    assert [e["val"] for e in later] == [pytest.approx(695.0e6)]


@pytest.mark.parametrize("goods, services", [(150.0e6, 556.0e6), (139.0e6, 600.0e6)])
def test_a_later_report_whose_parts_differ_from_the_proven_ones_is_read_as_filed(goods, services):
    later = {**_LATER, "CostOfGoodsSold": goods, "CostOfServices": services}
    assert _year(("2015-09-01", "10-K", _FY2015, _INTU),
                 ("2016-09-01", "10-K", _FY2015, later))["cost_of_revenue"] == goods


def test_a_later_report_splitting_the_proven_sum_anew_reads_it():
    # NOC's 10-Q of 2012-04-25 gives Q1 2011 as 3,003M of goods and 2,352M of services, with no revenue figure; its
    # 10-Q of 2011-04-27 proved 2,842M + 2,513M, the same 5,355M (the costs moved between the two lines).
    later = {**_LATER, "CostOfGoodsSold": 189.0e6, "CostOfServices": 506.0e6}
    assert _year(("2015-09-01", "10-K", _FY2015, _INTU),
                 ("2016-09-01", "10-K", _FY2015, later))["cost_of_revenue"] == pytest.approx(695.0e6)


def test_a_proof_is_its_own_periods():
    # The 10-K of 2015 proves FY2014's two lines; the 10-K of 2016 gives FY2015's, the same figures, with no proof.
    assert _year(("2015-09-01", "10-K", ("2013-08-01", "2014-07-31"), _INTU),
                 ("2016-09-01", "10-K", _FY2015, _LATER))["cost_of_revenue"] == 139.0e6


def test_a_report_whose_gross_profit_shows_otherwise_is_read_as_filed():
    # A later report whose gross profit is its revenue less the goods cost alone (AXON's shape) keeps its own figures
    # whatever an earlier report proved.
    own = {**_LATER, "GrossProfit": 4192.0e6 - 139.0e6}
    assert _year(("2015-09-01", "10-K", _FY2015, _INTU),
                 ("2016-09-01", "10-K", _FY2015, own))["cost_of_revenue"] == 139.0e6


def test_a_report_whose_revenue_holds_other_lines_reads_a_proven_sum():
    # RTX's 10-K of 2010 gives FY2008's Revenues with its other income, which its goods and services revenue don't
    # make; the same two cost lines proved by an earlier filing are its cost of revenue all the same.
    own = {**_INTU, "SalesRevenueNet": 4300.0e6}
    assert _year(("2015-09-01", "10-K", _FY2015, _INTU),
                 ("2016-09-01", "10-K", _FY2015, own))["cost_of_revenue"] == pytest.approx(695.0e6)
    assert _year(("2015-09-01", "10-K", _FY2015, own),
                 ("2016-09-01", "10-K", _FY2015, own))["cost_of_revenue"] == 139.0e6  # no proof: as filed


def test_an_earlier_report_reads_no_later_reports_proof():
    # The 10-K of 2015 proves nothing for FY2015; the 10-K of 2016 does. The record reads the later report's sum, but
    # the 10-K of 2015's own view (vintage, as of its day) keeps its figure as filed: no look-ahead.
    facts = _facts(("2015-09-01", "10-K", _FY2015, _LATER), ("2016-09-01", "10-K", _FY2015, _INTU))
    assert XBRLParser().extract_annual_financials(facts)["2015"]["cost_of_revenue"] == pytest.approx(695.0e6)
    vintages = XBRLParser().extract_annual_vintages(facts)["2015"]
    assert vintages["2015-09-01"]["cost_of_revenue"] == 139.0e6
    assert vintages["2016-09-01"]["cost_of_revenue"] == pytest.approx(695.0e6)
    summed = _cost_parts_summed(facts["facts"]["us-gaap"])["CostOfGoodsSold"]["units"]["USD"]
    assert {e["accn"]: e["val"] for e in summed} == {"2015-09-01": 139.0e6, "2016-09-01": pytest.approx(695.0e6)}


def test_a_proof_filed_the_same_day_counts():
    us_gaap = _facts(("2015-09-01", "10-K", _FY2015, _INTU), ("2015-09-01", "10-K", _FY2015, _LATER))["facts"][
        "us-gaap"]
    for tag in us_gaap:   # two filings of one day: the second without the proof
        units = us_gaap[tag]["units"]["USD"]
        if len(units) == 2:
            units[1] = {**units[1], "accn": "0000000000-15-000002"}
    summed = _cost_parts_summed(us_gaap)
    assert [e["val"] for e in summed["CostOfServices"]["units"]["USD"]] == [pytest.approx(695.0e6)] * 2


def test_a_first_quarter_a_10k_repeats_is_on_the_basis_of_the_half_year():
    # FISV (BUG-432): its 10-Q of 2014-04-30 proves Q1 2014's 180M + 541M (goods 207M + services 1,027M revenue make
    # its 1,234M); its 10-Ks of 2015 and 2016 repeat the 180M and 541M with no revenue parts, and the latest report of
    # the quarter is the 10-K of 2016. The 10-Q of 2014-07-30 proves the half-year's 351M + 1,073M. Q2 read 1,424M
    # less a goods-only 180M, 1,244M on revenue of 1,253M.
    q1, h1 = ("2014-01-01", "2014-03-31"), ("2014-01-01", "2014-06-30")
    q1_10q = {"Revenues": 1234.0e6, "SalesRevenueGoodsNet": 207.0e6, "SalesRevenueServicesNet": 1027.0e6,
              "CostOfGoodsSold": 180.0e6, "CostOfServices": 541.0e6}
    q1_10k = {"Revenues": 1234.0e6, "CostOfGoodsSold": 180.0e6, "CostOfServices": 541.0e6}
    h1_10q = {"Revenues": 2487.0e6, "SalesRevenueGoodsNet": 409.0e6, "SalesRevenueServicesNet": 2078.0e6,
              "CostOfGoodsSold": 351.0e6, "CostOfServices": 1073.0e6}
    facts = _facts(("2014-04-30", "10-Q", q1, q1_10q), ("2014-07-30", "10-Q", h1, h1_10q),
                   ("2015-02-20", "10-K", q1, q1_10k), ("2016-02-19", "10-K", q1, q1_10k))
    quarters = XBRLParser().extract_quarterly_financials(facts)
    assert quarters["2014-03-31"]["cost_of_revenue"] == pytest.approx(721.0e6)
    assert quarters["2014-06-30"]["cost_of_revenue"] == pytest.approx(703.0e6)  # 1,424M less 721M


# RTX's 2009 in $M (BUG-438): its 10-Q of 2010-04-26 proves Q1 2009's 6,756 + 2,351 (goods 10,150 and services 2,099
# revenue make its 12,249); its 10-Q of 2010-07-26 gives the half year's 13,867 + 4,841 beside Revenues of 25,445 with
# its other income, which its revenue parts (20,000 + 4,390) don't make, and no filing proves the half year itself.
_RTX_Q1, _RTX_H1 = ("2009-01-01", "2009-03-31"), ("2009-01-01", "2009-06-30")
_RTX_Q1_10Q = {"Revenues": 12249.0e6, "SalesRevenueGoodsNet": 10150.0e6, "SalesRevenueServicesNet": 2099.0e6,
               "CostOfGoodsSold": 6756.0e6, "CostOfServices": 2351.0e6}
_RTX_H1_10Q = {"Revenues": 25445.0e6, "SalesRevenueGoodsNet": 20000.0e6, "SalesRevenueServicesNet": 4390.0e6,
               "CostOfGoodsSold": 13867.0e6, "CostOfServices": 4841.0e6}


def _costs(facts, accn):
    return [e["val"] for e in _cost_parts_summed(facts["facts"]["us-gaap"])["CostOfGoodsSold"]["units"]["USD"]
            if e["accn"] == accn]


def test_a_year_to_date_period_no_filing_proves_reads_the_sum_a_rung_of_its_year_proved():
    facts = _facts(("2010-04-26", "10-Q", _RTX_Q1, _RTX_Q1_10Q), ("2010-07-26", "10-Q", _RTX_H1, _RTX_H1_10Q))
    assert _costs(facts, "2010-07-26") == [pytest.approx(18708.0e6)]  # not the goods cost alone, 13,867
    quarters = XBRLParser().extract_quarterly_financials(facts)
    assert quarters["2009-06-30"]["cost_of_revenue"] == pytest.approx(9601.0e6)  # 18,708 less 9,107, one basis


def test_a_proof_of_its_year_filed_after_it_counts_for_nothing():
    # the half year filed first, the first quarter's proof after it: the half year's own day knew no proof
    facts = _facts(("2010-07-26", "10-Q", _RTX_H1, _RTX_H1_10Q), ("2010-10-25", "10-Q", _RTX_Q1, _RTX_Q1_10Q))
    assert _costs(facts, "2010-07-26") == [13867.0e6]


def test_a_proof_of_another_year_counts_for_nothing():
    facts = _facts(("2010-04-26", "10-Q", ("2010-01-01", "2010-03-31"), _RTX_Q1_10Q),
                   ("2010-07-26", "10-Q", _RTX_H1, _RTX_H1_10Q))
    assert _costs(facts, "2010-07-26") == [13867.0e6]


def test_a_period_proved_with_another_sum_is_read_as_filed_whatever_its_year_proved():
    # the half year's own proof, of another sum, decides (BUG-432), not the first quarter's
    h1_proved = {"Revenues": 24000.0e6, "SalesRevenueGoodsNet": 20000.0e6, "SalesRevenueServicesNet": 4000.0e6,
                 "CostOfGoodsSold": 12000.0e6, "CostOfServices": 4000.0e6}
    facts = _facts(("2010-04-26", "10-Q", _RTX_Q1, _RTX_Q1_10Q), ("2010-05-01", "10-Q", _RTX_H1, h1_proved),
                   ("2010-07-26", "10-Q", _RTX_H1, _RTX_H1_10Q))
    assert _costs(facts, "2010-07-26") == [13867.0e6]
    # a proof of the same period filed the same day decides too
    same_day = _facts(("2010-04-26", "10-Q", _RTX_Q1, _RTX_Q1_10Q), ("2010-07-26", "10-Q", _RTX_H1, h1_proved),
                      ("2010-07-26", "10-Q", _RTX_H1, _RTX_H1_10Q))
    for body in same_day["facts"]["us-gaap"].values():  # two filings of one day: the second without the proof
        units = body["units"]["USD"]
        units[-1] = {**units[-1], "accn": "0000000000-10-000002"}
    assert _costs(same_day, "0000000000-10-000002") == [13867.0e6]


def test_parts_of_zero_prove_nothing():
    # BKR's 10-Q of 2017-07-28 tags the half year's parts and revenue as 0 (0 + 0 makes 0); its 10-Q of 2018-07-30
    # gives the half year's 3,790 + 1,064 with no revenue parts; its 10-Q of 2018-04-27 proved Q1 2017's 1,846 + 532
    q1, h1 = ("2017-01-01", "2017-03-31"), ("2017-01-01", "2017-06-30")
    zeros = {"Revenues": 0.0, "SalesRevenueGoodsNet": 0.0, "SalesRevenueServicesNet": 0.0,
             "CostOfGoodsSold": 0.0, "CostOfServices": 0.0}
    q1_proved = {"Revenues": 3064.0e6, "SalesRevenueGoodsNet": 2000.0e6, "SalesRevenueServicesNet": 1064.0e6,
                 "CostOfGoodsSold": 1846.0e6, "CostOfServices": 532.0e6}
    later = {"Revenues": 6079.0e6, "CostOfGoodsSold": 3790.0e6, "CostOfServices": 1064.0e6}
    facts = _facts(("2017-07-28", "10-Q", h1, zeros), ("2018-04-27", "10-Q", q1, q1_proved),
                   ("2018-07-30", "10-Q", h1, later))
    assert _costs(facts, "2018-07-30") == [pytest.approx(4854.0e6)]
    # with no other proof of its year the zeros leave it as filed
    assert _costs(_facts(("2017-07-28", "10-Q", h1, zeros), ("2018-07-30", "10-Q", h1, later)), "2018-07-30") == \
        [3790.0e6]


def test_the_quarters_and_each_filings_view_read_the_sum():
    nine = {"SalesRevenueNet": 3000.0e6, "SalesRevenueGoodsNet": 900.0e6, "SalesRevenueServicesNet": 2100.0e6,
            "CostOfGoodsSold": 100.0e6, "CostOfServices": 400.0e6}
    facts = _facts(("2015-05-22", "10-Q", ("2014-08-01", "2015-04-30"), nine),
                   ("2015-09-01", "10-K", _FY2015, _INTU))
    quarter = XBRLParser().extract_quarterly_financials(facts)["2015-07-31"]
    assert quarter["cost_of_revenue"] == pytest.approx(195.0e6)  # 695M less 500M, not 139M less 100M
    assert XBRLParser().extract_annual_vintages(facts)["2015"]["2015-09-01"]["cost_of_revenue"] == \
        pytest.approx(695.0e6)
    rows = {(r["fiscal_year"], r["known_from"]): r for r in build_snapshots(XBRLParser(), facts, ticker="INTU",
                                                                             years_back=None).rows}
    assert rows[(2015, "2015-09-01")]["cost_of_revenue"] == pytest.approx(695.0e6)


def test_both_parts_carry_the_sum_and_a_filing_with_a_whole_keeps_its_facts():
    # Both parts hold the sum, so the filing gives one cost figure for the period, as the other cost rules read it.
    us_gaap = _facts(("2015-09-01", "10-K", _FY2015, _INTU))["facts"]["us-gaap"]
    summed = _cost_parts_summed(us_gaap)
    assert [summed[tag]["units"]["USD"][0]["val"] for tag in ("CostOfGoodsSold", "CostOfServices")] == [695.0e6] * 2
    with_whole = _facts(("2015-09-01", "10-K", _FY2015, {**_INTU, "CostOfRevenue": 725.0e6}))["facts"]["us-gaap"]
    assert _cost_parts_summed(with_whole) is with_whole


SUMMED = "derived:cost_parts_summed"


def test_a_summed_cost_names_itself_in_its_source_tag_not_the_cost_of_goods_alone():
    # BUG-435: the sum took the tag of the goods and was counted reported.
    year = _year(("2015-09-01", "10-K", _FY2015, _INTU))
    assert year["_source_tags"]["cost_of_revenue"] == SUMMED
    view = XBRLParser().extract_annual_vintages(_facts(("2015-09-01", "10-K", _FY2015, _INTU)))["2015"]["2015-09-01"]
    assert view["_source_tags"]["cost_of_revenue"] == SUMMED


@pytest.mark.parametrize("tagged,tag", [
    ({k: v for k, v in _INTU.items() if k != "CostOfGoodsSold"}, "CostOfServices"),          # one part alone
    ({**_INTU, "CostOfRevenue": 720.0e6}, "CostOfRevenue"),                                  # a whole tagged
    ({k: v for k, v in _INTU.items() if k != "SalesRevenueServicesNet"}, "CostOfGoodsSold"),  # no proof: as filed
])
def test_a_cost_read_as_filed_keeps_its_tag(tagged, tag):
    assert _year(("2015-09-01", "10-K", _FY2015, tagged))["_source_tags"]["cost_of_revenue"] == tag


def test_a_quarter_of_summed_costs_is_a_year_to_date_difference_already():
    nine = {"SalesRevenueNet": 3000.0e6, "SalesRevenueGoodsNet": 900.0e6, "SalesRevenueServicesNet": 2100.0e6,
            "CostOfGoodsSold": 100.0e6, "CostOfServices": 400.0e6}
    facts = _facts(("2015-05-22", "10-Q", ("2014-08-01", "2015-04-30"), nine), ("2015-09-01", "10-K", _FY2015, _INTU))
    quarter = XBRLParser().extract_quarterly_financials(facts)["2015-07-31"]
    assert quarter["_source_tags"]["cost_of_revenue"] == "derived:ytd_diff"


def test_coverage_counts_a_summed_cost_derived_and_a_reported_one_reported():
    from src.analysis.coverage import DERIVED, REPORTED, analyze
    summed = analyze("INTU", _facts(("2015-09-01", "10-K", _FY2015, _INTU)), None)
    assert summed.status["cost_of_revenue"] == DERIVED
    whole = analyze("INTU", _facts(("2015-09-01", "10-K", _FY2015, {**_INTU, "CostOfRevenue": 720.0e6})), None)
    assert whole.status["cost_of_revenue"] == REPORTED


def test_a_later_filings_single_part_over_a_summed_figure_is_not_named_a_sum():
    # The 10-K of 2016 repeats FY2015's cost of goods alone, 695M, and is read as filed over the 2015 10-K's sum.
    later = {"CostOfGoodsSold": 695.0e6}
    year = _year(("2015-09-01", "10-K", _FY2015, _INTU), ("2016-09-01", "10-K", _FY2015, later))
    assert year["cost_of_revenue"] == pytest.approx(695.0e6)
    assert year["_source_filings"]["cost_of_revenue"]["accn"] == "2016-09-01"
    assert year["_source_tags"]["cost_of_revenue"] == "CostOfGoodsSold"


def test_a_figure_that_isnt_the_summed_facts_isnt_named_a_sum():
    # A repair or another filing's figure under the tag, for a period whose end a summed fact shares.
    from src.parsers.xbrl_parser import _mark_summed_costs
    us_gaap = _cost_parts_summed(_facts(("2015-09-01", "10-K", _FY2015, _INTU))["facts"]["us-gaap"])
    mine = {"period_end": "2015-07-31", "cost_of_revenue": 695.0e6,
            "_source_tags": {"cost_of_revenue": "CostOfGoodsSold"}}
    other = {"period_end": "2015-07-31", "cost_of_revenue": 700.0e6,
            "_source_tags": {"cost_of_revenue": "CostOfGoodsSold"}}
    _mark_summed_costs(us_gaap, [mine, other])
    assert mine["_source_tags"]["cost_of_revenue"] == SUMMED
    assert other["_source_tags"]["cost_of_revenue"] == "CostOfGoodsSold"


def test_a_first_quarter_read_from_its_own_summed_figure_names_the_sum():
    # BUG-440: a year with only its first 10-Q filed (VZ's 2018-03-31, 13.255B, and six others): the lone rung's
    # 3-month figure is the summed cost (100M + 400M), and its tag said the cost of goods alone.
    q1 = {"SalesRevenueNet": 1000.0e6, "SalesRevenueGoodsNet": 300.0e6, "SalesRevenueServicesNet": 700.0e6,
          "CostOfGoodsSold": 100.0e6, "CostOfServices": 400.0e6}
    facts = _facts(("2015-09-01", "10-K", _FY2015, _INTU), ("2015-11-20", "10-Q", ("2015-08-01", "2015-10-31"), q1))
    facts["facts"]["us-gaap"]["Assets"] = {"units": {"USD": [usd(5000.0e6, None, "2015-10-31", fy=2016, fp="Q1",
                                                                  form="10-Q", filed="2015-11-20")]}}
    quarter = XBRLParser().extract_quarterly_financials(facts)["2015-10-31"]
    assert quarter["cost_of_revenue"] == pytest.approx(500.0e6)
    assert quarter["_source_tags"]["cost_of_revenue"] == SUMMED


def test_a_summed_fact_of_another_period_with_the_same_figure_names_no_sum():
    # The same filing's summed fact for FY2015, 695M, doesn't name FY2016's 695M of the cost of goods a sum.
    from src.parsers.xbrl_parser import _mark_summed_costs
    us_gaap = _cost_parts_summed(_facts(("2015-09-01", "10-K", _FY2015, _INTU))["facts"]["us-gaap"])
    later = {"period_end": "2016-07-31", "cost_of_revenue": 695.0e6,
             "_source_tags": {"cost_of_revenue": "CostOfGoodsSold"}}
    _mark_summed_costs(us_gaap, [later])
    assert later["_source_tags"]["cost_of_revenue"] == "CostOfGoodsSold"


def test_a_summed_figure_a_repair_puts_back_is_named_a_sum():
    # The 10-K of 2016 tags FY2015's cost of goods alone at 1,000 times the 2015 10-K's sum (a scale error); the
    # years around side with the sum, which is put back, and named a sum: marked after the repair, not before it.
    year = _year(("2014-09-01", "10-K", ("2013-08-01", "2014-07-31"), {"CostOfGoodsSold": 600.0e6}),
                 ("2015-09-01", "10-K", _FY2015, _INTU),
                 ("2016-09-01", "10-K", _FY2015, {"CostOfGoodsSold": 695.0e9}),
                 ("2016-09-01", "10-K", ("2015-08-01", "2016-07-31"), {"CostOfGoodsSold": 750.0e6}))
    assert year["cost_of_revenue"] == pytest.approx(695.0e6)
    assert [r["kind"] for r in year["_repairs"]] == ["scale x10^3"]
    assert year["_source_tags"]["cost_of_revenue"] == SUMMED
