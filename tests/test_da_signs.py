"""D&A below zero (BUG-439): a negative figure under a D&A tag is no add-back. A net-of-accretion total (AES's, KKR's,
WRB's DepreciationAmortizationAndAccretionNet) or a negated line (WTW's) gives way to the next tag of the period; a
filing that tagged its D&A with the sign flipped, as a later filing shows, is read by magnitude (LLY's, LUV's 10-Ks
of 2010)."""
import pytest

from src.parsers.calculated_metrics import CalculatedMetrics
from src.parsers.known_facts import facts_known_by
from src.parsers.ttm import compute_ttm
from src.parsers.xbrl_parser import XBRLParser
from tests.conftest import usd

DDA, ACCRETION_NET = "DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet"
DA, DEPRECIATION = "DepreciationAndAmortization", "Depreciation"
PRETAX = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"


def _facts(*filings):
    """Company facts of 10-Ks, each (filed, {tag: {fiscal year: value}}), calendar years, with revenue each year."""
    us_gaap = {}
    for filed, tagged in filings:
        tagged = {"Revenues": {fy: 1e10 for years in tagged.values() for fy in years}, **tagged}
        for tag, years in tagged.items():
            us_gaap.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].extend(
                usd(v, f"{fy}-01-01", f"{fy}-12-31", fy=int(filed[:4]), form="10-K", filed=filed)
                for fy, v in years.items())
    return {"facts": {"us-gaap": us_gaap}}


def _da(period):
    """A period's D&A as (value, tag)."""
    return period.get("depreciation_amortization"), period.get("_source_tags", {}).get("depreciation_amortization")


def _annual(facts):
    return {fy: _da(period) for fy, period in XBRLParser().extract_annual_financials(facts).items()}


def _vintage(facts, fy, filed):
    return _da(XBRLParser().extract_annual_vintages(facts)[fy][filed])


def test_a_net_of_accretion_total_below_zero_gives_way_to_the_filings_d_and_a():
    # AES's 10-K of 2026 tags FY2025's DepreciationAmortizationAndAccretionNet -$1.457B beside its cash flow
    # statement's DepreciationAndAmortization +$1.457B: D&A read the first, and EBITDA fell below EBIT.
    facts = _facts(("2026-03-02", {ACCRETION_NET: {2025: -1457e6}, DA: {2025: 1457e6}, DEPRECIATION: {2025: 1330e6},
                                   PRETAX: {2025: 75e6},
                                   "InterestExpense": {2025: 1407e6}}))
    assert _annual(facts)["2025"] == (1457e6, DA)
    assert _vintage(facts, "2025", "2026-03-02") == (1457e6, DA)
    metrics = CalculatedMetrics().calculate_all(XBRLParser().extract_annual_financials(facts)["2025"])
    assert metrics["ebitda"] == metrics["ebit"] + 1457e6


def test_a_net_of_accretion_total_below_zero_gives_way_to_the_depreciation():
    # WRB's FY2024: DepreciationAmortizationAndAccretionNet -$170.6M (its bond discounts' accretion beyond its D&A),
    # Depreciation $55.0M.
    facts = _facts(("2025-02-24", {ACCRETION_NET: {2024: -170.6e6}, DEPRECIATION: {2024: 55.0e6}}))
    assert _annual(facts)["2024"] == (55.0e6, DEPRECIATION)


def test_a_negated_line_gives_way_to_the_total_of_another_tag():
    # WTW's 10-K of 2013 tags FY2012's depreciation negated as DepreciationDepletionAndAmortization (-$79M) beside its
    # $138M DepreciationAndAmortization.
    facts = _facts(("2013-02-28", {DDA: {2012: -79e6}, DA: {2012: 138e6}, DEPRECIATION: {2012: 79e6}}))
    assert _annual(facts)["2012"] == (138e6, DA)


def test_a_negative_figure_alone_is_no_d_and_a():
    # KKR's FY2024: DepreciationAmortizationAndAccretionNet -$119.3M is its only D&A figure: none, not a negative one,
    # so no EBITDA above-or-below EBIT is made of it.
    facts = _facts(("2025-02-28", {ACCRETION_NET: {2024: -119.3e6}, "OperatingIncomeLoss": {2024: 5860.4e6}}))
    period = XBRLParser().extract_annual_financials(facts)["2024"]
    assert _da(period) == (None, None)
    assert CalculatedMetrics().calculate_all(period)["ebitda"] is None


def test_a_net_line_whose_filing_gives_other_years_above_zero_is_no_flip():
    # PRU's 10-K of 2011 tags its "amortization and other non-cash items" as DepreciationAndAmortization: FY2008 $717M,
    # FY2009 $175M, FY2010 -$104M, and its later 10-Ks repeat -$104M: a net line below zero, not a sign flip.
    facts = _facts(("2011-02-25", {DA: {2008: 717e6, 2009: 175e6, 2010: -104e6}}),
                   ("2012-02-24", {DA: {2009: 175e6, 2010: -104e6, 2011: 290e6}}))
    assert _annual(facts)["2010"] == (None, None)


LLY_2010 = ("2010-02-22", {DDA: {2007: -1047.9e6, 2008: -1122.6e6, 2009: -1297.8e6}})
LLY_2011 = ("2011-02-22", {DDA: {2008: 1122.6e6, 2009: 1297.8e6, 2010: 1328.2e6}})


def test_a_filing_a_later_one_shows_signed_its_d_and_a_flipped_is_read_by_magnitude():
    # LLY's 10-K of 2010 tags FY2007-09's D&A negated; its 10-K of 2011 gives FY2008-09 the same figures above zero.
    # FY2007, which only the first gives, read -$1.048B (EBITDA $2.829B below its EBIT $3.877B).
    years = _annual(_facts(LLY_2010, LLY_2011))
    assert [years[fy] for fy in ("2007", "2008", "2009", "2010")] == [
        (1047.9e6, DDA), (1122.6e6, DDA), (1297.8e6, DDA), (1328.2e6, DDA)]


def test_a_flipped_filing_is_known_only_once_the_later_filing_is():
    # As of the first 10-K's day nothing shows its signs flipped: its years have no D&A, not a negative one; its
    # vintage, its own view, likewise reads none (no later filing judges a vintage).
    facts = _facts(LLY_2010, LLY_2011)
    then = _annual(facts_known_by(facts, "2010-12-31"))
    assert [then[fy] for fy in ("2007", "2008", "2009")] == [(None, None)] * 3
    assert _annual(facts_known_by(facts, "2011-02-22"))["2007"] == (1047.9e6, DDA)
    assert _vintage(facts, "2007", "2010-02-22") == (None, None)


def test_a_filing_with_any_figure_above_zero_under_the_tag_is_no_flip():
    # one column above zero beside the negated ones: the filing's figures aren't all of one flipped sign
    facts = _facts(("2010-02-22", {DDA: {2007: -500e6, 2008: -600e6, 2009: 700e6}}),
                   ("2011-02-22", {DDA: {2008: 600e6, 2009: 700e6, 2010: 800e6}}))
    assert _annual(facts)["2007"] == (None, None)


def test_a_later_filing_repeating_the_negative_figure_is_no_flip():
    # a later filing gives one year the same negative figure: whatever the line is, it isn't a flip
    facts = _facts(("2010-02-22", {DDA: {2007: -500e6, 2008: -600e6}}),
                   ("2011-02-22", {DDA: {2008: 600e6, 2009: 700e6}}),
                   ("2012-02-22", {DDA: {2008: -600e6, 2009: 700e6, 2010: 800e6}}))
    assert _annual(facts)["2007"] == (None, None)


@pytest.mark.parametrize("later", [{DA: {2008: 600e6}}, {DDA: {2008: 610e6}}])
def test_the_flip_is_shown_only_by_the_same_tag_and_figure(later):
    # the later filing shows the magnitude under the tag the flipped filing used, within rounding
    facts = _facts(("2010-02-22", {DDA: {2007: -500e6, 2008: -600e6}}), ("2011-02-22", later))
    assert _annual(facts)["2007"] == (None, None)


def test_the_flip_is_shown_only_on_the_same_period():
    # a later filing's figure for another year, the same as one negated, shows nothing
    facts = _facts(("2010-02-22", {DDA: {2007: -500e6, 2008: -600e6}}), ("2011-02-22", {DDA: {2009: 500e6}}))
    assert _annual(facts)["2007"] == (None, None)


def test_a_net_of_accretion_total_below_zero_leaves_the_quarters_to_the_d_and_a():
    # the quarters and trailing years read the 10-Qs' DepreciationAndAmortization beside a negative net total too
    us_gaap = {"Assets": {"units": {"USD": []}}}
    rungs = (("2025-03-31", "10-Q", "2025-05-02", 300e6), ("2025-06-30", "10-Q", "2025-08-01", 650e6),
             ("2025-09-30", "10-Q", "2025-11-01", 1000e6), ("2025-12-31", "10-K", "2026-03-02", 1457e6))
    for end, form, filed, val in rungs:
        filing = dict(fy=2025, fp="FY" if form == "10-K" else "Q", form=form, filed=filed)
        us_gaap["Assets"]["units"]["USD"].append(usd(1e12, None, end, **filing))
        for tag, v in ((ACCRETION_NET, -val), (DA, val)):
            us_gaap.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(usd(v, "2025-01-01", end, **filing))
    quarters = XBRLParser().extract_quarterly_financials({"facts": {"us-gaap": us_gaap}})
    assert {end: q["depreciation_amortization"] for end, q in sorted(quarters.items())} == {
        "2025-03-31": 300e6, "2025-06-30": 350e6, "2025-09-30": 350e6, "2025-12-31": 457e6}
    assert compute_ttm(quarters)["2025-12-31"]["depreciation_amortization"] == 1457e6


def test_an_earlier_filings_positive_figure_shows_no_flip():
    # code review 48 (BUG-447): a later filing all negative where an EARLIER filing gave the same period above zero is
    # a net line (a restatement onto a net-of-accretion basis), not a flip: only a strictly later filing shows one. The
    # earlier positive figure stands for the year both give; the year only the later filing gives has no D&A.
    facts = _facts(("2010-02-22", {DDA: {2008: 600e6, 2009: 700e6}}),
                   ("2011-02-22", {DDA: {2009: -700e6, 2010: -800e6}}))
    years = _annual(facts)
    assert years["2009"] == (700e6, DDA)
    assert years["2010"] == (None, None)
