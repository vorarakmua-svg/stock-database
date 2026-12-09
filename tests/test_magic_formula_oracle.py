"""BUG-436: qa/oracle/magic_formula_oracle.py recomputes the Magic Formula's inputs (EBIT, earnings yield, return on
capital) from the raw tables and gates them against what the scores store and rank. It must agree with the real
engine on a database holding each case, and fail, naming the company, where the engine's EBIT, EV or capital rule is
wrong (the mutant specs in qa/evidence/bug436-mutants.json break those rules in the code and expect these tests to
fail).
"""
import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

from src.exporters.sqlite_store import SQLiteStore
from src.parsers.calculated_metrics import CalculatedMetrics
from src.valuation.engine import compute_and_store

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("qa_magic_formula_oracle",
                                                  ROOT / "qa" / "oracle" / "magic_formula_oracle.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


oracle = _load()

BASE = {"current_assets": 400.0, "current_liabilities": 250.0, "cash_and_equivalents": 100.0, "ppe_net": 300.0,
        "long_term_debt": 200.0, "short_term_debt": 50.0, "interest_expense": 20.0, "operating_income": 150.0}


def year(**overrides):
    return {k: v for k, v in {**BASE, "pretax_income": None, **overrides}.items() if v is not None}


def figures(**overrides):
    f = {k: None for k in oracle.FA}
    f.update(year(**overrides))
    return f


# ---------- the oracle's own rules ----------

def test_ebit_is_operating_income_else_pretax_plus_interest_outside_banks_and_insurers():
    assert oracle.ebit_of(figures(), "general") == (150.0, None)
    derived = figures(operating_income=None, pretax_income=130.0)
    assert oracle.ebit_of(derived, "general") == (150.0, "interest")
    assert oracle.ebit_of({**derived, "interest_expense": None}, "general") == (130.0, "no interest")
    assert oracle.ebit_of(derived, "bank") == (None, None) and oracle.ebit_of(derived, "insurance") == (None, None)
    assert oracle.ebit_of(figures(operating_income=None), "general") == (None, None)


def test_net_debt_is_total_debt_less_cash_and_investments_and_unknown_when_interest_has_no_debt_tag():
    assert oracle.debt_figures(figures(short_term_investments=30.0)) == (120.0, "")
    free = figures(long_term_debt=None, short_term_debt=None, interest_expense=None, short_term_investments=30.0)
    assert oracle.debt_figures(free) == (-130.0, "")
    paying = figures(long_term_debt=None, short_term_debt=None)
    net, why = oracle.debt_figures(paying)
    assert net is None and "debt unknown" in why


def test_the_ratios_follow_the_definitions():
    m = oracle.magic_inputs(figures(), "general", 1000.0)
    assert m["ev"] == 1150.0 and m["ey"] == pytest.approx(150.0 / 1150.0)
    # (400 - 100) - (250 - 50) = 100 of working capital, plus 300 of PP&E.
    assert m["capital"] == 400.0 and m["roc"] == pytest.approx(150.0 / 400.0)
    funded = oracle.magic_inputs(figures(current_assets=150.0), "general", 1000.0)  # (150-100)-(250-50) < 0
    assert funded["capital"] == 300.0
    assert oracle.magic_inputs(figures(), "general", None)["ey"] is None
    assert oracle.magic_inputs(figures(), "bank", 1000.0)["ey"] is None
    assert oracle.magic_inputs(figures(ppe_net=None), "general", 1000.0)["roc"] is None
    assert oracle.magic_inputs(figures(), "general", 1000.0)["roc"] is not None
    assert oracle.magic_inputs(figures(), "general", -500.0)["ey"] is None  # EV of 0 or less


def test_the_rank_ranges_order_by_the_sum_of_the_two_ranks_and_share_ties():
    ranges, ey_ties, roc_ties = oracle.rank_ranges({"A": (0.10, 0.5), "B": (0.20, 0.4), "C": (0.05, 0.1),
                                                    "D": (0.20, 0.1)})
    # EY ranks B 1, D 1, A 3, C 4; ROC ranks A 1, B 2, C 3, D 3: sums B 3, A 4, D 4, C 7 (A and D tie).
    assert ranges["B"][:3] == (1, 1, 3) and ranges["A"][:3] == (2, 3, 4)
    assert ranges["D"][:3] == (2, 3, 4) and ranges["C"][:3] == (4, 4, 7)
    assert (ey_ties, roc_ties) == (1, 1)


# ---------- the oracle against the real engine ----------

#: ticker: (sector, market cap, the year as filed (overriding BASE, None leaving a field out)). EBIT varies so that the
#: ratios, and so the ranks, differ.
CASES = {
    "OPINC": ("general", 1000.0, {}),
    "DERIVED": ("general", 900.0, {"operating_income": None, "pretax_income": 160.0}),
    "NOINT": ("general", 800.0, {"operating_income": None, "pretax_income": 170.0, "interest_expense": None}),
    "NODEBT": ("general", 700.0, {"long_term_debt": None, "short_term_debt": None, "interest_expense": None,
                                  "short_term_investments": 60.0, "operating_income": 120.0}),
    "UNKNOWN": ("general", 650.0, {"long_term_debt": None, "short_term_debt": None, "operating_income": 110.0}),
    "FUNDED": ("general", 600.0, {"current_assets": 150.0, "operating_income": 90.0}),
    "NOPPE": ("general", 550.0, {"ppe_net": None, "operating_income": 95.0}),
    "SHORTD": ("general", 500.0, {"short_term_debt": 180.0, "operating_income": 85.0}),
    "SWEEP": ("general", 450.0, {"short_term_investments": 120.0, "operating_income": 70.0}),
    "ENERGY": ("energy", 400.0, {"operating_income": 130.0}),
    "UTIL": ("utility", 350.0, {"operating_income": 60.0}),
    "BANK": ("bank", 300.0, {"operating_income": 50.0}),
    "INSUR": ("insurance", 250.0, {"operating_income": None, "pretax_income": 45.0}),  # no EBIT derived
    "NEGEV": ("general", 100.0, {"long_term_debt": None, "short_term_debt": None, "interest_expense": None,
                                 "cash_and_equivalents": 400.0, "current_assets": 700.0}),  # EV below 0
}


def _seed(path, cases=CASES, stale=()):
    """Each case: three fiscal years (the first two with other figures), a snapshot, and the metrics_annual row the
    collector stores (CalculatedMetrics' own, with the sector's rules)."""
    store = SQLiteStore(db_path=path)
    conn = store._connect()
    store._create_schema(conn)
    for ticker, (sector, cap, over) in cases.items():
        conn.execute("INSERT INTO companies (ticker, sector_class) VALUES (?, ?)", (ticker, sector))
        for k, fy in enumerate((2023, 2024, 2025)):
            row = {"revenue": 1000.0 * (1 + k), "total_assets": 2000.0, "total_liabilities": 900.0,
                   "total_equity": 1100.0, "net_income": 100.0 + 10 * k, "eps_diluted": 1.0,
                   "weighted_avg_shares_diluted": 100.0, "shares_outstanding": 100.0,
                   **year(**over)}
            if k < 2 and "operating_income" in row:  # the earlier years differ, so a wrong year shows
                row["operating_income"] *= 3
            row = {c: v for c, v in row.items() if v is not None}
            cols = ["ticker", "fiscal_year", "period_end"] + list(row)
            conn.execute(f"INSERT INTO financials_annual ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                         [ticker, fy, f"{fy}-12-31"] + list(row.values()))
            metrics = CalculatedMetrics().calculate_all(row, sector=sector)
            mcols = [c for c in ("ebitda", "ebit", "ebit_basis", "net_debt", "total_debt", "free_cash_flow", "roic")
                     if metrics.get(c) is not None]
            mcols = ["ticker", "fiscal_year"] + mcols
            conn.execute(f"INSERT INTO metrics_annual ({', '.join(mcols)}) VALUES ({', '.join('?' * len(mcols))})",
                         [ticker, fy] + [metrics[c] for c in mcols[2:]])
        conn.execute("INSERT INTO market_snapshots (ticker, collected_at, current_price, market_cap, beta, "
                     "risk_free_rate) VALUES (?, '2026-02-25T10:00:00', 50.0, ?, 1.1, 0.04)", (ticker, cap))
        for m in range(1, 13 if ticker not in stale else 10):  # a stale company's bars stop in September 2025
            conn.execute("INSERT INTO price_bars (ticker, date, close) VALUES (?, ?, ?)",
                         (ticker, f"2025-{m:02d}-28", 40.0 + m))
        if ticker not in stale:
            conn.execute("INSERT INTO price_bars (ticker, date, close) VALUES (?, '2026-01-30', 50.0)", (ticker,))
    conn.commit()
    conn.close()
    return path


@pytest.fixture(scope="module")
def stored(tmp_path_factory):
    path = _seed(tmp_path_factory.mktemp("magic") / "m.db")
    assert compute_and_store(path) == len(CASES)
    return path


def _run(path, capsys):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        failures = oracle.run(db)
    finally:
        db.close()
    return failures, capsys.readouterr().out


def test_the_oracle_agrees_with_the_engine_on_every_kind_of_year(stored, capsys):
    failures, out = _run(stored, capsys)
    assert failures == [], out


def test_the_cases_are_valued_as_designed(stored):
    """The engine's own figures for the cases (so the test above compares the oracle with real ratios and ranks)."""
    db = sqlite3.connect(stored)
    q = {r[0]: r[1:] for r in db.execute("SELECT ticker, earnings_yield, return_on_capital, magic_formula_rank "
                                         "FROM quality_scores")}
    assert q["OPINC"][0] is not None and q["OPINC"][1] is not None and q["OPINC"][2] is not None
    assert q["DERIVED"][0] == pytest.approx(180.0 / (900.0 + 250.0 - 100.0))  # pretax 160 + interest 20
    assert q["NOINT"][0] == pytest.approx(170.0 / (800.0 + 250.0 - 100.0))
    assert q["NODEBT"][0] == pytest.approx(120.0 / (700.0 - 100.0 - 60.0))
    assert q["UNKNOWN"][0] is None and q["UNKNOWN"][1] is not None
    assert q["NOPPE"][1] is None
    assert q["FUNDED"][1] == pytest.approx(90.0 / 300.0)
    assert q["BANK"][0] is None and q["INSUR"][0] is None and q["UTIL"][2] is None
    assert q["NEGEV"][0] is None and q["NEGEV"][1] is not None  # EV of 0 or less: no yield, a return on capital


@pytest.mark.parametrize("column, ticker, value", [
    ("earnings_yield", "OPINC", 0.5),
    ("return_on_capital", "SHORTD", 0.9),
    ("earnings_yield", "NODEBT", None),
    ("return_on_capital", "FUNDED", None),
    ("earnings_yield", "BANK", 0.05),
])
def test_a_stored_ratio_that_is_not_the_recomputed_one_fails_naming_the_company(stored, tmp_path, capsys, column,
                                                                               ticker, value):
    copy = tmp_path / "altered.db"
    src, dst = sqlite3.connect(stored), sqlite3.connect(copy)
    src.backup(dst)
    src.close()
    dst.execute(f"UPDATE quality_scores SET {column} = ? WHERE ticker = ?", (value, ticker))
    dst.commit()
    dst.close()
    failures, out = _run(copy, capsys)
    assert failures and any(line.startswith(f"    {ticker} ") for line in out.splitlines()), out


def test_a_stored_ebit_or_rank_that_differs_fails(stored, tmp_path, capsys):
    copy = tmp_path / "altered.db"
    src, dst = sqlite3.connect(stored), sqlite3.connect(copy)
    src.backup(dst)
    src.close()
    dst.execute("UPDATE metrics_annual SET ebit = ebit + 5 WHERE ticker = 'OPINC' AND fiscal_year = 2025")
    dst.execute("UPDATE metrics_annual SET ebit_basis = NULL WHERE ticker = 'DERIVED' AND fiscal_year = 2025")
    dst.commit()
    failures, out = _run(copy, capsys)
    assert failures == ["EBIT and its basis"] and "OPINC FY2025" in out and "DERIVED FY2025" in out, out
    dst.execute("UPDATE metrics_annual SET ebit = ebit - 5 WHERE ticker = 'OPINC' AND fiscal_year = 2025")
    dst.execute("UPDATE quality_scores SET magic_formula_rank = magic_formula_rank + 3 WHERE ticker = 'OPINC'")
    dst.commit()
    dst.close()
    failures, out = _run(copy, capsys)
    assert "Magic Formula rank" in failures and "OPINC" in out, out


def test_a_company_the_rank_pass_set_aside_is_in_no_ranking(tmp_path, capsys):
    """BUG-437: a delisted company (its price bars stopped) keeps its ratios and has no rank, and no other company's
    rank counts it: GONE, the best of them all, would otherwise rank first."""
    cases = {**CASES, "GONE": ("general", 500.0, {"operating_income": 400.0})}
    path = _seed(tmp_path / "gone.db", cases, stale=("GONE",))
    assert compute_and_store(path) == len(cases)
    failures, out = _run(path, capsys)
    assert failures == [], out
    db = sqlite3.connect(path)
    gone = db.execute("SELECT earnings_yield, magic_formula_rank, na_reasons FROM quality_scores "
                      "WHERE ticker = 'GONE'").fetchone()
    assert gone[0] is not None and gone[1] is None and "ranks" in gone[2]
    assert "8 ranked" in out  # the eight that trade, not GONE as a ninth
    db.close()


def test_the_oracle_imports_nothing_from_src():
    text = (ROOT / "qa" / "oracle" / "magic_formula_oracle.py").read_text(encoding="utf-8")
    code = [ln for ln in text.splitlines() if ln.startswith(("import ", "from "))]
    assert not [ln for ln in code if "src" in ln.split()[1].split(".")[0:1]], code


# ---------- BUG-441: the delisted set, recomputed, and a floor on the ranked count ----------

def test_the_oracles_delisted_rule_is_more_than_30_days_before_the_lower_median_day():
    # The lower median of four days is the second earliest, 2026-01-29: C and D, 31 days before the upper one, aren't
    # delisted.
    latest = {"A": "2026-03-01", "B": "2026-03-01", "C": "2026-01-29", "D": "2026-01-29"}
    assert oracle.delisted_of(latest) == ({}, "2026-01-29")
    gone, market = oracle.delisted_of({"A": "2026-01-30", "B": "2026-01-30", "C": "2026-01-30", "D": "2025-12-31",
                                       "E": "2025-12-30"})
    assert market == "2026-01-30" and gone == {"E": "2025-12-30"}  # 31 days before; D, 30 days before, isn't
    assert oracle.delisted_of({}) == ({}, None)


def test_every_gate_fails_where_the_rank_pass_sets_every_company_aside(tmp_path, capsys, monkeypatch):
    # Review 47's probe: with every company counted delisted the engine ranks nobody, and the oracle passed.
    from src.valuation import listing
    monkeypatch.setattr(listing, "DELISTED_DAYS", -1)
    path = _seed(tmp_path / "all_gone.db")
    assert compute_and_store(path) == len(CASES)
    failures, out = _run(path, capsys)
    assert "delisted companies (stored na_reasons['ranks'])" in failures, out
    assert "Magic Formula rank" in failures, out
    assert any(f.startswith("ranked count") for f in failures), out
    assert "oracle 0, stored 14" in out, out


def _gone(tmp_path):
    cases = {**CASES, "GONE": ("general", 500.0, {"operating_income": 400.0})}
    path = _seed(tmp_path / "gone.db", cases, stale=("GONE",))
    assert compute_and_store(path) == len(cases)
    return path


def test_a_stored_set_aside_that_isnt_the_oracles_delisted_set_fails_naming_the_company(tmp_path, capsys):
    path = _gone(tmp_path)
    db = sqlite3.connect(path)
    db.execute("UPDATE quality_scores SET na_reasons = '{}' WHERE ticker = 'GONE'")
    db.commit()
    db.close()
    failures, out = _run(path, capsys)
    assert "delisted companies (stored na_reasons['ranks'])" in failures and "only oracle: GONE" in out, out


def test_a_rank_set_aside_without_the_rule_fails(tmp_path, capsys):
    path = _gone(tmp_path)
    db = sqlite3.connect(path)
    db.execute("UPDATE quality_scores SET na_reasons = '{\"ranks\": \"delisted\"}', magic_formula_rank = NULL "
               "WHERE ticker = 'OPINC'")
    db.commit()
    db.close()
    failures, out = _run(path, capsys)
    assert "delisted companies (stored na_reasons['ranks'])" in failures and "only stored: OPINC" in out, out
    assert "Magic Formula rank" in failures, out


def test_a_ranked_count_under_the_floor_fails(stored, tmp_path, capsys):
    copy = tmp_path / "unranked.db"
    src, dst = sqlite3.connect(stored), sqlite3.connect(copy)
    src.backup(dst)
    src.close()
    dst.execute("UPDATE quality_scores SET magic_formula_rank = NULL WHERE ticker NOT IN ('OPINC', 'DERIVED', "
                "'NOINT')")
    dst.commit()
    dst.close()
    failures, out = _run(copy, capsys)
    assert any(f.startswith("ranked count") for f in failures), out
    assert "3 stored ranks, 8 companies with both ratios" in out, out


def test_the_benchmarks_bars_are_no_companys(tmp_path):
    path = _seed(tmp_path / "bench.db")
    db = sqlite3.connect(path)
    db.execute("INSERT INTO price_bars (ticker, date, close) VALUES ('^GSPC', '2024-01-30', 4000.0)")
    db.commit()
    assert "^GSPC" not in oracle.Data(db).delisted
    db.close()
