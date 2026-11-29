"""Two splits the filings restate between the same two filings' views of a period aren't a third split (BUG-265)."""

import pytest

from src.parsers.xbrl_parser import XBRLParser, _composite, _split_restatements

EPS, BASIC, OUTSTANDING = ("EarningsPerShareDiluted", "WeightedAverageNumberOfSharesOutstandingBasic",
                           "CommonStockSharesOutstanding")


def _entry(val, start, end, form, filed):
    entry = {"val": val, "end": end, "form": form, "filed": filed, "accn": filed, "fy": int(filed[:4]),
             "fp": "FY" if form == "10-K" else "Q1"}
    if start:
        entry["start"] = start
    return entry


def _facts(rows):
    """{tag: [(value, start, end, form, filed), ...]} as companyfacts."""
    return {"facts": {"us-gaap": {tag: {"units": {"USD/shares" if tag == EPS else "shares":
                                                  [_entry(*row) for row in entries]}}
                                  for tag, entries in rows.items()}}}


# CPRT around its 2:1 splits of November 2022 and August 2023: the FY2022 10-K (2022-09-27) and the FY2023 10-K
# (2023-09-28) give FY2021-22's counts and EPS before both splits and after both, 4x apart; FY2022's first quarter,
# restated in the 10-Q of 2022-11-18, and the count outstanding at FY2022's end (10-Qs of 2022-11-18 and 2023-05-25,
# the FY2023 10-K) show each split alone.
FY21, FY22 = ("2020-08-01", "2021-07-31"), ("2021-08-01", "2022-07-31")
Q1_22, Q1_23 = ("2021-08-01", "2021-10-31"), ("2022-08-01", "2022-10-31")
_CPRT = {
    BASIC: [(236.0e6, *FY21, "10-K", "2021-09-27"), (236.0e6, *FY21, "10-K", "2022-09-27"),
            (944.0e6, *FY21, "10-K", "2023-09-28"),
            (237.4e6, *FY22, "10-K", "2022-09-27"), (949.6e6, *FY22, "10-K", "2023-09-28"),
            (237.068e6, *Q1_22, "10-Q", "2021-11-19"), (474.136e6, *Q1_22, "10-Q", "2022-11-18"),
            (476.099e6, *Q1_23, "10-Q", "2022-11-18"), (952.198e6, *Q1_23, "10-Q", "2023-11-21")],
    EPS: [(3.96, *FY21, "10-K", "2021-09-27"), (3.96, *FY21, "10-K", "2022-09-27"), (0.99, *FY21, "10-K", "2023-09-28"),
          (4.56, *FY22, "10-K", "2022-09-27"), (1.14, *FY22, "10-K", "2023-09-28"),
          (1.08, *Q1_22, "10-Q", "2021-11-19"), (0.54, *Q1_22, "10-Q", "2022-11-18"),
          (0.52, *Q1_23, "10-Q", "2022-11-18"), (0.26, *Q1_23, "10-Q", "2023-11-21")],
    OUTSTANDING: [(238.0e6, None, FY22[1], "10-K", "2022-09-27"), (476.0e6, None, FY22[1], "10-Q", "2022-11-18"),
                  (476.0e6, None, FY22[1], "10-Q", "2023-05-25"), (952.0e6, None, FY22[1], "10-K", "2023-09-28")],
}


def test_two_splits_between_one_pair_of_filings_are_no_third_split():
    # BUG-265: the 10-Ks' 4x was read as a 4:1 split of its own beside the two 2:1s, so a figure filed after both sat
    # 16x the basis before them where it is 4x, and CPRT's FY2021-22 quarters were stored at 16x their count (3,773M
    # for 2020's first quarter beside 952M two years later) and EPS a sixteenth.
    assert _split_restatements(_facts(_CPRT)["facts"]["us-gaap"]) == [
        ("2022-09-27", "2022-11-18", 2.0), ("2023-05-25", "2023-09-28", 2.0)]


def test_two_splits_put_a_quarter_onto_its_years_basis_once():
    # FY2022's first quarter, filed before both splits, goes onto its year's latest basis (the FY2023 10-K's, after
    # both) by 4, not 16.
    quarterly = XBRLParser().extract_quarterly_financials(_facts(_CPRT))
    assert quarterly["2021-10-31"]["weighted_avg_shares_basic"] == pytest.approx(948.272e6)
    assert quarterly["2021-10-31"]["eps_diluted"] == pytest.approx(0.27)


def test_a_composite_without_its_parts_stays():
    # A pair of filings straddling two splits whose parts no other pair shows is the only record of them: it stays.
    rows = {BASIC: [r for r in _CPRT[BASIC] if r[2] in (FY21[1], FY22[1])],
            EPS: [r for r in _CPRT[EPS] if r[2] in (FY21[1], FY22[1])]}
    assert _split_restatements(_facts(rows)["facts"]["us-gaap"]) == [("2022-09-27", "2023-09-28", 4.0)]


def test_a_composite_of_one_split_alone_stays():
    # Two splits multiply to the composite; one of them beside it, at another ratio, explains nothing.
    rows = {tag: [r for r in _CPRT[tag] if r[2] != Q1_22[1]] for tag in (BASIC, EPS)}
    assert _split_restatements(_facts(rows)["facts"]["us-gaap"]) == [
        ("2022-09-27", "2023-09-28", 4.0), ("2022-11-18", "2023-11-21", 2.0)]


def test_only_splits_in_windows_overlapping_the_composites_make_it():
    # CPRT's 2:1s of 2012 and 2017 multiply to 4 too, but lie before the two filings; nor does a later pair count.
    composite = ("2022-09-27", "2023-09-28", 4.0)
    assert not _composite(composite, [("2012-03-09", "2012-06-11", 2.0), ("2017-02-28", "2017-05-25", 2.0)])
    assert not _composite(composite, [("2024-03-01", "2024-06-01", 2.0), ("2025-03-01", "2025-06-01", 2.0)])
    assert _composite(composite, [("2012-03-09", "2012-06-11", 2.0), ("2022-09-27", "2022-11-18", 2.0),
                                  ("2023-05-25", "2023-09-28", 2.0)])
    assert not _composite(composite, [("2022-09-27", "2022-11-18", 2.0), ("2023-05-25", "2023-09-28", 3.0)])
