"""BUG-374: a year that states no operating income takes EBIT = pretax income + interest expense (GuruFocus's EBIT),
marked as derived, outside banks and insurers. 61 companies' latest fiscal year tags no OperatingIncomeLoss (JNJ, LLY,
MRK, XOM, CVX, IBM, GE, DE, KLAC, ...), so the Magic Formula's earnings yield (EBIT / EV) and return on capital were
empty for them. The derivation is per year: 22 of the 61 tag operating income in earlier years (JNJ to FY2014, GE to
FY2012), and a year's metrics are its own figures' (calculate_all reads one year).
"""
import json
import sqlite3

import pytest

from src.exporters.sqlite_store import SQLiteStore
from src.models.stock_data import StockData
from src.parsers import calculated_metrics
from src.parsers.calculated_metrics import CalculatedMetrics
from src.scores.fundamentals import AnnualRow, Fundamentals
from src.scores.scores import Market, compute_scores
from src.valuation.engine import compute_and_store
from src.webapp.routes.pages import _SCREENER_LABELS
from tests.test_web_api_scores import _row as _score_row
from tests.test_web_api_scores import _seed as _seed_scores

#: The stored bases (metrics_annual.ebit_basis).
EBIT_FROM_PRETAX = "pretax income + interest expense"
EBIT_FROM_PRETAX_NO_INTEREST = "pretax income; no interest expense tagged, counted as 0"


def ebit_and_basis(*args):
    return calculated_metrics.ebit_and_basis(*args)


#: A year as JNJ files it: pretax income and interest expense, no operating income.
NO_OI = {"revenue": 1000.0, "pretax_income": 200.0, "interest_expense": 30.0, "income_tax_expense": 40.0,
         "net_income": 160.0, "total_equity": 500.0, "long_term_debt": 300.0, "cash_and_equivalents": 50.0,
         "depreciation_amortization": 25.0}


# ---------- the rule (calculated_metrics) ----------

def test_operating_income_is_ebit_where_it_is_filed():
    year = {**NO_OI, "operating_income": 210.0}
    assert ebit_and_basis(year) == (210.0, None)
    m = CalculatedMetrics().calculate_all(year)
    assert (m["ebit"], m["ebit_basis"]) == (210.0, None)


def test_a_year_without_operating_income_takes_pretax_income_plus_interest_expense():
    assert ebit_and_basis(NO_OI) == (230.0, EBIT_FROM_PRETAX)
    assert calculated_metrics.EBIT_FROM_PRETAX == EBIT_FROM_PRETAX
    m = CalculatedMetrics().calculate_all(NO_OI)
    assert m["ebit"] == pytest.approx(230.0) and m["ebit_basis"] == EBIT_FROM_PRETAX


def test_an_untagged_interest_counts_as_zero_and_says_so():
    # As the EPV's EBIT takes it (indicators.py): LLY, MRK and BMY tag their interest under a name not mapped.
    year = {k: v for k, v in NO_OI.items() if k != "interest_expense"}
    assert ebit_and_basis(year) == (200.0, EBIT_FROM_PRETAX_NO_INTEREST)
    assert calculated_metrics.EBIT_FROM_PRETAX_NO_INTEREST == EBIT_FROM_PRETAX_NO_INTEREST
    m = CalculatedMetrics().calculate_all(year)
    assert (m["ebit"], m["ebit_basis"]) == (200.0, EBIT_FROM_PRETAX_NO_INTEREST)


def test_a_loss_year_derives_a_negative_ebit():
    # DOW FY2025: pretax -2,511, interest 865.
    assert ebit_and_basis({"pretax_income": -2511.0, "interest_expense": 865.0}) == (-1646.0, EBIT_FROM_PRETAX)


def test_no_pretax_income_leaves_no_ebit():
    # CASY, NVR, PHM, PSX: neither figure is mapped in their latest year.
    year = {k: v for k, v in NO_OI.items() if k != "pretax_income"}
    assert ebit_and_basis(year) == (None, None)
    m = CalculatedMetrics().calculate_all(year)
    assert m["ebit"] is None and m["ebit_basis"] is None


@pytest.mark.parametrize("sector", ["bank", "insurance"])
def test_banks_and_insurers_keep_their_ebit_as_filed(sector):
    # A bank's interest is its cost of goods (deposits), an insurer's investment income is operating: pretax income
    # plus interest isn't their operating profit. The Magic Formula and the EPV leave them out anyway.
    assert ebit_and_basis(NO_OI, sector) == (None, None)
    m = CalculatedMetrics().calculate_all(NO_OI, sector=sector)
    assert m["ebit"] is None and m["ebit_basis"] is None
    # An insurer's filed operating income stays its EBIT.
    assert ebit_and_basis({**NO_OI, "operating_income": 210.0}, "insurance") == (210.0, None)
    assert CalculatedMetrics().calculate_all({**NO_OI, "operating_income": 210.0}, sector="insurance")["ebit"] == 210.0


@pytest.mark.parametrize("sector", [None, "general", "energy", "utility", "reit"])
def test_every_other_sector_derives(sector):
    assert ebit_and_basis(NO_OI, sector) == (230.0, EBIT_FROM_PRETAX)
    m = CalculatedMetrics().calculate_all(NO_OI, sector=sector)
    assert (m["ebit"], m["ebit_basis"]) == (230.0, EBIT_FROM_PRETAX)


def test_the_other_operating_income_metrics_stay_as_filed():
    # The decision names the Magic Formula's EBIT: NOPAT, ROIC, operating margin and interest coverage still read
    # operating income, and EBITDA keeps its own fallback (net income + interest + taxes + D&A).
    m = CalculatedMetrics().calculate_all(NO_OI)
    assert m["nopat"] is None and m["roic"] is None
    assert m["operating_margin"] is None and m["interest_coverage"] is None
    assert m["ebitda"] == pytest.approx(160.0 + 30.0 + 40.0 + 25.0)


def test_the_rule_is_per_year():
    # JNJ: operating income through FY2014, none since. Each year is its own.
    years = {"2014": {**NO_OI, "operating_income": 180.0}, "2025": dict(NO_OI)}
    hist = CalculatedMetrics().calculate_historical(years)
    assert (hist["2014"]["ebit"], hist["2014"]["ebit_basis"]) == (180.0, None)
    assert (hist["2025"]["ebit"], hist["2025"]["ebit_basis"]) == (230.0, EBIT_FROM_PRETAX)


# ---------- the data: metrics_annual.ebit and its basis ----------

def _stock(sector=None):
    s = StockData(ticker="JNJX", cik="000", company_name="JNJX Inc.")
    s.sector_class = sector
    s.financials_annual = {"2014": {"fiscal_year": 2014, **NO_OI, "operating_income": 180.0},
                           "2025": {"fiscal_year": 2025, **NO_OI}}
    s.calculated_metrics = {"historical": CalculatedMetrics().calculate_historical(s.financials_annual,
                                                                                   sector=sector)}
    s.add_source("sec_edgar")
    return s


def test_metrics_annual_stores_the_derived_ebit_and_its_basis(tmp_path):
    SQLiteStore(tmp_path / "stock.db").export([_stock()])
    conn = sqlite3.connect(tmp_path / "stock.db")
    rows = dict((fy, (e, b)) for fy, e, b in conn.execute(
        "SELECT fiscal_year, ebit, ebit_basis FROM metrics_annual WHERE ticker = 'JNJX'"))
    assert rows == {2014: (180.0, None), 2025: (230.0, EBIT_FROM_PRETAX)}
    # The basis is text beside the figures, not a numeric metric the screener filters on.
    assert dict((r[1], r[2]) for r in conn.execute("PRAGMA table_info(metrics_annual)"))["ebit_basis"] == "TEXT"


def test_an_older_metrics_table_gains_the_basis_column(tmp_path):
    db = tmp_path / "stock.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE metrics_annual (ticker TEXT NOT NULL, fiscal_year INTEGER NOT NULL, ebit REAL, "
                 "PRIMARY KEY (ticker, fiscal_year))")
    conn.commit()
    conn.close()
    SQLiteStore(db).export([_stock()])
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT ebit, ebit_basis FROM metrics_annual WHERE ticker = 'JNJX' AND fiscal_year = 2025"
                        ).fetchone() == (230.0, EBIT_FROM_PRETAX)


def test_a_bank_stores_no_derived_ebit(tmp_path):
    SQLiteStore(tmp_path / "stock.db").export([_stock("bank")])
    conn = sqlite3.connect(tmp_path / "stock.db")
    assert conn.execute("SELECT ebit, ebit_basis FROM metrics_annual WHERE ticker = 'JNJX' AND fiscal_year = 2025"
                        ).fetchone() == (None, None)


def test_a_fill_only_run_derives_on_the_year_as_stored(tmp_path):
    # BUG-179's path: a run that only fills computes the year's metrics on the stored figures.
    db = tmp_path / "stock.db"
    old = _stock()
    old.calculated_metrics = {"historical": {"2014": {"ebit": 180.0}, "2025": {"ebit": None}}}  # a run before
    SQLiteStore(db).export([old])
    s = StockData(ticker="JNJX", cik="000", company_name="JNJX Inc.")
    s.predecessor_error = "the predecessor's filings couldn't be read"
    s.financials_annual = {"2025": {"fiscal_year": 2025, "revenue": 1000.0}}
    s.calculated_metrics = {"historical": {"2025": {"ebit": None}}}
    s.add_source("sec_edgar")
    SQLiteStore(db).export([s])
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT ebit, ebit_basis FROM metrics_annual WHERE ticker = 'JNJX' AND fiscal_year = 2025"
                        ).fetchone() == (230.0, EBIT_FROM_PRETAX)


def test_the_screener_label_says_what_ebit_is():
    assert _SCREENER_LABELS["ebit"] == "EBIT (pretax income + interest where no operating income)"


# ---------- the Magic Formula (scores) ----------

def _year(fy, **figures):
    base = dict(net_income=100.0, total_assets=1050.0, operating_cash_flow=130.0, long_term_debt=280.0,
                short_term_debt=20.0, current_assets=450.0, current_liabilities=210.0, revenue=1000.0,
                gross_profit=420.0, cost_of_revenue=580.0, operating_income=150.0, retained_earnings=500.0,
                total_liabilities=600.0, accounts_receivable=100.0, ppe_net=300.0, depreciation_amortization=30.0,
                sga_expense=200.0, investing_cash_flow=-50.0, interest_expense=15.0, income_tax_expense=25.0,
                pretax_income=125.0, cash_and_equivalents=80.0, total_equity=450.0, roic=0.15, ebit=150.0,
                net_debt=220.0, ebitda=180.0)
    base.update(figures)
    return AnnualRow(fiscal_year=fy, period_end=f"{fy}-12-31", shares=100.0, eps=1.0, figures=base)


def _scores(sector="general", **latest):
    f = Fundamentals(ticker="AAA", sector_class=sector, rows=[_year(2024), _year(2025, **latest)])
    return compute_scores(f, Market(market_cap=2000.0, risk_free_rate=0.04, beta=1.2, price=20.0))


#: Greenblatt's capital in _year: (450 - 80) - (210 - 20) + 300; EV 2000 + 220.
CAPITAL, EV = 480.0, 2220.0


def test_the_magic_formula_ranks_a_year_without_operating_income_on_the_derived_ebit():
    # metrics_annual as stored before the fix (ebit empty): the scores derive it from the year's figures.
    s = _scores(operating_income=None, ebit=None)
    assert s.earnings_yield == pytest.approx(140.0 / EV)
    assert s.return_on_capital == pytest.approx(140.0 / CAPITAL)
    assert "magic_formula" not in s.na_reasons
    assert s.magic_formula_note == "EBIT is pretax income plus interest expense: FY2025 files no operating income"


def test_the_note_says_when_the_interest_counted_as_zero():
    s = _scores(operating_income=None, ebit=None, interest_expense=None)
    assert s.earnings_yield == pytest.approx(125.0 / EV)
    assert s.magic_formula_note == ("EBIT is pretax income, no interest expense tagged (counted as 0): FY2025 files "
                                    "no operating income")


def test_a_filed_operating_income_has_no_note():
    s = _scores()
    assert s.earnings_yield == pytest.approx(150.0 / EV) and s.magic_formula_note is None


def test_without_pretax_income_either_the_reason_names_both():
    s = _scores(operating_income=None, ebit=None, pretax_income=None)
    assert s.earnings_yield is None and s.return_on_capital is None
    assert s.na_reasons["magic_formula"] == "no operating income or pretax income (EBIT)"
    assert s.magic_formula_note is None


def test_the_other_scores_keep_operating_income():
    # Altman's EBIT / TA and the ROIC reason are outside the decision: they stay on operating income as filed.
    s = _scores(operating_income=None, ebit=None, roic=None)
    assert s.altman_z is None and "operating income" in s.na_reasons["altman"]
    assert s.na_reasons["roic"] == "no ROIC: no operating income"


@pytest.mark.parametrize("sector", ["bank", "insurance", "utility", "reit"])
def test_the_sectors_the_magic_formula_leaves_out_get_no_note(sector):
    s = _scores(sector=sector, operating_income=None, ebit=None)
    assert s.na_reasons["magic_formula"] == "the Magic Formula leaves out banks, insurers, utilities and REITs"
    assert s.magic_formula_note is None


def _seed_engine(db_path):
    """Two general companies with ten years each; BBB files no operating income in any year (as XOM)."""
    store = SQLiteStore(db_path=db_path)
    conn = store._connect()
    store._create_schema(conn)
    for ticker in ("AAA", "BBB"):
        conn.execute("INSERT INTO companies (ticker, sector_class) VALUES (?, 'general')", (ticker,))
        for i, fy in enumerate(range(2016, 2026)):
            revenue = 1000e6 * 1.05 ** i
            ni = 0.1 * revenue
            oi = None if ticker == "BBB" else 0.15 * revenue
            conn.execute(
                "INSERT INTO financials_annual (ticker, fiscal_year, period_end, revenue, net_income, total_equity, "
                "eps_diluted, weighted_avg_shares_diluted, shares_outstanding, total_assets, current_assets, "
                "current_liabilities, total_liabilities, retained_earnings, operating_income, pretax_income, "
                "interest_expense, operating_cash_flow, investing_cash_flow, long_term_debt, cash_and_equivalents, "
                "gross_profit, ppe_net) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ticker, fy, f"{fy}-12-31", revenue, ni, 4 * revenue, ni / 100e6, 100e6, 100e6, 6 * revenue,
                 2 * revenue, revenue, 2 * revenue, 3 * revenue, oi, 0.13 * revenue, 0.02 * revenue,
                 0.13 * revenue, -0.05 * revenue, revenue, 0.2 * revenue, 0.4 * revenue, 2 * revenue))
            conn.execute(
                "INSERT INTO metrics_annual (ticker, fiscal_year, ebit, ebitda, free_cash_flow, roic, "
                "operating_margin, total_debt) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (ticker, fy, oi, 0.2 * revenue, 0.08 * revenue, 0.12, 0.15, revenue))
        conn.execute("INSERT INTO market_snapshots (ticker, collected_at, current_price, market_cap, beta, "
                     "risk_free_rate) VALUES (?, '2026-02-25T10:00:00', 50.0, 5.0e9, 1.1, 0.04)", (ticker,))
    conn.commit()
    conn.close()
    return db_path


def test_the_engine_ranks_both_and_stores_the_note(tmp_path):
    db = _seed_engine(tmp_path / "s.db")
    compute_and_store(db)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = {r["ticker"]: dict(r) for r in conn.execute("SELECT * FROM quality_scores")}
    b = rows["BBB"]
    revenue = 1000e6 * 1.05 ** 9
    # EBIT = pretax 13% + interest 2% of revenue; EV = the market cap (no net debt stored in metrics_annual).
    assert b["earnings_yield"] == pytest.approx(0.15 * revenue / 5.0e9)
    assert b["return_on_capital"] == pytest.approx(0.15 * revenue / ((2 * revenue - 0.2 * revenue) - revenue
                                                                     + 2 * revenue))
    assert sorted(r["magic_formula_rank"] for r in rows.values()) == [1, 2]
    na = json.loads(b["na_reasons"])
    assert "magic_formula" not in na
    assert na["magic_formula_note"] == ("EBIT is pretax income plus interest expense: FY2025 files no operating "
                                        "income")
    assert "magic_formula_note" not in json.loads(rows["AAA"]["na_reasons"])


# ---------- the API and the STAT tab ----------

def test_the_api_and_the_stat_tab_show_the_note(client, web_db):
    note = "EBIT is pretax income plus interest expense: FY2025 files no operating income"
    _seed_scores(web_db, row=_score_row(na_reasons=json.dumps({"magic_formula_note": note})))
    assert client.get("/api/stocks/AAA/scores").json()["magic_formula"]["note"] == note
    html = client.get("/ui/stocks/AAA/scores").text
    assert "earnings yield 5.0%, return on capital 40.0%; " + note in html


def test_a_filed_ebit_has_no_note_in_the_api(client, web_db):
    _seed_scores(web_db)
    assert client.get("/api/stocks/AAA/scores").json()["magic_formula"]["note"] is None
