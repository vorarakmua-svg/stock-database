"""The portfolio page (/portfolio): the holdings a browser keeps, each set beside better-placed companies of its group
(GET /api/portfolio, ``webapp.portfolio``; static/portfolio.js keeps the holdings and works out the weights)."""
import json
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="Node.js is required to run portfolio.js")


def _company(db, ticker, *, sector="Technology", cls="general", price=100.0, value=100.0, models=5, quality=60.0,
             signs=()):
    """A company with a live price, a median fair value over *models* models, a composite and its warning signs."""
    at = "2026-01-02T00:00:00"
    db.execute("INSERT INTO companies (ticker, company_name, sector, sector_class) VALUES (?, ?, ?, ?)",
               (ticker, f"{ticker} Inc.", sector, cls))
    db.execute("INSERT INTO market_snapshots (ticker, collected_at, current_price) VALUES (?, ?, ?)",
               (ticker, at, price))
    db.execute("INSERT INTO valuation_summary VALUES (?, ?, ?, ?, ?, ?)",
               (ticker, models, value and value * 0.8, value, value and value * 1.2, at))
    db.execute("INSERT INTO quality_scores (ticker, composite_score, computed_at) VALUES (?, ?, ?)",
               (ticker, quality, at))
    for code, severity in signs:
        db.execute("INSERT INTO warning_signs VALUES (?, ?, ?, ?, null, null, ?)",
                   (ticker, code, severity, f"{code} message", at))


@pytest.fixture
def seed(web_db):
    def run(*companies):
        db = sqlite3.connect(web_db)
        for ticker, fields in companies:
            _company(db, ticker, **fields)
        db.commit()
        db.close()
    return run


def _holding(client, ticker, tickers=None):
    resp = client.get("/api/portfolio", params={"tickers": tickers or ticker})
    assert resp.status_code == 200
    return next(h for h in resp.json()["holdings"] if h["ticker"] == ticker)


def _alternatives(client, ticker, tickers=None):
    return [a["ticker"] for a in _holding(client, ticker, tickers)["alternatives"]]


# ---- the holding's own figures ----

def test_a_holding_has_its_value_quality_and_severe_signs(client, seed):
    seed(("HELD", dict(price=200.0, value=100.0, quality=55.0, signs=[("a", "severe"), ("b", "medium")])))
    h = _holding(client, "HELD")
    assert (h["known"], h["company_name"], h["sector"]) == (True, "HELD Inc.", "Technology")
    assert (h["price"], h["fair_value"], h["models"], h["quality"]) == (200.0, 100.0, 5, 55.0)
    assert h["upside"] == pytest.approx(-0.5) and h["verdict"] == "expensive"
    assert h["severe_signs"] == ["a message"]


def test_the_latest_price_is_read(client, seed, web_db):
    seed(("HELD", dict(price=200.0)))
    with sqlite3.connect(web_db) as db:
        db.execute("INSERT INTO market_snapshots (ticker, collected_at, current_price) "
                   "VALUES ('HELD', '2026-02-02T00:00:00', 50.0)")
    db.close()
    h = _holding(client, "HELD")
    assert h["price"] == 50.0 and h["price_date"] == "2026-02-02"


def test_a_holding_the_app_has_no_data_on_is_kept_and_says_so(client, seed):
    seed(("HELD", {}))
    body = client.get("/api/portfolio", params={"tickers": "PTT.BK,HELD"}).json()
    assert [h["ticker"] for h in body["holdings"]] == ["PTT.BK", "HELD"]
    unknown = body["holdings"][0]
    assert unknown["known"] is False and unknown["alternatives"] == []
    assert unknown["note"] == "not in the database"


def test_a_ticker_with_a_dot_or_another_share_class_finds_its_company(client, seed):
    seed(("BRK-B", {}), ("GOOGL", {}))
    assert _holding(client, "BRK.B")["data_ticker"] == "BRK-B"
    assert _holding(client, "GOOG")["data_ticker"] == "GOOGL"


def test_tickers_are_read_once_each_and_a_long_list_is_refused(client):
    body = client.get("/api/portfolio", params={"tickers": " aaa ,AAA,,bbb"}).json()
    assert [h["ticker"] for h in body["holdings"]] == ["AAA", "BBB"]
    assert client.get("/api/portfolio", params={"tickers": ""}).json() == {"holdings": []}
    assert client.get("/api/portfolio", params={"tickers": ",".join(f"T{i}" for i in range(201))}).status_code == 400


# ---- the alternatives ----

def test_an_alternative_is_cheaper_and_at_least_as_good_and_the_cheapest_comes_first(client, seed):
    seed(("HELD", dict(value=100.0, quality=60.0)),
         ("BEST", dict(value=150.0, quality=60.0)), ("GOOD", dict(value=120.0, quality=80.0)),
         ("DEAR", dict(value=90.0, quality=90.0)), ("SAME", dict(value=100.0, quality=90.0)),
         ("WEAK", dict(value=200.0, quality=59.9)))
    assert _alternatives(client, "HELD") == ["BEST", "GOOD"]
    first = _holding(client, "HELD")["alternatives"][0]
    assert first == {"ticker": "BEST", "company_name": "BEST Inc.", "industry": None, "quality": 60.0,
                     "upside": pytest.approx(0.5), "price": 100.0, "fair_value": 150.0}


@pytest.mark.parametrize("fields", [
    dict(sector="Energy"), dict(cls="bank"),            # another sector; another kind of company, valued otherwise
    dict(signs=[("a", "severe")]), dict(models=2),      # a severe sign; a median of too few models
    dict(value=None), dict(quality=None), dict(price=None),
], ids=["sector", "class", "severe", "models", "no-value", "no-quality", "no-price"])
def test_a_company_that_isnt_comparable_is_no_alternative(client, seed, fields):
    seed(("HELD", {}), ("OTHER", {**dict(value=150.0, quality=90.0), **fields}))
    h = _holding(client, "HELD")
    assert h["alternatives"] == [] and h["note"] == "none in its group is both cheaper and at least as good"


def test_a_medium_sign_and_three_models_leave_an_alternative_in(client, seed):
    seed(("HELD", {}), ("OTHER", dict(value=150.0, models=3, signs=[("a", "medium")])))
    assert _alternatives(client, "HELD") == ["OTHER"]


def test_a_stock_already_held_is_no_alternative_and_three_are_shown(client, seed):
    seed(("HELD", {}), *[(f"ALT{i}", dict(value=150.0 + i)) for i in range(5)])
    assert _alternatives(client, "HELD", "HELD,ALT4") == ["ALT3", "ALT2", "ALT1"]


@pytest.mark.parametrize("fields, note", [
    (dict(value=None), "no fair value to compare"), (dict(quality=None), "no quality score to compare"),
    (dict(sector=None), "no sector to compare within")])
def test_a_holding_without_the_figures_says_what_is_missing(client, seed, fields, note):
    seed(("HELD", fields), ("OTHER", dict(value=150.0)))
    h = _holding(client, "HELD")
    assert h["alternatives"] == [] and h["note"] == note


def test_a_database_without_the_scores_still_answers(client, web_db):
    with sqlite3.connect(web_db) as db:
        for table in ("quality_scores", "valuation_summary", "warning_signs"):
            db.execute(f"DROP TABLE {table}")
    db.close()
    assert _holding(client, "AAA")["note"] == "no fair value to compare"


# ---- the page ----

def test_the_page_and_its_nav_link(client):
    resp = client.get("/portfolio")
    assert resp.status_code == 200
    assert '<a href="/portfolio" class="nav-link">Portfolio</a>' in resp.text
    assert "/static/portfolio.js" in resp.text and 'id="portfolio-form"' in resp.text
    assert "not advice" in resp.text


# ---- portfolio.js: the holdings kept in the browser ----

def _js(*calls, stored=None):
    result = subprocess.run([NODE, str(ROOT / "tests" / "js" / "portfolio_driver.js"),
                             str(ROOT / "src" / "webapp" / "static" / "portfolio.js")],
                            input=json.dumps({"stored": stored, "calls": calls}), capture_output=True, text=True,
                            timeout=30, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@needs_node
def test_holdings_are_kept_and_weighed():
    out = _js(["add", " ko ", "1,500"], ["add", "JPM", 4500], ["weights"])
    assert out["results"] == [True, True, {"KO": 0.25, "JPM": 0.75}]
    assert json.loads(out["stored"]) == [{"ticker": "KO", "amount": 1500}, {"ticker": "JPM", "amount": 4500}]


@needs_node
def test_adding_a_held_ticker_again_replaces_its_amount_and_one_can_be_removed():
    out = _js(["add", "KO", 10], ["add", "JPM", 5], ["add", "KO", 20], ["remove", "JPM"], ["list"])
    assert out["results"][-1] == [{"ticker": "KO", "amount": 20}]


@needs_node
@pytest.mark.parametrize("ticker, amount", [("", 10), ("KO", 0), ("KO", -1), ("KO", "abc"), ("KO", ""), ("<b>", 1),
                                            ("KO", "1e999")])
def test_a_bad_entry_is_refused(ticker, amount):
    assert _js(["add", ticker, amount], ["list"])["results"] == [False, []]


@needs_node
@pytest.mark.parametrize("stored", ["not json", "{}", '[{"ticker": "KO"}, 3, null]'])
def test_a_damaged_store_reads_as_no_holdings(stored):
    assert _js(["list"], ["weights"], stored=stored)["results"] == [[], {}]


@needs_node
def test_sector_weights_put_what_the_app_lacks_apart():
    known = [{"ticker": "KO", "known": True, "sector": "Consumer Defensive"},
             {"ticker": "PTT.BK", "known": False}, {"ticker": "COST", "known": True, "sector": "Consumer Defensive"}]
    out = _js(["add", "KO", 25], ["add", "PTT.BK", 40], ["add", "COST", 35], ["sectors", known])
    assert out["results"][-1] == [["Consumer Defensive", pytest.approx(0.6)], ["Not in the database", 0.4]]


@needs_node
def test_the_table_escapes_what_it_shows():
    row = {"ticker": "KO", "known": True, "company_name": "<script>x</script>", "sector": "S", "alternatives": [],
           "severe_signs": ['"><img>'], "note": "n", "upside": -0.5, "price": 2, "fair_value": 1, "quality": 50}
    html = _js(["add", "KO", 1], ["table", [row]])["results"][-1]
    assert "<script>" not in html and "<img>" not in html
    assert "100.0%" in html and "-50.0%" in html
