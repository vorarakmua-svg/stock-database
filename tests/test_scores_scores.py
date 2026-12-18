"""Quality scores (Milestone 2): Piotroski F, Altman Z, Beneish M, Sloan, ROIC vs WACC, predictability, and the
inputs of the Graham net-net and Magic Formula screens. docs/superpowers/specs/2026-10-21-quality-scores-design.md
"""
import math

import pytest

from src.scores.fundamentals import AnnualRow, Fundamentals
from src.scores.scores import (
    Market,
    altman,
    beneish,
    compute_scores,
    piotroski,
    predictability,
    sloan,
    stars_for,
    wacc,
)


def _row(fy, shares=100.0, **figures):
    base = dict(net_income=100.0, total_assets=1050.0, operating_cash_flow=130.0, long_term_debt=280.0,
                short_term_debt=20.0, current_assets=450.0, current_liabilities=210.0, revenue=1000.0,
                gross_profit=420.0, cost_of_revenue=580.0, operating_income=150.0, retained_earnings=500.0,
                total_liabilities=600.0, accounts_receivable=100.0, ppe_net=300.0, depreciation_amortization=30.0,
                sga_expense=200.0, investing_cash_flow=-50.0, interest_expense=15.0, income_tax_expense=25.0,
                pretax_income=125.0, cash_and_equivalents=80.0, total_equity=450.0, roic=0.15, ebit=150.0,
                net_debt=220.0, ebitda=180.0)
    base.update(figures)
    return AnnualRow(fiscal_year=fy, period_end=f"{fy}-12-31", shares=shares, eps=base["net_income"] / shares,
                     figures=base)


PREV = dict(net_income=80.0, total_assets=1000.0, operating_cash_flow=100.0, long_term_debt=300.0,
            current_assets=400.0, current_liabilities=200.0, revenue=900.0, gross_profit=360.0, cost_of_revenue=540.0)


# ---------- Piotroski F ----------

def test_piotroski_counts_nine_passed_tests():
    f, tested, tests = piotroski(_row(2025, shares=99.0), _row(2024, **PREV))
    assert (f, tested) == (9, 9)
    assert all(tests.values()) and len(tests) == 9


def test_piotroski_fails_what_got_worse():
    worse = _row(2025, shares=105.0, net_income=50.0, operating_cash_flow=40.0, long_term_debt=400.0,
                 current_assets=300.0, gross_profit=330.0, revenue=880.0)
    f, tested, tests = piotroski(worse, _row(2024, **PREV))
    assert tests["roa_positive"] and tests["cfo_positive"]
    for failed in ("roa_up", "cfo_above_ni", "leverage_down", "current_ratio_up", "no_new_shares",
                   "gross_margin_up", "asset_turnover_up"):
        assert tests[failed] is False, failed
    assert (f, tested) == (2, 9)


def test_an_unchanged_year_improves_nothing():
    # "Rose" and "fell" are strict: an identical year passes only the level tests.
    f, tested, tests = piotroski(_row(2025), _row(2024))
    assert {k for k, v in tests.items() if v} == {"roa_positive", "cfo_positive", "cfo_above_ni", "no_new_shares"}
    assert (f, tested) == (4, 9)


def test_a_test_without_its_inputs_is_not_tested():
    f, tested, tests = piotroski(_row(2025, shares=99.0, current_assets=None), _row(2024, **PREV))
    assert tests["current_ratio_up"] is None
    assert (f, tested) == (8, 8)


# ---------- Altman Z ----------

def test_altman_z_and_its_zone():
    z, zone = altman(_row(2025), market_cap=2000.0)
    # 1.2*240/1050 + 1.4*500/1050 + 3.3*150/1050 + 0.6*2000/600 + 1.0*1000/1050
    assert z == pytest.approx(4.364762, rel=1e-6)
    assert zone == "safe"
    assert altman(_row(2025, retained_earnings=-2000.0), market_cap=100.0)[1] == "distress"
    assert altman(_row(2025), market_cap=None) == (None, None)


# ---------- Beneish M ----------

def test_beneish_m_is_its_intercept_and_weights_when_nothing_changed():
    same = _row(2024, net_income=130.0)  # net income = CFO, so TATA is 0
    m, variables = beneish(_row(2025, net_income=130.0), same)
    assert all(variables[k] == pytest.approx(1.0) for k in ("dsri", "gmi", "aqi", "sgi", "depi", "sgai", "lvgi"))
    assert variables["tata"] == pytest.approx(0.0)
    assert m == pytest.approx(-2.48)


def test_beneish_flags_receivables_outrunning_sales():
    m, variables = beneish(_row(2025, net_income=130.0, accounts_receivable=200.0), _row(2024, net_income=130.0))
    assert variables["dsri"] == pytest.approx(2.0)
    assert m == pytest.approx(-2.48 + 0.920)  # -1.56, above the -1.78 line


def test_beneish_takes_sga_and_dep_as_neutral_when_missing():
    m, variables = beneish(_row(2025, net_income=130.0, sga_expense=None), _row(2024, net_income=130.0))
    assert variables["sgai"] == 1.0 and m == pytest.approx(-2.48)
    assert beneish(_row(2025, accounts_receivable=None), _row(2024))[0] is None  # any other gap: no M


# ---------- Sloan, WACC ----------

def test_sloan_ratio():
    assert sloan(_row(2025)) == pytest.approx((100.0 - 130.0 + 50.0) / 1050.0)
    assert sloan(_row(2025, investing_cash_flow=None)) is None


def test_wacc_weighs_the_capm_equity_cost_and_the_after_tax_debt_cost():
    w = wacc(_row(2025), Market(market_cap=2000.0, risk_free_rate=0.04, beta=1.2))
    # Re = 0.04 + 1.2 * 4.5% = 9.4%; Rd = 15 / 300 = 5%; t = 25 / 125 = 20%
    assert w == pytest.approx(2000 / 2300 * 0.094 + 300 / 2300 * 0.05 * 0.8)
    # A debt cost far outside [rf, rf + 10%] is clamped: 150 / 300 = 50% reads 14%.
    w = wacc(_row(2025, interest_expense=150.0), Market(market_cap=2000.0, risk_free_rate=0.04, beta=1.2))
    assert w == pytest.approx(2000 / 2300 * 0.094 + 300 / 2300 * 0.14 * 0.8)
    assert wacc(_row(2025), Market(market_cap=None, risk_free_rate=0.04, beta=1.2)) is None


def test_wacc_without_a_pretax_figure_takes_the_default_tax():
    w = wacc(_row(2025, pretax_income=None), Market(market_cap=2000.0, risk_free_rate=0.04, beta=1.2))
    assert w == pytest.approx(2000 / 2300 * 0.094 + 300 / 2300 * 0.05 * (1 - 0.21))


# ---------- Predictability ----------

def _steady(years=10, growth=0.10, ebitda=None, sector="general", **extra):
    rows = []
    for i in range(years):
        revenue = 1000.0 * (1 + growth) ** i
        e = ebitda(i, revenue) if ebitda else 0.2 * revenue
        rows.append(_row(2016 + i, revenue=revenue, ebitda=e, **extra))
    return Fundamentals(ticker="AAA", sector_class=sector, rows=rows)


def test_steady_growth_is_five_stars():
    stars, r2 = predictability(_steady())
    assert stars == 5.0 and r2["revenue"] == pytest.approx(1.0) and r2["ebitda"] == pytest.approx(1.0)


def test_any_loss_or_a_falling_trend_is_one_star():
    assert predictability(_steady(ebitda=lambda i, r: -5.0 if i == 4 else 0.2 * r))[0] == 1.0
    assert predictability(_steady(growth=-0.05))[0] == 1.0


def test_a_noisier_record_earns_fewer_stars_in_half_steps():
    wobble = [1.0, 1.3, 0.8, 1.25, 0.9, 1.35, 0.95, 1.3, 1.0, 1.4]
    stars, r2 = predictability(_steady(ebitda=lambda i, r: 0.2 * r * wobble[i]))
    expected = math.floor((1 + 4 * min(r2["revenue"], r2["ebitda"])) * 2) / 2
    assert stars == expected and stars < 5.0 and stars * 2 == int(stars * 2)


def test_stars_round_down_to_the_half_star():
    assert stars_for(1.0) == 5.0
    assert stars_for(0.875) == 4.5
    assert stars_for(0.70) == 3.5  # 3.8 rounds down, never up to 4
    assert stars_for(0.0) == 1.0


def test_fewer_than_ten_years_is_not_rated():
    assert predictability(_steady(years=9)) == (None, {})


def test_a_bank_is_rated_on_eps():
    rows = _steady(sector="bank").rows
    for r in rows:
        r.figures["ebitda"] = None
        r.eps = r.figures["revenue"] * 0.1 / 100.0
    stars, r2 = predictability(Fundamentals(ticker="BBB", sector_class="bank", rows=rows))
    assert stars == 5.0 and "eps" in r2


# ---------- compute_scores ----------

def test_compute_scores_puts_it_together():
    f = Fundamentals(ticker="AAA", rows=_steady().rows)
    f.rows[-2] = _row(2024, revenue=f.rows[-2].figures["revenue"], ebitda=f.rows[-2].figures["ebitda"], **{
        k: v for k, v in PREV.items() if k != "revenue"})
    s = compute_scores(f, Market(market_cap=2000.0, risk_free_rate=0.04, beta=1.2, price=20.0))
    assert s.piotroski_tested == 9 and s.altman_zone == "safe" and s.beneish_m is not None
    assert s.roic == 0.15 and s.roic_minus_wacc == pytest.approx(0.15 - s.wacc)
    assert s.ncav_per_share == pytest.approx((450.0 - 600.0) / 100.0)
    assert s.earnings_yield == pytest.approx(150.0 / (2000.0 + 220.0))
    # Greenblatt's capital: (current assets - cash) - (current liabilities - short-term debt) + net PPE
    assert s.return_on_capital == pytest.approx(150.0 / ((450.0 - 80.0) - (210.0 - 20.0) + 300.0))



def _market():
    return Market(market_cap=2000.0, risk_free_rate=0.04, beta=1.2, price=20.0)


def test_unknown_debt_leaves_wacc_and_the_earnings_yield_unknown():
    # BUG-189: interest paid on debt no mapped tag holds (PGR's shape): WACC's weights and the enterprise value
    # would read no debt at all.
    f = _steady()
    f.rows[-1].debt_unknown = True
    f.rows[-1].figures.update(long_term_debt=None, short_term_debt=0.0, total_debt=None, net_debt=None, roic=None)
    s = compute_scores(f, _market())
    assert s.wacc is None and s.na_reasons["wacc"] == "debt unknown: interest paid on debt no mapped tag holds"
    assert s.earnings_yield is None and s.debt_to_ebitda is None
    assert s.na_reasons["magic_formula"] == "debt unknown: interest paid on debt no mapped tag holds"


def test_roic_minus_wacc_says_why_roic_is_missing():
    # BUG-190: the STAT row read "ROIC - against WACC 12.3%" with no reason.
    f = _steady()
    f.rows[-1].figures.update(roic=None, total_equity=50.0, cash_and_equivalents=400.0)
    s = compute_scores(f, _market())
    assert s.roic_minus_wacc is None and s.wacc is not None
    assert s.na_reasons["roic"] == "no ROIC: invested capital (equity + debt - cash) of 0 or less"
    f.rows[-1].figures.update(operating_income=None)
    assert compute_scores(f, _market()).na_reasons["roic"] == "no ROIC: no operating income"



def test_a_reit_has_no_roic_by_its_sector():
    # metrics_annual suppresses ROIC for banks, insurers and REITs (sector_metrics.SUPPRESSED_BY_SECTOR).
    for sector, name in (("reit", "REITs"), ("bank", "banks"), ("insurance", "insurers")):
        s = compute_scores(_steady(sector=sector, roic=None), _market())
        assert s.na_reasons["roic"] == f"no ROIC: not meaningful for {name}"


def test_debt_to_ebitda_reads_the_years_debt():
    # The Buffett-Munger screen's debt test on the scores' debt: a debt-free filer's is 0 (BUG-190).
    f = _steady()
    assert compute_scores(f, _market()).debt_to_ebitda == pytest.approx(300.0 / f.rows[-1].figures["ebitda"])
    f.rows[-1].figures.update(long_term_debt=0.0, short_term_debt=0.0, total_debt=0.0)
    assert compute_scores(f, _market()).debt_to_ebitda == 0.0
    f.rows[-1].figures.update(ebitda=-5.0)
    assert compute_scores(f, _market()).debt_to_ebitda is None


def test_a_bank_gets_reasons_not_scores():
    f = _steady(sector="bank")
    s = compute_scores(f, Market(market_cap=2000.0, risk_free_rate=0.04, beta=1.2, price=20.0))
    assert s.piotroski_f is None and "banks" in s.na_reasons["piotroski"]
    assert s.altman_z is None and s.beneish_m is None and s.wacc is None
    assert s.sloan_ratio is None and "banks" in s.na_reasons["sloan"]  # accruals leave financials out (BUG-197)


def test_one_year_is_not_enough_for_the_changes():
    s = compute_scores(Fundamentals(ticker="AAA", rows=[_row(2025)]), Market(market_cap=2000.0))
    assert s.piotroski_f is None and s.beneish_m is None
    assert s.altman_z is not None  # a single year's balance sheet suffices


def test_a_utility_has_no_altman_z():
    # The original Z was fitted on manufacturers: a regulated utility's heavy assets and slow turnover read as
    # distress (D, DUK, NEE, SO all below 1.2). Z'' for non-manufacturers waits for M5's SIC codes.
    s = compute_scores(_steady(sector="utility"), Market(market_cap=2000.0, risk_free_rate=0.04, beta=1.2))
    assert s.altman_z is None and s.na_reasons["altman"] == "not meaningful for utilities"
    assert s.beneish_m is not None and s.wacc is not None  # the rest apply


def _magic(**latest):
    f = _steady()
    f.rows[-1].figures.update(latest)
    return compute_scores(f, _market())


def test_negative_working_capital_counts_as_none():
    # BUG-191: a business its customers fund (MA, V, BKNG) has net working capital below 0, which left Greenblatt's
    # capital at 0 or less and the company unranked. Floored at 0, its capital is its net PPE.
    s = _magic(current_assets=300.0, cash_and_equivalents=80.0, current_liabilities=600.0, short_term_debt=20.0,
               ppe_net=200.0)
    assert s.return_on_capital == pytest.approx(150.0 / 200.0)
    assert "magic_formula" not in s.na_reasons


def test_the_magic_formula_says_why_a_company_has_no_rank():
    # BUG-374: without operating income EBIT is pretax income plus interest expense; with neither, no EBIT.
    assert _magic(operating_income=None, ebit=None, pretax_income=None).na_reasons["magic_formula"] == (
        "no operating income or pretax income (EBIT)")
    assert _magic(ppe_net=None).na_reasons["magic_formula"] == "no net PP&E figure"
    assert _magic(current_assets=None).na_reasons["magic_formula"] == "no current assets or liabilities"
    s = _magic(ppe_net=0.0, current_assets=100.0, current_liabilities=600.0)
    assert s.return_on_capital is None and s.na_reasons["magic_formula"] == "no capital employed"
    s = _magic(net_debt=-2500.0)  # cash beyond the market cap
    assert s.earnings_yield is None and s.na_reasons["magic_formula"] == "enterprise value of 0 or less"
    assert compute_scores(_steady(), Market()).na_reasons["magic_formula"] == "no market cap"
    # SPCX: no annual financials at all, so no reason was given for its missing rank.
    assert compute_scores(Fundamentals(ticker="SPCX"), _market()).na_reasons["magic_formula"] == (
        "no annual financials")


def test_the_sloan_ratio_is_not_scored_for_banks_and_insurers():
    # BUG-197: accrual measures conventionally leave out financials, as Beneish here does: JPM's 10.6% and WFC's 11%
    # fired medium signs.
    for sector, name in (("bank", "banks"), ("insurance", "insurers")):
        s = compute_scores(_steady(sector=sector), _market())
        assert s.sloan_ratio is None
        assert s.na_reasons["sloan"] == f"not meaningful for {name}"
    assert compute_scores(_steady(), _market()).sloan_ratio is not None


# ---------- t-1 is fiscal year t - 1 (BUG-198) ----------

def test_the_changes_compare_fiscal_year_t_with_t_minus_1_not_the_previous_stored_row():
    # BUG-198: FY2024 isn't stored, so FY2023 is two years back: Piotroski's and Beneish's changes need t-1 exactly.
    f = Fundamentals(ticker="AAA", rows=[_row(2023, **PREV), _row(2025, shares=99.0)])
    s = compute_scores(f, _market())
    assert s.fiscal_year == 2025
    assert (s.piotroski_f, s.piotroski_tested, s.piotroski_tests) == (None, None, {})
    assert (s.beneish_m, s.beneish_variables) == (None, {})
    assert s.na_reasons["piotroski"] == s.na_reasons["beneish"] == "needs fiscal year 2024, which isn't stored"
    # The same two years a year apart are compared.
    s = compute_scores(Fundamentals(ticker="AAA", rows=[_row(2024, **PREV), _row(2025, shares=99.0)]), _market())
    assert s.piotroski_f == 9 and s.beneish_m is not None
    assert "piotroski" not in s.na_reasons and "beneish" not in s.na_reasons


def test_a_single_year_still_needs_two():
    s = compute_scores(Fundamentals(ticker="AAA", rows=[_row(2025)]), _market())
    assert s.na_reasons["piotroski"] == s.na_reasons["beneish"] == "needs two fiscal years"


def test_predictability_needs_the_ten_fiscal_years_t_minus_9_to_t():
    # BUG-198: eleven stored years with FY2021 missing; the last ten rows reach back to FY2015, eleven years.
    f = _steady(years=11)
    for i, row in enumerate(f.rows):
        row.fiscal_year = 2015 + i + (1 if 2015 + i >= 2021 else 0)
    assert [r.fiscal_year for r in f.rows][-10:] == [2016, 2017, 2018, 2019, 2020, 2022, 2023, 2024, 2025, 2026]
    assert predictability(f) == (None, {})
    assert compute_scores(f, _market()).na_reasons["predictability"] == (
        "FY2021 of the last 10 fiscal years not stored")  # BUG-192
    # Without the gap the same rows are rated.
    assert predictability(_steady(years=11))[0] == 5.0


def _only(**figures):
    """The steady company's latest year with *figures* overridden (None removes one)."""
    f = _steady()
    f.rows[-1].figures.update(figures)
    return f


def test_an_altman_z_that_cant_be_computed_names_the_missing_inputs():
    # BUG-193: the reason read "an input is missing" and named none.
    s = compute_scores(_only(operating_income=None, retained_earnings=None), _market())
    assert s.altman_z is None and s.na_reasons["altman"] == "missing retained earnings, operating income"
    assert compute_scores(_only(current_assets=None, current_liabilities=None, revenue=None, total_assets=None,
                                total_liabilities=None), _market()).na_reasons["altman"] == (
        "missing total assets, total liabilities, current assets, current liabilities, revenue")
    assert compute_scores(_steady(), Market()).na_reasons["altman"] == "missing market cap"
    assert compute_scores(_only(total_assets=0.0), _market()).na_reasons["altman"] == "total assets of 0"
    assert compute_scores(_only(total_liabilities=0.0), _market()).na_reasons["altman"] == "total liabilities of 0"
    assert "altman" not in compute_scores(_steady(), _market()).na_reasons


def test_a_sloan_ratio_that_cant_be_computed_names_the_missing_inputs():
    s = compute_scores(_only(net_income=None, investing_cash_flow=None), _market())
    assert s.sloan_ratio is None and s.na_reasons["sloan"] == "missing net income, investing cash flow"
    assert compute_scores(_only(operating_cash_flow=None), _market()).na_reasons["sloan"] == (
        "missing operating cash flow")
    assert compute_scores(_only(total_assets=None), _market()).na_reasons["sloan"] == "missing total assets"
    assert compute_scores(_only(total_assets=0.0), _market()).na_reasons["sloan"] == "total assets of 0"
    assert "sloan" not in compute_scores(_steady(), _market()).na_reasons


def test_a_missing_ncav_names_its_input():
    assert compute_scores(_only(current_assets=None), _market()).na_reasons["ncav"] == "missing current assets"
    assert compute_scores(_only(current_assets=None, total_liabilities=None), _market()).na_reasons["ncav"] == (
        "missing current assets, total liabilities")
    f = _steady()
    f.rows[-1].shares = None
    assert compute_scores(f, _market()).na_reasons["ncav"] == "missing the share count"
    assert "ncav" not in compute_scores(_steady(), _market()).na_reasons


def test_predictability_with_ten_years_but_a_missing_per_share_figure_says_which():
    f = _steady()
    f.rows[3].figures["ebitda"] = None
    s = compute_scores(f, _market())
    assert s.predictability_stars is None
    assert s.na_reasons["predictability"] == "no EBITDA per share in some of the last 10 fiscal years"
    f = _steady(sector="bank")
    f.rows[3].eps = None
    assert compute_scores(f, _market()).na_reasons["predictability"] == (
        "no EPS in some of the last 10 fiscal years")


def test_the_magic_formula_gives_the_sector_rule_for_the_sectors_it_leaves_out():
    # BUG-353: a REIT's or a utility's run stored its missing input as the reason (PLD, SPG 'no current assets or
    # liabilities'; O, PSA, WELL 'no operating income (EBIT)'), which implied a filed figure would rank it.
    rule = "the Magic Formula leaves out banks, insurers, utilities and REITs"
    for sector in ("reit", "utility"):
        f = _steady(sector=sector)
        f.rows[-1].figures.update(current_assets=None, current_liabilities=None)
        s = compute_scores(f, _market())
        assert s.na_reasons["magic_formula"] == rule, sector
        assert s.earnings_yield == pytest.approx(150.0 / 2220.0) and s.return_on_capital is None  # inputs as before
        f = _steady(sector=sector, operating_income=None, ebit=None)
        assert compute_scores(f, _market()).na_reasons["magic_formula"] == rule
        s = compute_scores(_steady(sector=sector), _market())  # every input there: still not ranked
        assert s.na_reasons["magic_formula"] == rule and s.return_on_capital is not None
    for sector in ("bank", "insurance"):  # their inputs aren't read: the same reason, stored
        s = compute_scores(_steady(sector=sector), _market())
        assert s.na_reasons["magic_formula"] == rule and s.earnings_yield is None
        assert compute_scores(Fundamentals(ticker="BK", sector_class=sector), _market()).na_reasons[
            "magic_formula"] == rule
    assert compute_scores(Fundamentals(ticker="PLD", sector_class="reit"), _market()).na_reasons[
        "magic_formula"] == rule  # no annual financials either: the sector rule first
    # Other sectors keep their input's reason.
    for sector in ("general", "energy"):
        f = _steady(sector=sector)
        f.rows[-1].figures.update(current_assets=None)
        assert compute_scores(f, _market()).na_reasons["magic_formula"] == "no current assets or liabilities"


def test_a_gap_in_the_last_ten_years_names_the_year_not_stored():
    # BUG-192: eleven stored years with FY2021 missing said "fewer than 10 fiscal years of data".
    f = _steady(years=11)
    for i, row in enumerate(f.rows):
        row.fiscal_year = 2015 + i + (1 if 2015 + i >= 2021 else 0)
    assert compute_scores(f, _market()).na_reasons["predictability"] == (
        "FY2021 of the last 10 fiscal years not stored")
    f = _steady(years=12)
    f.rows = [r for r in f.rows if r.fiscal_year not in (2020, 2023)]
    assert compute_scores(f, _market()).na_reasons["predictability"] == (
        "FY2020, 2023 of the last 10 fiscal years not stored")


def test_a_short_record_still_says_fewer_than_ten_years():
    assert compute_scores(_steady(years=9), _market()).na_reasons["predictability"] == (
        "fewer than 10 fiscal years of data")


def test_a_one_star_rating_says_a_year_at_or_below_zero_gave_it():
    s = compute_scores(_steady(ebitda=lambda i, r: -5.0 if i in (4, 6) else 0.2 * r), _market())
    assert s.predictability_stars == 1.0
    assert s.predictability_note == "1 star: EBITDA per share at or below zero in FY2020, 2022"
    assert "predictability" not in s.na_reasons


def test_a_one_star_rating_says_a_falling_trend_gave_it():
    s = compute_scores(_steady(growth=-0.05), _market())
    assert (s.predictability_stars, s.predictability_note) == (
        1.0, "1 star: a falling trend in revenue per share and EBITDA per share")
    s = compute_scores(_steady(ebitda=lambda i, r: 200.0 * 0.97 ** i), _market())
    assert (s.predictability_stars, s.predictability_note) == (1.0, "1 star: a falling trend in EBITDA per share")


def test_a_bank_one_star_rating_names_eps():
    rows = _steady(sector="bank").rows
    for i, r in enumerate(rows):
        r.figures["ebitda"] = None
        r.eps = -1.0 if i == 9 else r.figures["revenue"] * 0.1 / 100.0
    s = compute_scores(Fundamentals(ticker="BBB", sector_class="bank", rows=rows), _market())
    assert s.predictability_note == "1 star: EPS at or below zero in FY2025"


def test_a_one_star_rating_from_a_weak_fit_says_so():
    wobble = [1.0, 8.0, 0.3, 6.0, 0.2, 9.0, 0.3, 5.0, 0.4, 3.0]
    s = compute_scores(_steady(ebitda=lambda i, r: 0.2 * r * wobble[i]), _market())
    r2 = min(s.predictability_r2.values())
    assert s.predictability_stars == 1.0 and r2 < 0.125
    assert s.predictability_note == "1 star: a fit (R²) of %.2f, below the 0.125 that earns 1.5" % r2


def test_more_than_one_star_carries_no_note():
    s = compute_scores(_steady(), _market())
    assert s.predictability_stars == 5.0 and s.predictability_note is None
