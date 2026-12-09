"""Integrity checks: magnitude outliers, cash reconciliation, quarterly sums, ratio bounds."""

from datetime import date

import pytest

from src.validation.integrity import (
    check_cashflow_reconciliation,
    check_dividend_completeness,
    check_field_outliers,
    check_quarterly_sums,
    check_ratio_bounds,
)


def _yr(revenue, assets):
    return {"revenue": revenue, "total_assets": assets}


def test_outlier_fires_on_1000x_spike():
    # Revenue spikes in 2022 and reverts in 2023 -> a one-off anomaly (interior year).
    annual = {
        "2021": _yr(1.0e9, 2.0e9),
        "2022": _yr(1.2e12, 2.1e9),
        "2023": _yr(1.1e9, 2.2e9),
        "2024": _yr(1.2e9, 2.3e9),
    }
    findings = check_field_outliers(annual, {"2021", "2022", "2023", "2024"})
    codes = [(f.code, f.period) for f in findings]
    assert ("magnitude_outlier", "2022") in codes
    assert all(f.severity == "high" for f in findings)


def test_outlier_silent_on_persistent_step_change():
    # Goodwill stays tiny for years, then jumps on an acquisition and PERSISTS.
    # With many tiny pre-merger years the all-history median is tiny, so the OLD
    # median check flagged every post-merger year (the Realty Income / VEREIT false
    # positive). Spike-and-revert must NOT flag a jump that persists (~1x the next).
    tiny = {"goodwill": 1.5e7}
    big = {"goodwill": 3.7e9}
    annual = {
        "2017": tiny, "2018": tiny, "2019": tiny, "2020": tiny, "2021": tiny,
        "2022": big, "2023": big, "2024": big,
    }
    assert check_field_outliers(annual, {"2022", "2023", "2024"}) == []


def test_outlier_silent_on_real_growth_and_small_series():
    # A real ~3x trend over 4 years: no field is 100x its own median.
    annual = {
        "2021": _yr(1.0e9, 2.0e9), "2022": _yr(1.5e9, 2.5e9),
        "2023": _yr(2.2e9, 3.0e9), "2024": _yr(3.0e9, 3.5e9),
    }
    assert check_field_outliers(annual, {"2021", "2022", "2023", "2024"}) == []
    # Fewer than 3 data points -> no median basis -> silent.
    assert check_field_outliers({"2024": _yr(1.0e9, 2.0e9)}, {"2024"}) == []


def test_outlier_only_flags_scored_years():
    annual = {
        "2019": _yr(1.0e9, 2.0e9), "2020": _yr(1.1e9, 2.1e9),
        "2021": _yr(1.2e9, 2.2e9), "2022": _yr(9.9e14, 2.3e9),  # spike, but out of window
    }
    # 2022 not in the scored set -> not flagged.
    assert check_field_outliers(annual, {"2021", "2020", "2019"}) == []


def test_cashflow_imbalance_fires_when_sections_dont_match_net_change():
    # sections+FX = 0.5e9 but the reported net change is 1.0e9 -> 50% residual.
    annual = {"2024": {"net_change_in_cash": 1.0e9, "operating_cash_flow": 0.4e9,
                       "investing_cash_flow": -0.1e9, "financing_cash_flow": 0.2e9}}
    findings = check_cashflow_reconciliation(annual, {"2024"})
    assert [(f.code, f.period, f.severity) for f in findings] == [
        ("cashflow_imbalance", "2024", "medium")]


def test_cashflow_reconcile_silent_when_consistent_including_fx():
    # net_change == OCF+ICF+FCF+FX exactly, with a large non-zero FX -> silent.
    annual = {"2024": {"net_change_in_cash": -42.0e6, "operating_cash_flow": 30.0e6,
                       "investing_cash_flow": -20.0e6, "financing_cash_flow": -12.0e6,
                       "fx_effect_on_cash": -40.0e6}}  # 30 - 20 - 12 - 40 = -42
    assert check_cashflow_reconciliation(annual, {"2024"}) == []


def test_cashflow_reconcile_skips_when_net_change_or_section_absent():
    # net_change absent -> skip
    a1 = {"2024": {"operating_cash_flow": 1.0e9, "investing_cash_flow": 0.0,
                   "financing_cash_flow": 0.0}}
    assert check_cashflow_reconciliation(a1, {"2024"}) == []
    # a section absent -> skip
    a2 = {"2024": {"net_change_in_cash": 1.0e9, "operating_cash_flow": 1.0e9,
                   "financing_cash_flow": 0.0}}
    assert check_cashflow_reconciliation(a2, {"2024"}) == []


def _q(fy, fq, revenue):
    return {"fiscal_year": fy, "fiscal_quarter": fq, "revenue": revenue}


def test_quarterly_sum_mismatch_fires():
    annual = {"2024": {"revenue": 1.0e9}}
    quarterly = {  # quarters sum to 0.80e9, annual says 1.0e9 -> 20% off
        "2024-03-31": _q(2024, 1, 0.20e9), "2024-06-30": _q(2024, 2, 0.20e9),
        "2024-09-30": _q(2024, 3, 0.20e9), "2024-12-31": _q(2024, 4, 0.20e9),
    }
    findings = check_quarterly_sums(annual, quarterly, {"2024"})
    assert [(f.code, f.period, f.severity) for f in findings] == [
        ("quarterly_sum_mismatch", "2024", "medium")]


def test_quarterly_sum_exact_ladder_is_silent():
    annual = {"2024": {"revenue": 1.0e9}}
    quarterly = {
        "2024-03-31": _q(2024, 1, 0.25e9), "2024-06-30": _q(2024, 2, 0.25e9),
        "2024-09-30": _q(2024, 3, 0.25e9), "2024-12-31": _q(2024, 4, 0.25e9),
    }
    assert check_quarterly_sums(annual, quarterly, {"2024"}) == []


def test_quarterly_sum_silent_with_only_three_quarters():
    annual = {"2024": {"revenue": 1.0e9}}
    quarterly = {
        "2024-03-31": _q(2024, 1, 0.25e9), "2024-06-30": _q(2024, 2, 0.25e9),
        "2024-09-30": _q(2024, 3, 0.25e9),  # Q4 missing
    }
    assert check_quarterly_sums(annual, quarterly, {"2024"}) == []


def test_ratio_bounds_fire_on_impossible_values():
    historical = {"2024": {"gross_margin": 2.5, "efficiency_ratio": -0.3, "roe": 0.2}}
    findings = check_ratio_bounds(historical, {}, {"2024"})
    metrics_flagged = {f.message.split("'")[1] for f in findings}
    assert "gross_margin" in metrics_flagged      # >1.01 impossible
    assert "efficiency_ratio" in metrics_flagged   # <=0 impossible
    assert "roe" not in metrics_flagged            # 20% is fine
    assert all(f.severity == "low" and f.code == "ratio_out_of_bounds" for f in findings)


def test_ratio_bounds_silent_on_strong_but_real_values():
    # Apple-like: 82% ROIC, 26% net margin, 45% gross margin — all plausible.
    historical = {"2024": {"roic": 0.82, "net_margin": 0.26, "gross_margin": 0.45}}
    assert check_ratio_bounds(historical, {}, {"2024"}) == []


def test_ratio_bounds_skip_none_and_unscored_years():
    historical = {"2024": {"gross_margin": None}, "2019": {"gross_margin": 9.0}}
    assert check_ratio_bounds(historical, {}, {"2024"}) == []  # None skipped, 2019 unscored


def test_magnitude_outlier_excludes_volatile_cashflow_residuals():
    # net_change_in_cash legitimately swings >100x; it must NOT be flagged
    # (excluded from the outlier candidate set).
    annual = {
        "2021": {"net_change_in_cash": 5.0e7},
        "2022": {"net_change_in_cash": 5.0e7},
        "2023": {"net_change_in_cash": 5.0e7},
        "2024": {"net_change_in_cash": 2.0e10},  # 400x swing
    }
    assert check_field_outliers(annual, {"2021", "2022", "2023", "2024"}) == []


def test_outlier_excludes_event_driven_lumpy_flows():
    # debt_issued spikes 1000x in an interior year and reverts (a real one-off bond
    # issuance) -> excluded, not flagged. revenue spikes the same way -> still flagged,
    # proving the exclusion is field-scoped, not global.
    annual = {
        "2021": {"debt_issued": 1.0e7, "revenue": 1.0e9},
        "2022": {"debt_issued": 1.0e10, "revenue": 1.2e12},  # both spike here
        "2023": {"debt_issued": 1.0e7, "revenue": 1.1e9},    # both revert
        "2024": {"debt_issued": 1.2e7, "revenue": 1.2e9},
    }
    findings = check_field_outliers(annual, {"2021", "2022", "2023", "2024"})
    fields = [f.message.split("'")[1] for f in findings]
    assert "revenue" in fields              # recurring field still flagged
    assert "debt_issued" not in fields      # event-driven flow excluded


def test_outlier_skips_short_term_debt_whose_maturities_come_and_go():
    # BUG-159: short-term debt holds the current maturities of long-term debt, due one year and not the next: NKE's
    # FY2024 $1.006B ($6M of notes payable and $1.0B of notes due within the year) between years of $6M and $5M is
    # no filing error (VMC's FY2024 likewise). Its long-term debt the year before, $8.927B, held them (BUG-269).
    annual = {
        "2023": {"short_term_debt": 6.0e6, "long_term_debt": 8.927e9},
        "2024": {"short_term_debt": 1.006e9, "long_term_debt": 7.903e9},
        "2025": {"short_term_debt": 5.0e6, "long_term_debt": 7.961e9},
        "2026": {"short_term_debt": 2.0e9, "long_term_debt": 5.942e9},
    }
    assert check_field_outliers(annual, {"2023", "2024", "2025", "2026"}) == []


def test_outlier_flags_a_short_term_debt_spike_no_long_term_debt_could_have_come_due_from():
    # BUG-269 (code review 21): $6M of notes payable filed in thousands as $6B is more than any long-term debt around
    # it, so no maturities explain it: a scale error, flagged as any field's.
    annual = {
        "2023": {"short_term_debt": 6.0e6, "long_term_debt": 4.927e9},
        "2024": {"short_term_debt": 6.0e9, "long_term_debt": 4.903e9},
        "2025": {"short_term_debt": 5.0e6, "long_term_debt": 4.961e9},
        "2026": {"short_term_debt": 5.0e6, "long_term_debt": 4.942e9},
    }
    findings = check_field_outliers(annual, {"2023", "2024", "2025", "2026"})
    assert [(f.code, f.period, f.severity) for f in findings] == [("magnitude_outlier", "2024", "high")]
    assert "'short_term_debt' = 6,000,000,000" in findings[0].message


def test_outlier_flags_a_short_term_debt_spike_without_long_term_debt():
    annual = {"2023": {"short_term_debt": 6.0e6}, "2024": {"short_term_debt": 6.0e9},
              "2025": {"short_term_debt": 5.0e6}}
    assert [f.period for f in check_field_outliers(annual, {"2023", "2024", "2025"})] == ["2024"]


@pytest.mark.parametrize("ltd", [
    # The year before's long-term debt held the maturities (APA's FY2021 $215M beside FY2020's $8.77B).
    {"2023": 8.77e9, "2024": None, "2025": None},
    # The year's own, beside it.
    {"2023": None, "2024": 0.301e9, "2025": None},
    # Or the year after's: a revolver drawn and refinanced long-term (RMD's FY2013 $300M, its FY2014 long-term debt
    # $301M), or notes the filer tags as long-term debt only after (GILD's FY2010 $646M due 2011).
    {"2023": 0.0, "2024": 0.0, "2025": 7.606e9},
])
def test_outlier_skips_a_short_term_debt_spike_the_long_term_debt_around_it_holds(ltd):
    annual = {year: {"short_term_debt": std, **({"long_term_debt": ltd[year]} if ltd[year] is not None else {})}
              for year, std in (("2023", 2.0e6), ("2024", 0.3e9), ("2025", 2.0e6))}
    assert check_field_outliers(annual, {"2023", "2024", "2025"}) == []


def test_cashflow_imbalance_silent_when_residual_immaterial_to_gross():
    # Insurer/discontinued-ops shape: net change != OCF+ICF+FCF, but the residual is
    # tiny vs the GROSS cash activity (huge OCF/ICF that nearly cancel) -> not flagged.
    annual = {"2024": {"net_change_in_cash": -571.0e6, "operating_cash_flow": 17000.0e6,
                       "investing_cash_flow": -17000.0e6, "financing_cash_flow": 26.0e6}}
    # sections sum to 26e6; residual = -597e6; gross = 34026e6; |residual|/gross = 1.8% < 5%
    assert check_cashflow_reconciliation(annual, {"2024"}) == []


def test_quarterly_sum_aggregates_to_one_finding_per_year():
    # Two flow fields both mismatch in 2024 -> exactly ONE finding for the year.
    annual = {"2024": {"revenue": 1.0e9, "net_income": 1.0e9}}

    def _q2(fq, rev, ni):
        return {"fiscal_year": 2024, "fiscal_quarter": fq, "revenue": rev, "net_income": ni}

    quarterly = {  # each field's quarters sum to 0.8e9 vs annual 1.0e9 (20% off)
        "2024-03-31": _q2(1, 0.20e9, 0.20e9), "2024-06-30": _q2(2, 0.20e9, 0.20e9),
        "2024-09-30": _q2(3, 0.20e9, 0.20e9), "2024-12-31": _q2(4, 0.20e9, 0.20e9),
    }
    findings = check_quarterly_sums(annual, quarterly, {"2024"})
    assert len(findings) == 1
    assert findings[0].code == "quarterly_sum_mismatch"
    assert findings[0].period == "2024"
    assert "revenue" in findings[0].message and "net_income" in findings[0].message


def test_quarterly_sum_skips_event_driven_flows():
    # A lumpy event-driven flow (debt_repaid) whose quarters don't sum to annual is NOT
    # flagged; a core field (revenue) mismatch in the same year IS -- skip is field-scoped.
    annual = {"2024": {"debt_repaid": 1.0e9, "revenue": 1.0e9}}

    def _q(fq, dr, rev):
        return {"fiscal_year": 2024, "fiscal_quarter": fq, "debt_repaid": dr, "revenue": rev}

    quarterly = {  # each field's four quarters sum to 0.8e9 vs annual 1.0e9 (20% off)
        "2024-03-31": _q(1, 0.20e9, 0.20e9), "2024-06-30": _q(2, 0.20e9, 0.20e9),
        "2024-09-30": _q(3, 0.20e9, 0.20e9), "2024-12-31": _q(4, 0.20e9, 0.20e9),
    }
    findings = check_quarterly_sums(annual, quarterly, {"2024"})
    assert len(findings) == 1
    assert "revenue" in findings[0].message
    assert "debt_repaid" not in findings[0].message


def test_ratio_bounds_suppresses_roe_on_weak_equity():
    # roe = 14.5 is out of bounds, but equity is ~1% of assets (buyback-depleted) -> the
    # extreme value is a denominator artifact, not a data error -> no finding.
    historical = {"2024": {"roe": 14.5}}
    weak = {"2024": {"total_equity": 1.0e9, "total_assets": 100.0e9}}
    assert check_ratio_bounds(historical, weak, {"2024"}) == []
    # the same roe on a NORMAL equity base is a genuine error -> still flagged.
    normal = {"2024": {"total_equity": 50.0e9, "total_assets": 100.0e9}}
    findings = check_ratio_bounds(historical, normal, {"2024"})
    assert [(f.code, f.message[:5]) for f in findings] == [("ratio_out_of_bounds", "'roe'")]


def test_cashflow_reconcile_silent_with_continuing_sections_plus_discontinued():
    # PRU-shaped: OCF/ICF/FCF are continuing-only; a separate discontinued line and FX
    # make up the difference to the reported net change. Adding the discontinued line
    # reconciles, so no finding.
    annual = {"2021": {
        "net_change_in_cash": -921.0e6,
        "operating_cash_flow": 9812.0e6,
        "investing_cash_flow": -5342.0e6,
        "financing_cash_flow": -3011.0e6,
        "fx_effect_on_cash": -309.0e6,
        "cash_from_discontinued_operations": -2071.0e6,
    }}  # 9812 - 5342 - 3011 - 309 - 2071 = -921
    assert check_cashflow_reconciliation(annual, {"2021"}) == []


def test_cashflow_reconcile_silent_total_basis_no_discontinued():
    # Sections already include everything; no discontinued field -> still silent (regression).
    annual = {"2024": {"net_change_in_cash": -42.0e6, "operating_cash_flow": 30.0e6,
                       "investing_cash_flow": -20.0e6, "financing_cash_flow": -12.0e6,
                       "fx_effect_on_cash": -40.0e6}}
    assert check_cashflow_reconciliation(annual, {"2024"}) == []


def test_cashflow_imbalance_fires_when_neither_basis_reconciles():
    # A genuine break: neither expected nor expected+disc matches the net change.
    annual = {"2024": {"net_change_in_cash": 5.0e9, "operating_cash_flow": 0.4e9,
                       "investing_cash_flow": -0.1e9, "financing_cash_flow": 0.2e9,
                       "cash_from_discontinued_operations": 0.1e9}}
    findings = check_cashflow_reconciliation(annual, {"2024"})
    assert [(f.code, f.period) for f in findings] == [("cashflow_imbalance", "2024")]


def test_outlier_skips_discontinued_ops_fields():
    # cash_from_discontinued_operations spikes 100x and reverts, but is excluded.
    annual = {
        "2021": {"cash_from_discontinued_operations": 1.0e7, "revenue": 1.0e9},
        "2022": {"cash_from_discontinued_operations": 1.0e12, "revenue": 1.1e9},
        "2023": {"cash_from_discontinued_operations": 1.1e7, "revenue": 1.2e9},
    }
    findings = check_field_outliers(annual, {"2021", "2022", "2023"})
    assert all("discontinued" not in f.message for f in findings)
    assert findings == []  # revenue is a smooth trend; nothing else flags


def test_quarterly_sum_skips_discontinued_ops_fields():
    annual = {"2024": {"cash_from_discontinued_operations": 1.0e9, "revenue": 1.0e9}}

    def _qd(fq, disc, rev):
        return {"fiscal_year": 2024, "fiscal_quarter": fq,
                "cash_from_discontinued_operations": disc, "revenue": rev}

    quarterly = {  # each field's quarters sum to 0.8e9 vs annual 1.0e9 (20% off)
        "2024-03-31": _qd(1, 0.20e9, 0.20e9), "2024-06-30": _qd(2, 0.20e9, 0.20e9),
        "2024-09-30": _qd(3, 0.20e9, 0.20e9), "2024-12-31": _qd(4, 0.20e9, 0.20e9),
    }
    findings = check_quarterly_sums(annual, quarterly, {"2024"})
    assert len(findings) == 1
    assert "revenue" in findings[0].message
    assert "discontinued" not in findings[0].message


# ---- dividend completeness: Yahoo's payments vs SEC's declared dividends per share ----


def _payments(amount_for, first="2021-03", last="2026-06", skip=()):
    """Quarterly payments on the 13th, from *first* to *last* (YYYY-MM), minus *skip* months."""
    months = [f"{y}-{m}" for y in range(2021, 2027) for m in ("03", "06", "09", "12")]
    return [{"date": f"{ym}-13", "amount": amount_for(ym)}
            for ym in months if first <= ym <= last and ym not in skip]


def _declared(**dps_by_year):
    return {y[2:]: {"period_end": f"{y[2:]}-12-31", "dividends_per_share": v} for y, v in dps_by_year.items()}


def test_dividend_check_flags_payments_yahoo_is_missing():
    # CB: no payment between 2025-06-13 and 2026-03-13, while SEC declares 3.88 for FY2025.
    payments = _payments(lambda ym: 0.97, skip={"2025-09", "2025-12"})
    findings = check_dividend_completeness(_declared(y_2024=3.88, y_2025=3.88), payments, [], {"2024", "2025"})
    assert [(f.code, f.period, f.severity) for f in findings] == [("dividend_payments_missing", "2025", "medium")]
    assert "2025-06-13" in findings[0].message and "2026-03-13" in findings[0].message


def test_dividend_check_reads_a_payment_served_twice_once():
    # BUG-154: Yahoo's copies of two payments (the same amounts within a week) made FY2025 look paid in full (3.88).
    payments = _payments(lambda ym: 0.97, skip={"2025-09", "2025-12"})
    payments += [{"date": "2025-03-18", "amount": 0.97}, {"date": "2025-06-20", "amount": 0.97}]
    findings = check_dividend_completeness(_declared(y_2025=3.88), payments, [], {"2025"})
    assert [(f.code, f.period) for f in findings] == [("dividend_payments_missing", "2025")]
    assert "2025-06-13" in findings[0].message


def test_dividend_check_silent_on_a_december_declaration_paid_in_january():
    # PGR: a large variable dividend declared in December goes ex in January, so FY2025's
    # payments (4.90) trail the declared 13.90 with no gap in the schedule.
    payments = _payments(lambda ym: 4.60 if ym.endswith("-03") else 0.10)
    assert check_dividend_completeness(_declared(y_2025=13.90), payments, [], {"2025"}) == []


def test_dividend_check_silent_when_sec_confirms_a_suspension():
    # A real pause: no payments after 2024-06 until 2025-06, and SEC's declared total agrees.
    payments = _payments(lambda ym: 0.25, skip={"2024-09", "2024-12", "2025-03"})
    findings = check_dividend_completeness(_declared(y_2024=0.50, y_2025=0.75), payments, [], {"2024", "2025"})
    assert findings == []


def test_dividend_check_skips_years_before_a_split():
    # Yahoo's amounts are split-adjusted and SEC's are as filed, so the totals aren't comparable.
    payments = _payments(lambda ym: 0.97, skip={"2025-09", "2025-12"})
    splits = [{"date": "2026-01-20", "ratio": 2.0}]
    assert check_dividend_completeness(_declared(y_2025=3.88), payments, splits, {"2025"}) == []

def test_dividend_check_silent_on_a_first_dividend_declared_before_the_year_end():
    # MU declared its first dividend in 25 years in August 2021, near the end of FY2021
    # (2021-09-02), and paid it in FY2022: 0.00 paid against 0.10 declared, after a gap
    # that began in 1996. That is an initiation, not a missing payment.
    old = [{"date": d, "amount": 0.05} for d in ("1995-05-07", "1995-08-07", "1995-11-07", "1996-02-07", "1996-05-07")]
    new = [{"date": d, "amount": 0.10} for d in ("2021-09-30", "2021-12-30", "2022-03-30", "2022-06-30")]
    annual = {"2021": {"period_end": "2021-09-02", "dividends_per_share": 0.10}}
    assert check_dividend_completeness(annual, old + new, [], {"2021"}) == []


def test_dividend_check_measures_a_year_without_secs_figure_against_the_year_before():
    # Q4: ACN's FY2026 10-K gives no dividends per share, and Yahoo lacks its Oct 2025 and Jan 2026 payments
    # (3.26 against FY2025's 5.92).
    payments = _payments(lambda ym: 0.97, skip={"2025-09", "2025-12"})
    findings = check_dividend_completeness(_declared(y_2024=3.88, y_2025=None), payments, [], {"2024", "2025"})
    assert [(f.code, f.period) for f in findings] == [("dividend_payments_missing", "2025")]
    assert "the year before's declared 3.88" in findings[0].message


def test_dividend_check_leaves_a_year_without_a_figure_or_a_payment_alone():
    # TKO's FY2024: no SEC figure and no payment between its 2023 dividend and its 2025 initiation, a real pause.
    payments = _payments(lambda ym: 0.97, skip={"2025-03", "2025-06", "2025-09", "2025-12"})
    assert check_dividend_completeness(_declared(y_2024=3.88, y_2025=None), payments, [], {"2025"}) == []


def test_dividend_check_without_secs_figure_is_silent_when_the_year_matches_the_year_before():
    # A gap with every payment there: a change of schedule (quarterly to semiannual), not a missing payment.
    payments = _payments(lambda ym: 0.97 if ym < "2025" else 1.94, skip={"2025-03", "2025-09"})
    assert check_dividend_completeness(_declared(y_2024=3.88, y_2025=None), payments, [], {"2025"}) == []


def test_dividend_check_without_secs_figure_skips_a_split_since_the_year_before():
    # The year before's figure is as filed, before the split, while Yahoo's payments are split-adjusted.
    payments = _payments(lambda ym: 0.97, skip={"2025-09", "2025-12"})
    splits = [{"date": "2024-05-01", "ratio": 2.0}]
    assert check_dividend_completeness(_declared(y_2024=7.76, y_2025=None), payments, splits, {"2025"}) == []



def test_dividend_check_skips_a_payment_whose_date_doesnt_parse():
    # BUG-025 (3): a malformed date raised ValueError, and _assess's catch-all dropped the whole quality report.
    payments = _payments(lambda ym: 0.97, skip={"2025-09", "2025-12"}) + [{"date": "2025-13-45", "amount": 0.97},
                                                                          {"date": "n/a", "amount": 0.97}]
    findings = check_dividend_completeness(_declared(y_2024=3.88, y_2025=3.88), payments, [], {"2024", "2025"})
    assert [(f.code, f.period) for f in findings] == [("dividend_payments_missing", "2025")]


def test_dividend_check_skips_a_year_whose_end_doesnt_parse():
    payments = _payments(lambda ym: 0.97, skip={"2025-09", "2025-12"})
    annual = {**_declared(y_2025=3.88), "2024": {"period_end": "2024-12-xx", "dividends_per_share": 3.88}}
    findings = check_dividend_completeness(annual, payments, [], {"2024", "2025"})
    assert [(f.code, f.period) for f in findings] == [("dividend_payments_missing", "2025")]


def test_dividend_check_reads_a_payment_without_a_finite_amount_as_one_without_an_amount():
    # BUG-025 (4): a NaN amount made the year's total NaN, and no total under NaN is a shortfall: the finding went
    # silent. Such a payment is read as one with no amount (left out), as before for None.
    nan = float("nan")
    for missing in (None, nan, float("inf")):
        payments = _payments(lambda ym: missing if ym == "2025-03" else 0.97, skip={"2025-09", "2025-12"})
        findings = check_dividend_completeness(_declared(y_2024=3.88, y_2025=3.88), payments, [], {"2024", "2025"})
        assert [(f.code, f.period) for f in findings] == [("dividend_payments_missing", "2025")], missing
        assert "sum to 0.97/share" in findings[0].message


# ---- BUG-025 (1) and (2), decided 2026-11-26: a recent usual interval; the schedule ends on the collection day ----


def _quarters(first_year, last_year, amount=0.70, day="15", skip=()):
    return [{"date": f"{y}-{m}-{day}", "amount": amount} for y in range(first_year, last_year + 1)
            for m in ("02", "05", "08", "11") if f"{y}-{m}" not in skip]


def test_dividend_check_measures_the_usual_interval_over_the_recent_payments():
    # DIS's shape: quarterly for years, twice a year since. Against the whole history's 91 days every half-year
    # interval was a gap, so a shortfall alone (a December declaration paid in January) was flagged.
    payments = _quarters(2005, 2019, 0.45) + [{"date": f"{y}-{m}-10", "amount": 0.45}
                                             for y in range(2020, 2027) for m in ("01", "07")]
    assert check_dividend_completeness(_declared(y_2025=1.20), payments, [], {"2025"}) == []


def test_dividend_check_sees_a_missed_quarter_of_a_payer_that_turned_quarterly():
    # CTAS's shape: once a year for decades, quarterly since 2020. A missed quarter (182 days) is no gap against the
    # whole history's 365 days; against the recent 91 it is.
    payments = [{"date": f"{y}-12-01", "amount": 2.8} for y in range(1975, 2020)]
    payments += _quarters(2020, 2026, skip={"2025-08"})
    findings = check_dividend_completeness(_declared(y_2025=2.80), payments, [], {"2025"})
    assert [(f.code, f.period) for f in findings] == [("dividend_payments_missing", "2025")]
    assert "2025-05-15 and 2025-11-15" in findings[0].message and "usual interval 92 days" in findings[0].message


@pytest.mark.parametrize("collected, flagged", [
    (date(2026, 11, 20), True),    # SWKS's shape: nothing since 2026-05-26, 178 days at a usual 91
    (date(2026, 9, 20), False),    # 117 days: under 1.7 intervals, the next payment may still come
    (None, False),                 # no collection day: the schedule ends at the last payment, as before
])
def test_dividend_check_ends_the_schedule_on_the_collection_day(collected, flagged):
    payments = _quarters(2021, 2026, skip={"2026-08", "2026-11"})
    payments = [p for p in payments if p["date"] != "2026-05-15"] + [{"date": "2026-05-26", "amount": 0.70}]
    annual = {"2026": {"period_end": "2026-10-02", "dividends_per_share": 2.80}}
    findings = check_dividend_completeness(annual, payments, [], {"2026"}, collected)
    assert [(f.code, f.period) for f in findings] == ([("dividend_payments_missing", "2026")] if flagged else [])
    if flagged:
        assert "between 2026-05-26 and 2026-11-20" in findings[0].message


# BUG-430: a restated year's quarters sum to the year as it stood when its nine months were filed; HPQ's FY2014
# revenue, $111.454B in its 10-Ks of 2014-15, $56.651B in its 10-K of 2016 (the record's).
_HPQ_QUARTERS = {"2014-01-31": _q(2014, 1, 28.154e9), "2014-04-30": _q(2014, 2, 27.309e9),
                 "2014-07-31": _q(2014, 3, 27.585e9), "2014-10-31": _q(2014, 4, 28.406e9)}


def test_quarters_that_sum_to_a_vintage_of_the_year_pass():
    annual = {"2014": {"revenue": 56.651e9}}
    vintages = {"2014": {"0001047469-14-009977": {"revenue": 111.454e9},
                         "0000047217-16-000093": {"revenue": 56.651e9}}}
    assert check_quarterly_sums(annual, _HPQ_QUARTERS, {"2014"}, vintages) == []


@pytest.mark.parametrize("vintages", [
    None,                                                          # no views given: the record alone, as before
    {"2014": {"a": {"revenue": 100.0e9}}},                         # a view that isn't their sum either
    {"2013": {"a": {"revenue": 111.454e9}}},                       # another year's view
    {"2014": {"a": {"net_income": 111.454e9}}},                    # another field's figure
    {"2014": {"a": {"revenue": 112.6e9}}},                         # just outside the tolerance (1%)
])
def test_quarters_that_sum_to_no_vintage_of_the_year_are_flagged(vintages):
    annual = {"2014": {"revenue": 56.651e9}}
    findings = check_quarterly_sums(annual, _HPQ_QUARTERS, {"2014"}, vintages)
    assert [(f.code, f.period) for f in findings] == [("quarterly_sum_mismatch", "2014")]


def test_a_vintage_within_the_tolerance_passes():
    annual = {"2014": {"revenue": 56.651e9}}
    assert check_quarterly_sums(annual, _HPQ_QUARTERS, {"2014"}, {"2014": {"a": {"revenue": 112.5e9}}}) == []
