"""A filing whose dollar figures lost their scale: Southwest's 10-Qs of 2011 tag every dollar figure in millions with
no scale (the 2010 comparatives too: the half year's operating income 417 for $417M), Kimberly-Clark's 10-Q of
2010-05-07 likewise, Atmos Energy's of 2011-02-09 in thousands. Where most of the dollar figures it shares with
other filings are theirs over 10^3 or 10^6, its dollar figures aren't read; the other filings' are (BUG-454)."""

import pytest

from src.parsers.xbrl_parser import XBRLParser
from tests.conftest import usd


def _off_scale_filings(us_gaap):
    from src.parsers.xbrl_parser import _off_scale_filings as off_scale_filings
    return off_scale_filings(us_gaap)


# Southwest's 2010-11 operating income by period in $M, and its other lines as multiples of it.
_Q1_10, _H1_10, _Q2_10 = ("2010-01-01", "2010-03-31"), ("2010-01-01", "2010-06-30"), ("2010-04-01", "2010-06-30")
_9M_10, _Q3_10, _FY_10 = ("2010-01-01", "2010-09-30"), ("2010-07-01", "2010-09-30"), ("2010-01-01", "2010-12-31")
_Q1_11, _H1_11, _Q2_11 = ("2011-01-01", "2011-03-31"), ("2011-01-01", "2011-06-30"), ("2011-04-01", "2011-06-30")
_LINES = {"OperatingIncomeLoss": 1.0, "Revenues": 13.9, "OperatingExpenses": 12.9, "NetIncomeLoss": 0.29,
          "InterestExpense": 0.08, "IncomeTaxExpenseBenefit": 0.2, "SellingGeneralAndAdministrativeExpense": 4.4,
          "NetCashProvidedByUsedInOperatingActivities": 1.6, "PaymentsToAcquirePropertyPlantAndEquipment": 0.9,
          "DepreciationDepletionAndAmortization": 0.6}
_OPERATING = {_Q1_10: 54.0, _H1_10: 417.0, _Q2_10: 363.0, _9M_10: 772.0, _Q3_10: 355.0, _FY_10: 988.0,
              _Q1_11: 114.0, _H1_11: 321.0, _Q2_11: 207.0}


def _figures(periods, scale=1.0e6):
    """Every line of ``_LINES`` for each period, as its multiple of the period's operating income, times *scale*."""
    return {period: {tag: round(_OPERATING[period] * share, 3) * scale for tag, share in _LINES.items()}
            for period in periods}


def _facts(*filings):
    """Companyfacts of (filed, form, {(start, end) or end: {tag: value}}); accession: the filing day."""
    us_gaap = {}
    for filed, form, periods in filings:
        fp = "FY" if form.startswith("10-K") else "Q2"
        for period, tagged in periods.items():
            start, end = period if isinstance(period, tuple) else (None, period)
            for tag, val in tagged.items():
                us_gaap.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(
                    usd(val, start, end, fy=int(filed[:4]), fp=fp, form=form, filed=filed))
    return {"facts": {"us-gaap": us_gaap}}


def _southwest(q2_2011_scale=1.0, later=True):
    """Southwest's 10-Qs of 2010, its 10-K for 2010, its 10-Q of 2011-04-25, its 10-Q of 2011-08-05 at
    *q2_2011_scale* times its figures in dollars (1e-6: in millions with no scale, as filed), and (*later*) its 10-Q
    of 2012-07-26, which repeats the second quarter of 2011."""
    filings = [
        ("2010-04-26", "10-Q", {**_figures([_Q1_10]), "2010-03-31": {"Assets": 14530.0e6}}),
        ("2010-08-02", "10-Q", {**_figures([_H1_10, _Q2_10]), "2010-06-30": {"Assets": 14987.0e6}}),
        ("2010-10-28", "10-Q", {**_figures([_9M_10, _Q3_10]), "2010-09-30": {"Assets": 15143.0e6}}),
        ("2011-02-08", "10-K", {**_figures([_FY_10]), "2010-12-31": {"Assets": 15463.0e6}}),
        ("2011-04-25", "10-Q", {**_figures([_Q1_11]), "2011-03-31": {"Assets": 16414.0e6}}),
        ("2011-08-05", "10-Q", {**_figures([_H1_10, _Q2_10, _H1_11, _Q2_11], scale=q2_2011_scale * 1.0e6),
                                "2011-06-30": {"Assets": 17000.0 * q2_2011_scale * 1.0e6},
                                "2010-12-31": {"Assets": 15463.0 * q2_2011_scale * 1.0e6}}),
    ]
    if later:
        filings.append(("2012-07-26", "10-Q", _figures([_H1_11, _Q2_11])))
    return _facts(*filings)


def _quarters(facts):
    return XBRLParser().extract_quarterly_financials(facts)


def test_a_10q_in_millions_without_its_scale_isnt_read_its_comparatives_come_from_their_own_filings():
    # and its 10-Q of 2011-10-25 likewise: the nine months of 2010 as 772, the year-end assets as 15,463 (its 10-K
    # for 2010 tags the third quarter too)
    facts = _southwest(q2_2011_scale=1.0e-6)
    more = _facts(("2011-10-25", "10-Q", {**_figures([_9M_10, _Q3_10], scale=1.0), "2010-12-31": {"Assets": 15463.0}}),
                  ("2011-02-08", "10-K", _figures([_Q3_10])))
    for tag, body in more["facts"]["us-gaap"].items():
        facts["facts"]["us-gaap"][tag]["units"]["USD"] += body["units"]["USD"]
    quarters = _quarters(facts)
    # HEAD: Q2 2010 -54M (417 dollars less Q1's $54M), Q3 2010 355 dollars (772 less 417), Q4 2010 $988M
    assert quarters["2010-06-30"]["operating_income"] == pytest.approx(363.0e6)
    assert quarters["2010-09-30"]["operating_income"] == pytest.approx(355.0e6)
    assert quarters["2010-12-31"]["operating_income"] == pytest.approx(216.0e6)
    assert quarters["2010-06-30"]["revenue"] == pytest.approx(round(363.0 * 13.9, 3) * 1e6)
    assert _off_scale_filings(facts["facts"]["us-gaap"]) == {"2011-08-05", "2011-10-25"}


def test_its_own_quarter_is_read_from_the_later_filing_that_repeats_it():
    quarters = _quarters(_southwest(q2_2011_scale=1.0e-6))
    assert quarters["2011-06-30"]["operating_income"] == pytest.approx(207.0e6)


def test_a_figure_only_it_gives_is_none_rather_than_its_millions_as_dollars():
    # its balance sheet of 2011-06-30 is in no other filing: 17,000 dollars (HEAD) for some $17B is no total assets
    quarters = _quarters(_southwest(q2_2011_scale=1.0e-6))
    assert quarters.get("2011-06-30", {}).get("total_assets") is None
    assert quarters["2011-03-31"]["total_assets"] == 16414.0e6


def test_with_no_later_filing_its_own_quarter_has_no_figure():
    quarters = _quarters(_southwest(q2_2011_scale=1.0e-6, later=False))
    assert quarters.get("2011-06-30", {}).get("operating_income") is None
    assert quarters["2010-06-30"]["operating_income"] == pytest.approx(363.0e6)


def test_the_filing_is_named_off_scale_and_no_other():
    assert _off_scale_filings(_southwest(q2_2011_scale=1.0e-6)["facts"]["us-gaap"]) == {"2011-08-05"}


def test_a_filing_in_thousands_is_off_scale_too():
    # Atmos Energy's 10-Q of 2011-02-09 tags its figures in thousands
    assert _off_scale_filings(_southwest(q2_2011_scale=1.0e-3)["facts"]["us-gaap"]) == {"2011-08-05"}
    assert _quarters(_southwest(q2_2011_scale=1.0e-3))["2010-06-30"]["operating_income"] == pytest.approx(363.0e6)


@pytest.mark.parametrize("scale", [1.0e-2, 1.0e-9, 1.0e3])
def test_other_factors_arent_a_lost_scale(scale):
    # a hundredth is a restatement's or a typo's, not units dropped; a figure larger than the others' isn't one
    # lost either (the others aren't off-scale by it)
    assert _off_scale_filings(_southwest(q2_2011_scale=scale)["facts"]["us-gaap"]) == frozenset()


def test_a_filing_on_its_scale_is_read_as_before():
    facts = _southwest()
    assert _off_scale_filings(facts["facts"]["us-gaap"]) == frozenset()
    assert _quarters(facts)["2011-06-30"]["total_assets"] == 17000.0e6


def _with_typos(typos, comparatives=20):
    """Southwest's filings on their scale with no later 10-Q, but the 10-Q of 2011-08-05 gives only *comparatives* of
    its 2010 comparatives (the 10-Q of 2010-08-02's, two a line), and *typos* of its 2010 figures in millions with no
    scale: the year-end assets first (the 10-K's), then the comparatives."""
    us_gaap = _southwest(later=False)["facts"]["us-gaap"]
    next(e for e in us_gaap["Assets"]["units"]["USD"] if e["filed"] == "2011-08-05" and e["end"] == "2010-12-31")[
        "val"] /= 1.0e6
    off, kept = 1, 0
    for tag in _LINES:
        units = us_gaap[tag]["units"]
        for entry in list(units["USD"]):
            if entry["filed"] != "2011-08-05" or entry["end"] > "2010-12-31":
                continue
            if kept == comparatives:
                units["USD"].remove(entry)
                continue
            kept += 1
            if off < typos:
                entry["val"] /= 1.0e6
                off += 1
    return us_gaap


def test_a_few_figures_off_scale_dont_make_the_filing_so():
    # 20 figures shared (19 comparatives, the year-end assets): 10 off isn't more than half, 11 are
    assert _off_scale_filings(_with_typos(10, comparatives=19)) == frozenset()
    assert _off_scale_filings(_with_typos(11, comparatives=19)) == {"2011-08-05"}


def test_too_few_figures_shared_decide_nothing():
    # 8 comparatives and the year-end assets shared, all off: 9 figures decide nothing; 10 do
    assert _off_scale_filings(_with_typos(9, comparatives=8)) == frozenset()
    assert _off_scale_filings(_with_typos(10, comparatives=9)) == {"2011-08-05"}


def test_a_zero_has_no_scale_to_lose():
    # 21 figures shared, 11 off, and three zeros both 10-Qs tag: zeros aren't counted for or against
    us_gaap = _with_typos(11)
    for tag in ("RestructuringCharges", "GoodwillImpairmentLoss", "ShareBasedCompensation"):
        us_gaap[tag] = {"units": {"USD": [usd(0.0, *_H1_10, fy=int(filed[:4]), fp="Q2", form="10-Q", filed=filed)
                                          for filed in ("2010-08-02", "2011-08-05")]}}
    assert _off_scale_filings(us_gaap) == {"2011-08-05"}


def test_figures_no_record_reads_dont_decide():
    # 21 figures shared under the canonical fields' tags, 10 off; 12 more off under tags no field reads
    us_gaap = _with_typos(10)
    for tag in ("FuelCosts", "MaintenanceCosts", "LandingFeesAndOtherRentals", "AircraftRental", "RevenuePassenger",
                "FreightAndOtherRevenue"):
        us_gaap[tag] = {"units": {"USD": [
            usd(100.0e6 / scale, *period, fy=int(filed[:4]), fp="Q2", form="10-Q", filed=filed)
            for filed, scale in (("2010-08-02", 1.0), ("2011-08-05", 1.0e6)) for period in (_H1_10, _Q2_10)]}}
    assert _off_scale_filings(us_gaap) == frozenset()


def test_one_filing_alone_doesnt_say_which_side_lost_the_scale():
    # every typo is a comparative, the 10-Q of 2010-08-02's figure over 10^6: the two disagree, and no third filing
    # says which is off
    us_gaap = _with_typos(21)
    next(e for e in us_gaap["Assets"]["units"]["USD"] if e["filed"] == "2011-08-05" and e["end"] == "2010-12-31")[
        "val"] *= 1.0e6
    assert _off_scale_filings(us_gaap) == frozenset()


def test_a_figure_another_filing_agrees_with_isnt_off_scale():
    # the 10-Q of 2011-08-05 on its scale, and two copies of it at 1,000 times: every figure the 10-Q shares is the
    # copies' over 10^3, but agrees with another filing's (the 10-Qs of 2010, the 10-K, the 10-Q of 2012)
    us_gaap = _southwest()["facts"]["us-gaap"]
    for tag in us_gaap:
        entries = us_gaap[tag]["units"]["USD"]
        entries += [dict(e, val=e["val"] * 1.0e3, accn=copy, filed=copy) for copy in ("2011-08-06", "2011-08-07")
                    for e in entries if e["filed"] == "2011-08-05"]
    assert _off_scale_filings(us_gaap) == frozenset()


def test_its_share_counts_are_still_read():
    # its dollar figures are set aside, not its other facts: share counts have their own scale passes (share_scale)
    facts = _southwest(q2_2011_scale=1.0e-6)
    facts["facts"]["us-gaap"]["WeightedAverageNumberOfDilutedSharesOutstanding"] = {"units": {"shares": [
        usd(787.0e6, *_Q2_11, fy=2011, fp="Q2", form="10-Q", filed="2011-08-05")]}}
    assert _quarters(facts)["2011-06-30"]["weighted_avg_shares_diluted"] == 787.0e6


def test_an_annual_report_off_scale_is_set_aside_from_the_annual_record():
    # a 10-K/A for 2010 a day after its 10-K, in millions with no scale (its half year the 10-Q's over 10^6): the year
    # keeps the 10-K's figures
    facts = _facts(
        ("2010-08-02", "10-Q", _figures([_H1_10, _Q2_10])),
        ("2011-02-08", "10-K", {**_figures([_FY_10, _9M_10, _Q3_10]), "2010-12-31": {"Assets": 15463.0e6}}),
        ("2011-02-09", "10-K/A", {**_figures([_FY_10, _9M_10, _Q3_10, _H1_10], scale=1.0),
                                  "2010-12-31": {"Assets": 15463.0}}))
    year = XBRLParser().extract_annual_financials(facts)["2010"]
    assert year["operating_income"] == 988.0e6
    assert year["total_assets"] == 15463.0e6
