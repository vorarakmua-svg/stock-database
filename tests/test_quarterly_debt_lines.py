"""Quarterly debt (qdebt7): a 10-Q note's short-term debt on a day its balance sheet doesn't show is no quarter
(BUG-416), and a 10-Q's long-term debt read from the annual record's own figure where it is a total less its current
part, or from several lines that make up the year end's figure (BUG-420)."""

import pytest

from src.parsers import xbrl_parser
from src.parsers.xbrl_parser import XBRLParser
from tests.conftest import usd


def _filings(*filings):
    """Company facts of filings, each ``(form, filed, end, {tag: value})``: what that filing tags on *end*."""
    us_gaap = {}
    for form, filed, end, tagged in filings:
        filing = dict(fy=int(filed[:4]), fp="FY" if form.startswith("10-K") else "Q1", form=form, filed=filed)
        for tag, val in tagged.items():
            us_gaap.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(usd(val, None, end, **filing))
    return {"facts": {"us-gaap": us_gaap}}


def _read(period, field):
    return period.get(field), period.get("_source_tags", {}).get(field)


_BS = {"LiabilitiesAndStockholdersEquity": 9.0e11, "Assets": 9.0e11}


# ---------------- BUG-416: a 10-Q note's short-term debt on another day ----------------

def _ge(note_tag="LongTermDebtAndCapitalLeaseObligationsCurrent", bs=_BS):
    # GE's 10-Q for 2015-09-30 tags LongTermDebtAndCapitalLeaseObligationsCurrent $2.0B at 2015-10-09 in a note.
    return _filings(
        ("10-K", "2015-02-27", "2014-12-31", {**_BS, "LongTermDebtAndCapitalLeaseObligations": 186.0e9,
                                              "ShortTermBorrowings": 70.0e9}),
        ("10-Q", "2015-11-02", "2015-09-30", {**bs, "LongTermDebtAndCapitalLeaseObligations": 180.011e9,
                                              "ShortTermBorrowings": 46.495e9}),
        ("10-Q", "2015-11-02", "2015-10-09", {note_tag: 2.0e9}))


@pytest.mark.parametrize("tag", ["LongTermDebtAndCapitalLeaseObligationsCurrent", "DebtCurrent",
                                 "ShortTermBorrowings", "LongTermDebtCurrent"])
def test_a_10q_notes_short_term_debt_on_a_day_its_balance_sheet_doesnt_show_is_no_quarter(tag):
    quarters = XBRLParser().extract_quarterly_financials(_ge(tag))
    assert "2015-10-09" not in quarters
    assert _read(quarters["2015-09-30"], "short_term_debt") == (46.495e9, "ShortTermBorrowings")


def test_a_10q_notes_long_term_debt_on_a_day_its_balance_sheet_doesnt_show_is_still_no_quarter():
    # BUG-319's rule stands beside BUG-416's
    quarters = XBRLParser().extract_quarterly_financials(_ge("LongTermDebt"))
    assert "2015-10-09" not in quarters


def test_a_10q_dated_by_its_total_assets_alone_drops_the_note_too():
    quarters = XBRLParser().extract_quarterly_financials(_ge(bs={"Assets": 9.0e11}))
    assert "2015-10-09" not in quarters


def test_a_filing_that_tags_no_balance_sheet_keeps_its_short_term_debt():
    # as BUG-319's long-term debt: a filing the company facts carry no balance sheet of keeps its figures
    facts = _filings(("10-Q", "2015-11-02", "2015-09-30", {"ShortTermBorrowings": 46.495e9}))
    quarter = XBRLParser().extract_quarterly_financials(facts)["2015-09-30"]
    assert _read(quarter, "short_term_debt") == (46.495e9, "ShortTermBorrowings")


def test_the_annual_records_short_term_debt_is_its_balance_sheets_not_a_notes_on_another_day():
    # a 10-K's note figure two days after the year end isn't the year's either
    facts = _filings(("10-K", "2016-02-26", "2015-12-31", {**_BS, "ShortTermBorrowings": 49.86e9}),
                     ("10-K", "2016-02-26", "2016-01-02", {"DebtCurrent": 1.0e9}))
    years = XBRLParser().extract_annual_financials(facts)
    assert _read(years["2015"], "short_term_debt") == (49.86e9, "ShortTermBorrowings")


# ---------------- BUG-420: the annual record's own figure, a total less its current part ----------------

def _ilmn(quarter_line=0.813741e9):
    # ILMN: its FY2013 10-K tags FY2012's DebtLongtermAndShorttermCombinedAmount $0.842373B beside LongTermDebtCurrent
    # $0.036967B (Q23 reads $0.805406B); its 10-Qs tag the year end's ConvertibleDebtNoncurrent $0.805406B, a concept
    # long-term debt doesn't map, and the quarter's.
    return _filings(
        ("10-K", "2013-02-15", "2012-12-30", {**_BS, "ConvertibleDebtNoncurrent": 0.805406e9,
                                              "LongTermDebtCurrent": 0.036967e9}),
        ("10-K", "2014-02-18", "2012-12-30", {**_BS, "DebtLongtermAndShorttermCombinedAmount": 0.842373e9,
                                              "LongTermDebtCurrent": 0.036967e9}),
        ("10-Q", "2013-05-01", "2012-12-30", {**_BS, "ConvertibleDebtNoncurrent": 0.805406e9,
                                              "LongTermDebtCurrent": 0.036967e9}),
        ("10-Q", "2013-05-01", "2013-03-31", {**_BS, "ConvertibleDebtNoncurrent": quarter_line,
                                              "LongTermDebtCurrent": 0.037641e9}))


def test_a_10q_line_carrying_the_annual_records_figure_less_its_current_part_is_read():
    parser = XBRLParser()
    facts = _ilmn()
    assert _read(parser.extract_annual_financials(facts)["2012"], "long_term_debt") == (
        0.805406e9, "DebtLongtermAndShorttermCombinedAmount")
    quarter = parser.extract_quarterly_financials(facts)["2013-03-31"]
    assert _read(quarter, "long_term_debt") == (0.813741e9, "ConvertibleDebtNoncurrent")
    assert _read(quarter, "short_term_debt") == (0.037641e9, "LongTermDebtCurrent")


def test_a_line_one_dollar_off_the_annual_records_figure_is_still_no_line():
    facts = _ilmn()
    for entry in facts["facts"]["us-gaap"]["ConvertibleDebtNoncurrent"]["units"]["USD"]:
        if entry["end"] == "2012-12-30":
            entry["val"] += 1
    assert XBRLParser().extract_quarterly_financials(facts)["2013-03-31"].get("long_term_debt") is None


# ---------------- BUG-420: several lines that make up the year end's figure ----------------

def _incy(quarter=None, year_end=None, current=None, ltd="LongTermDebtNoncurrent", maturities=None):
    # INCY: its 10-K's long-term debt $293.432M; its 10-Qs tag the year end's as two lines, its convertible notes
    # $276.445M and its subordinated convertible notes $16.987M, and the quarter's likewise.
    year_end = year_end or {"ConvertibleDebtNoncurrent": 276.445e6, "ConvertibleSubordinatedDebtNoncurrent": 16.987e6}
    quarter = quarter or {"ConvertibleDebtNoncurrent": 281.694e6, "ConvertibleSubordinatedDebtNoncurrent": 17.225e6}
    annual = {**_BS, ltd: 293.432e6, **(maturities or {})}
    return _filings(("10-K", "2011-02-25", "2010-12-31", annual),
                    ("10-Q", "2011-05-05", "2010-12-31", {**_BS, **year_end, **(maturities or {})}),
                    ("10-Q", "2011-05-05", "2011-03-31", {**_BS, **quarter, **(current or {})}))


def test_lines_making_up_the_year_ends_figure_are_the_quarters_long_term_debt_summed():
    quarter = XBRLParser().extract_quarterly_financials(_incy())["2011-03-31"]
    assert _read(quarter, "long_term_debt") == (281.694e6 + 17.225e6, "ConvertibleDebtNoncurrent")


def test_lines_within_the_rounding_of_the_year_ends_figure_make_it_up():
    year_end = {"ConvertibleDebtNoncurrent": 276.445e6 + 0.1e6, "ConvertibleSubordinatedDebtNoncurrent": 16.987e6}
    quarter = XBRLParser().extract_quarterly_financials(_incy(year_end=year_end))["2011-03-31"]
    assert quarter["long_term_debt"] == 281.694e6 + 17.225e6


def test_lines_short_of_the_year_ends_figure_beyond_the_rounding_dont():
    year_end = {"ConvertibleDebtNoncurrent": 276.445e6 - 0.2e6, "ConvertibleSubordinatedDebtNoncurrent": 16.987e6}
    assert XBRLParser().extract_quarterly_financials(_incy(year_end=year_end))["2011-03-31"].get(
        "long_term_debt") is None


def test_a_line_the_quarter_doesnt_tag_leaves_it_unknown():
    quarter = {"ConvertibleDebtNoncurrent": 281.694e6}
    assert XBRLParser().extract_quarterly_financials(_incy(quarter=quarter))["2011-03-31"].get(
        "long_term_debt") is None


def test_a_line_the_year_end_shows_empty_is_read_beside_the_others():
    # EQT's credit facility: $0 at 2021-12-31, $26M at 2022-03-31
    year_end = {"SeniorNotes": 4435.782e6, "OtherNotesPayable": 94.32e6, "LongTermLineOfCredit": 0.0}
    quarter = {"SeniorNotes": 4437.572e6, "OtherNotesPayable": 92.891e6, "LongTermLineOfCredit": 26.0e6}
    facts = _filings(("10-K", "2022-02-10", "2021-12-31", {**_BS, "LongTermDebtNoncurrent": 4530.102e6}),
                     ("10-Q", "2022-04-28", "2021-12-31", {**_BS, **year_end}),
                     ("10-Q", "2022-04-28", "2022-03-31", {**_BS, **quarter}))
    quarter_read = XBRLParser().extract_quarterly_financials(facts)["2022-03-31"]
    assert _read(quarter_read, "long_term_debt") == (4437.572e6 + 92.891e6 + 26.0e6, "OtherNotesPayable")


def test_two_sets_making_up_the_figure_are_no_lines():
    # the unsecured debt and the senior notes inside it are equal there: either makes it up with the secured debt
    year_end = {"SecuredDebt": 1891.553e6, "UnsecuredDebt": 2026.817e6, "SeniorNotes": 2026.817e6 + 1.0}
    facts = _filings(("10-K", "2012-02-20", "2011-12-31", {**_BS, "LongTermDebt": 3918.37e6}),
                     ("10-Q", "2012-05-01", "2011-12-31", {**_BS, **year_end}),
                     ("10-Q", "2012-05-01", "2012-03-31", {**_BS, "SecuredDebt": 1813.942e6,
                                                           "UnsecuredDebt": 2099.462e6, "SeniorNotes": 1902.462e6}))
    assert XBRLParser().extract_quarterly_financials(facts)["2012-03-31"].get("long_term_debt") is None


def test_lines_that_may_hold_the_maturities_beside_short_term_debt_arent_read():
    # notes and loans that may include their current part, beside the quarter's current maturities, at a year end
    # whose long-term debt is a total
    year_end = {"SeniorNotes": 276.445e6, "OtherNotesPayable": 16.987e6}
    quarter = {"SeniorNotes": 281.694e6, "OtherNotesPayable": 17.225e6}
    facts = _incy(quarter=quarter, year_end=year_end, current={"LongTermDebtCurrent": 5.0e6}, ltd="LongTermDebt")
    assert XBRLParser().extract_quarterly_financials(facts)["2011-03-31"].get("long_term_debt") is None


def test_noncurrent_lines_beside_short_term_debt_are_read():
    facts = _incy(current={"LongTermDebtCurrent": 5.0e6}, ltd="LongTermDebt")
    assert XBRLParser().extract_quarterly_financials(facts)["2011-03-31"]["long_term_debt"] == 281.694e6 + 17.225e6


def test_lines_beside_short_term_debt_at_a_noncurrent_year_end_with_maturities_are_read():
    year_end = {"SeniorNotes": 276.445e6, "OtherNotesPayable": 16.987e6}
    quarter = {"SeniorNotes": 281.694e6, "OtherNotesPayable": 17.225e6}
    facts = _incy(quarter=quarter, year_end=year_end, current={"LongTermDebtCurrent": 5.0e6},
                  maturities={"LongTermDebtCurrent": 4.0e6})
    assert XBRLParser().extract_quarterly_financials(facts)["2011-03-31"]["long_term_debt"] == 281.694e6 + 17.225e6


def test_lines_beside_short_term_debt_must_all_be_noncurrent():
    year_end = {"ConvertibleDebtNoncurrent": 276.445e6, "OtherNotesPayable": 16.987e6}
    quarter = {"ConvertibleDebtNoncurrent": 281.694e6, "OtherNotesPayable": 17.225e6}
    facts = _incy(quarter=quarter, year_end=year_end, current={"LongTermDebtCurrent": 5.0e6}, ltd="LongTermDebt")
    assert XBRLParser().extract_quarterly_financials(facts)["2011-03-31"].get("long_term_debt") is None


def test_the_10qs_latest_year_end_decides_the_lines():
    # a 10-Q showing two year ends: the earlier's lines are A and B, the later's A and C; the later's are read
    facts = _filings(("10-K", "2011-02-25", "2010-12-31", {**_BS, "LongTermDebtNoncurrent": 300.0e6}),
                     ("10-K", "2012-02-25", "2011-12-31", {**_BS, "LongTermDebtNoncurrent": 400.0e6}),
                     ("10-Q", "2012-05-05", "2010-12-31", {"SeniorNotes": 200.0e6, "OtherNotesPayable": 100.0e6,
                                                           "SecuredDebt": 7.0e6}),
                     ("10-Q", "2012-05-05", "2011-12-31", {**_BS, "SeniorNotes": 250.0e6, "OtherNotesPayable": 1.0e6,
                                                           "SecuredDebt": 150.0e6}),
                     ("10-Q", "2012-05-05", "2012-03-31", {**_BS, "SeniorNotes": 260.0e6, "OtherNotesPayable": 2.0e6,
                                                           "SecuredDebt": 140.0e6}))
    quarter = XBRLParser().extract_quarterly_financials(facts)["2012-03-31"]
    assert _read(quarter, "long_term_debt") == (140.0e6 + 260.0e6, "SecuredDebt")


def test_a_year_end_one_line_carries_is_no_year_end_for_lines():
    # the 10-Q's senior notes are the year end's total, and may hold the maturities beside the quarter's short-term
    # debt: their noncurrent parts, which make it up too, aren't read in their place
    year_end = {"SeniorNotes": 293.432e6, "ConvertibleDebtNoncurrent": 276.445e6,
                "ConvertibleSubordinatedDebtNoncurrent": 16.987e6}
    quarter = {"SeniorNotes": 298.919e6, "ConvertibleDebtNoncurrent": 281.694e6,
               "ConvertibleSubordinatedDebtNoncurrent": 17.225e6}
    facts = _incy(quarter=quarter, year_end=year_end, current={"LongTermDebtCurrent": 5.0e6}, ltd="LongTermDebt")
    assert XBRLParser().extract_quarterly_financials(facts)["2011-03-31"].get("long_term_debt") is None


def test_a_10q_with_one_line_carrying_the_figure_reads_that_line_not_a_sum():
    year_end = {"ConvertibleDebtNoncurrent": 293.432e6, "ConvertibleSubordinatedDebtNoncurrent": 16.987e6,
                "OtherLongTermDebtNoncurrent": 276.445e6}
    quarter = {"ConvertibleDebtNoncurrent": 299.0e6, "ConvertibleSubordinatedDebtNoncurrent": 17.225e6,
               "OtherLongTermDebtNoncurrent": 281.694e6}
    quarter_read = XBRLParser().extract_quarterly_financials(_incy(quarter=quarter, year_end=year_end))["2011-03-31"]
    assert _read(quarter_read, "long_term_debt") == (299.0e6, "ConvertibleDebtNoncurrent")


def test_a_quarter_reading_its_own_long_term_debt_keeps_it():
    quarter = {"ConvertibleDebtNoncurrent": 281.694e6, "ConvertibleSubordinatedDebtNoncurrent": 17.225e6,
               "LongTermDebtNoncurrent": 300.0e6}
    quarter_read = XBRLParser().extract_quarterly_financials(_incy(quarter=quarter))["2011-03-31"]
    assert _read(quarter_read, "long_term_debt") == (300.0e6, "LongTermDebtNoncurrent")


@pytest.mark.parametrize("column, expected", [
    ({"A1Notes": 1.0, "B2Notes": 2.0}, (("A1Notes", "B2Notes"), ())),
    ({"A1Notes": 1.0, "B2Notes": 2.0, "C3Notes": 0.0}, (("A1Notes", "B2Notes"), ("C3Notes",))),
    ({"A1Notes": 1.0, "B2Notes": 2.0, "C3Notes": 3.0}, (("A1Notes", "B2Notes"), ())),  # a line alone is no set
    ({"A1Notes": 1.5, "B2Notes": 1.5}, None),  # equal figures: one line tagged twice
    ({"A1Notes": 1.0, "LongTermDebt": 2.0}, None),  # a total is no line
    ({"A1Notes": 1.0, "B2Notes": 2.0, "C3NotesFairValue": 0.0, "LongTermDebt": 0.0},
     (("A1Notes", "B2Notes"), ())),  # nor is an empty fair value or total
    ({"A1Notes": 1.0, "B2NotesFairValue": 2.0}, None),  # a fair value is no line
    ({"A1Notes": 1.0, "B2Notes": 2.0, "C3Notes": 0.001}, (("A1Notes", "B2Notes"), ())),  # no more lines than needed
    ({"A1Notes": 1.0, "B2Notes": 2.0, "C3Notes": 0.4, "D4Notes": 2.6}, None),  # two sets
    ({"A1Notes": 0.6, "B2Notes": 0.6000001, "C3Notes": 0.6000002, "D4Notes": 0.6000003, "E5Notes": 0.6000004},
     (("A1Notes", "B2Notes", "C3Notes", "D4Notes", "E5Notes"), ())),
    ({"A1Notes": 0.5, "B2Notes": 0.5000001, "C3Notes": 0.5000002, "D4Notes": 0.5000003, "E5Notes": 0.5000004,
      "F6Notes": 0.5000005}, None),  # six lines: past _MOST_LINES
])
def test_lines_making_up(column, expected):
    figure = 3.0
    assert xbrl_parser._lines_making_up(column, {figure}) == expected



# ---------------- BUG-451 (review 49): the latest filing decides, whatever order the facts come in ----------------

@pytest.mark.parametrize("year_end, first, amended, read", [
    # one line
    ({"ConvertibleDebtNoncurrent": 293.432e6}, {"ConvertibleDebtNoncurrent": 290.0e6},
     {"ConvertibleDebtNoncurrent": 291.0e6}, (291.0e6, "ConvertibleDebtNoncurrent")),
    # a set of lines summed
    ({"ConvertibleDebtNoncurrent": 276.445e6, "ConvertibleSubordinatedDebtNoncurrent": 16.987e6},
     {"ConvertibleDebtNoncurrent": 281.694e6, "ConvertibleSubordinatedDebtNoncurrent": 17.225e6},
     {"ConvertibleDebtNoncurrent": 282.0e6, "ConvertibleSubordinatedDebtNoncurrent": 17.3e6},
     (282.0e6 + 17.3e6, "ConvertibleDebtNoncurrent")),
])
def test_a_later_10q_listed_first_still_decides_the_quarters_lines(year_end, first, amended, read):
    # the 10-Q/A filed after the 10-Q comes first in the company facts: its figure is still the one read
    facts = _filings(("10-Q/A", "2011-06-01", "2010-12-31", {**_BS, **year_end}),
                     ("10-Q/A", "2011-06-01", "2011-03-31", {**_BS, **amended}),
                     ("10-K", "2011-02-25", "2010-12-31", {**_BS, "LongTermDebtNoncurrent": 293.432e6}),
                     ("10-Q", "2011-05-05", "2010-12-31", {**_BS, **year_end}),
                     ("10-Q", "2011-05-05", "2011-03-31", {**_BS, **first}))
    assert _read(XBRLParser().extract_quarterly_financials(facts)["2011-03-31"], "long_term_debt") == read
