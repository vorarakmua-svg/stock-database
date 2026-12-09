"""The docs state the debt rules as the code reads them (code review 48: BUG-445)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _text(name):
    """A doc's text with its line breaks and indentation folded to single spaces."""
    return " ".join((ROOT / name).read_text(encoding="utf-8").split())


def test_the_docs_do_not_say_interest_paid_means_not_debt_free():
    # BUG-431's R1: a trace of interest (at most 0.2% of revenue, nothing issued or repaid, no long-term debt the year
    # before) doesn't prove a debt, so "no interest paid" is no longer the rule anywhere.
    stale = [("README.md", "no debt tagged and no interest paid"),
             ("README.md", "A 10-K with interest but no debt tagged"),
             ("USAGE_GUIDE.md", "paying no interest)"),
             ("docs/superpowers/specs/2026-10-21-valuation-history-design.md", "no debt tagged, no interest paid")]
    assert [(name, s) for name, s in stale if s in _text(name)] == []
    readme = _text("README.md")
    assert "no interest that proves a debt (BUG-431's R1" in readme
    assert "19 history years read as debt-free" in readme
    assert "no interest that proves a debt" in _text("USAGE_GUIDE.md")
    assert "no interest that proves a debt" in _text("docs/superpowers/specs/2026-10-21-valuation-history-design.md")
