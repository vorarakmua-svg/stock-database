"""BUG-442: qa/oracle/scores_oracle.py leaves a delisted company (BUG-437) out of every ranking it recomputes (the
universe's and sector's percentiles, the Magic Formula's and the industries'), by its own reading of price_bars, and
gates the stored set-aside (na_reasons["ranks"]) against that reading. It ranked a delisted company, so its rank gate
would fail once a refresh put KVUE past 30 days.
"""
import importlib.util
import sqlite3
import sys
from pathlib import Path

from src.valuation.engine import compute_and_store
from tests.test_magic_formula_oracle import CASES, _seed

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("qa_scores_oracle_delisted",
                                                  ROOT / "qa" / "oracle" / "scores_oracle.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


oracle = _load()

GONE = {**CASES, "GONE": ("general", 500.0, {"operating_income": 400.0})}  # the best of them all, delisted


def _stored(path, cases=GONE, sic=False):
    _seed(path, cases, stale=("GONE",))
    if sic:  # one industry: every company in SIC 2834
        db = sqlite3.connect(path)
        db.execute("UPDATE companies SET sic = '2834', sic_description = 'Pharmaceutical Preparations'")
        db.commit()
        db.close()
    assert compute_and_store(path) == len(cases)
    return path


def _gates(path):
    """The delisted, rank and industry gates over *path*: (the failed ones, the oracle's ranks, its industries)."""
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        d = oracle.Data(db)
        failures = []
        oracle.check_delisted(d, failures)
        ours = oracle.check_ranks(d, failures)
        oracle.check_industries(d, failures)
        return failures, ours, oracle.oracle_industries(d)
    finally:
        db.close()


def test_a_delisted_company_is_in_no_ranking_and_counts_in_no_other(tmp_path, capsys):
    failures, ours, industries = _gates(_stored(tmp_path / "gone.db", sic=True))
    out = capsys.readouterr().out
    assert failures == [], out
    assert "GONE" not in out.split("== ranks")[1].split("== industry")[0], out  # no rank line names it
    assert ours["GONE"]["magic"] is None and ours["GONE"]["composite_score"] is None
    assert all(ours["GONE"][f"rank_{r}"] is None for r in oracle.RANKS)
    assert ours["OPINC"]["magic"] is not None and "8 eligible" in out
    assert industries["GONE"]["industry_group"] is None
    assert industries["OPINC"]["industry_size"] == len(CASES)  # the group's 14 that trade, not GONE as a 15th


def test_a_stored_set_aside_that_isnt_the_oracles_delisted_set_fails_naming_the_company(tmp_path, capsys):
    path = _stored(tmp_path / "gone.db")
    db = sqlite3.connect(path)
    db.execute("UPDATE quality_scores SET na_reasons = '{}' WHERE ticker = 'GONE'")
    db.commit()
    db.close()
    failures, _, _ = _gates(path)
    out = capsys.readouterr().out
    assert failures == ["delisted companies (stored na_reasons['ranks'])"] and "only oracle: GONE" in out, out


def test_every_company_set_aside_fails_the_delisted_and_rank_gates(tmp_path, capsys, monkeypatch):
    from src.valuation import listing
    monkeypatch.setattr(listing, "DELISTED_DAYS", -1)
    failures, _, _ = _gates(_stored(tmp_path / "all_gone.db", cases=CASES))
    out = capsys.readouterr().out
    assert "delisted companies (stored na_reasons['ranks'])" in failures and "oracle 0, stored 14" in out, out
    assert "ranks, composite and Magic Formula rank" in failures, out


def test_the_oracles_delisted_rule_is_more_than_30_days_before_the_lower_median_day():
    latest = {"A": "2026-03-01", "B": "2026-03-01", "C": "2026-01-29", "D": "2026-01-29"}
    assert oracle.delisted_of(latest) == ({}, "2026-01-29")  # the lower median; C and D are 31 days before the upper
    gone, market = oracle.delisted_of({"A": "2026-01-30", "B": "2026-01-30", "C": "2026-01-30", "D": "2025-12-31",
                                       "E": "2025-12-30"})
    assert market == "2026-01-30" and gone == {"E": "2025-12-30"}  # 31 days before; D, 30 days before, isn't
    assert oracle.delisted_of({}) == ({}, None)


def test_the_oracle_imports_nothing_from_src():
    text = (ROOT / "qa" / "oracle" / "scores_oracle.py").read_text(encoding="utf-8")
    code = [ln for ln in text.splitlines() if ln.startswith(("import ", "from "))]
    assert not [ln for ln in code if ln.split()[1].split(".")[0] == "src"], code


def test_the_oracles_run_gates_the_delisted_set(tmp_path, capsys):
    path = _stored(tmp_path / "gone.db")
    db = sqlite3.connect(path)
    db.execute("UPDATE quality_scores SET na_reasons = '{}' WHERE ticker = 'GONE'")
    db.commit()
    db.close()
    oracle.main(["--db", str(path), "--companyfacts", str(tmp_path / "no-cache")])
    out = capsys.readouterr().out
    assert "FAIL  delisted companies (stored na_reasons['ranks']): oracle 1, stored 0" in out, out


def test_the_benchmarks_bars_are_no_companys(tmp_path):
    path = _seed(tmp_path / "bench.db")
    db = sqlite3.connect(path)
    db.execute("INSERT INTO price_bars (ticker, date, close) VALUES ('^GSPC', '2024-01-30', 4000.0)")
    db.commit()
    assert "^GSPC" not in oracle.Data(db).delisted
    db.close()
