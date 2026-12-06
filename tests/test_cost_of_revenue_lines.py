"""Cost of revenue with the direct cost lines a filing's income statement shows beside it (BUG-397, BUG-400): managed
care's medical costs and a lessor's direct costs of its leased property count in it where the filing's total costs
for the period hold them together with it."""

import pytest

from src.parsers.annual_record import build_annual_record
from src.parsers.xbrl_parser import XBRLParser, _filer_facts
from tests.conftest import usd

_NET = "PolicyholderBenefitsAndClaimsIncurredNet"
_HEALTH_CARE = "PolicyholderBenefitsAndClaimsIncurredHealthCare"
_LEASED = "DirectCostsOfLeasedAndRentedPropertyOrEquipment"
_PRETAX = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"


def _facts(tagged, filed="2026-03-02", start="2025-01-01", end="2025-12-31", form="10-K", fy=2025, fp="FY"):
    """Companyfacts of one filing tagging {tag: value} for one period; more filings with ``_more``."""
    return _more({"facts": {"us-gaap": {}}}, tagged, filed, start, end, form, fy, fp)


def _more(facts, tagged, filed, start="2025-01-01", end="2025-12-31", form="10-K", fy=2025, fp="FY"):
    us_gaap = facts["facts"]["us-gaap"]
    for tag, value in tagged.items():
        entry = usd(value, start, end, fy=fy, fp=fp, form=form, filed=filed)
        us_gaap.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(entry)
    return facts


def _year(facts, fy="2025"):
    return XBRLParser().extract_annual_financials(facts)[fy]


# UNH's 10-K for 2025: revenues 447.567B; costs: medical costs 313.995B, operating costs 59.592B, cost of products
# sold 50.655B, D&A 4.361B, total 428.603B; earnings from operations 18.964B.
_UNH = {"Revenues": 447.567e9, "CostOfGoodsAndServicesSold": 50.655e9, _NET: 313.995e9,
        "SellingGeneralAndAdministrativeExpense": 59.592e9, "CostsAndExpenses": 428.603e9,
        "OperatingIncomeLoss": 18.964e9}


def test_unhs_medical_costs_count_in_its_cost_of_revenue():
    year = build_annual_record(XBRLParser(), _facts(_UNH), ticker="UNH", years_back=None).periods["2025"]
    assert year["cost_of_revenue"] == pytest.approx(364.650e9)
    assert year["gross_profit"] == pytest.approx(82.917e9)  # 18.5%, where cost of products alone made 88.7%
    assert year["_source_tags"]["cost_of_revenue"] == "CostOfGoodsAndServicesSold"
    assert year["_source_filings"]["cost_of_revenue"]["accn"] == "2026-03-02"


def test_a_total_with_interest_proves_them_by_the_pretax_income():
    # ELV's 10-K for 2025: benefit expense 148.223B and cost of products sold 21.178B in its total benefits and expenses
    # of 192.415B (interest expense among them), its revenues 199.125B less it its income before taxes of 6.710B.
    elv = {"Revenues": 199.125e9, "CostOfGoodsAndServicesSold": 21.178e9, _NET: 148.223e9,
           "BenefitsLossesAndExpenses": 192.415e9, "OperatingIncomeLoss": 7.199e9, _PRETAX: 6.710e9}
    assert _year(_facts(elv))["cost_of_revenue"] == pytest.approx(169.401e9)


def test_medical_costs_under_the_health_care_tag_count():
    # CNC's 10-K for 2018 tags its medical costs as health care claims.
    cnc = {"Revenues": 60.116e9, "CostOfGoodsAndServicesSold": 2.386e9, _HEALTH_CARE: 46.057e9,
           "CostsAndExpenses": 58.658e9, "OperatingIncomeLoss": 1.458e9}
    year = _year(_facts(cnc, filed="2019-02-19", start="2018-01-01", end="2018-12-31", fy=2018), "2018")
    assert year["cost_of_revenue"] == pytest.approx(48.443e9)


def test_the_net_figure_counts_before_the_health_care_one():
    assert _year(_facts({**_UNH, _HEALTH_CARE: 300.0e9}))["cost_of_revenue"] == pytest.approx(364.650e9)


def test_a_lessors_direct_costs_count_in_its_cost_of_revenue():
    # BUG-400: CCI's 10-K for 2025 tags its services cost (0.113B) as cost of revenue, its site rental costs of
    # operations (0.992B) as direct costs of leased property, in its costs and expenses of 2.189B; revenues 4.264B,
    # operating income 2.075B.
    cci = {"Revenues": 4.264e9, "CostOfGoodsAndServicesSold": 0.113e9, _LEASED: 0.992e9,
           "CostsAndExpenses": 2.189e9, "OperatingIncomeLoss": 2.075e9}
    year = _year(_facts(cci, filed="2026-02-23"))
    assert year["cost_of_revenue"] == pytest.approx(1.105e9)


@pytest.mark.parametrize("tagged", [
    {k: v for k, v in _UNH.items() if k != "CostsAndExpenses"},             # no total costs to hold them
    {**_UNH, "CostOfGoodsAndServicesSold": 364.650e9},                       # a cost of revenue that holds them already
    {**_UNH, "OperatingIncomeLoss": 10.0e9},                                 # a total that isn't the statement's
    {k: v for k, v in _UNH.items() if k != "OperatingIncomeLoss"},          # nothing to show it is
    {**{k: v for k, v in _UNH.items() if k != _NET}, "PolicyholderBenefitsAndClaimsIncurredGross": 313.995e9},
    {**_UNH, "CostOfServices": 1.0e9},                                       # a second cost figure: which holds them?
    {**_UNH, _NET: -1.0e9},                                                  # a release: no cost to add
])
def test_medical_costs_the_statement_doesnt_show_beside_it_dont_count(tagged):
    assert _year(_facts(tagged))["cost_of_revenue"] == tagged.get("CostOfGoodsAndServicesSold")


def test_a_total_the_sum_makes_but_for_rounding_holds_it():
    # Total costs of the two alone, rounded 0.07% below their sum: they still hold it.
    unh = {**_UNH, "CostsAndExpenses": 364.4e9, "OperatingIncomeLoss": 83.167e9}
    assert _year(_facts(unh))["cost_of_revenue"] == pytest.approx(364.650e9)


def test_two_cost_figures_that_agree_are_one():
    assert _year(_facts({**_UNH, "CostOfGoodsSold": 50.655e9}))["cost_of_revenue"] == pytest.approx(364.650e9)


def test_medical_costs_of_another_filing_or_period_dont_count():
    unh = {k: v for k, v in _UNH.items() if k != _NET}
    facts = _more(_facts(unh), {_NET: 313.995e9}, filed="2026-03-01")              # an earlier filing's
    _more(facts, {_NET: 313.995e9}, filed="2026-03-02", start="2024-01-01", end="2024-12-31")   # another year's
    _more(facts, {_NET: 313.995e9}, filed="2026-03-02", start="2025-10-01", end="2025-12-31")   # a quarter's
    assert _year(facts)["cost_of_revenue"] == 50.655e9


def test_a_quarterly_reports_figures_count_as_filed():
    # A 10-Q's quarter, each figure its own: the facts every view reads hold the sum.
    quarter = {"Revenues": 113.161e9, "CostOfGoodsAndServicesSold": 12.902e9, _NET: 80.208e9,
               "CostsAndExpenses": 108.110e9, "OperatingIncomeLoss": 5.051e9}
    facts = _facts(quarter, filed="2025-08-05", start="2025-04-01", end="2025-06-30", form="10-Q", fp="Q2")
    for view in ("annual", "quarterly", "vintage"):
        entry, = _filer_facts(facts, view)["CostOfGoodsAndServicesSold"]["units"]["USD"]
        assert entry["val"] == pytest.approx(93.110e9)
        assert (entry["accn"], entry["start"], entry["end"], entry["form"]) == (
            "2025-08-05", "2025-04-01", "2025-06-30", "10-Q")
    # The facts given are left as they were.
    assert facts["facts"]["us-gaap"]["CostOfGoodsAndServicesSold"]["units"]["USD"][0]["val"] == 12.902e9


# BUG-401: a cost of revenue of 100 already holding a direct cost line of 30, beside 50 of other costs: total costs
# 150 (= 100 + 50), revenue 200, operating income 50. The cost and the line make 130, within the total, as a cost
# leaving the line out would: the total alone can't tell.
_HOLDING = {"Revenues": 200.0e9, "CostOfRevenue": 100.0e9, _LEASED: 30.0e9,
            "SellingGeneralAndAdministrativeExpense": 50.0e9, "CostsAndExpenses": 150.0e9,
            "OperatingIncomeLoss": 50.0e9}


def test_a_cost_its_own_gross_profit_shows_holding_the_lines_is_left_as_filed():
    # The filing's gross profit, 100, is its revenue less the cost alone: the cost holds the line.
    assert _year(_facts({**_HOLDING, "GrossProfit": 100.0e9}))["cost_of_revenue"] == 100.0e9
    # Within rounding (0.4% off) it still shows it.
    assert _year(_facts({**_HOLDING, "GrossProfit": 100.4e9}))["cost_of_revenue"] == 100.0e9


def test_a_cost_its_own_gross_profit_shows_leaving_the_lines_out_holds_them():
    # UNH's gross profit as its revenue less the cost and the medical costs: the sum stands.
    unh = {**_UNH, "GrossProfit": 82.917e9}
    assert _year(_facts(unh))["cost_of_revenue"] == pytest.approx(364.650e9)


def test_another_periods_or_filings_gross_profit_shows_nothing():
    facts = _facts(_HOLDING)
    _more(facts, {"GrossProfit": 100.0e9}, filed="2026-03-01")                                      # another filing's
    _more(facts, {"Revenues": 200.0e9, "GrossProfit": 100.0e9}, filed="2026-03-02", start="2024-01-01",
          end="2024-12-31")                                                                         # another year's
    assert _year(facts)["cost_of_revenue"] == pytest.approx(130.0e9)
