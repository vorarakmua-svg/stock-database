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
