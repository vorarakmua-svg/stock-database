"""BUG-431's R1: reading the 2024 taxonomy's interest lines gave debt-free filers an interest figure (VRTX $13.3M
on its finance leases, INCY, DECK, TPL, P), and any interest with no debt tagged read as a debt the mapping misses
(read_debt, BUG-189): their debt, net debt, ROIC, WACC, EPV and Magic Formula rank went unknown. Interest at most
0.2% of the year's revenue, with no debt issued or repaid in the year and no long-term debt the year before, proves
no debt; the latest years whose interest is an unread debt run from 0.36% (SNDK) up (F 0.67%, KKR 14%).
"""
import importlib.util
import sys
from pathlib import Path

import pytest

from src.scores import fundamentals
from src.scores.fundamentals import interest_proves_debt, load_fundamentals, no_debt, read_debt
from src.valuation.history_inputs import load_history_inputs
from tests.test_scores_fundamentals import _db as _scores_db
from tests.test_valuation_history_inputs import _AFTER_FY2024
from tests.test_valuation_history_inputs import _db as _history_db

ROOT = Path(__file__).resolve().parents[1]

#: VRTX FY2025: no debt tagged, $13.3M of interest on $12,001M of revenue, $25.0B of cash and investments.
VRTX = {"revenue": 12001.3e6, "interest_expense": 13.3e6, "cash_and_equivalents": 5.0e9,
        "short_term_investments": 2.0e9, "total_equity": 18.0e9}


def test_the_share_is_two_tenths_of_a_percent():
    assert fundamentals.INTEREST_PROOF_SHARE == 0.002


def test_a_finance_leases_interest_proves_no_debt():
    figures = dict(VRTX)
    assert not interest_proves_debt(figures)
    assert no_debt(figures, "general")
    assert read_debt(figures, "general") is False
    assert figures["total_debt"] == 0.0 and figures["net_debt"] == -7.0e9


@pytest.mark.parametrize("share, proves", [(0.002, False), (0.00201, True), (0.0067, True)])
def test_interest_above_the_share_proves_a_debt(share, proves):
    # F FY2025: $1,254M of interest, 0.67% of its revenue, and no debt tag read: unknown, as before.
    figures = {**VRTX, "interest_expense": share * VRTX["revenue"]}
    assert interest_proves_debt(figures) is proves
    assert read_debt(figures, "general") is proves
    assert (figures["total_debt"] is None) is proves


@pytest.mark.parametrize("moved", [{"debt_issued": 5.0e8}, {"debt_repaid": 1.0e8}])
def test_debt_issued_or_repaid_in_the_year_proves_it(moved):
    figures = {**VRTX, **moved}
    assert interest_proves_debt(figures)
    assert read_debt(figures, "general") is True


def test_long_term_debt_the_year_before_proves_it():
    # PANW FY2024: $8.3M of interest (0.10% of revenue) beside $964M of convertible notes no tag here reads; FY2023
    # read $1,992M of long-term debt.
    assert interest_proves_debt(dict(VRTX), prior_long_term_debt=1991.5e6)
    assert read_debt(dict(VRTX), "general", 1991.5e6) is True
    assert not interest_proves_debt(dict(VRTX), prior_long_term_debt=0.0)


@pytest.mark.parametrize("revenue", [None, 0.0, -5.0e6])
def test_a_year_without_revenue_has_its_interest_prove_it(revenue):
    assert interest_proves_debt({**VRTX, "revenue": revenue})


def test_no_interest_proves_nothing():
    assert not interest_proves_debt({**VRTX, "interest_expense": None})
    assert not interest_proves_debt({**VRTX, "interest_expense": 0.0})


@pytest.mark.parametrize("sector", ["bank", "insurance"])
def test_banks_and_insurers_read_any_interest_as_before(sector):
    # The share is for operating companies: a bank's or insurer's interest with no debt tagged stays unknown debt.
    assert not no_debt(dict(VRTX), sector)
    assert read_debt(dict(VRTX), sector) is True
    assert read_debt({**VRTX, "interest_expense": None}, sector) is False  # as filed


def test_the_scores_read_the_year_before_s_long_term_debt(tmp_path):
    conn = _scores_db(tmp_path)  # AAA tags no debt and no interest; revenue grows from $1.0B
    revenue = conn.execute("SELECT revenue FROM financials_annual WHERE ticker = 'AAA' AND fiscal_year = 2024"
                           ).fetchone()[0]
    conn.execute("UPDATE financials_annual SET interest_expense = ? WHERE fiscal_year = 2024", (0.001 * revenue,))
    conn.commit()
    row = {r.fiscal_year: r for r in load_fundamentals(conn, "AAA").rows}[2024]
    assert not row.debt_unknown and row.figures["total_debt"] == 0.0
    conn.execute("UPDATE financials_annual SET long_term_debt = 5.0e8 WHERE fiscal_year = 2023")
    conn.commit()
    row = {r.fiscal_year: r for r in load_fundamentals(conn, "AAA").rows}[2024]
    assert row.debt_unknown and row.figures["total_debt"] is None
    conn.execute("UPDATE financials_annual SET long_term_debt = NULL WHERE fiscal_year = 2023")
    conn.execute("UPDATE financials_annual SET debt_repaid = 1.0e8 WHERE fiscal_year = 2024")
    conn.commit()
    assert {r.fiscal_year: r for r in load_fundamentals(conn, "AAA").rows}[2024].debt_unknown


@pytest.mark.parametrize("fy2023_debt, missing", [(None, []), (9.0e8, _AFTER_FY2024)])
def test_the_history_reads_a_10k_by_the_same_rule(tmp_path, fy2023_debt, missing):
    # As test_a_quarter_lacks_its_debt_by_the_10k_before_it: FY2024's 10-K tags no debt and $2M of interest on $4B
    # of revenue, so its quarters have no debt to lack, unless FY2023's 10-K read long-term debt.
    conn = _history_db(tmp_path)
    conn.execute("UPDATE financials_annual SET long_term_debt = 9.0e8 WHERE fiscal_year = 2025")
    conn.execute("UPDATE financials_annual SET interest_expense = 2.0e6, revenue = 4.0e9 WHERE fiscal_year = 2024")
    conn.execute("INSERT INTO financials_annual (ticker, fiscal_year, period_end, long_term_debt) "
                 "VALUES ('AAA', 2023, '2023-12-31', ?)", (fy2023_debt,))
    conn.execute("UPDATE financials_ttm SET long_term_debt = NULL WHERE period_end < '2025-12-31'")
    by_end = {p.period_end: p for p in load_history_inputs(conn, "AAA").points}
    assert [end for end in _AFTER_FY2024 if by_end[end].debt_missing] == missing


def _oracle(name):
    spec = importlib.util.spec_from_file_location(f"qa_{name}_r1", ROOT / "qa" / "oracle" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


#: A year as the magic formula oracle reads it: VRTX's figures, no debt tagged.
_ORACLE_YEAR = {"operating_income": 4.6e9, "pretax_income": 4.6e9, "interest_expense": 13.3e6,
                "current_assets": 9.0e9, "current_liabilities": 4.0e9, "cash_and_equivalents": 5.0e9,
                "short_term_investments": 2.0e9, "ppe_net": 1.5e9, "long_term_debt": None, "short_term_debt": None,
                "commercial_paper": None, "revenue": 12001.3e6, "debt_issued": None, "debt_repaid": None}


@pytest.mark.parametrize("changes, prior, known", [
    ({}, None, True), ({"interest_expense": 0.0067 * 12001.3e6}, None, False), ({"debt_repaid": 1.0e8}, None, False),
    ({"debt_issued": 1.0e8}, None, False), ({}, 1.9e9, False), ({"revenue": None}, None, False)])
def test_the_oracles_read_the_same_rule(changes, prior, known):
    year = {**_ORACLE_YEAR, **changes}
    magic = _oracle("magic_formula_oracle")
    net_debt, why = magic.debt_figures(year, prior)
    assert (net_debt == -7.0e9) if known else (net_debt is None and why.startswith("debt unknown"))
    ind = _oracle("indicators_oracle")
    data = ind.Data.__new__(ind.Data)
    data.fa = {"AAA": {2025: year, 2024: {"long_term_debt": prior}}}
    data.ma_debt = {}
    owed, reading = ind.debt(data, "AAA", 2025, year, "general")
    assert (owed, reading) == ((0.0, "none") if known else (None, "unknown"))
