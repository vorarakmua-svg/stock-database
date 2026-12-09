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
