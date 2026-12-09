"""BUG-437: a company whose latest price bar is more than 30 days before the market's latest day here (the lower median
of the companies' latest bar days) is marked delisted and left out of the valuations and the ranks; its stored data
stays, and its N/A reasons say why (src/valuation/listing.py)."""
import json
import sqlite3
from datetime import date, timedelta

from fastapi.testclient import TestClient

from src.exporters.sqlite_store import SQLiteStore
from src.scores import engine as scores_engine
from src.valuation.engine import compute_and_store
from src.valuation.history import METRICS, HistoryResult, HistoryRow, MetricRange
from src.webapp import create_app
from src.webapp.repository import Reader
from tests.test_scores_store import _seed

#: The fresh companies' bars after the seed's last (2026-01-30); CCC's stop there.
LATER_BARS = ("2026-02-27", "2026-03-31")
REASON = ("delisted: no price since 2026-01-30, more than 30 days before 2026-03-31, the median company's latest "
          "price day")
RANK_COLUMNS = ("rank_strength", "rank_profitability", "rank_growth", "rank_valuation", "rank_momentum",
                "composite_score", "magic_formula_rank")


def delisted_reasons(conn):
    from src.valuation.listing import delisted_reasons as reasons  # the module is BUG-437's
    return reasons(conn)


def _bars_db(path, latest):
    """A database whose companies' latest price bars are *latest* (ticker to day, None for no bars); a bar a year
    before each."""
    store = SQLiteStore(db_path=path)
    conn = store._connect()
    store._create_schema(conn)
    for ticker, day in latest.items():
        conn.execute("INSERT INTO companies (ticker, sector_class) VALUES (?, 'general')", (ticker,))
        if day is not None:
            conn.execute("INSERT INTO price_bars (ticker, date, close) VALUES (?, ?, 10.0)", (ticker, day))
            conn.execute("INSERT INTO price_bars (ticker, date, close) VALUES (?, ?, 9.0)",
                         (ticker, (date.fromisoformat(day) - timedelta(days=365)).isoformat()))
    conn.commit()
    return conn


def _day(base, days_before):
    return (date.fromisoformat(base) - timedelta(days=days_before)).isoformat()


def test_a_company_more_than_30_days_behind_the_market_is_delisted(tmp_path):
    day = "2026-11-20"
    conn = _bars_db(tmp_path / "a.db", {"AAA": day, "BBB": day, "EEE": day, "CCC": _day(day, 31),
                                        "DDD": _day(day, 30)})
    assert delisted_reasons(conn) == {
        "CCC": "delisted: no price since 2026-10-20, more than 30 days before 2026-11-20, the median company's latest "
               "price day"}
    from src.valuation.listing import DELISTED_DAYS
    assert DELISTED_DAYS == 30


def test_the_market_day_is_the_companies_median_not_the_newest_bar(tmp_path):
    """One company collected after a long gap moves nobody (the newest bar would mark every other); an old copy of the
    database marks nobody either, whatever the clock says."""
    day = "2026-11-20"
    late = {"AAA": day, "BBB": _day(day, 60), "CCC": _day(day, 60), "DDD": _day(day, 60)}
    assert delisted_reasons(_bars_db(tmp_path / "late.db", late)) == {}
    old = {t: "2019-03-29" for t in ("AAA", "BBB", "CCC")}
    assert delisted_reasons(_bars_db(tmp_path / "old.db", old)) == {}
    # The lower median: of two companies, neither is behind the other's half of the market.
    two = {"AAA": day, "BBB": _day(day, 60)}
    assert delisted_reasons(_bars_db(tmp_path / "two.db", two)) == {}
    # Three: the stale one is behind the two that trade.
    three = {"AAA": day, "BBB": day, "CCC": _day(day, 60)}
    assert set(delisted_reasons(_bars_db(tmp_path / "three.db", three))) == {"CCC"}


def test_a_company_without_price_bars_is_never_delisted_and_counts_for_nothing(tmp_path):
    day = "2026-11-20"
    latest = {"AAA": day, "BBB": day, "CCC": _day(day, 45), "XXX": None, "YYY": None, "ZZZ": None}
    assert set(delisted_reasons(_bars_db(tmp_path / "a.db", latest))) == {"CCC"}
    # The benchmark's bars aren't a company's: they move no market day (with them, BBB would be behind two of three).
    conn = _bars_db(tmp_path / "b.db", {"AAA": day, "BBB": _day(day, 45)})
    conn.execute("INSERT INTO price_bars (ticker, date, close) VALUES ('^GSPC', ?, 5000.0)", (day,))
    conn.commit()
    assert delisted_reasons(conn) == {}
    # A database without the tables marks nobody.
    assert delisted_reasons(sqlite3.connect(":memory:")) == {}


def _extend(db, tickers=("AAA", "BBB")):
    """Two more months of bars for *tickers*, and every company's net PP&E for the Magic Formula."""
    conn = sqlite3.connect(db)
    conn.execute("UPDATE financials_annual SET ppe_net = revenue")
    for t in tickers:
        for i, d in enumerate(LATER_BARS):
            conn.execute("INSERT INTO price_bars (ticker, date, close) VALUES (?, ?, ?)", (t, d, 51.0 + i))
    conn.commit()
    conn.close()


def _rows(db, sql, params=()):
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, params)]
    finally:
        conn.close()


def _delisted_db(tmp_path, name="d.db"):
    db = _seed(tmp_path / name, tickers=("AAA", "BBB", "CCC"))
    _extend(db)
    return db


def test_a_delisted_company_is_not_valued_and_its_data_stays(tmp_path):
    db = _delisted_db(tmp_path)
    assert compute_and_store(db) == 3
    models = _rows(db, "SELECT * FROM valuations WHERE ticker = 'CCC'")
    assert len(models) == 6 and all(not m["applicable"] and m["na_reason"] == REASON for m in models)
    assert all(m["value_base"] is None for m in models)
    summary = _rows(db, "SELECT * FROM valuation_summary WHERE ticker = 'CCC'")[0]
    assert (summary["n_applicable"], summary["median_bear"], summary["median_base"], summary["median_bull"]) == (
        0, None, None, None)
    # The others are valued as ever.
    assert _rows(db, "SELECT n_applicable FROM valuation_summary WHERE ticker = 'AAA'")[0]["n_applicable"] > 0
    # No historical value, no range against its last price; its months stay.
    ranges = _rows(db, "SELECT * FROM valuation_ranges WHERE ticker = 'CCC'")
    assert len(ranges) == 8 and all(not r["applicable"] and r["na_reason"] == REASON for r in ranges)
    assert all(r["current_value"] is None and r["pct_rank"] is None for r in ranges)
    indicators = _rows(db, "SELECT * FROM valuation_indicators WHERE ticker = 'CCC'")
    assert len(indicators) == 5 and all(not i["applicable"] and i["na_reason"] == REASON for i in indicators)
    # Its scores stay; its ranks are gone, with the reason.
    q = _rows(db, "SELECT * FROM quality_scores WHERE ticker = 'CCC'")[0]
    assert q["piotroski_f"] is not None and q["altman_z"] is not None
    assert all(q[c] is None for c in RANK_COLUMNS) and q["ranked_at"] is not None
    assert json.loads(q["na_reasons"])["ranks"] == REASON
    assert "ranks" not in json.loads(_rows(db, "SELECT na_reasons FROM quality_scores WHERE ticker = 'AAA'")[0][
        "na_reasons"])
    # Its stored data: every bar, year and snapshot.
    assert _rows(db, "SELECT COUNT(*) AS n FROM price_bars WHERE ticker = 'CCC'")[0]["n"] == 13
    assert _rows(db, "SELECT COUNT(*) AS n FROM financials_annual WHERE ticker = 'CCC'")[0]["n"] == 12


def test_a_delisted_history_keeps_its_months_and_drops_its_ranges():
    from src.valuation.history import set_aside
    months = [HistoryRow(date="2026-09-30", close=20.0, fair_value=25.0), HistoryRow(date="2026-10-30", close=19.0)]
    result = HistoryResult(ticker="CCC", rows=list(months),
                           ranges=[MetricRange(metric="fair_value", applicable=True, current=25.0)])
    out = set_aside(result, REASON)
    assert out.rows == months
    assert [(r.metric, r.applicable, r.na_reason, r.current) for r in out.ranges] == [
        (m, False, REASON, None) for m in METRICS + ("fair_value",)]


def test_the_others_rank_as_if_the_delisted_company_were_not_there(tmp_path):
    db = _delisted_db(tmp_path)
    alone = _seed(tmp_path / "alone.db", tickers=("AAA", "BBB"))
    _extend(alone)
    compute_and_store(db)
    compute_and_store(alone)
    columns = ", ".join(RANK_COLUMNS)
    ranked = _rows(db, f"SELECT ticker, {columns} FROM quality_scores WHERE ticker IN ('AAA', 'BBB') ORDER BY ticker")
    assert ranked == _rows(alone, f"SELECT ticker, {columns} FROM quality_scores ORDER BY ticker")
    assert ranked[0]["magic_formula_rank"] is not None
    assert scores_engine.rank_all(db, "2026-12-01T00:00:00") == 2


def test_a_run_over_other_tickers_sets_the_delisted_company_aside(tmp_path):
    """A tickers file that dropped the company: the run values the others, and the delisted one is set aside all the
    same, not left valued beside ranks that leave it out. It isn't counted among the run's."""
    db = _seed(tmp_path / "d.db", tickers=("AAA", "BBB", "CCC"))
    compute_and_store(db)
    assert _rows(db, "SELECT n_applicable FROM valuation_summary WHERE ticker = 'CCC'")[0]["n_applicable"] > 0
    _extend(db)
    assert compute_and_store(db, tickers=["AAA", "BBB"]) == 2
    assert _rows(db, "SELECT n_applicable FROM valuation_summary WHERE ticker = 'CCC'")[0]["n_applicable"] == 0
    assert {r["na_reason"] for r in _rows(db, "SELECT na_reason FROM valuations WHERE ticker = 'CCC'")} == {REASON}
    q = _rows(db, "SELECT * FROM quality_scores WHERE ticker = 'CCC'")[0]
    assert q["composite_score"] is None and json.loads(q["na_reasons"])["ranks"] == REASON


def test_a_company_without_price_bars_keeps_todays_valuations(tmp_path):
    db = _seed(tmp_path / "d.db", tickers=("AAA", "BBB", "CCC"))
    plain = _seed(tmp_path / "plain.db", tickers=("AAA", "BBB", "CCC"))
    for path in (db, plain):
        conn = sqlite3.connect(path)
        conn.execute("DELETE FROM price_bars WHERE ticker = 'CCC'")
        conn.commit()
        conn.close()
    _extend(db, tickers=())
    compute_and_store(db)
    models = _rows(db, "SELECT model, applicable, na_reason, value_base FROM valuations WHERE ticker = 'CCC'")
    assert not any((m["na_reason"] or "").startswith("delisted") for m in models)
    assert any(m["applicable"] for m in models)


def test_the_api_and_the_stat_tab_say_why(tmp_path):
    db = _delisted_db(tmp_path)
    compute_and_store(db)
    client = TestClient(create_app(db_path=db))
    val = client.get("/api/stocks/CCC/valuation").json()
    assert val["verdict"] is None and val["owner_earnings_verdict"] is None and val["upside_pct"] is None
    assert {m["na_reason"] for m in val["models"]} == {REASON}
    hist = client.get("/api/stocks/CCC/valuation-history").json()["historical_value"]
    assert hist["label"] is None and hist["price_to_value"] is None and hist["na_reason"] == REASON
    scores = client.get("/api/stocks/CCC/scores").json()
    assert scores["composite"]["score"] is None and scores["composite"]["na_reason"] == REASON
    assert scores["magic_formula"]["rank"] is None and scores["magic_formula"]["na_reason"] == REASON
    assert scores["industry"]["na_reason"] == REASON
    assert client.get("/api/stocks/AAA/scores").json()["composite"]["na_reason"] is None
    shown = REASON.replace("'", "&#39;")  # as the page escapes it
    stat = client.get("/ui/stocks/CCC/scores").text
    assert "Not ranked: " + shown in stat and "not ranked: " + shown in stat
    assert "No industry ranks: " + shown in stat
    assert "Not ranked" not in client.get("/ui/stocks/AAA/scores").text
    assert shown in client.get("/ui/stocks/CCC/val").text


def test_the_rank_pass_groups_no_delisted_company(tmp_path):
    """The industry reason's check (BUG-236) reads the universe the rank pass grouped: without the delisted."""
    db = _delisted_db(tmp_path)
    compute_and_store(db)
    conn = sqlite3.connect(db)
    conn.execute("UPDATE companies SET sic = '2834'")
    conn.commit()
    conn.close()
    reader = Reader(db)
    try:
        assert set(reader.ranked_sic_codes()) == {"AAA", "BBB"}
    finally:
        reader.close()
