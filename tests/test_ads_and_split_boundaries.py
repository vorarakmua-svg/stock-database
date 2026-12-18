"""BUG-081: tests that hold the rules of iterations 43-50's fixes the suite left unpinned (mutants of them survived).

Each test says which mutant of the code at HEAD it kills (see qa/evidence/bug081-mutants.json).
"""
import sqlite3

import pytest

from src.exporters.sqlite_store import SQLiteStore
from src.valuation.engine import run_valuations
from src.valuation.inputs import FYRecord, _ads_ratio, _filed_between, _undo_splits_after_price, load_inputs
from tests.test_valuation_inputs import _foreign_issuer_db


def _connect(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


# --- the ADS ratio (BUG-065, BUG-076) ----------------------------------------------------------------------------

@pytest.mark.parametrize("filed_to_market, ratio", [
    (2.2, None),                  # 10% off an ADS of 2: the 5% band is tighter than the quarter share below n = 5
    (3.2, None),                  # 6.7% off 3
    (2.09, 2.0), (3.1, 3.0),      # 4.5% off 2, 3.3% off 3: inside
    (8.3, None), (10.3, None),    # beyond a quarter of a share, though within 5% of 8 and 10
    (8.2, 8.0), (10.2, 10.0),
    (1 / 2.2, None), (1 / 8.3, None),   # the same drift on ADSs to the share
    (0.5, 0.5), (1 / 8.2, 1 / 8),
    (0.8, 1.0), (1.25, 1.0), (0.79, None), (1.26, None),  # the 1:1 band's edges
])
def test_an_ads_ratio_is_within_five_percent_and_a_quarter_of_a_share(filed_to_market, ratio):
    # BUG-081 (mutants: the 5% tolerance widened to 30%, the quarter-share cap dropped).
    read = _ads_ratio(filed_to_market)
    assert read == (pytest.approx(ratio) if ratio is not None else None)


def test_an_ads_of_one_share_per_two_is_read_as_a_fraction():
    # BUG-081 (mutant: the 1/n branch returns n). TWO ADSs to the share: the count filed is half the market's.
    assert _ads_ratio(0.5) == 0.5
    assert _ads_ratio(1 / 3) == pytest.approx(1 / 3)


def test_a_40_f_filer_is_a_foreign_issuer_too(tmp_path):
    # BUG-081 (mutant: a 40-F isn't a foreign filing). Canadian issuers file 40-Fs; their ADS gap reads like a 20-F's.
    conn = _connect(_foreign_issuer_db(tmp_path, "40-F", 25.93e9, 5.186e9, 421.70))
    inputs = load_inputs(conn, "ADR")
    conn.close()
    assert (inputs.ads_ratio, round(inputs.fy_records[-1].eps_diluted, 6)) == (5.0, 8.5)


def _foreign_issuer_with_ffo(tmp_path):
    db_path = _foreign_issuer_db(tmp_path, "20-F", 25.93e9, 5.186e9, 421.70)
    conn = sqlite3.connect(db_path)
    for fy in (2023, 2024, 2025):
        conn.execute("INSERT INTO metrics_annual (ticker, fiscal_year, ffo_per_share) VALUES ('ADR', ?, 1.0)", (fy,))
    conn.commit()
    conn.close()
    return db_path


def test_the_ads_basis_moves_every_per_share_figure_of_every_year(tmp_path):
    # BUG-081 (mutants: the ADS step leaves split_factor, FFO per share, the EPS or the share count alone): each
    # figure goes onto the ADS basis as the EPS does, for every year, so that split_factor says how far the filed
    # figures moved (1/5) and the figures still agree with each other.
    conn = _connect(_foreign_issuer_with_ffo(tmp_path))
    records = load_inputs(conn, "ADR").fy_records
    conn.close()
    assert [r.fiscal_year for r in records] == [2023, 2024, 2025]
    for record, eps in zip(records, (1.07, 1.36, 1.70)):
        assert round(record.split_factor, 9) == 0.2
        assert round(record.eps_diluted, 6) == round(eps * 5, 6)
        assert round(record.ffo_per_share, 6) == 5.0
        assert round(record.shares) == round(5.186e9)


def test_an_ads_ratio_is_stamped_on_the_models_that_value_and_on_none_that_dont(tmp_path):
    # BUG-081 (mutant: ads_ratio stamped on a not-applicable result too). A model that valued nothing has no
    # per-ADS value to qualify.
    conn = _connect(_foreign_issuer_with_ffo(tmp_path))
    results = run_valuations(load_inputs(conn, "ADR"))
    conn.close()
    assert any(r.applicable for r in results) and any(not r.applicable for r in results)
    for result in results:
        assert ("ads_ratio" in result.assumptions) == result.applicable, result.model


# --- the filing window of a split (BUG-047, BUG-072) --------------------------------------------------------------

@pytest.mark.parametrize("split, f_old, f_new, between", [
    (("2018-06-01", 2.0), "2018-02-20", "2019-02-20", True),
    (("2019-06-01", 2.0), "2018-02-20", "2019-02-20", False),   # after the newer filing: it restates nothing in it
    (("2017-06-01", 2.0), "2018-02-20", "2019-02-20", False),   # before the older filing: both reflect it
    (("2019-02-20", 2.0), "2018-02-20", "2019-02-20", True),    # on the newer filing's day: in it
    (("2019-02-21", 2.0), "2018-02-20", "2019-02-20", False),
    (("2018-02-20", 2.0), "2018-02-20", "2019-02-20", False),   # on the older filing's day: in it, no seam
    (("2018-02-21", 2.0), "2018-02-20", "2019-02-20", True),
    (("2018-06-01", 0.5), "2018-02-20", "2019-02-20", True),    # a reverse split, the same window
    (("2019-06-01", 0.5), "2018-02-20", "2019-02-20", False),
    (("2018-06-01", 2.0), None, "2019-02-20", True),            # an unknown date doesn't decide
    (("2018-06-01", 2.0), "2018-02-20", None, True),
    (("2019-06-01", 1.589), "2018-02-20", "2019-02-20", True),  # a spin-off's price factor: no filing restates it
    (("2017-06-01", 1.589), "2018-02-20", "2019-02-20", True),
])
def test_a_split_lies_between_two_filings_when_dated_after_the_older_and_no_later_than_the_newer(
        split, f_old, f_new, between):
    # BUG-081 (mutants: the newer date ignored; non-simple ratios judged too, which moved RTX's FY2016-19 split
    # factor from 1.589 to 1.5717 when the callers didn't screen them). Through `_normalize_splits` the rule is held
    # for the dates (tests above); this holds the function itself, the ratios included.
    assert _filed_between(split, f_old, f_new) is between


# --- a split the filing restated after the price's day (BUG-060) ---------------------------------------------------

def _years(split_factor=1.0):
    return [FYRecord(fiscal_year=2023 + k, period_end=f"{2023 + k}-12-31", net_income=1.0e9, total_equity=4.0e9,
                     eps_diluted=3.0, shares=1.0e8, fcf=None, ffo_per_share=2.0, split_factor=split_factor)
            for k in range(3)]


@pytest.mark.parametrize("splits, filed, priced_on, factor", [
    ([("2026-02-01", 10.0)], "2026-02-20", "2026-01-10", 10.0),   # restated by the filing, after the price
    ([("2026-02-01", 10.0)], "2026-02-20", "2026-03-01", 1.0),    # before the price: in it
    ([("2026-02-01", 10.0)], "2026-02-20", "2026-02-01", 1.0),    # on the price's own day: in it
    ([("2026-02-02", 10.0)], "2026-02-20", "2026-02-01", 10.0),   # the day after: not
    ([("2026-02-20", 10.0)], "2026-02-20", "2026-01-10", 10.0),   # on the filing's day: it restated it
    ([("2026-02-21", 10.0)], "2026-02-20", "2026-01-10", 1.0),    # after the filing: nothing restated it
    ([("2026-02-01", 1.589)], "2026-02-20", "2026-01-10", 1.0),   # a spin-off's price factor: no filing restates it
    ([("2026-02-01", 10.0), ("2026-02-05", 1.589)], "2026-02-20", "2026-01-10", 10.0),
    ([("2026-02-01", 0.1)], "2026-02-20", "2026-01-10", 0.1),     # a reverse split
    ([("2026-02-01", 10.0)], None, "2026-01-10", 1.0),            # no filing date: nothing to say a filing restated it
    ([("2026-02-01", 10.0)], "2026-02-20", None, 1.0),            # no price date
])
def test_only_a_share_split_the_filing_restated_after_the_price_is_taken_out(splits, filed, priced_on, factor):
    # BUG-081 (mutants: non-simple factors undone too; no guard on the filing's date; `<` -> `<=` on the price's
    # day; `<=` -> `<` on the filing's).
    records = _years()
    _undo_splits_after_price(records, splits, filed, priced_on)
    for record in records:
        assert round(record.split_factor, 9) == round(1.0 / factor, 9)
        assert round(record.eps_diluted, 9) == round(3.0 * factor, 9)
        assert round(record.ffo_per_share, 9) == round(2.0 * factor, 9)
        assert round(record.shares, 3) == round(1.0e8 / factor, 3)


def test_a_filing_without_a_date_takes_no_split_out_of_a_years_figures(tmp_path):
    # BUG-081 (mutant: the guard on the filing's date dropped, `str(None)` sorts after every date). Through
    # `load_inputs`: the FY2025 filing's date unknown, a 10:1 split after the price's day.
    from tests.test_valuation_inputs import _restated_after_the_price_db
    db_path = _restated_after_the_price_db(tmp_path, "2026-01-10", 1000.0, 1.3375e8)
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE financials_annual SET filed_date = NULL")
    conn.commit()
    conn.close()
    conn = _connect(db_path)
    latest = load_inputs(conn, "KLA").fy_records[-1]
    conn.close()
    assert (latest.split_factor, round(latest.eps_diluted, 6), latest.shares) == (1.0, 3.037, 1.3375e9)


# --- the date a seam's filing is judged by (BUG-047) --------------------------------------------------------------

def _eps_detected_db(tmp_path, split_date):
    """FY2016-25 whose weighted diluted count is never filed, so the detection reads net income / EPS: the count
    doubles in FY2017 by a stock-paid merger (EPS up), and *split_date* is a 2:1 split every year stored reflects."""
    db_path = tmp_path / "eps_detected.db"
    store = SQLiteStore(db_path=db_path)
    conn = store._connect()
    store._create_schema(conn)
    conn.execute("INSERT INTO companies (ticker, sector_class) VALUES ('EPS', 'general')")
    for fy in range(2016, 2026):
        shares = 1.0e8 if fy < 2017 else 2.0e8
        eps = 2.0 if fy < 2017 else 2.1 + 0.1 * (fy - 2017)
        for filed in [f"{f + 1}-02-20" for f in range(fy, min(fy + 2, 2025) + 1)]:
            conn.execute("INSERT INTO financials_annual_vintages (ticker, fiscal_year, accn, filed_date, period_end, "
                         "net_income, eps_diluted) VALUES ('EPS', ?, ?, ?, ?, ?, ?)",
                         (fy, f"acc-{filed[:4]}", filed, f"{fy}-12-31", eps * shares, eps))
        conn.execute("INSERT INTO financials_annual (ticker, fiscal_year, period_end, filed_date, net_income, "
                     "total_equity, eps_diluted) VALUES ('EPS', ?, ?, ?, ?, 1.0e9, ?)",
                     (fy, f"{fy}-12-31", f"{min(fy + 2, 2025) + 1}-02-20", eps * shares, eps))
    conn.execute("INSERT INTO split_events (ticker, date, ratio) VALUES ('EPS', ?, 2.0)", (split_date,))
    conn.commit()
    conn.close()
    return db_path


def test_the_filing_date_judged_is_the_one_of_the_figure_the_detection_reads(tmp_path):
    # BUG-081 (mutant: the date is always the weighted count's). With no weighted count the detection reads net
    # income / EPS, so the filing dates that place a split are the EPS's: the 2:1 split of 2017-03-01 is in every
    # filing of FY2017 on and in the last filing of FY2016, so it explains no seam, and the merger's doubling stays
    # (as in test_a_split_every_stored_year_already_reflects_explains_no_seam, for a count that is never filed).
    conn = _connect(_eps_detected_db(tmp_path, "2017-03-01"))
    first = load_inputs(conn, "EPS").fy_records[0]
    conn.close()
    assert (first.fiscal_year, first.split_factor, first.eps_diluted) == (2016, 1.0, 2.0)
