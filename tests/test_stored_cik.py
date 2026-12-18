"""A ticker the SEC's ticker map no longer lists is read under the CIK stored for it (BUG-429): KVUE left the map
(its last bar 2026-10-30), so every collection since stopped at "CIK not found" and its SEC rows stayed as parsed on
2026-10-25, before Q23 (long-term debt empty for FY2024-25 while the parser reads 7.055B / 7.071B)."""
import sqlite3

import pytest

from src.models.stock_data import StockData
from tests.conftest import usd
from tests.test_fetcher_concurrency import _make_fetcher

KVUE = "0001944048"
OTHER = "0000000002"


def _facts(debt):
    """A 10-K's companyfacts: revenue and long-term debt for FY2025."""
    filing = dict(fy=2025, fp="FY", form="10-K", filed="2026-02-20")
    return {"entityName": "Kenvue Inc.", "facts": {"us-gaap": {
        "Revenues": {"units": {"USD": [usd(15.0e9, "2024-12-30", "2025-12-28", **filing)]}},
        "LongTermDebtNoncurrent": {"units": {"USD": [usd(debt, None, "2025-12-28", **filing)]}},
    }}}


def _fetcher(tmp_path, monkeypatch, mapped, stored):
    """A fetcher whose SEC handler's ticker map gives KVUE *mapped* (None: the map lacks it), its database holding
    KVUE under the CIK *stored* (None: no row); companyfacts and submissions answered per CIK, no request made.
    Returns the fetcher and the CIKs whose companyfacts were asked."""
    fetcher = _make_fetcher(tmp_path, 1)
    sec = fetcher.sec_handler
    asked = []

    def no_request(url, timeout=30):
        raise AssertionError(f"no request expected: {url}")

    def company_facts(cik):
        asked.append(cik)
        return _facts(7.071e9 if cik == KVUE else 1.0e9)

    monkeypatch.setattr(sec, "_request", no_request)
    monkeypatch.setattr(sec, "ticker_to_cik", lambda ticker: mapped)
    monkeypatch.setattr(sec, "get_company_facts", company_facts)
    monkeypatch.setattr(sec, "get_submissions", lambda cik: {"name": "Kenvue Inc.", "sic": "2834", "filings": []})
    monkeypatch.setattr(sec, "get_insider_transactions", lambda cik, limit=50: [])
    monkeypatch.setattr(fetcher.fred_handler, "get_risk_free_rate_details", lambda maturity="10y": None)
    monkeypatch.setattr(fetcher.fred_handler, "get_market_risk_premium", lambda: {})
    if stored:
        fetcher.sqlite_store.export([StockData(ticker="KVUE", cik=stored, company_name="Kenvue Inc",
                                               sector_class="general")])
    return fetcher, asked


@pytest.mark.parametrize("stored", [KVUE, "1944048"])
def test_a_ticker_the_map_dropped_is_read_under_its_stored_cik(tmp_path, monkeypatch, stored):
    fetcher, asked = _fetcher(tmp_path, monkeypatch, None, stored)
    stock = fetcher.fetch_ticker("KVUE", include_yahoo=False)
    assert asked == [KVUE]
    assert stock.cik == KVUE
    assert not any("CIK not found" in e for e in stock.errors)
    assert stock.financials_annual["2025"]["long_term_debt"] == 7.071e9
    assert any(f"KVUE isn't in the SEC's ticker map: read under the CIK stored for it ({KVUE})" in w
               for w in stock.warnings)
    fetcher.sqlite_store.export([stock])
    conn = sqlite3.connect(str(fetcher.sqlite_store.db_path))
    try:
        stored = conn.execute("SELECT long_term_debt FROM financials_annual WHERE ticker = 'KVUE' "
                              "AND fiscal_year = 2025").fetchone()
    finally:
        conn.close()
    assert stored == (7.071e9,)


@pytest.mark.parametrize("stored", [None, "N/A"])
def test_without_a_stored_cik_the_miss_stays_an_error(tmp_path, monkeypatch, stored):
    fetcher, asked = _fetcher(tmp_path, monkeypatch, None, stored)
    stock = fetcher.fetch_ticker("KVUE", include_yahoo=False)
    assert asked == []
    assert any("SEC EDGAR: CIK not found for ticker KVUE" in e for e in stock.errors)
    assert not stock.financials_annual


@pytest.mark.parametrize("stored", [KVUE, None])
def test_the_maps_cik_decides_over_the_stored_one(tmp_path, monkeypatch, stored):
    fetcher, asked = _fetcher(tmp_path, monkeypatch, OTHER, stored)
    stock = fetcher.fetch_ticker("KVUE", include_yahoo=False)
    assert asked == [OTHER]
    assert stock.cik == OTHER
    assert stock.financials_annual["2025"]["long_term_debt"] == 1.0e9
    assert not any("ticker map" in w for w in stock.warnings)


def test_fetch_all_reads_a_given_cik_without_the_map(tmp_path, monkeypatch):
    fetcher, asked = _fetcher(tmp_path, monkeypatch, None, None)

    def no_map(ticker):
        raise AssertionError("the map isn't read for a given CIK")

    monkeypatch.setattr(fetcher.sec_handler, "ticker_to_cik", no_map)
    data = fetcher.sec_handler.fetch_all("kvue", cik=KVUE)
    assert asked == [KVUE]
    assert (data["cik"], data["ticker"]) == (KVUE, "KVUE")
    assert "error" not in data


def test_a_map_that_could_not_be_loaded_is_named_not_reported_as_a_miss(tmp_path, monkeypatch):
    """BUG-434: the data read is the same (the stored CIK), the warning names the load failure."""
    fetcher, asked = _fetcher(tmp_path, monkeypatch, None, KVUE)
    sec = fetcher.sec_handler
    monkeypatch.undo()
    monkeypatch.setattr(sec, "_request", lambda url, timeout=30: (_ for _ in ()).throw(ConnectionError("down")))
    monkeypatch.setattr(sec, "get_company_facts", lambda cik: asked.append(cik) or _facts(7.071e9))
    monkeypatch.setattr(sec, "get_submissions", lambda cik: {"name": "Kenvue Inc.", "sic": "2834", "filings": []})
    monkeypatch.setattr(sec, "get_insider_transactions", lambda cik, limit=50: [])
    monkeypatch.setattr(fetcher.fred_handler, "get_risk_free_rate_details", lambda maturity="10y": None)
    monkeypatch.setattr(fetcher.fred_handler, "get_market_risk_premium", lambda: {})
    stock = fetcher.fetch_ticker("KVUE", include_yahoo=False)
    assert asked == [KVUE]
    assert stock.cik == KVUE
    assert stock.financials_annual["2025"]["long_term_debt"] == 7.071e9
    assert any("ticker map couldn't be loaded" in w and KVUE in w for w in stock.warnings)
    assert not any("isn't in the SEC's ticker map" in w for w in stock.warnings)


def test_a_loaded_map_without_the_ticker_still_says_it_isnt_in_the_map(tmp_path, monkeypatch):
    fetcher, asked = _fetcher(tmp_path, monkeypatch, None, KVUE)
    sec = fetcher.sec_handler
    monkeypatch.undo()
    sec._cik_mapping = {"AAPL": "320193"}
    sec._cik_map_asked = True
    monkeypatch.setattr(sec, "get_company_facts", lambda cik: asked.append(cik) or _facts(7.071e9))
    monkeypatch.setattr(sec, "get_submissions", lambda cik: {"name": "Kenvue Inc.", "sic": "2834", "filings": []})
    monkeypatch.setattr(sec, "get_insider_transactions", lambda cik, limit=50: [])
    monkeypatch.setattr(fetcher.fred_handler, "get_risk_free_rate_details", lambda maturity="10y": None)
    monkeypatch.setattr(fetcher.fred_handler, "get_market_risk_premium", lambda: {})
    stock = fetcher.fetch_ticker("KVUE", include_yahoo=False)
    assert any("KVUE isn't in the SEC's ticker map" in w for w in stock.warnings)
    assert not any("couldn't be loaded" in w for w in stock.warnings)


def test_fetch_all_flags_an_unloadable_map(tmp_path, monkeypatch):
    fetcher = _make_fetcher(tmp_path, 1)
    sec = fetcher.sec_handler
    monkeypatch.setattr(sec, "_request", lambda url, timeout=30: (_ for _ in ()).throw(ConnectionError("down")))
    data = sec.fetch_all("KVUE")
    assert data["cik_not_found"] is True and data["cik_map_unavailable"] is True
    sec._cik_mapping = {"AAPL": "320193"}
    sec._cik_map_asked = True
    sec._cik_map_failed = False
    data = sec.fetch_all("KVUE")
    assert data["cik_not_found"] is True and data["cik_map_unavailable"] is False
    sec._cik_map_failed = True  # a stale flag beside a map that is loaded
    assert sec.fetch_all("KVUE")["cik_map_unavailable"] is False
