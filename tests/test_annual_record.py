"""The annual record is one function of a filer's companyfacts: the fetcher keeps what it builds."""

import pytest

from src.models.canonical import validate_period
from src.parsers.annual_record import AnnualRecord, build_annual_record
from src.parsers.xbrl_parser import XBRLParser
from tests.test_fetcher_concurrency import _collect_from_sec


def _fy(val, year, filed):
    # STX's fiscal year, to the end of June: each 10-K is filed after its year ends (BUG-370).
    return {"val": val, "start": f"{year - 1}-07-01", "end": f"{year}-06-30", "fy": year, "fp": "FY", "form": "10-K",
            "filed": filed, "accn": filed}


def _revenues():
    return {"units": {"USD": [_fy(1.0e10, y, f"{y + 1}-08-01") for y in (2021, 2022, 2023)]}}


def _repaired():
    # BUG-061's shape: the 2024 filing tags FY2022's dividend a million times too large; earlier filings agree on 2.77.
    dps = [_fy(2.68, 2021, "2021-08-06"), _fy(2.77, 2022, "2022-08-05"), _fy(2.77, 2022, "2023-08-04"),
           _fy(2770000.0, 2022, "2024-08-02"), _fy(2.80, 2023, "2024-08-02")]
    return {"facts": {"us-gaap": {"CommonStockDividendsPerShareDeclared": {"units": {"USD/shares": dps}},
                                  "Revenues": _revenues()}}}


def _rescaled():
    # FY2022's diluted count is filed in thousands: its EPS (2.00 on 1e9 of net income) says 500 million shares.
    def per_year(values, unit):
        return {"units": {unit: [_fy(v, y, f"{y + 1}-08-01") for y, v in values.items()]}}

    return {"facts": {"us-gaap": {
        "Revenues": _revenues(),
        "NetIncomeLoss": per_year({2021: 1.0e9, 2022: 1.0e9, 2023: 1.0e9}, "USD"),
        "EarningsPerShareDiluted": per_year({2021: 2.0, 2022: 2.0, 2023: 2.0}, "USD/shares"),
        "WeightedAverageNumberOfDilutedSharesOutstanding": per_year({2021: 5.0e8, 2022: 5.0e5, 2023: 5.0e8},
                                                                    "shares")}}}


def _invalid():
    # A figure that isn't a number: the record keeps the period as filed and says why it couldn't be validated.
    rd = [_fy("n/a", 2022, "2023-08-01")]
    return {"facts": {"us-gaap": {"Revenues": _revenues(), "ResearchAndDevelopmentExpense": {"units": {"USD": rd}}}}}


#: Each record's own path, how its warning begins, and the FY2022 figure the cleaning leaves: the dividend the
#: earlier filings agree on, the count in units, the figure that couldn't be validated kept as filed.
CASES = [("STX", _repaired, "SEC EDGAR: STX FY2022 dividends_per_share is 2.77", "dividends_per_share", 2.77),
         ("RSC", _rescaled, "share scale financials_annual 2022: rescaled weighted_avg_shares_diluted",
          "weighted_avg_shares_diluted", 5.0e8),
         ("BAD", _invalid, "validation financials_annual 2022: rd_expense", "rd_expense", "n/a")]


def _annual(warning, ticker):
    return warning.startswith((f"SEC EDGAR: {ticker} FY", "share scale financials_annual ",
                               "validation financials_annual "))


@pytest.mark.parametrize("ticker, facts, expected, key, value", CASES)
def test_the_record_equals_the_fetchers_annual_record(tmp_path, monkeypatch, ticker, facts, expected, key, value):
    stock = _collect_from_sec(tmp_path, monkeypatch, {
        "cik": "0001137789", "ticker": ticker, "source": "sec_edgar", "company_facts": facts(),
        "submissions": {"name": f"{ticker} Inc.", "filings": []}})
    record = build_annual_record(XBRLParser(), facts(), ticker=ticker, years_back=None)
    assert isinstance(record, AnnualRecord)
    assert record.periods == stock.financials_annual
    assert all("_source_tags" in p and "_source_filings" in p for p in record.periods.values())
    assert record.warnings == [w for w in stock.warnings if _annual(w, ticker)]
    assert any(w.startswith(expected) for w in record.warnings)
    assert record.periods["2022"][key] == value
    assert record.periods["2022"]["revenue"] == 1.0e10


def test_years_back_keeps_the_latest_years():
    record = build_annual_record(XBRLParser(), _repaired(), ticker="STX", years_back=2)
    assert sorted(record.periods) == ["2022", "2023"]


def test_the_fetcher_keeps_the_order_of_its_warnings(tmp_path, monkeypatch):
    # The repairs are the parse's; the other warnings of the SEC block (here the predecessor's) come before the
    # cleaning's, as they did before the record was one function.
    facts = _rescaled()
    facts["facts"]["us-gaap"].update(_repaired()["facts"]["us-gaap"])
    stock = _collect_from_sec(tmp_path, monkeypatch, {
        "cik": "0001137789", "ticker": "STX", "source": "sec_edgar", "company_facts": facts,
        "predecessor_cik": "0000000001", "predecessor_name": "STX Old Inc.",
        "submissions": {"name": "STX Inc.", "filings": []}})
    expected = ["SEC EDGAR: STX FY2022 dividends_per_share is 2.77", "SEC EDGAR: STX reads CIK 0001137789",
                "share scale financials_annual 2022: rescaled"]
    sec = [w for w in stock.warnings if w.startswith(("SEC EDGAR", "share scale"))]
    assert len(sec) == len(expected) and all(w.startswith(e) for w, e in zip(sec, expected))


def _bac_fy2010(*later):
    # BUG-113: BAC's FY2010 10-K, filed 2011-02-25, tags a $0.01 dividend for 2011-01-01..2011-12-31 beside FY2010's
    # figures; *later* adds facts filed afterwards.
    k10 = {"form": "10-K", "fy": 2010, "fp": "FY", "filed": "2011-02-25", "accn": "0000070858-11-000135"}
    revenue = [dict(k10, val=1.1e11, start="2010-01-01", end="2010-12-31")]
    dps = [dict(k10, val=0.04, start="2010-01-01", end="2010-12-31"),
           dict(k10, val=0.01, start="2011-01-01", end="2011-12-31")]
    return {"facts": {"us-gaap": {"Revenues": {"units": {"USD": revenue + list(later)}},
                                  "CommonStockDividendsPerShareDeclared": {"units": {"USD/shares": dps}}}}}


def test_a_forward_dated_dividend_opens_no_year():
    record = build_annual_record(XBRLParser(), _bac_fy2010(), ticker="BAC", years_back=None)
    assert sorted(record.periods) == ["2010"]
    assert record.periods["2010"]["dividends_per_share"] == 0.04


def _balance_ahead(facts, filed=None):
    # The same 10-K also tags a balance dated 2011-12-31. Filed (*filed*) before that day, it is never read, as a flow
    # filed ahead of its period's end isn't (BUG-113, BUG-370); without a filing day nothing says it was ahead, and
    # its year opens once the facts reach its end.
    entry = {"val": 2.0e12, "end": "2011-12-31", "fy": 2010, "fp": "FY", "form": "10-K", "accn": "0000070858-11-000135"}
    if filed:
        entry["filed"] = filed
    facts["facts"]["us-gaap"]["Assets"] = {"units": {"USD": [entry]}}
    return facts


def test_a_year_ended_on_its_filing_day_stays():
    # A 10-Q filed 2011-12-31: the facts reach FY2011's end, so the year is no longer ahead of them.
    q3 = {"val": 2.0e10, "start": "2011-07-01", "end": "2011-09-30", "fy": 2011, "fp": "Q3", "form": "10-Q",
          "filed": "2011-12-31", "accn": "0000070858-11-000999"}
    record = build_annual_record(XBRLParser(), _balance_ahead(_bac_fy2010(q3)), ticker="BAC", years_back=None)
    assert sorted(record.periods) == ["2010", "2011"]
    assert record.periods["2011"]["total_assets"] == 2.0e12
    assert "dividends_per_share" not in record.periods["2011"]


def test_a_balance_filed_ahead_of_its_day_opens_its_year_on_no_day():
    # BUG-113: once the facts reach 2011-12-31, the balance the FY2010 10-K filed for that day is still no figure of it.
    q3 = {"val": 2.0e10, "start": "2011-07-01", "end": "2011-09-30", "fy": 2011, "fp": "Q3", "form": "10-Q",
          "filed": "2011-12-31", "accn": "0000070858-11-000999"}
    record = build_annual_record(XBRLParser(), _balance_ahead(_bac_fy2010(q3), filed="2011-02-25"), ticker="BAC",
                                 years_back=None)
    assert sorted(record.periods) == ["2010"]
    assert "total_assets" not in record.periods["2010"]
    assert record.unended == []


def _lly_fy2013(*later):
    # LLY's FY2013 10-K, filed 2014-02-19, tags short-term borrowings at 2014-03-31, a day that hadn't come; it opened
    # FY2014 with that figure alone from the 10-Q of 2014-04-28 (BUG-113). *later* adds facts filed afterwards.
    k10 = {"form": "10-K", "fy": 2013, "fp": "FY", "filed": "2014-02-19", "accn": "0000059478-14-000008"}
    revenue = [dict(k10, val=2.3113e10, start="2013-01-01", end="2013-12-31")]
    borrowings = [dict(k10, val=4.23e8, end="2013-12-31"), dict(k10, val=1.0e9, end="2014-03-31")]
    return {"facts": {"us-gaap": {"Revenues": {"units": {"USD": revenue + list(later)}},
                                  "ShortTermBorrowings": {"units": {"USD": borrowings}}}}}


_LLY_Q1 = {"val": 5.68e9, "start": "2014-01-01", "end": "2014-03-31", "fy": 2014, "fp": "Q1", "form": "10-Q",
           "filed": "2014-04-28", "accn": "0000059478-14-000027"}


def test_a_balance_dated_inside_the_year_ahead_opens_no_year():
    record = build_annual_record(XBRLParser(), _lly_fy2013(_LLY_Q1), ticker="LLY", years_back=None)
    assert sorted(record.periods) == ["2013"]
    assert record.periods["2013"]["short_term_debt"] == 4.23e8
    assert XBRLParser().extract_annual_vintages(_lly_fy2013(_LLY_Q1)).keys() == {"2013"}


def test_a_balance_filed_on_its_day_is_read():
    # A 10-K filed on its year's last day: its balance's day has come, as its flows' period is over.
    k10 = {"form": "10-K", "fy": 2013, "fp": "FY", "filed": "2013-12-31", "accn": "0000059478-13-000099"}
    facts = {"facts": {"us-gaap": {
        "Revenues": {"units": {"USD": [dict(k10, val=2.3e10, start="2013-01-01", end="2013-12-31")]}},
        "Assets": {"units": {"USD": [dict(k10, val=3.5e10, end="2013-12-31")]}}}}}
    record = build_annual_record(XBRLParser(), facts, ticker="LLY", years_back=None)
    assert (record.periods["2013"]["revenue"], record.periods["2013"]["total_assets"]) == (2.3e10, 3.5e10)


def test_a_flow_filed_ahead_of_its_year_opens_it_on_no_day():
    # BUG-370: once the facts reach FY2011's end, the dividend the FY2010 10-K filed for it is still no figure of it.
    q3 = {"val": 2.0e10, "start": "2011-07-01", "end": "2011-09-30", "fy": 2011, "fp": "Q3", "form": "10-Q",
          "filed": "2011-12-31", "accn": "0000070858-11-000999"}
    record = build_annual_record(XBRLParser(), _bac_fy2010(q3), ticker="BAC", years_back=None)
    assert sorted(record.periods) == ["2010"]
    assert record.unended == []


def test_any_taxonomys_filing_dates_the_facts():
    # The latest filing day is every fact's: a dei cover-page fact filed 2012-02-23 says the facts reach FY2011's end.
    facts = _balance_ahead(_bac_fy2010())
    facts["facts"]["dei"] = {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        {"val": 1.0e10, "end": "2012-01-31", "fy": 2011, "fp": "FY", "form": "10-K", "filed": "2012-02-23",
         "accn": "0000070858-12-000089"}]}}}
    record = build_annual_record(XBRLParser(), facts, ticker="BAC", years_back=None)
    assert sorted(record.periods) == ["2010", "2011"]


def test_years_back_counts_the_years_that_have_ended():
    record = build_annual_record(XBRLParser(), _bac_fy2010(), ticker="BAC", years_back=1)
    assert sorted(record.periods) == ["2010"]


def test_a_years_end_reaches_neither_the_record_nor_a_vintage():
    parser = XBRLParser()
    record = build_annual_record(parser, _repaired(), ticker="STX", years_back=None)
    vintages = parser.extract_annual_vintages(_repaired())
    assert record.periods and vintages
    assert not any("_year_end" in p for p in record.periods.values())
    assert not any("_year_end" in p for by_accn in vintages.values() for p in by_accn.values())


def test_validation_leaves_a_years_end_out():
    clean, errors = validate_period({"fiscal_year": 2010, "revenue": 1.0e9, "_year_end": "2010-12-31"})
    assert errors == [] and "_year_end" not in clean
