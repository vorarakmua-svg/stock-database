"""A year's identity figures read from filings on one basis (BUG-062, BUG-394, BUG-396): cost of revenue and gross
profit only from a filing whose revenue for the year is the record's, liabilities, equity and the non-controlling
interests only from one whose assets are."""

from src.parsers.annual_record import build_annual_record
from src.parsers.annual_snapshots import build_snapshots
from src.parsers.xbrl_parser import XBRLParser
from tests.conftest import usd

_CONTRACT = "RevenueFromContractWithCustomerExcludingAssessedTax"


def _facts(*filings):
    """Companyfacts of 10-Ks, each (filed, {tag: {end: value}}): a value is a year's flow to *end* where its tag is an
    income-statement one, else a balance at *end*; every filing's accession is its filing day."""
    flows = {"Revenues", _CONTRACT, "CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "CostOfServices",
             "GrossProfit", "OperatingIncomeLoss"}
    us_gaap = {}
    for filed, tagged in filings:
        for tag, by_end in tagged.items():
            for end, value in by_end.items():
                start = f"{int(end[:4]) - 1}{end[4:]}" if tag in flows else None
                entry = usd(value, start, end, fy=int(filed[:4]), form="10-K", filed=filed)
                us_gaap.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(entry)
    return {"facts": {"us-gaap": us_gaap}}


def _record(*filings):
    return XBRLParser().extract_annual_financials(_facts(*filings))


def _source(period, key):
    return period["_source_filings"][key]["filed"]


# MSFT: its FY2017 10-K gives the balance sheet at 2016-06-30, its FY2018 10-K only the equity, restated for ASC 606
# (the opening balance of its equity statement), beside its own balance sheet at 2017-06-30.
_MSFT_2017 = ("2017-08-02", {"Assets": {"2016-06-30": 193.468e9, "2017-06-30": 241.086e9},
                             "Liabilities": {"2016-06-30": 121.471e9, "2017-06-30": 168.692e9},
                             "StockholdersEquity": {"2016-06-30": 71.997e9, "2017-06-30": 72.394e9}})
_MSFT_2018 = ("2018-08-03", {"Assets": {"2017-06-30": 250.312e9, "2018-06-30": 258.848e9},
                             "Liabilities": {"2017-06-30": 162.601e9, "2018-06-30": 176.130e9},
                             "StockholdersEquity": {"2016-06-30": 83.090e9, "2017-06-30": 87.711e9,
                                                    "2018-06-30": 82.718e9}})


def test_equity_is_read_from_a_filing_that_gives_the_years_assets():
    year = _record(_MSFT_2017, _MSFT_2018)["2016"]
    assert (year["total_assets"], year["total_liabilities"], year["total_equity"]) == (193.468e9, 121.471e9, 71.997e9)
    assert _source(year, "total_equity") == "2017-08-02"
    assert year["total_assets"] == year["total_liabilities"] + year["total_equity"]


def test_a_year_its_latest_filing_gives_whole_reads_it_whole():
    # The FY2018 10-K's restated balance sheet at 2017-06-30 is read whole, its equity with its assets.
    year = _record(_MSFT_2017, _MSFT_2018)["2017"]
    assert (year["total_assets"], year["total_liabilities"], year["total_equity"]) == (250.312e9, 162.601e9, 87.711e9)
    assert {_source(year, k) for k in ("total_assets", "total_liabilities", "total_equity")} == {"2018-08-03"}


def test_the_same_figure_in_a_filing_that_gives_no_assets_stays_as_read():
    # A later equity statement repeats the year's equity as its balance sheet gave it: the figure and its filing stay.
    later = ("2019-08-01", {"StockholdersEquity": {"2017-06-30": 87.711e9}})
    year = _record(_MSFT_2017, _MSFT_2018, later)["2017"]
    assert year["total_equity"] == 87.711e9
    assert _source(year, "total_equity") == "2019-08-01"


def test_a_figure_that_agrees_but_for_rounding_stays_as_read():
    # A later equity statement gives the year's equity rounded otherwise: it stays, with its filing.
    later = ("2019-08-01", {"StockholdersEquity": {"2017-06-30": 87.75e9}})
    year = _record(_MSFT_2017, _MSFT_2018, later)["2017"]
    assert (year["total_equity"], _source(year, "total_equity")) == (87.75e9, "2019-08-01")
    # Further from it than rounding, the balance sheet's figure is read.
    later = ("2019-08-01", {"StockholdersEquity": {"2017-06-30": 88.2e9}})
    year = _record(_MSFT_2017, _MSFT_2018, later)["2017"]
    assert (year["total_equity"], _source(year, "total_equity")) == (87.711e9, "2018-08-03")


def test_a_year_no_filing_gives_assets_for_reads_its_equity_as_before():
    year = _record(("2017-08-02", {"StockholdersEquity": {"2015-06-30": 80.083e9}}),
                   ("2018-08-03", {"StockholdersEquity": {"2015-06-30": 80.5e9}}))["2015"]
    assert year["total_equity"] == 80.5e9


def test_assets_that_agree_within_rounding_are_one_basis():
    # YUM's 2016 10-K gives assets of 8.075B at 2015-12-26 with its equity, its 2017 10-K 8.061B and no parent equity.
    year = _record(("2016-02-16", {"Assets": {"2015-12-26": 8.075e9}, "StockholdersEquity": {"2015-12-26": 0.911e9}}),
                   ("2017-02-22", {"Assets": {"2015-12-26": 8.061e9}}))["2015"]
    assert (year["total_assets"], year["total_equity"]) == (8.061e9, 0.911e9)


def test_assets_further_apart_are_another_basis():
    year = _record(("2016-02-16", {"Assets": {"2015-12-26": 8.2e9}, "StockholdersEquity": {"2015-12-26": 0.911e9}}),
                   ("2017-02-22", {"Assets": {"2015-12-26": 8.061e9}, "Liabilities": {"2015-12-26": 7.086e9}}))["2015"]
    assert (year["total_assets"], year["total_liabilities"]) == (8.061e9, 7.086e9)
    assert "total_equity" not in year


# UPS: its 10-K of 2016 gives FY2013's assets alone (35.553B), restated, its 10-K of 2015 the balance sheet's
# 36.212B with the year's equity and non-controlling interests.
_UPS = (("2015-02-27", {"Assets": {"2013-12-31": 36.212e9}, "StockholdersEquity": {"2013-12-31": 6.474e9},
                        "MinorityInterest": {"2013-12-31": 0.014e9}}),
        ("2016-02-25", {"Assets": {"2013-12-31": 35.553e9}}))


def test_assets_are_read_from_a_filing_that_gives_the_rest_of_the_balance_sheet():
    year = _record(*_UPS)["2013"]
    assert (year["total_assets"], year["total_equity"], year["minority_interest"]) == (36.212e9, 6.474e9, 0.014e9)
    assert _source(year, "total_assets") == "2015-02-27"


def test_assets_no_filing_gives_with_the_rest_are_read_as_before():
    year = _record(("2015-02-27", {"Assets": {"2013-12-31": 36.212e9}}),
                   ("2016-02-25", {"Assets": {"2013-12-31": 35.553e9}}))["2013"]
    assert year["total_assets"] == 35.553e9


def test_revenue_is_read_as_every_field_is():
    # Unlike assets, revenue stays the restating filing's though it gives no cost of revenue (YUM's, below).
    year = _record(*_YUM)["2015"]
    assert (year["revenue"], _source(year, "revenue")) == (6.418e9, "2018-02-22")


def test_liabilities_and_the_interests_are_read_with_the_assets_too():
    year = _record(("2017-02-01", {"Assets": {"2016-12-31": 100.0e9}, "Liabilities": {"2016-12-31": 60.0e9},
                                   "MinorityInterest": {"2016-12-31": 5.0e9},
                                   "StockholdersEquity": {"2016-12-31": 35.0e9}}),
                   ("2018-02-01", {"Liabilities": {"2016-12-31": 64.0e9}, "MinorityInterest": {"2016-12-31": 6.0e9}}))
    year = year["2016"]
    assert (year["total_liabilities"], year["minority_interest"]) == (60.0e9, 5.0e9)


# SNPS: its 10-Ks of 2022 and 2023 give FY2022 revenue of 5.082B (under `Revenues`, then contract revenue), its 10-K of
# 2024 4.616B restated for a business sold, with its own cost of revenue and gross profit.
_SNPS = (("2022-12-12", {"Revenues": {"2022-10-31": 5.081542e9}, "CostOfRevenue": {"2022-10-31": 1.063697e9},
                         "GrossProfit": {"2022-10-31": 4.017845e9}}),
         ("2023-12-12", {_CONTRACT: {"2022-10-31": 5.081542e9}, "CostOfRevenue": {"2022-10-31": 1.063697e9},
                         "GrossProfit": {"2022-10-31": 4.017845e9}}),
         ("2024-12-19", {_CONTRACT: {"2022-10-31": 4.615714e9}, "CostOfRevenue": {"2022-10-31": 0.898013e9},
                         "GrossProfit": {"2022-10-31": 3.717701e9}}))


def test_cost_of_revenue_and_gross_profit_are_read_with_the_years_revenue():
    year = _record(*_SNPS)["2022"]
    assert (year["revenue"], year["cost_of_revenue"], year["gross_profit"]) == (5.081542e9, 1.063697e9, 4.017845e9)
    assert _source(year, "cost_of_revenue") == _source(year, "gross_profit") == "2023-12-12"


def test_among_the_filings_on_the_revenues_basis_the_tag_order_decides():
    # MSFT's FY2017 10-K gives FY2016 cost of revenue as `CostOfRevenue`, its FY2018 10-K, which restates revenue, as
    # `CostOfGoodsAndServicesSold` beside a `CostOfServices` part: the cost is read from the restating filing's
    # first-ranked tag.
    year = _record(("2017-08-02", {"Revenues": {"2016-06-30": 85.320e9}, "CostOfRevenue": {"2016-06-30": 32.780e9}}),
                   ("2018-08-03", {"Revenues": {"2016-06-30": 91.154e9},
                                   "CostOfGoodsAndServicesSold": {"2016-06-30": 33.1e9},
                                   "CostOfServices": {"2016-06-30": 12.0e9}}))["2016"]
    assert year["revenue"] == 91.154e9
    assert (year["cost_of_revenue"], year["_source_tags"]["cost_of_revenue"]) == (33.1e9, "CostOfGoodsAndServicesSold")


def test_a_restatement_of_the_whole_statement_is_read_whole():
    year = _record(("2023-02-01", {"Revenues": {"2022-12-31": 10.0e9}, "CostOfRevenue": {"2022-12-31": 6.0e9},
                                   "GrossProfit": {"2022-12-31": 4.0e9}}),
                   ("2024-02-01", {"Revenues": {"2022-12-31": 9.0e9}, "CostOfRevenue": {"2022-12-31": 5.5e9},
                                   "GrossProfit": {"2022-12-31": 3.5e9}}))["2022"]
    assert (year["revenue"], year["cost_of_revenue"], year["gross_profit"]) == (9.0e9, 5.5e9, 3.5e9)


# YUM: its 2016 10-K gives FY2015 revenue of 13.105B and cost of revenue of 9.359B, its 2018 10-K revenue restated
# after the Yum China spin-off (6.418B) and no cost of revenue.
_YUM = (("2016-02-16", {"Revenues": {"2015-12-26": 13.105e9}, "CostOfGoodsSold": {"2015-12-26": 9.359e9}}),
        ("2018-02-22", {"Revenues": {"2015-12-26": 6.418e9}, "OperatingIncomeLoss": {"2015-12-26": 1.434e9}}))


def test_no_cost_of_revenue_where_no_filing_gives_one_with_the_years_revenue():
    record = build_annual_record(XBRLParser(), _facts(*_YUM), ticker="YUM", years_back=None)
    year = record.periods["2015"]
    assert year["revenue"] == 6.418e9
    assert year.get("cost_of_revenue") is None and year.get("gross_profit") is None


# Equity of 80B for FY2016 in a 2018 10-K, 80,000B (a scale error) in a 2019 10-K, beside 78B and 82B for the years
# around it: the 80B is put back (BUG-061).
_EQUITY = (("2017-02-01", {"StockholdersEquity": {"2015-12-31": 78.0e9}}),
           ("2018-02-01", {"StockholdersEquity": {"2016-12-31": 80.0e9, "2017-12-31": 82.0e9}}),
           ("2019-02-01", {"StockholdersEquity": {"2016-12-31": 80.0e12, "2017-12-31": 82.0e9}}))


def test_a_repair_of_a_figure_no_longer_read_is_no_longer_said():
    said = build_annual_record(XBRLParser(), _facts(*_EQUITY), ticker="X", years_back=None).warnings
    assert [w for w in said if "FY2016 total_equity" in w]
    # The 2017 10-K alone gives the year's assets, and no equity: the year has none, and no repair is said.
    assets = (("2017-02-01", {"Assets": {"2016-12-31": 200.0e9}}), ("2018-02-01", {"Assets": {"2017-12-31": 210.0e9}}))
    record = build_annual_record(XBRLParser(), _facts(*_EQUITY, *assets), ticker="X", years_back=None)
    assert "total_equity" not in record.periods["2016"]
    assert record.periods["2016"]["total_assets"] == 200.0e9  # read alone, as no filing gives it with the rest
    assert not [w for w in record.warnings if "total_equity" in w]


def test_each_snapshot_reads_the_identity_from_the_filings_known_that_day():
    snapshots = build_snapshots(XBRLParser(), _facts(_MSFT_2017, _MSFT_2018), ticker="MSFT", years_back=None)
    rows = {(row["fiscal_year"], row["known_from"]): row for row in snapshots.rows}
    assert rows[(2016, "2017-08-02")]["total_equity"] == 71.997e9
    # The FY2018 10-K changes nothing of FY2016 (its restated equity stands on no assets), so FY2016 gets no new row.
    assert (2016, "2018-08-03") not in rows
    latest = _record(_MSFT_2017, _MSFT_2018)["2016"]
    assert rows[(2016, "2017-08-02")]["total_equity"] == latest["total_equity"]


# BUG-402: FY2016 revenue 100B and cost of revenue 60B in the 10-Ks of 2017 and 2018; the 10-K of 2019 restates the
# year's revenue to 95B (a sale) and tags its cost at 60,000B (a scale error), beside costs of 54B, 66B and 72B for
# the years around it. The 60B is put back (BUG-061), and the restating 10-K's figure is that error.
_TYPO = (("2017-02-01", {"Revenues": {"2015-12-31": 90.0e9, "2016-12-31": 100.0e9},
                         "CostOfRevenue": {"2015-12-31": 54.0e9, "2016-12-31": 60.0e9}}),
         ("2018-02-01", {"Revenues": {"2016-12-31": 100.0e9, "2017-12-31": 110.0e9},
                         "CostOfRevenue": {"2016-12-31": 60.0e9, "2017-12-31": 66.0e9}}),
         ("2019-02-01", {"Revenues": {"2016-12-31": 95.0e9, "2017-12-31": 110.0e9, "2018-12-31": 120.0e9},
                         "CostOfRevenue": {"2016-12-31": 60.0e12, "2017-12-31": 66.0e9, "2018-12-31": 72.0e9}}))


def _typo(tag):
    return tuple((filed, {(tag if t == "CostOfRevenue" else t): v for t, v in tagged.items()})
                 for filed, tagged in _TYPO)


def test_a_repair_stays_where_the_filing_with_the_error_restated_the_lead():
    record = build_annual_record(XBRLParser(), _facts(*_TYPO), ticker="X", years_back=None)
    year = record.periods["2016"]
    assert (year["revenue"], year["cost_of_revenue"]) == (95.0e9, 60.0e9)
    assert _source(year, "cost_of_revenue") == "2018-02-01"
    assert [w for w in record.warnings if "FY2016 cost_of_revenue" in w]


def test_a_gross_profit_repair_stays_likewise():
    year = _record(*_typo("GrossProfit"))["2016"]
    assert year["gross_profit"] == 60.0e9


def test_a_repaired_figure_the_restating_filing_gives_otherwise_is_read_from_it():
    # The 10-K of 2019 gives FY2016 revenue of 100B and its cost at 60,000B; the 10-K of 2020 restates the revenue
    # (95B) with a cost of 57B under another tag. The 60B put back stands on no filing of the year's revenue: the
    # restating filing's 57B is read, and the repair is no longer said.
    filings = [(filed, {t: dict(v) for t, v in tagged.items()}) for filed, tagged in _TYPO]
    filings[2][1]["Revenues"]["2016-12-31"] = 100.0e9
    filings.append(("2020-02-01", {"Revenues": {"2016-12-31": 95.0e9, "2017-12-31": 110.0e9},
                                   "CostOfGoodsAndServicesSold": {"2016-12-31": 57.0e9}}))
    record = build_annual_record(XBRLParser(), _facts(*filings), ticker="X", years_back=None)
    year = record.periods["2016"]
    assert (year["revenue"], year["cost_of_revenue"], _source(year, "cost_of_revenue")) == (95.0e9, 57.0e9,
                                                                                            "2020-02-01")
    assert not [w for w in record.warnings if "FY2016 cost_of_revenue" in w]


def test_each_repair_keeps_its_own_field():
    # The restating 10-K tags both cost and gross profit 1,000 times over: each is put back, and stays.
    both = [(filed, {**tagged, "GrossProfit": {end: value * 2 / 3 for end, value in tagged["CostOfRevenue"].items()}})
            for filed, tagged in _TYPO]
    year = _record(*both)["2016"]
    assert (year["cost_of_revenue"], year["gross_profit"]) == (60.0e9, 40.0e9)


def test_a_balance_sheet_repair_stays_where_the_filing_with_the_error_restated_the_assets():
    sheet = (("2017-02-01", {"Assets": {"2015-12-31": 190.0e9, "2016-12-31": 200.0e9},
                             "Liabilities": {"2015-12-31": 115.0e9, "2016-12-31": 120.0e9}}),
             ("2018-02-01", {"Assets": {"2016-12-31": 200.0e9, "2017-12-31": 210.0e9},
                             "Liabilities": {"2016-12-31": 120.0e9, "2017-12-31": 125.0e9}}),
             ("2019-02-01", {"Assets": {"2016-12-31": 190.0e9, "2017-12-31": 210.0e9, "2018-12-31": 220.0e9},
                             "Liabilities": {"2016-12-31": 120.0e12, "2017-12-31": 125.0e9,
                                             "2018-12-31": 130.0e9}}))
    record = build_annual_record(XBRLParser(), _facts(*sheet), ticker="X", years_back=None)
    year = record.periods["2016"]
    assert (year["total_assets"], year["total_liabilities"]) == (190.0e9, 120.0e9)
    assert [w for w in record.warnings if "FY2016 total_liabilities" in w]


def test_the_fourth_quarter_reads_the_repair_too():
    facts = _facts(*_TYPO)
    us_gaap = facts["facts"]["us-gaap"]
    for quarter, end in enumerate(("2016-03-31", "2016-06-30", "2016-09-30"), 1):  # the 10-Qs' year to date
        for tag, value in (("Revenues", 25.0e9), ("CostOfRevenue", 15.0e9)):
            us_gaap[tag]["units"]["USD"].append(usd(value * quarter, "2015-12-31", end, fy=2016, fp=f"Q{quarter}",
                                                    form="10-Q", filed=f"2016-{quarter * 3 + 1:02d}-30"))
    quarters = XBRLParser().extract_quarterly_financials(facts)
    assert quarters["2016-09-30"]["cost_of_revenue"] == 15.0e9
    assert quarters["2016-12-31"]["cost_of_revenue"] == 15.0e9  # the year's 60B less the nine months' 45B


def test_a_figure_the_restating_filing_gives_otherwise_is_still_read_from_it():
    # The 2019 10-K's own FY2016 cost, 57B, no tagging error of the 60B: read with its revenue, the repair-free way.
    facts = [(filed, {t: dict(v) for t, v in tagged.items()}) for filed, tagged in _TYPO]
    facts[2][1]["CostOfRevenue"]["2016-12-31"] = 57.0e9
    year = _record(*facts)["2016"]
    assert (year["cost_of_revenue"], _source(year, "cost_of_revenue")) == (57.0e9, "2019-02-01")


# BUG-403: a year whose figures are read anew names a filing they come from.
def test_a_years_filing_is_one_its_figures_come_from():
    year = _record(_MSFT_2017, _MSFT_2018)["2016"]
    assert {_source(year, k) for k in ("total_assets", "total_liabilities", "total_equity")} == {"2017-08-02"}
    assert (year["filed_date"], year["form"]) == ("2017-08-02", "10-K")
    # A year the restating filing still gives figures for keeps naming it.
    year = _record(_MSFT_2017, _MSFT_2018)["2017"]
    assert (year["filed_date"], year["form"]) == ("2018-08-03", "10-K")
    assert _record(*_YUM)["2015"]["filed_date"] == "2018-02-22"
    # SNPS's FY2022: revenue from its 10-K of 2022, cost and gross profit from its 10-K of 2023: the later one.
    assert _record(*_SNPS)["2022"]["filed_date"] == "2023-12-12"
    # A year whose figure from the latest filing is dropped names the filing of those it keeps.
    assets = (("2017-02-01", {"Assets": {"2016-12-31": 200.0e9}}), ("2018-02-01", {"Assets": {"2017-12-31": 210.0e9}}))
    year = _record(*_EQUITY, *assets)["2016"]
    assert set(year["_source_filings"]) == {"total_assets"}
    assert year["filed_date"] == "2017-02-01"


def test_a_years_form_is_its_filings_too():
    # MSFT's FY2018 report as an amendment: FY2016 names its FY2017 10-K's day and form, not the amendment's.
    facts = _facts(_MSFT_2017, _MSFT_2018)
    for body in facts["facts"]["us-gaap"].values():
        for entry in body["units"]["USD"]:
            if entry["filed"] == "2018-08-03":
                entry["form"] = "10-K/A"
    year = XBRLParser().extract_annual_financials(facts)["2016"]
    assert (year["filed_date"], year["form"]) == ("2017-08-02", "10-K")
