"""Independent check of the Magic Formula's inputs (BUG-436): earnings yield (EBIT / EV) and return on capital
(EBIT / (net working capital + net fixed assets)), recomputed from financials_annual and the market snapshots.

scores_oracle recomputes the Magic Formula *ranks* only from the stored earnings_yield and return_on_capital, so the
inputs themselves (BUG-374's derived EBIT, the net debt, the working capital) were checked by unit tests alone. This
oracle reads SQLite only and never imports `src`: every figure is re-derived from Greenblatt's definitions and the
decisions below, so agreeing with the code under test means something only because the check can't share its bugs.

Gates (each figure valued on both sides, or N/A on both); any that fails makes the exit code 1:
- The scored fiscal year: the latest one in financials_annual.
- EBIT, every stored fiscal year of metrics_annual: the figure within EBIT_TOL, and the basis column (derived or not,
  and whether the interest expense was tagged) against this oracle's own rule. A bank's EBIT is stored N/A in every
  year (the sector rule: a bank's interest is its cost of goods, its operating income no EBIT); an insurer's is its
  operating income as filed.
- The earnings yield and the return on capital of the scored year, each within RATIO_TOL (relative; the stored values
  are doubles of the same arithmetic, so any real difference is a different figure). Banks and insurers have neither.
- The delisted companies (BUG-437), recomputed from price_bars by this oracle's own rule (below): exactly the
  companies whose stored na_reasons["ranks"] sets them aside (BUG-441: the rank gate took that set from the stored
  reasons, so a rank pass that set every company aside ranked nobody and passed).
- The Magic Formula rank, exactly (any position inside a tie of the rank sums), from this oracle's own two ratios
  over the companies it values and doesn't count delisted, so a wrong input moves the ranks the gate sees.
- The ranked count: the stored Magic Formula ranks are at least MIN_RANKED_SHARE of the companies this oracle gives
  both ratios outside banks, insurers, utilities and REITs (a floor, so a gate agreeing on N/A everywhere fails).

Reported, not gated: the companies valued, N/A by reason, EBIT derived from pretax income, and the stored
na_reasons["magic_formula"] of each N/A (a company N/A on both sides without a stored reason is listed).

The definitions (readings of Greenblatt, "The Little Book That Beats the Market", where he leaves a choice; each is
the build's documented decision, BUG-191 / BUG-374, restated here, not read from the code):
- EBIT is the year's operating income; where the filer tags none (outside banks and insurers), its pretax income plus
  its interest expense, an untagged interest counting as 0. Banks and insurers keep operating income as filed, and
  have no earnings yield or return on capital at all (their interest and investment income are operating).
- EV is the latest market cap (from the latest snapshot that has a price) plus net debt. Net debt is the year's total
  debt (long-term debt, short-term debt and commercial paper, each when tagged) less cash and equivalents and
  short-term investments. A year with no debt tag above 0 and no interest paid has no debt (net debt is minus the
  cash); one with interest paid, or long-term debt issued in the year (BUG-375), and no debt tag above 0 has debt this
  data doesn't hold, so no earnings yield (debt repaid alone proves nothing). EV of
  0 or less gives none, and so does no market cap or no EBIT.
- Capital is net working capital without cash and short-term debt, plus net PP&E:
  (current assets - cash) - (current liabilities - short-term debt), and where that is below 0 it counts as 0 (a
  business its customers fund ties up only its PP&E); the return on capital needs current assets, current
  liabilities and PP&E tagged, and capital above 0. Short-term investments are not taken out of the working capital
  (cash and equivalents only).
- The rank: 1 is the highest earnings yield (return on capital), tied values share the best rank; the stored
  rank is the position when ordered by the sum of the two ranks (1 = lowest sum); any position inside an exact tie of
  the sum is accepted. Banks, insurers, utilities and REITs are left out, and so is a delisted company.
- Delisted (BUG-437's rule, as its decision and src/valuation/listing.py's docstring state it): a company whose
  latest price bar is more than DELISTED_DAYS (30) days before the market's day, the lower median of the companies'
  latest price-bar days; a company without bars is never delisted and counts for nothing in the median. The
  companies are those of the companies table (so not the ^GSPC benchmark).

Usage: python qa/oracle/magic_formula_oracle.py --db PATH
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from datetime import date
from typing import Any, Dict, List, Optional, Sequence, Tuple

Num = Optional[float]

#: Tolerances. The stored values are doubles of the same arithmetic, so these leave only a last-digit rounding. None
#: may be loosened to make a gate pass.
RATIO_TOL = 1e-6  # relative, on the earnings yield and the return on capital
EBIT_TOL = 1e-6  # relative, on EBIT
#: BUG-437's rule: a company whose latest price bar is more than this many days before the market's day is delisted.
DELISTED_DAYS = 30
#: The floor of the ranked count, as a share of the companies this oracle gives both ratios outside NO_MAGIC (BUG-441).
MIN_RANKED_SHARE = 0.5

FINANCIALS = ("bank", "insurance")
NO_MAGIC = FINANCIALS + ("utility", "reit")

#: financials_annual's columns this oracle reads.
FA = ("operating_income", "pretax_income", "interest_expense", "current_assets", "current_liabilities",
      "cash_and_equivalents", "short_term_investments", "ppe_net", "long_term_debt", "short_term_debt",
      "commercial_paper", "revenue", "debt_issued", "debt_repaid")
#: Interest at or below this share of revenue, with no debt issued or repaid and no long-term debt the year before,
#: proves no debt (BUG-431's R1). Long-term debt issued in the year with no debt tag above 0 proves a debt (BUG-375).
INTEREST_PROOF_SHARE = 0.002

#: Every gate run, for the summary line.
GATES: List[str] = []


def gate(name: str, ok: bool, detail: str, failures: List[str]) -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
    GATES.append(name)
    if not ok:
        failures.append(name)


def fmt(x: Any) -> str:
    """A figure for the report: N/A, an amount in millions, or six significant digits."""
    if x is None:
        return "N/A"
    if isinstance(x, (int, float)) and not isinstance(x, bool):
        if isinstance(x, float) and abs(x) >= 1e6:
            return f"{x / 1e6:,.3f}M"
        return f"{x:.6g}"
    return str(x)


def share(n: int, d: int) -> str:
    return f"{n}/{d}" if d else "0/0"


def same(mine: Num, stored: Num, tol: float) -> bool:
    """Both N/A, or both valued within *tol* (relative to the larger magnitude)."""
    if mine is None or stored is None:
        return mine is None and stored is None
    return abs(mine - stored) <= tol * max(abs(mine), abs(stored))


def present(x: Num) -> float:
    return 0.0 if x is None else float(x)


# ---------------------------------------------------------------------------------------------------------------
# This oracle's figures


def ebit_of(f: Dict[str, Num], sector: str) -> Tuple[Num, Optional[str]]:
    """(EBIT, how it was had): the operating income (None), else outside banks and insurers pretax income plus
    interest expense ("interest"), or pretax income alone where no interest is tagged ("no interest"); else (None,
    None)."""
    if f["operating_income"] is not None:
        return float(f["operating_income"]), None  # type: ignore[arg-type]
    if f["pretax_income"] is None or sector in FINANCIALS:
        return None, None
    if f["interest_expense"] is None:
        return float(f["pretax_income"]), "no interest"  # type: ignore[arg-type]
    return float(f["pretax_income"]) + float(f["interest_expense"]), "interest"  # type: ignore[arg-type]


def debt_figures(f: Dict[str, Num], prior_long_term_debt: Num = None) -> Tuple[Optional[float], str]:
    """(net debt, "") for a year whose debt is known, (None, why) for one whose debt is unknown (interest paid and no
    debt tag above 0). Total debt is the tagged long-term debt, short-term debt and commercial paper; the cash
    taken out is cash and equivalents plus short-term investments. Interest of at most INTEREST_PROOF_SHARE of
    revenue, with no debt issued or repaid and no long-term debt the year before, proves no debt; long-term debt issued
    in the year, with no interest, proves one (BUG-375)."""
    tags = [f["long_term_debt"], f["short_term_debt"], f["commercial_paper"]]
    cash = present(f["cash_and_equivalents"]) + present(f["short_term_investments"])
    if not any(v is not None and v > 0 for v in tags):
        interest, revenue = present(f["interest_expense"]), f.get("revenue")
        small = (revenue is not None and revenue > 0 and interest <= INTEREST_PROOF_SHARE * revenue
                 and present(f.get("debt_issued")) <= 0 and present(f.get("debt_repaid")) <= 0
                 and present(prior_long_term_debt) <= 0)
        if interest > 0 and not small:
            return None, "debt unknown: interest paid on debt no tag holds"
        if present(f.get("debt_issued")) > 0:
            return None, "debt unknown: long-term debt issued that no tag holds"
        return -cash, ""
    return sum(present(v) for v in tags) - cash, ""


def magic_inputs(f: Dict[str, Num], sector: str, market_cap: Num, prior_long_term_debt: Num = None) -> Dict[str, Any]:
    """This oracle's EBIT, earnings yield and return on capital for one year, with why each that is N/A is."""
    out: Dict[str, Any] = {"ebit": None, "basis": None, "ev": None, "capital": None, "ey": None, "roc": None,
                           "why": []}
    if sector in FINANCIALS:
        out["why"].append("bank or insurer")
        return out
    ebit, basis = ebit_of(f, sector)
    out["ebit"], out["basis"] = ebit, basis
    if ebit is None:
        out["why"].append("no EBIT")
        return out
    if not market_cap:
        out["why"].append("no market cap")
        return out
    net_debt, unknown = debt_figures(f, prior_long_term_debt)
    if net_debt is None:
        out["why"].append(unknown)
    else:
        out["ev"] = market_cap + net_debt
        if out["ev"] > 0:
            out["ey"] = ebit / out["ev"]
        else:
            out["why"].append("enterprise value of 0 or less")
    ca, cl, ppe = f["current_assets"], f["current_liabilities"], f["ppe_net"]
    if ca is None or cl is None or ppe is None:
        out["why"].append("no current assets, current liabilities or PP&E")
    else:
        nwc = (ca - present(f["cash_and_equivalents"])) - (cl - present(f["short_term_debt"]))
        out["capital"] = max(nwc, 0.0) + ppe
        if out["capital"] > 0:
            out["roc"] = ebit / out["capital"]
        else:
            out["why"].append("no capital employed")
    return out


def rank_ranges(values: Dict[str, Tuple[float, float]]) -> Tuple[Dict[str, Tuple[int, int, int, int, int]], int, int]:
    """Each company's (lowest position, highest position, rank sum, EY rank, ROC rank) from (EY, ROC) pairs, and the
    number of exact ties in each ratio."""
    ey = {t: 1 + sum(1 for u in values.values() if u[0] > v[0]) for t, v in values.items()}
    roc = {t: 1 + sum(1 for u in values.values() if u[1] > v[1]) for t, v in values.items()}
    total = {t: ey[t] + roc[t] for t in values}
    out = {t: (1 + sum(1 for s in total.values() if s < total[t]), sum(1 for s in total.values() if s <= total[t]),
               total[t], ey[t], roc[t]) for t in values}
    return (out, len(values) - len({v[0] for v in values.values()}),
            len(values) - len({v[1] for v in values.values()}))


def delisted_of(latest: Dict[str, str]) -> Tuple[Dict[str, str], Optional[str]]:
    """From each company's latest price-bar day (YYYY-MM-DD): the delisted ones, each with its day, and the market's
    day (the lower median of the days; None without any)."""
    if not latest:
        return {}, None
    days = sorted(latest.values())
    market = days[(len(days) - 1) // 2]
    cutoff = date.fromisoformat(market)
    return {t: day for t, day in sorted(latest.items())
            if (cutoff - date.fromisoformat(day)).days > DELISTED_DAYS}, market


# ---------------------------------------------------------------------------------------------------------------
# Loading


def rows(db: sqlite3.Connection, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
    cur = db.execute(sql, tuple(params))
    names = [c[0] for c in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


class Data:
    """The raw tables this oracle reads, and the code's stored outputs."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self.sector: Dict[str, str] = {t: s or "general" for t, s in db.execute(
            "SELECT ticker, sector_class FROM companies")}
        self.fa: Dict[str, Dict[int, Dict[str, Num]]] = {}
        for r in db.execute(f"SELECT ticker, fiscal_year, {', '.join(FA)} FROM financials_annual "
                            "WHERE fiscal_year IS NOT NULL"):
            self.fa.setdefault(r[0], {})[int(r[1])] = dict(zip(FA, r[2:]))
        self.ebit: Dict[Tuple[str, int], Tuple[Num, Optional[str]]] = {}
        for t, fy, ebit, basis in db.execute("SELECT ticker, fiscal_year, ebit, ebit_basis FROM metrics_annual "
                                             "WHERE fiscal_year IS NOT NULL"):
            self.ebit[(t, int(fy))] = (ebit, basis)
        # The market cap the scores are valued at: the latest snapshot with a price (a run whose quote failed stores
        # one without a price or a market cap).
        self.cap: Dict[str, Num] = {r["ticker"]: r["market_cap"] for r in rows(
            db, "SELECT m.ticker, m.market_cap FROM market_snapshots m JOIN (SELECT ticker, MAX(collected_at) c "
            "FROM market_snapshots WHERE current_price IS NOT NULL GROUP BY ticker) x "
            "ON x.ticker = m.ticker AND x.c = m.collected_at")}
        self.qs: Dict[str, Dict[str, Any]] = {r["ticker"]: r for r in rows(
            db, "SELECT ticker, fiscal_year, earnings_yield, return_on_capital, magic_formula_rank, na_reasons "
            "FROM quality_scores")}
        self.tickers = sorted(self.qs)
        latest: Dict[str, str] = {}
        for t, day in db.execute("SELECT ticker, MAX(substr(date, 1, 10)) FROM price_bars GROUP BY ticker"):
            if day and t in self.sector:  # the companies' bars, not the benchmark's
                latest[t] = day
        self.delisted, self.market_day = delisted_of(latest)

    def na_reasons(self, t: str) -> Dict[str, Any]:
        raw = (self.qs.get(t) or {}).get("na_reasons")
        return json.loads(raw) if raw else {}

    def latest(self, t: str) -> Optional[int]:
        return max(self.fa[t]) if self.fa.get(t) else None


# ---------------------------------------------------------------------------------------------------------------
# The gates


def check_fiscal_year(d: Data, failures: List[str]) -> None:
    print("== the scored fiscal year")
    off = [t for t in d.tickers if d.qs[t]["fiscal_year"] != d.latest(t)]
    gate("scored fiscal year is the latest in financials_annual", not off,
         f"agree {share(len(d.tickers) - len(off), len(d.tickers))}", failures)
    for t in off:
        print(f"    {t}: stored FY{d.qs[t]['fiscal_year']} oracle FY{d.latest(t)}")


def check_ebit(d: Data, failures: List[str]) -> None:
    print("== metrics_annual's EBIT and its basis, every stored fiscal year")
    checked = agreed = 0
    lines: List[str] = []
    for (t, fy), (ebit, basis) in sorted(d.ebit.items()):
        f = (d.fa.get(t) or {}).get(fy)
        if f is None:
            continue
        sector = d.sector.get(t, "general")
        mine, how = (None, None) if sector == "bank" else ebit_of(f, sector)
        checked += 1
        ok = same(mine, ebit, EBIT_TOL)
        if ok and mine is not None:
            # None as filed; else the basis names whether the interest was tagged ("no interest ... counted as 0").
            ok = (basis is None) if how is None else (basis is not None and ("no interest" in basis) == (how == "no interest"))
        elif ok:
            ok = basis is None
        if ok:
            agreed += 1
        else:
            lines.append(f"    {t} FY{fy}: stored EBIT {fmt(ebit)} ({basis}); oracle {fmt(mine)} ({how}); "
                         f"operating_income {fmt(f['operating_income'])}, pretax_income {fmt(f['pretax_income'])}, "
                         f"interest_expense {fmt(f['interest_expense'])}")
    gate("EBIT and its basis", checked > 0 and agreed == checked, f"agree {share(agreed, checked)}", failures)
    for line in lines:
        print(line)


def valued(d: Data) -> Dict[str, Dict[str, Any]]:
    """This oracle's inputs for each company's latest year."""
    out: Dict[str, Dict[str, Any]] = {}
    for t in d.tickers:
        fy = d.latest(t)
        if fy is not None:
            out[t] = magic_inputs(d.fa[t][fy], d.sector.get(t, "general"), d.cap.get(t),
                                  (d.fa[t].get(fy - 1) or {}).get("long_term_debt"))
            out[t]["fy"] = fy
    return out


def check_ratios(d: Data, mine: Dict[str, Dict[str, Any]], failures: List[str]) -> None:
    print("== earnings yield (EBIT / EV) and return on capital (EBIT / (net working capital + net PP&E))")
    for key, column, name in (("ey", "earnings_yield", "earnings yield"), ("roc", "return_on_capital",
                                                                          "return on capital")):
        checked = agreed = both_na = 0
        lines: List[str] = []
        for t in d.tickers:
            if t not in mine:
                continue
            m, s = mine[t][key], d.qs[t][column]
            checked += 1
            if same(m, s, RATIO_TOL):
                agreed += 1
                both_na += m is None
                continue
            f = d.fa[t][mine[t]["fy"]]
            lines.append(f"    {t} ({d.sector.get(t)}) FY{mine[t]['fy']} {name}: stored {fmt(s)} oracle {fmt(m)}; "
                         f"EBIT {fmt(mine[t]['ebit'])} ({mine[t]['basis']}), EV {fmt(mine[t]['ev'])}, capital "
                         f"{fmt(mine[t]['capital'])}, market cap {fmt(d.cap.get(t))}; oracle N/A why "
                         f"{'; '.join(mine[t]['why']) or '-'}; stored na_reason "
                         f"{d.na_reasons(t).get('magic_formula')!r}; "
                         + ", ".join(f"{k} {fmt(f[k])}" for k in FA))
        gate(f"{name} within {RATIO_TOL:g}", checked > 0 and agreed == checked,
             f"agree {share(agreed, checked)} ({both_na} N/A on both)", failures)
        for line in lines:
            print(line)


def check_delisted(d: Data, failures: List[str]) -> None:
    print(f"== the delisted companies: latest price bar more than {DELISTED_DAYS} days before the market's day "
          f"({d.market_day or 'none'}, the lower median of the companies' latest bar days)")
    mine = {t for t in d.tickers if t in d.delisted}
    stored = {t for t in d.tickers if "ranks" in d.na_reasons(t)}
    gate("delisted companies (stored na_reasons['ranks'])", mine == stored,
         f"oracle {len(mine)}, stored {len(stored)}"
         + (", the same" if mine == stored else f"; only oracle: {', '.join(sorted(mine - stored)) or '-'}, only "
            f"stored: {', '.join(sorted(stored - mine)) or '-'}"), failures)
    for t in sorted(mine | stored):
        print(f"    {t}: latest bar {d.delisted.get(t, 'within the window')}; stored "
              f"{d.na_reasons(t).get('ranks')!r}")


def check_rank(d: Data, mine: Dict[str, Dict[str, Any]], failures: List[str]) -> None:
    print("== the Magic Formula rank, from this oracle's own earnings yield and return on capital")
    candidates = {t: (m["ey"], m["roc"]) for t, m in mine.items()
                  if d.sector.get(t, "general") not in NO_MAGIC and m["ey"] is not None and m["roc"] is not None}
    eligible = {t: v for t, v in candidates.items() if t not in d.delisted}
    ranges, ey_ties, roc_ties = rank_ranges(eligible)  # type: ignore[arg-type]
    checked = agreed = 0
    lines: List[str] = []
    for t in d.tickers:
        stored = d.qs[t]["magic_formula_rank"]
        want = ranges.get(t)
        checked += 1
        if (want is None and stored is None) or (want is not None and stored is not None
                                                 and want[0] <= stored <= want[1]):
            agreed += 1
            continue
        lines.append(f"    {t} ({d.sector.get(t)}) magic_formula_rank: stored {fmt(stored)} oracle "
                     f"{'N/A' if want is None else f'{want[0]}..{want[1]}'}"
                     + (f" (sum {want[2]} = EY rank {want[3]} + ROC rank {want[4]})" if want else "")
                     + f"; stored EY {fmt(d.qs[t]['earnings_yield'])}, ROC {fmt(d.qs[t]['return_on_capital'])}; "
                     f"oracle EY {fmt(mine.get(t, {}).get('ey'))}, ROC {fmt(mine.get(t, {}).get('roc'))}")
    gate("Magic Formula rank", checked > 0 and agreed == checked,
         f"agree {share(agreed, checked)}; {len(eligible)} ranked, exact ties in EY {ey_ties}, in ROC {roc_ties}",
         failures)
    for line in lines:
        print(line)
    ranked = sum(1 for t in d.tickers if d.qs[t]["magic_formula_rank"] is not None)
    gate(f"ranked count at least {MIN_RANKED_SHARE:.0%} of the companies with both ratios",
         ranked > 0 and ranked >= MIN_RANKED_SHARE * len(candidates),
         f"{ranked} stored ranks, {len(candidates)} companies with both ratios ({len(candidates) - len(eligible)} "
         "of them delisted)", failures)


def report(d: Data, mine: Dict[str, Dict[str, Any]]) -> None:
    print("== reported, not gated")
    both = [t for t, m in mine.items() if m["ey"] is not None and m["roc"] is not None]
    print(f"    companies with an earnings yield and a return on capital: {len(both)} of {len(mine)}")
    reasons = Counter(why for m in mine.values() if m["ey"] is None or m["roc"] is None for why in m["why"])
    for why, n in sorted(reasons.items()):
        print(f"    N/A: {why}: {n}")
    derived = Counter(m["basis"] for m in mine.values() if m["basis"])
    print(f"    latest-year EBIT derived from pretax income: with interest {derived['interest']}, interest untagged "
          f"{derived['no interest']}")
    silent = [t for t, m in mine.items() if (m["ey"] is None or m["roc"] is None)
              and d.sector.get(t, "general") not in FINANCIALS and not d.na_reasons(t).get("magic_formula")]
    print(f"    N/A without a stored na_reasons['magic_formula']: {', '.join(silent) or 'none'}")


def read_only_uri(path: Any) -> str:
    """A ``mode=ro`` SQLite URI for *path*, as ``src.exporters.sqlite_store.read_only_uri`` builds it (this oracle must
    not import ``src``): '%', '#' and '?' escaped, and a path starting '//' given an empty URI authority."""
    text = str(path)
    for char, escape in (("%", "%25"), ("#", "%23"), ("?", "%3f")):
        text = text.replace(char, escape)
    if text.startswith("//"):
        text = "//" + text
    return f"file:{text}?mode=ro"


def run(db: sqlite3.Connection) -> List[str]:
    """Every gate over *db*; the names of the failed ones."""
    failures: List[str] = []
    GATES.clear()
    d = Data(db)
    print(f"{len(d.tickers)} companies with a quality_scores row")
    mine = valued(d)
    check_fiscal_year(d, failures)
    check_ebit(d, failures)
    check_ratios(d, mine, failures)
    check_delisted(d, failures)
    check_rank(d, mine, failures)
    report(d, mine)
    return failures


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--db", required=True)
    args = p.parse_args(argv)
    db = sqlite3.connect(read_only_uri(args.db), uri=True)
    print(f"database {args.db}")
    failures = run(db)
    print(f"gates: {len(GATES) - len(failures)} of {len(GATES)} pass; "
          + ("FAILED: " + "; ".join(failures) if failures else "all gates pass"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
