"""The docs state the derived debt tag and the stated paper's provenance (code review 48: BUG-446)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _text(name):
    """A doc's text with its line breaks and indentation folded to single spaces."""
    return " ".join((ROOT / name).read_text(encoding="utf-8").split())



def test_the_readme_names_the_combined_debt_tag_and_the_stated_papers_provenance():
    readme = _text("README.md")
    assert "`derived:debt_combined`" in readme and "counts it derived" in readme
    assert "names that earlier 10-K in its `source_filings`" in readme and "`carried_from`" in readme



def test_the_readme_and_the_parser_say_what_crms_fy2014_record_reads():
    # BUG-449: the FY2014 10-K's vintage reads $0.57B, the annual record the FY2015 10-K's column, $0.54B, whose
    # term loan is LoansPayableToBankCurrent, which isn't read
    readme = _text("README.md")
    assert "Salesforce's FY2014 10-K: $0.57B, not $0.03B; the annual record reads $0.54B for FY2014" in readme
    assert "LoansPayableToBankCurrent, a concept not read" in readme
    parser = _text("src/parsers/xbrl_parser.py")
    assert "$0.572B in that 10-K's vintage. The annual record reads $0.542B for FY2014" in parser


def test_the_readme_names_a_placed_lines_tag():
    readme = _text("README.md")
    assert "names the concept the filing tagged" in readme and "`derived:current_debt_summed`" in readme
