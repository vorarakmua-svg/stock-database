"""BUG-433: EBITDA is on EBIT's basis. Where a year states no operating income, EBIT is pretax income plus interest
expense (BUG-374), and EBITDA's fallback was net income + interest + taxes + D&A: net income to the parent, after
discontinued operations, while pretax income is consolidated and continuing. 88 derived years showed EBIT above
EBITDA (BX FY2025 EBIT 7,680M, EBITDA 4,787M; KKR, IBKR, APO, ARES; DD with a discontinued loss). The user's decision
(2026-12-08): EBITDA = EBIT + D&A, the EBIT that ebit_and_basis gives, so EBITDA's fallback is consolidated pretax
income + interest + D&A and a year's EBIT never exceeds its EBITDA while D&A isn't negative. The user's variant
(2026-12-08): only where a year states neither operating nor pretax income (no EBIT on any basis) does EBITDA keep the
net-income fallback, marked by metrics_annual.ebitda_basis.
"""
import sqlite3

import pytest

from src.exporters.sqlite_store import SQLiteStore
from src.models.stock_data import StockData
from src.parsers import calculated_metrics
from src.parsers.calculated_metrics import CalculatedMetrics
from src.valuation.history_inputs import load_history_inputs
from tests.test_valuation_history_inputs import _db as _history_db

#: BX FY2025 as stored (M): no operating income; consolidated pretax 7,680 with no interest tagged; net income to the
#: parent 2,980 (the rest to non-controlling interests); taxes 1,021; D&A 51 (illustrative).
BX = {"revenue": 13_000.0, "pretax_income": 7_680.0, "net_income": 2_980.0, "income_tax_expense": 1_021.0,
      "depreciation_amortization": 51.0, "total_equity": 20_000.0, "long_term_debt": 12_000.0,
      "cash_and_equivalents": 2_400.0}
#: DD FY2024-like: continuing pretax 513, interest 400, net income -779 after a discontinued loss, D&A 1,500.
DD = {"revenue": 12_000.0, "pretax_income": 513.0, "interest_expense": 400.0, "net_income": -779.0,
      "income_tax_expense": 300.0, "depreciation_amortization": 1_500.0, "long_term_debt": 7_000.0,
      "cash_and_equivalents": 1_800.0}


def test_ebitda_without_operating_income_is_pretax_income_plus_interest_plus_da():
    m = CalculatedMetrics().calculate_all(DD)
    assert m["ebit"] == pytest.approx(913.0)
    assert m["ebitda"] == pytest.approx(513.0 + 400.0 + 1_500.0)  # not -779 + 400 + 300 + 1,500


def test_an_untagged_interest_counts_as_zero_in_ebitda_too():
    m = CalculatedMetrics().calculate_all(BX)
    assert m["ebit"] == pytest.approx(7_680.0)
    assert m["ebitda"] == pytest.approx(7_680.0 + 51.0)  # not 2,980 + 1,021 + 51 = 4,052


def test_ebit_is_never_above_ebitda():
    for year in (BX, DD, {**DD, "operating_income": 950.0}):
        m = CalculatedMetrics().calculate_all(year)
        assert m["ebitda"] == pytest.approx(m["ebit"] + year["depreciation_amortization"])
        assert m["ebit"] <= m["ebitda"]


def test_a_filed_operating_income_keeps_its_ebitda():
    assert CalculatedMetrics().calculate_all({**DD, "operating_income": 950.0})["ebitda"] == pytest.approx(2_450.0)


def ebitda_and_basis(*args):
    return calculated_metrics.ebitda_and_basis(*args)


#: The stored basis (metrics_annual.ebitda_basis) of the net-income fallback.
EBITDA_FROM_NET_INCOME = "net income + interest + taxes + D&A; no operating or pretax income"
NO_PRETAX = {k: v for k, v in DD.items() if k != "pretax_income"}


def test_no_operating_or_pretax_income_keeps_the_net_income_fallback_and_says_so():
    # CASY, NVR, PHM, PSX and several REITs' years file neither: no EBIT, so EBITDA keeps the former fallback.
    assert calculated_metrics.EBITDA_FROM_NET_INCOME == EBITDA_FROM_NET_INCOME
    m = CalculatedMetrics().calculate_all(NO_PRETAX)
    assert m["ebit"] is None
    assert m["ebitda"] == pytest.approx(-779.0 + 400.0 + 300.0 + 1_500.0)
    assert m["ebitda_basis"] == EBITDA_FROM_NET_INCOME
    assert m["ebitda_margin"] == pytest.approx(1_421.0 / 12_000.0)


def test_the_fallback_counts_an_untagged_interest_or_tax_as_zero():
    year = {k: v for k, v in NO_PRETAX.items() if k not in ("interest_expense", "income_tax_expense")}
    assert ebitda_and_basis(year) == (pytest.approx(-779.0 + 1_500.0), EBITDA_FROM_NET_INCOME)


def test_no_net_income_either_leaves_no_ebitda():
    year = {k: v for k, v in NO_PRETAX.items() if k != "net_income"}
    assert ebitda_and_basis(year) == (None, None)


def test_ebitda_on_ebits_basis_has_no_ebitda_basis():
    assert ebitda_and_basis(DD)[1] is None
    assert ebitda_and_basis({**DD, "operating_income": 950.0})[1] is None
    assert CalculatedMetrics().calculate_all(BX)["ebitda_basis"] is None


def test_no_da_leaves_no_ebitda():
    year = {k: v for k, v in DD.items() if k != "depreciation_amortization"}
    assert CalculatedMetrics().calculate_all(year)["ebitda"] is None


def test_yahoos_ebitda_still_fills_a_year_with_no_ebitda():
    year = {k: v for k, v in NO_PRETAX.items() if k != "net_income"}
    m = CalculatedMetrics().calculate_all(year, valuation={"ebitda": 2_000.0})
    assert (m["ebitda"], m["ebitda_source"], m["ebitda_basis"]) == (2_000.0, "yahoo", None)


def test_the_ratios_on_ebitda_follow_the_basis():
    m = CalculatedMetrics().calculate_all(DD, market_data={"market_cap": 20_000.0})
    assert m["ebitda_margin"] == pytest.approx(2_413.0 / 12_000.0)
    assert m["debt_to_ebitda"] == pytest.approx(7_000.0 / 2_413.0)
    assert m["ev_to_ebitda"] == pytest.approx((20_000.0 + 7_000.0 - 1_800.0) / 2_413.0)


@pytest.mark.parametrize("sector", ["bank", "insurance"])
def test_banks_and_insurers_have_no_ebitda(sector):
    # Their EBIT isn't derived (BUG-374), so with pretax income but no operating income there is no EBITDA either;
    # with neither, the net-income fallback as before. Their EBITDA is suppressed besides (BUG-134), with its basis.
    assert CalculatedMetrics()._calculate_ebitda(DD, sector) is None
    assert ebitda_and_basis(NO_PRETAX, sector) == (pytest.approx(1_421.0), EBITDA_FROM_NET_INCOME)
    for year in (DD, NO_PRETAX):
        m = CalculatedMetrics().calculate_all(year, sector=sector)
        assert m["ebitda"] is None and m["ebitda_basis"] is None


def test_metrics_annual_stores_ebitda_on_ebits_basis(tmp_path):
    s = StockData(ticker="BXX", cik="000", company_name="BXX Inc.")
    s.financials_annual = {"2025": {"fiscal_year": 2025, **BX}}
    s.calculated_metrics = {"historical": CalculatedMetrics().calculate_historical(s.financials_annual)}
    s.add_source("sec_edgar")
    SQLiteStore(tmp_path / "stock.db").export([s])
    conn = sqlite3.connect(tmp_path / "stock.db")
    ebit, ebitda = conn.execute("SELECT ebit, ebitda FROM metrics_annual WHERE ticker = 'BXX'").fetchone()
    assert (ebit, ebitda) == (pytest.approx(7_680.0), pytest.approx(7_731.0))


def _no_pretax_stock():
    s = StockData(ticker="PHMX", cik="000", company_name="PHMX Inc.")
    s.financials_annual = {"2024": {"fiscal_year": 2024, **DD}, "2025": {"fiscal_year": 2025, **NO_PRETAX}}
    s.calculated_metrics = {"historical": CalculatedMetrics().calculate_historical(s.financials_annual)}
    s.add_source("sec_edgar")
    return s


def test_metrics_annual_stores_the_ebitda_basis(tmp_path):
    SQLiteStore(tmp_path / "stock.db").export([_no_pretax_stock()])
    conn = sqlite3.connect(tmp_path / "stock.db")
    rows = {fy: (e, b) for fy, e, b in conn.execute(
        "SELECT fiscal_year, ebitda, ebitda_basis FROM metrics_annual WHERE ticker = 'PHMX'")}
    assert rows == {2024: (pytest.approx(2_413.0), None), 2025: (pytest.approx(1_421.0), EBITDA_FROM_NET_INCOME)}
    assert dict((r[1], r[2]) for r in conn.execute("PRAGMA table_info(metrics_annual)"))["ebitda_basis"] == "TEXT"


def test_an_older_metrics_table_gains_the_ebitda_basis_column(tmp_path):
    db = tmp_path / "stock.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE metrics_annual (ticker TEXT NOT NULL, fiscal_year INTEGER NOT NULL, ebitda REAL, "
                 "ebit_basis TEXT, PRIMARY KEY (ticker, fiscal_year))")
    conn.commit()
    conn.close()
    SQLiteStore(db).export([_no_pretax_stock()])
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT ebitda_basis FROM metrics_annual WHERE ticker = 'PHMX' AND fiscal_year = 2025"
                        ).fetchone() == (EBITDA_FROM_NET_INCOME,)


def test_the_trailing_years_ebitda_in_the_history_is_on_ebits_basis(tmp_path):
    # EV/EBITDA's monthly multiple divides by the trailing year's EBITDA (history_inputs via calculate_all).
    conn = _history_db(tmp_path)
    conn.execute("UPDATE financials_ttm SET operating_income = NULL, pretax_income = 6.0e8, interest_expense = 0.5e8, "
                 "income_tax_expense = 1.0e8, net_income = 2.0e8")
    conn.commit()
    p = load_history_inputs(conn, "AAA").points[-1]
    assert p.ebitda == pytest.approx(6.0e8 + 0.5e8 + 1.0e8)  # not 2.0 + 0.5 + 1.0 + 1.0 (net income to the parent)


def test_a_trailing_year_without_operating_or_pretax_income_keeps_the_net_income_fallback(tmp_path):
    conn = _history_db(tmp_path)
    conn.execute("UPDATE financials_ttm SET operating_income = NULL, pretax_income = NULL, interest_expense = 0.5e8, "
                 "income_tax_expense = 1.0e8, net_income = 2.0e8")
    conn.commit()
    p = load_history_inputs(conn, "AAA").points[-1]
    assert p.ebitda == pytest.approx(2.0e8 + 0.5e8 + 1.0e8 + 1.0e8)
