"""Noncurrent debt lines a balance sheet shows side by side, summed where the filer's own evidence shows neither is a
part of the other (BUG-330, the decided option A): a total of its debt it tags on the date is those lines and its
current debt, and no fewer of them, to the rounding of the figures. Without such a total the lines stay as filed:
CRM's FY2014 10-K tags its term loan ($255M) and convertible notes ($1.047B) and no total, and BUG-319 reads the
notes."""

import pytest

from src.parsers.annual_snapshots import build_snapshots
from src.parsers.calculated_metrics import CalculatedMetrics
from src.parsers.xbrl_parser import XBRLParser
from tests.conftest import usd

_K10 = dict(fy=2014, fp="FY", form="10-K", filed="2014-03-05")
_LATER = dict(fy=2015, fp="FY", form="10-K", filed="2015-03-06")
_Q10 = dict(fy=2015, fp="Q1", form="10-Q", filed="2014-05-30")
_END = "2014-01-31"
_CRM = {"LongTermDebtNoncurrent": 0.255e9, "ConvertibleLongTermNotesPayable": 1.04693e9, "LongTermDebtCurrent": 0.030e9}


def _facts(end=_END, filing=_K10, **tagged):
    """A balance sheet on *end* (its totals tagged beside) holding the given tags (tag=value)."""
    us_gaap = {tag: {"units": {"USD": [usd(val, None, end, **filing)]}} for tag, val in tagged.items()}
    for tag in ("LiabilitiesAndStockholdersEquity", "Assets"):
        us_gaap[tag] = {"units": {"USD": [usd(9.153e9, None, end, **filing)]}}
    return {"facts": {"us-gaap": us_gaap}}


def _add(facts, filing, end=_END, **tagged):
    for tag, val in dict(tagged, LiabilitiesAndStockholdersEquity=9.153e9, Assets=9.153e9).items():
        facts["facts"]["us-gaap"].setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(
            usd(val, None, end, **filing))
    return facts


def _ltd(period):
    return period.get("long_term_debt"), period.get("_source_tags", {}).get("long_term_debt")


def _year(facts, fy="2014"):
    return XBRLParser().extract_annual_financials(facts)[fy]


def test_crms_fy2014_lines_without_a_total_stay_as_filed():
    assert _ltd(_year(_facts(**_CRM))) == (1.04693e9, "ConvertibleLongTermNotesPayable")


@pytest.mark.parametrize("total", ["LongTermDebt", "NotesPayable", "DebtLongtermAndShorttermCombinedAmount",
                                   "DebtAndCapitalLeaseObligations",
                                   "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
                                   "DebtInstrumentCarryingAmount"])
def test_lines_a_total_and_the_current_debt_make_up_are_summed(total):
    year = _year(_facts(**_CRM, **{total: 1.33193e9}))
    assert _ltd(year) == (pytest.approx(1.30193e9), "LongTermDebtNoncurrent")
    assert CalculatedMetrics().calculate_all(year)["total_debt"] == pytest.approx(1.33193e9)


def test_within_the_rounding_of_the_figures():
    assert _ltd(_year(_facts(**_CRM, DebtInstrumentCarryingAmount=1.3325e9)))[0] == pytest.approx(1.30193e9)


def test_not_beyond_it():
    assert _ltd(_year(_facts(**_CRM, DebtInstrumentCarryingAmount=1.3330e9))) == (
        1.04693e9, "ConvertibleLongTermNotesPayable")


def test_a_total_the_lines_make_up_without_the_current_debt_beside_it_proves_nothing():
    # CRM's FY2018: its $0.695B term loan and $1.023B of notes make up $1.719B, but it tags $1.025B of current debt:
    # the notes are that current debt (moved to current), not a line beside the loan
    assert _ltd(_year(_facts(LongTermDebtNoncurrent=0.695e9, SeniorLongTermNotes=1.023e9, LongTermDebtCurrent=1.025e9,
                             DebtInstrumentCarryingAmount=1.718e9))) == (0.695e9, "LongTermDebtNoncurrent")


def test_with_no_current_debt_tagged_the_lines_alone_make_it_up():
    year = _year(_facts(LongTermDebtNoncurrent=0.255e9, ConvertibleLongTermNotesPayable=1.04693e9,
                        DebtInstrumentCarryingAmount=1.30193e9))
    assert _ltd(year) == (pytest.approx(1.30193e9), "LongTermDebtNoncurrent")


def test_the_borrowings_and_maturities_together_are_the_current_debt():
    year = _year(_facts(**_CRM, ShortTermBorrowings=0.1e9, DebtLongtermAndShorttermCombinedAmount=1.43193e9))
    assert _ltd(year)[0] == pytest.approx(1.30193e9)


def test_a_total_fewer_of_the_lines_make_up_proves_nothing():
    # the loan and the current debt make up the total: the notes are no line beside it (STLD's FY2012 unsecured
    # notes inside its noncurrent debt), however a sum of all of them falls
    facts = _facts(LongTermDebtNoncurrent=2.173e9, UnsecuredLongTermDebt=1.6e9, LongTermDebtCurrent=0.030e9,
                   LongTermDebt=2.203e9, DebtInstrumentCarryingAmount=3.803e9)
    assert _ltd(_year(facts)) == (2.173e9, "LongTermDebtNoncurrent")


def test_two_sets_of_lines_a_total_proves_are_no_proof():
    facts = _facts(LongTermDebtNoncurrent=1.0e9, LongTermNotesPayable=0.4e9, UnsecuredLongTermDebt=0.6e9,
                   LongTermDebt=1.4e9, DebtInstrumentCarryingAmount=1.6e9)
    assert _ltd(_year(facts)) == (1.0e9, "LongTermDebtNoncurrent")


def test_lines_a_total_proves_beside_a_figure_outside_it_stand_after_it():
    # the total is the two other lines alone: their sum takes the second's place, and the first, no part of it, is read
    facts = _facts(LongTermDebtNoncurrent=1.0e9, LongTermNotesPayable=0.4e9, UnsecuredLongTermDebt=0.3e9,
                   DebtInstrumentCarryingAmount=0.7e9)
    assert _ltd(_year(facts)) == (1.0e9, "LongTermDebtNoncurrent")


def test_a_figure_outside_the_lines_a_total_proves_and_under_half_their_sum_is_a_part():
    facts = _facts(LongTermDebtNoncurrent=0.1e9, LongTermNotesPayable=0.4e9, UnsecuredLongTermDebt=0.3e9,
                   DebtInstrumentCarryingAmount=0.7e9)
    assert _ltd(_year(facts)) == (pytest.approx(0.7e9), "LongTermNotesPayable")


def test_one_figure_under_two_tags_is_one_line():
    facts = _facts(LongTermDebtNoncurrent=0.255e9, LongTermDebtAndCapitalLeaseObligations=0.255e9,
                   ConvertibleLongTermNotesPayable=1.04693e9, LongTermDebtCurrent=0.030e9,
                   DebtInstrumentCarryingAmount=1.33193e9)
    assert _ltd(_year(facts))[0] == pytest.approx(1.30193e9)


def test_a_total_that_counts_one_figure_under_two_tags_twice_proves_nothing():
    facts = _facts(LongTermDebtNoncurrent=0.255e9, LongTermDebtAndCapitalLeaseObligations=0.255e9,
                   ConvertibleLongTermNotesPayable=1.04693e9, LongTermDebtCurrent=0.030e9,
                   DebtInstrumentCarryingAmount=1.58693e9)
    assert _ltd(_year(facts)) == (1.04693e9, "ConvertibleLongTermNotesPayable")


def test_a_line_long_term_debt_doesnt_read_beside_one_it_does():
    year = _year(_facts(LongTermDebtAndCapitalLeaseObligations=5.0e9, OtherLongTermDebtNoncurrent=0.5e9,
                        LongTermDebtAndCapitalLeaseObligationsCurrent=0.25e9, DebtInstrumentCarryingAmount=5.75e9))
    assert _ltd(year) == (5.5e9, "LongTermDebtAndCapitalLeaseObligations")


def test_lines_long_term_debt_doesnt_read_stand_as_the_dates_noncurrent_figure():
    # EQIX's shape: senior notes and loans payable under concepts long-term debt doesn't read; here a total proves them
    year = _year(_facts(SeniorLongTermNotes=16.910e9, LongTermLoansPayable=0.686e9, LongTermDebtCurrent=1.299e9,
                        DebtInstrumentCarryingAmount=18.895e9))
    assert _ltd(year) == (pytest.approx(17.596e9), "LongTermDebtNoncurrent")


def test_equinixs_fy2025_lines_no_total_makes_up_stay_unread():
    # its DebtInstrumentCarryingAmount $19.062B is $0.167B above the lines and the maturities ($18.895B)
    year = _year(_facts(SeniorLongTermNotes=16.910e9, LongTermLoansPayable=0.686e9, LongTermDebtCurrent=1.299e9,
                        DebtInstrumentCarryingAmount=19.062e9))
    assert _ltd(year) == (None, None)


def test_a_line_of_zero_is_no_line():
    facts = _facts(LongTermDebtNoncurrent=1.0e9, OtherLongTermDebtNoncurrent=0.0, ConvertibleLongTermNotesPayable=0.3e9,
                   DebtInstrumentCarryingAmount=1.3e9)
    assert _ltd(_year(facts))[0] == pytest.approx(1.3e9)


def test_a_negative_figure_is_no_line():
    facts = _facts(LongTermDebtNoncurrent=1.0e9, OtherLongTermDebtNoncurrent=-0.2e9,
                   ConvertibleLongTermNotesPayable=0.5e9, DebtInstrumentCarryingAmount=1.3e9)
    assert _ltd(_year(facts)) == (1.0e9, "LongTermDebtNoncurrent")


def test_another_filings_total_proves_nothing():
    facts = _add(_facts(**_CRM), _LATER, DebtInstrumentCarryingAmount=1.33193e9)
    assert _ltd(_year(facts)) == (1.04693e9, "ConvertibleLongTermNotesPayable")


def test_the_filings_vintage_quarter_and_as_of_record_read_the_sum():
    facts = _facts(**_CRM, DebtInstrumentCarryingAmount=1.33193e9)
    views = XBRLParser().extract_annual_vintages(facts)["2014"]
    assert _ltd(views["2014-03-05"])[0] == pytest.approx(1.30193e9)
    rows = [row for row in build_snapshots(XBRLParser(), facts, ticker="X", years_back=None).rows
            if row["fiscal_year"] == 2014]
    assert [(row["known_from"], round(row.get("long_term_debt"))) for row in rows] == [("2014-03-05", 1301930000)]
    quarterly = _facts(end="2014-04-30", filing=_Q10, **_CRM, DebtInstrumentCarryingAmount=1.33193e9)
    assert _ltd(XBRLParser().extract_quarterly_financials(quarterly)["2014-04-30"])[0] == pytest.approx(1.30193e9)


def test_a_long_term_debt_total_holds_no_short_term_borrowings():
    # EXC's FY2013 10-K: $17.325B of long-term debt, $1.750B of unsecured notes and $0.341B of borrowings come within
    # 0.05% of its LongTermDebt ($19.408B) by chance; the total holds the maturities ($1.424B), not the borrowings
    facts = _facts(LongTermDebtNoncurrent=17.325e9, UnsecuredLongTermDebt=1.750e9, ShortTermBorrowings=0.341e9,
                   LongTermDebtAndCapitalLeaseObligationsCurrent=1.424e9, LongTermDebt=19.408e9)
    assert _ltd(_year(facts)) == (17.325e9, "LongTermDebtNoncurrent")


def test_a_long_term_debt_total_holds_the_debt_current_that_is_its_maturities():
    year = _year(_facts(LongTermDebtNoncurrent=0.255e9, ConvertibleLongTermNotesPayable=1.04693e9,
                        DebtCurrent=0.030e9, LongTermDebt=1.33193e9))
    assert _ltd(year)[0] == pytest.approx(1.30193e9)


def test_a_total_of_all_debt_holds_the_short_term_borrowings():
    year = _year(_facts(LongTermDebtNoncurrent=0.255e9, ConvertibleLongTermNotesPayable=1.04693e9,
                        ShortTermBorrowings=0.030e9, DebtLongtermAndShorttermCombinedAmount=1.33193e9))
    assert _ltd(year)[0] == pytest.approx(1.30193e9)


def test_a_long_term_debt_total_holds_no_borrowings_beside_its_maturities_either():
    facts = _facts(LongTermDebtNoncurrent=1.0e9, UnsecuredLongTermDebt=0.4e9, ShortTermBorrowings=0.1e9,
                   LongTermDebtCurrent=0.2e9, LongTermDebt=1.7e9)
    assert _ltd(_year(facts)) == (1.0e9, "LongTermDebtNoncurrent")
