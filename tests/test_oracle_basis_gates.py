"""The valuation oracle's basis gates (BUG-109): ``qa/oracle/valuation_oracle.py`` puts Yahoo's bars and dividends on
the price's split basis by the code's own rules over the same ``split_events``, so a split the database never stored
passed it. ``check_basis`` measures those rules against Yahoo's snapshot instead: the bar on the price's day against
the price, and the latest regular payment a year against the snapshot's dividend rate.
"""
import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("qa_valuation_oracle_basis",
                                                  ROOT / "qa" / "oracle" / "valuation_oracle.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


oracle = _load()

DAYS = ["2026-11-%02d" % d for d in (5, 6, 9, 10, 11, 12, 13, 16, 17, 18, 19, 20)]


def _db(price, priced_on, bars, rate=None, payments=(), served=None, splits=(), earlier=()):
    """KO's price of *priced_on* with its dividend *rate*, *bars* {day: close}, quarterly *payments* [(ex-date,
    amount)] served on *served*, stored *splits*, and *earlier* snapshots [(day, price, rate)]."""
    db = sqlite3.connect(":memory:")
    db.executescript(
        "create table market_snapshots (ticker, beta, risk_free_rate, shares_outstanding, current_price, market_cap,"
        " collected_at, dividend_rate);"
        "create table analyst_snapshots (ticker, earnings_growth, collected_at);"
        "create table split_events (ticker, date, ratio);"
        "create table financials_annual (ticker, fiscal_year, period_end, net_income, total_equity,"
        " shares_outstanding, weighted_avg_shares_diluted, eps_diluted, filed_date, form, net_income_to_common);"
        "create table price_bars (ticker, date, close);"
        "create table dividend_events (ticker, date, amount, served_on);")
    db.execute("insert into market_snapshots values ('KO', 0.5, 0.04, 4.3e9, ?, ?, ?, ?)",
               (price, price * 4.3e9, priced_on, rate))
    for day, p, r in earlier:
        db.execute("insert into market_snapshots values ('KO', 0.5, 0.04, 4.3e9, ?, ?, ?, ?)", (p, p * 4.3e9, day, r))
    db.execute("insert into financials_annual values ('KO', 2025, '2025-12-31', 1e10, 3e10, 4.3e9, 4.3e9, 2.3, "
               "'2026-02-20', '10-K', null)")
    for day, close in bars.items():
        db.execute("insert into price_bars values ('KO', ?, ?)", (day, close))
    for day, amount in payments:
        db.execute("insert into dividend_events values ('KO', ?, ?, ?)", (day, amount, served))
    for day, ratio in splits:
        db.execute("insert into split_events values ('KO', ?, ?)", (day, ratio))
    db.commit()
    return db


QUARTERS = [("2025-11-28", 0.51), ("2026-03-13", 0.53), ("2026-06-13", 0.53), ("2026-09-15", 0.53)]


def test_the_bar_on_the_price_day_from_the_same_run_is_the_price():
    db = _db(70.0, "2026-11-20", {d: 69.5 for d in DAYS[:-1]} | {"2026-11-20": 70.0}, 2.12, QUARTERS, "2026-11-20")
    which, off, tol = oracle.bar_basis(db, oracle.Inputs(db, "KO"))
    assert which == "the bar on the price's day" and off == pytest.approx(0.0) and tol == oracle.BAR_TOL
    assert oracle.check_basis(db, []) == 0
    # Beyond 0.5% it fails: the bar is no longer the price.
    db = _db(70.0, "2026-11-20", {"2026-11-20": 70.0 * 1.006}, 2.12, QUARTERS, "2026-11-20")
    assert oracle.check_basis(db, ["KO"]) == 1


def test_bars_served_after_a_split_the_store_never_got_fail_against_an_older_price():
    # The quote failed after 11-09 (price 70.0); the chart since served every bar on a 2:1 split of 11-10's basis
    # (the 11-09 bar 35.0), and the payments too. Without the split in split_events, nothing moves them back.
    bars = {d: 35.0 for d in DAYS}
    payments = [(d, a / 2) for d, a in QUARTERS]
    broken = _db(70.0, "2026-11-09", bars, 2.12, payments, "2026-11-20")
    which, off, tol = oracle.bar_basis(broken, oracle.Inputs(broken, "KO"))
    assert which == "the bar on the price's day" and off == pytest.approx(-0.5) and tol == oracle.BAR_TOL_APART
    assert oracle.rate_basis(broken, oracle.Inputs(broken, "KO"))["ratio"] == pytest.approx(0.5)
    assert oracle.check_basis(broken, ["KO"]) == 2
    control = _db(70.0, "2026-11-09", bars, 2.12, payments, "2026-11-20", splits=[("2026-11-10", 2.0)])
    assert oracle.bar_basis(control, oracle.Inputs(control, "KO"))[1] == pytest.approx(0.0)
    assert oracle.rate_basis(control, oracle.Inputs(control, "KO"))["ratio"] == pytest.approx(1.0)
    assert oracle.check_basis(control, ["KO"]) == 0


def test_payments_served_before_a_split_the_store_never_got_fail_against_the_rate():
    # BUG-103: the dividend request failed in the run that brought the split's price, rate and bars (a 4:1 of
    # 11-16); the payments are from 11-13, on the old basis.
    bars = {d: 17.5 for d in DAYS}
    broken = _db(17.5, "2026-11-20", bars, 0.53, QUARTERS, "2026-11-13")
    r = oracle.rate_basis(broken, oracle.Inputs(broken, "KO"))
    assert r["ratio"] == pytest.approx(4.0) and r["per_year"] == 4 and r["explained"] is None
    assert oracle.check_basis(broken, ["KO"]) == 1
    control = _db(17.5, "2026-11-20", bars, 0.53, QUARTERS, "2026-11-13", splits=[("2026-11-16", 4.0)])
    assert oracle.rate_basis(control, oracle.Inputs(control, "KO"))["ratio"] == pytest.approx(1.0)
    assert oracle.check_basis(control, ["KO"]) == 0


def test_a_rate_declared_since_an_earlier_snapshot_is_explained_where_the_price_held():
    # AES: four payments of 0.176, Yahoo's rate 0.7 on 10-25, 0.25 now (a cut declared), the price 15 both times.
    payments = [("2025-10-31", 0.176), ("2026-01-30", 0.176), ("2026-05-01", 0.176), ("2026-07-31", 0.176),
                ("2026-10-30", 0.176)]
    db = _db(15.0, "2026-11-20", {"2026-11-20": 15.0}, 0.25, payments, "2026-11-20",
             earlier=[("2026-10-25", 15.0, 0.7)])
    r = oracle.rate_basis(db, oracle.Inputs(db, "KO"))
    assert r["ratio"] == pytest.approx(2.816) and r["explained"]
    assert oracle.check_basis(db, ["KO"]) == 0
    # A split moves the price with the rate: an earlier snapshot 4x the price explains nothing.
    db = _db(15.0, "2026-11-20", {"2026-11-20": 15.0}, 0.25, payments, "2026-11-20",
             earlier=[("2026-10-25", 60.0, 0.7)])
    assert oracle.rate_basis(db, oracle.Inputs(db, "KO"))["explained"] is None
    assert oracle.check_basis(db, ["KO"]) == 1


def test_a_variable_dividend_reads_its_latest_regular_payment_and_the_unmeasurable_are_not_failed():
    # PGR: 0.10 a quarter beside a January payment that varies; the latest payment is a regular one.
    payments = [("2025-01-09", 4.60), ("2025-04-03", 0.10), ("2025-07-03", 0.10), ("2025-10-02", 0.10),
                ("2026-01-08", 13.50), ("2026-04-02", 0.10), ("2026-07-02", 0.10), ("2026-10-01", 0.10)]
    db = _db(250.0, "2026-11-20", {"2026-11-20": 250.0}, 0.4, payments, "2026-11-20")
    r = oracle.rate_basis(db, oracle.Inputs(db, "KO"))
    assert r["ratio"] == pytest.approx(1.0) and r["per_year"] == 4
    # A rate beside one payment (a new payer), payments beside no rate (a former payer): listed, not failed.
    one = _db(150.0, "2026-11-20", {"2026-11-20": 150.0}, 1.6, [("2026-11-13", 0.4)], "2026-11-20")
    assert oracle.rate_basis(one, oracle.Inputs(one, "KO")) == {"unmeasurable": "a rate without two payments"}
    former = _db(150.0, "2026-11-20", {"2026-11-20": 150.0}, None, QUARTERS[:2], "2026-11-20")
    assert "unmeasurable" in oracle.rate_basis(former, oracle.Inputs(former, "KO"))
    for db in (one, former):
        assert oracle.check_basis(db, ["KO"]) == 0
    # No price, no rate and no payment: nothing to measure.
    none = _db(150.0, "2026-11-20", {"2026-11-20": 150.0})
    assert oracle.rate_basis(none, oracle.Inputs(none, "KO")) is None


def test_a_bar_of_another_day_is_judged_within_the_wider_tolerance():
    # KVUE: its bars end 10-30, its price is of 11-20; the last bar before the price's day stands in.
    db = _db(20.0, "2026-11-20", {"2026-10-30": 20.0})
    which, off, tol = oracle.bar_basis(db, oracle.Inputs(db, "KO"))
    assert which == "the bar of 2026-10-30" and off == pytest.approx(0.0) and tol == oracle.BAR_TOL_APART
    assert oracle.check_basis(_db(20.0, "2026-11-20", {"2026-10-30": 15.0}), ["KO"]) == 1  # -25%
    assert oracle.check_basis(_db(20.0, "2026-11-20", {"2026-10-30": 17.0}), ["KO"]) == 0  # -15%


def test_the_cli_runs_the_basis_gates_by_default(tmp_path, capsys):
    path = tmp_path / "v.db"
    disk = sqlite3.connect(path)
    _db(17.5, "2026-11-20", {d: 17.5 for d in DAYS}, 0.53, QUARTERS, "2026-11-13").backup(disk)
    disk.execute("create table valuations (ticker, model, value_bear, value_base, value_bull, assumptions, applicable,"
                 " na_reason)")
    disk.commit()
    disk.close()
    assert oracle.main(["--db", str(path)]) == 1
    assert "BASIS RATE KO" in capsys.readouterr().out
    assert oracle.main(["--db", str(path), "--level", "both"]) == 0
