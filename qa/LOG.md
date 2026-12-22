# QA Loop Log

One entry per iteration, newest last (template in `qa/LOOP_PROMPT.md` §8).

## Iteration 1: 2026-10-20 00:20: bootstrap
Picked: bootstrap, because the `qa/` state files were missing (§4.1 → §5)
Did: Branched `qa/full-loop` from `origin/main` (21f6159; PR #27 already merged). Created MATRIX (109 checks, 14
areas), BUGS (3 seeded bugs + Q1), GOLDEN and LOG; gitignored `qa/evidence/`. Built SCRATCH, including a
backup-API copy of the real DB. Ran the baseline gates under coverage. Started the golden-basket live collection
(4 batches, `--workers 2`) in the background.
Evidence: `qa/evidence/iter01-baseline-pytest.log`, `iter01-baseline-coverage.txt`, `iter01-golden-batch{1..4}.log`
Result:
- realcopy `integrity_check` ok (127 companies, 135 MB). The schema declares no foreign keys (0 of 19 tables), so
  `foreign_key_check` is vacuous and STORE-07 needs an orphan-row check.
- Baseline: 852 passed, 1 warning (BUG-002), 78 s under coverage. Total coverage 91%; valuation 92–98%. Weakest:
  csv_exporter 16%, fred_handler 22%, sec_handler 38%, yahoo_handler 48%, models/stock_data 62%,
  collection_api 64%, stock_data_fetcher 65%. No slow tests (max 0.55 s).
- Golden batch 1 (AAPL MSFT NVDA WMT JNJ) exit 0 in 128 s, 0 errors. Batch 2 mostly done; batches 3–4 still
  running at commit time. Lead: XOM's sources lack `calculated_metrics` (noted in GOLDEN.md).
- Versions: Python 3.13.2, fastapi 0.139.0, starlette 1.3.1, uvicorn 0.34.0, pandas 2.2.3, numpy 2.5.0,
  yfinance 1.0, requests 2.32.3, pydantic 2.10.4, jinja2 3.1.6, httpx 0.28.1, pytest 8.3.4, ruff 0.8.6,
  mypy 2.1.0, coverage 7.13.0, Node v24.12.0. pip-audit is not installed (SEC-07: scratch venv).
Gates: ruff ✓ mypy ✓ pytest 852 passed | CI: pending first push
Commit: (this commit) chore(qa): bootstrap QA loop state
Next: (1) record the remaining golden results (batches 2–4 logs) in GOLDEN.md and triage the per-ticker warnings
into leads; (2) fix BUG-001, the highest-severity open bug (P2, docs-only, doesn't need the golden data).

## Iteration 2: 2026-10-20 00:55: fix
Picked: BUG-001, the highest-severity open bug (P2), plus iteration 1's carry-over (record golden results)
Did: Recorded all 19 golden results (4 batches, exit 0) and four leads (L1–L4 in BUGS.md). Wrote
`tests/test_docs_usage_guide.py`: it runs USAGE_GUIDE's 28 code blocks notebook-style against a trimmed real export
(`tests/fixtures/usage_guide/AAPL.json`, 77 KB, key presence identical to the full export) and a `summary.csv`
written by the current CSVExporter. A tracking `json.load` records missing-key lookups, and blocks needing
streamlit/plotly/openpyxl are skipped when absent (openpyxl isn't in CI). Fixed 12 lookups and the stale section
list in USAGE_GUIDE, plus README's sample `years_of_dividends`.
Evidence: `qa/evidence/iter02-bug001-red.txt` (12 missing keys; KeyError in Dividend History and Graham Number),
`iter02-bug001-green.txt` (2 passed), `iter02-bug001-real-output.txt` (real AAPL: revenue $416.16B, NI $112.01B).
Mutation: planting `"Revenue"` in the fixture fails the guard; restored byte-identical.
Result: BUG-001 VERIFIED; DOCS-02 PASS. **New BUG-004 (P1):** summary.csv holds only the last run's tickers (your
real data: 2 of 127) and its columns vary by run, so MATCH-05 FAIL. Lead L4: `years_of_data` spans dividend gaps.
Prompt: §4.4 now says background subagents can't be awaited inside an iteration (this iteration worked inline).
Gates: ruff ✓ mypy ✓ pytest 854 passed (1 known warning) | CI: PR #28 bootstrap run pending at start
Commit: (this commit) docs: USAGE_GUIDE examples use the export's real field names
Next: BUG-004 (P1), the highest-severity open bug.

## Iteration 3: 2026-10-20 01:25: fix
Picked: BUG-004 (P1), the highest-severity open bug (CI pending, not red)
Did: Root cause: both CSV writers overwrote their file with the current run's tickers only (`financial_history.csv`
too). `to_summary()` emitted a section's keys only when that section was non-empty, so columns followed the run.
Tests first (`tests/test_csv_exporter.py`, 5 tests): all failed for the predicted reasons. Fix: `to_summary()`
always emits every key; `export()` and `export_financial_history()` merge with the existing file using the JSON merge
rule (the newest ticker / ticker-year wins, everything else kept), sorted; an unreadable old file falls back with a
warning.
Evidence: `qa/evidence/iter03-bug004-{red,green}.txt`. Live CLI: `stock-data KO` then `stock-data JPM` into one
scratch dir gives summary.csv = JPM + KO with all 7 calc_* columns, and financial_history.csv = both (39 rows).
Result: BUG-004 VERIFIED. MATCH-05 back to TODO (full JSON/SQLite/CSV value check still to do). New lead L5: web
UPDATE DATA jobs write SQLite only. NEEDS-USER: your real summary.csv still has 2 of 127 tickers; rebuilding it
writes real data.
Gates: ruff ✓ mypy ✓ pytest 859 passed (1 known warning) | CI: pending
Commit: (this commit) fix(exporters): CSV summaries keep every collected ticker
Next: no P0–P2 bugs open, so a discovery unit in the riskiest area: VAL-01..05 (build `qa/oracle/valuation_oracle.py`
and check the five models on the golden basket).

## Iteration 4: 2026-10-20 02:10: discovery
Picked: VAL-01..05 (riskiest area; no P0–P2 open). Prompt tuned first: §4.2 now ranks open P3 bugs *after*
discovery, so cosmetic fixes can't delay finding serious bugs. CI was green: `gh pr checks` "pending 0" just meant
a run in progress.
Did: Built `qa/oracle/valuation_oracle.py` from the spec (SQLite only, never imports `src`). Level 1 re-runs each
model's formula from its stored assumptions; Level 2 re-derives the inputs from raw tables (≤10-FY windows, median
3-yr FCF, CAPM discount, TTM dividends, reported diluted EPS on today's basis via declared splits, FY-end prices).
Three oracle bugs fixed along the way: EPS is now reported diluted EPS (handles preferred dividends); the share basis
is judged from implied shares when weighted shares are missing (GOOGL); rows with undefined spec inputs are listed,
not skipped.
Evidence: `qa/evidence/iter04-val-{golden,realcopy}.txt`
Result: Level 1: **0 of 579 applicable rows differ** (golden 60, real 519). Projection, fade, Gordon terminal value,
scenario spreads (not re-clamped, as the spec words it), Graham, Lynch and the multiples band all match. Level 2
(real data): 67 of 486 rows differ by more than 0.5%, and 33 more were valued despite undefined spec inputs. New
bugs: **BUG-005 (P0)** DDM CAGR window 22–63 yrs (40/106 rows, up to 24%); **BUG-008 (P1)** analyst-only fallback
(31 rows, quarterly growth up to 1,368%); **BUG-006 (P2)** split factor taken from share jumps; **BUG-007 (P2)**
Graham bear ignores loss years (needs a decision). Q2 (NEEDS-USER): "analyst growth" is a quarterly YoY figure.
Leads L6–L9. VAL-01..04 FAIL; VAL-05 Level 1 ✓, still TODO pending L6.
Gates: no `src` change; oracle passes ruff | CI: green on 451b529 and e51c4f8; 42f8a01 in progress
Commit: (this commit) chore(qa): valuation oracle and VAL-01..05 findings
Next: BUG-005 (P0), the highest-severity open bug.

## Iteration 5: 2026-10-20 02:45: fix
Picked: BUG-005 (P0), the only open P0 (CI: 42f8a01 ✓; 0ee32b9 running, QA docs only)
Did: Root cause in `value_ddm`: its CAGR history was every complete calendar year of dividends; only FY records
were truncated to 10 (`inputs.py`). Test first: `test_value_ddm_cagr_uses_only_the_last_10_years` (12%/yr until
2013, then 3%/yr) failed with `cagr_years` 31 ≠ 9. Fix: `DIVIDEND_CAGR_YEARS = 10`, a calendar window
`anchor.year - 10 <= year < anchor.year`. The oracle's DDM window was also wrong (last 10 *payment years* reached
back to TMUS's 2013 special distribution), so it now uses the spec's calendar window and span.
Evidence: `qa/evidence/iter05-bug005-{red,green,impact}.txt`, `iter05-oracle-{golden,real}.txt`. Backfilled
fresh copies with the fixed code: oracle DDM mismatches 41 → 0 (real), 7 → 0 (golden); Level 1 still 0/579.
Impact on the real data: 41/106 DDM values move (C +38%, JPM +24%, DHR −35%, WFC −29%); the 5-model median moves
for 10/127 companies; no verdict flips.
Result: BUG-005 VERIFIED. New **BUG-009 (P2)**: the DDM initiation year (and special payments) count as full years
(TMUS 137% CAGR, masked by analyst growth). VAL-02 → FAIL→BUG-009.
Gates: ruff ✓ mypy ✓ pytest 860 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(valuation): DDM dividend growth uses at most 10 years
Next: BUG-008 (P1), the highest-severity open bug.

## Iteration 6: 2026-10-20 03:20: fix
Picked: BUG-008 (P1), the highest-severity open bug (CI: 0ee32b9 ✓; 563cf05 running)
Did: Root cause: `derive_growth`'s `analyst_only` branch. A 10-FY window starting on a loss (DELL FY2017–2019 via
`FYRecord.eps()`'s net income ÷ shares fallback; negative early FCF) made the CAGR undefined, and yfinance's
one-quarter YoY figure (up to 1,368%) stood in for it, clamped to 15% or 0%. That branch was deliberate (an existing
test asserted it), so this reverses an earlier design choice: it contradicts the spec's min(hist, analyst) and the
module's "not overpaying" principle. Tests first: 3 new tests failed with 0.15 / applicable. Fix: undefined CAGR →
`growth_source: none` (flat 0% for DCF/DDM/owner earnings; Lynch N/A on its existing path). The old assertion was
replaced by a dedicated test. Oracle: an undefined CAGR now means flat 0% (Lynch N/A), mirroring the documented rule.
Evidence: `qa/evidence/iter06-bug008-{red,green,impact}.txt`, `iter06-oracle-{golden,real}.txt`. Backfilled copies:
no row uses analyst-only growth; all 16 DCF rows re-derive and match; Level 1 still 0 mismatches (503 real, 59 golden).
Impact: Lynch N/A for 16 companies; 11 DCF values −27% to −58% (CVX $293 → $124); 5 owner-earnings values −58%
(AVGO AMD HWM MU VRTX); the median moves for 19/127; no verdict flips.
Result: BUG-008 VERIFIED; VAL-01 PASS; VAL-04 → FAIL→BUG-006. Alternative noted in BUGS.md (CAGR from the first
profitable year) for the user.
Gates: ruff ✓ mypy ✓ pytest 863 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(valuation): analyst growth never stands in for a missing growth history
Next: no P0/P1 open → BUG-006 (P2, oldest open P2)

## Iteration 7: 2026-10-20 03:50: fix
Picked: BUG-006, the oldest open P2 (no P0/P1 open; CI: 563cf05 ✓; f7feea4 running)
Did: Root cause: `_normalize_splits` multiplied in the observed share-count seam ratio, which includes a year of
buybacks (AAPL 3.808 vs 4). It ignored `split_events` as "empty for most tickers", but 107/127 companies have rows,
and 17 of the 18 with a detected split have declared ratios. The seam isn't the split date (SEC restates ~3 years),
so detection stays; a declared ratio or run of ratios within ±25% of the jump now replaces it, else the jump is kept.
Tests first: the declared-ratio test failed with 3.8095; the fallback guard passed (today's behavior). A helper test
covers runs (NVDA 4×10), tolerance and the date filter; removing the tolerance fails it, restored byte-identical.
Evidence: `qa/evidence/iter07-bug006-{red,green,impact}.txt`, `iter07-oracle-{golden,real}.txt`
Result: BUG-006 VERIFIED. Golden Level 2: **0 mismatches** (was 2). Real: 26 → 18 (AAPL/NEE/WMT/RTX Lynch and
ANET/APH/AVGO/LRCX multiples resolved). Six values move 0.7–3.5% (AAPL Lynch 109.18 → 111.90); no applicability
changes. VAL-04/05 back to TODO pending L6 (GE, SCCO, SPGI, T, NOW, WDC). New lead L10: APP split detected with
none declared.
Gates: ruff ✓ mypy ✓ pytest 866 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(valuation): split adjustment uses declared split ratios
Next: BUG-007 (P2) needs a user decision on the bear case, so take BUG-009 (P2) next; BUG-007 is recorded as
NEEDS-USER.

## Iteration 8: 2026-10-20 04:25: fix
Picked: BUG-009 (P2). BUG-007 (P2) needs a user decision, so it's now NEEDS-USER instead of OPEN, so the
priority rule stops picking it (CI: f7feea4 ✓, 112aba5 ✓)
Did: Measured first: 8 DDM rows start their CAGR on a short year: initiations or restarts (TMUS GOOGL MU GEV DELL
HWM), a slipped ex-date (BMY 2016: 3 payments) and PGR's annual-only years. Rule: when the first window year has
fewer payments than the window's median count, growth starts at the next year. Rejected: comparing with the next
year. COST's 2017 special makes 5 payments, so that rule would drop COST's full 2016; a guard test covers it, and
the next-year mutant fails it. The first RED test (TMUS's 2 full years) was rewritten on a longer history so it
stays valid under BUG-010. RED (6 ≠ 5) on HEAD's models.py → GREEN; mutant red; restored byte-identical. The oracle
applies the rule independently (payment counts per year in SQL).
Evidence: `qa/evidence/iter08-bug009-{red,green,impact}.txt`, `iter08-oracle-{golden,real}.txt`,
`iter08-dividend-gaps.txt`
Result: BUG-009 VERIFIED for the partial first year. Oracle: golden L1/L2 0/59; real L1 0/503, L2 still 18 (no DDM
rows; the same Graham/Lynch/multiples set). Impact: MU growth 10% → 1.1% (DDM −29%), BMY 9.0% → 6.0% (−12%), GOOGL
and GEV → flat (−34%, −35%); the median moves only for MU; no verdict flips. Specials split out as Q3 (policy:
PGR's $13.60 variable dividend dominates its TTM). New: BUG-010 (P2, DDM CAGR from < 4 FYs, 5 rows), BUG-011 (P2,
DHR spin-off stored as a $24.56 dividend), BUG-012 (P1, CB missing two 2025 payments: TTM $1.99 vs ≈ $3.93).
Gates: ruff ✓ mypy ✓ pytest 868 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(valuation): DDM growth starts at the first full year of dividends
Next: BUG-012 (P1), the only open P1

## Iteration 9: 2026-10-20 05:10: fix
Picked: BUG-012 (P1), the only open P1 (CI: 112aba5 ✓, abed57a ✓). Review cadence: 6 fixes since the bootstrap
and no review yet, so an opus reviewer was dispatched in the background on e51c4f8..abed57a; its findings are
recorded when they arrive.
Did: Root cause: upstream. The collector stores Yahoo's full dividend series on every run (upsert), CB's 2026-08-04
JSON has the same gap, and a read-only live check today (2 requests) shows Yahoo still lacks the Sep and Dec 2025
payments in both the max and the 2-year series. Three sources confirm CB paid: SEC declared $3.82 for FY2025,
Yahoo's own cash-flow statement ($390M and $384M paid in Q3/Q4 2025) and its dividend rate ($4.08). The program's
defect: nothing compared the series with the SEC figure it already stores. Prototype over 300 FYs: amounts alone
can't separate CB (0.49) from PGR's December-declared, January-paid variable dividend (0.23–0.35), so the check needs
two signals: a gap in the payment schedule near the year, and payments < 80% of declared. Tests first: the wiring
test failed `[] == ['2025']`, and the unit tests failed at import. Real data then showed MU FY2021 (a first dividend
declared before the year ended and paid after it, following a gap since 1996): a test, RED, then the "gap begins
near the year" guard. Four mutants (shortfall alone, gap alone, no split skip, gap from any time) each fail their
guard test; restored byte-identical.
Evidence: `qa/evidence/iter09-bug012-{red,red-mu,green,mutants,realcopy,e2e}.txt`, `iter09-cb-yahoo-live.txt`,
`iter09-dividend-prototype.txt`
Result: BUG-012 VERIFIED for detection. On the real-data copy the check fires for CB FY2025 only (109 dividend
payers); re-assessing CB's real export offline: quality score 100 → 90 plus a collection warning. The README's
integrity table gains a fifth row. The DDM's handling is Q4 (NEEDS-USER); CB's DDM stays about half until then.
New: BUG-013 (P2, SEC annual dividends per share is one period's amount for V/CEG/BAC/DIS/PLD; VALID-05 FAIL).
Gates: ruff ✓ mypy ✓ pytest 874 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(validation): flag dividend payments missing from Yahoo against SEC filings
Next: record the reviewer's findings (if they arrived), then BUG-010 (P2, oldest open P2)

## Iteration 10: 2026-10-20 05:45: fix
Picked: BUG-010 (P2), the oldest open P2 (no P0/P1 open; CI: 9c22ef8 running). Code review 1 was still running.
Did: The spec's shared assumptions say the historical CAGR "requires ≥ 4 FYs"; DCF and Lynch enforce it, the DDM
didn't. Test first, as a boundary pair: 3 full years must measure nothing (RED: 0.05 == None); 4 still measure
(passed before and after). Fix: with fewer than 4 full years, `derive_growth` gets no history; `_cagr_span` returns
None for an empty history (the mutant without that guard raises IndexError). Mutants with a minimum of 3 and of 5
each fail a boundary case; restored byte-identical. Following the review's advice, the oracle took the spec's rule
in its own commit first: run on iteration 8's pre-fix valuations, it flagged exactly BKNG, CRM, DELL and TMUS.
Evidence: `qa/evidence/iter10-bug010-{red,green,mutants,impact}.txt`, `iter10-oracle-before-fix.txt`,
`iter10-oracle-{golden,real}.txt`
Result: BUG-010 VERIFIED. Oracle after the fix: golden 0/59 at both levels; real L1 0/503, L2 the same 18 (no DDM
rows). Impact under today's flat fallback (BUG-016 may revert it): BKNG −34%, CRM −16%, DELL −34%, TMUS −21%; no
median or verdict changes.
Gates: ruff ✓ mypy ✓ pytest 876 passed (1 known warning) | CI: pending for this push
Commit: chore(qa): the oracle rule, then (this commit) fix(valuation): DDM growth needs 4 full years of dividends

## Iteration 10 (continued): code review 1 recorded
Review: an opus reviewer covered e51c4f8..abed57a (6 fixes since the bootstrap; it was due after the fifth). No
critical issues in the range; it called 112aba5's declared-ratio snapping and the CSV's stable columns sound. Each
finding was re-checked before recording: the KLAC/BKNG values on the real-data copy, the BOM data loss in scratch,
the plan's fallback and the oracle's history in git, and O's 13-payment year.
Recorded: BUG-014 (P1, splits after the latest FY never applied: KLAC Graham/Lynch ×10, BKNG Lynch ×25), BUG-015
(P1, the CSV merge drops every row after an Excel UTF-8 save), BUG-016 (P1, iteration 6 changed the plan's growth
fallback without the user's decision: restore it, decision Q5), BUG-017 (P2, O's 13-payment last year inflates DDM
growth), BUG-018 (P2, a failed re-collection blanks a CSV row), Q5, leads L12–L15, L10 extended. VAL-01's PASS is
withdrawn until BUG-016 is resolved. Loop prompt §7: oracle rule changes go in their own commit, before the fix.
Review 2 is due after 5 fixes past abed57a (2 so far: 9c22ef8 and BUG-010's).
Next: BUG-014 (P1, the largest wrong numbers on screen), then BUG-015, then BUG-016

## Iteration 11: 2026-10-20 02:30: fix
Picked: BUG-014 (P1), the oldest open P1 (CI: d162b1f running at the start).
Environment: around 02:00 every file under `%LOCALAPPDATA%\Temp\stockdb-qa` was deleted (golden DB, real-DB copy,
every iteration copy; the folders stayed). It wasn't this session: a copy read fine minutes earlier, and nothing in
between touched it; most likely Windows' scheduled maintenance. The real data and the repo are untouched. SCRATCH
moved to `%LOCALAPPDATA%\stockdb-qa` (loop prompt §3); the real-DB copy was rebuilt (integrity ok, 127 companies),
and the golden basket was re-collected live: 4 batches, all exit 0 (87, 79, 106 and 79 s), 19 companies, errors only for the invalid ZZZZ, and SPY's three Yahoo 404s again counted as 0 warnings (lead L2).
Did: Root cause: `_normalize_splits` stops at the latest FY's basis, and filings restate per-share figures only
for splits before they're issued (KLAC's FY2025 10-K, filed 2025-08-08, predates its 2026-06-12 10:1 split). Oracle
first (c5f6e72, per §7): today's basis is today's share count from `market_snapshots`, and only ratios of at least
3:2 (or 1:2) are share splits. On the unfixed code it flagged exactly KLAC Graham and Lynch and BKNG Lynch, and
seven L6 mismatches disappeared (they were the oracle's own spin-off handling). Tests first: the KLAC case failed
with [1.0, 1.0, 1.0]; two guards (a split before the filing; HON's 0.9535 spin-off factor) passed before and after.
Fix: `_apply_later_splits` applies declared share splits dated after the latest row's `filed_date` to every year.
Three mutants (period end instead of filing date, any ratio counts, only the latest year moves) each fail their
test; restored byte-identical.
Evidence: `qa/evidence/iter11-bug014-{red,green,mutants,impact}.txt`, `iter11-oracle-before-fix-real.txt`,
`iter11-oracle-real.txt`, `iter11-oracle-golden.txt`, `iter11-golden-batch{1..4}.log`
Result: BUG-014 VERIFIED. Real copy: Level 1 0/503; Level 2 11 left (BUG-007's 8 Graham bears, NOW multiples, SCCO
Lynch, XOM Graham). Golden: Level 1 and Level 2 0/59 after a backfill with the fix. Impact: KLAC Graham $154.83 → $15.48 and Lynch $446.44 → $44.64, BKNG
Lynch $2,483.55 → $99.34; medians KLAC $70.00 → $44.64, BKNG $216.36 → $147.64; no verdict changes.
Gates: ruff ✓ mypy ✓ pytest 879 passed (1 known warning) | CI: pending for this push
Commit: chore(qa) oracle basis (c5f6e72), then (this commit) fix(valuation): per-share history follows splits after
the latest filing
Next: BUG-015 (P1, the CSV merge can drop every row), then BUG-016

## Iteration 12: 2026-10-20 02:20: fix
Picked: BUG-015 (P1), the only open P1 (CI: 694f135 running at the start).
Did: Root cause per code review 1 and the iteration-10 repro: `_read_existing` read plain UTF-8 (an Excel BOM hid
the `ticker` column, so every row was dropped), an unreadable file was overwritten with this run's rows, and both
exports rewrote their file in place. Design: move an unreadable file aside instead of refusing, because a `None`
return trips lead L13's KeyError and skips the SQLite export. Tests first: 4 RED for the right reasons (BOM summary:
['CCC'] only; BOM history: BBB only; cp1252: no backup kept; a mid-write OSError: header-only file). Fix: `utf-8-sig`
reads; an unparsable file moved aside as `<name>.unreadable-<timestamp>.csv`; writes through a `.tmp` file and
`os.replace`, shared by both exports. Mutants (plain utf-8 read, no move-aside, write straight to the target, temp
file kept on failure) each fail their test; restored byte-identical. End to end through the fetcher's export path
on real golden StockData (offline): the UTF-8 and ANSI re-save cases behave as specified.
Tooling note: test code written through a Bash heredoc lost a level of backslash escapes (a cp1252 literal and two
BOM byte literals), so code with escapes now goes through script files.
Evidence: `qa/evidence/iter12-bug015-{red,green,mutants,e2e}.txt`
Result: BUG-015 VERIFIED. MATCH-05 → FAIL→BUG-018 (a failed re-collection still blanks a row).
Gates: ruff ✓ mypy ✓ pytest 883 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(exporters): the CSV merge never loses earlier rows
Next: BUG-016 (P1, restore the plan's growth fallback until the user decides Q5)

## Iteration 13: 2026-10-20 02:35: fix
Picked: BUG-016 (P1), the only open P1 (CI: 694f135 ✓; d946d18 running).
Did: Restored the plan's growth fallback that iteration 6 replaced without the user's decision. Oracle first
(630b52f): its `growth()` goes back to "not derivable" for an unmeasurable CAGR, which is BUG-016's recorded fix. A
first attempt instead taught the oracle the plan's analyst-only rule; the auto-mode permission classifier then
denied a second edit to the oracle's Lynch branch ("Modify Shared Resources"). Re-reading BUG-016, the
"not derivable" reading was the right call anyway (the spec is silent, so the oracle shouldn't encode either
rule), and only the `growth()` line was needed. Tests first: the plan's `analyst_only` assertion, restored, failed
('none' == 'analyst_only'); `derive_growth` restored byte-for-byte; the two flat-rule model tests removed (their
expectation is the unapproved rule).
Evidence: `qa/evidence/iter13-bug016-{red,impact}.txt`, `iter13-oracle-before-fix-real.txt`,
`iter13-oracle-{golden,real}.txt`
Result: BUG-016 VERIFIED; BUG-008 REVERTED (decision: Q5). Real copy: Level 1 0/519; Level 2 12 (the 11 known plus
DELL Lynch, lead L7); not derivable 40 (16 DCF, 7 DDM, 15 Lynch rows on the plan's rule, plus KKR). Golden: Level 1
and Level 2 0 mismatches; not derivable: TSLA DCF and Lynch, GOOGL DDM. Impact: iteration 6 undone (11 DCF values
up, e.g. CVX $124 → $293; 5 owner-earnings values +141%; Lynch applicable again for 16), and the 6 DDM rows that
BUG-009/BUG-010 left without a CAGR take the analyst figure capped at 10%; 19 medians move, no verdict changes.
VAL-01 → NEEDS-USER (Q5); VAL-04 → TODO.
Gates: ruff ✓ mypy ✓ pytest 880 passed (1 known warning; 3 flat-rule tests removed) | CI: pending for this push
Commit: chore(qa) oracle reading (630b52f), then (this commit) fix(valuation): restore the plan's growth fallback
pending a decision
Next: code review 2 is due (5 fixes past abed57a), dispatched in the background; then BUG-011 (P2, oldest open P2)

## Iteration 14: 2026-10-20 02:55: fix
Picked: BUG-011 (P2), the oldest open P2 (CI: e8c3aa1 running). Code review 2 was still running.
Did: Root cause: upstream; Yahoo's dividend series itself has DHR's `2016-07-05 24.56`, beside the same day's 1.319
split-history factor. A scan of both copies found 22 dividends dated on a split-history day: spin-off values many
times the nearby payments (DHR ×228, ETN ×24, ABT ×12) and ordinary dividends beside stock dividends (SCCO, SPG,
HON, TSM), so a date-only rule would have dropped SCCO's current dividends. Oracle first (bffce5f): it drops a
payment over 5× the median within 400 days on a day with a factor between 2:3 and 3:2, and now builds the TTM and
yearly totals in Python; against the unfixed code its only new finding was DHR's DDM. Tests first: the DHR case
failed (24.56 still among the dividends); guards for SCCO's dividend beside a stock dividend and for a COST-style
special passed before and after. Fix: `_drop_spin_off_dividends` in `load_inputs`. Mutants (large payments dropped
on any day; any payment dropped on a factor day) each fail a guard; restored byte-identical.
Evidence: `qa/evidence/iter14-bug011-{red,green,mutants,impact}.txt`, `iter14-oracle-before-fix-{golden,real}.txt`,
`iter14-oracle-{golden,real}.txt`
Result: BUG-011 VERIFIED for the valuation. Real copy: Level 1 0/519, Level 2 the known 12; golden 0/57. Impact:
DHR DDM $22.66 → $34.86 (growth 0% → 10%, the cap); nothing else changes. New: BUG-019 (P3, the web dividend panel
still shows the $24.56).
Gates: ruff ✓ mypy ✓ pytest 883 passed (1 known warning) | CI: pending for this push
Commit: chore(qa) oracle rule (bffce5f), then (this commit) fix(valuation): a spin-off recorded as a dividend stays
out of the DDM
Next: record code review 2's findings when it reports; then BUG-013 (P2, the oldest open P2)

## Iteration 15: 2026-10-20 03:15: fix
Picked: BUG-013 (P2), the oldest open P2 (CI: eb63f81 running). Code review 2 was still running.
Did: Root cause from cached companyfacts (golden cache for PLD; the user's `data/cache`, read-only, for V, CEG,
BAC and DIS). Two causes. Parser: `_is_full_year` passes point-in-time facts (meant for the balance sheet) and was
applied to every field, so BAC's per-declaration facts (last: 0.24) outranked its full-year 0.92 under the
fallback tag, and DIS's semiannual payments stood in for the year. Filers: V and CEG tag each quarter's rate with
a full-year context; PLD files a stray 0.01 "declared". Tests first: two annual-path tests failed (0.24 == 0.92; a
0.5 where there should be nothing); a vintage test, written after the fix to the second path, failed when its
guard was removed. Fix: `_matches_kind` (a duration field needs a fact with a start) in `_resolve_canonical` and
`extract_annual_vintages`. Impact measured by parsing all 129 cached filings before and after.
Evidence: `qa/evidence/iter15-bug013-{red,green,mutants,impact}.txt`
Result: BUG-013 VERIFIED for the parser defect: 60 values change, all corrections or honest gaps (15 dividend
years corrected, e.g. BAC FY2023 0.24 → 0.92, JNJ FY2020 1.01 → 3.98; 9 now empty; GS FY2008's 13 fields no
longer show the one-month transition loss, so net income is $2.322B; 21 point-in-time zero impairments empty).
New: BUG-020 (P3, the filers' own tagging). Stored data changes on the next collection; no valuation reads these
fields.
Gates: ruff ✓ mypy ✓ pytest 886 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(parsers): a duration field never takes a point-in-time fact
Next: record code review 2's findings when it reports; then BUG-017 (P2) or BUG-018 (P2), oldest first: BUG-017

## Iteration 16: 2026-10-20 03:35: fix
Picked: BUG-017 (P2), the oldest open P2 (CI: 0940188 running). Code review 2 was still running.
Did: Measured both endings on the real-data copy: only O (a 13-payment 2025) and PGR (three annual-only years at the
start) change. Oracle first (3dd48f1): every short leading year skipped, and a last year with extra payments counted
at the usual count; against the unfixed code it flagged exactly O's DDM. Tests first: the restart case failed (7
years, not 6) and the O case failed (3.92%, not 3%). Fix in `value_ddm`: a `while` over short leading years, and a
last year above the usual count scaled to it. A guard written after the fix (a short last year stays as it is) and
three mutants (one leading year only, no scaling, short years scaled too) each fail their test; restored
byte-identical.
Evidence: `qa/evidence/iter16-bug017-{red,green,mutants,impact}.txt`, `iter16-oracle-before-fix-{golden,real}.txt`,
`iter16-oracle-{golden,real}.txt`
Result: BUG-017 VERIFIED. Real copy: Level 1 0/519, Level 2 the known 12; golden 0/57. Impact: O DDM $66.19 → $63.57
(growth 4.58% → 3.66%); PGR's measured CAGR 27.98% → 9.68% with its growth still the analyst's 5%; no median moves.
VAL-02 → NEEDS-USER (only Q3, Q4 and Q5 remain).
Gates: ruff ✓ mypy ✓ pytest 889 passed (1 known warning) | CI: pending for this push
Commit: chore(qa) oracle rule (3dd48f1), then (this commit) fix(valuation): DDM growth compares full years at both
ends
Next: record code review 2's findings when it reports; then BUG-018 (P2, the last open P2)

## Iteration 17: 2026-10-20 04:00: fix
Picked: BUG-018 (P2), the last open P2 (CI: 83495c2 running). Code review 2 reported mid-iteration (recorded below).
Did: Reproduced on all three stores rather than the CSV alone: a good AAPL, then a failed re-collection, (a)
everything failed, (b) Yahoo failed but SEC worked. Every store lost data: the JSON its company info and market data,
and in (a) all 20 annual years (its merge starts from the new run); the CSV row was blanked; SQLite's `companies` row
got NULL name, CIK, sector and industry. The ledger's premise (the JSON merge keeps data) was wrong, so BUG-018 was
widened and upgraded to P1. Tests first, one per store, each RED for the right reason ('' == 'AAA Inc.'; None ==
'Test Co.'; (None, None, None)). Fix: data a run didn't get keeps its earlier value in each store (CSV empty fields,
JSON empty sections plus the quality report of kept financials, SQLite `companies` via COALESCE); the run's own
diagnostics stay the new run's. Four mutants each fail their test; restored byte-identical.
Evidence: `qa/evidence/iter17-bug018-{repro,red,green,mutants,e2e}.txt` (e2e notes a key error in the repro
script's JSON line, re-checked directly)
Result: BUG-018 VERIFIED; both failure shapes now keep everything in all three stores. MATCH-05 → TODO (its value
comparison is still untested). No valuation changes.
Gates: ruff ✓ mypy ✓ pytest 892 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(exporters): a failed re-collection never erases stored data

## Iteration 17 (continued): code review 2 recorded
Review: an opus reviewer covered abed57a..e8c3aa1 (5 fixes). No critical issues; it confirmed the oracle-first
ordering, the exact BUG-016 restoration, and the `filed_date` rule (36 of 36 historical share splits replay
correctly). Each finding was re-checked before recording (`qa/evidence/iter17-review2-checks.txt`,
`iter17-l13-check.txt`): the CSV no-`ticker` repro (both variants), CRM's DDM, the GOOGL/DELL/HON share counts, the
ABT/DELL/RTX ratios, `_assess`'s catch-all, and lead L13, reproduced as a crash.
Recorded: BUG-026 (P0, a locked summary.csv crashes the export before SQLite: L13 confirmed), BUG-021 (P1, the CSV
merge drops every row from a file without a `ticker` column), BUG-022 (P1, DCF/owner earnings use a single-class
share count for GOOGL and DELL, halved for HON: values about 2× high), BUG-023 (P2, spin-off/merger factors ≥ 3:2
pass as splits), BUG-024, BUG-025, BUG-027, BUG-028 (P3). BUG-010's impact note and Q5's context updated for the
restored fallback (CRM DDM +28%, not −16%). L13 promoted; L14 extended. VAL-01 → FAIL→BUG-022, GATHER-06 →
FAIL→BUG-026, STORE-06 → FAIL→BUG-021. Not acted on: the stale oracle Lynch comment (an edit to it was denied by
the permission classifier in iteration 13).
Review 3 is due after 5 fixes past e8c3aa1 (4 so far: eb63f81, 0940188, 83495c2 and BUG-018's).
Next: BUG-026 (P0)

## Iteration 18: 2026-10-20 04:20: fix
Picked: BUG-026 (P0), the only open P0 (CI: 83495c2 ✓; 0850065 running).
Did: Root cause (confirmed in iteration 17): `StockDataFetcher.export` set `results["csv"]` only when the summary
export succeeded, then appended the history file's path to it. Test first: with the summary export returning None,
`fetcher.export(..., formats=["csv", "sqlite"])` raised KeyError: 'csv'. Fix: `results.setdefault("csv", [])`. The
mutant (the old append) raises again; restored byte-identical. Real path: with `os.replace` refused for summary.csv
(as Windows does while Excel has it open), the export logs the CSV error and returns json, financial_history.csv and
sqlite, with the database written.
Evidence: `qa/evidence/iter18-bug026-{red,green,mutants,e2e}.txt`
Result: BUG-026 VERIFIED. GATHER-06 → TODO (the rest of its failure modes are untested).
Gates: ruff ✓ mypy ✓ pytest 893 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(fetchers): a failed summary CSV no longer stops the other exports
Review cadence: 5 fixes past e8c3aa1 (eb63f81, 0940188, 83495c2, 2aba934 and this one), so code review 3 is
dispatched in the background on e8c3aa1..HEAD.
Next: BUG-021 (P1, the oldest open P1), then BUG-022

## Iteration 19: 2026-10-20 04:35: fix
Picked: BUG-021 (P1), the oldest open P1 (CI: 0850065 ✓; 8dc494b running). Code review 3 was still running.
Did: Root cause (code review 2, reproduced): `_read_existing` parsed a `;`-separated Excel save, or a header renamed
`Ticker`, without error, but no row had a `ticker` key, so every row was filtered out and the file rewritten. Test
first, parametrized over both variants: no kept copy existed (RED). Fix: a file whose header lacks `ticker` takes
the move-aside path, checked after the file is closed (Windows can't rename an open file). The mutant without the
check fails both variants; restored byte-identical. Review 2's repro now keeps the earlier file aside in both cases,
with a warning that quotes the header.
Evidence: `qa/evidence/iter19-bug021-{red,green,mutants,e2e}.txt`
Result: BUG-021 VERIFIED. STORE-06 → FAIL→BUG-027 (P3, same-second kept copies).
Gates: ruff ✓ mypy ✓ pytest 895 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(exporters): a CSV without a ticker column is kept aside, not dropped
Next: record code review 3 when it reports; then BUG-022 (P1, single-class share counts in the DCF)

## Iteration 20: 2026-10-20 05:00: fix
Picked: BUG-022 (P1), the only open P1 (CI: 2d92381 running). Code review 3 was still running.
Did: Measured first, over 124 companies: snapshot / latest-FY-diluted ratios put DELL, GOOGL and HON at ≈ 0.48 and
everyone else at 0.857 or above; market cap ÷ price exceeds the snapshot count for multi-class companies and
partnership units too (META 15%, APP 10%, V 10%, PLTR 4%). Oracle first (a285446): total shares are market cap ÷
price when more than 2% above the snapshot, or the latest FY's diluted count on today's basis when still under
3/4 of it; against the unfixed code it flagged the DCF of APP, GOOGL, HON, META, MRVL and V and nothing else.
Tests first, four shapes (GOOGL, HON, and AAPL/COF guards): RED. Fix: `_total_shares` in `load_inputs` plus a
`shares_source` input that DCF and owner earnings record. Mutants (no market-cap check; no FY check; FY count
whenever larger) each fail; restored byte-identical.
Evidence: `qa/evidence/iter20-bug022-{red,green,mutants,impact}.txt`, `iter20-oracle-before-fix-{golden,real}.txt`,
`iter20-oracle-{golden,real}.txt`
Result: BUG-022 VERIFIED. Real copy: Level 1 0/519, Level 2 the known 12; golden 0/57. Impact: DCF GOOGL $277.59 →
$133.18, DELL $316.92 → $159.43, HON $182.45 → $89.93, META −13%, APP −9%, V −9%, PLTR −4%, MRVL −2%; owner earnings
for DELL, HON, META and V likewise; 6 medians move; no verdict changes. VAL-01 → NEEDS-USER (only Q5 left).
Gates: ruff ✓ mypy ✓ pytest 899 passed (1 known warning) | CI: pending for this push
Commit: chore(qa) oracle share count (a285446), then (this commit) fix(valuation): per-share values count every share
class
Next: record code review 3 when it reports; then BUG-023 (P2, the only open P2)

## Iteration 21: 2026-10-20 05:20: fix
Picked: BUG-023 (P2), the only open P2 (CI: 2d92381 ✓; c6678d0 running). Code review 3 was still running.
Did: The risk is latent (no spin-off or merger factor sits after a latest filing today), so the test is synthetic:
an ABT-like 2.084 after the filing, with today's share count unchanged, was applied as a split (RED); a KLAC-like
10:1 confirmed by 1.31B shares today is the guard. Fix: `_apply_later_splits` requires today's share count (the
larger of Yahoo's count and market cap ÷ price) within DECLARED_SPLIT_TOLERANCE of the filed count × the ratio, and
applies as before when no count exists. The snapshot query moved ahead of it in `load_inputs`. Mutants (no
confirmation; a check that never accepts) each fail one test; restored byte-identical. The oracle needed no change:
its basis already follows today's share count.
Evidence: `qa/evidence/iter21-bug023-{red,green,mutants,impact}.txt`, `iter21-oracle-{golden,real}.txt`
Result: BUG-023 VERIFIED for the post-filing rule: zero valuation changes on the real-data copy, BKNG/KLAC/CRWD's
splits still applied; the oracle is unchanged (golden 0, real the known 12). No P0–P2 bug is open now.
Gates: ruff ✓ mypy ✓ pytest 901 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(valuation): a post-filing split must show in the share count
Next: record code review 3 when it reports; then discovery (§4.2.3), riskiest area first: VAL

## Iteration 22: 2026-10-20 05:35: discovery
Picked: VAL-07, VAL-08, VAL-10, VAL-11 (no P0–P2 bug open; the riskiest area first; CI: c6678d0 ✓, 4998ec8
running). Code review 3 was still running.
Did: One scan over fresh backfilled copies (real and golden) using the code's own definitions and the app's APIs
in-process (`create_app(db_path=copy)`): VAL-11 backfilled twice and through the post-collection path; VAL-08
checked ordering, finiteness, reasons, sector rules and JSON on every row; VAL-07 recomputed every summary and
compared the screener with the valuation API ticker by ticker; VAL-10 checked rate units, the CAPM clamp, the ERP,
rf provenance and fallback flags. Owner earnings, which the oracle's Level 1 skips, was recomputed from its stored
assumptions with the oracle's own projection.
Evidence: `qa/evidence/iter22-discovery-val.txt`
Result: VAL-07, VAL-08, VAL-10, VAL-11 PASS; no new bug. VAL-06 and VAL-12 got partial evidence and stay TODO.
Gates: ruff ✓ mypy ✓ pytest 901 passed (no code change) | CI: pending for this push
Commit: (this commit) chore(qa): discovery VAL-07, VAL-08, VAL-10, VAL-11 pass
Next: record code review 3 when it reports; then discovery VAL-06, VAL-09, VAL-12, VAL-13

## Iteration 23: 2026-10-20 05:55: code review 3 recorded
Started a discovery unit (VAL-06, VAL-09, VAL-12), but code review 3 reported with open P1/P2 findings, which come
first (§4.2), so this iteration records it; the discovery unit waits.
Review: an opus reviewer covered e8c3aa1..8dc494b (5 fixes). No critical issues; it reproduced every recorded
impact (DDM, parser, spin-off rule, BUG-026) and confirmed the oracle-first order. I re-ran its three key repros on
the current code (`qa/evidence/iter23-review3-checks.txt`): all three hold.
Recorded: BUG-018 reopened (P1): a Yahoo failure with a rate still fetched writes a price-less latest snapshot
(AAPL DCF $127.45 → $140.06), and the CSV's per-field rule keeps stale values after successful runs (P/E 25 beside
a loss). BUG-017 reopened (P2): a payment-frequency increase reads as extra payments (true 5% → −5% to −10%, growth
0%; no current row). New: BUG-029 (P3, values a re-parse empties stay in SQLite); BUG-019, L14 extended; L16 (the
JSON's in-place write). VAL-02, MATCH-05, GATHER-06, STORE-06 → FAIL. My iteration-17 claim that BUG-018 was fixed
in every store was wrong; its repro lacked the rate a real failed run still fetches.
Review 4 is due after 5 fixes past 8dc494b (3 so far: 2d92381, c6678d0, 4998ec8).
Next: BUG-018 (P1)

## Iteration 24: 2026-10-20 06:15: fix
Picked: BUG-018 (P1, reopened by code review 3) (CI: ce126a8 ✓; e945cee running).
Did: Two parts, tested separately. Snapshot: `SQLiteStore.export` wrote a snapshot whenever any snapshot column had
a value, and the risk-free rate (fetched even when Yahoo fails) counted, so a rate-only row became the latest.
Now it needs a Yahoo market column (`_MARKET_COLUMNS`). CSV: the per-field keep rule kept stale values after
successful runs. Now a column keeps its earlier value only when its whole section came back empty
(`SUMMARY_SECTIONS`, mirroring the JSON), identifiers are kept when missing, and run columns are always new. Tests
first: a rate-only failed run left a price-less latest snapshot; a successful run kept P/E 25 and yield 2.1%
beside a loss; the section map didn't exist (all RED). Four mutants (any column makes a snapshot; keep every
section; keep none; drop identifier keeping) each fail a test; restored byte-identical. Review 3's two repros now
behave.
Evidence: `qa/evidence/iter24-bug018-{red,green,mutants,e2e}.txt`
Result: BUG-018 VERIFIED (reopened parts). New: BUG-030 (P3, the JSON's price-history snapshot label after a
failed run, moved out of BUG-018). MATCH-05 and GATHER-06 → TODO; STORE-06 → FAIL→BUG-027 (P3).
Gates: ruff ✓ mypy ✓ pytest 904 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(exporters): a failed fetch keeps the latest snapshot, and the CSV keeps only sections
it didn't get
Next: BUG-017 (P2, reopened: payment-frequency increases)

## Iteration 25: 2026-10-20 03:44: fix
Picked: BUG-017 (P2, reopened by code review 3), the only open P2 (CI: 23fb062 ✓).
Did: Measured candidate rules on every payer first (`iter25-rule-design{,-2}.txt`): judging each end of the window
by the cadence of the 3 years next to it keeps O's 13-payment 2025 scaled and restores PGR's and TSM's annual years;
a size-only test misread HWM's first year, so a lower-frequency year is one whose year before had as many payments.
Oracle first (e21a0b0): on a golden copy whose KO pays monthly from 2021, XOM has a 2025 special, MSFT a slipped
2016 payment and AAPL annual 2016-18 payments, it flagged exactly those four DDM rows against the unfixed code (the
old oracle passed them). Tests: 8 RED against the unfixed code (six cadences, a slipped first-year payment, a
last-year special). Fix in `value_ddm`; seven mutants each fail a test; restored byte-identical.
Evidence: `qa/evidence/iter25-bug017-{red,green,mutants,impact}.txt`, `iter25-cadence-db.txt`,
`iter25-oracle-old-rule-cadence.txt`, `iter25-oracle-before-fix-{cadence,golden,real}.txt`,
`iter25-oracle-{cadence,golden,real}.txt`
Result: BUG-017 VERIFIED. Oracle after the fix: demo and golden Level 1 0/60, Level 2 0/57; real Level 1 0/519,
Level 2 the known 12 (identical list). Impact: no value changes on real or golden data; PGR's measured CAGR 9.68%
(6y) → 20.90% (9y), TSM's 12.84% (5y) → 14.41% (9y), growth unchanged. Demo: KO $32.19 → $38.87, AAPL $18.76 →
$20.30 (= the untouched copy), MSFT and XOM likewise. VAL-02 → NEEDS-USER (Q3, Q4, Q5). Note: the oracle commit's
first gate run hid pytest's summary (`-q` twice); re-run on that tree: 904 passed, exit 0.
Gates: ruff ✓ mypy ✓ pytest 912 passed (1 known warning) | CI: pending for this push
Commit: chore(qa) oracle cadence rule (e21a0b0), then (this commit) fix(valuation): DDM growth survives a change in
how often a company pays
Review 4 is due (5 fixes past 8dc494b: 2d92381, c6678d0, 4998ec8, 23fb062 and this commit): dispatched to opus.
Next: record code review 4 when it reports; meanwhile discovery VAL-06, VAL-09, VAL-12, VAL-13

## Iteration 26: 2026-10-20 04:03: discovery
Picked: VAL-03, VAL-04, VAL-05, VAL-06, because no P0–P2 bug is open and VAL comes first: the oracle's unexplained
Level-2 rows (leads L6, L7, L9) and the untested parts of owner earnings (CI: 61f8a56 ✓). Code review 4 is running.
Did: Hand-checked each disagreement from the raw rows. NOW's multiples is a code bug (BUG-031): its declared 5:1 split
matches the FY2022→FY2023 seam, but the EPS-direction check vetoes it (a $723M tax benefit lifted 2023 EPS past the
split ratio); a scan of every company finds no other case. SCCO's Lynch was the oracle's own positional window (10
values back to FY2010, exponent 9 for 15 years): oracle fixed (e4b6a1f). XOM's Graham, DELL's Lynch and KKR: the
oracle demanded a diluted share count these filers don't report; with the period-end count (0f47b5f) XOM and KKR
agree and DELL's Lynch rests on Q5. L7's EPS gaps: SEC's combined BasicAndDiluted concepts aren't mapped (BUG-032;
9 filers; no value change). VAL-06: gate, N/A reasons, volatility, buy_below, discount, the median exclusion and the
API's verdict all follow the spec on 127 real and 19 golden rows.
Evidence: `qa/evidence/iter26-{leads-xom-now,leads-dell-scco,split-veto-scan,basic-and-diluted,val06}.txt`,
`iter26-oracle-{fy-window,shares-fallback}-{real,golden}.txt`
Result: VAL-03 → NEEDS-USER (BUG-007 only); VAL-04 → NEEDS-USER (Q5: 16 rows incl. DELL); VAL-05 → FAIL→BUG-031;
VAL-06 → PASS; VALID-01 → FAIL→BUG-032. Real copy: Level 1 0/519, Level 2 9 beyond 0.5% (the 8 BUG-007 rows and
NOW), 39 not derivable (Q5); golden 0/57. Leads L6, L7 and L9 resolved. New: BUG-031 (P1), BUG-032 (P2).
Gates: ruff ✓ mypy ✓ pytest 912 passed (1 known warning) | CI: 61f8a56 ✓; pending for this push
Commit: oracle e4b6a1f and 0f47b5f, then (this commit) chore(qa): discovery VAL-03 to VAL-06
Next: BUG-031 (P1); record code review 4 when it reports

## Iteration 27: 2026-10-20 04:13: fix
Picked: BUG-031 (P1), the only open P0–P1 (CI: 5bb51b4 running). Code review 4 is still running.
Did: No oracle change was needed (it already gave NOW's expected band). Tests first: NOW's shape (a declared 5:1
matching a seam where EPS rose) failed, and so did a guard (a declared 2:1 must not also explain an older acquisition
seam): FY2017 came out 4x, which exposed a second defect, the EPS test reading the newer year after it was already
rescaled. A third test pins the EPS test for undeclared jumps (none existed). Fix in `_normalize_splits`: declared
matches skip the EPS test, the test reads as-reported EPS, and each declared split explains one seam. Five mutants
each fail a test; restored byte-identical.
Evidence: `qa/evidence/iter27-bug031-{red,green,mutants,impact,api}.txt`, `iter27-oracle-{real,golden}.txt`
Result: BUG-031 VERIFIED. One row of 762 changes (NOW multiples $153.19 → $258.45 base); no summary, verdict or golden
row moves. Oracle: real Level 2 8 beyond 0.5% (BUG-007 only), golden 0/57. VAL-05 → PASS.
Gates: ruff ✓ mypy ✓ pytest 915 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(valuation): a declared split counts even when EPS rose across its seam
Next: BUG-032 (P2); record code review 4 when it reports

## Iteration 28: 2026-10-20 04:21: fix
Picked: BUG-032 (P2), the only open P0–P2 (CI: a8fb8e4 running). Code review 4 is still running.
Did: The parser resolves tags per period, so the fix is the registry: SEC's combined BasicAndDiluted EPS and share
concepts become the second candidate of `eps_basic`, `eps_diluted` and both weighted share counts. Tests first: a
year filed only under the combined concepts had no record at all, and a basic count came only from the combined one
(both RED); the separate concepts keep priority. Three mutants (no diluted fallback; the combined tag first; no
basic-count fallback) each fail a test; restored byte-identical. Verified end to end: the cached filings of all nine
filers gain 132 values and change none; a CLI collection of TSLA from a scratch SEC cache stores its FY2012–14 EPS.
Evidence: `qa/evidence/iter28-bug032-{red,green,mutants,parse,cli,impact}.txt`, `iter28-oracle-real.txt`
Result: BUG-032 VERIFIED. On a real-data copy with the values filled, no valuation or summary row moves (SCCO's
Lynch now measures FY2016–25: 20.2%, capped at 15% as before); oracle Level 2 still only the 8 BUG-007 rows.
VALID-01 → TODO (the coverage_report run is left).
Gates: ruff ✓ mypy ✓ pytest 917 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(parsers): EPS and share counts filed as BasicAndDiluted fill both fields
Next: no P0–P2 is open: discovery VAL-09, VAL-12, VAL-13; record code review 4 when it reports

## Iteration 29: 2026-10-20 04:27: discovery (code review 4)
Picked: recording code review 4, which reported after iteration 28 (no P0–P2 bug was open) (CI: a8fb8e4 ✓; 1810180
running).
Did: Read each of the review's repro scripts, then ran adapted copies against the current code (1810180) on fresh
scratch copies, with yfinance mocked and no network: a failed quote refresh writes a price-less latest snapshot and
reports success; summary.csv blanks company fields a run lacked; a BX-like and a KLAC-like post-filing split are refused;
the DDM cadence cases misread frequency changes and a same-count restart; MRVL's count comes from market cap ÷ price.
Read the spec and code for the rate provenance and the missing-count path.
Evidence: `qa/evidence/iter29-review4-checks.txt` (the review's scripts and outputs are under SCRATCH/review4; the adapted copies wrote to SCRATCH/iter29)
Result: New: BUG-033 (P1), BUG-034–037 (P2), BUG-038–039 (P3); BUG-017 reopened (P2); BUG-018 and BUG-022 notes
corrected. VAL-01 → FAIL→BUG-035, VAL-02 → FAIL→BUG-017, VAL-09 → FAIL→BUG-036, VAL-10 → FAIL→BUG-037, MATCH-05 →
FAIL→BUG-034, GATHER-13 → FAIL→BUG-033. The review also confirmed the baseline gates, iteration 25's oracle results,
VAL-07, VAL-08 and VAL-11, and the code's and oracle's share counts on 146 companies.
Gates: ruff ✓ mypy ✓ pytest 917 passed (1 known warning) | CI: pending for this push
Commit: (this commit) chore(qa): record code review 4 findings
Next: BUG-033 (P1); then the P2s oldest first (BUG-017, BUG-034, BUG-035, BUG-036, BUG-037)

## Iteration 30: 2026-10-20 04:38: fix
Picked: BUG-033 (P1), the only open P0–P1 (CI: 1810180 ✓; 63ffeaf running).
Did: Tests first, all RED: an empty quote and a price-history-only export each made a price-less latest snapshot,
and a rate-limited refresh through the real YahooHandler (yfinance mocked) counted as a success. Fix: a snapshot needs
this run's price in both `SQLiteStore.export` and `upsert_quote`, and `fetch_quote` reports an error when it got no
price. A fourth test then showed the page still said "Quote refreshed." for that failed job (RED); the quote job now
keeps each failed ticker's message and the status fragment shows it. Five mutants each fail a test; restored
byte-identical. Re-ran the review's scenarios on fresh golden copies; checked that a good refresh writes only the two
snapshot rows.
Evidence: `qa/evidence/iter30-bug033-{red,green,mutants,e2e}.txt`, `iter30-gather13-only-snapshot.txt`
Result: BUG-033 VERIFIED. GATHER-13 → PASS.
Gates: ruff ✓ mypy ✓ pytest 921 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(exporters): a market snapshot needs a price, and a failed quote refresh says so
Next: BUG-017 (P2, the oldest open P2; a third fix attempt, oracle rule first)

## Iteration 31: 2026-10-20 04:46: fix
Picked: BUG-017 (P2), the oldest open P2; its third fix attempt (CI: 5e64093 ✓).
Did: Weighed the design first (systematic-debugging 4.5): two heuristic fixes each exposed new end-of-window shapes;
the alternatives (SEC dividends per share, or only the initiation-year rule) change the spec's input or bring back
the slip bias, so this attempt is the review's bounded two-condition rule, with the alternatives recorded for the
user if it fails. Oracle first (0345344): on a golden copy with KO, MSFT, AAPL and XOM rewritten into the review's
shapes it flagged exactly those four DDM rows (the old oracle passed them). Tests: three cadence shapes and a
same-count restart RED; an HWM guard added. Fix in `value_ddm`; four mutants each fail a test; restored
byte-identical.
Evidence: `qa/evidence/iter31-bug017-{red,green,mutants,impact}.txt`, `iter31-cadence-db.txt`,
`iter31-oracle-old-rule-cadence.txt`, `iter31-oracle-before-fix-{cadence,real,golden}.txt`,
`iter31-oracle-{cadence,golden,real}.txt`
Result: BUG-017 VERIFIED. No real or golden valuation or summary row moves; the demo rows return to the growth of their
untouched records. Oracle: demo and golden 0/57, real the 8 BUG-007 rows. New: BUG-040 (P3, review 4's #7 and #8,
moved out of BUG-017). VAL-02 → FAIL→BUG-040.
Gates: ruff ✓ mypy ✓ pytest 926 passed (1 known warning) | CI: pending for this push
Commit: oracle 0345344, then (this commit) fix(valuation): a schedule change next to a DDM window end is no slipped
payment
Next: BUG-034 (P2, the oldest open P2)

## Iteration 32: 2026-10-20 04:50: fix
Picked: BUG-034 (P2), the oldest open P2 (CI: e84da96 running).
Did: The JSON merges company_info field by field and SQLite COALESCEs the companies row, while the CSV's section rule
(iteration 24) replaced the whole company section. Test first, across all three stores: two runs, the second
lacking industry, country, employees and website: the JSON and SQLite kept them, the CSV blanked them (RED). Fix: the
CSV keeps each company column's earlier value the run lacked, as it does for identifiers; the other sections keep
the section rule. A mutant restoring the old rule fails the test; restored byte-identical.
Evidence: `qa/evidence/iter32-bug034-{red,green,mutants,e2e}.txt`
Result: BUG-034 VERIFIED; the review's scenario shows the three stores agreeing. MATCH-05 → FAIL→BUG-038 (P3 left).
Gates: ruff ✓ mypy ✓ pytest 927 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(exporters): summary.csv keeps company fields a run lacked, as the JSON and SQLite do
Next: BUG-035 (P2, MRVL's share-class gap)

## Iteration 33: 2026-10-20 04:57: fix
Picked: BUG-035 (P2), the oldest open P2 (CI: f75ce66 running).
Did: Measured first (`iter33-share-rule-scan.txt`): the review's 25% bound would also move SPG (17%, its FY count
excludes partnership units) and so decide the unit question; every gap of 5% or more is a class or units, so the
bound is 5%. Oracle first (73d4a15): a gap under 5% is settled by whichever figure is nearer the latest FY count; it
flagged exactly MRVL's DCF against the unfixed code. Tests: the MRVL shape RED; PLTR and SPG guards. Fix in
`_total_shares` (`SHARE_SOURCE_GAP`); three mutants each fail a test; restored byte-identical.
Evidence: `qa/evidence/iter33-{share-rule-scan,bug035-red,bug035-green,bug035-mutants,bug035-impact}.txt`,
`iter33-oracle-before-fix-{real,golden}.txt`, `iter33-oracle-{real,golden}.txt`
Result: BUG-035 VERIFIED. One row moves: MRVL's DCF base $10.59 → $10.85 (median $12.97 → $13.10). Oracle: real the 8
BUG-007 rows, golden 0/57. VAL-01 → FAIL→BUG-039 (P3 left).
Gates: ruff ✓ mypy ✓ pytest 930 passed (1 known warning) | CI: pending for this push
Commit: oracle 73d4a15, then (this commit) fix(valuation): a small share-count gap is settled by the filings' count
Next: BUG-036 (P2, the post-filing split check)

## Iteration 34: 2026-10-20 05:06: fix
Picked: BUG-036 (P2), the oldest open P2 (CI: 5ed05dc ✓).
Did: Weighed (b) with data: all 430 simple factors of 3:2 or more in the real split history are share splits and the
9 others are spin-off or merger price factors, so a simple ratio after the latest filing is a split even while
Yahoo's count lags; a non-simple factor needs either count to confirm it. Oracle first (f1dbf87): on a scratch DB
with a lagging KLA-like and a BX-like company it flagged KLA's three per-share rows against the unfixed code (the
old oracle shared the lag). Tests: both shapes RED; ABT's spin-off guard kept. Fix in `_apply_later_splits`
(`_simple_ratio`, `today_counts`); three mutants each fail a test; restored byte-identical.
Evidence: `qa/evidence/iter34-{bug036-red,bug036-green,bug036-mutants,bug036-impact}.txt`,
`iter34-oracle-old-rule-splits.txt`, `iter34-oracle-before-fix-{splits,real,golden}.txt`,
`iter34-oracle-{splits,golden,real}.txt`
Result: BUG-036 VERIFIED. No real or golden row moves; the demo's KLA and BXL now value on the post-split basis.
Oracle: demo 0/6, golden 0/57, real the 8 BUG-007 rows. VAL-09 → TODO (BUG-036 fixed; the rest untested).
Gates: ruff ✓ mypy ✓ pytest 932 passed (1 known warning) | CI: pending for this push
Commit: oracle f1dbf87, then (this commit) fix(valuation): a split after the latest filing applies while Yahoo's
count lags
Next: BUG-037 (P2, the last open P2: the rate's date and static-estimate flag)

## Iteration 35: 2026-10-20 05:13: fix
Picked: BUG-037 (P2, the last open P2) (CI: 3fef75b running), then switched to BUG-041 (P0) found while tracing it:
the priority rule puts a P0 first.
Did: `_fetch_treasury_gov_year` read the feed's last row as the latest. Without network the stored rates couldn't
settle the order (the user's data came from FRED), so one fetch of the 2026 feed did: newest first (10/19/2026 5.15%
... 01/02/2026 4.19%), and the golden run's 0.0419 is January 2's. Tests first in a new `tests/test_fred_handler.py`
(the handler had none): the newest-first feed gave 0.0419 (RED), and the row's date wasn't kept (RED). Fix: the
latest-dated row, whatever the order, with its date; a dated row without yields is no rate. Three mutants each fail
a test; restored byte-identical. Live: 2026-10-19's 5.15%.
Evidence: `qa/evidence/iter35-{treasury-feed-order,bug041-red,bug041-green,bug041-mutants,bug041-live,bug041-impact}.txt`
Result: BUG-041 (P0) found and VERIFIED. With the right rate the golden copy moves 13 of 114 rows and 7 of 19 summaries
(AAPL's DCF base $140.53 → $121.67); the user's FRED-sourced data is unaffected. GATHER-04 → FAIL→BUG-037. The golden
DB still holds the stale 0.0419: re-collect it in the next sweep.
Gates: ruff ✓ mypy ✓ pytest 935 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(fetchers): the key-less risk-free rate is Treasury.gov's latest day, not January 2's
Next: BUG-037 (P2: carry the rate's date and source into the stores and assumptions)

## Iteration 36: 2026-10-20 05:23: fix
Picked: BUG-037 (P2), the last open P2 (CI: f0db42a running). Code review 5 is running (dispatched at the end of
iteration 35: six fixes since review 4).
Did: Traced the rate from the fetch to the assumptions: the handler returned a bare float and the fetcher labelled
every key-less rate "fallback". Tests first across the four layers (handler, snapshot, inputs, models), all RED. Fix:
the rate travels with its day and source into the JSON, two new snapshot columns (carried by quote refreshes), the
valuation inputs, and the DCF, DDM and owner-earnings assumptions (`rf_estimate` for the static estimate); the
inputs read the snapshot with `SELECT *` because the backfill doesn't migrate. Six mutants each fail a test; all
restored byte-identical. One live key-less collection of AAPL (golden basket) checked it end to end.
Evidence: `qa/evidence/iter36-bug037-{red,green,mutants,e2e,impact}.txt`
Result: BUG-037 VERIFIED; no P0–P2 bug is open. VAL-10 → PASS; GATHER-04 stays TODO (FRED path, January fallback).
No existing value moves.
Gates: ruff ✓ mypy ✓ pytest 942 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(valuation): valuations record the risk-free rate's day and source
Next: record code review 5 when it reports; otherwise discovery (VAL-09, VAL-12, VAL-13)

## Iteration 37: 2026-10-20 05:29: discovery
Picked: VAL-12 and VAL-09, because no P0–P2 bug was open and VAL comes first (CI: f0db42a ✓; 8feac32 running). Code
review 5 is still running.
Did: VAL-12: rendered every company's VAL tab in-process on the iteration-36 copies and compared each number with the
API, both formatted by the app's formatters, and checked each DCF sensitivity grid's centre and corners. VAL-09:
swept both copies for every listed edge case against the spec's N/A, sector, cap and flag rules. The short-history
case surfaced three gathering gaps, read from the golden SEC cache: XOM now maps to ExxonMobil Holdings Corp's new
CIK (filings since 2026-07, no 10-K yet); ARM files US-GAAP 20-Fs, which the parser skips; TSM files IFRS; and none
of the three is explained.
Evidence: `qa/evidence/iter37-{val12,val09}.txt`
Result: VAL-12 PASS (0 differences over 146 tabs, 579 model rows, 100 grids); VAL-09 PASS (0 problems). New: BUG-042 (P1),
BUG-043 (P1), BUG-044 (P2); lead L1 resolved. GATHER-02 → FAIL→BUG-042.
Gates: ruff ✓ mypy ✓ pytest 942 passed (1 known warning) | CI: pending for this push
Commit: (this commit) chore(qa): discovery VAL-09 and VAL-12 pass; XOM, ARM and TSM gathering gaps
Next: BUG-042 or BUG-043 (P1, oldest first: BUG-042, whose fix direction is a design question); record code review 5
when it reports

## Iteration 38: 2026-10-20 06:11: fix
Picked: BUG-042, the oldest open P1. Its "explained by name" outcome is the mechanism BUG-044 needs, so one change
fixes both; keeping the predecessor's history is a design choice, put to the user as Q6. CI: ce6e232 running at the
start.
Did: TDD (12 tests, each RED first). `explain_no_annual_financials` (xbrl_parser) says why SEC data gave no annual
financials: no XBRL, IFRS, a foreign issuer's forms, no 10-K yet (with the first filing date), or no full year in the
10-K facts. The fetcher adds it as a warning naming the ticker, CIK and registrant, or says the companyfacts request
failed. `collection_runs` gains a `warnings` column (JSON), added in place by the store's migration: on a fresh
real-DB copy, twice, 19 tables and 1,337,302 rows unchanged, integrity ok. The Reader returns the latest run's
warnings (none on databases without the column), `GET /api/quality/runs` returns them as a list, and the FA and VAL
tabs show the note. 12 mutants each fail a test. Live: offline collections from the golden SEC cache (XOM, TSM, ARM
and AAPL into a fresh DB; XOM into the real-DB copy), then a server on port 8765: each note shows on the FA and VAL
tabs, none for AAPL or JPM, and XOM keeps its 20 stored years. In Chrome the note is one muted line above the empty
table, with no console errors and no sideways scroll (screenshots timed out twice, so the DOM was read instead).
Found: BUG-045 (P2: a failed companyfacts or submissions request is not an error) and BUG-046 (P3: `stock-web
--help` starts the server). My lookup started one on port 8000 against the user's database; it served no request
and was stopped; `stock.db` and its WAL are unmodified (the `-shm` index changed at 05:48 from this iteration's
read-only backup, before the server started at 05:50). Code review 5 reported (61f8a56..f0db42a): saved to
`qa/evidence/review5-report.md`; its findings (I1–I3 P2, M1–M8 P3) are recorded next iteration, after re-running
their key claims.
Evidence: `qa/evidence/iter38-bug042-{red,green,green2,mutants,migration,e2e}.txt`, `qa/evidence/review5-report.md`
Result: BUG-042 VERIFIED (explained gap; the history is Q6), BUG-044 VERIFIED; new BUG-045, BUG-046 and Q6.
GATHER-02 → FAIL→BUG-043.
Gates: ruff ✓ mypy ✓ pytest 953 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(fetchers): say why a filer's SEC data gave no annual financials
Next: record code review 5 (re-run I1–I3 first), then BUG-043 (P1). Fixes since review 5's range: 2 (8feac32, this).

## Iteration 39: 2026-10-20 06:20: review
Picked: recording code review 5 (LOOP_PROMPT §4.6), which reported at the end of iteration 38; BUG-043 (P1) is next.
CI: 98013f4 running at the start (ce6e232 ✓).
Did: re-ran every claim on an archive of 98013f4 and on the reviewer's base (61f8a56), from copies of the review's
scripts (§4.4). All 11 claims hold on HEAD: I1 (split factor 4.0 against 2.0; Lynch $18.60 against $7.75, and the
oracle flags it), its variant, I2 (Graham $14.21 against $142.08 beside a $1,000 price; DDM $9.45 at both), I3 (7.75%
against 5.12%; four more shapes misread at both revisions; the oracle gives the same numbers), and M1–M8. Current
impact checked independently: no post-filing split at a seam (CRWD a near miss), no split after the latest priced
snapshot, and no DDM value different from 61f8a56 (99 real, 14 golden payers), so I1 and I2 stay P2. Under §10,
BUG-017's three fixes send the DDM payment-cadence design to the user (BUG-049, with options) rather than a fourth
patch. The review's units policy note becomes Q7. The drift scan also showed HON's FY count at 2.03× Yahoo's (L17).
Process note from the review: list every commit of the range in the next review brief (review 5's brief missed five).
Evidence: `qa/evidence/iter39-review5-rerun.txt`, `qa/evidence/review5-report.md`
Result: new BUG-047 and BUG-048 (P2), BUG-049 (P2, NEEDS-USER), BUG-050 to BUG-056 (P3), Q7 and L17. VAL-02 →
NEEDS-USER; VAL-09 → FAIL→BUG-047; GATHER-04 → FAIL→BUG-052; STORE-06 notes BUG-055.
Gates: ruff ✓ mypy ✓ pytest 953 passed (1 known warning); no code changed | CI: pending for this push
Commit: (this commit) chore(qa): record code review 5; the DDM cadence design goes to the user
Next: BUG-043 (P1: read ARM's US-GAAP 20-F), then BUG-047 and BUG-048 (P2, oracle commit first for BUG-048), then
BUG-045. Fixes since review 5's range: 2 (8feac32, 98013f4).

## Iteration 40: 2026-10-20 06:38: fix
Picked: BUG-043, the only open P1. CI: 98013f4 ✓, 9892af9 (records only) running at the start.
Did: TDD (7 tests, RED first). A foreign issuer's annual report (20-F, 20-F/A, 40-F, 40-F/A) now counts as annual for
the annual record, the vintages and the unmapped-tag worklist. Since the parser reads each field in its dollar unit,
a filer reporting in another currency would resolve only its share counts; such a record is dropped, and the run says
"it reports in CNY (20-F), which isn't converted to dollars". The explanation's 20-F wording was updated (a 6-K-only
filer: "no annual report (20-F) yet"). Impact over all 143 cached companyfacts files (the user's 126 and the golden
basket's): 142 records unchanged, ARM 0 → 6 fiscal years. Measuring that needed a deterministic digest: two runs of
the unchanged code disagreed, which traced to BUG-057 (a set-ordered frame choice). Six mutants each fail a test. Live:
ARM collected (Yahoo live, SEC from the golden cache) has FY2021–26 matching its reports, four applicable models
(median $13.73 against $228.05), the oracle agreeing at both levels, and an FA tab with six years.
Found: BUG-057 (P3: calendar labels in hash order; 3 vintage periods' stored calendar_year flips, WMT and TJX FY2012)
and BUG-058 (P3: a 20-F filer's 6-K interims aren't read, so ARM has no quarterly or TTM rows).
Evidence: `qa/evidence/iter40-bug043-{red,green,mutants,impact,e2e}.txt`
Result: BUG-043 VERIFIED; no P0 or P1 open. GATHER-02 → TODO (its foreign-filer cases done; the other ticker kinds
untested). New BUG-057, BUG-058.
Gates: ruff ✓ mypy ✓ pytest 958 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(parsers): read a foreign issuer's annual report (20-F, 40-F)
Next: BUG-047 or BUG-048 (P2, oldest first: BUG-047; for BUG-048 the oracle rule changes first), then BUG-045. Fixes
since review 5's range: 3 (8feac32, 98013f4, this); review 6 after two more.

## Iteration 41: 2026-10-20 06:45: fix
Picked: BUG-045, the oldest open P2 (iteration 40's "Next" put BUG-047 first, against the oldest-first rule; corrected
here). CI: 9892af9 ✓, 14ac7c6 running at the start.
Did: TDD (4 tests, RED first: the summary read 1 successful and 0 with errors). `merge_sec_data` records a failed
companyfacts or submissions request as an error, and the SEC handler stops logging "Successfully fetched SEC data"
after one. The exporters don't branch on a run's errors, so only the counts and the summary change. Three mutants
each fail a test. Real app: the `stock-data` CLI entry point run with companyfacts blocked by a stubbed 403 (no
request sent to SEC) prints "Successfully fetched: 0 / With errors: 1", stores `error_count` 1 and the error in the
JSON, logs "SEC data for AAPL is incomplete", and the FA note names the 403. It also exits 0 with every ticker
failed: lead L18 for CLI-01.
Evidence: `qa/evidence/iter41-bug045-{red,green,mutants,e2e}.txt`
Result: BUG-045 VERIFIED. Open: P2 2 (BUG-047, BUG-048), P3 23.
Gates: ruff ✓ mypy ✓ pytest 962 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(fetchers): a failed SEC request is an error, not a success
Next: BUG-047 (P2), then BUG-048 (P2; the oracle rule changes first). Fixes since review 5's range: 4 (8feac32,
98013f4, 14ac7c6, this); review 6 after the next fix.

## Iteration 42: 2026-10-20 06:53: fix
Picked: BUG-047, the oldest open P2 with BUG-048 (both iteration 39; lower number first). CI: 522da04 running at the
start (14ac7c6 ✓).
Did: TDD (the review's merger-then-split shape through `load_inputs`, RED: FY2016 split factor 4.0, EPS 0.50).
`load_inputs` now offers `_normalize_splits` only the splits dated on or before the latest filing, the complement of
`_apply_later_splits`, so a post-filing split moves every year once. Two mutants each fail a test. The review's case
end to end: Lynch $7.75 on 5.0% (was $18.60 on 13.4%), and the oracle, which flagged it, now agrees at both levels.
Impact: fresh copies of the user's database and the golden one, backfilled with 9892af9's code and with the fix: 0 of
762 and 0 of 114 valuation rows change. The review's variant (a split whose own seam lies before the window) is a
different mechanism and still reproduces: split off as BUG-059 (P2), with per-field filing dates from the vintages as
the fix direction; a scan finds no current case (NOW's genuine seam is the only match the EPS test would refuse).
Evidence: `qa/evidence/iter42-bug047-{red,green,mutants,e2e,impact}.txt`, `qa/evidence/iter42-bug059-scan.txt`
Result: BUG-047 VERIFIED; new BUG-059. VAL-09 → FAIL→BUG-048.
Gates: ruff ✓ mypy ✓ pytest 963 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(valuation): a split after the latest filing never explains an older seam
Next: code review 6 (five fixes since review 5's range: 8feac32, 98013f4, 14ac7c6, 522da04, this), dispatched in the
background after this push; then BUG-048 (P2; the oracle rule changes first), then BUG-059.

## Iteration 43: 2026-10-20 07:06: fix
Picked: BUG-048, the oldest open P2. CI: f9bbc91 ✓. Code review 6 is still running.
Did: every valuation input was already on today's basis (per-share figures, Yahoo's split-adjusted dividends and bars,
the 0.75 rule's count) except the snapshot price, which every view compares them with; so the values now stay on
that price's basis. The oracle took the rule first, in its own commit (30b3c5a, citing VAL-03, VAL-07 and VAL-09): on
the whole scenario valued by the unfixed code it flagged all five applicable models, 10x off, and its verdicts on the
real and golden copies were unchanged. Then TDD (2 tests; the stale case RED at split factor 10.0, EPS 3.037; the
control guards the normal case): `_apply_later_splits` applies a post-filing split only up to the price's day, and
Yahoo's dividends and FY-end bars are multiplied back by a split after both the filing and that day. Three mutants
each fail a test. The scenario valued by the fix: median $277.31 beside $1,000 (was $27.73), the oracle agreeing at
both levels; the real and golden copies revalued: 0 of 762 and 0 of 114 rows change. A split between the price's day
and a filing that restated it is a different case; reproduced and recorded as BUG-060 (P2).
Evidence: `qa/evidence/iter43-bug048-{oracle,red,green,mutants,e2e,impact}.txt`, `qa/evidence/iter43-bug060-repro.txt`
Result: BUG-048 VERIFIED; new BUG-060. VAL-09 → FAIL→BUG-059.
Gates: ruff ✓ mypy ✓ pytest 965 passed (1 known warning) | CI: pending for this push
Commits: 30b3c5a chore(qa): oracle keeps per-share values on the latest price's basis; (this commit) fix(valuation):
per-share values stay on the latest price's basis
Next: record code review 6 when it reports; then BUG-059 (P2) or BUG-060 (P2), oldest first: BUG-059.

## Iteration 44: 2026-10-20 07:18: fix
Picked: BUG-059, the oldest open P2. CI: 65a0602 running at the start (f9bbc91 ✓). Code review 6 is still running.
Did: a filing restates its figures for every share split made before it, so whether a year's figure reflects a split
follows from when it was filed. Feasibility first: with each year's filing date per field from the vintages, every
simple-ratio seam the code matches today lies between its two years' filings (22 real, 8 golden); RTX's 1.589
spin-off factor (L12) is the one outside, so the rule covers simple ratios only. The oracle took it first (fd449ef):
for a simple split it now reads the figure's own filing date instead of the nearer-to-today's-count guess; on the
variant (rebuilt with vintages) valued by the unfixed code it flagged Lynch ($34.80 against $14.50), and its output on
the real and golden copies stayed identical. Then TDD (2 tests: the variant RED at split factor 2.0 and EPS 1.0; a
NOW-like control whose EPS rises across a genuine seam, so only the declared match explains it): `load_inputs` reads
each year's detection-field filing date and `_normalize_splits` offers a simple share split to a seam only if it lies
between the two filings. Three mutants each fail a test. The variant valued by the fix: Lynch $14.50 on 4.2%, with the
oracle agreeing; the real and golden copies revalued: 0 of 762 and 0 of 114 rows change.
Evidence: `qa/evidence/iter44-bug059-{seam-dates,oracle,red,green,mutants,e2e,impact}.txt`
Result: BUG-059 VERIFIED. Open P2: BUG-060 only. VAL-09 → FAIL→BUG-060.
Gates: ruff ✓ mypy ✓ pytest 967 passed (1 known warning) | CI: pending for this push
Commits: fd449ef chore(qa): oracle reads a split's restatement from each figure's filing; (this commit)
fix(valuation): a share split explains only a seam between its filings
Next: record code review 6 when it reports; then BUG-060 (P2; the oracle first). Fixes since review 6's range
(f0db42a..f9bbc91): 2 (65a0602, this).

## Iteration 45: 2026-10-20 07:26: fix
Picked: BUG-060, the only open P2. CI: 72568ea running at the start (65a0602 ✓). Code review 6 is still running.
Did: values stay on the price's basis when the latest snapshot predates a split the latest filing already restated.
The oracle took the rule first (5070282): its date reading already reached today's basis, but its closeness reading
compared with the snapshot's count, which isn't on today's basis here; it now moves that count by the splits restated
since the price's day and takes every year back at the end, and takes Yahoo's series back for every split after the
price's day. On the scenario (rebuilt with consistent filing dates, with and without vintages) valued by the unfixed
code it flagged all five applicable models, 10x off, and its output elsewhere (real, golden, BUG-048's and BUG-059's
scenarios) was unchanged. Then TDD (2 tests: RED at split factor 1.0, EPS 3.037 beside a pre-split price; the control
has the snapshot after the split): `_undo_splits_after_price` takes such a share split back out of every year, and
Yahoo's series go back for every split after the price's day. Three mutants each fail a test. Valued by the fix: median
$277.31 beside $1,000 (was $27.73), with the oracle agreeing in both variants; the other split scenarios still agree;
the real and golden copies revalued: 0 of 762 and 0 of 114 rows change.
Evidence: `qa/evidence/iter45-bug060-{oracle,red,green,mutants,e2e,impact}.txt`
Result: BUG-060 VERIFIED. No P0-P2 bug is open (P3 23, NEEDS-USER 10). VAL-09 → FAIL→BUG-050 (P3).
Gates: ruff ✓ mypy ✓ pytest 969 passed (1 known warning) | CI: pending for this push
Commits: 5070282 chore(qa): oracle takes a split restated after the price's day back out; (this commit)
fix(valuation): a split restated after the price's day is taken back out
Next: record code review 6 when it reports; otherwise a discovery unit (VAL-13 hand-worked examples, then VALID).
Fixes since review 6's range (f0db42a..f9bbc91): 3 (65a0602, 72568ea, this).

## Iteration 46: 2026-10-20 07:34: discovery
Picked: VAL-13, the last TODO in VAL (no P0-P2 bug open). CI: 144dcdf queued at the start. Code review 6 is still
running.
Did: worked AAPL (general), JPM (bank) and KO (dividend payer) step by step from the golden copy's raw tables
(financials, vintages for the split basis, snapshot, analyst, dividends, price bars), with the formulas taken from the
two specs' text and nothing imported from `src` or the oracle. Every applicable model (AAPL 6, JPM 3, KO 6; JPM's DCF,
Lynch and owner earnings correctly N/A as a bank) and every summary equals the stored values to 0.000%. The specs leave
four readings open; the stored values follow these, each recorded since iteration 4 and now written into GOLDEN.md:
reported diluted EPS (JPM's preferred dividends), BVPS on diluted weighted shares (L8), a ±1pp scenario discount not
re-clamped to 8-14% (KO's bull runs at 7%), and year-end discounting with a linear fade.
Evidence: `qa/evidence/iter46-val13-handworked.txt`; `qa/GOLDEN.md` → Reference values
Result: VAL-13 PASS. No new bugs.
Gates: ruff ✓ mypy ✓ pytest 969 passed (1 known warning); no code changed | CI: pending for this push
Commit: (this commit) chore(qa): discovery VAL-13 passes; hand-worked AAPL, JPM and KO
Next: record code review 6 when it reports; otherwise discovery in VALID (riskiest TODO area after VAL).

## Iteration 47: 2026-10-20 07:45: discovery
Picked: VALID-02, -03, -04 and -12, a read-only sweep of the stored fundamentals (no P0-P2 bug open; VALID is the
riskiest area left). CI: 6d3024c queued at the start. Code review 6 is still running.
Did: swept a fresh copy of the user's database (2,312 company-years, 126 companies) and the golden copy for the
accounting identities, sign conventions, units and scale, and a sanity scan, then triaged every hit, re-reading the
cached companyfacts and re-parsing with today's parser to tell current behaviour from stale data. A vintage scan (each
field's latest filing against the ones before) found the one real defect class: a later 10-K's tagging error in a
comparative year (a sign flip, a power-of-ten scale, a zero) overrides the figure the earlier filings agree on (AMD
FY2021 cash flows, STX FY2022 dividend x10^6, DIS FY2021 interest expense, BAC FY2008 assets, BRK-B FY2008 shares).
Most of the 63 such field-years are genuine 10:1 split restatements or corrections. Everything else traced to real
facts or presentation: temporary equity, unmapped NCI tags (BX), restated fields mixed with unrestated ones (MSFT
FY2016), excise taxes in revenue (MO, PM), declared-vs-paid dividend timing (PGR), insurers' accretion. Two stored
values are stale (the August collection predates BUG-013's fix: AMGN FY2020 DPS).
Evidence: `qa/evidence/iter47-{valid-sweep-real,valid-sweep-golden,vintage-flips,valid-triage}.txt`
Result: VALID-03 PASS; VALID-02, -04 and -12 → FAIL→BUG-061. New: BUG-061 (P2), BUG-062 and BUG-063 (P3), leads L19
and L20; BUG-020 notes three more filers.
Gates: ruff ✓ mypy ✓ pytest 969 passed (1 known warning); no code changed | CI: pending for this push
Commit: (this commit) chore(qa): discovery VALID-02, -03, -04, -12; later filings' tagging errors win
Next: BUG-061 (P2), unless code review 6 reports first.

## Iteration 48: 2026-10-20 07:56: review
Picked: BUG-061 (the only open P2), then code review 6 reported mid-iteration with two proposed P1s, before any code
changed; so this iteration records the review (§4.6), and BUG-061 waits behind the P1s. CI: 3eee7b6 ✓.
Did: saved the report (`qa/evidence/review6-report.md`) and re-ran every claim on an archive of 3eee7b6 with the
reviewer's offline scripts (SEC from the read-only caches, Yahoo off, the rate stubbed). All hold on today's code: the
ADR and convenience-translation demos (ARM as a 5-share ADS: DCF, Graham and Lynch unchanged beside a 5x price; TSM's
facts relabelled as US GAAP: 10 years kept, median $20.40 against $421.70), the failed-submissions demos (PLD's FFO per
share and P/FFO band, JPM's NIM and efficiency ratio, CB's combined ratio wiped from every stored year), the IFRS
switcher (FY2015-19 valued, no note), and M1-M6. Both surviving mutants pass the full suite (969 passed each).
Evidence: `qa/evidence/iter48-review6-rerun.txt`, `qa/evidence/review6-report.md`
Result: new BUG-064 (P1, I2), BUG-065 (P1, I1), BUG-066 (P2, I3), BUG-067 to BUG-072 (P3: M1-M7), Q8. GATHER-02 →
FAIL→BUG-065; GATHER-06 → FAIL→BUG-064.
Gates: ruff ✓ mypy ✓ pytest 969 passed (1 known warning); no code changed | CI: pending for this push
Commit: (this commit) chore(qa): record code review 6; ADRs, convenience translations and a wiping failure path
Next: BUG-064 (P1: keep the stored sector when the submissions request fails), then BUG-065 (P1; oracle first), then
BUG-061 and BUG-066 (P2). Fixes since review 6's range: 3 (65a0602, 72568ea, 144dcdf).

## Iteration 49: 2026-10-20 08:02: fix
Picked: BUG-064, the older-numbered of the two open P1s (both iteration 48). CI: 9c72efe running at the start.
Did: TDD (RED: the run's sector None, so a REIT's FFO isn't computed). When the submissions data is missing,
`fetch_ticker` now takes the sector from the stored record before computing metrics: the database's companies row
(read-only), else the JSON export's `sector_class` (a second RED test covers a `--formats json` run), with a warning
saying so. Three mutants each fail a test (no fallback; a lookup ignoring the ticker, caught by a second stored company;
no JSON fallback). The review's own demos on the fixed tree: PLD, JPM and CB keep every stored year's FFO per share, net
interest margin and combined ratio (17 of 18, 18 of 19, 19 of 20; 0 before), and PLD's P/FFO band and summary stay.
Evidence: `qa/evidence/iter49-bug064-{red,green,mutants,e2e}.txt`
Result: BUG-064 VERIFIED. GATHER-06 → TODO (its other failure modes untested).
Gates: ruff ✓ mypy ✓ pytest 971 passed (1 known warning) | CI: pending for this push
Commit: (this commit) fix(fetchers): a failed submissions request keeps the stored sector
Next: BUG-065 (P1: ADRs and convenience translations; the oracle rule first). Fixes since review 6's range: 4
(65a0602, 72568ea, 144dcdf, this).

## Iteration 50: 2026-10-20 08:16: fix
Picked: BUG-065, the only open P1. CI: e87da0e running at the start (9c72efe ✓).
Did: two parts. (B, the parser) TDD (2 tests RED): a filer's reporting currency is the one most of its monetary
facts are in, so US$ convenience translations no longer make a TWD or CNY reporter's record, in the annual record, the
vintages or the quarters (BUG-071 with it), and the explanation names the currency; 0 of 143 cached companyfacts
records change. (A, the ADS basis) the oracle took the rule first (8d8154c, citing VAL-03 and VAL-07): for a 20-F or
40-F filer a filed count within 5% of a whole multiple of Yahoo's is the ADS ratio, and per-share figures move to
the ADS basis; it flagged the unfixed code on the review's 5-share ADS demo and kept its output elsewhere. Then TDD
(3 tests: a 20-F ADR RED; a 10-K filer and a 1:1 20-F as controls): `load_inputs` applies the ratio before the share
count is chosen, and the engine records `ads_ratio` in each applicable model's assumptions. Six mutants each fail a
test. Valued by the fix: the ADS demo's DCF, Graham and Lynch are five times the per-share values and its upside
equals the 1:1 original's, with the oracle agreeing; TSM relabelled as US GAAP keeps no convenience-translated years.
Impact: 0 of 762 real, 114 golden and 6 ARM valuation rows change.
Evidence: `qa/evidence/iter50-bug065-{red,red-a,green,green-a,mutants,oracle,impact-parser,e2e,impact}.txt`
Result: BUG-065 and BUG-071 VERIFIED. No P0 or P1 open; P2: BUG-061, BUG-066. GATHER-02 → FAIL→BUG-066.
Gates: ruff ✓ mypy ✓ pytest 976 passed (1 known warning) | CI: pending for this push
Commits: 8d8154c chore(qa): oracle values a foreign issuer's per-share figures per ADS; (this commit) fix(valuation):
a foreign issuer is valued per ADS, and convenience translations aren't dollars
Next: code review 7 (five fixes since review 6's range: 65a0602, 72568ea, 144dcdf, e87da0e, this), dispatched in the
background after this push; then BUG-061 (P2), BUG-066 (P2).

## Iteration 51: 2026-10-20 08:58: fix
Picked: BUG-061, the oldest open P2 (no P0 or P1 open; code review 7 running in the background). CI: 0ab5c81 running
at the start.
Did: TDD (5 tests RED, 3 controls green): the parser keeps the latest filing's figure for a year unless it is a
tagging error of the one every earlier filing reported (its negative, x10^3 or more, or a zero of a total), and the
year's net change in cash (its cash-flow sections) or the two years on each side (the rest) side with the earlier
filings. Each figure put back becomes a run warning. A first scan put back 20 figures; two were later filings' genuine
zeros (T-Mobile's reverse merger, Prologis before ASC 842), so a zero counts only for a total (6 fewer). The quarterly
ladder had the same error in its year-end rung (AMD's Q4 cash flows, BAC's 2008 checkpoint): 2 tests RED, then it
reads the restored figure. Relaxing the earlier-filings-agree rule adds one case (TJX's -, +, - filings), kept as a
test with two other guard tests; twelve mutants each fail a test. Impact: 14 figures at 12 of 143 cached filers, each
triaged; 14 annual and 13 quarterly digests change, no vintages; through the fetcher offline, TTM rows and four
companies' metrics follow (WMT's 2009 ROIC 25.1% to 16.5%); no valuation input changes. Found on the way: eight
fetcher tests (mine, iterations 41-51) made a live SEC request through an unstubbed insider lookup; an autouse guard
now fails any test that connects off the machine (RED: 8 errors), and the helper stubs the lookup (BUG-073). Found:
quarterly weighted-average share counts are year-to-date differences (BUG-074, P2: AAPL's Q2-Q4 read about -0.05B).
Code review 7 reported after the work was done; recording it is the next unit.
Evidence: `qa/evidence/iter51-bug061-{red,red-quarterly,green,mutants,repairs,relaxed,impact-parser,impact-records,
impact-valuation}.txt`, `iter51-bug073-{netguard,red,green}.txt`, `iter51-bug074-repro.txt`
Result: BUG-061 and BUG-073 VERIFIED; BUG-074 new (P2). VALID-12 → PASS; VALID-02 → FAIL→BUG-062; VALID-04 →
FAIL→BUG-020; VALID-06 → FAIL→BUG-074.
Gates: ruff ✓ mypy ✓ pytest 989 passed at 2964555, 990 at this commit (1 known warning; the network guard on) |
CI: pending for this push
Commits: 2964555 fix(parsers): a later filing's tagging error doesn't override the figure earlier filings agree on;
(this commit) test: the suite refuses the network, and fetcher tests stop calling SEC
Next: record code review 7 (f9bbc91..0ab5c81), verifying each claim: it proposes a P0 (the FY-end prices behind the
multiples band are Yahoo's dividend-adjusted closes) and four P2s (ADS-ratio drift, a two-class 20-F read as an ADS,
the reporting currency decided over a filer's whole history, Yahoo's split undo needing a filing date); then by
priority.

## Iteration 52: 2026-10-20 09:19: review
Picked: recording code review 7 (f9bbc91..0ab5c81), which reported as iteration 51 ended with a proposed P0 (§4.6:
valid findings become bugs; each claim re-run first). CI: 69c5a7e ✓ (Python 3.9-3.12, the network guard on).
Did: read each of the reviewer's offline scripts, then re-ran every claim on today's code (69c5a7e; valuation
unchanged since 0ab5c81) with my own output folder. All hold: C1 (yfinance 1.0's `history()` defaults to
`auto_adjust=True`; the market closes rebuilt from the stored bars equal the published ones to the cent; 98 of 118
multiples rows and 20 of 127 medians move; USB's verdict flips), I1 (the drifted ADS demo returns BUG-065's values),
I2 (GOOGL relabelled 20-F reads an ADS of 2), I3 (the currency switcher keeps no year), I4 (DDM 41.84 against 418.38),
M1 (Graham 45.21 against 452.06), M2, and M3 (9 of 9 mutants survive the whole suite on 69c5a7e). M2 is
wider than reported: the web app's Reader and the as-of reader build the same unescaped URI, so a '#' in the database
path cuts `mode=ro` off, the app answers 500 on every page and an empty file appears at the truncated path (BUG-080,
P1). Added the review's lesson to §7 (an oracle rule that encodes the fix's heuristic says so and is probed on real
distributions first) and a caveat to GOLDEN.md's VAL-13 section.
Evidence: `qa/evidence/review7-report.md`, `qa/evidence/iter52-review7-rerun.txt`
Result: new BUG-075 (P0, C1), BUG-080 (P1, M2 widened), BUG-076 (P2, I1 and I2), BUG-077 (P2, I3), BUG-078 (P2, I4),
BUG-079 and BUG-081 (P3, M1 and M3). VAL-05 and VAL-13 → FAIL→BUG-075; STORE-04 → FAIL→BUG-080; GATHER-02 notes
BUG-076 and BUG-077.
Gates: ruff ✓ mypy ✓ pytest 990 passed (1 known warning); no code changed | CI: pending for this push
Commit: (this commit) chore(qa): record code review 7; dividend-adjusted FY-end prices, ADS ratios and '#' paths
Next: BUG-075 (P0: the FY-end market close, oracle rule first), then BUG-080 (P1), then the P2s oldest first (BUG-066,
BUG-074, BUG-076, BUG-077, BUG-078). Fixes since review 7's range: 2 (2964555, 69c5a7e).

## Iteration 53: 2026-10-20 09:43: fix
Picked: BUG-075, the only open P0. CI: d6c8be7 ✓.
Did: probe first (section 7, since code and oracle would share a reconstruction): the golden copy's stored bars
rebuilt by undoing Yahoo's factor 1 - d / (the close before the ex-date) per later dividend equal Yahoo's
unadjusted closes, fetched live for the 18 tickers, within 0.0001% at every FY-end bar (KO 2021-12-31: 51.546 →
59.21). Then the oracle rule (5c1b693): the FY-end price is the market close, rebuilt for a bar flagged
dividend-adjusted or from a database before the flag; it flagged 101 more multiples rows on the real copy and 11
on the golden one valued by the unfixed code, and read the four synthetic KLA scenarios' bars as adjusted (one
row each). Then TDD (4 tests RED, 1 control green): the fetch asks for market prices (`auto_adjust=False`), the
migration flags bars already stored once, a re-collection clears the flag, and `load_inputs` rebuilds a flagged
bar's FY-end market close. Nine mutants each fail a test. Valued by the fix, the copies change only in the
multiples rows: real 103 rows, 20 medians beyond 0.5% (C +17.8%, JPM +12.6%), USB expensive → fair; golden 12
rows (JPM +13.2%, PGR +6.5%). The oracle then agrees everywhere (real: the known 8; golden and scenarios: 0).
End to end: the golden basket collected live with the fix stores market prices only (KO 59.21, NVDA 20.365); on it
the oracle passes at both levels, VAL-13's hand-worked script equals all 14 models to 0.000%, and bars.csv and the
VAL API show the market close and KO's new band. Treasury.gov's rate there is October 19's 5.15% (iteration 46's
golden copy had January 2's 4.19%, BUG-041): no new issue. New lead L21 (moving averages and the price-history
statistics still read the dividend-adjusted history).
Evidence: `qa/evidence/iter53-bug075-{probe,oracle,red,green,mutants,impact,e2e}.txt`,
`qa/evidence/iter53-val13-handworked.txt`
Result: BUG-075 VERIFIED; VAL-05 and VAL-13 → PASS. No P0 open; P1: BUG-080.
Gates: ruff ✓ mypy ✓ pytest 995 passed (1 known warning) | CI: pending for this push
Commits: 5c1b693 chore(qa): oracle takes the market close at each FY end, not Yahoo's dividend-adjusted price;
(this commit) fix(valuation): FY-end prices are market closes, not Yahoo's dividend-adjusted ones
Next: BUG-080 (P1: a '#' or '%xx' in the database path). The user's valuations come right on the next backfill
or collection (`python -m src.valuation.backfill`), and its price charts on re-collection (L20). Fixes since
review 7's range: 3 (2964555, 69c5a7e, this).

## Iteration 54: 2026-10-20 09:54: fix
Picked: BUG-080, the only open P1. CI: a80b143 ✓.
Did: probe first: the review proposed `Path.as_uri()`, but on this machine it opens no UNC path at all, where
today's form opens local and UNC paths alike and fails only on '#' and '%41'; escaping just '%', '#' and '?' in
today's form opens all six cases read-only (`qa/evidence/iter54-bug080-uri-forms.txt`). TDD (6 tests RED, 2
controls green, the '?' case off Windows): one helper, `sqlite_store.read_only_uri`, for the web Reader, the
AsOfReader and the stored-sector fallback. Eight mutants each fail a test (`as_uri()` among them, caught by the UNC
test). In the real app, on the fresh golden collection copied under `web#1` (port 8765, collection and quote
refresh off, stopped after; no process or port left): every page tried answers 200, nothing appears beside the
folder, and the served copy's content equals its source's. STORE-04 checked whole with it.
Evidence: `qa/evidence/iter54-bug080-{red,green,mutants,uri-forms,realapp}.txt`
Result: BUG-080 VERIFIED; STORE-04 → PASS. No P0 or P1 open.
Gates: ruff ✓ mypy ✓ pytest 1004 passed, 1 skipped ('?' on Windows; 1 known warning) | CI: pending for this push
Commit: (this commit) fix(store): read-only connections open a database under any folder name
Next: the P2s, oldest first: BUG-066, BUG-074, BUG-076, BUG-077, BUG-078. Fixes since review 7's range: 4
(2964555, 69c5a7e, a80b143, this); code review 8 after the next fix.

## Iteration 55: 2026-10-20 10:03: fix
Picked: BUG-066, the oldest open P2 (no P0 or P1 open). CI: 57218f1 ✓.
Did: TDD (4 tests RED: the explainer missing, so the fetcher test failed too, and the tabs without the note; run file
by file, since the parser test file's import error hid the rest): `explain_stale_annual_financials` reads ifrs-full
annual-report facts for periods after the record's last one, the run records "annual financials stop at FY... :
later annual reports are in IFRS (...)", and the FA and VAL tabs show it beside the empty-record note. Five mutants
each fail a test. No cached filer gets it (TSM, the only one with IFRS facts, has no US-GAAP record). End to end:
ARM's real facts cut after the FY2024 20-F, the rest moved to ifrs-full, through the fetcher offline, the store, the
valuation and the web app in-process: FY2021-24 kept, the note recorded, both tabs showing it.
Evidence: `qa/evidence/iter55-bug066-{red,green,mutants,impact,e2e}.txt`
Result: BUG-066 VERIFIED; GATHER-02 → FAIL→BUG-076.
Gates: ruff ✓ mypy ✓ pytest 1009 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(gather): a record that stops where IFRS reports begin says so
Next: code review 8 (five fixes since review 7's range: 2964555, 69c5a7e, a80b143, 57218f1, this), dispatched in the
background after this push; then BUG-074, BUG-076, BUG-077, BUG-078 (P2).

## Iteration 56: 2026-10-20 10:25: fix
Picked: BUG-074, the oldest open P2 (code review 8 running in the background). CI: fea2b70 ✓.
Did: TDD (2 tests RED: Q2 read -50M, the TTM count the sum): the ladder stops differencing weighted-average counts,
and a TTM count is the four quarters' average. Checked against the filed 3-month figures, the share-days formula
alone put 93.6% of 5,613 quarters within 0.5% but left 69 beyond 10%, where year-to-date rungs disagree, so a third
test RED: a quarter takes its own filed 3-month figure first (99.9% within 0.5%), with a fourth test for one the
ladder skips. Through the fetcher's pipeline for 23 split-heavy tickers, quarters off their year's average by 2x
fall from 1,086 of 1,529 to 140 of 1,559; across every cached filer (parser output) from 75.4% to 3.3%. No annual
value, metric or valuation moves; 15 false share-scale rescales are gone. Six mutants each fail a test. Found:
quarters keep each filing's split basis, so AMZN's Q4 2020 EPS reads -25.63 (BUG-082, P2, pre-existing).
Evidence: `qa/evidence/iter56-bug074-{red,green,mutants,check,impact}.txt`, `qa/evidence/iter56-bug082-repro.txt`
Result: BUG-074 VERIFIED; BUG-082 new (P2); VALID-06 → FAIL→BUG-082.
Gates: ruff ✓ mypy ✓ pytest 1013 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(parsers): a quarter's weighted-average share count is its own, not a year-to-date difference
Next: record code review 8 when it reports; then BUG-076, BUG-077, BUG-078, BUG-082 (P2).

## Iteration 57: 2026-10-20 10:41: fix
Picked: BUG-076, the oldest open P2 (code review 8 still running). CI: 2bb2a24 ✓.
Did: probe first (section 7: a threshold the code and oracle share): over the real copy's 124 companies, none with
an ADS, three pairings of filed and market counts, then the candidate rule's misreads and unreadables for an ADS of
1-10 shares. The period-end count over market cap / price halves the drift (median 1.0%) and ends the class
misreads (DELL, GOOGL at 2.1 with Yahoo's count); 1:1 needs a wide window, and 8- or 10-share ADSs a cap of a
quarter share. Then the oracle rule (2de0046): it flagged the unfixed code on both of code review 7's demos, and
its output elsewhere was unchanged. Then TDD (3 tests RED, 3 BUG-065 tests green): the ratio from the period-end
count over market cap / price, the windows, and an unreadable ratio leaving DCF, Graham, Lynch and owner earnings
N/A with the reason. A unit test of the windows and a check that DDM and multiples keep their own reasons came
next; eight mutants each fail a test. Valued by the fix, the drifted ADS's four models say why, the two-class
filer reads 1, and the oracle agrees; no row of the real or golden copy changes.
Evidence: `qa/evidence/iter57-bug076-{probe,oracle,red,green,mutants,e2e,impact}.txt`
Result: BUG-076 VERIFIED; GATHER-02 → FAIL→BUG-077.
Gates: ruff ✓ mypy ✓ pytest 1024 passed, 1 skipped (1 known warning) | CI: pending for this push
Commits: 2de0046 chore(qa): oracle reads an ADS ratio against market cap / price, and leaves an unreadable one
underivable; (this commit) fix(valuation): an ADS ratio is read against every class, and one that can't be read
says so
Next: record code review 8 when it reports; then BUG-077, BUG-078, BUG-082 (P2). Fixes since review 8's range: 2
(2bb2a24, this).

## Iteration 58: 2026-10-20 10:53: fix
Picked: BUG-077, the oldest open P2 (code review 8 running). CI: 80ea6d9 ✓.
Did: TDD (2 tests RED: a currency switcher both ways, built in companyfacts' shape): the currency is now decided
filing by filing, a filing with no more USD facts than another currency's left out whole, so a filer that switched
to dollars keeps its dollar filings and one that left them keeps its dollar years and says why they stop. BUG-065's
and BUG-071's currency tests stay green (a tie counts against dollars). Six mutants each fail a test. No cached
filer has a filing in another currency: 0 of 143 records change. Code review 8 reported as this work finished
(`qa/evidence/review8-report.md`): it proposes a P1 (C1: the migration that flags pre-fix bars as dividend-adjusted
commits the column before the flags, so a first collection that fails or is interrupted leaves BUG-075's prices for
good) and a P2 (I1: dividends stored by a run whose bars failed are undone from older bars).
Evidence: `qa/evidence/iter58-bug077-{red,green,mutants,impact}.txt`, `qa/evidence/review8-report.md`
Result: BUG-077 VERIFIED; GATHER-02 → TODO (no open bug; its untested cases remain).
Gates: ruff ✓ mypy ✓ pytest 1026 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(parsers): a filer's reporting currency is decided filing by filing
Next: record code review 8 (verify each claim), then its C1 (proposed P1) at once. Until C1 is fixed, only the
backfill (which never runs the migration) is safe on the user's database; a collection or quote refresh isn't.

## Iteration 59: 2026-10-20 11:01: review
Picked: recording code review 8 (0ab5c81..fea2b70), which reported during iteration 58 with a proposed P1 (section
4.6: valid findings become bugs; each claim re-run first). CI: 0b061c0 running at the start.
Did: read each of the reviewer's scripts (copies, scratch folders and loopback only), then re-ran every claim on
today's code. All hold: C1 (a pre-flag copy of the user's data whose first export fails, by a lock or Ctrl+C, keeps
the new column and loses all 1,246,064 flags, so 98 multiples rows return to BUG-075's figures and the oracle sees
only its known 8), I1 (October's dividends stored without bars lift KO's, JPM's and XOM's FY-end prices 0.4-0.7%;
the oracle agrees), M1 (the as-of API returns AMD's flipped FY2021 cash flows), M2 (BRK-B FY2009, on the reviewer's
archive since today's parser dropped the helper its script calls), M3 (the `ex >= day` mutant passes all 1026
tests), M4 (the guard probe's 5 tests pass), M5 (the oracle on a '#' path leaves a file `or`), M6 (`//srv/...` an
invalid authority) and M7 (README.md:590). The review's strengths (BUG-061's 14 repairs among 50 candidates, the
rebuild exact on the user's own August bars, every bar route answering 200 on a flagged copy) are its own.
Evidence: `qa/evidence/review8-report.md`, `qa/evidence/iter59-review8-rerun.txt`
Result: new BUG-083 (P1, C1), BUG-084 (P2, I1), BUG-085 to BUG-091 (P3: M1-M7). VAL-05 → FAIL→BUG-084; STORE-02 →
FAIL→BUG-083.
Gates: ruff ✓ mypy ✓ pytest 1026 passed, 1 skipped (1 known warning); no code changed | CI: pending for this push
Commit: (this commit) chore(qa): record code review 8; a non-atomic flag migration and dividends without bars
Next: BUG-083 (P1) at once: until it's fixed, only the backfill is safe on the user's database. Then BUG-078,
BUG-082, BUG-084 (P2). Fixes since review 8's range: 3 (2bb2a24, 80ea6d9, 0b061c0).

## Iteration 60: 2026-10-20 11:14: fix
Picked: BUG-083, the only open P1. CI: 7648ec5 ✓.
Did: TDD (2 tests RED: a first export that fails while writing, by a lock or Ctrl+C, kept the column and lost
every flag): the migration adds the column and flags the bars in one `BEGIN IMMEDIATE` transaction, committed
before the run's writes and rolled back whole on any failure. A mutant (the `ALTER` outside the transaction)
survived the first tests, since they fail after the migration, so a third test interrupts the migration itself as
the flags are written, RED on 7648ec5's migration. On pre-flag copies of the user's data: the review's abort
scenario keeps every flag, the revalued copy matches the fixed one, and hard kills of the migration leave a whole
copy every time, where the unfixed code killed at the same moments leaves the column with every flag empty.
Evidence: `qa/evidence/iter60-bug083-{red,green,mutants,e2e}.txt`
Result: BUG-083 VERIFIED; STORE-02 → TODO (the migration's kills done; a kill mid-export untested). No P0 or P1 open.
Gates: ruff ✓ mypy ✓ pytest 1029 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(store): the dividend-adjusted flags arrive with their column, or neither does
Next: the P2s, oldest first: BUG-078, BUG-082, BUG-084. The user's database can take a collection again; a run whose
price history fails beside new dividends still inflates FY-end prices about 0.5% (BUG-084). Fixes since review 8's
range: 4 (2bb2a24, 80ea6d9, 0b061c0, this).

## Iteration 61: 2026-10-20 11:30: fix
Picked: BUG-078, the oldest open P2 (no P0 or P1 open). CI: 1d762ba ✓.
Did: the oracle first (2d9b9dc): Yahoo's series go back to the price's basis whatever the SEC record holds. On
code review 7's scenario valued by the unfixed code it flags the DDM (41.84 stored, 418.4 derived), and its output
on the real, golden and ten earlier scenario databases is unchanged. Then TDD (2 tests RED: no annual rows, and
rows without a filing date): the step back no longer needs a filing date. Three mutants each fail a test. The
scenario's DDM is now 418.38, through the backfill CLI, the valuation API and the VAL tab of a scratch server;
0 of 762 valuation rows move on the user's copy and 0 of 114 on the golden basket.
Evidence: `qa/evidence/iter61-bug078-{oracle,red,green,mutants,impact}.txt`
Result: BUG-078 VERIFIED; VAL-09 noted, still FAIL→BUG-050 (P3).
Gates: ruff ✓ mypy ✓ pytest 1031 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: 2d9b9dc chore(qa): oracle takes Yahoo's series back to the price's basis without a filing date; (this
commit) fix(valuation): Yahoo's series go back to the price's basis without a filing date
Next: BUG-082 (P2), then BUG-084 (P2). This is the fifth fix since review 8's range (2bb2a24, 80ea6d9, 0b061c0,
1d762ba, this), so code review 9 (fea2b70..this commit) runs in the background; record it when it reports.

## Iteration 62: 2026-10-20 12:26: fix
Picked: BUG-082, the oldest open P2 (no P0 or P1 open). CI: f0690bc ✓.
Did: a probe first: the filings show their own split restatements (a count two filings give for one period at a
simple ratio), 37 of them Yahoo's splits on the cached filers. TDD (four tests RED, on AMZN's own figures: Q4 2020
-25.63, Q2 2021 -14.24): each quarter's per-share figures and counts go onto the basis of its year's annual figures
before Q4 is derived, and a trailing year onto its latest quarter's. The impact run showed TMUS's MetroPCS quarters
moved by its reverse merger, so the count tolerance went from 2% to 0.5% (a test RED first), which keeps every real
split. Eleven mutants: ten fail a test, and the survivor is equivalent in practice. Over 126 cached filers collected
offline, 28 change and no annual figure does; quarterly counts more than 2x off their year's 214 -> 21. Code review 9
reported meanwhile (`qa/evidence/review9-report.md`): a proposed P1 (C1: a quote refresh after a split values the
models on the old basis against the new price), two P2s and P3s, all unverified yet.
Evidence: `qa/evidence/iter62-bug082-{probe,red,green,mutants,impact}.txt`, `qa/evidence/review9-report.md`
Result: BUG-082 VERIFIED; new BUG-092 (P2: a year's counts filed at different scales); VALID-06 → FAIL→BUG-092.
Gates: ruff ✓ mypy ✓ pytest 1037 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(parsers): a year's quarters are on the split basis its year is filed on
Next: record code review 9 (re-run each claim first), then its C1 at once if it holds as a P1. Fixes since review
9's range: 1 (this).

## Iteration 63: 2026-10-20 12:39: review
Picked: recording code review 9 (fea2b70..f0690bc), which reported during iteration 62 with a proposed P1 (section
4.6: valid findings become bugs; each claim re-run first). CI: 51091ce running at the start.
Did: read each of the reviewer's scripts (copies, scratch folders, the network blocked), then re-ran every claim on
51091ce. All hold: C1 (after a 10:1 split, a quote refresh shows +420.3% and "cheap" where a full collection gives
-48.0%, and a backfill doesn't help), I1 (with Yahoo's `info` failing, the stored split takes back dividends never
refetched: DDM 4,183.77 against 418.38, the multiples band 9,833.66 with the bars failing too, 0 errors and 0
warnings), I2 (COST and PEP: no Q4, no TTM revenue), M1 (= BUG-092), M2 (ADI's share-only quarter costs two TTM
rows; a regression of 2bb2a24), M3 (the currency gone from the explanation; synthetic; a regression of 0b061c0), M4
(1 of 3 tries), M5 (the nine survivors survive the whole suite on 51091ce too) and M6 (three figures iteration 59's
records took from review 8 unchecked; re-run now, all three hold).
Evidence: `qa/evidence/review9-report.md`, `qa/evidence/iter63-review9-rerun.txt`
Result: new BUG-093 (P1, C1), BUG-094 (P2, I1), BUG-095 (P2, I2), BUG-096 to BUG-098 (P3: M2-M4); M5 added to
BUG-081; M6's figures re-run into BUG-084, BUG-085 and BUG-087; lead L22. GATHER-13 → FAIL→BUG-093 (it was PASS),
GATHER-06 → FAIL→BUG-094, GATHER-02 → FAIL→BUG-097, STORE-01 → FAIL→BUG-098.
Gates: ruff ✓ mypy ✓ pytest 1037 passed, 1 skipped (1 known warning); no code changed | CI: pending for this push
Commit: (this commit) chore(qa): record code review 9; a quote refresh after a split, and dividends a failed quote
never refetched
Next: BUG-093 (P1) at once. Until it's fixed: after a company splits, collect it in full rather than refreshing its
quote. Then the P2s, oldest first: BUG-084, BUG-092, BUG-094, BUG-095. Fixes since review 9's range: 1 (51091ce).

## Iteration 64: 2026-10-20 13:04: fix
Picked: BUG-093, the only open P1. CI: 440d5e7 ✓.
Did: TDD (two tests RED: a refresh after a split since the last collection saved the post-split price; and the quote
had no split history): the quote fetch reads Yahoo's split history, and the quote job saves nothing when Yahoo shows
a split missing from `split_events` and dated on or after the ticker's last collection with Yahoo, telling the user
to collect the ticker in full. A first version took any collection as the last one; the user's copy has 50
SEC-only runs, which bring no split history, so it reads the last run with Yahoo (else the latest bar). Five
controls and seven mutants, each failing a test. End to end through the app's refresh route on review 9's fake
market: the refresh after the split is refused and the page keeps -47.8%, "expensive", where it showed +420.3%,
"cheap"; nothing in any table changes; after a full collection a refresh saves one market snapshot, as before.
Evidence: `qa/evidence/iter64-bug093-{red,green,mutants,e2e}.txt`
Result: BUG-093 VERIFIED; GATHER-13 → PASS. No P0 or P1 open.
Gates: ruff ✓ mypy ✓ pytest 1045 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(web): a quote refresh after a split since the last collection is refused, not saved
Next: the P2s, oldest first: BUG-084, BUG-092, BUG-094, BUG-095. Fixes since review 9's range: 2 (51091ce, this).

## Iteration 65: 2026-10-20 13:26: fix
Picked: BUG-084, the oldest open P2 (no P0 or P1 open). CI: 6ebfe38 ✓.
Did: the oracle first (27ce753): Yahoo's stored bars count as adjusted for the dividends up to the last adjusted bar,
which dates when they were served; on review 8's stale-dividend copy valued by the unfixed code it flags KO's and
XOM's multiples. Then TDD (three tests RED: the rebuild undid a dividend after the last bar, in a flagged database and
one from before the flag; a failed bar request left no warning): the factors stop at the last adjusted bar, and a
failed price-history request is a run warning. A boundary test pins a dividend on the last bar's own day; five
mutants, one surviving as equivalent in practice. The stale copies' multiples come back to the user's data's (76.94,
212.32, 76.06), nothing moves on the real (0 of 889) or golden (0 of 133) copies, and a run whose bar request fails
now says so. The real-app check also found BUG-094's family with only the bars failing (multiples 10x), added there.
Evidence: `qa/evidence/iter65-bug084-{oracle,red,green,mutants,impact}.txt`
Result: BUG-084 VERIFIED; VAL-05 → PASS.
Gates: ruff ✓ mypy ✓ pytest 1049 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: 27ce753 chore(qa): oracle undoes only the dividends Yahoo's stored bars were adjusted for; (this commit)
fix(valuation): the market-close rebuild undoes only the dividends Yahoo's bars were adjusted for
Next: the P2s, oldest first: BUG-092, BUG-094, BUG-095. Fixes since review 9's range: 3 (51091ce, 6ebfe38, this).

## Iteration 66: 2026-10-20 14:04: fix
Picked: BUG-092, the oldest open P2 (no P0 or P1 open). CI: 341f785 ✓.
Did: TDD (four tests RED on MCD's and COP's own figures: Q4 2021 -2,223.01M; a rung without EPS; the zeros): a
year's weighted-count rungs go onto the scale their own net income and EPS imply (share_scale's rule) before Q4, a
rung without a usable EPS onto its year's, and no count is at or below zero. The impact run caught the first version
rescaling TMO's correct 437.1M to 437.1 on a 10-Q whose EPS is tagged x10^6, so a correction now needs another of the
year's rungs near it (a test RED first); a surviving mutant got a test too. Six mutants, each failing a test. Over
126 cached filers: 10 change, no annual or per-share figure; counts at or below zero 9 -> 0, more than 2x off their
year's 16 -> 10, trailing counts more than 10% off 10 -> 4.
Evidence: `qa/evidence/iter66-bug092-{red,green,mutants,impact}.txt`
Result: BUG-092 VERIFIED; VALID-06 → FAIL→BUG-095.
Gates: ruff ✓ mypy ✓ pytest 1055 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(parsers): a year's share counts are on one scale before its fourth quarter
Next: BUG-094, BUG-095 (P2). Fixes since review 9's range: 4 (51091ce, 6ebfe38, 341f785, this); one more and code
review 10 is due.

## Iteration 67: 2026-10-20 14:30: fix
Picked: BUG-094, the older open P2 (no P0 or P1 open). CI: 51b90e0 ✓.
Did: the oracle first (db4820b): the stored bars count as served on the basis of the splits up to their last day,
a premise probed on real data first (every ticker's last bar 0-1 days before its last collection with Yahoo); on
review 9's scenarios valued by the unfixed code it flags the multiples. Then TDD (five tests RED): the dividends come
from the chart with the splits whatever the quote does, a run whose dividends fail stores no split, the bars take
the splits between their last day and the price's, and a failed quote or dividend history is a run warning; two
fixtures gained the day their bars were served. Six mutants, each failing a test. Review 9's four scenarios come
right through the real fetcher (DDM 418.38 where it read 4,183.77), each failure warned; nothing moves on the real
(0 of 762) or golden (0 of 114) copies.
Evidence: `qa/evidence/iter67-bug094-{oracle,red,green,mutants,impact}.txt`
Result: BUG-094 VERIFIED; GATHER-06 → TODO (no open bug; its other failure modes untested).
Gates: ruff ✓ mypy ✓ pytest 1060 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: db4820b chore(qa): oracle reads the stored bars' split basis from the day they reach; (this commit)
fix(valuation): Yahoo's stored series stay on one split basis when a run's requests fail
Next: this is the fifth fix since review 9's range (51091ce, 6ebfe38, 341f785, 51b90e0, this): code review 10
(f0690bc..this commit) runs in the background. Then BUG-095 (P2), the last open P2.

## Iteration 68: 2026-10-20 14:46: fix
Picked: BUG-095, the last open P2 (no P0 or P1 open; code review 10 running). CI: 8c34a86 ✓.
Did: TDD (two tests RED: a COST-like 12-12-12-16-week ladder derived no Q4, and no trailing year crossed its
112-day step): a quarter runs up to 120 days in the ladder and the trailing years, which takes a 17-week quarter
and leaves out two quarters (160 days or more). A guard test keeps a missing rung from making a two-quarter figure,
and the existing gap test, whose assertion could never fail, now pins the window over the gap. Four mutants, each
failing a test. Over 126 cached filers only COST and PEP change: 17 and 18 fourth quarters, 64 and 68 trailing years
with net income, every FY2023-25 adding up.
Evidence: `qa/evidence/iter68-bug095-{red,green,mutants,impact}.txt`
Result: BUG-095 VERIFIED; VALID-06 → FAIL→BUG-096 (P3). No P0, P1 or P2 open.
Gates: ruff ✓ mypy ✓ pytest 1063 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(parsers): a 16-week fourth quarter is a quarter
Next: record code review 10 when it reports (fixes since review 9's range: 5, reviewed). With no P0-P2 open, a
discovery unit over the TODO rows, riskiest area first (section 4.2.3: VAL > VALID > MATCH > GATHER > ...).

## Iteration 69: 2026-10-20 15:09: discovery
Picked: VALID-01, -08 and -09, the canonical mapping, sector classification and derived fields (no P0-P2 open; VAL
has no TODO row left). CI: fe20fd6 ✓. Code review 10 is still running.
Did: ran the coverage report over the basket from a scratch copy of the golden cache, and probed the 126 cached
filers (read-only) and a copy of the user's database: every boundary SIC code, each stored class against its SIC,
the sector ratios in all 2,312 company-years, every derivation's fill against the reported values, and the revenue
each filer's tags give. The universal core resolves for every US-GAAP filer with data, the classes match SIC, and no
derivation overwrites or goes untagged. But revenue's tag order takes a part of AXP's and BLK's revenue (AXP's ASC
606 contract revenue, 57% of its total), a derived total liabilities counts the non-controlling interest (INTC
FY2025 +14%), SCHW gets no efficiency ratio, and three asset managers and UNH are valued as banks and an insurer.
Evidence: `qa/evidence/iter69-{coverage,coverage-stderr,sectors,bankfields,sector_rest,derived,revenue}.txt`
Result: VALID-01 → FAIL→BUG-099, VALID-08 → FAIL→BUG-101, VALID-09 → FAIL→BUG-100. New: BUG-099 and BUG-100
(P2), BUG-101 (P3), Q9 (NEEDS-USER).
Gates: ruff ✓ mypy ✓ pytest 1063 passed, 1 skipped (1 known warning); no code changed | CI: pending for this push
Commit: (this commit) chore(qa): discovery VALID-01, -08, -09; AXP's revenue is a part, derived liabilities hold the NCI
Next: BUG-099 (P2), unless code review 10 reports first; then BUG-100.

## Iteration 70: 2026-10-20 15:43: fix
Picked: BUG-099, the older of the two open P2s (no P0 or P1 open). CI: 143cfba ✓. Code review 10 reported during the
iteration (C1 a proposed P1); it is recorded next, its claims re-run first.
Did: rule probes over the 126 cached filers' 2,132 filer-years before any code: the largest figure, filing support and
the latest filing's tags each broke right figures (MA's net revenue, PM's net of excise taxes, restatements), and the
year's own income statement told every case apart. TDD (8 tests RED, 6 guards): the totals first in revenue's tags;
of two figures 25% or more apart, one the income statement doesn't add up to gives way to one it does, else a zero or
a figure below cost of revenue to one that isn't; a figure set aside ranks last (a filing with no other keeps it) in
the annual record, the vintages and the quarterly ladder; `noninterest_income` drops the net-revenue tag. The fix
found the same defect at PG FY2012-14 and ETN FY2011-16 (negative gross profit and Q4s). 14 mutants, each failing a
test; the first digest caught two regressions (vintages losing their only revenue, a total 1% off set aside), put
right by the pairwise rule and the ranking. Real app: stock-web on an offline-collected scratch database.
Evidence: `qa/evidence/iter70-bug099-{red,green,mutants,rules,impact,app}.txt`; code review 10's report,
`qa/evidence/review10-report.md`
Result: BUG-099 VERIFIED; VALID-01 PASS. Leads L23 (19 negative quarterly revenues, mostly a restated rung less one
as first filed) and L24 (`qa/oracle/sec_oracle.py` was never written).
Gates: ruff ✓ mypy ✓ pytest 1077 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(parsers): a year's revenue is its total, not a part of it
Next: record code review 10 (C1, a proposed P1, then I1 and I2, P2s), re-running each claim first; then the
highest-severity open bug (C1 if confirmed, else BUG-100). Fixes since review 10's range: 2.

## Iteration 71: 2026-10-20 15:55: review
Picked: recording code review 10 (f0690bc..8c34a86), which reported during iteration 70 with a proposed P1 (section
4.6: valid findings become bugs; each claim re-run first). CI: 679a35d running at the start.
Did: read the reviewer's scripts and the code each finding names, then re-ran every claim on an archive of 679a35d
with the review's own scripts (copies of the user's data made with the backup API, the network blocked). Since
8c34a86 only the parser, the TTM step and the canonical mapping changed. All hold: C1 (after a collection whose
quote failed, or all of whose Yahoo requests did, a refresh shows +411.2% and "cheap" where a backfill gives -48.6%;
in the second case the backfill stays wrong too), I1 (only the dividend request failing: Graham 634.76 and Lynch
346.50 against 63.48 and 34.65, +221.8% cheap), I2 (KO's rebuilt FY-end prices 12.80% to 0.66% low, the band 2.48%),
M1 (16 rungs at 4 filers; GOOGL's counts 664.7M, 13,242M, 658.8M, 13,078M), M2 (SCCO's, HON's and SPGI's refreshes
refused as splits), M3, M4 (BX's and CEG's dropped counts stay after a re-collection), M5, M6 (see BUG-081) and M7.
Evidence: `qa/evidence/review10-report.md`, `qa/evidence/iter71-review10-rerun.txt`
Result: new BUG-102 (P1, C1), BUG-103 and BUG-104 (P2, I1 and I2), BUG-106 (P2, M2), BUG-105, BUG-107, BUG-108 and
BUG-109 (P3: M1, M3, M5, M7); M4 added to BUG-029 and M6 to BUG-081; lead L25 (pandas 2.1). GATHER-13 → FAIL→BUG-102
(it was PASS), GATHER-06 → FAIL→BUG-103, VAL-05 → FAIL→BUG-104 (it was PASS); VALID-06's notes take BUG-105.
Gates: ruff ✓ mypy ✓ pytest 1077 passed, 1 skipped (1 known warning); no code changed | CI: pending for this push
Commit: (this commit) chore(qa): record code review 10; a refresh after a failed-quote collection, and splits a
failed dividend request drops
Next: BUG-102 (P1) at once. Until it's fixed: after a company splits, if a collection warns "quote unavailable",
collect it in full again rather than refreshing its quote. Then the P2s, oldest first: BUG-100, BUG-103, BUG-104,
BUG-106. Fixes since review 10's range: 2.

## Iteration 72: 2026-10-20 16:09: fix
Picked: BUG-102, the only open P1. CI: 4fc00ca ✓.
Did: TDD (three tests RED: a split a later collection stored while its quote failed, and one it never stored because
all its Yahoo requests failed, after the stored price and on its day): the refusal now reads the valuations' basis
as the engine does, from the latest snapshot's price, so a split after that price's day is refused stored or not,
and a missing one from that day or the last collection with Yahoo, whichever is earlier. Four guards, BUG-093's seven
cases unchanged, seven mutants each failing a test. The message drops "since the last full collection". Real app:
code review 10's three scenarios through the app's own route are refused, the page stays at -47.8%; iteration 64's
end-to-end check still refuses after the split and saves after a full collection.
Evidence: `qa/evidence/iter72-bug102-{red,green,mutants,e2e}.txt`
Result: BUG-102 VERIFIED; GATHER-13 → FAIL→BUG-106 (P2, the stock-dividend refusal, left). No P0 or P1 open.
Gates: ruff ✓ mypy ✓ pytest 1084 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(web): a refresh after a split the stored price predates is refused
Next: the P2s, oldest first: BUG-100, BUG-103, BUG-104, BUG-106. Fixes since review 10's range: 3.

## Iteration 73: 2026-10-20 16:17: fix
Picked: BUG-100, the oldest open P2 (no P0 or P1 open). CI: a26e1a7 ✓.
Did: TDD (two tests RED: INTC's FY2025 liabilities read $97.15B where its filed figures give $85.07B, and equity of no
recorded tag is the parent's): a derived total liabilities takes out the non-controlling interest, except beside
equity filed under the tag that includes it (a guard: VZ FY2012). Four mutants, each failing a test. Over the 126
cached filers collected offline, 2,769 cells change in 25 tickers, each exactly its NCI, nothing else; the 12 latest
years checked equal each filer's own liabilities-and-equity total less its equity including the NCI, to the dollar.
Quality's balance identity flags none of the periods beside equity including the NCI. Real app: stock-web on an
offline-collected scratch database (INTC $85.07B, DIS $82.90B).
Evidence: `qa/evidence/iter73-bug100-{red,green,mutants,impact,app}.txt`
Result: BUG-100 VERIFIED; VALID-09 PASS.
Gates: ruff ✓ mypy ✓ pytest 1087 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(parsers): derived liabilities leave out the non-controlling interest
Next: the P2s, oldest first: BUG-103, BUG-104, BUG-106. Fixes since review 10's range: 4.

## Iteration 74: 2026-10-20 18:18: fix
Picked: BUG-103, the oldest open P2 (no P0 or P1 open). CI: 3d39b8f ✓.
Did: the basis of Yahoo's dividends is recorded, as code review 10 proposed: `dividend_events.served_on`, the day of
the collection that fetched each payment. A run whose dividend request fails keeps its splits; the engine takes each
payment to the price's basis by the splits between its served day and the price's; one without a served day is on
every stored split's basis, the old rule, and the migration dates the old payments to reproduce it (one transaction,
committed before the run writes). Oracle first, in its own commits (1ee9fbc, 7191997): it flags the unfixed engine's
DDM on BUG-103's database (316.33 against 31.63) and is unchanged on every other copy. TDD (the two engine cases RED
on the old rule), eight mutants each failing a test. Real app: code review 10's combinations through the real
fetcher, store, engine and route read as the review expected; 0 of 762 real and 0 of 114 golden rows move.
Evidence: `qa/evidence/iter74-bug103-{red,green,mutants,e2e,impact}.txt`, `iter74-oracle-dividend-basis.txt`
Result: BUG-103 VERIFIED; GATHER-06 → FAIL→BUG-107 (P3, left).
Gates: ruff ✓ mypy ✓ pytest 1098 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(valuation): a run whose dividend request fails keeps its splits
Next: the P2s, oldest first: BUG-104, then BUG-106. Fixes since review 10's range: 5, so code review 11 is due
(a26e1a7..this commit: BUG-102, BUG-100, BUG-103).

## Iteration 75: 2026-10-20 18:30: fix
Picked: BUG-104, the oldest open P2 (no P0 or P1 open; code review 11 running). CI: 6715f99 ✓.
Did: oracle first, in its own commit (5c5f7c3): its rebuild puts each dividend onto the bars' split basis, from the
day Yahoo served it, before solving the factor; it flags the unfixed code's KO band on code review 10's two databases
(37.51 against 38.47, 75.03 against 76.94) and is unchanged on 14 others. Then TDD (three tests RED, both directions;
one guard): the engine's rebuild does the same through `_dividend_onto`, BUG-103's rule now taking any day's basis.
Four mutants, each failing a test. Code review 10's scenario on fresh copies of the user's data: KO's FY2016-25 prices
exact either way, the band as expected; 0 of 762 real and 0 of 114 golden rows move, unmigrated or migrated.
Evidence: `qa/evidence/iter75-bug104-{red,green,mutants,e2e,impact}.txt`, `iter75-oracle-rebuild-basis.txt`
Result: BUG-104 VERIFIED; VAL-05 → PASS.
Gates: ruff ✓ mypy ✓ pytest 1102 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(valuation): the market-close rebuild puts each dividend on the bars' basis
Next: record code review 11 when it reports; otherwise BUG-106 (P2), the last open P2. Fixes since review 11's range
(6715f99): 1.

## Iteration 76: 2026-10-20 18:40: fix
Picked: BUG-106, the last open P2 (no P0 or P1 open; code review 11 running). CI: a3e9e27 ✓.
Did: TDD (five tests RED: SCCO's 1.01, HON's 0.9535 and SPGI's 1.057 refused, a 5:4 split and ABT's 2.084 misnamed;
one guard): only a factor that moves the stored per-share figures stops a refresh, as the valuation reads them, a
share split (a simple ratio) or any factor of 3:2 or more, and each is named for what it is ("a 5-for-4 split", "a
2.0842 price adjustment"). Five mutants, each failing a test. Real app: code review 10's script on a fresh copy of the
user's data saves all three refreshes; the 10:1 refusals of BUG-093 and BUG-102 hold through the app's route.
Evidence: `qa/evidence/iter76-bug106-{red,green,mutants,e2e}.txt`
Result: BUG-106 VERIFIED; GATHER-13 → PASS. No P0, P1 or P2 open.
Gates: ruff ✓ mypy ✓ pytest 1108 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(web): only a share split stops a quote refresh
Next: record code review 11 when it reports; until then a discovery unit over the TODO rows, riskiest first (VALID-07,
-10, -11; then MATCH). Fixes since review 11's range (6715f99): 2.

## Iteration 77: 2026-10-20 19:05: discovery
Picked: VALID-07, -10 and -11, the integrity checks, point-in-time and the `/quality` dashboard (no P0-P2 open; the
riskiest TODO rows). CI: bce9244 ✓. Code review 11 is still running.
Did: collected the 126 cached filers offline with bce9244 and ran the quality pass with the user's stored dividends,
triaging every finding against the filings; checked the as-of view (vintage uniqueness, 23,097 answers against SQL
written separately, a restatement by date, point-in-time ratios against the stored ones and by hand) and what it
returns today for each year; compared `/quality` and its API with SQL written separately on a copy of the user's data
and on the fresh collection. As of today the as-of view returns no revenue for 70% of years (a later 10-K's partial
view of a year hides the earlier filings), and 200 stored quarters are a falling year-to-date total read as an
outflow (INTU's Q4 capex; GE's $7.8B Q3 2013 acquisitions).
Evidence: `qa/evidence/iter77-{quality-sweep,falling-ytd,pit,quality-page}.txt`
Result: VALID-07 FAIL→BUG-111 (P2; BUG-112, -114, -115 P3); VALID-10 FAIL→BUG-110 (P1; BUG-113 P3); VALID-11 PASS.
L22 resolved into BUG-110; Q6 notes BLK's new registrant.
Gates: ruff ✓ mypy ✓ pytest 1108 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) chore(qa): discovery VALID-07, -10, -11; the as-of view loses most years' figures
Next: BUG-110 (P1), then BUG-111 (P2); record code review 11 when it reports. Fixes since review 11's range
(6715f99): 2.

## Iteration 78: 2026-10-20 19:24: fix
Picked: BUG-110, the only open P1. CI: 4f768b8 ✓.
Did: TDD (six tests RED: the figures a later filing leaves out came back empty, `carried_from` absent): each figure
of the as-of view is the one last filed on or before the date, with the latest filing's provenance and `carried_from`
naming the earlier filings; the explorer dates a carried figure and the README's SQL reads one figure that way. Seven
mutants, each failing a test. Real data: all 23,097 and 23,079 as-of answers equal an independent reading of the
vintages, nothing an earlier filing reported is empty as of today, point-in-time ROE for 2,074 of 2,318 years (436),
99.4% of 73,531 carried figures equal the annual record; stock-web on a copy of the user's data reads MSFT FY2016's
revenue as filed at each date. The rest opened BUG-116 (P3) and a re-run note on BUG-085 (9 more errors served).
Code review 11 reported (saved as `qa/evidence/review11-report.md`; to be recorded next, claims re-run first).
Evidence: `qa/evidence/iter78-bug110-{red,green,mutants,realdata,e2e}.txt`
Result: BUG-110 VERIFIED; VALID-10 FAIL→BUG-113; BUG-116 opened (P3).
Gates: ruff ✓ mypy ✓ pytest 1114 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(query): the as-of view keeps each figure as last filed
Next: record code review 11 (re-run each claim; I1 and I2 proposed P2), then BUG-111 (P2). Fixes since review 11's
range (6715f99): 3.

## Iteration 79: 2026-10-20 19:34: review
Picked: code review 11's record (8c34a86..6715f99, reported in iteration 78), before the next P2 fix. CI: a399dc0 ✓.
Did: saved the report (`qa/evidence/review11-report.md`) and re-ran its claims on a399dc0 with its own scripts: the
split-day scenario and its control (DDM 418.38 against 41.84 beside the post-split price, the oracle passing it), the
JSON scenario (46 payments, then the error alone), the synthetic revenue and vintage probes, the user's clock (+0700;
50 of 166 Yahoo runs at 14:xx), the stale comments, the oracle's copied rule, and its five meaningful surviving
mutants against the whole suite. Every claim holds; no P0 or P1.
Evidence: `qa/evidence/iter79-review11-rerun.txt`, `review11-report.md`
Result: BUG-117 (P2, I1), BUG-118 (P2, I2), BUG-119-122 (P3: M1+M2, M3, M4+M7, M5) opened; M6 noted on BUG-109.
VAL-09 FAIL→BUG-117, MATCH-05 FAIL→BUG-118, VALID-01 PASS→FAIL→BUG-119.
Gates: ruff ✓ mypy ✓ pytest 1114 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) chore(qa): record code review 11
Next: BUG-111 (P2, the oldest open), then BUG-117 and BUG-118. Fixes since review 11's range (6715f99): 3.

## Iteration 80: 2026-10-20 19:47: fix
Picked: BUG-111, the oldest open P2 (no P0 or P1 open). CI: 9e99a02 ✓.
Did: TDD (two tests RED: INTU's falling nine months gave a $15M Q4, LLY's both-signed year a Q4 of 3,500 against
500; three guards): an outflow's quarter is what the year-to-date total's size grew by, none where it shrinks. Six
mutants, each failing a test. Offline over the 126 cached filers: 200 quarters no longer derived, 54 corrected (GE's
Q4 2016 buybacks $40.7B to $4.4B, CVX's Q4 2010 dividends $9.9B to $1.4B), nothing else; the sweep loses only INTU's
five quarterly-sum findings. Real app: stock-web on that collection shows INTU's Q4 FY2025 capex "—". Two collections
of the same cache also differed in two vintage calendar years: they follow the hash seed (BUG-123, P3, opened).
Evidence: `qa/evidence/iter80-bug111-{red,green,mutants,realdata,e2e}.txt`
Result: BUG-111 VERIFIED; VALID-07 FAIL→BUG-112; BUG-123 opened (P3).
Gates: ruff ✓ mypy ✓ pytest 1119 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(parsers): an outflow's quarter is what its year-to-date total grew by
Next: BUG-117 (P2), then BUG-118; after the next fix, code review 12 (5 fixes since review 11's range, 6715f99).

## Iteration 81: 2026-10-20 20:00: fix
Picked: BUG-117, the older of the two open P2s (no P0 or P1 open). CI: 3e3b721 ✓.
Did: TDD (four tests RED: a run at local 08:00 on a split's day, New York's evening before, dated its payments on
the split's day; end to end the payment read 1.9 against 0.19; one guard): the store dates a run's payments on
Yahoo's calendar, its last bar or the latest split Yahoo lists, whichever is later, and a run with neither the day
before its own. Six mutants, each failing a test. Real app: code review 11's scenario now reads DDM 41.84, median
52.66, upside -47.9% after run 2 (418.38, 80.91, -20.0% before); 11 other scenarios of reviews 10 and 11 unchanged.
Evidence: `qa/evidence/iter81-bug117-{red,green,mutants,e2e}.txt`
Result: BUG-117 VERIFIED; VAL-09 back to FAIL→BUG-050 (P3).
Gates: ruff ✓ mypy ✓ pytest 1123 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(store): a run's dividends are dated on Yahoo's calendar
Next: BUG-118 (P2, the last open). Code review 12 dispatched after this commit (opus, background) over 6715f99..this
commit: 5 fixes since review 11's range.

## Iteration 82: 2026-10-20 20:05: fix
Picked: BUG-118, the last open P2 (no P0 or P1 open). CI: f87638f ✓. Code review 12 is running.
Did: TDD (one test RED: after a run whose dividends' request failed, the file's history became the error alone): the
JSON merge counts a handler's failure alone as nothing the run got, so the section keeps the earlier data, as every
other section a run didn't get does (BUG-018). Three mutants, each failing the test. Real app: code review 11's
scenario keeps FILER.json's 46 payments (0 before). Lead L26 opened: the kept payments carry no served day.
Evidence: `qa/evidence/iter82-bug118-{red,green,mutants,e2e}.txt`
Result: BUG-118 VERIFIED; MATCH-05 back to FAIL→BUG-038 (P3). No P0, P1 or P2 open.
Gates: ruff ✓ mypy ✓ pytest 1124 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(export): a failed dividend request keeps the JSON's dividend history
Next: record code review 12 when it reports; until then discovery over the TODO rows, riskiest first (MATCH-01..04,
-06..08). Fixes since review 12's range (f87638f): 1.

## Iteration 83: 2026-10-20 20:22: discovery
Picked: MATCH-01, -02, -03, -07 and -08, the data-matching rows without the UI (no P0-P2 open). CI: 9144791 ✓. Code
review 12 is running.
Did: on a copy of the user's data with its JSON, and on the golden basket: identity across the store, SEC's
submissions, Yahoo and the JSON; each filer's latest fiscal year against Yahoo's annual statement (SEC side from a
fresh collection with today's parser); Yahoo's market math and our copies of it; sector medians, aggregates and peers
through the app against SQL; near-duplicates after repeated collections. Identity, cross-source fundamentals,
medians and dedup hold. But a fiscal year's first quarter gets no flows until its second 10-Q (61 of 126 latest
quarters empty), `long_term_debt` misses the tags 22 companies use (ORCL's ROIC 88%), and SQLite's EV switches
definition with the kind of run.
Evidence: `qa/evidence/iter83-match-{real,golden}.txt`
Result: MATCH-01, -02, -07, -08 PASS; MATCH-03 FAIL→BUG-125; BUG-124 (P1), BUG-125 (P1), BUG-126 (P2) opened;
leads L27, L28.
Gates: ruff ✓ mypy ✓ pytest 1124 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) chore(qa): discovery MATCH-01, -02, -03, -07, -08; empty first quarters and missing long-term
debt
Next: BUG-124 (P1, the older), then BUG-125, then BUG-126; record code review 12 when it reports. Fixes since review
12's range (f87638f): 1.

## Iteration 84: 2026-10-20 20:45: fix
Picked: BUG-124, the older of the two open P1s. CI: eeb061e ✓. Code review 12 is running.
Did: TDD (four tests RED, three guards): a year's first quarter is read from its own 3-month figure until the second
10-Q, after every ladder and only where the filings hold the quarter; a year still open is labelled the year it starts
(a January filer's first quarter read as the year before), a period a 10-K closes keeps its end's year (NOW's 2011
transition, found when the first cut of the label rule moved it). Ten mutants, each failing a test. Real data: 1,547
quarterly cells filled, nothing emptied, one value moved (MCD's count onto its scale); empty latest quarters 62 to 1;
latest trailing years within 5% of Yahoo's for 96 and 94 of 111 (86 and 67). stock-web: NVDA's trailing year to
2026-04-26 is Yahoo's own $253.49B.
Evidence: `qa/evidence/iter84-bug124-{red,red-labels,red-transition,green,mutants,realdata,e2e}.txt`
Result: BUG-124 VERIFIED; VALID-06 back to FAIL→BUG-096 (P3).
Gates: ruff ✓ mypy ✓ pytest 1131 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(parsers): a year's first quarter comes from its own 10-Q
Next: record code review 12 (reported during this iteration: no P0 or P1, two proposed P2s, one on BUG-111's rule
for acquisitions; saved as `qa/evidence/review12-report.md`, claims to re-run first), then BUG-125 (P1). Fixes since
review 12's range (f87638f): 2.

## Iteration 85: 2026-10-20 20:56: review
Picked: code review 12's record (6715f99..f87638f, reported in iteration 84), before the next fix. CI: eb0aec3 ✓.
Did: re-ran its claims on eb0aec3 with its own scripts: the acquisitions quarters around a negative year-to-date
total (30 at 19 filers; GE's 2013 facts read by hand: capex positive beside acquisitions of -$6.383B, -$6.187B,
+$1.617B), the spin-off refresh against a full collection (1.253 and 1.324), the far-east fallback, the as-of
checks on a fresh collection and the user's copy, the stale docstrings, the 3:2 rule beside the valuation's, and its
six meaningful surviving mutants against the whole suite. Every claim holds; no P0 or P1. BUG-111's GE example was
a real outflow: its entry is corrected.
Evidence: `qa/evidence/iter85-review12-rerun.txt`, `review12-report.md`
Result: BUG-127 (P2, I1), BUG-128 (P2, I2), BUG-129-132 (P3: M1+M7, M2, M3, M4+M5) opened; M6 appended to BUG-121;
corrections on BUG-111 and BUG-117. VALID-06 FAIL→BUG-127, GATHER-13 PASS→FAIL→BUG-128.
Gates: ruff ✓ mypy ✓ pytest 1131 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) chore(qa): record code review 12
Next: BUG-125 (P1), then BUG-126, BUG-127, BUG-128 (P2). Fixes since review 12's range (f87638f): 2.

## Iteration 86: 2026-10-20 21:13: fix
Picked: BUG-125, the only open P1. CI: d56405a ✓.
Did: measured the candidate tags first (their meaning, current or noncurrent, and their days against the balance
sheets), then TDD (seven tests RED, one guard): `long_term_debt` reads after its two tags the noncurrent ones of
filers who file neither, and last the notes payable total; `DebtInstrumentCarryingAmount` left out (one instrument's,
on odd days: it made debt-only quarters that cost BSX and HWM seven trailing years). Five mutants, each failing a
test. Real data: debt filled in 335 years, 1,587 quarters, 1,500 trailing years, 728 vintages, nothing else moved;
VZ's debt/EBITDA 0.39 to 3.32, ORCL's ROIC 88% to 12%; total debt within 25% of Yahoo's for 65 of 109 (52); 20 of the
22 fixed, the rest opened as BUG-133 (P3). stock-web reads VZ's $139.53B.
Evidence: `qa/evidence/iter86-bug125-{red,green,mutants,realdata,e2e}.txt`
Result: BUG-125 VERIFIED; VALID-01 FAIL→BUG-119, MATCH-03 FAIL→BUG-126; BUG-133 opened (P3). No P0 or P1 open.
Gates: ruff ✓ mypy ✓ pytest 1138 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(parsers): long-term debt is read from the tags filers use
Next: BUG-126 (P2, the oldest), then BUG-127, BUG-128. Fixes since review 12's range (f87638f): 3.

## Iteration 87: 2026-10-20 21:27: fix
Picked: BUG-126, the oldest open P2 (no P0 or P1 open). CI: 5d2d996 ✓.
Did: TDD (three tests RED, two guards after the fix): a quote refresh computes the snapshot's EV family as a full
collection does, the calculator on the latest stored year with the quote's market data, where it stored Yahoo's EV
and EV/EBITDA and carried EV/FCF and FCF yield to the new price. Five mutants, each failing a test. Real data: a
refresh at each collection's own market data changed all 127 tickers' EV family before (112 to Yahoo's EV) and none
after. Banks' EV family turned out to come from inputs their sector rules suppress: BUG-134 (P2) opened.
Evidence: `qa/evidence/iter87-bug126-{red,green,mutants,realdata}.txt`
Result: BUG-126 VERIFIED; MATCH-03 FAIL→BUG-134, MATCH-05 FAIL→BUG-038; BUG-134 opened (P2).
Gates: ruff ✓ mypy ✓ pytest 1142 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(store): a quote refresh keeps our enterprise value
Next: BUG-127 (P2, the oldest), then BUG-128 and BUG-134; after the next fix, code review 13 (5 fixes since
review 12's range, f87638f).

## Iteration 88: 2026-10-20 21:57: fix
Picked: BUG-127, the oldest open P2 (no P0 or P1 open). CI: 4c74cbf ✓.
Did: measured the cached companyfacts first (126 of 130 acquisitions rungs below zero are net inflows in filings
that tag their outflows positive; whole years too: 36 at 23 filers stored as outflows), then TDD (four tests RED,
three guards): acquisitions have their own sign rule, as paid, read as filed except where a filing tags most of its
gross outflows negative; one pass per extraction, so years, vintages and quarters agree, and a later filing's flip
is put right by BUG-061's repair. Decided an inflow is stored below zero, not empty, so quarters add up to the year.
Ten mutants, each failing a test (the tie rule pinned by GE's 2016 10-K). Real data: only acquisitions move (36
years, 180 quarters, 361 trailing years, 90 vintages), 744 of 744 four-quarter years add up; stock-web serves WFC's
FY2008 -$11.203B. Notes added to BUG-057 (seen again) and BUG-085 (GE's flip now visible as of 2015).
Evidence: `qa/evidence/iter88-bug127-{red,green,mutants,realdata,e2e}.txt`
Result: BUG-127 VERIFIED; VALID-06 FAIL→BUG-096.
Gates: ruff ✓ mypy ✓ pytest 1149 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(parsers): acquisitions are read as paid, net of the cash acquired
Next: code review 13 (5 fixes since review 12's range, f87638f: 9144791, eb0aec3, 5d2d996, 4c74cbf and this
commit); then BUG-128 (P2, the oldest) and BUG-134.

## Iteration 89: 2026-10-20 22:21: fix
Picked: BUG-128, the oldest open P2 (no P0 or P1 open). Code review 13 (f87638f..ef7cc76, five fixes) dispatched to an
opus reviewer, running in the background. CI: ef7cc76 ✓.
Did: of the entry's two fixes, a tolerance can't serve both the valuations' +-0.5% and BUG-106 (SCCO's quarterly
1.005-1.01 refused again), so a refresh after a stock dividend or a spin-off factor the stored valuations aren't on
stores Yahoo's split history with the price and the job values the ticker on it (never-fail); share splits and
factors of 3:2 or more still refuse it, and an ordinary refresh writes only the snapshot (GATHER-13). TDD (four tests
RED, three guards); eight mutants, each failing a test. Code review 12's fake market through the web app's refresh
route: GE's 1.253, T's 1.324, SPGI's 1.057 and SCCO's 1.01 read the full collection's DDM, multiples band and upside
(-39.2% where it read -34.8%); a 2:1 split still refused. A copy of the user's data: nothing new for all 127 tickers.
Evidence: `qa/evidence/iter89-bug128-{red,green,mutants,e2e,realdata}.txt`
Result: BUG-128 VERIFIED; GATHER-13 PASS; a correction on BUG-106.
Gates: ruff ✓ mypy ✓ pytest 1156 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(web): a refresh after a price factor values the ticker on it
Next: record code review 13 when it reports (its claims re-run first), then BUG-134 (P2, the last open one). Fixes
since review 13's range (ef7cc76): 1.

## Iteration 90: 2026-10-20 22:33: fix
Picked: BUG-134, the last open P2 (code review 13 still running). CI: 8a90337 ✓.
Did: TDD (three tests RED, two guards): a ratio built on a suppressed figure goes with it: a bank's whole EV family,
an insurer's EV/EBITDA, a REIT's EV/FCF and FCF yield; suppression nulls only the keys a dict holds, so the yearly
metrics (no price) gain no EV keys. No valuation model reads them. Eight mutants, each failing a test. Real data: a
refresh of every ticker on copies of the user's data empties 74 cells (banks x 4, insurers' EV/EBITDA, REITs' FCF
pair) and leaves the other 434 identical; stock-web shows JPM's EV/EBITDA as 12.6x before, a dash after.
Evidence: `qa/evidence/iter90-bug134-{red,green,mutants,realdata,e2e}.txt`
Result: BUG-134 VERIFIED; MATCH-03 FAIL→BUG-133. No P0, P1 or P2 open.
Gates: ruff ✓ mypy ✓ pytest 1161 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(parsers): a sector's EV ratios go with the figures they're built on
Next: record code review 13 when it reports (its claims re-run first); otherwise discovery (TODO rows, VAL first).
Fixes since review 13's range (ef7cc76): 2.

## Iteration 91: 2026-10-20 22:46: discovery
Picked: MATCH-04 and MATCH-06, the riskiest TODO rows (VAL and VALID are done; no P0-P2 open). Code review 13 still
running. CI: ff5da71 ✓.
Did: MATCH-04 (price history) dispatched to a worker, still running. MATCH-06 inline: each golden ticker's DES, STAT,
FA statement tables, VAL and screener row rendered in-process over copies of the user's data and the golden basket,
every displayed value read back (number, unit, sign, rounding) and compared with the DB value it shows, by its
meaning rather than the code's format: 28,491 and 27,073 values equal; Debt/Equity is Yahoo's percent shown and
screened as a multiple; counts carry a $; two sign placements; trillions read as billions.
Evidence: `qa/evidence/iter91-match06-{real,golden,extra}.txt`
Result: MATCH-06 FAIL→BUG-135 (P1); BUG-136 (P2), BUG-137 and BUG-138 (P3) opened. MATCH-04 pending.
Gates: ruff ✓ mypy ✓ pytest 1161 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) chore(qa): discovery MATCH-06; debt/equity's units and share counts in dollars
Next: record MATCH-04 and code review 13 when they report (claims re-run first); then BUG-135 (P1), BUG-136 (P2).
Fixes since review 13's range (ef7cc76): 2.

## Iteration 92: 2026-10-20 23:02: fix
Picked: BUG-135, the only open P1. CI: 3f55659 ✓. Code review 13 reported during the iteration (saved as
`qa/evidence/review13-report.md`); MATCH-04 still with its worker.
Did: kept Yahoo's percent rather than converting it (the exports and the guide carry it as one, and the screener
compares stored figures as typed): STAT and the screener's kind map show it as a percent ("78.4%"), the filter is
labelled "Debt / equity (%)", the field, README and guide say so, and the guide's normalize-if-over-10 step, which
read NVDA's 6.6% as 6.6x, divides by 100. TDD (three tests RED); five mutants, four failing a test, one unreachable.
MATCH-06's sweep: the Debt/Equity mismatches (13 and 15) gone, nothing else moved; stock-web: AAPL 78.4%.
Evidence: `qa/evidence/iter92-bug135-{red,green,mutants,realdata,e2e}.txt`, `review13-report.md`
Result: BUG-135 VERIFIED; MATCH-06 FAIL→BUG-136.
Gates: ruff ✓ mypy ✓ pytest 1164 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(web): debt/equity reads as the percent Yahoo gives
Next: record code review 13 (no P0; C1 P1: seven companies' latest cash unread; I1 P2: BUG-127's shrinking
acquisitions totals stored as quarters; I2, I3 P2: total debt double counts; M1-M7 P3), its claims re-run first;
then MATCH-04 when its worker reports. Fixes since review 13's range (ef7cc76): 3.

## Iteration 93: 2026-10-20 23:10: review
Picked: code review 13's record (f87638f..ef7cc76, reported in iteration 92), before the next fix. CI: 8d68d47 ✓.
Did: re-ran its claims at HEAD with its own scripts on fresh copies: the seven companies' cash tags and their net debt
with and without it, and the user's copy (each latest EV = market cap + total debt); the 146 acquisitions quarters below
zero (JNJ's latest -$17.237B); BA's, T's and UNP's debt tags against the stored figures; CVX's total debt by year;
the commercial paper counted twice; the trailing-year span case; two surviving mutants. Every claim holds; no P0. No
valuation model reads net debt, cash or acquisitions.
Evidence: `qa/evidence/iter93-review13-rerun.txt`, `review13-report.md`
Result: BUG-139 (P1, C1), BUG-140, BUG-141, BUG-142 (P2: I1, I2, I3), BUG-143 to BUG-148 (P3: M1 to M6) opened; notes
on BUG-085 (M7), BUG-125 (two counts corrected), BUG-134 (scope). VALID-01 FAIL→BUG-139, VALID-06 FAIL→BUG-140,
MATCH-03 FAIL→BUG-139, VALID-03's note corrected.
Gates: ruff ✓ mypy ✓ pytest 1164 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) chore(qa): record code review 13
Next: BUG-139 (P1), then BUG-136, BUG-140, BUG-141, BUG-142 (P2); MATCH-04 when its worker reports. Fixes since
review 13's range (ef7cc76): 3.

## Iteration 94: 2026-10-20 23:31: fix
Picked: BUG-139, the only open P1. CI: e74e96b ✓. MATCH-04's worker reported during the iteration (saved as
`qa/evidence/iter91-match04-report.md`).
Did: measured the restricted-cash total against the cash line first (a median 0.3% above it where both are tagged),
then TDD (three tests RED, one guard): cash reads it last, on dates its filing tags its balance sheet's total. Two
first cuts were wider: on every date, a cash flow statement's earlier years made cash-only years and changed 152
years' as-of cash by 10% or more (PH's FY2022 to $6.648B); on dates with Assets, a note's total let some back in.
Seven mutants, each failing a test. Real data: cash filled in 105 years at 20 filers, net debt moved in 43, nothing
else, valuations identical; GE's FY2025 net debt $22.16B to $9.76B, GEV's ROIC 58.0%; stock-web shows them.
Evidence: `qa/evidence/iter94-bug139-{red,green,mutants,realdata,e2e}.txt`, `iter91-match04-report.md`
Result: BUG-139 VERIFIED; VALID-01 and MATCH-03 FAIL→BUG-141.
Gates: ruff ✓ mypy ✓ pytest 1168 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(parsers): cash is read where a balance sheet tags only its total with restricted cash
Next: record MATCH-04 (its claims re-run first); then BUG-136, BUG-140, BUG-141, BUG-142 (P2). Fixes since review
13's range (ef7cc76): 4.

## Iteration 95: 2026-10-20 23:36: discovery
Picked: MATCH-04's record (a worker's sweep dispatched in iteration 91, reported in iteration 94), no P0 or P1
open. CI: e03ffe1 ✓.
Did: re-ran its claims at HEAD on fresh copies through the web app in-process: DHR's 2016 spin-off bars (42.01 to
67.73, a factor and a same-day "dividend"), KO's doubled 2001 payments, the overlay's two first bars (1980 and 1927,
each at 0%), HP's 5Y and MAX tables against the CSV they link (1,254 against 262 rows; 11,555 against 551), the
stale-database empty state (1M: "No price history collected." beside 11,502 bars), fmt_money's "$1000.00M", and the
directories a client session makes. Every claim holds.
Evidence: `qa/evidence/iter91-match04-report.md`, `iter95-match04-rerun.txt`
Result: MATCH-04 FAIL→BUG-149; BUG-149, BUG-150, BUG-151 (P2) and BUG-152 to BUG-158 (P3) opened; BUG-138 extended.
Gates: ruff ✓ mypy ✓ pytest 1168 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) chore(qa): discovery MATCH-04; the overlay's base, HP's CSV, stale ranges
Next: BUG-136 (P2, the oldest open), then BUG-140, BUG-141, BUG-142, BUG-149, BUG-150, BUG-151. Fixes since review
13's range (ef7cc76): 4.

## Iteration 96: 2026-10-20 23:47: fix
Picked: BUG-136, the oldest open P2 (no P0 or P1 open). CI: 96374fa ✓.
Did: TDD (three tests RED): a count formatter, fmt_money's B/M/K without the currency (the two share the suffixes),
for every count the app showed as money: DES's volumes, STAT's three share counts, the statements' shares, the HP
table's volume, and the holders' and insiders' shares (two more than MATCH-06 named). Eight mutants, each failing a
test. MATCH-06's sweep: the 1,140 and 1,026 dollar-signed counts gone, every value equal on both copies; stock-web:
AAPL's 14.59B shares, 18.56M volume, Blackrock's 1.14B beside $350.76B.
Evidence: `qa/evidence/iter96-bug136-{red,green,mutants,realdata,e2e}.txt`
Result: BUG-136 VERIFIED; MATCH-06 FAIL→BUG-137.
Gates: ruff ✓ mypy ✓ pytest 1171 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(web): share counts and volume read without a dollar sign
Next: code review 14 (5 fixes since review 13's range, ef7cc76: 8a90337, ff5da71, 8d68d47, e03ffe1 and this
commit); then BUG-140, BUG-141, BUG-142, BUG-149, BUG-150, BUG-151 (P2).

## Iteration 97: 2026-10-20 23:55: fix
Picked: BUG-140, the oldest open P2 (no P0 or P1 open). Code review 14 (ef7cc76..16f3005, five fixes) dispatched to
an opus reviewer, running in the background. CI: 16f3005 ✓.
Did: read the 95 shrinking acquisitions totals' falls first (12 under half: collapses to about zero and restated
years; the next at 0.62; most of the rest small true-ups at 0.88 or more), then TDD (one test RED, one guard): a
total of payments that falls by half or more gives no quarter, as BUG-111 left it, while a total below zero stays an
inflow and a smaller fall a true-up. Five mutants, each failing a test. Real data: only acquisitions move, 11 quarters
emptied (JNJ's -$17.237B, GE's -$3.331B) and 23 trailing years over them; stock-web keeps BUG-127's COP and GE cases.
Evidence: `qa/evidence/iter97-bug140-{red,green,mutants,realdata,e2e}.txt`
Result: BUG-140 VERIFIED; VALID-06 FAIL→BUG-096.
Gates: ruff ✓ mypy ✓ pytest 1173 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(parsers): an acquisitions total that falls by half is two bases, not a quarter
Next: record code review 14 when it reports (its claims re-run first); then BUG-141, BUG-142, BUG-149, BUG-150,
BUG-151 (P2). Fixes since review 14's range (16f3005): 1.

## Iteration 98: 2026-10-21 00:44: fix
Picked: BUG-141, the oldest open P2 (no P0 or P1 open). Code review 14 (ef7cc76..16f3005) reported during the
iteration; its report is saved (`qa/evidence/review14-report.md`) and is recorded next iteration, its claims re-run
first. CI: 2bc0065 ✓.
Did: measured candidate rules over the 128 cached filers before the test (`qa/evidence/iter98-bug141-realdata.txt`):
the plain reorder the review proposed loses the current maturities in 44 years at 14 filers (ABBV, ETN, RTX, LOW);
summing each filing's short-term borrowings and maturities moves 230 years at 40 filers but counts IBM's twice,
whose balance-sheet short-term debt holds them. So a filing's LongTermDebt gives way to its noncurrent figure only
where its current debt holds the maturities (DebtCurrent, or the maturities, above zero; borrowings on the same
line) or the total is below that figure, a note's narrower one. TDD (six tests RED, four guard cases); seven
mutants, each failing a test. Real data: only long-term debt moves, total debt in 54 years at 18 filers (BA's
FY2025 $62.31B to $54.10B; T, TMO, GE, IBM's FY2009; ORCL's FY2022 and MU read their balance sheets'); stock-web
serves BA's $54.10B and keeps ABBV's and GOOGL's FY2021 totals. Opened BUG-159 (the maturities beside short-term
borrowings: the sum's 230 years, IBM's line the open question); BUG-029 upgraded to P2 (this iteration's own
prototypes kept 74 cells a newer parse left empty); BUG-142 notes CVX's FY2019-21, where its double count now
shows in full. README: the debt rule.
Evidence: `qa/evidence/iter98-bug141-{red,green,mutants,realdata,e2e}.txt`, `qa/evidence/review14-report.md`
Result: BUG-141 VERIFIED; BUG-159 OPEN (P2); BUG-029 P2; VALID-01 FAIL→BUG-159, MATCH-03 FAIL→BUG-142.
Gates: ruff ✓ mypy ✓ pytest 1183 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(parsers): a debt total gives way where current debt holds its maturities
Next: record code review 14 (its claims re-run first: I1 a factor refresh's DDM without the payments since the
collection, I2 note cash components ahead of the restricted total, M1-M6); then the P2s oldest first: BUG-029,
BUG-142, BUG-149, BUG-150, BUG-151, BUG-159. Fixes since review 14's range (16f3005): 2.

## Iteration 99: 2026-10-21 01:03: review
Picked: code review 14's record (ef7cc76..16f3005, reported in iteration 98), before the next fix. CI: f2271db ✓.
Did: re-ran its claims at f2271db (a git archive) with its own scripts on fresh copies: the refresh scenarios after a
payment (GE-like DDM 252.46 against 337.97, SCCO-like -51.54% against -47.94%) and on the user's copy with f2271db's
valuations (SCCO's DDM $53.63 against $68.16, HON's median $59.85 against $74.75); PG's, BRK-B's and AXP's cash
components and the reordered tag's effect (exactly 11 years, 49 quarters, PG's FY2025 net debt $30.32B to $29.06B);
the five surviving mutants, each through the whole suite (1,183 passed) and three on real output (DDM 418.38 and the
band 983.37 unrebased; the quarterly filter, which since BUG-141 also undoes 155 quarterly long-term debt cells); the
locked refresh, the screener's units, the stale unmapped row, diagnose's dollars, the docstring, BUG-134's 74 cells
(66 and 8) and the as-of cash (2 to 6). Every claim holds; no P0 or P1. One baseline differed: the user's stored
valuations are 2026-08-04's code, so KO's and GE's DDM matched review 14 only after recomputing with f2271db's engine.
Evidence: `qa/evidence/iter99-review14-rerun.txt`, `review14-report.md`
Result: BUG-160, BUG-161 (P2: I1, I2) and BUG-162 to BUG-167 (P3: M1 to M6) opened; notes on BUG-128 (I1), BUG-134,
BUG-139 and BUG-116 (M6). GATHER-13 PASS→FAIL→BUG-160; VALID-01's note adds BUG-161.
Gates: ruff ✓ mypy ✓ pytest 1183 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) chore(qa): record code review 14
Next: the P2s oldest first: BUG-029, BUG-142, BUG-149, BUG-150, BUG-151, BUG-159, BUG-160, BUG-161. Fixes since review
14's range (16f3005): 2 (BUG-140, BUG-141); review 15 after three more.

## Iteration 100: 2026-10-21 10:06: fix (the user's request)
Picked: BUG-029, at the user's request ("fix BUG-029 and re-run the update"), after their database's live update
earlier today (127 tickers, 0 errors; 84 quarters and 12 fiscal years added; backup taken first) kept 500 cells the
current parse leaves empty (`qa/evidence/update-20261021.txt`). The loop's own state file was gone by then.
Did: measured the plain rewrite's risk first: XOM's ticker now reads a new registrant with 10-Qs only, whose parse
would clear 143 of the predecessor's figures; so a run rewrites every column of the periods it gives only when it
parsed an annual record, and otherwise only adds. TDD (one test RED, one guard); six mutants, each failing a test.
A copy of the user's database re-collected offline with the fix: exactly the 500 cleared, nothing else. Then, with a
second backup, the user's database re-collected live (127 tickers, 0 errors, 804 s): the same 500 cleared, XOM and
SPCX untouched, none left beside a fresh parse; 8 rows of periods the parse no longer gives stay (BUG-168).
Evidence: `qa/evidence/bug029-{red,green,mutants,realdata}.txt`, `qa/evidence/update-20261021.txt`
Result: BUG-029 VERIFIED; BUG-168 OPEN (P3); Q6 noted (decide before XOM's holding company files a 10-K).
Gates: ruff ✓ mypy ✓ pytest 1185 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) fix(store): a re-collection clears what its parse leaves empty
Next: the P2s oldest first: BUG-142, BUG-149, BUG-150, BUG-151, BUG-159, BUG-160, BUG-161. Fixes since review 14's
range (16f3005): 3 (BUG-140, BUG-141, BUG-029).

## Iteration 101: 2026-10-21 10:26: decision (the user's)
Picked: Q6, which the user decided ("XOM keep Exxon Mobil Corp history"): option (a), an explicit successor map.
Did: `sec_handler.PREDECESSOR_CIKS` (2115436 to 34088) and `merge_company_facts`; `fetch_all` reads both filers'
company facts, and the run notes it. TDD (four tests RED, one guard: a filer without a predecessor reads its own
filings only); six mutants, each failing a test. The real filings merged give Exxon Mobil Corp's 20 years cell for
cell and 77 quarters to 2026-06-30, with all 143 figures the holding company's quarters lack. A backup, then XOM
re-collected live (0 errors): the note recorded, its history whole, its rows re-parsed with today's rules for the
first time since August (long-term debt in 12 years; share counts of 0 corrected), the valuation unchanged.
Evidence: `qa/evidence/q6-{red,green,mutants,realdata,live}.txt`
Result: Q6 decided and VERIFIED; MATCH-01's and VALID-01's notes updated.
Gates: ruff ✓ mypy ✓ pytest 1190 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) feat(sec): XOM reads its predecessor's filings and keeps Exxon Mobil Corp's history
Next: BLK's predecessor, if the user wants it; the P2s oldest first: BUG-142, BUG-149, BUG-150, BUG-151, BUG-159,
BUG-160, BUG-161. Fixes since review 14's range (16f3005): 4 (BUG-140, BUG-141, BUG-029, Q6).

## Iteration 102: 2026-10-21 10:40: decision (the user's)
Picked: BLK's predecessor, at the user's request ("yes add BLK too"), as Q6 decided for XOM.
Did: SEC's own records first: BLK's predecessor is CIK 1364742 (the old BlackRock, now BlackRock Finance, Inc.),
whose facts stop at 2024-08-06, before BlackRock, Inc.'s first report; but Exxon Mobil Corp files on as a subsidiary
(a 10-Q listed on 2026-08-03), so a predecessor's facts now count only up to the successor's first annual or
quarterly report. TDD (two tests RED, two edges pinned); four mutants, each failing a test. Real filings: BLK's
record 5 years to 20, the added 15 equal BlackRock Finance's own cell for cell; XOM's unchanged. A backup, then BLK
and XOM re-collected live (0 errors): BLK's history whole (20 years, 75 quarters), its median unchanged; XOM
unchanged in every stored cell.
Evidence: `qa/evidence/blk-{red,green,mutants,realdata,live}.txt`
Result: Q6 extended to BLK; MATCH-01's note updated.
Gates: ruff ✓ mypy ✓ pytest 1193 passed, 1 skipped (1 known warning) | CI: pending for this push
Commit: (this commit) feat(sec): BLK reads the old BlackRock's filings, a predecessor's counted up to the successor's first report
Next: the P2s oldest first: BUG-142, BUG-149, BUG-150, BUG-151, BUG-159, BUG-160, BUG-161. Fixes since review 14's
range (16f3005): 5 (BUG-140, BUG-141, BUG-029, Q6, BLK): code review 15 due.

## Iteration 103: 2026-10-21 22:38: review (code review 15, run by the build loop)
Picked: code review 15, due after five fixes since review 14's range (16f3005). The build loop's milestone close
M1-9 ran it over 16f3005..a3c8a77: the QA fixes since review 14 (BUG-140, BUG-141, BUG-029, Q6, BLK), with M0 and M1.
Did: an opus reviewer, read-only, in six passes; its report is `qa/evidence/review15-report.md`. It found one
Critical issue: C1, split seams more than 120 days before their split never folded (NFLX 10x off, PANW 2x). It found
three Important ones: I1, stock-paid mergers folded as splits; I2, a price-less latest snapshot switching off the
share guard; I3, an oracle blind to seams. It also found six Minor ones, M1 to M6. The build loop fixed C1 and I1 to I3,
each test-first and each checked on real copies: BUG-174 (7189bf7, 61181e7), BUG-176 (0ffde44), BUG-175 (5efe18e),
BUG-177 (e226b31). Then the user's DB was backed up and backfilled offline (build iteration 20).
Evidence: `qa/evidence/review15-report.md`, `qa/evidence/review15-*.txt`, `qa/evidence/m1-9-live-*.txt`
Result: BUG-174 (P1), BUG-175, BUG-176 and BUG-177 VERIFIED. Still open: BUG-179 (P2, from M2); BUG-178 and
BUG-180 to BUG-183 (P3, from M1 and M3 to M6); BUG-184 (P3, found while fixing I1).
Gates: ruff ✓ mypy ✓ pytest 1357 passed, 1 skipped, 1 warning | CI: no PR (Q10)
Commit: (this commit) chore(build): close M1, with the user's DB backed up and backfilled
Next: the P2s oldest first: BUG-142, BUG-149, BUG-150, BUG-151, BUG-159, BUG-160, BUG-161, BUG-179. Code review 16
(M2's close) covers the next range.

## Iteration 104: 2026-10-25 21:50: fix (BUG-142, BUG-143), after the build loop
Picked: after the build loop closed (milestones 0-5, `qa/BUILD.md`), the user asked to clear the scratch folder and
do what came next. %LOCALAPPDATA%\stockdb-qa (58.9 GB) was deleted. The user's DB was backed up
(%LOCALAPPDATA%\stockdb-backups\2026-10-25-c) and given its first `stock-data refresh` (`qa/evidence/refresh-live-*`):
- every step ok, exit 0, in 54 minutes;
- 502 quotes, every company's bars to 2026-10-23, the 19 companies with a new 10-Q collected in full;
- 104,255 Form 4 filings and 248 13F filings re-read, the market data, the recomputation.
Then the oldest open P2s, BUG-142 with its BUG-143.
Did: an opus investigation (read-only, all 502 companies' cached facts, `qa/evidence/bug142-investigation.txt`):
- CVX's DebtCurrent is the short-term debt before a refinancing it tags; ShortTermBorrowings is the balance sheet's.
- The bug's suggested rule would have cut $83.1B of right current debt at 17 other filers.
- The paper is held by the short-term total the record reads on its date.
An opus worker built the fix test-first (RED: 11 failed, 8 guards passed; 15 mutants, each killed, re-run by me). On
two copies of the refreshed DB, re-collected offline from the cache with HEAD's code and with the fix, then
recomputed:
- total debt falls in 403 annual years at 84 filers and rises in none;
- valuations and valuation_summary are identical, as the five models read no debt;
- debt ratios, scores, ranks, EPV and the history move.
Evidence: `qa/evidence/bug142-{investigation,red,green,mutants,mutants-mine,gates,gates-mine,realdata,done}.txt`
Result: BUG-142 and BUG-143 VERIFIED. New: BUG-253 to BUG-255 (P3, residual debt double counts). The user's stored
figures change at each company's next collection.
Gates: ruff ✓ mypy ✓ pytest 2412 passed, 1 skipped, 1 warning | CI: no PR (Q10)
Commit: (this commit) fix(parsers): short-term debt before a refinancing, and commercial paper a short-term total holds, counted once (BUG-142, BUG-143)
Next: BUG-149, BUG-150, BUG-151 (the price chart and history tabs), then BUG-159, oldest first.

## Iteration 105: 2026-10-25 22:27: fix (BUG-149)
Picked: the oldest open P2 after BUG-142, BUG-149 (the GP compare chart's ^GSPC overlay).
Did: an opus worker fixed `compare_bars` test-first.
- Every series is rebased on the first date they all share, from its first bar on or after it (RED: 8 failed, 1 guard
  passed).
- One existing test's expectation changed: its fixture's AAA and ^GSPC share no date, so AAA is now empty.
- Real data on a copy: every point equals the copy's closes over the shared start's (difference 0.0). AAPL at MAX
  from 1980-12-12 shows ^GSPC +5,799%, where it read +43,069%.
- 9 mutants, each killed (re-run by me).
- BUG-239 closed as BUG-158's duplicate.
Evidence: `qa/evidence/bug149-{red,green,mutants,mutants-mine,mutants-detail,realdata,gates,gates-mine,done}.txt`
Result: BUG-149 VERIFIED. (A stock-web server, started by the user at 22:17, read the real DB meanwhile; nothing here
wrote to it.)
Gates: ruff ✓ mypy ✓ pytest 2420 passed, 1 skipped, 1 warning | CI: no PR (Q10)
Commit: (this commit) fix(web): the compare chart rebases every line on the first date they share (BUG-149)
Next: BUG-150 (the HP tab's CSV link), then BUG-151.

## Iteration 106: 2026-10-25 22:38: fix (BUG-150)
Picked: the oldest open P2, BUG-150 (HP's Download CSV).
Did, inline (a one-line fix):
- a test that the CSV the HP tab links has exactly the table's dates at 1M, 1Y, 5Y and MAX. RED on the old link: 5Y
  and MAX failed on weekly and monthly dates, 1Y passed.
- the link asks for `interval=1d`. GREEN.
- 3 mutants killed. The one that drops `range=` first survived, so the 1M case was added: the CSV's own default is 1Y.
- On a copy of the user's DB, AAPL's table and CSV agree at every range (11,559 rows at MAX).
Evidence: `qa/evidence/bug150-{red,green,mutants,realdata,gates}.txt`
Result: BUG-150 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2424 passed, 1 skipped, 1 warning | CI: no PR (Q10)
Commit: (this commit) fix(web): the HP tab's Download CSV is the daily table it sits under (BUG-150)
Next: BUG-151 (short ranges anchored on today, not the last bar).

## Iteration 107: 2026-10-25 23:10: fix (BUG-151)
Picked: the oldest open P2, BUG-151 (short ranges anchored on today).
Did: an opus worker made every range resolver's caller count back from min(today, the ticker's last bar), test-first.
- The callers: the bars API, the indicators bundle, compare-bars on the primary's bars, the bars CSV and the HP tab.
- RED: 43 of 106 new cases failed: empty 1M ranges, short 3M and 6M, next-year YTD, a false "No price history
  collected.".
- One BUG-149 guard was re-set so that its last bar is its pinned today, which keeps what it guards.
- 14 mutants, each killed (re-run by me).
- On a copy of the user's DB with today two months past the last bar, AAPL's 1M has 23 rows to 2026-10-23 in all
  five views; it had 0 for every company.
- BUG-157's repro (an empty compare overlay at 1M) went with it; its own P3 (a message instead of a blank figure)
  stays open.
Evidence: `qa/evidence/bug151-{red,green,mutants,mutants-mine,realdata,gates,gates-mine,done}.txt`
Result: BUG-151 VERIFIED. Five fixes since code review 19 (BUG-142, BUG-143, BUG-149, BUG-150, BUG-151): code review
20 is due.
Gates: ruff ✓ mypy ✓ pytest 2530 passed, 1 skipped, 1 warning | CI: no PR (Q10)
Commit: (this commit) fix(web): ranges count back from the ticker's last bar, not from today (BUG-151)
Next: code review 20 (4abe6d7..HEAD), then BUG-159 (its investigation is under way).

## Iteration 108: 2026-10-25 23:50: review (code review 20)
Picked: code review 20, due after five fixes since review 19 (BUG-142, BUG-143, BUG-149, BUG-150, BUG-151:
4abe6d7..ca027c7).
Did: an opus reviewer, read-only, in two passes (`qa/evidence/review20.txt`).
- Its scope: a re-parse of all 502 cached filers with both commits; the as-of view replayed on every filing day; the
  five price views on a copy at two clocks; boundary mutants.
- No Critical. One Important, I-1: BUG-143's set-aside judges per-filing vintages by later filings, a point-in-time
  regression. KO FY2019 as of 2020-06-30 lost 24% of its total debt; 19 vintages at 12 filers are affected, against
  1,512 as-of windows the fix moved toward their filings' figures. Recorded as BUG-256 (P2), with M-3's untested
  boundaries in its fix list.
- The minors: M-1, BUG-159's unmasking is wider (its note extended); M-2, year-end quarterly checkpoints, BUG-257
  (P3); M-4, BUG-157's repro stale (to update when it is fixed).
- The web commits (BUG-149, -150, -151) pass as they stand.
Evidence: `qa/evidence/review20.txt` (scratch: %LOCALAPPDATA%\stockdb-qa\review20\)
Result: BUG-256 and BUG-257 opened.
Gates: ruff ✓ mypy ✓ pytest 2530 passed, 1 skipped (the reviewer's run at ca027c7) | CI: no PR (Q10)
Commit: (this commit) chore(qa): record code review 20
Next: BUG-256 (a regression of our own, so before BUG-159), then BUG-159 on top of it.

## Iteration 109: 2026-10-26 02:51: fix (BUG-256, BUG-257)
Picked: BUG-256, a regression of b49ee34 that review 20 found, before the older P2s; BUG-257 shares its cause.
Did: an opus worker made each record judge a commercial paper fact by the short-term figure it reads, and keep a held
paper as 0.0, test-first:
- the annual record by the annual reports, as b49ee34 did;
- a quarterly checkpoint by its 10-Qs and 10-Ks;
- a vintage by its own filing, with two rules the as-of carry needs, measured before building.
RED: 8 failed, 135 passed. 13 new mutants and BUG-142's 15 (reshaped), each killed, re-run by me.
Real data:
- all 502 re-parsed, and review 20's as-of replay re-run: the 1,512 improved windows kept, the 25 worsened back;
- no annual total moved; the 11 checkpoints count their paper once;
- valuations identical on two DB copies.
Three vintage rows (BEN FY2011, QCOM FY2015, WEC FY2017) keep 0.0 by design, since the as-of view reads them right.
The session scratchpad was emptied around 02:00 by the Temp cleanup, mid-run. The worker rebuilt mutants.py, and the
tools now live in %LOCALAPPDATA%\stockdb-qa\tools.
Evidence: `qa/evidence/bug256-{red,green,mutants,mutants-mine,gates,gates-mine,realdata,done}.txt`,
`bug142-mutants-rerun{,-mine}.txt`
Result: BUG-256 and BUG-257 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2542 passed, 1 skipped, 1 warning | CI: no PR (Q10)
Commit: (this commit) fix(parsers): each record judges commercial paper by the short-term figure it reads (BUG-256, BUG-257)
Next: BUG-160 measured (a decision for the user, with a daily face of its own), then BUG-159 on top of this change.

## Iteration 110: 2026-10-26 02:55: investigation (BUG-160)
Picked: BUG-160, the next open P2 outside the parser (BUG-256's worker was editing it). Its fix moves medians, which
is the user's call, so the investigation measured it rather than applied it.
Did: an opus investigation (read-only, from a git-archive export; `qa/evidence/bug160-investigation.txt`).
- The bug is wider than filed: `stock-data refresh`'s recompute revalues every company on a DDM year missing the
  payments since its last full collection, factor or not.
- The 2026-10-25 refresh of the user's DB left CVS's and LOW's DDM low already; their verdicts are unchanged.
- Daily runs would make it drift: 18 medians and 2 verdicts wrong after 17 days, 117 and 18 after 81.
- Option A' (every saved refresh stores Yahoo's dividends from the request that serves the splits) matches a full
  collection in every measured case.
Evidence: `qa/evidence/bug160-investigation.txt` (scratch: %LOCALAPPDATA%\stockdb-qa\bug160\)
Result: BUG-160 to NEEDS-USER; BUG-258 (P1, the daily face) opened as NEEDS-USER; A' recommended for both.
Gates: ruff ✓ mypy ✓ pytest 2542 passed, 1 skipped (iteration 109's run; the code is unchanged) | CI: no PR (Q10)
Commit: (this commit) chore(qa): BUG-160 measured; its daily face is BUG-258, both for the user
Next: BUG-159 (its fix built on BUG-256's views).

## Iteration 111: 2026-10-26 03:52: fix (BUG-159)
Picked: BUG-159, the oldest open P2 (current maturities beside short-term borrowings in no debt field), unmasked
further by BUG-143's fix.
Did:
- an opus investigation (read-only, all 502 companies' cached facts, `qa/evidence/bug159-investigation.txt`)
  measured a rule and each of its parts against the filers' own totals and their balance sheets' line sums;
- an opus worker built it on BUG-256's views, test-first (RED: 11 failed);
- the rule: borrowings plus maturities where a filing shows both apart, unless the borrowings hold them (IBM);
  maturities tagged with leases read; BUG-141 counting them;
- short_term_debt left out of the integrity check's outlier test, since real maturities come and go;
- 18 mutants, and the earlier debt fixes' 13 and 16, each killed (re-run by me).
Real data: total debt changes in 1,353 annual years at 155 filers; 222 move to the filer's own total (VZ FY2023
$150.67B) and 13 away, each explained; valuations identical on two DB copies.
Evidence: `qa/evidence/bug159-{investigation,red,green,mutants,gates,gates-mine,realdata,done}.txt`,
`bug256-mutants-rerun*.txt`, `bug142-mutants-rerun2*.txt`
Result: BUG-159 VERIFIED; its residuals are BUG-259 (P3). Three fixes since code review 20 (BUG-256, BUG-257,
BUG-159).
Gates: ruff ✓ mypy ✓ pytest 2561 passed, 1 skipped, 1 warning | CI: no PR (Q10)
Commit: (this commit) fix(parsers): short-term debt counts the current maturities beside the borrowings (BUG-159)
Next: the open P2s oldest first: BUG-161 (cash), BUG-170 (D&A), BUG-171 (quarterly long-term debt).

## Iteration 112: 2026-10-26 05:16: fix (BUG-161)
Picked: BUG-161, the oldest open P2 (a note's cash equivalents outranking the balance sheet's total).
Did: an opus worker censused every balance-sheet date of the 502's filings against an asset-side decomposition.
- The entry's one-line reorder is wrong for ICE, whose 10-Ks tag the cash line as the equivalents beside a total
  with restricted cash and clearing margin deposits.
- The rule: the total before the equivalents, except where a filing's total is its equivalents plus restricted cash
  or deposits it tags.
- Built test-first (RED: PG, BRK-B, AXP; the reorder alone then fails ICE's guards).
- 9 mutants, and BUG-159's 18, BUG-256's 13 and BUG-142's 16 (reshaped), each killed (re-run by me).
- Real data: cash changes in 26 years at 6 filers, none away from the balance sheet; ICE unchanged; valuations
  identical on two DB copies.
Evidence: `qa/evidence/bug161-{red,green,mutants,gates,gates-mine,realdata,done}.txt`
Result: BUG-161 VERIFIED; residuals BUG-260 (P2, Cash a component at CF and TGT) and BUG-261 (P3, AXP's tag). Four
fixes since code review 20 (BUG-256, -257, -159, -161).
Gates: ruff ✓ mypy ✓ pytest 2570 passed, 1 skipped, 1 warning | CI: no PR (Q10)
Commit: (this commit) fix(parsers): cash reads the balance sheet's total before a note's equivalents (BUG-161)
Next: BUG-173 (measured: GOOGL FY2020's count, no stored value moves), then code review 21.

## Iteration 113: 2026-10-26 05:32: fix (BUG-173)
Picked: BUG-173, the next open P2 (a year's cover count on another split basis than its EPS).
Did: an opus investigation (read-only, from a git-archive export; `qa/evidence/bug173-investigation.txt`) found the
shape at exactly one year of the 502, GOOGL FY2020, read by no model today. It measured four fixes on DB copies. The
recommended one moves no stored value: all 36 tables are identical after recomputing. I applied its prepared files,
checking first that the repo's two files were byte-identical to its base:
- the test file first, RED: 3 failed for the right reason, 1 guard passed;
- then the code, GREEN: 187 passed;
- 9 mutants, each killed;
- a docstring in scores/fundamentals.py brought up to date.
Evidence: `qa/evidence/bug173-{investigation,red,green,mutants,gates}.txt`
Result: BUG-173 VERIFIED. Five fixes since code review 20 (BUG-256, -257, -159, -161, -173): code review 21 is due.
Gates: ruff ✓ mypy ✓ pytest 2574 passed, 1 skipped, 1 warning | CI: no PR (Q10)
Commit: (this commit) fix(valuation): a year's cover share count goes onto its EPS's split basis (BUG-173)
Next: code review 21 (b5d0625..HEAD: BUG-159, -161, -173, with BUG-256/257's bf3dfdd).

## Iteration 114: 2026-10-26 07:44: fix (BUG-247)
Picked: BUG-247, the next open P2 (the undeclared split rule folding PCG's bankruptcy-exit issuance and KDP's reverse
merger as splits).
Did: an opus worker built the fix test-first in a `git archive` export of d5e6ec2, so the checkout stayed untouched
while code review 21 ran, and measured it on DB copies. I applied its five files after checking they were
byte-identical to their base:
- the tests first, RED: 11 failed for the right reason (4 behaviour assertions, 7 imports of the missing helper),
  with the guards passing;
- then the code, GREEN: 167 passed;
- 9 mutants, each killed, and BUG-173's 9 re-run (both by me, from the checkout).
- Real data: valuation_summary identical and no verdict moved; only KDP's and PCG's Lynch assumptions change, with 8
  per-share rows and 6 quality-score rows.
Process: the QA mutant runner hard-coded the checkout as its root, so a worker running it from a scratch tree would
have patched the checkout. It now takes --root (else the current directory) and prints the tree first. The checkout
was clean when checked (06:25), and the running workers were told.
Evidence: `qa/evidence/bug247-{done,red,green,mutants,gates}.txt`, `qa/evidence/bug173-mutants-rerun247.txt`
Result: BUG-247 VERIFIED; residuals BUG-262 to BUG-266 (P3).
Gates: ruff ✓ mypy ✓ pytest 2588 passed, 1 skipped, 1 warning | CI: no PR (Q10)
Commit: (this commit) fix(valuation): an undeclared split folds only where net income held (BUG-247)
Next: code review 21 (resumed after the usage limit), then BUG-170 and BUG-179 as their workers report.

## Iteration 115: 2026-10-26 08:02: review (code review 21)
Picked: code review 21, due after five fixes since review 20 (BUG-256, -257, -159, -161, -173: 9f536a4..d5e6ec2).
Did: an opus reviewer, read-only, on `git archive` exports of d5e6ec2, bf3dfdd and 9f536a4 (`qa/evidence/review21.txt`).
- Its scope: a re-parse of all 504 cached filers; a look-ahead oracle (each filing's vintage from only the facts filed
  by its day); the as-of carry replayed; 26 boundary mutants.
- Holds up: BUG-256's vintage rules are look-ahead free (18 cells at base, none of theirs at head); BUG-161 changes
  exactly the ledger's 26 years; BUG-173 behaves on every edge tried.
- No Critical. Five Important, all regressions of 42937f4 (BUG-159), on numbers 9f536a4 or bf3dfdd had right: NEE's
  checkpoints (undoing BUG-257), ICE's and AMD's one line tagged three ways, a later 10-K's verdict outranked (HWM,
  ICE, YUM, COO), PEP's quarters on a 2010 verdict, XEL's vintage look-ahead. Recorded as BUG-267 (P2), with M-1's
  boundary tests and M-5's docs in its fix list.
- I re-ran its five probes at 3f7abe2: all five fail with its numbers. A read-only query shows none of the wrong
  cells in the user's DB yet (those companies were last collected before 42937f4).
- The minors: M-2's ledger corrections made (BUG-159, BUG-257, BUG-259); M-3, BUG-268; M-4, BUG-269; M-6 and the
  unpinned BUG-173 boundaries, BUG-270.
- Pre-existing findings recorded: BUG-271 (P2, the as-of view's debt under half the annual record's at 9 filers),
  BUG-272 (adoption-day period_end), BUG-273 (CHD's stray fact).
Evidence: `qa/evidence/review21.txt` (scratch: %LOCALAPPDATA%\stockdb-qa\review21\)
Result: BUG-267 to BUG-273 opened.
Gates: ruff ✓ mypy ✓ pytest 2574 passed, 1 skipped (the reviewer's run at d5e6ec2); 2588 passed, 1 skipped at
3f7abe2 | CI: no PR (Q10)
Commit: (this commit) chore(qa): record code review 21
Next: BUG-267, test-first from the five probes, before the other P2s (it is a regression of this loop's own fix).

## Iteration 116: 2026-10-26 08:20: investigation (BUG-170) -> NEEDS-USER
Picked: BUG-170, the next open P2 (D&A missing the amortization a filer tags apart).
Did: an opus worker, read-only on the checkout, from a `git archive` export of d5e6ec2 (`qa/evidence/bug170-investigation.txt`).
- Root cause confirmed, and wider than recorded: D&A resolves one tag per period, so separate lines with no total
  give it the depreciation alone, in all four records. A second shape: a "total" that is the depreciation line, no
  larger than the amortization beside it.
- A census over the 502 against the filers' own totals and Yahoo's cash-flow D&A; four variants measured on DB copies.
- The recommended V3 fix was prepared test-first in the export (21 cases, 13 RED; 17 mutants killed, run with the
  runner's --root on the fix tree), re-checked on 7c6cc2a, and not applied.
- It moves no median or median verdict, but 7 owner-earnings verdicts and 2 historical-value labels (listed in
  BUG-170's entry), so it goes to the user, as the build's rule says.
Process: five older scratch copies of the mutant runner that still hard-code the checkout were disabled (renamed
*.checkout-rooted.disabled); bug247's and bug170's own copies refuse the checkout.
Evidence: `qa/evidence/bug170-investigation.txt` (scratch: %LOCALAPPDATA%\stockdb-qa\bug170\)
Result: BUG-170 NEEDS-USER (V3 recommended); residuals BUG-274 (P2), BUG-275 and BUG-276 (P3).
Gates: unchanged code (ledger only) | CI: no PR (Q10)
Commit: (this commit) chore(qa): BUG-170 measured; its fix moves owner-earnings verdicts, so it is the user's
Next: BUG-267 (its worker is editing), then BUG-179 (prepared), then the open P2s.

## Iteration 117: 2026-10-26 10:22: fix (BUG-267)
Picked: BUG-267 before the other P2s: code review 21's five regressions of this loop's own BUG-159 fix.
Did: an opus worker fixed it test-first in the checkout, starting from the reviewer's five probes.
- The combinations are now decided first, from the facts as filed, and only applied afterwards. That fixes the
  paper's verdict at NEE's year ends, ICE's and AMD's one line tagged three ways, the latest filing deciding a date
  (HWM, ICE, YUM), a quarter taking only its latest annual report's word (PEP), and the vintage view's look-ahead
  (XEL).
- New: a current-liabilities bound. It decides COO FY2016, YUM's years and PEP's quarters, and contradicts no oracle.
- Real data: 184 debt cells at 17 filers change, 157 to what the filings decide and none away. BUG-159's gains are
  kept, and the look-ahead oracle finds 0 cells.
- On DB copies the valuations, summaries, indicators and warning signs are identical.
- My checks:
  - RED: the new tests against HEAD's code in an export, 12 failed and 184 passed, as the worker had it.
  - The five probes pass on the fix.
  - Every mutant spec that quotes the parser re-run, each killed (the runner now reports a mutant whose code moved
    as STALE and goes on; the stale ones are those the reshaped copies replace).
  - Code review 21's own 24 mutants: 18 killed, 2 stale (rules replaced), so all 8 that changed real cells are
    killed or gone. The 6 survivors are the 3 it found equivalent on the data and BUG-173's 3 boundaries (BUG-270).
  - The gates.
Evidence: `qa/evidence/bug267-{done,red,realdata,measure,mutants,db,verify-mine}.txt`
Result: BUG-267 VERIFIED; notes added to BUG-259 (GEHC, BE, YUM 2016-09-03, PEP's FY2010 vintage) and BUG-271 (EXC's
vintages).
Gates: ruff ✓ mypy ✓ pytest 2614 passed, 1 skipped, 1 warning | CI: no PR (Q10)
Commit: (this commit) fix(parsers): short-term debt's combinations are decided on the filings as filed (BUG-267)
Next: BUG-179 (prepared in scratch), then the open P2s.

## Iteration 118: 2026-10-26 10:31: fix (BUG-179)
Picked: BUG-179, the next open P2 (a run whose predecessor read failed rewriting the successor's years).
Did: an opus worker built the fix test-first in a `git archive` export of d5e6ec2 and measured it on DB copies. I
applied its six files after checking they were byte-identical to their base, and merged its one README passage by
hand (the README has moved since):
- the tests first, RED: 8 failed by assertion, with the 2 guards passing;
- then the code, GREEN: 217 passed in the four test files;
- 14 mutants, each killed (re-run by me, from the checkout).
- Root cause wider than recorded: even BUG-029's "only adds" damages the data (lower-ranked tags, metadata,
  metrics). So a failed-predecessor run now only fills, in every table its SEC record writes, and recomputes each
  year's metrics on the year as stored.
- Real data, offline on copies: HEAD's failed run cleared 319 of BLK's cells and moved its valuations; the fix's
  leaves all 36 tables as stored. Good runs are identical over all 502.
Evidence: `qa/evidence/bug179-{done,red,green,mutants,verify-mine}.txt`
Result: BUG-179 VERIFIED; residuals BUG-277 (calendar_year by hash order), BUG-278 (the exports), BUG-279 (the
refresh's re-collection), all P3.
Gates: ruff ✓ mypy ✓ pytest 2624 passed, 1 skipped, 1 warning | CI: no PR (Q10)
Commit: (this commit) fix(store): a run that couldn't read the predecessor only fills (BUG-179)
Next: the open P2s, oldest first (BUG-171).

## Iteration 119: 2026-10-27 03:10: fix (BUG-251, BUG-279)
Picked: BUG-251, the next P2 the refresh path holds (the SEC's companyfacts lacking a company's latest report, with
nothing noticing), and BUG-279 (P3), which the same rule covers.
Did: an opus worker built the fix test-first in a `git archive` export of ca55c1e and checked it offline on a copy of
the user's DB. I applied its 14 files after checking they were byte-identical to their base:
- the tests first, RED: 23 failed (21 by assertion, 2 on the missing field and summary key), 246 passed;
- then the code and docs, GREEN: 269 passed in the six test files;
- 40 mutants, each killed, and BUG-179's 14 re-run (both by me, from the checkout).
- The rule: a collection names the latest report its companyfacts lack, and stores that, or a predecessor read that
  failed, in `collection_runs.incomplete` (migrated; earlier runs read as complete). The refresh collects such a
  company again, up to 3 times for one gap.
- Real data: the check names exactly the entry's 58; every financial and valuation table is identical.
Evidence: `qa/evidence/bug251-{done,red,green,mutants,verify-mine}.txt`
Result: BUG-251 and BUG-279 VERIFIED; Q17 for the user (recovering what the SEC lacks); residuals BUG-280 to
BUG-284 (P3).
Gates: ruff ✓ mypy ✓ pytest 2658 passed, 1 skipped, 1 warning | CI: no PR (Q10)
Commit: (this commit) fix(refresh): a collection names a report the SEC's facts lack, and the refresh retries it (BUG-251)
Next: BUG-171 (its worker is preparing it), then the open P2s.

## Iteration 120: 2026-10-27 08:59: review (code review 22)
Picked: code review 22, due after five fixes since review 21 (BUG-247, -267, -179, -251, -279: d5e6ec2..965df0d).
Did: an opus reviewer, read-only, on `git archive` exports (`qa/evidence/review22.txt`).
- Holds up: review 21's five probes pass at head and fail at base; the look-ahead oracle finds 0 cells (base 4); the
  current-liabilities bound's premise holds on all 120 real dates it fires; BUG-179's fill runs leave BLK's and XOM's
  tables as stored on a copy of the user's DB; BUG-247 small and pinned. Parse time unchanged.
- No Critical. One Important, I-1: BUG-251's gap check reads the newest 100 filings, which hold no report at eight
  large filers (JPM, BAC, WFC, C, GS, MS, STT, DELL). I confirmed it in the cache (JPM, GS, DELL: 0 of 100).
  Recorded as BUG-285 (P2).
- The minors: M-1, BUG-286 (the bound's latent overlap); M-2, BUG-287 (a fill run's cell-by-cell mix); M-3 and M-5,
  BUG-288 (unpinned boundaries, doc points); M-4, BUG-289 (the retry bound).
Evidence: `qa/evidence/review22.txt` (scratch: %LOCALAPPDATA%\stockdb-qa\review22\)
Result: BUG-285 to BUG-289 opened.
Gates: ruff ✓ mypy ✓ pytest 2658 passed, 1 skipped (the reviewer's run at 965df0d) | CI: no PR (Q10)
Commit: (this commit) chore(qa): record code review 22
Next: BUG-285 (a regression of this loop's own fix), BUG-171 as its worker reports.

## Iteration 121: 2026-10-27 09:09: investigation (BUG-171) -> NEEDS-USER
Picked: BUG-171, the oldest open P2 (10-Q quarters lacking the long-term debt the 10-Ks report).
Did: an opus worker, read-only on the checkout, from a `git archive` export of ca55c1e (`qa/evidence/bug171-investigation.txt`).
- The recorded root cause was wrong. The 10-Qs tag a concept the 10-Ks don't (ORCL, CVX), or only the filer's own
  concept, which companyfacts lack (TMUS, CAT: unreadable).
- The fix was prepared test-first and not applied: a quarter reads the 10-Q's other debt line only where the 10-Q's
  year-end column matches the annual record's figure exactly. 220 quarters at 35 filers are filled, and no annual or
  vintage cell moves (26 items, 31 mutants, 0 look-ahead).
- It moves no median, verdict or model value, but one historical-value label (AXON near to far above), so it goes to
  the user.
Evidence: `qa/evidence/bug171-investigation.txt` (scratch: %LOCALAPPDATA%\stockdb-qa\bug171\)
Result: BUG-171 NEEDS-USER (apply recommended); new BUG-290 (P2, Corpay's maturities twice) and BUG-291 to BUG-294 (P3).
Gates: unchanged code (ledger only) | CI: no PR (Q10)
Commit: (this commit) chore(qa): BUG-171 measured; its fix moves one historical-value label, so it is the user's
Next: BUG-285 (its worker is editing), then BUG-290 and the open P2s.

## Iteration 122: 2026-10-27 09:55: fix (BUG-285)
Picked: BUG-285, code review 22's Important: BUG-251's gap check blind at eight large filers.
Did: an opus worker fixed it test-first in the checkout.
- `get_submissions` keeps the latest report of the feed's whole recent block beside the newest 100, with no new
  request. The check reads both.
- My checks:
  - RED: the new tests against HEAD's code in an export, 7 failed and 23 passed.
  - 8 mutants killed, BUG-251's 40 re-run (1 reshaped).
  - The gates.
- Real data offline: flag lists unchanged; the banks are now checked; Citigroup's companyfacts lack its 2026 10-Qs
  (BUG-295).
Evidence: `qa/evidence/bug285-{done,red,green,mutants,realdata,verify-mine}.txt`
Result: BUG-285 VERIFIED; BUG-295 (P2), BUG-296 (P3).
Gates: ruff ✓ mypy ✓ pytest 2667 passed, 1 skipped, 1 warning | CI: no PR (Q10)
Commit: (this commit) fix(sec): the gap check reads the latest report behind a bank's newest 100 filings (BUG-285)
Next: BUG-290 (its worker is preparing it).

## Iteration 123: 2026-10-27: pause (at the user's request)
State: HEAD c4effe1, everything committed and pushed; ledger P2 8, P3 159, NEEDS-USER 25, Verified 119.
In progress, not in the checkout: BUG-290 (Corpay's maturities twice), a worker's fix tree in
%LOCALAPPDATA%\stockdb-qa\bug290 (no report written yet).
Prepared and waiting for the user: BUG-170 (%LOCALAPPDATA%\stockdb-qa\bug170) and BUG-171 (...\bug171\out, apply its
diffs with git apply); BUG-160/258 (option A'; no scheduled task until decided); BUG-245, BUG-246, Q16, Q17.
Next on resume: the user's decisions, then BUG-290, then the open P2s oldest first.

## Iteration 124: 2026-11-01 23:13: fix (BUG-171, the user's decision)
Picked: BUG-171: the user said "apply BUG-170 and BUG-171".
Did: applied the prepared diffs to the checkout, the tests first.
- RED: 8 failed, 214 passed. GREEN: 222 passed.
- 31 mutants and the five earlier parser specs re-run by me.
- As measured in iteration 121: 220 quarters at 35 filers filled, no annual or vintage cell; AXON's label near to far
  above, at its next collection.
Evidence: `qa/evidence/bug171-{investigation,red,green,verify-mine}.txt`
Result: BUG-171 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2693 passed, 1 skipped, 1 warning | CI: no PR (Q10)
Commit: (this commit) fix(parsers): a 10-Q's other debt line stands in where its year end matches the annual record (BUG-171)
Next: BUG-170 merged onto the new parser, then BUG-290.

## Iteration 125: 2026-11-01 23:41: fix (BUG-170, the user's decision)
Picked: BUG-170: the user said "apply BUG-170 and BUG-171".
Did: an opus worker merged V3 onto 4e0f131 in the checkout (BUG-267 and BUG-171 had moved the parser), the rule
unchanged, and re-measured it on DB copies, since the code had moved since the user saw the list.
- RED: 13 failed; GREEN: all pass. 105 mutants across the parser specs killed (BUG-170's re-run by me).
- 0 look-ahead cells, D&A included.
- The re-measured moves equal the approved list: 7 owner-earnings verdicts, 2 historical-value labels, no median.
  Not verdicts or labels, but new since iteration 116: ORCL's historical value 161.78 to 158.83 (through BUG-171),
  and TEL's composite 56 to 54.
- They reach the user's DB at each company's next collection.
Evidence: `qa/evidence/bug170-{done,red,green,verify-mine}.txt`; the reshaped specs are `qa/evidence/bug170-rerun-*.json`.
Result: BUG-170 VERIFIED. Three fixes since code review 22 (BUG-285, -171, -170).
Gates: ruff ✓ mypy ✓ pytest 2714 passed, 1 skipped, 1 warning | CI: no PR (Q10)
Commit: (this commit) fix(parsers): D&A adds the amortization a filing tags apart from its depreciation (BUG-170)
Next: BUG-290 (its worker is finishing), checked against the new parser.

## Iteration 126: 2026-11-02 08:04: BUG-290 measured; it moves a label, so it is the user's
Picked: BUG-290, resumed once memory allowed (the run stopped on low RAM on 2026-11-01).
Did: confirmed head4 equals 6334d2a and fix4 differs from it only in the fix's four files, then re-collected the six
changed tickers offline on two DB copies, ran the engine over all 502 and diffed every table.
- An all-filer cell scan finds the same six filers; 105 records change, no field outside debt.
- CPAY's label moves below to near, the only label; no median, verdict or model row. Same outcome as on 4e0f131.
- 0 look-ahead cells. Mutants: 17 of 17 new, and the older specs killed. The 4 stale in
  `bug267-bug159` and `bug267-bug161-bug142` are stale on head4 as well; their `bug170-rerun-*` versions, 8 of 8, die.
Evidence: `qa/evidence/bug290-investigation.txt`; the final outputs are %LOCALAPPDATA%\stockdb-qa\bug290\out\h4_*.
Result: BUG-290 NEEDS-USER. Nothing applied; the fix stays in scratch.
Gates: ruff ✓ mypy ✓ pytest 2728 passed, 1 skipped (6334d2a plus the fix) | CI: no PR (Q10)
Next: the user's decision on BUG-290; meanwhile BUG-248.

## Iteration 127: 2026-11-02 08:28: fix (BUG-248)
Picked: BUG-248, the oldest open P2 that needs no decision.
Did: an opus worker found the cause and prepared the fix in an export; I reviewed the diff, proved RED on an export
of HEAD, applied it and re-ran the mutants and gates.
- Root cause: `_seam_run` gave equal-gap ties to the earliest split and the walk runs newest first, so WRB's 2022
  seam took the 2022 split and its 2020 seam, at 1.494 under the threshold, had none. Quarters of 2010-19 sat 1.5x low.
- Fix: ties go to the latest split, as `inputs._declared_run` does; a split after the latest quarter is tried only
  if none before it fits, so APH's 2026 split still waits for Yahoo's count. No schema change.
- RED: 2 failed of 4 new tests (the other 2 guard the new tier). 5 of 5 mutants killed, by me.
- Measured on DB copies, 502 tickers: no median, verdict, owner_earnings_verdict or label moves. WRB's historical value
  60.11 to 62.63 at 73.33, above stays above; TPL 367.17 to 367.26. 363 valuation_history rows (WRB, ROL, TPL), 10
  ranges, 2 indicators; no score column.
- `history_vs_yahoo`: unfolded seams 1 to 0, seam continuity 119/121 to 120/121. Still exits 1 on P/E against Yahoo and
  the seam gate, as it does without the fix. APH, NFLX and CPRT are unchanged.
- Not run: lookahead.py, which tests the parser's vintages; this fix touches neither. No web check; no README change.
- It reaches the user's DB at each company's next computation.
Evidence: `qa/evidence/bug248-investigation.txt`, `qa/evidence/bug248-mutants.json`.
Result: BUG-248 VERIFIED. New: BUG-297, BUG-298. Four fixes since code review 22 (BUG-285, -171, -170, -248).
Gates: ruff ✓ mypy ✓ pytest 2718 passed, 1 skipped, 1 warning | CI: no PR (Q10)
Commit: (this commit) fix(valuation): equal splits take their seams in order (BUG-248)
Next: BUG-249, or BUG-290 if the user decides first.

## Iteration 128: 2026-11-02 18:41: fix (BUG-290, the user's decision)
Picked: BUG-290: the user said "apply BUG-290".
Did: applied the fix measured in iteration 126 to 91a0633 (BUG-248 touched only the history, not the parser), after
proving RED on an export of HEAD plus the new tests.
- Mutants (re-run by me on the checkout): 122 of 122 killed across the 8 parser specs (BUG-290's 17).
- The moves are iteration 126's: CPAY's historical-value label below to near, no median, verdict or model row.
- They reach the user's DB at each company's next collection.
Evidence: `qa/evidence/bug290-{investigation,verify-mine}.txt`, `qa/evidence/bug290-mutants.json`.
Result: BUG-290 VERIFIED. Five fixes since code review 22 (BUG-285, -171, -170, -248, -290): review 23 is due.
Gates: ruff ✓ mypy ✓ pytest 2732 passed, 1 skipped, 1 warning | CI: no PR (Q10)
Commit: (this commit) fix(parsers): an unread debt line stands in for a long-term debt total that holds the
current maturities (BUG-290)
Next: code review 23.

## Iteration 129: 2026-11-02 19:01: code review 23
Picked: code review 23, due after five fixes since review 22 (BUG-285, -171, -170, -248, -290).
Did: an opus reviewer read `git diff 6c29e5d..7b6931c` read-only, ran the suites on an export, and checked real data
on its own DB copies and the SEC cache, offline.
- Critical: none. Important: none.
- Minor 1, proven (real data and a failing test): BUG-299.
- Minor 2, not proven which figure is right: BUG-300.
- Checked clean: BUG-285's cache fallback; BUG-290 and BUG-171 read only their own filings, and BUG-171 runs after
  BUG-290's step; D&A runs last in `_filer_facts`; the earlier debt suites pass; BUG-248 keeps BUG-174's APH case.
- Notes, not defects: a placed line's source tag reads LongTermDebtNoncurrent, a concept the filer didn't use;
  `_noncurrent_concept` treats every LongTerm* concept as noncurrent, with no double count found in real data.
- Python 3.9: the changed files parse under the 3.9 grammar; no 3.9 interpreter here to run them.
Also: iteration 128's mutant line said 9 specs; 8 ran.
Evidence: `qa/evidence/review23.txt`; scripts in %LOCALAPPDATA%\stockdb-qa\review23.
Result: review 23 closed with no Critical or Important finding. New: BUG-299, BUG-300.
Gates: no code change | CI: no PR (Q10)
Next: BUG-249 (its worker is preparing it).

## Iteration 130: 2026-11-02 19:26: BUG-249 measured; it moves 19 labels, so it is the user's
Picked: BUG-249, the oldest open P2.
Did: an opus worker found the cause and prepared the fix in an export, and measured it on two DB copies over all 502;
I read the diff and the label list against its output files.
- The rule: windows step over a period end with no dollar flow inside a quarter (`ttm._inside_a_quarter`).
- No median, verdict or owner-earnings verdict moves; 19 historical-value labels do (listed under BUG-249).
- Not run, for low RAM: history_vs_yahoo on the copies and lookahead.py. To run before applying.
Evidence: `qa/evidence/bug249-investigation.txt`; outputs in %LOCALAPPDATA%\stockdb-qa\bug249\out.
Result: BUG-249 NEEDS-USER. Nothing applied.
Gates: 2736 passed, 1 skipped (the worker's, on its export) | CI: no PR (Q10)
Next: BUG-252, when memory allows.

## Iteration 131: 2026-11-02 20:04: decisions
Picked: the 24 NEEDS-USER items: the user said "loop all fix bugs, use your recommendation for questions, loop
until all bug fixed".
Did: each item's recorded recommendation (or, where none was recorded, the loop's) is its decision, written beside
its status. 17 become OPEN work (the 10 questions to implement count as P2); 7 are DECIDED with no code change.
Where the action would leave the repo (bulk downloads Q12, an install Q14, a scheduled task Q15), the decision is
the default that doesn't. Writes to the user's DB stay out of the loop: fixes reach it at each next collection.
Result: NEEDS-USER 0. The loop restarts under `qa/LOOP_ADDENDUM.md`.
Gates: no code change | CI: no PR yet (Q10 decided: open one)
Next: BUG-245 (P1, oldest), then BUG-246 and BUG-258 with BUG-160.

## Iteration 132: 2026-11-02 20:06: ops
Picked: Q10's decision (a draft PR, so CI runs), then BUG-245 (P1, oldest).
Did: opened draft PR #29 against main. Dispatched BUG-245 to an opus worker under the standard brief
(%LOCALAPPDATA%\stockdb-qa\tools\WORKER_BRIEF.md); BUG-252's worker is still running.
Result: CI runs on this branch from this push.
Gates: no code change | CI: PR #29, first run on this push
Commit: (this commit) chore(qa): draft PR #29 opened
Next: review BUG-252 and BUG-245 when their workers report.

## Iteration 133: 2026-11-02 20:16: fix (BUG-246, decided)
Picked: BUG-246 (P1), done inline while BUG-245's and BUG-252's workers run.
Did: `value_graham` values the latest fiscal year only: N/A, with the year named, when it lacks EPS or book value per
share; an older year no longer stands in. The tangible-book indicator follows it. README's model table says so.
- RED: 2 new tests failed (Graham valued FY2022); GREEN. 3 of 3 mutants killed.
- Measured on two DB copies, engine over all 502 (head vs fix): Graham N/A at ARES, LEN, VTRS; SKYD's reason only.
  Medians: ARES base 42.56 to 65.70, LEN 84.13 to 71.55, VTRS 6.93 to 15.49. LEN's verdict fair to expensive, as
  measured before the decision. No owner-earnings verdict or label moves; graham_tangible N/A at ARES and LEN.
- It reaches the user's DB at each company's next valuation run.
Evidence: %LOCALAPPDATA%\stockdb-qa\bug246\out (verdicts.txt, diff.txt, graham.txt); `qa/evidence/bug246-mutants.json`.
Result: BUG-246 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2734 passed, 1 skipped, 1 warning | CI: PR #29
Commit: (this commit) fix(valuation): Graham values the latest fiscal year or none (BUG-246)
Next: BUG-245 and BUG-252 when their workers report; BUG-258 with BUG-160.

## Iteration 134: 2026-11-02 20:30: fix (BUG-007, decided)
Picked: BUG-007 (P2, oldest), inline; dispatched BUG-258 with BUG-160 (option A') to a worker first.
Did: with a loss year among the last 3 fiscal years, Graham's bear is N/A (`bear_na_reason`), not the base case
again. `intrinsic_summary` takes each case's median over the models that have it, and none when no model does (it
raised before). The tangible-book indicator's bear follows; the VAL chart starts such a bar at the base and its
hover says "bear N/A". README's model table and the indicator passage say so. The oracle already gave no bear there.
- RED: 2 failed (the bear repeated the base; an all-N/A bear median raised StatisticsError); GREEN with 5 new tests.
  4 of 4 mutants killed; BUG-246's 3 still killed.
- Measured on two DB copies, engine over all 502: 32 Graham bears become N/A, and 32 bear medians move (none of base
  or bull). One verdict: SNDK expensive to none (Graham is its only applicable model, so no bear median and no range).
  No owner-earnings verdict or label.
Evidence: %LOCALAPPDATA%\stockdb-qa\bug007\out (verdicts.txt, diff.txt); `qa/evidence/bug007-mutants.json`.
Result: BUG-007 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2739 passed, 1 skipped, 1 warning | CI: PR #29
Commit: (this commit) fix(valuation): Graham's bear is N/A with a loss year in its window (BUG-007)
Next: the workers' fixes (BUG-245, BUG-252, BUG-258/160) as they report; inline BUG-049 or BUG-172.

## Iteration 135: 2026-11-02 20:43: fix (BUG-172, decided)
Picked: BUG-172 (P2), inline, option (c) as decided.
Did: the band's fiscal-year-end closes are as traded (`price_factor_after`, now in `inputs` beside
`is_share_split`, re-exported by `history_inputs`), and the band is the multiples' inclusive quartiles; the min and
max stay in the assumptions (`band_min`, `band_max`). The oracle follows in its own commit, first; it also reads an N/A
Graham bear, which BUG-007's commit had made it raise on (not run then: my miss).
- RED: 3 failed (min/max band; closes on the spin-off basis); GREEN. 4 of 4 mutants killed; BUG-007's and BUG-246's
  still killed.
- Measured on two DB copies, engine over all 502: 450 multiples rows and 170 medians move; 20 verdicts change: fair
  to expensive at ALL, AZO, CAH, CF, DOC, GM, HIG, HST, HSY, MDLZ, MGM, OKE, PFE, PNC, USB, WEC, WFC; fair to cheap at
  GPN, HBAN, T. GE's bull $8,498.58 to $3,641.28. No owner-earnings verdict or label.
- The oracle: on the copy valued by head's code, 450 multiples mismatches; with the fix 1 (HOOD, which predates it).
  Level 1: 0 of 2,013 on both.
New: BUG-301 (GE's bull still high with 4 years), BUG-302 (HOOD's P/B median against the oracle).
Evidence: %LOCALAPPDATA%\stockdb-qa\bug172\out (verdicts.txt, diff.txt, oracle_head.txt, oracle_fix.txt);
`qa/evidence/bug172-mutants.json`.
Result: BUG-172 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2741 passed, 1 skipped, 1 warning | CI: PR #29
Commit: (this commit) fix(valuation): the multiples band prices closes as traded and spans its quartiles (BUG-172)
Next: apply BUG-245 (worker done), then BUG-252 (worker done), then BUG-258/160.

## Iteration 136: 2026-11-02 20:58: fix (BUG-245, decided)
Picked: BUG-245 (P1), prepared by an opus worker.
Did: with both years' filing dates known, the declared share splits dated between them fold the seam whenever it is
nearer their product than 1.0, whatever the 1.5 threshold and the 1.25x tolerance (`inputs._splits_filed_between`);
otherwise the old path. Equal splits take their own seams by date (WRB), as BUG-248 does for quarters. README's two
passages say so. I reviewed the diff, proved RED on an export of HEAD and applied it (`tools/apply_fix.sh`).
- RED: 6 failed of the new tests; GREEN. Mutants, by me on the checkout: 9 of 9; BUG-173's 9, BUG-247's 9 and
  BUG-172's 4 still killed.
- Re-measured on today's code (BUG-172 had moved the band since the worker's run): engine over all 502 on two copies.
  One median: ODFL bear 47.10 to 58.08, base 56.90 to 72.60, bull 71.42 to 72.60 (expensive either way). Model rows:
  ODFL and PCAR Lynch, WRB multiples. WRB's bear median no longer moves: BUG-172's quartile band absorbs it. No
  verdict, owner-earnings verdict or label. The valuation oracle: level 2 4 to 3 beyond 0.5% (ODFL's Lynch agrees).
  The worker's scores oracle: 87 per-share disagreements at the six companies gone (`qa/evidence/bug245-investigation.txt`).
Evidence: `qa/evidence/bug245-verify-mine.txt`, %LOCALAPPDATA%\stockdb-qa\bug245m\out, `qa/evidence/bug245-mutants.json`.
Result: BUG-245 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2754 passed, 1 skipped, 1 warning | CI: PR #29
Commit: (this commit) fix(valuation): the splits filed between two years fold their seam at any ratio (BUG-245)
Next: apply BUG-252, then BUG-258 with BUG-160 (both prepared). Code review 24 after 2 more fixes.

## Iteration 137: 2026-11-02 21:03: fix (BUG-258 with BUG-160, decided: option A')
Picked: BUG-258 (P1) with BUG-160, prepared by an opus worker from iteration 110's A' prototype, ported onto HEAD.
Did: `fetch_quote` carries Yahoo's payments from the chart request the splits already use; `refresh_quote` passes them,
and `upsert_quote` stores them in the snapshot's transaction, served on the collection's rule for a run without bars.
So DDM's trailing year, which ends on the refresh's day, holds every payment since the last collection, after a price
factor (BUG-160) and in `stock-data refresh`'s recompute (BUG-258). Docstrings, README, GATHER-13 in
`qa/LOOP_PROMPT.md` and `qa/MATRIX.md` restated ("writes only the snapshot" is no longer true).
- RED: 5 of 6 new tests failed (the 6th is a guard); GREEN. Mutants, by me on the checkout: bug258's 7 and refresh
  m5-3's 5 killed. The prototype's `"error" not in dividends` check is left out: an equivalent mutant.
- Measured by the worker at ca854ed, end to end against an oracle collecting every company in full: refreshes
  07-26 to 08-12 49 DDMs and 19 medians move to the full collection's, KMI and OKE expensive to fair; 05-31 to 08-20
  342 DDMs, 118 medians, 18 verdicts expensive to fair (AMT, BMY, CCI, CLX, DOC, DTE, FIS, HAS, HST, INVH, KMB, KMI,
  MCD, OKE, UDR, VMRK, VZ, WEC). With the fix the refresh equals the oracle except DD and KLAC (share-split refreshes,
  refused by design). No owner-earnings verdict or label. Full collections are unchanged.
- The user's DB moves at its next refresh.
Evidence: `qa/evidence/bug258-{investigation,verify-mine}.txt`; %LOCALAPPDATA%\stockdb-qa\bug258\out.
Result: BUG-258 and BUG-160 VERIFIED. Q15's scheduled task is no longer blocked by them (still the user's to install).
Gates: ruff ✓ mypy ✓ pytest 2760 passed, 1 skipped, 1 warning | CI: PR #29
Commit: (this commit) fix(refresh): a saved quote refresh stores Yahoo's payments (BUG-258, BUG-160)
Next: code review 24 is due (5 fixes since review 23: BUG-246, -007, -172, -245, -258/160); BUG-252 meanwhile.

## Iteration 138: 2026-11-02 21:10: fix (BUG-252)
Picked: BUG-252 (P2, oldest open that needs no decision), prepared by an opus worker.
Did: a NetIncomeLossAvailableToCommonStockholdersBasic fact ranks after every other net-income tag where its own
filing's EPS x weighted count for the period (basic pair first, else diluted; the count on its nearest power of 1000)
is more than 10% from it, or of the other sign, and within 10% of the same filing's figure under a later tag
(`xbrl_parser._to_common_set_aside`, through the existing set-aside ranking in the annual record, each vintage and the
quarterly rungs). EG's FY2016-20 read ProfitLoss and its FY2016-19 counts are rescaled from thousands. The scores
oracle's units guard no longer uses the code's own net income (its own commit, first, b70773f).
- RED: 7 of 11 new tests failed (4 guards); GREEN. Mutants, by me on the checkout: 11 of 11; BUG-290's 17, BUG-171's
  31 and BUG-170's 17 still killed. The worker's look-ahead: 0 cells.
- The worker's all-filer census: 3 filers change, 143 cells (EG; PNC FY2018-20; an LHX FY2017 vintage). On DB copies
  (measured at 14b79a4, before BUG-172 and BUG-245, which touch neither net income nor these companies' bases): no
  median, verdict, owner-earnings verdict or label; EG's scores gain their 10-year CAGRs, predictability (2 stars) and
  composite (75.0); 146 valuation_history rows. Scores oracle: EG agrees fully.
- Residual: PNC FY2018-19 read the earlier 10-Ks' to-common figures (EPS-confirmed), not net income to the parent,
  because the tag order puts to-common first: Q16's territory.
- It reaches the user's DB at each company's next collection.
Evidence: `qa/evidence/bug252-{investigation,verify-mine}.txt`, `qa/evidence/bug252-mutants.json`.
Result: BUG-252 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2771 passed, 1 skipped, 1 warning | CI: PR #29
Commit: (this commit) fix(parsers): a to-common figure its own EPS contradicts gives way (BUG-252)
Next: BUG-249 (decided: apply, after history_vs_yahoo and look-ahead); code review 24 is running.

## Iteration 139: 2026-11-02 21:18: fix (BUG-249, decided)
Picked: BUG-249 (P2), prepared and measured in iteration 130; the checks skipped then for low RAM run now.
Did: the trailing-year windows step over a period end that holds no dollar flow and lies between two dollar-flow
quarter ends one quarter apart (`ttm._inside_a_quarter`); financials_quarterly is untouched.
- RED: 2 of 4 new tests failed (2 guards); GREEN. 8 of 8 mutants killed, by me on the checkout.
- history_vs_yahoo on the worker's two copies (head and fix code, all 502 re-collected offline): the seam gate
  120/121 to 121/121 (GL's 2012 seam, BUG-297, now folds); every other gate the same or better; P/E against Yahoo fails
  on both (88% gate, 86% and 85%), as before. valuations and valuation_summary identical against the reference.
- Look-ahead: not applicable. lookahead.py checks the annual vintages' debt and cash fields; compute_ttm writes only
  financials_ttm, and the worker's diff shows financials_annual and its vintages unchanged.
- Moves, measured at 7b6931c (iteration 130): no median, verdict or owner-earnings verdict; 19 historical-value labels
  (listed under BUG-249), as decided. Later fixes (BUG-245/246/007/172/252/258) don't touch the history's inputs.
- It reaches the user's DB at each company's next collection (financials_ttm is stored at collection).
Evidence: `qa/evidence/bug249-{investigation,verify-mine}.txt`; %LOCALAPPDATA%\stockdb-qa\bug249\out (hvy_*.txt).
Result: BUG-249 VERIFIED; BUG-297 VERIFIED with it.
Gates: ruff ✓ mypy ✓ pytest 2775 passed, 1 skipped, 1 warning | CI: PR #29
Commit: (this commit) fix(parsers): trailing years step over an end inside a quarter (BUG-249)
Next: record code review 24 (1 Important: the band's spin-off factor counted twice in two paths) and fix it.

## Iteration 140: 2026-11-02 21:19: code review 24
Picked: code review 24, due after five fixes since review 23 (BUG-246, -007, -172, -245, -258/160).
Did: an opus reviewer read `git diff 100facf..a873067` read-only, ran the suite on an export (exit 0) and probed a DB
copy and unit tests.
- Critical: none. Important 1 (proven by unit tests, no case on today's data): BUG-303, the band's spin-off factor.
- Minor 1 (proven on real data): BUG-304, SNDK's lost verdict; decided by the loop's recommendation.
- Minor 2-4: BUG-305 (Graham's window), BUG-306 (docs), BUG-307 (a refresh's served day; unproven).
- Checked clean: BUG-246's guard; every consumer of an N/A bear (32 rows, no crash over 502); the quartiles match the
  oracle's; BUG-245 moves only ODFL, PCAR, RJF and WRB; BUG-258's failure paths write nothing; no 3.10+ syntax.
Evidence: `qa/evidence/review24.txt`; %LOCALAPPDATA%\stockdb-qa\review24.
Result: review 24 open on BUG-303 (Important) until it is fixed.
Gates: no code change | CI: PR #29
Next: BUG-303, then BUG-304.

## Iteration 141: 2026-11-02 21:29: fix (BUG-303, code review 24's Important finding)
Picked: BUG-303 (P2), review 24's Important finding, inline.
Did: the band's close, once as traded (`price_factor_after`), moves to the price's basis by share splits alone
(`bars_to_split_basis`); the full bars-to-price factor counted a spin-off between the bars and the price a second time.
The oracle's `bars_to_price_basis` takes `shares_only` for its FY-end price, in its own commit first.
- RED: 2 failed (x 1.281 and / 1.281), 1 guard passed; GREEN. Mutants: 2 of 2; BUG-172's 4 and BUG-245's 9 still killed.
- On two DB copies, engine over all 502: nothing moves (no ticker has a factor between its price and its last bar
  today), as the review found; the oracle the same on both (level 1: 0 of 2,013; level 2: 3).
Evidence: %LOCALAPPDATA%\stockdb-qa\bug303\out; `qa/evidence/bug303-mutants.json`.
Result: BUG-303 VERIFIED; code review 24 closed with no open Critical or Important finding.
Gates: ruff ✓ mypy ✓ pytest 2778 passed, 1 skipped, 1 warning | CI: PR #29
Commit: (this commit) fix(valuation): the band's closes reach the price's basis by share splits alone (BUG-303)
Next: BUG-304 (decided), then the P2s: BUG-260, -271, -274, -295, and the decided questions.

## Iteration 142: 2026-11-02 21:37: fix (BUG-304, decided)
Picked: BUG-304 (P2), inline; dispatched BUG-049 and BUG-260 to workers, then stopped both when the usage limit
neared (their scratch folders hold partial work only; restart them).
Did: `engine.verdict` reads a price above the bull median as expensive without a bear median; below it, no verdict.
The screener's SQL filters already did. SNDK reads expensive again.
- RED: the new test failed (None for expensive); GREEN.
Result: BUG-304 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2779 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(valuation): a price above every bull is expensive without a bear median (BUG-304)
Next: restart BUG-049 and BUG-260's workers; then BUG-271, -274, -295 and the decided questions.

## Iteration 143: 2026-11-02 23:44: fix (Q1, decided)
Picked: Q1 (implemented as a P2), inline; first restarted the loop (cancelled at the usage limit) and BUG-049's and
BUG-260's workers, which had made nothing before they were stopped.
Did: `screener.js` runs the default, unfiltered screen on load, not only when the URL has a query string.
- RED: the new test failed (the location.search guard); GREEN. 1 of 1 mutant killed.
- Not checked in a browser this iteration: the change is the init's one guard, and /ui/screen with no parameters is
  the unfiltered screen the existing tests cover. The convergence sweep's UI pass will see it.
Evidence: `qa/evidence/q1-mutants.json`.
Result: Q1 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2780 passed, 1 skipped, 1 warning | CI: PR #29
Commit: (this commit) fix(web): a bare /screener runs the default screen (Q1)
Next: BUG-049 and BUG-260 as their workers report; inline Q2 with Q5 (growth without the analyst figure).

## Iteration 144: 2026-11-03 00:06: fix (Q2 with Q5, decided)
Picked: Q2 and Q5 (implemented as P2s), inline.
Did: `derive_growth` is the historical CAGR alone, clamped (Q2: Yahoo's earningsGrowth, one quarter's year-over-year
change, takes no part and isn't recorded as a growth input). Where the CAGR can't be measured, it is measured from the
first positive year when at least 4 fiscal years remain (Q5 option c, `hist_from_first_positive`), else a flat 0%
(`none`; Lynch N/A). All four callers (DCF, DDM, Lynch, owner earnings). README's DCF row and the valuation spec are
amended. The oracle follows in its own commit, first.
- Tests: the growth tests rewritten to the decided rule, 4 new; 3 of 3 mutants killed.
- Measured on two DB copies, engine over all 502: 166 medians, 74 verdicts (expensive to fair 29, fair to cheap 22,
  expensive to cheap 16, fair to expensive 4, cheap to fair 2, cheap to expensive 1) and 58 owner-earnings verdicts
  move; no historical-value label. The oracle: on head's copy 384 level-2 mismatches, with the fix 4 (HLT, RTX, HOOD as
  before; EXE, now compared, is BUG-308).
- DDM's growth goes the same way (no analyst term); BUG-049's worker rebuilds DDM's history on top of it.
New: BUG-308.
Evidence: %LOCALAPPDATA%\stockdb-qa\q2q5\out (verdicts.txt, diff.txt, oracle_*.txt); `qa/evidence/q2q5-mutants.json`.
Result: Q2 and Q5 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2783 passed, 1 skipped, 1 warning | CI: PR #29
Commit: (this commit) fix(valuation): growth is the historical CAGR, from the first profitable year if need be (Q2, Q5)
Next: BUG-049 and BUG-260 as their workers report; inline Q8 or Q9.

## Iteration 145: 2026-11-03 00:18: fix (Q8, decided)
Picked: Q8 (implemented as a P2), inline.
Did: `models.stale_basis_reason`: a model's basis fiscal year more than 2 years before the valuation's day
(`as_of.year - basis_fy > 2`) makes it N/A, "basis FY2023 is more than 2 fiscal years old"; `run_valuations` applies it
to every model but DDM (its basis is Yahoo's current trailing year), and the tangible Graham number follows the Graham
model. README says so.
- RED: 2 failed (Graham valued FY2023 in 2026; the tangible number likewise), 1 guard passed; GREEN. 4 of 4 mutants.
- Measured on two DB copies, engine over all 502: nothing moves (no company's basis is that old today); the oracle the
  same on both (level 2: 4).
Evidence: %LOCALAPPDATA%\stockdb-qa\q8\out; `qa/evidence/q8-mutants.json`.
Result: Q8 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2786 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(valuation): no per-share value on a basis more than two fiscal years old (Q8)
Next: BUG-049 and BUG-260 as their workers report; inline Q9.

## Iteration 146: 2026-11-03 00:30: fix (Q9, decided)
Picked: Q9 (implemented as a P2), inline.
Did: `classify_submissions` takes the companyfacts: a finance SIC (6020-6299) whose facts tag no deposits (Deposits,
InterestBearingDepositLiabilities, DepositsTotal) is a general company; SIC 6324 (managed care) leaves the insurers.
Without the facts the SIC decides, as before. README's sector passage says so.
- RED: 3 new tests failed; GREEN. 4 of 4 mutants killed.
- Measured: the 68 bank and insurer tickers re-collected offline with head's code and with the fix on two DB copies,
  engine over all 502. 19 become general: APO, ARES, BLK, BX, CBOE, CME, COIN, HOOD, IBKR, ICE, IVZ, KKR, NDAQ, TROW
  (bank) and CI, CNC, ELV, HUM, UNH (insurance). 19 medians, 18 verdicts (most of them first verdicts; CI expensive to
  fair, CNC fair to cheap, COIN fair to expensive, IVZ expensive to fair), 14 owner-earnings verdicts and 5 labels
  (CBOE far above to near, CME above to near, HUM above to far above, IVZ far above to above, UNH below to near). The
  oracle on the fix's copy: level 1 0 of 2,041, level 2 3 (as before).
- It reaches the user's DB at each company's next collection (the sector is stored then).
Evidence: %LOCALAPPDATA%\stockdb-qa\q9\out; `qa/evidence/q9-mutants.json`.
Result: Q9 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2789 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(mappings): a finance SIC without deposits, and managed care, are general companies (Q9)
Next: apply BUG-260 (its worker is done), BUG-049 when its worker reports.

## Iteration 147: 2026-11-03 00:41: fix (BUG-260)
Picked: BUG-260 (P2), prepared by an opus worker.
Did: `xbrl_parser._cash_parts_set_aside`, after BUG-161's step: a filing's Cash is set aside on its dates where, on one
of them, its restricted-cash total agrees within 0.5% with a cash-and-equivalents figure above Cash that this filing or
an earlier one tags there (CashAndCashEquivalentsAtCarryingValue, CashCashEquivalentsAndShortTermInvestments,
CashAndCashEquivalentsFairValueDisclosure, or Cash plus CashEquivalentsAtCarryingValue). The total then holds no
restricted cash and is the balance sheet's line. README's Cash note says so.
- RED: 5 failed of the new tests (5 guards pass); GREEN. Mutants, by me on the checkout: BUG-260's 10, the reshaped
  BUG-161 (1) and BUG-170/267/161/142 (4) specs, BUG-290's 17, BUG-252's 11, BUG-170's 17, BUG-171's 31: all killed.
  The worker's look-ahead: 0 cells.
- The worker's census: 120 records at 4 filers (CF, TGT, GEN, KLAC vintages); ES, HIG, PGR, VRT, AIG, PNC, FSLR unchanged.
  TGT FY2025 cash $0.276B to $4.762B (net debt $11.771B to $7.285B), CF FY2024 $0.168B to $1.614B. On DB copies (at
  e5c8dad; cash reaches no model's median): no median, verdict, owner-earnings verdict or label; EPV and EV/EBITDA bands
  at CF, TGT, GEN; composites through ranks.
- Residual: TGT's FY2018-19 annual and its 2019-02-02 quarter keep $0.337B/$0.359B: the FY2018 10-K tags its line
  under unmapped tags with no total (as BUG-261).
- It reaches the user's DB at each company's next collection.
Evidence: `qa/evidence/bug260-{investigation,verify-mine}.txt`, `qa/evidence/bug260*-mutants.json`.
Result: BUG-260 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2797 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(parsers): Cash a balance sheet's total shows to be a part gives way (BUG-260)
Next: BUG-049 when its worker reports; inline BUG-271 or Q16.

## Iteration 148: 2026-11-03 00:46: fix (BUG-049, decided: option a)
Picked: BUG-049 (P2), prepared by an opus worker (rebased twice as HEAD moved).
Did: DDM's growth history is SEC's dividends_per_share over the valuation's fiscal years, with the EPS's split
normalisation and divided by the non-split factors after each year end (as Yahoo's payments are); a year SEC lacks, or
whose figure holds at most one of the year's two or more payments, takes Yahoo's payments summed. Leading years where
the dividend started or restarted are skipped; fewer than 4 years, no CAGR. The TTM stays Yahoo's. New assumption
`dividend_growth_years`. README's DDM row and the spec say so. The oracle follows in its own commit first (e210394),
saying it encodes the fix's two thresholds.
- Spin-offs: SEC's figures are put on the basis of Yahoo's payments, which keeps today's spin-off treatment (the
  decision changed the history's source, not the spin-off policy; as declared, every spin-off would read as a cut).
- RED: 23 failed; GREEN. Mutants, by me on the checkout: BUG-049's 11, and Q8's, BUG-007's, BUG-172's, BUG-245's,
  BUG-246's, BUG-303's and Q2/Q5's specs: all killed.
- Measured by the worker on DB copies (at 4492f06; identical on 6027364): 95 DDM rows and 54 medians move; no verdict,
  owner-earnings verdict or label. Up: CRH, CBOE, GEN, EG, CB... (Yahoo missing payments at CBOE, ALLE, TEL, STE, A, HUM);
  down: COST, CEG, FERG, APO, ACN... The new oracle: 78 level-2 rows on head's copy, 5 with the fix (EG's truncated
  history, and the 4 known).
- Residuals: COST and FERG (a special at a CAGR endpoint: Q3), ACN (Yahoo lacks 2 payments in a year SEC has no figure
  for: Q4), CEG (its opening year is partial: 3 years, no CAGR), a schedule-change year, slip noise in fallback years.
Evidence: `qa/evidence/bug049-{investigation,verify-mine}.txt`; %LOCALAPPDATA%\stockdb-qa\bug049\out.
Result: BUG-049 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2808 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(valuation): DDM's growth history comes from SEC's dividends per share (BUG-049)
Next: Q3 and Q4 (DDM's specials and incomplete histories, now on this history); code review 25 after 1 more fix.

## Iteration 149: 2026-11-03 08:14: fix (BUG-305, BUG-306; P3s)
Picked: Q3 with Q4, and Q16, to opus workers; inline two related P3s from code review 24 on the Graham model.
Did: BUG-305: Graham's bear window is the last 3 fiscal years on EPS alone (book value only for the latest year), so
a loss year without equity still makes the bear N/A. BUG-306: the tangible Graham docstring, USAGE_GUIDE's model table
and growth line, and renderVAL's JSDoc describe BUG-007, BUG-246, BUG-172, Q2/Q5 and Q8 as they are.
- RED: BUG-305's test failed (bear 30.0); GREEN. 1 of 1 mutant; BUG-007's spec reshaped for the new line (its
  "whole history" mutant quoted the old one): 4 of 4; BUG-246's 3 of 3.
- No case of BUG-305 on today's data (code review 24's probe), so no measurement.
- The three workers (Q3/Q4, Q16, code review 25) were stopped by the API's usage limit mid-run; resumed after it.
Evidence: `qa/evidence/bug305-mutants.json`, `qa/evidence/bug007-mutants.json`.
Result: BUG-305 and BUG-306 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2809 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(valuation): Graham's bear window is the last three years on EPS alone; docs (BUG-305, BUG-306)
Next: code review 25, Q3/Q4 and Q16 as their workers report; BUG-271, -274, -295, Q7, Q17 and the P3s.

## Iteration 150: 2026-11-03 08:22: fix (Q7, decided; BUG-051 with it)
Picked: Q7 (implemented as a P2), inline.
Did: `_total_shares` takes market cap / price whenever it is more than SHARE_CLASS_GAP (2%) above Yahoo's count: every
class and unit counts. The 2-5% tiebreaker on the latest FY's count (SHARE_SOURCE_GAP), which followed that count's
drift (BUG-051), is gone. The oracle follows in its own commit first.
- RED: MRVL's case failed (the tiebreaker took Yahoo's count); GREEN, with a 1.5% guard case. 2 of 2 mutants.
- Measured on two DB copies, engine over all 502: one median, MRVL base 20.94 to 20.62 (expensive either way); no
  verdict, owner-earnings verdict or label. The oracle: 6 level-2 rows on head's copy (MRVL's DCF new), 5 with the fix.
Evidence: %LOCALAPPDATA%\stockdb-qa\q7\out; `qa/evidence/q7-mutants.json`.
Result: Q7 VERIFIED; BUG-051 VERIFIED with it.
Gates: ruff ✓ mypy ✓ pytest 2810 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(valuation): per-share values count every share class and unit (Q7, BUG-051)
Next: record code review 25 (2 Important) and fix them.

## Iteration 151: 2026-11-03 08:23: code review 25
Picked: code review 25 (seven fixes since review 24: BUG-304, Q1, Q2/Q5, Q8, Q9, BUG-260, BUG-049, and BUG-305/306).
Did: an opus reviewer read `git diff b2ef0ff..92ab897` read-only, wrote failing probes on an export and scanned a DB
copy's DDM rows.
- Critical: none. Important: BUG-309 (Q9 and a failed companyfacts request), BUG-310 (Q8 and three indicators;
  decided by the loop's recommendation). Minor: BUG-311..315.
- Checked clean: BUG-304 matches the screener's SQL; Q1; every growth caller and the displays; Q8's engine path; Q9's
  deposit tags; BUG-260's look-ahead guard; BUG-049's basis and None paths; BUG-305; 3.9 syntax.
Evidence: `qa/evidence/review25.txt`; %LOCALAPPDATA%\stockdb-qa\review25.
Result: review 25 open on BUG-309 and BUG-310 until fixed.
Gates: no code change | CI: PR #29
Next: BUG-309, then BUG-310.

## Iteration 152: 2026-11-03 08:31: fix (BUG-309, code review 25's Important 1)
Picked: BUG-309 (P2), inline.
Did: after `merge_sec_data`, a bank by SIC alone (no companyfacts: a failed request) keeps the stored sector when it
isn't bank, with a warning, as a failed submissions request already does; with nothing stored the SIC decides, and
facts that tag deposits decide over a stored sector.
- RED: the reviewer's case failed (bank, bank); GREEN with 3 tests. 2 of 2 mutants (the second needed the third test).
- Nothing moves on today's data: the rule acts only when companyfacts fails.
Evidence: `qa/evidence/bug309-mutants.json`.
Result: BUG-309 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2813 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(fetchers): a failed companyfacts request keeps the stored sector (BUG-309)
Next: BUG-310 (decided).

## Iteration 153: 2026-11-03 08:40: fix (BUG-310, decided; code review 25's Important 2)
Picked: BUG-310 (P2), inline.
Did: `compute_indicators` applies `stale_basis_reason` to every indicator's result with a basis fiscal year (reverse
DCF, EPV, NCAV, the tangible Graham number); the median P/S value's trailing-year basis carries none. README says so.
- RED: 2 new tests failed (reverse DCF and NCAV applicable in 2029 on FY2025); GREEN. 1 of 1 mutant; Q8's 4 still killed.
- Nothing moves on today's data (no basis that old, iteration 145).
Evidence: `qa/evidence/bug310-mutants.json`.
Result: BUG-310 VERIFIED; code review 25 closed with no open Critical or Important finding.
Gates: ruff ✓ mypy ✓ pytest 2815 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(valuation): every fiscal-year indicator follows the models' age rule (BUG-310)
Next: Q3/Q4 and Q16 as their workers report; BUG-271, BUG-274, BUG-295, Q17 and the P3s.

## Iteration 154: 2026-11-03 08:51: fix (BUG-312, BUG-313, BUG-314; P3s from code review 25)
Picked: three related P3s (Q2's and Q9's loose ends), inline; dispatched BUG-271 to a worker first.
Did: BUG-312: the ERN tab labels Yahoo's earningsGrowth "Quarterly Earnings Growth (YoY)", with a tooltip saying it is
no forecast. BUG-313: the coverage report classifies with the companyfacts it holds (Q9). BUG-314: the valuation and
owner-earnings specs state Q2/Q5's growth rule; inputs.py no longer loads analyst_growth (the field stays, unread).
- RED: the two new tests failed before the change (the label; the coverage report's bank); GREEN. 2 of 2 mutants.
- Nothing moves in the valuations (analyst_growth was unread since Q2).
Evidence: `qa/evidence/bug312-313-mutants.json`.
Result: BUG-312, BUG-313, BUG-314 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2817 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix: Q2's and Q9's loose ends: the ERN label, the coverage report, the specs (BUG-312..314)
Next: the workers' Q3/Q4, Q16 and BUG-271; inline BUG-274 or the P3s.

## Iteration 155: 2026-11-03 09:04: fix (BUG-137, BUG-138; P3s)
Picked: two related P3s in the web's number formats, inline.
Did: `fmt_price` puts a negative's sign before the dollar ("-$10.87"), as `fmt_money` does; `fmt_signed_price` is now
the same. `_suffixed` reads a trillion or more in T ("$3.68T" for MSFT's market cap, not "$3676.66B").
- RED: 2 new tests failed; GREEN; the 936 web tests pass. 2 of 2 mutants.
Evidence: `qa/evidence/bug137-138-mutants.json`.
Result: BUG-137 and BUG-138 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2819 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(web): a negative price's sign before the dollar, and trillions in T (BUG-137, BUG-138)
Next: the workers' results; inline P3s.

## Iteration 156: 2026-11-03 09:13: fix (BUG-046, BUG-166; P3s)
Picked: two CLI P3s, inline.
Did: BUG-046: `stock-web` parses its arguments: `--help` prints the environment variables it reads and starts nothing,
an unknown argument is refused (exit 2) rather than ignored. BUG-166: `diagnose.py` prints a canonical share-unit
field as a count ("14.77B"), money as before ("$391.00B").
- RED: 3 new tests failed (uvicorn.run patched out: no server started); GREEN. 2 of 2 mutants.
Evidence: `qa/evidence/bug046-166-mutants.json`.
Result: BUG-046 and BUG-166 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2822 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(cli): stock-web --help starts nothing; diagnose prints share counts as counts (BUG-046, BUG-166)
Next: apply Q16 (its worker is done); Q3/Q4 and BUG-271 as their workers report.

## Iteration 157: 2026-11-04 12:43: fix (Q16, decided)
Picked: Q16 (implemented as a P2), prepared by an opus worker.
Did: a canonical field `net_income_to_common` (NetIncomeLossAvailableToCommonStockholdersBasic), parsed into the annual,
vintage, quarterly and TTM records (a new column, migrated into old DBs); a figure more than 10% from its own filing's
EPS x count is not read (BUG-252's test; no check where |EPS| < 0.10). The history's P/E takes it where the trailing
year has it, else net income (`TTMPoint.earnings`). net_income's own tag order is unchanged. README and the history
spec say so.
- RED: 11 failed of 13 new tests; GREEN. Mutants, by me on the checkout: Q16's 14, BUG-252's 11, BUG-260's 10,
  BUG-290's 17, BUG-249's 8, BUG-248's 5: all killed. The worker's look-ahead (with the new field): 0 cells.
- Census: no other field or tag moves; 3,353 annual and 10,052 TTM records gain the figure. On DB copies (303
  re-collected, at 92ab897): valuations identical (0 medians, verdicts, owner-earnings verdicts); 27 historical values,
  2 labels (GEHC near to below, SRE above to far above, with a new price_far_above_value). history_vs_yahoo P/E within
  10%: 389/455 to 397/455 (gate 88%, still 4 short); ALB, MCHP, PSA, VST, KKR nearer Yahoo; ARES farther (its
  mandatory convertible preferred).
- Residuals: TDG tags to-common only in its 10-Ks (its TTM keeps net income); a filer tagging it in some quarters only
  switches basis month to month.
Evidence: `qa/evidence/q16-{investigation,verify-mine}.txt`; %LOCALAPPDATA%\stockdb-qa\q16\out.
Result: Q16 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2835 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(valuation): the history's P/E on net income to common (Q16)
Next: Q3/Q4 and BUG-271 (their workers resumed after the usage limit); code review 26 after this (5 fixes since 25).

## Iteration 158: 2026-11-04 12:51: fix (BUG-284, BUG-158; P3s)
Picked: two related ops P3s, inline.
Did: `AppConfig.__post_init__` no longer makes data/output/{json,csv} and data/cache: `default_config` is built at
import, so any import (a test, a scratch tree, a read-only web browser) left them in the working directory. The
writers make their own folders (the exporters on construction, the SEC cache on write, the database's parent).
- RED: 2 new tests failed (folders after an import; after a web session); GREEN, with a guard that an exporter still
  makes its folder. 1 of 1 mutant.
Evidence: `qa/evidence/bug284-158-mutants.json`.
Result: BUG-284 and BUG-158 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2838 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(config): importing the configuration makes no folders (BUG-284, BUG-158)
Next: the workers' results (Q3/Q4, BUG-271, review 26); inline P3s.

## Iteration 159: 2026-11-04 13:01: fix (BUG-069, BUG-283; P3s) and code review 26
Picked: two P3s on /api/quality/runs, inline; then code review 26's report.
Did: `Reader.collection_runs` always gives `warnings` (a list, [] on a database without the column: BUG-069) and gives
`incomplete` as an object, not its JSON text (BUG-283); the FA tab's note now also shows the run's "SEC EDGAR: the
companyfacts lack ..." warning (BUG-283's second half).
- RED: the 2 API tests failed (KeyError; a string); GREEN; the FA test written after its fix, proven by its mutant.
  3 of 3 mutants.
- Code review 26 (92ab897..95a0ddf: Q7, BUG-309, -310, -312..314, -137/138, -046/166, Q16): no Critical or Important
  finding. Minors logged: BUG-316 (proven synthetic), BUG-317 (docs), BUG-318 (the indicators oracle). Checked clean:
  Q16 vs BUG-252, the quarterly differencing, the migration and every reader, BUG-137/138's consumers, Q7's, BUG-310's,
  BUG-309, BUG-046/166, 3.9 syntax, no new look-ahead. It ran 21 targeted test files (952 passed); RAM kept it off the
  full suite and real data.
Evidence: `qa/evidence/bug069-283-mutants.json`, `qa/evidence/review26.txt`.
Result: BUG-069 and BUG-283 VERIFIED; code review 26 closed with no open Critical or Important finding.
Gates: ruff ✓ mypy ✓ pytest 2841 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(web): the runs API's warnings and incomplete; FA shows the SEC's lag (BUG-069, BUG-283)
Next: the workers' Q3/Q4 and BUG-271; inline BUG-316..318 and the P3s.

## Iteration 160: 2026-11-04 13:14: fix (BUG-316; P3 from code review 26)
Picked: BUG-316, inline.
Did: `_annual_filings` takes the facts no record reads (`_to_common_contradicted`) and skips them; the restore step
(`_restore_agreed_figures`) passes them, so a contradicted to-common figure can't be put back as a "sign flip".
- RED: the reviewer's case failed (+$50M restored); GREEN. Mutants: BUG-316's 1, and Q16's 14, BUG-252's 11, BUG-260's
  10, BUG-290's 17, BUG-171's 31, BUG-170's 17: all killed.
- Not searched on real data (code review 26 found the shape rare); the parser reads fewer facts, so no look-ahead risk.
Evidence: `qa/evidence/bug316-mutants.json`.
Result: BUG-316 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2842 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(parsers): the restore step skips a to-common figure no record reads (BUG-316)
Next: BUG-317, BUG-318; the workers' Q3/Q4 and BUG-271.

## Iteration 161: 2026-11-04 13:23: fix (BUG-317, BUG-318; P3s from code review 26)
Picked: the two remaining Minors of code review 26, inline.
Did: BUG-317: USAGE_GUIDE labels Yahoo's earningsGrowth "Quarterly Earnings Growth (YoY)", no forecast (Q2); its Lynch
example measures growth as the EPS CAGR of up to 5 fiscal years; EPV's shares_source list adds `market_cap / price`;
the valuation oracle's comment describes Q7's rule. BUG-318: the indicators oracle applies Q8/BUG-310's age rule to
the reverse DCF, EPV, NCAV and the tangible Graham number (its own basis years, dated by the latest snapshot).
- The indicators oracle on a DB copy (q8's fix.db): 12 of 12 gates pass (no basis that old today).
Result: BUG-317 and BUG-318 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2842 passed, 1 skipped | CI: PR #29
Commit: (this commit) docs: Q2's and Q7's rules in USAGE_GUIDE and the oracles; the indicators oracle's age rule (BUG-317, BUG-318)
Next: the workers' Q3/Q4 and BUG-271; the P3s.

## Iteration 162: 2026-11-04 13:36: fix (BUG-197, BUG-199; P3s)
Picked: two quality-score P3s, inline; dispatched BUG-274 (P2, D&A) to an opus worker first.
Did: BUG-197: the Sloan ratio is N/A, "not meaningful for banks/insurers", as Beneish M is (accruals leave financials
out); README says so. BUG-199: the gross-margin-decline sign falls back on revenue less cost of revenue, as the scores'
gross margin does.
- RED: 2 new tests failed; GREEN; one existing test that pinned a bank's Sloan ratio now pins its N/A. 2 of 2 mutants.
- Measured on two DB copies, engine over all 502: 68 banks' and insurers' Sloan ratios become N/A and 7 sloan_high
  warnings go; no composite, median, verdict or label moves.
Evidence: %LOCALAPPDATA%\stockdb-qa\bug197\out; `qa/evidence/bug197-199-mutants.json`.
Result: BUG-197 and BUG-199 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2844 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(scores): no Sloan ratio for banks and insurers; the gross-margin sign's fallback (BUG-197, BUG-199)
Next: the workers' Q3/Q4, BUG-271, BUG-274; the P3s.

## Iteration 163: 2026-11-04 13:49: fix (BUG-194, BUG-200; P3s)
Picked: two quality-score P3s, inline.
Did: BUG-194: FCF/share and book/share get their 3- and 10-year CAGRs, as the plan asks for every series (four new
quality_scores columns, migrated into old tables; the STAT growth table fills its "—" cells from them). BUG-200: the
profitability rank's profitable years is a share of the last 5 to 10 years, not a count. README says so.
- RED: BUG-194's store test and BUG-200's test failed; GREEN. 3 of 3 mutants (the growth list's, written in the same
  step as its test, proven by its mutant).
- Measured on two DB copies, engine over all 502: 16 profitability ranks, 18 industry ones, 12 composites and 15
  industry composites move; no median, verdict or label.
Evidence: %LOCALAPPDATA%\stockdb-qa\bug194\out; `qa/evidence/bug194-200-mutants.json`.
Result: BUG-194 and BUG-200 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2846 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(scores): FCF and book CAGRs over 3 and 10 years; profitable years as a share (BUG-194, BUG-200)
Next: apply Q3/Q4 (its worker is done); BUG-271 and BUG-274 as they report.

## Iteration 164: 2026-11-04 14:05: fix (Q3 with Q4, decided)
Picked: Q3 and Q4 (implemented as P2s), one unit, prepared by an opus worker on BUG-049's history.
Did: Q3 option (c): a payment over 3x the median of the payments in the 365 days on each side is a one-off (both sides
must exist, so the latest payment never is: it could be a raise) unless a payment over 3x its regular level fell
within 91 days of its anniversary in 2 of the 3 years before (PGR's, PCAR's, WRB's, CME's recurring ones stay); where
the special took a regular payment's slot only its excess goes (HST). One-offs leave the TTM and the CAGR's endpoints
(SEC's figure only where it holds them). Q4 option (c): `load_inputs` reruns the completeness check (BUG-012) on the
stored payments and DDM is N/A, "dividend history incomplete (Yahoo is missing payments in FY...)", where a flagged gap
reaches the TTM window or a growth year read from Yahoo's payments; a year without its own SEC figure is measured
against the year before's (ACN). The oracle follows in its own commit first (85bea87), naming the fix's heuristics.
- Reading of Q4: keyed on the gap, not "for as long as the check fires" (that would keep CB N/A to about FY2030 after
  its TTM and growth are sound again); both give the same rows today.
- RED: 16 failed (on the right files: my first RED run named two wrong ones); GREEN. Mutants, by me: Q3/Q4's 25,
  BUG-049's 11, BUG-007's 4, BUG-173's 9, BUG-245's 9, Q7's 2, Q8's 4: all killed.
- Measured by the worker on DB copies (at 05d77a4; its files unchanged to here): DDM N/A at ACN, ALLE, AON, CB, CBOE,
  EG, JCI, STE, TT; values COST +53%, CPT +18%, VMRK +17%, HST -43%; 12 medians; 4 verdicts (ACN, AON, CPT expensive
  to fair; EG fair to cheap); no owner-earnings verdict or label. The new oracle: 17 level-2 rows on head's copy, the
  4 known with the fix.
- BUG-040 (the slip rule) is moot since BUG-049; closed with it.
- Residuals: FERG's 1.5x special served with an interim payment; a special that is the latest payment stays until one
  follows; a new variable programme's first years read as one-offs.
Evidence: `qa/evidence/q3q4-{investigation,verify-mine}.txt`; %LOCALAPPDATA%\stockdb-qa\q3q4\out.
Result: Q3 and Q4 VERIFIED; BUG-040 VERIFIED (moot).
Gates: ruff ✓ mypy ✓ pytest 2869 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(valuation): DDM leaves one-off specials out and refuses an incomplete history (Q3, Q4)
Next: BUG-271 and BUG-274 as their workers report; code review 27 (5 units since 26: BUG-316, -317/318, -197/199,
-194/200, Q3/Q4); BUG-295 with Q17.

## Iteration 165: 2026-11-06 10:30: fix (BUG-180, BUG-181, BUG-182; P3s), then paused
Picked: three P3s in the VAL tab's history section, inline.
Did: BUG-180: with no live price the pill reads "No live price", not "Price None historical value". BUG-181: a full
10-year window with gaps reads "10 years (49 months with a value)", not as a short history. BUG-182: the section says
the day its history was computed ("Computed 2025-04-01"), so rows a failed computation left stand out.
- RED: 3 new tests failed; GREEN. 3 of 3 mutants.
Result: BUG-180, BUG-181, BUG-182 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2872 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(web): the VAL history's no-price state, gapped windows and its computed day (BUG-180..182)
Paused: the user said "that all for now, save, commit, push". The Ralph loop is stopped. Three agents stopped at the
API usage limit, their work saved in scratch: BUG-271 (%LOCALAPPDATA%\stockdb-qa\bug271), BUG-274
(...\bug274) and code review 27 (scope 95a0ddf..1cb9a5d). Left: P2s BUG-271, BUG-274, BUG-295 (with Q17, decided),
151 P3s, then the convergence sweeps (LOOP_PROMPT section 9).


## Iteration 166: 2026-11-12 19:20: code review 27
Picked: code review 27 (95a0ddf..bf7e23e, 10 commits: BUG-284/158, -069/283, -316, -317/318, -197/199, -194/200,
Q3/Q4, BUG-180..182), restarted after the usage limit stopped it.
Did: an opus reviewer read the range (`qa/evidence/review27.txt`); free RAM stayed at 1.1-1.5 GB, so no tests ran:
findings are by reading, with probe tests written in %LOCALAPPDATA%\stockdb-qa\review27. Important 1 confirmed by the
orchestrator in the code (scores.py `_NOT_SCORED`, scores_oracle.py `check_sloan`, `same`).
Result: no Critical; Important 1 -> BUG-321 (P2); Minors -> BUG-322 to BUG-326 (P3).
Gates: unchanged (qa/ only) | CI: PR #29
Commit: (this commit) chore(qa): code review 27 recorded; one Important finding (BUG-321)
Next: BUG-271 (applied, waiting on the full suite for RAM); BUG-274 (worker); BUG-321.

## Iteration 167: 2026-11-12 19:42: fix (BUG-271)
Picked: the oldest open P2; its worker's fix, saved at the usage limit (`%LOCALAPPDATA%\stockdb-qa\bug271`), resumed.
Did: the as-of view no longer takes a later 10-K's narrower comparative over the year's own figure: each vintage keeps
its figures' tags (`source_tags`), a lesser-ranked figure under half the held one is set aside, and the debt is read as
one filing's view. The worker's exported diff predated its last refactor; the final asof.py and test file were taken
from its fix2 tree (the mutant spec's form; mypy clean). The full suite caught one test pinning the old view:
test_the_as_of_view_reads_each_10ks_debt_in_its_window[AEP] read $28.836B after the later 10-K (the paper beside
the maturities, without $0.728B of borrowings); it now reads the balance sheet's $29.564B, the first 10-K's view
(the later maturities, $1.599B under a lesser tag, are under half the $4.437B held). Expectation and comment updated.
- RED: 10 of 95 failed on HEAD's src; GREEN. 22 of 22 mutants (qa/evidence/bug271-mutants.json).
- Measured by the worker on backup-API copies, offline, all 502: stored tables unchanged but for the new column (and
  BUG-277's hash order); no valuation reads the as-of view, so no median, verdict, owner-earnings verdict or label
  moves. As-of reads: 649 figures move, 198 as of today; debt under half the annual record's 23 -> 0. Look-ahead 0.
- New: BUG-319 (P2, the annual record's narrow concepts: PHM, PSX debt; FITB revenue), BUG-320 (P3).
Result: BUG-271 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2889 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(asof): a later filing's narrower figure doesn't replace the year's own; debt read from one filing (BUG-271)
Next: BUG-274 (worker); BUG-321 (the scores oracle's Sloan).

## Iteration 168: 2026-11-12 19:43: fix (BUG-321, with BUG-326)
Picked: code review 27's Important finding, inline; BUG-326 rides along (the same spec).
Did: the quality-scores spec gives Sloan BUG-197's exception (N/A for banks and insurers, as Beneish M) and the share
of profitable years (BUG-200); the scores oracle takes `NO_SLOAN = FINANCIALS` in `check_sloan` and in the severe signs
it expects. The code was already right (668d28c); this is the oracle catching up, so it is its own commit.
- On the BUG-194 worker's DB copy (scored by code with BUG-197): HEAD's oracle fails Sloan 434/502 and expects a
  BRO sloan_high the code doesn't fire; the new oracle passes Sloan 502/502 with no severe-sign mismatch.
- Both oracles still fail 3 gates on EG alone (per-share rows FY2015-19, 4 CAGRs, predictability): the copy's EG
  rows predate BUG-252, whose fix reaches the user's DB at EG's next collection (iteration 138: EG agrees fully on a
  re-collected copy). Not a code disagreement.
Result: BUG-321 and BUG-326 VERIFIED.
Gates: ruff ✓ (qa/oracle) | CI: PR #29
Commit: (this commit) test(qa): the scores oracle and spec leave Sloan out for banks and insurers (BUG-321, BUG-326)
Next: BUG-274 (worker); BUG-319; the P3s from review 27 (BUG-322..325).

## Iteration 169: 2026-11-12 20:28: fix (BUG-324, BUG-325; P3s from code review 27)
Picked: two of review 27's Minors, inline, while the BUG-274 worker reworks its fix and the BUG-319 worker
investigates.
Did: BUG-324: the BUG-194 store test now reads the four 3- and 10-year FCF and book CAGRs back (0.08 each on the seed),
not only the columns; the review's mutant (the names out of QUALITY_COLUMNS, stored NULL) fails it, the code passes.
BUG-325: Q4's entry gains a Reading line: DDM N/A where the gap touches what DDM reads (the TTM or a Yahoo growth
year), not for as long as the check fires; the same rows today; pinned by an existing test.
Result: BUG-324 and BUG-325 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2889 passed, 1 skipped | CI: PR #29
Commit: (this commit) test(scores): the new CAGRs are read back from the store; Q4's reading on its entry (BUG-324, BUG-325)
Next: BUG-274 (worker, rework); BUG-319 (worker); BUG-322, BUG-323.

## Iteration 170: 2026-11-12 20:38: fix (BUG-322, BUG-323; P3s from code review 27)
Picked: review 27's two UI Minors, inline.
Did: BUG-322: FA and VAL show every SEC gap note of the latest run, each on its own line (`_sec_gap_notes`, a list;
the templates loop), so the SEC-lag note no longer hides BUG-066's stale or no-annual explanation. BUG-323: a window
shorter than ten years with gaps reads "since 2018-01 (49 of 87 months with a value)", not "(49 months)"; a window
without gaps reads as before.
- RED: 2 new tests failed on HEAD (the stale note missing; "(49 months)"); GREEN. Mutants by hand, BUG-323: 3 of 3
  (n < span, n <= span + 1, the branch off); BUG-322's first-only reading is its RED.
Result: BUG-322 and BUG-323 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2891 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(web): every SEC gap note on FA and VAL; a gapped short window counts its months (BUG-322, BUG-323)
Next: BUG-274 (worker, rework); BUG-319 (worker); Q17.

## Iteration 171: 2026-11-13 00:11: fix (BUG-274)
Picked: the oldest open P2 with a fix ready; its worker resumed after the usage limit, then sent back once.
Did: a D&A "total" larger than the amortization is read as the depreciation line where the filings show it, and the
amortization joins it. Round 1 was not applied: it made HLT's Q4 2016 D&A negative (a restated period matched against
the original by chance) and replaced net add-backs (BMY, PNC) and other bases (IP, CTAS) with gross figures. Round 2
adds a same-revenue test for an earlier filing's evidence, corroboration for (a)/(c), entry under the line's own tag,
and a census of negatives and halvings (0 of each).
- RED: 13 of 310 failed on HEAD's src (14 on round 1's code, the HLT test among them); GREEN. 32 of 32 mutants; BUG-170's
  spec reshaped for this code (qa/evidence/bug170-mutants.json, 17 of 17). Look-ahead 0.
- Census and DB copies: D&A only (annual 95 cells at 19 filers); 0 medians, verdicts or labels; one owner-earnings
  verdict, HUM expensive -> fair; 5 historical values move within their labels; HD composite 42 -> 44.
- GE FY2022-25, the title's case, is undecidable from the facts: residual, with WELL, VRSK, BKNG, SCHW FY2022-23.
- New: BUG-327 (P2, UPS's round D&A figures).
Result: BUG-274 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2916 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(parsers): a D&A "total" the filings show to be the depreciation line takes the amortization (BUG-274)
Next: code review 28 (5 fixes since 27); BUG-319 (its worker's measurement, then apply).

## Iteration 172: 2026-11-13 00:26: fix (BUG-319, long-term debt)
Picked: the P2 BUG-271's census found; an opus worker, its heavy step held until BUG-274's measurement was done.
Did: long-term debt reads only figures on the filing's balance-sheet dates and sets aside a part tagged above the line
beside it (`_debt_on_balance_sheet_dates`, `_debt_parts_set_aside` in `_filer_facts`): PHM FY2021-25 $0.03-0.08B ->
$1.6-2.0B, PSX FY2015 $1.1B -> $8.843B, ECHO FY2024 $1.98B -> $25.66B, TGT, GNRC, BIIB, PLD and 8 more (20 annual
cells at 15 filers). The bank revenue and HSY share cases are other causes: BUG-328, BUG-329 (P2).
- RED: 10 of 327 failed on 5efa1be's src; GREEN. 17 of 17 mutants; two existing specs reshaped for the new chain
  (qa/evidence/bug260-reshaped-bug319-mutants.json, bug260-bug170-bug267-bug161-bug142-bug319-mutants.json). Look-ahead 0.
- DB copies (with BUG-274), 55 tickers re-collected offline, the engine over 502: 0 medians, verdicts, owner-earnings
  verdicts or labels; PHM FY2025 total debt $0.044B -> $1.631B, EV/EBITDA 6.99 -> 7.52, Piotroski 3 -> 4 (its
  piotroski_low warning gone); 312 valuation_history months at 21 tickers, latest month at PHM and PLD only. The
  valuation oracle's output identical on both.
- New: BUG-328, BUG-329 (P2); BUG-330, BUG-331 (P3).
Result: BUG-319 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2933 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(parsers): long-term debt reads the balance sheet's date and sets aside a part tagged above the line (BUG-319)
Next: code review 28 (running); BUG-327, BUG-328, BUG-329; Q17.

## Iteration 173: 2026-11-13 00:26: code review 28
Picked: code review 28 (bf7e23e..5efa1be: review 27's record, BUG-271, BUG-321/326, BUG-324/325, BUG-322/323, BUG-274).
Did: an opus reviewer (`qa/evidence/review28.txt`); 5 probe tests, each failing at HEAD; the six touched test files
pass (499). Free RAM 4.3 GB; no full suite or DB run.
Result: no Critical; Important 1 -> BUG-332 (P2, a regression of BUG-274: the year in progress's 10-Qs stay on the old
D&A basis, so the latest TTM mixes two; SWK $440.1M for $496.3M); Minors -> BUG-333, BUG-334 (P3); Minor 3 joins
BUG-320. BUG-274's worker prepares BUG-332 and BUG-333.
Gates: unchanged (qa/ only) | CI: PR #29
Commit: (this commit) chore(qa): code review 28 recorded; one Important finding (BUG-332)
Next: BUG-332 (worker); BUG-327, BUG-328, BUG-329; Q17.

## Iteration 174: 2026-11-13 04:57: fix (BUG-332, BUG-333; code review 28's D&A findings)
Picked: review 28's Important finding, a regression of BUG-274, with its Minor 1; BUG-274's worker.
Did: a fiscal year with no 10-K yet now reads its 10-Qs as the last earlier 10-K was read (with no earlier 10-K, by
the 10-Qs' own evidence), so the year in progress and the year before sit on one D&A basis; the LMT guard now runs
before the 10-Q gate reads the year's 10-K. Only quarterly records move: HUM Q1 2026 163 -> 194; SWK Q1/Q2 2026
84.4/101.8 -> 113.0/129.4 (TTM to 2026-07-04 $440.1M -> $496.3M); DDOG Q1/Q2 2026. The "own evidence for every year"
variant was rejected: it re-mixes where the last 10-K kept its line.
- RED: 2 of 330 failed on 33d60b1; GREEN. 36 of 36 mutants (qa/evidence/bug332-mutants.json supersedes bug274's); bug319
  17 of 17. Look-ahead 0. Negatives and halvings 0. A new basis-mixing census: 6 latest-year flips -> 3 (HD, DVA, NTAP:
  BUG-275's Q4 lumps, noted on its entry).
- DB copies: 0 medians, verdicts, owner-earnings rows or labels; EV/EBITDA SWK 10.85 -> 10.51, HUM 13.31 -> 13.19,
  DDOG; HUM's historical value 316.62 -> 319.04, still "far above".
Result: BUG-332 and BUG-333 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2936 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(parsers): a year with no 10-K yet reads its 10-Qs' D&A as the last 10-K was read (BUG-332, BUG-333)
Next: BUG-328 (worker, measuring); BUG-327, BUG-329; Q17.

## Iteration 175: 2026-11-13 05:30: fix (BUG-328)
Picked: the P2 BUG-319's census found; an opus worker. Its R1 (NTRS's and BNY's 10-Qs read the part at 0.61-0.71)
decided by the loop: the bound 0.8, the gap in the data being 0.776 (a part) to 0.9015 (a total).
Did: a bank's revenue no longer reads the ASC 606 contract revenue of a part of its noninterest income: a revenue fact
under 0.8 of the same filing's net interest income + noninterest income for the period is not read, and the existing
derivation fills it. FITB FY2022 $0.589B -> $8.375B, RF FY2021 $0.104B -> $6.438B, HBAN FY2025 $1.562B -> $8.166B, MTB
FY2025 $1.657B -> $9.690B; NTRS's and BNY's quarters.
- RED: 6 of 342 failed on 55b9bf8's src; GREEN. 17 of 17 mutants; q16's two reshaped (the `_aside` line); bug332 36,
  bug319 17 killed. Look-ahead unchanged (9 cells at JCI, YUM, ICE from BUG-099's rule, the same at HEAD).
- DB copies (6 banks re-collected, the engine over 502): 0 medians, verdicts or owner-earnings verdicts; labels FITB near
  -> far above, HBAN above -> near; quality composites FITB 77.5 -> 55.0, MTB 62.5 -> 80.0, RF 70.0 -> 62.5 and sector
  peers; MTB's revenue-decline warning gone, FITB gains a price/historical-value one. The three oracles as at HEAD.
Result: BUG-328 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2948 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(parsers): a bank's revenue isn't a part of its noninterest income (BUG-328)
Next: BUG-327 (worker); BUG-329; Q17 with BUG-295; code review 29 after 2 more fixes.

## Iteration 176: 2026-11-13 09:53: fix (BUG-327)
Picked: the P2 BUG-274's round 2 found; BUG-274's worker.
Did: a D&A total a filing tags below another total that repeats an earlier filing's figure for the period is a part
(UPS's rounded depreciation), and is set aside beside the larger total from then on (`_da_totals_displaced`). Narrowed
by the all-filer census from 42 filers and 48 negatives/halvings to 23 filers, all moving up, and none negative; the 3
remaining halvings repair head's broken ladders (ELV, AES). The rule is wider than UPS by design: CRM, MCD, PCAR, TSLA,
EXC read the same way (their cash-flow add-backs; spot-checked against Yahoo and known statement figures).
- RED: 6 of 356 failed on 9d476be's src; GREEN. 13 of 13 mutants; bug332 36, bug319 17, bug328 17 killed. Look-ahead 0.
- DB copies (27 tickers re-collected, the engine over 502): 0 medians, verdicts, owner-earnings verdicts; one label,
  TSLA far above -> above (its price_far_above_value warning gone); owner-earnings bases CRM $374.96 -> $516.99, PCAR
  $373.15 -> $268.28, UPS $185.81 -> $187.22, verdicts unchanged; TSLA predictability 1.0 -> 3.0 stars.
Result: BUG-327 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2962 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(parsers): a D&A total a later filing shows to be a part gives way to the full one (BUG-327)
Next: BUG-329 (worker); Q17 with BUG-295; code review 29 after 2 more fixes.

## Iteration 177: 2026-11-13 11:10: fix (BUG-329)
Picked: the P2 BUG-319's census found; an opus worker.
Did: share counts no EPS can check no longer rescale shares outstanding (pass 3 needs a checked count), a new pass 4
puts an unchecked filed count on its neighbours' power of 1000 under tight agreement rules, and the restore step puts
back an earlier weighted count a later filing gives in thousands where the year's shares outstanding agree. HSY FY2009
shares outstanding 227,998 -> 227,998,276, its FY2009-11 weighted counts back to units; BRK-B, CPAY FY2009; quarters at
FITB, HBAN, REGN, TER, C, BRO, TSCO; vintages at NTRS, AMT, DLR, HST. Wider variants (a x10 band; every neighbour
agreeing; an unrestricted restore) measured and rejected.
- RED: 5 of 18 failed on 800bdf3; GREEN. 19 of 19 mutants; bug327, bug252, bug332, bug319, bug328 killed. bug170's 4 and
  bug260-...-bug319's 3 stale mutants went stale with BUG-327 (not this fix): to reshape. Look-ahead as at HEAD.
- DB copies (15 tickers re-collected, the engine over 502): only financials tables move; 0 medians, verdicts,
  owner-earnings verdicts, labels or indicators; EPS unchanged. Three oracles as at HEAD.
Result: BUG-329 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 2980 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(share-scale): an unchecked count doesn't rescale shares outstanding; a later thousands count gives way (BUG-329)
Next: Q17 with BUG-295 (worker); code review 29 (due).

## Iteration 178: 2026-11-13 16:15: fix (Q17 with BUG-295)
Picked: Q17 (decided P2), which unblocks BUG-295; an opus worker on the orchestrator's design.
Did: a collection now reads the reports the SEC's companyfacts lack from each filing's own XBRL instance (every report
of the gap, at most 4; one request each for inline filings), with a new stdlib reader, the SEC's frame rule, a cache
per accession, and the companyfacts winning on any overlap; a failure leaves BUG-251's warning with its reason. One
change from the design: all the gap's reports, not only the latest (C lacks three; the latest alone gives no Q1/Q2).
- Oracle on 8 filings the companyfacts carry: 4,084 of 4,084 facts equal. C's three 2026 quarters recovered live
  (4 requests); 14 of 15 values equal the raw filings (BUG-335).
- RED: the reader module missing (5 collection errors), then 37 failing with the reader alone; GREEN. 52 of 52
  mutants; 11 stale old mutants re-quoted (qa/evidence/q17-stale-reruns.json), 11 killed. Look-ahead 0.
- DB copies (59 gap CIKs' 60 reports; 86 SEC requests in all, through the handler): 62 quarters and TTMs added;
  CLX's FY2026 annual record; median CLX 77.98 -> 64.29, owner earnings expensive -> fair; 14 labels (C's first band
  among them); 0 verdicts.
- New: BUG-335, BUG-336 (P3).
Result: Q17 and BUG-295 VERIFIED. No P0-P2 open.
Gates: ruff ✓ mypy ✓ pytest 3053 passed, 1 skipped | CI: PR #29
Commit: (this commit) feat(sec): a report the companyfacts lack is read from the filing's own XBRL (Q17, BUG-295)
Paused after this unit at the user's request ("after current bug fixing finish, stop for now"). Next on resume: code
review 29 (scope a28be26's predecessors since 33d60b1: BUG-332/333, -328, -327, -329, Q17), reshape the bug170 and
bug260-...-bug319 mutant specs gone stale with BUG-327, then the 157 P3s.

## Iteration 179: 2026-11-18 14:40: CI fix and code review 29
Picked: on resume, PR #29's CI (failing since 2026-11-12), then code review 29 (33d60b1..4724184: BUG-332/333,
BUG-328, BUG-327, BUG-329, Q17 with BUG-295).
Did: 978b5d4 pins the runner to ubuntu-24.04 (26.04's setup-python has no 3.9) and lets the INS plan test read
either SQLite wording of a partial ORDER BY sort (still rejecting a full sort); CI green on 3.9-3.12. An opus reviewer
(`qa/evidence/review29.txt`); 4 probes (3 fail at HEAD, 1 guard passes); the seven touched test files pass (687).
Review 28's I1 and M1 probes now pass. Free RAM 2.5 GB; no full suite or DB run.
Result: no Critical; Important 1 -> BUG-337 (P2, Q17 stores a partial gap as recovered); Minors -> BUG-338, BUG-339,
BUG-340 (P3).
Gates: unchanged (qa/ only) | CI: PR #29 green at 978b5d4
Commit: (this commit) chore(qa): code review 29 recorded; one Important finding (BUG-337)
Next: BUG-337; reshape the stale bug170 and bug260-...-bug319 mutant specs; then the P3s.

## Iteration 180: 2026-11-18 16:05: fix (BUG-337)
Picked: the P2 code review 29 found; an opus worker.
Did: Q17's gap walk now says whether it reached a report the companyfacts carry (`report_gap`); only then is a fully
read gap `recovered`. A gap over four reports, or a pre-Q17 submissions cache that lists no carried report, leaves the
run incomplete for the refresh; the run's warning says so.
- RED: 3 of 16 failed on 45f43b5; GREEN. 12 of 12 mutants (9 new, 3 re-quoting q17 mutants this change made stale);
  q17's other 49 killed; bug251/bug285's 11 stale mutants were already stale at HEAD. Look-ahead not run (nothing
  parsed or dated changed).
- No DB measurement: the same reports are read and merged, so no figure, median, verdict or label can move; the stored
  DB predates Q17 (no `incomplete` column, 0 XBRL-read runs).
Result: BUG-337 VERIFIED. No P0-P2 open.
Gates: ruff ✓ mypy ✓ pytest 3058 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(sec): a gap read from the filings' XBRL is whole only when it reaches a report the companyfacts carry (BUG-337)
Next: reshape the stale bug170 and bug260-...-bug319 mutant specs; then the 160 P3s.

## Iteration 181: 2026-11-18 19:30: fix (BUG-057, BUG-123, BUG-277)
Picked: the user's priority #1 of the P3s ("structural first"): calendar labels that followed Python's hash seed, so
two runs of the same code on the same data disagreed; an opus worker.
Did: `_calendar_from_frames` and `_apply_calendar` follow SEC's own frame rule (end less 180 days for a year, less 45
for a quarter); a year's end is the one most of its flow figures share; frames of other ends and instants no longer
decide a year; ties go to sort order. The end-month fallback (which missed 8,196 annual, 174,321 quarterly and
329,156 instant frames in the cache) is gone.
- RED: 5 of 11 failed on 595dac3 (one runs every shape under PYTHONHASHSEED 0-7 in subprocesses); GREEN. 13 of 13
  mutants; bug252's 11 killed. Look-ahead 0.
- Census and DB copies (all 502 re-collected offline, engine over 502): only calendar_year / calendar_quarter / frame
  move (annual 31 stable cells, vintages 620, quarterly 81 + 306, TTM 14 + 13); 0 medians, verdicts, owner-earnings
  verdicts or labels; valuation oracle identical. The fix is identical under seeds 0 and 4.
- New: BUG-341 (P2: a fiscal-year key holding two fiscal years mixes them; GPN FY2016, LHX 2019), BUG-342, BUG-343 (P3).
Result: BUG-057, BUG-123, BUG-277 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3063 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(parsers): a period's calendar follows SEC's frame rule, not a set's hash order (BUG-057, BUG-123, BUG-277)
Next: the design for priority #2 (one rule for the as-of view and the annual record; the user chose backtesting
semantics); BUG-341.

## Iteration 182: 2026-11-19 00:10: fix (BUG-341)
Picked: the P2 BUG-277's census found, the prerequisite of the as-of snapshots plan (docs/superpowers/plans/
2026-11-18-asof-snapshots.md, whose Task 1 is done on branch feat/asof-snapshots); an opus worker.
Did: a fiscal-year key's record and vintages hold one period (the end most flow fields share; 7-day tolerance);
figures of other periods (recast years, transition balance sheets, fresh-start sheets, reverse-merger predecessors,
strays) are no longer mixed in. KDP 2017 by the majority rule (orchestrator's ruling over the worker's "own year"
variant, which flagged the oracle); transition periods still make no record.
- RED: 12 of 23 failed on 5db1fab; GREEN. 9 of 9 mutants; bug277 13, bug252 11, bug316 1 killed. Look-ahead 0.
- Census and DB copies over 502: 69 annual records, 118 vintages move (16 no longer produced); quarterly/TTM 0;
  0 medians, verdicts, owner-earnings verdicts or labels; model rows DDM TEL and Lynch GPN move; oracle as at HEAD.
- New: BUG-344 (P3, the store keeps rows a newer parse no longer produces).
Result: BUG-341 VERIFIED. No P0-P2 open.
Gates: ruff ✓ mypy ✓ pytest 3075 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(parsers): a fiscal year's record holds one period's figures (BUG-341)
Next: as-of snapshots plan Task 0 (baselines) on the rebased feature branch.

## Iteration 183: 2026-11-19 12:30: fix (BUG-088)
Picked: a P3 in an area the as-of branch (feat/asof-snapshots, held for the user's decision on MCO) doesn't touch;
a sonnet worker, run beside the branch's Task 9.
Did: the suite's network guard refuses every route off the machine (connect, connect_ex, name lookups, the
proactor loop, curl_cffi) and treats 127.0.0.0/8 and ::1 as local.
- RED: 12 failed, 3 errors on HEAD's conftest (the run reached the network through the old guard's gaps); GREEN 25.
  15 of 15 mutants. Test-only; no measurement needed.
Result: BUG-088 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3099 passed, 1 skipped | CI: PR #29
Commit: (this commit) test(guard): no route off the machine in the suite, every loopback address local (BUG-088)
Next: BUG-229/230 (worker); the as-of branch's Task 9 and Task 8 README fix.

## Iteration 184: 2026-11-19 14:20: fix (BUG-229, BUG-230)
Picked: two MARKET P3s outside the as-of branch's files; a sonnet worker.
Did: market downloads stream with a 50 MiB cap (declared length refused before reading; streamed reads stop past
it; oversize isn't retried, keeps the cache); a FRED answer without rows is a failed fetch that keeps the cached copy.
- RED: 14 failed of 70 on HEAD's src; GREEN. 17 of 17 mutants. Stale since this fix: market-m4-3's "FRED's copy fresh
  forever" and "a non-200 answer taken", review18-fixes' "m-3 no timeout" (adapted versions live in
  bug229-mutants.json). No network; no stored series can move on a successful fetch (same bytes, same parsers).
Result: BUG-229, BUG-230 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3112 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(market): downloads stream with a cap; a FRED answer without rows keeps the cache (BUG-229, BUG-230)
Next: the as-of branch's final review; then more P3s outside its files.

## Iteration 185: 2026-11-19 16:40: as-of snapshots branch complete, held for the user (Q18)
Picked: structural item #2 (one rule for the as-of view; the user chose backtesting semantics and approach A).
Did: plan Tasks 0-9 on feat/asof-snapshots (subagent-driven; each task reviewed, fix rounds on 5, 6, 7, 8; a final
whole-branch review and one fix wave). Snapshot builder, store, lookup reader, any-day oracle, exact cache.
Result: branch ready at ce4ff10 (pushed, not merged). Merge held: it moves MCO's historical-value label (removed
look-ahead) - Q18 NEEDS-USER with the recommendation to merge.
Gates: on the branch ruff ✓ mypy ✓ pytest 3141 passed, 1 skipped | CI: not on PR #29 until merged
Commit: (this commit) chore(qa): the as-of snapshots branch waits on the user (Q18)
Next: P3s outside the branch's files (BUG-206/207/215, BUG-231/234 workers running).

## Iteration 186: 2026-11-19 18:10: fix (BUG-206, BUG-207, BUG-215)
Picked: three OWNERSHIP P3s on one theme (insider buyers and CEO/CFO buys counted two ways); an opus worker.
Did: one definition of a filing's buyer and of a CEO/CFO buy (a filing), shared by the INS tab and the screener;
a pure title rule over the stored spellings. CEO-elects don't count (orchestrator's call; TSN 1 -> 0).
- RED: 78 of 170 failed on 52c86a5; GREEN. 55 of 55 mutants; scale-m5-4, bug151, industries-m5-2, market-m4-4,
  bug069-283, indicators-m4-2 re-run (2 stale mutants already stale at HEAD).
- DB copies: INS/screener disagreements 20 -> 0; screener moves at 20 tickers; no valuation reads them.
Result: BUG-206, BUG-207, BUG-215 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3220 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(insiders): one buyer per filing and one CEO/CFO buy per filing, on both views (BUG-206, BUG-207, BUG-215)
Next: BUG-231/234 (worker); Q18 waits on the user.

## Iteration 187: 2026-11-19 19:30: fix (BUG-231, BUG-234)
Picked: the two UNIVERSE P3s; a sonnet worker.
Did: one company per CIK keeps its Class A row whatever the page's order; --skip-existing compares CIKs too;
the S&P 500 page download is capped and a non-UTF-8 page is a clean error, not a traceback.
- RED: 34 of 128 failed on 52c86a5 (stubs for the new functions); GREEN. 32 of 32 mutants; universe-m5-1 adapted
  (qa/evidence/universe-m5-1-mutants-adapted.json, 93 of 93 on the worker's tree), review19-i1 30, industries-m5-2 81.
- No stored data moves; the saved 500-row list is reproduced row for row.
- Process note: a refresh-m5-3 mutants run on the checkout was stopped after ~45 min and its mutated src/refresh.py
  restored from git (long specs belong in scratch exports).
Result: BUG-231, BUG-234 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3255 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(universe): a company's Class A row whatever the page's order; skip by CIK; a clean error for a non-UTF-8 page (BUG-231, BUG-234)
Next: BUG-155/056/164, BUG-211/218 (ready).

## Iteration 188: 2026-11-19 19:55: fix (BUG-155, BUG-056, BUG-164)
Picked: three web-input P3s outside the as-of branch's sections; a sonnet worker.
Did: bars/indicators 404 an unknown ticker like every route; the refresh-status fragment matches the ticker in any
case; every % field in the screener takes a typed percent (converted at the filter boundary, stored unit unchanged).
- RED: 28 failed of 113 on da8ec9a; GREEN. 18 of 18 mutants; bug149, bug150, bug151, q1 re-run killed.
- No stored data moves; URLs and saved screens keep the stored unit.
Result: BUG-155, BUG-056, BUG-164 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3285 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(web): unknown tickers 404 on bars; status in any case; % filters take percents (BUG-155, BUG-056, BUG-164)
Next: BUG-211/218 (ready).

## Iteration 189: 2026-11-19 20:20: fix (BUG-211, BUG-218)
Picked: two OWNERSHIP P3s on the gurus' quarters; an opus worker.
Did: one definition of a complete quarter (awaited filers until the 13F deadline passes by the stored filings' clock),
changes only between complete quarters, the latest complete quarter everywhere, and stale gurus out of the
screener's counts.
- RED: 12 failed of 70 on 813a7bb's base; GREEN. 31 of 31 mutants; indicators-m4-2 re-run (1 re-quoted).
- Real-data copy: only LULU's screener guru fields move (3/2 -> 2/1); no valuation reads them.
Result: BUG-211, BUG-218 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3297 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(gurus): changes and latest quarters from complete quarters; a stale guru leaves the screener (BUG-211, BUG-218)
Next: more P3s outside the as-of branch's files; Q18 waits on the user.

## Iteration 190: 2026-11-19 22:10: code review 30
Picked: code review 30 (45f43b5..218645a: BUG-337, -057/123/277, -341, -088, -229/230, -206/207/215, -231/234,
-155/056/164, -211/218); an opus reviewer.
Did: `qa/evidence/review30.txt`; 15 probe cases, each failing at HEAD; the 16 touched test files pass (823).
Result: no Critical or Important. Minors -> BUG-345 (a regression of BUG-229: body-read timeouts not retried),
BUG-346, BUG-347, BUG-348 (P3). BUG-341's vintages re-parsed by their own day match (505 at 8 filers); BUG-277's rule
matches 444,538 SEC frames; BUG-211/218's SQL and Python deadlines agree.
Gates: unchanged (qa/ only) | CI: PR #29
Commit: (this commit) chore(qa): code review 30 recorded; four Minor findings (BUG-345..348)
Next: BUG-345 (regression) and BUG-232/281/289 (worker).

## Iteration 191: 2026-11-19 22:50: fix (BUG-345, BUG-346)
Picked: review 30's regression (BUG-345) and the guard gap beside it; a sonnet worker.
Did: market downloads retry a timeout during the body read again (the whole exchange is one attempt); the suite's
guard refuses reverse lookups of non-local addresses.
- RED: 17 failed of 23 selected on b434d23 (stubbed resolver, no network); GREEN. 12 of 12 mutants on the worker's
  tree (the reverse-lookup mutants query DNS when run, so not re-run on the checkout); bug229's spec adapted (4 stale
  re-quoted; 16 of 16 on the checkout); bug088 15 of 15.
Result: BUG-345, BUG-346 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3316 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(market): a timeout while the body streams is retried again; the guard refuses reverse lookups (BUG-345, BUG-346)
Next: BUG-232/281/289 (worker); more P3s outside the as-of branch.

## Iteration 192: 2026-11-20 00:05: fix (BUG-347)
Picked: review 30's title finding; a sonnet worker.
Did: the CEO/CFO title rule reads retired/ex-/assistant/regional/divisional chiefs as not the company's chief in
office, and a chief's other roles after a comma, and 'of the Company', as the company's chief.
- RED: 27 failed of 195 on 5ac2b58; GREEN. 26 of 26 mutants; bug206's spec re-quoted (11 stale -> 55 of 55).
- Real titles: 0 of 3,556 change reading; no stored flag, screener or INS value moves.
Result: BUG-347 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3357 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(insiders): a retired, assistant or regional chief isn't the CEO; a chief's other roles are (BUG-347)
Next: BUG-232/281/289, BUG-053/237/163 (workers).

## Iteration 193: 2026-11-20 01:10: fix (BUG-053, BUG-237, BUG-163)
Picked: structural item #4 (a failure reported as success), its quote-refresh paths first; an opus worker.
Did: a failed quote write raises to its caller; the web job, the stock page and the CLI quotes step report it as an
error; a refresh whose valuation on a new factor fails says so and the next refresh values it again
(unvalued_factors). compute_and_store reports its failures (a reusable pattern for BUG-202/098).
- RED: 19 failed of 82 on 5ac2b58 (real SQLite locks, temp DBs); GREEN. 21 of 21 mutants; 3 related mutants re-anchored.
- Real-data copy: no company would be valued differently on the success path.
Result: BUG-053, BUG-237, BUG-163 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3376 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(refresh): a quote or valuation write that failed is reported, and the valuation retried (BUG-053, BUG-237, BUG-163)
Next: more of structural #4 (BUG-202, 098, 030, 038, 054, 145, 278, 027, 107, 282 - several touch sqlite_store/fetcher
sections the as-of branch rewrites: wait for Q18); BUG-232/281/289 and BUG-156/157/222 (workers).

## Iteration 194: 2026-11-20 02:40: fix (BUG-156, BUG-157, BUG-222)
Picked: three UI P3s outside the as-of branch's sections; a sonnet worker.
Did: the HP table marks placeholder and partial bars and shows sub-dollar prices; the compare chart says when a range
has no bars; the screener pins its verdict column.
- RED: 27 failed of 33 on bb148b8; GREEN. 46 of 46 mutants. No stored data moves.
Result: BUG-156, BUG-157, BUG-222 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3409 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(web): the HP table marks placeholder and partial bars; an empty compare says so; the verdict stays in view (BUG-156, BUG-157, BUG-222)
Next: BUG-232/281/289 (ready); scores batch (worker); code review 31 due.

## Iteration 195: 2026-11-20 03:30: fix (BUG-232, BUG-281, BUG-289)
Picked: three REFRESH P3s on the re-queue rule for incomplete collections; an opus worker.
Did: a run records when the SEC served what it read (sec_read_at); new reports are judged against that, not the
run's day; retries of a gap count only reads at least 6 days apart (cache re-reads don't count) and a flipping
predecessor flag no longer restarts the count.
- RED: 19 failed of 274 on the worker's base; GREEN. 32 mutants (24 new + 8 BUG-251 ports). Applied on top of
  BUG-053's changes to sqlite_store.py and refresh.py; full suite green together.
- Real-data copy: 0 companies queued before and after.
Result: BUG-232, BUG-281, BUG-289 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3429 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(refresh): a run's SEC data dates from when the SEC served it; tries are reads a week apart (BUG-232, BUG-281, BUG-289)
Next: code review 31 (due); scores batch (worker).

## Iteration 196: 2026-11-20 04:20: fix (BUG-198, BUG-202, BUG-238)
Picked: three SCORES P3s; an opus worker.
Did: scores read years by fiscal year, not row position; a failed scores run stores a failure row instead of keeping
stale scores; a 2-digit group's left-overs rank among themselves when 10 or more (orchestrator's decision for the
user, who is away; labels say which).
- RED: 17 failed of 139 on the worker's base; GREEN. 28 of 28 mutants; related specs re-anchored (3).
- Real-data copies (engine over 502): only 77 quality_scores rows (industry columns) move; 0 medians, verdicts,
  owner-earnings verdicts, historical values or labels. Scores oracle updated (BUG-238's rule).
Result: BUG-198, BUG-202, BUG-238 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3446 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(scores): years by fiscal year; a failed run says so; left-over industries rank among themselves (BUG-198, BUG-202, BUG-238)
Next: code review 31 (running).

## Iteration 197: 2026-11-20 05:30: code review 31
Picked: code review 31 (b434d23..ac12e3b: BUG-345/346, -347, -053/237/163, -156/157/222, -232/281/289); an opus
reviewer.
Did: `qa/evidence/review31.txt`; 7 probe cases failing at HEAD (3 regressions on made-up titles); the 10 touched test
files pass (698).
Result: no Critical or Important. Minors -> BUG-349, BUG-350, BUG-351, BUG-352 (P3). BUG-053's unvalued_factors can't
loop; BUG-345's retried body isn't joined to the first attempt's; BUG-232's per-thread notes and migration hold;
BUG-156's New York clock matches the tz database 2007-2040.
Gates: unchanged (qa/ only) | CI: PR #29
Commit: (this commit) chore(qa): code review 31 recorded; four Minor findings (BUG-349..352)
Next: BUG-349..352; DOCS and OWNERSHIP batches (workers).

## Iteration 198: 2026-11-20 06:30: fix (BUG-028, BUG-070, BUG-121, BUG-148, BUG-167)
Picked: five DOCS P3s (wording that no longer matched the code), outside the as-of branch's sections; a sonnet worker.
Did: docstrings, comments and README lines corrected after re-checking each claim against HEAD; BUG-070's labels are
display-only (fmt_sources), stored values unchanged.
- RED: ImportError (fmt_sources) on HEAD; GREEN. 3 of 3 mutants. No stored data moves.
Result: BUG-028, BUG-070, BUG-121, BUG-148, BUG-167 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3447 passed, 1 skipped | CI: PR #29
Commit: (this commit) docs: wording that no longer matched the code; the rate's source shown by what it is (BUG-028, BUG-070, BUG-121, BUG-148, BUG-167)
Next: BUG-212/213/217/219, BUG-349..352 (workers).

## Iteration 199: 2026-11-20 08:00: fix (BUG-212, BUG-213, BUG-217, BUG-219)
Picked: four OWNERSHIP P3s; an opus worker.
Did: US-only OpenFIGI fallback tickers (stored rows re-read from the cache); splits inferred across gurus' holdings
for securities without split data; the insiders CLI fails cleanly on a missing database with meaningful exit codes;
INS windows by UTC day; price footnote text kept.
- RED: 29 failed of 194 on 7658782; GREEN. 40 of 40 mutants; bug206/211/347 re-run (bug211 rebased).
- Real-data copy: cusip_map 119 tickers NULL; HDB's split-driven changes corrected at 5 gurus; screener guru fields
  identical; nothing in valuation reads these.
Result: BUG-212, BUG-213, BUG-217, BUG-219 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3474 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(ownership): US tickers only; splits inferred across holders; the insiders CLI fails cleanly; footnote text kept (BUG-212, BUG-213, BUG-217, BUG-219)
Next: BUG-349..352, BUG-193/201/204/216 (workers); code review 32 after 2 more units.

## Iteration 200: 2026-11-20 09:30: fix (BUG-349, BUG-350, BUG-351, BUG-352)
Picked: code review 31's four findings; an opus worker.
Did: a dropped body is retried (ChunkedEncodingError transient); a shared New York clock (src/new_york.py) dates the
refresh's SEC reads and the HP's partial bars; a bar is partial when stored before its session's close; a bracket's
past mark about another role no longer unseats a sitting chief.
- RED: 36 failed of 515 on c68ec07; GREEN. 27 of 27 new mutants; bug232/156/347 specs re-quoted (27 stale -> killed);
  bug229 16, bug206 55.
- Real-data copy: GE and RTX would each be collected once more (redundant); no HP tag or title reading changes; no
  valuation reads these.
Result: BUG-349..352 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3515 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix: dropped bodies retried; New York days for SEC reads and partial bars; a bracket's past role isn't the chief's (BUG-349..352)
Next: UI 193/201/204/216 (worker); code review 32 after 1 more unit.

## Iteration 201: 2026-11-20 10:40: fix (BUG-193, BUG-201, BUG-204, BUG-216)
Picked: four UI display P3s; a sonnet worker.
Did: N/A scores name their missing inputs; a row with no fiscal year says so; screener results show the fields a
screen filters or sorts by; the STAT cards say why an empty ROIC/Debt-EBITDA differs from the Quality section; the
10b5-1 box shows only on the trades it can cover, labelled as the filing's.
- RED: 21 failed of 218 on 864d95e; GREEN. 43 of 43 mutants. Scores identical over 502 (only na_reasons text).
Result: BUG-193, BUG-201, BUG-204, BUG-216 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3539 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(web): N/A notes name their inputs; unscored rows say so; cards explain debt-free reads; 10b5-1 on the trades it covers (BUG-193, BUG-201, BUG-204, BUG-216)
Next: code review 32 (scope c68ec07..HEAD).

## Iteration 202: 2026-11-20 11:50: code review 32
Picked: code review 32 (ac12e3b..23b0145: BUG-198/202/238, the docs batch, BUG-212/213/217/219, BUG-349..352,
BUG-193/201/204/216); an opus reviewer.
Did: `qa/evidence/review32.txt`; 4 probes failing at HEAD; the touched test files pass (1033).
Result: Important 1 -> BUG-353 (P2, a display regression of BUG-193: REIT/utility Magic Formula notes give a stored
input, not the sector rule); Minors -> BUG-354..357 (P3). Checked right: no row-position year reads left in scores;
BUG-238 matches the oracle; BUG-212 never re-reads hand-curated codes; every collected_at writer stores local time
(BUG-350 sound); the screener's extra columns are whitelisted.
Gates: unchanged (qa/ only) | CI: PR #29
Commit: (this commit) chore(qa): code review 32 recorded; one Important finding (BUG-353)
Next: BUG-353 first, with BUG-354..357; the test-gap batch (worker).

## Iteration 203: 2026-11-20 12:50: tests (BUG-087, BUG-147, BUG-162, BUG-288)
Picked: four CODE P3s (behaviours no test pinned); a sonnet worker.
Did: each behaviour re-checked against HEAD and pinned by a test that kills its mutant; no src change.
- 17 of 17 mutants (4 killed before the new tests). Two items had changed or were already pinned (noted).
- New: BUG-358 (P3, a false docstring), BUG-359 (P3, an adoption-day instant double-counts a quarter's maturities;
  synthetic) - both in xbrl_parser.py, so after the as-of branch merges.
Result: BUG-087, BUG-147, BUG-162, BUG-288 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3567 passed, 1 skipped | CI: PR #29
Commit: (this commit) test: pin four behaviours no test held (BUG-087, BUG-147, BUG-162, BUG-288)
Next: BUG-353..357 (worker).

## Iteration 204: 2026-11-20 13:50: fix (BUG-353, BUG-354, BUG-355, BUG-356, BUG-357)
Picked: code review 32's findings (BUG-353 the P2 first); an opus worker.
Did: the Magic Formula's excluded sectors give the sector rule everywhere (writer and reader); the single-holder
split-inference case documented (requiring two holders would lose RLI and HDB); bars_stored_at bounded; 'Ex-Officio'
isn't a past mark; price_footnote documented.
- RED: 10 failed of 369 on 6942b63; GREEN. 20 of 20 mutants; bug193/206/347/349 specs re-quoted (one bug349 mutant
  needed a new test).
- Real-data copy: 35 shown reasons change (REITs, utilities); 132 stored na_reasons at the next scores run; no valuation
  or other table moves.
Result: BUG-353..357 VERIFIED. No P0-P2 open.
Gates: ruff ✓ mypy ✓ pytest 3583 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(scores): excluded sectors give the Magic Formula's sector rule everywhere; bars lookup bounded (BUG-353..357)
Next: UI 003/067/068/214 (worker).

## Iteration 205: 2026-11-20 15:00: fix (BUG-003, BUG-067, BUG-068, BUG-214)
Picked: four UI P3s; a sonnet worker.
Did: the palette applies an early arrow press to the results it was meant for; the VAL tab shows dashes, not
"None"; a collection that got no annual financials says the years shown are older, and job cards name failed
tickers (collection_runs.errors); guru pages note confidential omissions.
- RED: 19 failed in the 5 touched test files on b38b730's source; GREEN. 32 of 32 mutants; bug053 21/21.
- No stored figures or valuations change (one new nullable column).
Result: BUG-003, BUG-067, BUG-068, BUG-214 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3607 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(web): the palette's early arrow lands; dashes for nulls; failed tickers named; confidential omissions noted (BUG-003, BUG-067, BUG-068, BUG-214)
Next: GATHER 107/282/340 (worker); code review 33 after this (3 units since review 32).

## Iteration 206: 2026-11-20 15:40: code review 33
Picked: code review 33 (6942b63..fe9cbd5: the test pins, BUG-353..357, BUG-003/067/068/214); an opus reviewer.
Did: `qa/evidence/review33.txt`; 3 probes failing at HEAD (node driver); 15 test files pass (830).
Result: no Critical or Important. Minors -> BUG-360..363 (P3: palette Enter/arrow edge cases, the guru omission
note's coverage and its test). Checked right: every reader agrees on the Magic Formula's excluded sectors; the bounded
bars walk equals the old answer on 60 random logs; collection_runs.errors has one writer; the 17 pin tests each kill
their mutant alone.
Gates: unchanged (qa/ only) | CI: PR #29
Commit: (this commit) chore(qa): code review 33 recorded; four Minor findings (BUG-360..363)
Next: BUG-360..363; GATHER 107/282/340 (worker).

## Iteration 207: 2026-11-20 17:00: fix (BUG-360, BUG-361, BUG-362, BUG-363)
Picked: code review 33's findings; a sonnet worker.
Did: the palette cancels a waiting Enter on typing and replays early arrows per press; the guru omission flag is
decided per filer by the latest filing stating it (an amendment stating none clears it) and the following quarter
says its new rows may be omitted holdings; a two-filing test.
- RED: 14 failed (palette 6, gurus 8) on ce49a04; GREEN. 20 of 20 mutants; bug003's spec re-quoted (11 entries,
  qa/evidence/bug003-mutants-requoted.json); bug211 31 of 31.
- Display only; real data: Berkshire 2025-03-31's note clears, Pershing 2025-03-31 gains one.
Result: BUG-360..363 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3629 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(web): typing cancels a waiting Enter; early arrows replay; a guru's omissions per filer (BUG-360..363)
Next: GATHER 107/282/340 (worker).

## Iteration 208: 2026-11-20 18:20: fix (BUG-183, BUG-308)
Picked: two VAL/QA P3s under the stop rule; an opus worker.
Did: the valuation history stores the EV its EV/EBITDA divides (banks excepted); the valuation oracle truncates at a
share-count seam as the code does.
- RED: 6 failed (1 history, 5 oracle) on 725a571; GREEN. 13 of 13 mutants.
- DB copies (engine over 502): only valuation_history.enterprise_value fills in (2,989 rows, 19 tickers); 0 medians,
  verdicts, labels or indicators; the oracle's EXE/dcf mismatch closes (3 pre-existing remain: HLT, RTX, HOOD).
- New: BUG-364 (P3, GM/AES/TXT/PCAR read no debt), Q19 (NEEDS-USER: fold EXE's real 1:200 reverse split?).
Result: BUG-183, BUG-308 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3635 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(valuation): the history stores the EV its EV/EBITDA divides; the oracle truncates at a share seam (BUG-183, BUG-308)
Next: GATHER 107/282/340 (worker).

## Iteration 209: 2026-11-20 19:40: fix (BUG-107, BUG-282, BUG-340)
Picked: three GATHER P3s of structural #4 (a failure read as success); an opus worker.
Did: yfinance's empty answer to a failed request is told from a served empty history (dividends, splits, bars warn;
a quote refresh with an unserved split history fails - orchestrator's call); a failed submissions request leaves the
run incomplete for the refresh; the per-filing XBRL cache's version is pinned to the reader's output.
- RED: 21 failed of 431 (worker, with an import stub; here 4 collection errors on the missing READER_VERSION); GREEN.
  38 of 38 mutants; 7 stale old mutants re-expressed.
- Real data: 0 queueing or cache-validity changes; no figure-writing code changed.
Result: BUG-107, BUG-282, BUG-340 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3662 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(gather): a failed Yahoo or SEC request isn't read as an empty answer; the XBRL cache follows its reader (BUG-107, BUG-282, BUG-340)
Next: DATA 364/203/221 (worker, expected NEEDS-USER); code review 34 due.

## Iteration 210: 2026-11-20 21:10: BUG-364/203/221 prepared, held for the user (Q20)
Picked: three DATA P3s (unread tags); an opus worker, under the stop rule.
Did: fallback tags for long-term debt, PP&E and short-term investments, with a parser rule so a total holding current
debt isn't double-counted. Fully measured on DB copies (engine over 502): 18 historical values move within their
labels, 37 EPV bases, 59 new Magic Formula ranks; no median, verdict or label. Not applied: Q20 NEEDS-USER (and the
parser edit should land after Q18's merge).
Gates: unchanged (qa/ only) | CI: PR #29
Commit: (this commit) chore(qa): the fallback-tag fix waits on the user (Q20)
Next: VAL 039/293/311 (worker).

## Iteration 211: 2026-11-21 11:00: fix (BUG-039, BUG-311; BUG-293's wording)
Picked: three VAL P3s under the stop rule; an opus worker.
Did: shares from market cap / price when Yahoo has no count; the one-payment dividend test only beside multi-payment
years; the history's N/A reason for missing debt says so. BUG-293's debt-free-quarters half held (it would misread
unread debt as none for 215 tickers; needs a parser signal).
- RED: 6 failed on the worker's base; GREEN. 14 of 14 mutants (5 rebased).
- DB copies (engine over 502): only 16 N/A reason texts change; 0 valuation moves; oracle identical.
Result: BUG-039, BUG-311 VERIFIED; BUG-293 partly fixed, OPEN.
Gates: ruff ✓ mypy ✓ pytest 3671 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(valuation): shares from market cap without Yahoo's count; an annual payer keeps SEC's dividend; missing debt named (BUG-039, BUG-311, BUG-293)
Next: STORE 027/030/038/278 (worker); code review 34 due.

## Iteration 212: 2026-11-21 12:10: fix (BUG-027, BUG-030, BUG-038, BUG-278)
Picked: four STORE P3s of structural #4 (exports after failed or partial runs); an opus worker.
Did: the CSV/JSON exports follow SQLite's rules after a failed run: a run without a price keeps the earlier quote and
price-dependent metrics; a fill-only run fills only empty values; kept sections keep their own collection time;
moved-aside CSVs never overwrite each other.
- RED: 6 failed of 31 on b9843b3; GREEN. 33 of 33 mutants.
- Real data: all 502 current exports re-exported identically; offline failure scenarios now match the DB; no table
  the engine reads changes.
Result: BUG-027, BUG-030, BUG-038, BUG-278 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3679 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix(export): the CSV and JSON keep what SQLite keeps after a failed or partial run (BUG-027, BUG-030, BUG-038, BUG-278)
Next: code review 34 (scope ce49a04..HEAD).

## Iteration 213: 2026-11-21 13:00: code review 34
Picked: code review 34 (ce49a04..40abb16: BUG-360..363, -183/308, -107/282/340, -039/311/293, -027/030/038/278); an
opus reviewer.
Did: `qa/evidence/review34.txt`; 3 probes failing at HEAD; 15 test files pass (782).
Result: no Critical or Important. Minors -> BUG-365..368 (P3). Checked right: yfinance 1.0 always serves the event
columns (a new listing isn't a failure); got_price equals SQLite's snapshot test; fill() matches COALESCE; the
reader digest is stable across hash seeds; bank/insurer EV consistent.
Gates: unchanged (qa/ only) | CI: PR #29
Commit: (this commit) chore(qa): code review 34 recorded; four Minor findings (BUG-365..368)
Next: BUG-365..368.

## Iteration 214: 2026-11-21 16:00: fix (BUG-365, BUG-366, BUG-367, BUG-368)
Picked: code review 34's findings; an opus worker (BUG-366 under the stop rule: nothing moved).
Did: an unchecked run gets its own gap from the SEC feed's report; the dividend gate counts regular payments only;
the EV/EBITDA N/A reason names the case that applies; only a RESTATEMENT amendment clears a guru's omission note.
- RED: 31 failed of 392 on 1214c95; GREEN. 23 of 23 mutants; 6 stale older mutants re-quoted
  (qa/evidence/bug365-requoted-mutants.json).
- DB copies: every valuation table identical; Berkshire's two notes change.
Result: BUG-365..368 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3714 passed, 1 skipped | CI: PR #29
Commit: (this commit) fix: an unchecked run gets its own gap; regular payments gate the dividend test; EV/EBITDA reasons; NEW HOLDINGS amendments keep the note (BUG-365..368)
Next: more P3s.

## Iteration 215: 2026-11-21 17:30: fix (BUG-002, BUG-089, BUG-090, BUG-091)
Picked: small CODE/STORE/DOCS P3s; a sonnet worker.
Did: one escaped read-only URI rule in the store and every oracle ('//' roots, #, ?, %); the suite's two warnings
filtered narrowly; the README explains price_bars' market prices and dividend_adjusted.
- RED: 103 failed of 116 on c441e02; GREEN. 28 of 28 mutants. No stored data changes.
Result: BUG-002, BUG-089, BUG-090, BUG-091 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3829 passed, 2 skipped | CI: PR #29
Commit: (this commit) fix: one escaped read-only URI everywhere; a quiet suite; price_bars documented (BUG-002, BUG-089, BUG-090, BUG-091)
Next: GATHER 052/108/235/296 (worker), then stop (the user's instruction).

## Iteration 216: 2026-11-21 20:00: fix (BUG-052, BUG-108, BUG-235, BUG-296)
Picked: four GATHER/SEC P3s; an opus worker (BUG-052 under the stop rule: nothing moved).
Did: a failed Treasury fetch uses the last saved rate with its own date, never last year's year-end; a quote
refresh reads only the events window it needs; the SEC ticker map expires weekly; old-shape cached submissions are
fetched again.
- RED: 47 failed on c441e02; GREEN. 37 of 37 mutants; bug258's spec re-quoted.
- Engine over 502: all tables identical.
Result: BUG-052, BUG-108, BUG-235, BUG-296 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3883 passed, 2 skipped | CI: PR #29
Commit: (this commit) fix(gather): the saved Treasury rate on a failure; a refresh reads only the events it needs; the ticker map and old submissions expire (BUG-052, BUG-108, BUG-235, BUG-296)
Stopped after this unit at the user's request ("after current work done then stop").

## Iteration 217: 2026-11-21 21:30: the as-of snapshots branch merged (Q18)
Picked: the user's decision on Q18 ("merge", with the as-of branch first, before merging PR #29 to main).
Did: merged feat/asof-snapshots (ce4ff10, 23 commits) into qa/full-loop; two conflicts (StockData.to_dict's pops kept
from both sides; pit_metrics' docstring from the branch). The as-of view is now the annual record replayed at each
filing date (financials_annual_known; lookup-only reader; any-day oracle qa/oracle/asof_oracle.py).
- VERIFIED: BUG-116, 120, 085, 334, 320. Narrowed: BUG-113, BUG-344 (vintage half). New: BUG-369, BUG-370 (P3).
- Merged tree: ruff ✓ mypy ✓ pytest 3949 passed, 2 skipped; parser mutant specs re-run (bug087, bug341, bug277).
- The 502 need one re-collection to build the snapshots (the as-of page reads "isn't built yet" until then); expect
  MCO's historical value $543.04 -> $531.37 (below -> near) from the vintage replacement.
Gates: ruff ✓ mypy ✓ pytest 3949 passed, 2 skipped | CI: PR #29
Commit: (this commit) Merge feat/asof-snapshots: the as-of view is the record as known on the day (Q18)
Next: merge PR #29 to main; delete merged branches.

## Iteration 218: 2026-11-24: the user's decisions on Q19 and Q20; code review 35
Picked: resume on main (aa3a49e); branch qa/loop-2. The user decided Q19 (fold a seam a stored split explains; measure
first and show the moves), Q20 (apply on main, MarketableSecurities not for banks) and that the deploy is done (the
reinstall and the 502 re-collection). Code review 35 (1214c95..aa3a49e and the merge's conflict resolution); an opus
reviewer.
Did: `qa/evidence/review35.txt`; 2 probes failing at HEAD; 15 test files pass (823, 1 skipped); review 34's probes
pass on HEAD.
Result: no Critical or Important. Minors -> BUG-371 (BUG-296 regression), BUG-372 (BUG-366 regression), P3. The
merge kept every qa/full-loop fix (one conflict hunk, to_dict's pops; to_dict works on a deep copy).
Gates: unchanged (qa/ only)
Commit: (this commit) chore(qa): Q19 and Q20 decided; code review 35 recorded (BUG-371, BUG-372)
Next: Q20 and Q19 (workers running), BUG-371/372, the parser P3s.

## Iteration 219: 2026-11-25 01:30: fix (Q19, the user's decision)
Picked: Q19, measured and shown to the user, who chose to apply; an opus worker.
Did: a share-count seam beyond 50x folds when a stored split or the implied count (net income to common / diluted
EPS) explains it; true unit breaks still truncate. The oracle's unit_seam skips an explained seam.
- RED: 14 failed on 3750a82; GREEN. 18 of 18 mutants; 4 stale older mutants re-quoted
  (qa/evidence/q19-requoted-mutants.json), 4 of 4.
- DB copies: only EXE: dcf growth 0.88% -> 15%, median bear 32.57 -> 35.18, bull 59.00 -> 72.39; 0 verdicts, labels.
Result: Q19 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3964 passed, 2 skipped
Commit: (this commit) fix(valuation): a share-count seam a split explains folds instead of truncating (Q19)
Next: BUG-371/372 (ready), Q20 (worker resumes after the usage limit).

## Iteration 220: 2026-11-25 01:30: fix (BUG-371, BUG-372)
Picked: code review 35's findings; an opus worker (nothing moved, so no user decision).
Did: a rejected old-shape submissions file no longer dates the run; a recurring small interim counts as a regular
payment beside the size test.
- RED: 7 failed on 4482ac4; GREEN. 16 of 16 mutants; BUG-366's 5 re-quoted (5 of 5); q19's 18 of 18.
- DB copies: all 37 tables identical; the gate census moves 8 sides (CRH, SW), 0 years.
Result: BUG-371, BUG-372 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 3980 passed, 2 skipped
Commit: (this commit) fix: a rejected cache file doesn't date the run; a recurring small interim is regular (BUG-371, BUG-372)
Next: Q20 (worker resumes after the usage limit), the parser P3s.

## Iteration 221: 2026-11-25 02:00: fix (Q20: BUG-364, BUG-203, BUG-221)
Picked: Q20 per the user's decision (apply on main, MarketableSecurities not for banks); an opus worker ported the
prepared fix onto the merged parser.
Did: fallback tags for long-term debt, PP&E and short-term investments; a total including current debt is set
aside on a date its current part is tagged (latest record and every as-of snapshot); banks skip MarketableSecurities.
- RED: 43 failed on 547f960; GREEN. 46 of 46 mutants. Look-ahead 0.
- DB copies (502 re-collected offline per parser): 0 medians, verdicts, owner-earnings verdicts, labels; 21 historical
  values within labels; EPV 37; Magic Formula ranked 255 -> 314; no bank valuation/score row moves.
Result: Q20, BUG-221 VERIFIED; BUG-203, BUG-364 VERIFIED in part. New: BUG-373, BUG-374, BUG-375 (P3).
Gates: ruff ✓ mypy ✓ pytest 4068 passed, 2 skipped
Commit: (this commit) fix(parser): fallback tags for debt, PP&E and short-term investments; banks skip MarketableSecurities (Q20)
Next: the parser P3s (BUG-358/359, 293b, 338, 342, 348), BUG-373.

## Iteration 222: 2026-11-25 02:45: fix (BUG-358, BUG-359, BUG-373)
Picked: parser P3s held for the as-of merge, and Q20's residual; an opus worker (nothing moved).
Did: the current-debt docs say the annual reports' word; an adoption-day balance sheet beside the year end is
part of that year end; the stored sector decides the bank rule before the parse when submissions fail.
- RED: 3 failed on dacc05e; GREEN. 8 of 8 mutants; q20's 46 of 46. Look-ahead 0.
- Census over 502: 0 cells move.
Result: BUG-358, BUG-359, BUG-373 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4075 passed, 2 skipped
Commit: (this commit) fix(parser): the year end includes an adoption-day balance sheet; the stored sector before the parse (BUG-358, BUG-359, BUG-373)
Next: BUG-338, BUG-342, BUG-348, BUG-293b.

## Iteration 223: 2026-11-25 04:00: fix (BUG-338, BUG-342); Q21, Q22 for the user
Picked: parser P3s BUG-338, 342, 348, 293b; an opus worker.
Did: a 10-K tagging only a D&A total sets its year's basis; period_end is the year end the calendar already uses.
- RED: 6 failed on 7905c59; GREEN. 5 of 5 mutants; bug332's m333 re-quoted (1 of 1); q20's 46 of 46. Look-ahead 0.
- DB copies: period_end only (financials_annual 38 rows, as-of snapshots 48, vintages 1); everything else identical.
Result: BUG-338, BUG-342 VERIFIED. BUG-348 -> Q21 (SEC's own frames; recommend keep and document), BUG-293b -> Q22
(a policy; recommend the scores' interest rule for filers already unknown, measured first).
Gates: ruff ✓ mypy ✓ pytest 4081 passed, 2 skipped
Commit: (this commit) fix(parser): a D&A-total 10-K sets its year's basis; period_end is the calendar's year end (BUG-338, BUG-342)
Next: the user on Q21, Q22; code review 36 (5 units since review 35).

## Iteration 224: 2026-11-25 04:30: code review 36; the user's decisions on Q21, Q22
Picked: code review 36 (3750a82..c0a507c: Q19, BUG-371/372, Q20, BUG-358/359/373, BUG-338/342); an opus reviewer.
The user decided Q21 (keep SEC's labels, document), Q22 (the scores' interest rule for filers already unknown,
measured first) and not to re-collect the live DB now.
Did: `qa/evidence/review36.txt`; 1 probe failing at HEAD; touched tests pass (707 + 771); review 35's probes pass.
Result: no Critical or Important. Minor -> BUG-376 (BUG-372 regression). Note -> BUG-377 (Q19's implied count with
no diluted count). Checked right: Q20's sector threading and set-aside per as-of day; BUG-371, 373, 359, 338, 342.
Gates: unchanged (qa/ only)
Commit: (this commit) chore(qa): code review 36 recorded (BUG-376, BUG-377); Q21 and Q22 decided
Next: BUG-376/377 + Q21's README, Q22 measured.

## Iteration 225: 2026-11-25 10:30: fix (BUG-376, BUG-377); Q21 documented
Picked: code review 36's finding and note, and Q21's README; an opus worker (nothing moved).
Did: a recurring small payment counts only when it recurs into the judged year; an EPS-derived count can't explain
its own seam; the README explains SEC's shared calendar years.
- RED: 10 failed on 00fb94f; GREEN. 13 of 13 mutants; 15 older mutants re-quoted (15 of 15).
- DB copies: all 37 tables identical; census 0 gates, 0 years; 0 seams change.
Result: BUG-376, BUG-377, Q21 VERIFIED; BUG-348 WONTFIX. New: BUG-378 (P3, residual).
Gates: ruff ✓ mypy ✓ pytest 4091 passed, 2 skipped
Commit: (this commit) fix(valuation): a recurring payment counts toward the judged year; an EPS count can't explain its seam (BUG-376, BUG-377, Q21)
Next: Q22 (measuring).

## Iteration 226: 2026-11-25 14:50: fix (Q22, BUG-293's second half; the user's decision)
Picked: Q22, measured and shown to the user, who chose to apply; an opus worker.
Did: a quarter after a 10-K the scores read as debt-free is valued, for companies today's rule marks unknown.
- RED: 3 failed on 418fbe8; GREEN. 16 of 16 mutants. Look-ahead 0 (parser); dated check 0.
- DB copies (re-collected with HEAD's parser): 771 quarters at 72 tickers; 13 historical values; labels FFIV
  near -> above, TYL far below -> below; 0 medians, verdicts.
Result: Q22, BUG-293 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4103 passed, 2 skipped
Commit: (this commit) fix(history): quarters after a debt-free 10-K are valued (Q22, BUG-293)
Next: remaining P3s by area.

## Iteration 227: 2026-11-25 15:30: tests (BUG-072, BUG-122, BUG-129)
Picked: CODE test gaps; a sonnet worker.
Did: tests pinning a split on the filing/served/price day, a truncated first-filing list, a 17-week quarter,
revenue's 25% gap, the migration's re-check under the lock, the per-share factor rule, the explorer's dating.
- Tests only; all pass on HEAD (no defect). 29 of 29 mutants killed.
Result: BUG-072, BUG-122, BUG-129 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4151 passed, 2 skipped
Commit: (this commit) test: pin the split-day, quarter-length, revenue-gap and migration boundaries (BUG-072, BUG-122, BUG-129)
Next: STORE 344/168/165 and VAL seams (workers running).

## Iteration 228: 2026-11-25 17:30: fix (BUG-264, BUG-262, BUG-024, BUG-050, BUG-270, BUG-379; the user's decision)
Picked: the VAL seam group; an opus worker. DD's label moved, so the user decided (apply).
Did: one split history from Yahoo plus the splits the filings record; mixed split-and-spin-off factors split in
two; the quarterly undeclared-seam rule gets the implied-count and net-income tests; post-filing factors need a count.
- RED: 29 failed on bc4e95c; GREEN. 35 of 35 mutants; 133 older re-run/re-quoted, all killed; bug072, bug376 specs.
- DB copies: 0 medians, verdicts; DD label above -> near; 654 history rows at DD, HLT, LDOS, MSI, WTW.
Result: BUG-264, 262, 024, 050, 270 VERIFIED; BUG-379 (new) VERIFIED. BUG-266 narrowed (DD's example fixed).
Gates: ruff ✓ mypy ✓ pytest 4187 passed, 2 skipped
Commit: (this commit) fix(valuation): one split history with the filings' own splits; mixed spin-off factors split (BUG-264, -262, -024, -050, -270, -379)
Next: STORE 344/168/165 (ready).

## Iteration 229: 2026-11-25 17:30: fix (BUG-344, BUG-168, BUG-165)
Picked: the STORE stale-rows group; an opus worker (sent back once to keep the rows of a step that raised).
Did: a complete run removes the ticker's stored annual/metrics/quarterly/TTM/unmapped rows it no longer gives;
partial, fill-only, failed and record-less runs remove nothing; a table whose step raised keeps its rows.
- RED: 12 failed on 81d5af4; GREEN. 23 of 23 mutants. Look-ahead 0.
- Re-collection of 502: 28 quarters, 32 trailing years, 667 unmapped tags removed; 0 medians, verdicts, labels.
Result: BUG-344, BUG-168, BUG-165 VERIFIED. New: BUG-380 (P3).
Gates: ruff ✓ mypy ✓ pytest 4204 passed, 2 skipped
Commit: (this commit) fix(store): a complete run replaces the periods it no longer gives (BUG-344, BUG-168, BUG-165)
Next: code review 37 (5 units since review 36).

## Iteration 230: 2026-11-25 18:30: code review 37
Picked: code review 37 (c0a507c..c614a02: BUG-376/377, Q22, BUG-072/122/129, BUG-264 group, BUG-344 group); an
opus reviewer.
Did: `qa/evidence/review37.txt`; 1 probe failing at HEAD; review 36's probe passes. RAM 0.8-2.3 GB: probes only.
Result: no Critical or Important. Minor -> BUG-381 (BUG-262 regression). Checked right: no data-loss path in
c614a02; no double-applied or misdated split besides M1; no new look-ahead.
Gates: unchanged (qa/ only)
Commit: (this commit) chore(qa): code review 37 recorded (BUG-381)
Next: BUG-381.

## Iteration 231: 2026-11-25 21:40: fix (BUG-381)
Picked: code review 37's finding; an opus worker (nothing moved).
Did: a 10-K/A repeating its original's count doesn't make a declared split look undeclared.
- RED: 3 failed on ddca624; GREEN. 6 of 6 mutants; bug264's re-quoted (1) and older (133) all killed.
- split_history census over 502: identical.
Result: BUG-381 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4209 passed, 2 skipped
Commit: (this commit) fix(valuation): an amendment repeating its original doesn't copy a declared split (BUG-381)
Next: BUG-380 (ready).

## Iteration 232: 2026-11-25 22:00: fix (BUG-380)
Picked: BUG-344's residual; an opus worker (nothing moved).
Did: SQLite, the JSON export and financial_history.csv share one rule for the periods a complete run no longer gives.
- RED: 6 failed on 4592553; GREEN. 12 of 12 mutants; 25 older mutants re-quoted onto the moved rule, all killed.
- 6 tickers re-collected offline: the JSON matches SQLite's removals.
Result: BUG-380 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4220 passed, 2 skipped
Commit: (this commit) fix(exporters): the JSON and CSV drop the periods SQLite drops (BUG-380)
Next: remaining P3s by area.

## Iteration 233: 2026-11-25 23:45: fix (BUG-054, BUG-055, BUG-098, BUG-131, BUG-145, BUG-307)
Picked: the STORE/refresh group; an opus worker. BUG-054 moves KEYS's median at its next collection: the user
decided (carry the last beta).
Did: a collection carries the last beta; "" is missing everywhere; adding columns re-checks under a write lock;
a barless run's served day is New York's day before, later of Yahoo's split; a refresh carries a full collection's EV.
- RED: 13 failed on 64c2fef; GREEN. 15 of 15 mutants; 1 re-quoted; bug380's 12 of 12.
- DB copies (INTU/KEYS beta set as carried): KEYS median bear 95.09 -> 94.24; 0 verdicts, labels.
Result: BUG-054, 055, 098, 131, 145, 307 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4235 passed, 2 skipped
Commit: (this commit) fix(store): carry the last beta; empty strings are missing; locked column adds; served day in New York (BUG-054, -055, -098, -131, -145, -307)
Next: the parser debt fixes (BUG-273, 286, 292).

## Iteration 234: 2026-11-26 00:00: fix (BUG-273, BUG-286, BUG-292); BUG-272, 144, 133 re-checked
Picked: the parser debt group (14 items); an opus worker did 3, re-checked 3, handed back a policy (Q23).
Did: a filing tagging a balance-sheet total is dated by it; the current-liabilities bound needs the lines to fit;
a quarter reads its 10-Q's unmapped current debt line when its year end matches the annual record.
- RED: 13 failed on 81b2e8e; GREEN. 18 of 18 mutants; q20 46/46, bug358 8/8. Look-ahead 0.
- DB copies re-collected: 0 medians, verdicts, labels; 3 historical values within labels.
Result: BUG-273, 286 (a), 292 VERIFIED; BUG-272, 144 (named), 133 (in part) VERIFIED by earlier fixes. New: BUG-382,
Q23 (NEEDS-USER). Not attempted: BUG-253, 254, 255, 259, 294, 330, 331.
Gates: ruff ✓ mypy ✓ pytest 4259 passed, 2 skipped
Commit: (this commit) fix(parser): balance sheets dated by their own total; current debt lines for quarters (BUG-273, BUG-286, BUG-292)
Next: Q23 to the user; the rest of the debt group.

## Iteration 235: 2026-11-26 08:50: fix (BUG-254)
Picked: the debt group's second pass; an opus worker (nothing moved).
Did: a DebtCurrent that is the filing's noncurrent debt plus its current part is set aside.
- RED: 9 failed on 5b0a205; GREEN. 9 of 9 mutants; debt1's 18 of 18. Look-ahead 0.
Result: BUG-254 VERIFIED. Handed back with options: BUG-330, 331, 253, 255; 259/294 to be split.
Gates: ruff ✓ mypy ✓ pytest 4272 passed, 2 skipped
Commit: (this commit) fix(parser): a DebtCurrent holding all the debt is set aside (BUG-254)
Next: Q23 (the user approved after the measurement).

## Iteration 236: 2026-11-26 18:30: fix (Q23, BUG-291; the user's decision)
Picked: Q23, measured and shown to the user, who chose to apply.
Did: a debt total set aside beside its current part is read less that part.
- RED: 21 failed on 02ad0b3; GREEN. 14 of 14 mutants; q20's re-quoted 46 of 46 (one re-quoted again after BUG-254);
  bug254's 9 of 9. Look-ahead 0.
- DB copies: 0 medians, verdicts, labels; 4 historical values within labels; TRV composite 72 -> 66.
Result: Q23, BUG-291 VERIFIED (BUG-133's TRV with it).
Gates: ruff ✓ mypy ✓ pytest 4286 passed, 2 skipped
Commit: (this commit) fix(parser): a debt total beside its current part is read less that part (Q23, BUG-291)
Next: code review 38 (6 units since review 37).

## Iteration 237: 2026-11-26 19:00: code review 38
Picked: code review 38 (c614a02..34c87fa: BUG-381, 380, store group, debt 273/286/292, 254, Q23); an opus reviewer.
Did: `qa/evidence/review38.txt`; 1 probe failing at HEAD; review 37's probes pass.
Result: Important -> BUG-383 (P2; BUG-292 regression, EQIX/AMGN quarters count current notes twice). Checked right:
JSON/CSV removal gates, _ensure_columns transactions, _served_day, the beta/EV carries, Q23/254/159 in one filing.
Gates: unchanged (qa/ only)
Commit: (this commit) chore(qa): code review 38 recorded (BUG-383, P2)
Next: BUG-383.

## Iteration 238: 2026-11-26 19:50: fix (BUG-383)
Picked: code review 38's Important finding (P2); an opus worker.
Did: a quarter's current notes that fit inside its LongTermDebt/NotesPayable total aren't read again.
- RED: 5 failed on 73aa910; GREEN. 12 of 12 mutants; debt1 18/18, q23 14/14. Look-ahead 0.
- DB copies: 0 medians, verdicts, labels; EQIX back to 961.99.
Result: BUG-383 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4297 passed, 2 skipped
Commit: (this commit) fix(parser): current notes inside a long-term debt total aren't counted twice (BUG-383)
Next: remaining P3s.

## Iteration 239: 2026-11-26 21:50: fix (BUG-370, BUG-025 parts 3-4); the user's dividend decisions
Picked: the dividend group (020, 025, 154, 370, 378); an opus worker.
Did: a duration fact filed before its period ends doesn't speak for it; the gap check skips unparsable payments.
- RED: 11 failed on 3ab6321; GREEN. 10 of 10 mutants (3 re-quoted); bug383, q23 specs. Look-ahead 0.
- DB copies (49 tickers re-collected): 0 medians, verdicts, labels; BAC/FAST FY2011 dividends right.
Result: BUG-370 VERIFIED. User decided: BUG-020 WONTFIX (documented), BUG-025 (1-2) fix measured first, BUG-154
merge measured first, BUG-378 option C.
Gates: ruff ✓ mypy ✓ pytest 4308 passed, 2 skipped
Commit: (this commit) fix(parser): a figure filed before its period ends isn't that period's (BUG-370, BUG-025)
Next: BUG-025 (1-2), BUG-154, BUG-378; the TTM worker.

## Iteration 240: 2026-11-27 00:30: fix (BUG-335, BUG-343, BUG-192, BUG-112); BUG-275 decided
Picked: the TTM and scores group; an opus worker (nothing moved).
Did: a derived quarter's EPS uses its own figure within rounding; TTM rows carry a frame; predictability says why
a 1-star rating; the data-quality score starts at the first year with flows.
- RED: 27 failed on dcaf8c3; GREEN. 29 of 29 mutants; bug193's re-quoted; div1's 10 of 10. Look-ahead 0.
- DB copies: 0 medians, verdicts, labels; data-quality scores of 9 tickers up.
Result: BUG-335, 343, 192, 112 VERIFIED. BUG-275 decided by the user: A (spread), measured first.
Gates: ruff ✓ mypy ✓ pytest 4341 passed, 2 skipped
Commit: (this commit) fix: quarterly EPS within rounding; TTM frames; predictability notes; quality from the first year with flows (BUG-335, -343, -192, -112)
Next: BUG-378 (no moves), BUG-154 and BUG-025 (to the user), BUG-275.

## Iteration 241: 2026-11-27 00:20: fix (BUG-378 option C; BUG-020 documented)
Picked: the user's dividend decisions; an opus worker (BUG-378 moved nothing).
Did: the oracle first (own commit), then the gate: a slipped year with more payments than its sides keeps SEC's
figure when it is at least half the side's; the README explains dividends per share as filed.
- RED: 7 failed on 3b185ce; GREEN. 14 of 14 mutants; 20 re-quoted (20 of 20); ttm1's 29 of 29.
Result: BUG-378 VERIFIED; BUG-020 documented. The user approved BUG-154 and BUG-025 (1-2) after the measurements.
Gates: ruff ✓ mypy ✓ pytest 4361 passed, 2 skipped
Commit: (this commit) fix(valuation): a slipped year with more payments than its sides keeps SEC's figure (BUG-378); dividends as filed documented (BUG-020)
Next: BUG-154, BUG-025 (1-2), BUG-275.

## Iteration 242: 2026-11-27 01:30: fix (BUG-154; the user's decision)
Picked: BUG-154, measured and approved by the user; an opus worker (rebased onto 7e4146f).
Did: every dividend reader treats the same amount within 7 days as one payment.
- RED: failed on 7e4146f (new module import + 7); GREEN. 12 of 12 mutants; b378's 14 of 14. mypy now covers the new module.
- DB copies: 12 payments, 48 div_yield rows; 0 medians, verdicts, labels.
Result: BUG-154 VERIFIED.
Gates: ruff ✓ mypy ✓ (84 files) pytest 4374 passed, 2 skipped
Commit: (this commit) fix(dividends): a payment stored twice counts once (BUG-154)
Next: BUG-025 (1-2), then code review 39.

## Iteration 243: 2026-11-27 01:45: fix (BUG-025 parts 1-2; the user's decision)
Picked: BUG-025 (1-2), measured and approved by the user; an opus worker (stacked on BUG-154).
Did: the dividend-gap check uses a recent median spacing and runs to the collection day.
- RED: 10 failed on 5b3b544; GREEN. 10 of 10 mutants (1 re-quoted); b154r 12/12, div1 10/10.
- DB copies: CRH and SW DDM N/A; medians CRH base 66.30 -> 70.35, SW 31.28 -> 30.09; 0 verdicts, labels.
Result: BUG-025 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4384 passed, 2 skipped
Commit: (this commit) fix(dividends): the gap check uses recent spacing and runs to the collection day (BUG-025)
Next: code review 39 (6 units since review 38).

## Iteration 244: 2026-11-27 02:30: code review 39
Picked: code review 39 (34c87fa..bef1111: BUG-383, 370/025, ttm1 group, 378/020, 154, 025); an opus reviewer.
Did: `qa/evidence/review39.txt`; 2 probes failing at HEAD and at base (pre-existing); review 38's probe passes.
Result: no Critical or Important. Minors -> BUG-384, BUG-385 (P3). Checked right: no look-ahead in _filed_ahead or
the collection-day close; BUG-154's readers; the DDM gate code vs oracle; BUG-335's EPS basis; scored_years; 3.9 syntax.
Gates: unchanged (qa/ only)
Commit: (this commit) chore(qa): code review 39 recorded (BUG-384, BUG-385)
Next: BUG-384, BUG-385; BUG-275 (measuring).

## Iteration 245: 2026-11-27 03:00: fix (BUG-384, BUG-385)
Picked: code review 39's findings; a sonnet worker (nothing moved beyond ORLY's $6K-74K quarterly leases).
Did: a figure equal to the long-term total isn't an 'other' figure; the collection's yearly dividend sums dedupe.
- RED: 3 failed on 91c848e; GREEN. 5 of 5 + 2 of 2 mutants; bug383 (re-quoted) 11/11, debt1 18/18, b154r 12/12.
Result: BUG-384, BUG-385 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4387 passed, 2 skipped
Commit: (this commit) fix: a twice-tagged debt total; the run's yearly dividends count a doubled payment once (BUG-384, BUG-385)
Next: BUG-275 (measuring), remaining P3s.

## Iteration 246: 2026-11-27 05:00: fix (BUG-019, BUG-130, BUG-236)
Picked: the web group; a sonnet worker (display only).
Did: the DVD panel leaves spin-offs out of its sums; the small-split refusal says what a collection does; an
unranked company is told its industry ranks aren't computed yet.
- RED: failed on 7964c1c; GREEN. 12 of 12 mutants; store2 15/15, bug385 2/2.
Result: BUG-019, 130 (message; the user kept the 3:2 rule), 236 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4400 passed, 2 skipped
Commit: (this commit) fix(web): spin-offs out of the dividend sums; an honest small-split message; unranked industries (BUG-019, -130, -236)
Next: the val3 fixes (079, 178, 250), BUG-301 (c) measured, BUG-315 pinned, BUG-275 with the open-year carry.

## Iteration 247: 2026-11-27 06:30: fix (BUG-079, BUG-178, BUG-250; the user's decision for CCI's label)
Picked: the valuation-history group; an opus worker (rebased onto 16de73e).
Did: price days in New York's calendar; Yahoo's count moves by splits only; a quarter known by the last weekday;
a trailing year ending after the collection isn't known.
- RED: 32 failed on 16de73e; GREEN. 16 of 16 mutants; web2 12/12, store2 15/15.
- DB copies: CCI label None -> below; 0 medians, verdicts.
Result: BUG-079, 178, 250 VERIFIED; BUG-302 VERIFIED (by Q9). BUG-184 waits for HON's 10-K. New: BUG-386 (P3).
Gates: ruff ✓ mypy ✓ pytest 4438 passed, 2 skipped
Commit: (this commit) fix(history): New York price days; splits-only share basis; a future trailing year isn't known (BUG-079, -178, -250)
Next: BUG-301 (c), BUG-315 pins.

## Iteration 248: 2026-11-27 18:30: fix (BUG-301 option c, BUG-315 pinned; the user's decisions)
Picked: the val3 worker's handed-back items, decided and (301) measured.
Did: a band of 3-4 years stops interpolating toward its extremes; Q5's fallback edges pinned.
- RED: 2 failed on fb8a6b0 (301); 315 pins pass. 6 + 3 mutants killed; v3r 16/16.
- DB copies (301): 27 medians bear/bull, AON and KVUE fair -> expensive; 0 labels.
Result: BUG-301, BUG-315 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4443 passed, 2 skipped
Commit: (this commit and the one before) BUG-315 pins; fix(valuation): bands of 3-4 years don't reach for outliers (BUG-301)
Next: code review 40 (5 units since review 39), BUG-275 (open-year carry, measuring).

## Iteration 249: 2026-11-27 19:30: code review 40
Picked: code review 40 (bef1111..6e7c2c7: BUG-384/385, web 019/130/236, history 079/178/250, 315, 301); an opus reviewer.
Did: `qa/evidence/review40.txt`; 2 probes failing at HEAD, passing at base; review 39's probes pass.
Result: no Critical or Important. Minors -> BUG-387 (BUG-384 regression), BUG-388 (BUG-250 regression). Checked
right: new_york_day_of's forms on 3.9; remaining [:10] truncations decided; BUG-301's band; the DVD spin-off order.
Gates: unchanged (qa/ only)
Commit: (this commit) chore(qa): code review 40 recorded (BUG-387, BUG-388)
Next: BUG-387, BUG-388; BUG-275 (measuring).

## Iteration 250: 2026-11-27 21:30: fix (BUG-387; BUG-130's spin-off wording)
Picked: code review 40's M1 and note; an opus worker (0 cells move).
Did: a noncurrent figure that plus the line makes the total still shows the total holds the line; a spin-off factor
isn't promised a restatement.
- RED: 5 + 5 failed on 0bc9b9e; GREEN. bug387 5/5, bug384 (re-quoted) 5/5, bug383 11/11, bug130 4/4, web2 13/13.
- The full suite caught a leftover mutant in the worker's quote_refresh diff (<= on the lower bound); reverted.
Result: BUG-387 VERIFIED; BUG-130's wording done.
Gates: ruff ✓ mypy ✓ pytest 4454 passed, 2 skipped
Commit: (this commit) fix: a noncurrent figure beside its total; a spin-off isn't promised a restatement (BUG-387, BUG-130)
Next: BUG-386, BUG-388 (measured: nothing moves); BUG-275 without option B.

## Iteration 251: 2026-11-27 22:00: fix (BUG-386, BUG-388)
Picked: CCI's stray row (parser) and code review 40's M2; an opus worker (measured: nothing moves).
Did: an instant dated after its filing makes no quarter; a period is never known before it ends.
- RED: 5 failed on c0e4465; GREEN. bug386 2/2, bug388 5/5, v3r 16/16, div1 10/10, bug387 5/5. Look-ahead 0.
Result: BUG-386, BUG-388 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4461 passed, 2 skipped
Commit: (this commit) fix: an instant dated after its filing makes no quarter; never known before the end (BUG-386, BUG-388)
Next: BUG-275 without option B (worker stopped at the usage limit); review 41 after it.

## Iteration 252: 2026-11-28: fix (BUG-275; the user's decisions)
Picked: BUG-275 option A + open-year carry, without B; an opus worker (three rounds, measured each time).
Did: a 10-K's untagged amortization is spread over the year's quarters by days and carried into the open year.
- RED: 10 failed on 0bc4f86; GREEN. 26 of 26 mutants; bug386 2/2, bug387 5/5, ttm1 29/29. Look-ahead 0.
- DB copies: 0 medians, verdicts, labels; 4 historical values within labels; latest TTMs unchanged.
Result: BUG-275 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4490 passed, 2 skipped
Commit: (this commit) fix(parser): a 10-K's untagged amortization spread over its quarters and carried into the open year (BUG-275)
Next: code review 41.

## Iteration 253: 2026-11-28: fix (BUG-280); BUG-336, BUG-058 decided
Picked: the gather group; an opus worker (BUG-280 moved nothing offline).
Did: an older report the companyfacts lack, before one they carry, is named, read from its XBRL, and the run is
incomplete until it is read.
- RED: 8 failed on b6f596f; GREEN. 16 of 16 mutants (9 older re-written); bug380, bug344-requoted.
Result: BUG-280 VERIFIED; BUG-336 WONTFIX (user); BUG-058 decided B (explain).
Gates: ruff ✓ mypy ✓ pytest 4501 passed, 2 skipped
Commit: (this commit) fix(gather): an older report the companyfacts lack is read too (BUG-280)
Next: BUG-058 B; the shares group (running); code review 41.

## Iteration 254: 2026-11-28: fix (BUG-058 option B)
Picked: BUG-058 per the user's decision; an opus worker.
Did: a foreign issuer without quarters is told its 6-K interims aren't read.
- RED: 3 failed on 363cf03; GREEN. 7 of 7 mutants; bug280 16/16.
Result: BUG-058 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4506 passed, 2 skipped
Commit: (this commit) fix(gather): a foreign issuer without quarters is told why (BUG-058)
Next: code review 41 (5 units since review 40); the shares group (paused at the usage limit).

## Iteration 255: 2026-11-28: fix (BUG-096, 105, 146, 369); code review 41; decisions on BUG-339, 086, 390
Picked: the share-count group (an opus worker) and code review 41 (6e7c2c7..d2bead4; an opus reviewer).
Did: an own 3-month count makes a quarter only on a quarter step; a 10-Q's TTM span isn't a year; repeated figures
keep their first filing's split basis and restated EPS shows a split; a count no EPS checks follows its checked twin.
- RED: 12 failed on d2bead4; GREEN. 26 of 26 mutants; bug275's m275_as_filed_off re-quoted (26/26). Look-ahead 0.
- DB copies: 0 medians, verdicts, labels; quarterly/TTM/history rows move (GOOGL, ROL, HRL, COP, ...).
Review 41: Minors -> BUG-389 (BUG-387 edge), BUG-390 (BUG-275 spread read early by the history). New P2: BUG-391.
Result: BUG-096, 105, 146, 369 VERIFIED; BUG-086 WONTFIX (user); BUG-339 decided A; BUG-390 decided (known at the 10-K).
Gates: ruff ✓ mypy ✓ pytest 4530 passed, 2 skipped
Commit: (this commit) fix(parser): quarter counts, TTM spans, split bases, vintage share scale (BUG-096, -105, -146, -369); review 41
Next: BUG-391 (P2), BUG-390, BUG-389, BUG-339 option A.

## Iteration 256: 2026-11-28: fix (BUG-339 option A, BUG-389); BUG-390, BUG-391 prepared for the user
Picked: the shares worker's round 2 and the BUG-390 worker.
Did: a count no EPS checks takes the scale net income / EPS points to (vintages); a figure equal to the total leaves
the current line read.
- RED: 7 failed on e88639d; GREEN. b339 7/7, b389 4/4, bug387 (re-quoted) 5/5, shares1 26/26.
- BUG-390 and BUG-391 measured, held: they move labels (see their entries).
Result: BUG-339, BUG-389 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4539 passed, 2 skipped
Commit: (this commit) fix(parser): an unchecked count's scale from net income / EPS; a figure equal to the total (BUG-339, BUG-389)
Stopped after this unit at the user's request ("stop after current work finish").

## Iteration 257: 2026-11-28: fix (BUG-391), the user's approval
Picked: BUG-391 (P2), prepared in iteration 256; the user approved the measured moves on resume.
Did: an EPS implying under 100,000 shares rescales and confirms nothing; pass 2 never rescales a count pass 1 checked.
- RED: 3 failed / 1 passed on 87dbe22; GREEN. b391 5/5, shares1 25/25 (m369_no_floor retired), bug329 17/17 (2 stale at HEAD already).
Result: BUG-391 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4543 passed, 2 skipped
Commit: (this commit) fix(parser): a mis-scaled EPS rescales no count; pass 2 keeps checked counts (BUG-391)
Next: BUG-390 (the user approved the main fix).

## Iteration 258: 2026-11-28: fix (BUG-390), the user's approval
Picked: BUG-390, prepared in iteration 256; the user chose the main fix over the variant.
Did: spread quarters carry their source tags; the valuation history knows such a trailing year on its 10-K's first filing day.
- RED: 15 failed on 97f5649; GREEN. bug390 14/14.
Result: BUG-390 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4558 passed, 2 skipped
Commit: (this commit) fix(valuation): spread quarters wait for their 10-K in the history (BUG-390)
Since review 41: 4 units (shares e88639d, 339/389, 391, 390) -> review 42 after 1 more.

## Iteration 259: 2026-11-28: fix (BUG-261); BUG-299 already fixed; BUG-276 prepared for the user
Picked: the dna1 worker's sets (b261, b276).
Did: AXP's and COF's balance-sheet cash line (CashCashEquivalentsAndFederalFundsSold) is the cash.
- RED: 5 failed on 7dbc9bb; GREEN. dna1-b261 3/3, requoted bug161/bug142 3/3.
- BUG-276 measured, held: FLEX owner-earnings verdict fair -> cheap, VEEV N/A -> expensive.
Result: BUG-261 VERIFIED; BUG-299 VERIFIED (5efa1be).
Gates: ruff ✓ mypy ✓ pytest 4563 passed, 2 skipped
Commit: (this commit) fix(parser): a balance sheet's cash line with federal funds sold is the cash (BUG-261)
Since review 41: 5 units -> review 42 next.

## Iteration 260: 2026-11-28: fix (BUG-276), the user's approval
Picked: the dna1 worker's b276; the user approved the measured moves (leave TXN).
Did: D&A carried on OtherDepreciationAndAmortization / AmortizationOfDeferredCharges is read where the filing proves its meaning.
- RED: 9 failing first; GREEN. dna1-b276 and bug170 specs (see verify file).
Result: BUG-276 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4582 passed, 2 skipped
Commit: (this commit) fix(parser): D&A on other lines where the filing proves them (BUG-276)

## Iteration 261: 2026-11-28: fix (BUG-063, -114, -115, -269); code review 42
Picked: the valid1 worker's set (rebased onto e9ef417); review 42 (d2bead4..e9ef417).
Did: minority_interest derived where the balance sheet proves it; temporary equity and excise lines in the quality checks; short_term_debt back in the outlier check.
- RED: 24 failing first; GREEN. valid1 28/28, requoted q20 1/1, dna1-b276 17/17.
- Review 42: no Critical/Important; Minor 1 -> BUG-395 (BUG-390 incomplete: the spread can come from a later 10-K).
Result: BUG-063, 114, 115, 269 VERIFIED; BUG-395 filed.
Gates: ruff ✓ mypy ✓ pytest 4616 passed, 2 skipped
Commit: (this commit) fix(validation): derived NCI, temporary equity and excise in the checks, short-term debt outliers (BUG-063, -114, -115, -269); review 42
Since review 42: 0 units.

## Iteration 262: 2026-11-28: fix (BUG-392)
Picked: BUG-392 (P2), the bug392 worker's set.
Did: a revenue figure below the one its own filing's statement adds up to is a part and isn't read.
- RED: 6 failing first; GREEN. bug392 12/12, bug328 15/15 (2 stale: 1 at HEAD, 1 reshaped in bug392's spec), bug252 11/11.
- 0 medians, verdicts, labels: applied without the user per the loop's rules. New BUG-396 (YUM FY2015 residual).
Result: BUG-392 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4627 passed, 2 skipped
Commit: (this commit) fix(parser): a revenue part its own filing's statement shows gives way to the revenue (BUG-392)
Since review 42: 1 unit.

## Iteration 263: 2026-11-28: fix (BUG-395), the user's approval
Picked: BUG-395 (review 42, Minor 1); the user approved the measured moves (SWK label below -> above).
Did: each spread quarter stores the 10-K that supplied its spread; the history knows its trailing years from that 10-K.
- RED: 10 failing first; GREEN. bug395 19/19 (5 re-quoted older mutants), bug390 11/11 (3 stale, re-quoted in bug395's spec), bug392 12/12.
Result: BUG-395 VERIFIED.
Gates: ruff ✓ mypy ✓ pytest 4637 passed, 2 skipped
Commit: (this commit) fix(valuation): a spread quarter is known from the 10-K that supplies it (BUG-395)
Since review 42: 2 units.

## Iteration 264: 2026-11-28: fix (BUG-101, -119, -097, -393)
Picked: the valid2 worker's four sets (small VALID group).
Did: bank efficiency ratio from revenue without noninterest income; README to revenue's real rules; the empty-record currency; managed care's medical costs in the gross-profit check.
- RED: RED 6 failed, 438 passed on HEAD's src; GREEN. Mutants 17 of 17 killed (valid2-b101/119/097/393)
- 0 medians, verdicts, owner-earnings verdicts, labels: applied without the user per the loop's rules. New BUG-397 (P2, managed care gross margin; needs the user).
Result: BUG-101, BUG-119, BUG-097, BUG-393 VERIFIED.
Gates: ruff clean; mypy clean (84 files); pytest 4654 passed, 2 skipped
Commit: (this commit) fix(validation): bank efficiency ratio, managed care's gross-profit check, the empty-record currency, revenue's README (BUG-101, -393, -097, -119)
Since review 42: 3 units (review 43 due).

## Iteration 265: 2026-11-29: code review 43; fix (BUG-062, -394, -396), the user's decision
Picked: code review 43 (scope e9ef417..dade07d, `qa/evidence/review43.txt`): 0 Critical, 0 Important, 4 Minor -> BUG-398 (M1+M4), BUG-399 (M3), a note on BUG-269 (M2). Then the vintage1 worker's option D, the user's choice over E.
Did: an identity's figures of a year (revenue's, the balance sheet's) are read from filings on its lead's basis.
- RED: RED 10 failed, 7 passed on HEAD's src; GREEN. Mutants 19 of 19 killed (vintage1); bug392 12/12, valid1 28/28, valid2-b393 7/7
- User approved: GL median_base 151.39 -> 139.86, CINF median_bear 146.52 -> 142.71; 0 verdicts, labels. New BUG-400 (CCI cost of revenue part).
Result: BUG-062, BUG-394, BUG-396 VERIFIED.
Gates: ruff clean; mypy clean (84 files); pytest 4671 passed, 2 skipped
Commit: (this commit) fix(parser): a year's identity is read from filings on one basis (BUG-062, -394, -396); review 43
Since review 43: 1 unit.

## Iteration 266: 2026-11-29: fix (BUG-398, -399)
Picked: the mc1 worker's small sets (review 43, M1/M3/M4); its BUG-397 set (with BUG-400) waits on the full measurement and the user.
Did: the bank efficiency ratio's revenue fallback needs revenue >= NII; the filed-line comments say what `_filed` reads.
- RED: RED 1 failed, 17 passed on HEAD's src; GREEN. Mutants mc1-b398 3/3, valid2-b101 4/4, valid2-b393 7/7 killed
- 0 medians, verdicts, labels: applied without the user per the loop's rules.
Result: BUG-398, BUG-399 VERIFIED.
Gates: ruff clean; mypy clean (84 files); pytest 4672 passed, 2 skipped
Commit: (this commit) fix(metrics): the bank revenue fallback needs revenue at or above NII; filed-line wording (BUG-398, -399)
Since review 43: 2 units.

## Iteration 267: 2026-11-29: fix (BUG-397, -400), the user's decision
Picked: BUG-397 (P2) with BUG-400; measured on all 502 first (the user's measure-first), then the user chose option A and accepted the inventory-turnover move.
Did: a cost of revenue holds the direct cost lines (medical costs, a lessor's direct costs) its filing's total costs and income prove.
- RED: RED 9 failed, 33 passed on HEAD's src; GREEN. Mutants mc1-b397 15/15, requoted 3/3 (m393 x2, m063 stale by this fix), vintage1 19/19 killed
- User approved: 0 medians, verdicts, labels; Piotroski UNH/ELV/CVS -1, UNH composite 68 -> 66, gross_margin_decline new at UNH/ELV.
Result: BUG-397, BUG-400 VERIFIED.
Gates: ruff clean; mypy clean (84 files); pytest 4689 passed, 2 skipped
Commit: (this commit) fix(parser): cost of revenue holds the medical and direct costs its filing proves (BUG-397, -400)
Since review 43: 3 units (review 44 due).

## Iteration 268: 2026-11-29: code review 44
Picked: code review 44 (scope dade07d..e4a6b11, `qa/evidence/review44.txt`).
Did: 0 Critical; 2 Important, both with 0 stored cases (BUG-401 BUG-397 double sum, BUG-402 BUG-062 drops a BUG-061 repair); Minors BUG-403 (provenance), BUG-404 (docs), BUG-405 (SBAC stray cost, pre-existing).
Result: 5 filed; the loop stops here at the user's request.
Commit: (this commit) qa: code review 44 (BUG-401..405)
Since review 44: 0 units.

## Iteration 269: 2026-11-29: fix (BUG-265); BUG-266, -298 closed; BUG-263 to the user
Picked: the val3 worker's second round (VAL seams).
Did: a split two found splits multiply to is no third split (CPRT); DD and ROL already fixed at HEAD; KDP's predecessor years built and measured (A/B/C) for the user.
- RED: RED 3 failed, 2 passed on HEAD's src; GREEN. Mutants val3-b265 5/5, shares1 25/25 killed
- 0 medians, verdicts, owner-earnings verdicts, labels for BUG-265: applied without the user per the loop's rules. New BUG-406 (KDP history pairs two companies).
Result: BUG-265, BUG-266, BUG-298 VERIFIED; BUG-263 NEEDS-USER. The loop stops here at the user's request.
Gates: ruff clean; mypy clean (84 files); pytest 4694 passed, 2 skipped
Commit: (this commit) fix(parser): two splits between one pair of filings are no third split (BUG-265)
Since review 44: 1 unit.

## Iteration 270: 2026-12-06: fix (BUG-263 option A, ECHO as KDP)
Picked: BUG-263, decided by the user on resume (option A; ECHO handled the same as KDP).
Did: the scores oracle's predecessor rule first (own commit), then the rule in valuation inputs and the scores: a reverse merger's predecessor years keep their totals but lose their per-share figures in the scores.
- RED: tests/test_predecessor_years.py errors on HEAD's src (imports the new rule; the worker's shimmed RED: 15 failed); GREEN. Mutants val3-b263 14/14 killed.
- Measured (val3, on DB copies): 0 medians, verdicts, owner-earnings verdicts, labels; composites KDP 60->62, ECHO 22->15, small rank ripples.
- Also: QA scratch and DB backups moved to D:\stockdb-qa and D:\stockdb-backups at the user's request; finished scratch folders deleted (54 GB -> 8.2 GB; scripts kept in tools\scripts-archive).
Result: BUG-263 VERIFIED.
Gates: ruff clean; mypy clean (84 files); pytest 4709 passed, 2 skipped
Commit: (this commit) fix(scores): a reverse merger's predecessor years give the scores no per-share figures (BUG-263)
Since review 44: 2 units.

## Iteration 271: 2026-12-06: fix (BUG-205 ownership edge cases); BUG-195 board row
Picked: the own205 worker (ownership and plan, clear of the parser the rev44 worker holds).
Did: former universe CUSIPs re-asked of OpenFIGI; a quarter standing on less than its filer filed is incomplete; amendment repeats matched against all the filer's earlier standing rows; the asterisk item closed as BUG-212's (my call: no ticker can carry it now). M5-7 row for Altman Z''.
- RED: RED 6 failed, 181 passed on HEAD's src; GREEN. Mutants bug205 11/11, bug211 31/31, bug212 40/40 killed
- Real DB: 0 quarters change (all 235 byte-identical); no valuation, score or label touched.
Result: BUG-205, BUG-195 VERIFIED.
Gates: ruff clean; mypy clean (84 files); pytest 4715 passed, 2 skipped
Commit: (this commit) fix(ownership): a quarter stands whole or is incomplete; repeats and former universe codes (BUG-205); Z'' on the board (BUG-195)
Since review 44: 3 units.

## Iteration 272: 2026-12-06: fix (BUG-401..405, code review 44's findings)
Picked: the rev44 worker (review 44: two Important, three Minor).
Did: no cost-lines sum where the filing's GrossProfit proves the cost holds them; a repaired figure stays repaired through _read_together; a re-read year names its latest source filing; README wording; SBAC/CBRE stray cost-of-revenue parts not read (0.1 bound, measured first; my call to accept it).
- RED: RED 14 failed, 45 passed on HEAD's src; GREEN. Mutants rev44 20/20, mc1-b397 15/15 + requoted 3/3, vintage1 19/19, bug392 (requoted) 12/12 killed
- Measured on DB copies (all 502 re-collected offline at HEAD): 0 medians, verdicts, owner-earnings verdicts, labels; SBAC FY2009-12 and CBRE FY2015-16 cost of revenue corrected; 53 filed_date rows earlier. New BUG-407 (costs in parts), BUG-408 (CBRE 2016 quarters).
Result: BUG-401..405 VERIFIED.
Gates: ruff clean; mypy clean (84 files); pytest 4741 passed, 2 skipped
Commit: (this commit) fix(parser): cost of revenue: no double sum, repairs kept, stray parts left out; filed_date from the source (BUG-401..405)
Since review 44: 4 units.

## Iteration 273: 2026-12-06: fix (BUG-406, KDP history pairs two companies)
Picked: the bug406 worker; the user approved KDP's label move (below -> near) and the oracle tweak.
Did: the history oracle's seam gate skips seams across months without a market cap (own commit); a reverse merger's acquirer count is not paired with the other company's prices before the acquirer's first annual report.
- RED: on HEAD's src the file fails to import the rule (the worker's shimmed RED: 19 failed, 1 passed); GREEN. Mutants bug406 20/20 and 15 covering specs all killed (stale as at HEAD)
- Moves: KDP label below -> near (the user's decision); 0 medians, verdicts, owner-earnings verdicts.
Result: BUG-406 VERIFIED. Also: the user decided BUG-330/331/255/374 (80d02c9).
Gates: ruff clean; mypy clean (84 files); pytest 4761 passed, 2 skipped
Commit: (this commit) fix(valuation): a reverse merger's acquirer count isn't paired with the other company's prices (BUG-406)
Since review 44: 5 units -> code review 45 due.

## Iteration 274: 2026-12-06: fix (BUG-330, -331, -255, the user's debt decisions)
Picked: the debt3 worker; the user approved the measured moves (all three).
Did: noncurrent lines a same-filing total proves are summed (D); DebtAndCapitalLeaseObligations read as a long-term-debt total less its current part (HST, F, PNC, SPG, MET...); a LongTermDebt a later 10-K re-tags as a note's carrying amount gives way (CVX FY2018). BUG-253: COP left (no signal).
- RED: RED 31 failed, 23 passed on HEAD's src; GREEN. Mutants bug330 16/16 (+1 stale on the combined tree), bug331 8/8, bug255 8/8, requoted debt specs all killed
- Moves: 0 medians, verdicts, owner-earnings verdicts, labels; historical values HST, KKR, ODFL within labels. New BUG-409 (HST FY2013-15), BUG-410 (F/PNC whole debt), BUG-411 (MET).
Result: BUG-330, BUG-331, BUG-255 VERIFIED.
Gates: ruff clean; mypy clean (84 files); pytest 4814 passed, 2 skipped; look-ahead 0 cells (worker)
Commit: (this commit) fix(parser): debt lines a total proves are summed; DACLO as a total; a re-tagged LongTermDebt gives way (BUG-330, -331, -255)
Since review 44: 6 units (review 45 next).

## Iteration 275: 2026-12-06: oracle (BUG-109, BUG-196: checks the code doesn't share)
Picked: the oracle109 worker (QA tooling; no product code, no stored data).
Did: the valuation oracle checks the stored bars and payments against the snapshot price and dividend rate; the scores oracle spot-checks PP&E, debt and operating income against raw companyfacts.
- RED: RED 12 failed on HEAD's oracles; GREEN. Mutants oracle109 16/16 killed
- Each new gate fails its broken DB copy and passes the clean one; levels 1-2 unchanged.
Result: BUG-109, BUG-196 VERIFIED.
Gates: ruff clean; mypy clean (84 files); pytest 4826 passed, 2 skipped
Commit: (this commit) test(oracle): basis and companyfacts gates the code doesn't share (BUG-109, -196)
Since review 44: 7 units (review 45 next).

## Iteration 276: 2026-12-07: code review 45 (e4a6b11..82276da)
Picked: review cadence (7 units since review 44).
Did: 0 Critical; 1 Important (BUG-425: the new companyfacts gate fails on current long-term debt, tuned on a pre-Q23 parse); Minors BUG-426 (history oracle gap exemption too wide), BUG-427 (BUG-205 regression on a CUSIP change), BUG-428 (docs); observed BUG-429 (KVUE debt empty).
Result: 5 filed. Also 89f6421 split BUG-259/294 into BUG-412..424.
Commit: (this commit) qa: code review 45 (BUG-425..429)
Since review 45: 0 units.

## Iteration 277: 2026-12-07: oracle (BUG-425, BUG-426, code review 45)
Picked: the rev45fix worker (code review 45's findings; 0 valuation moves).
Did: the scores oracle reads Q23's and DACLO's debt by its own rules; the history oracle's gap exemption only inside a reverse merger's window.
- RED: RED (with 427) 10 failed, 74 passed on HEAD; GREEN. Mutants b425 11/11, b426 9/9, oracle109 16/16 killed
Gates: ruff clean; mypy clean (84 files); pytest 4837 passed, 2 skipped
Commit: (this commit) test(oracle): companyfacts gate reads current debt; seam gaps exempt only in merger windows (BUG-425, -426)
Since review 45: 1 unit.

## Iteration 278: 2026-12-07: fix (BUG-427, BUG-428, code review 45)
Picked: the rev45fix worker (code review 45's findings; 0 valuation moves).
Did: a retired universe CUSIP keeps its ticker on a no-match answer; README on BUG-406's no-reference case.
- RED: RED (with 425/426) 10 failed, 74 passed on HEAD; GREEN. Mutants b427 4/4, bug205 11/11, bug406 20/20 killed
Gates: ruff clean; mypy clean (84 files); pytest 4837 passed, 2 skipped
Commit: (this commit) fix(ownership): a CUSIP change keeps its ticker on OpenFIGI's no match (BUG-427); docs (BUG-428)
Since review 45: 2 units.

## Iteration 279: 2026-12-07: BUG-374 measured, to the user
Picked: the bug374 worker (the user's decision: derive EBIT, measure first).
Did: measured the derivation over all 502; Magic Formula ranks move (314 -> 357 ranked), nothing else.
Result: BUG-374 NEEDS-USER (A / A2 / hold). The loop stops here at the user's request.
Commit: (this commit) qa: BUG-374 measured, to the user
Since review 45: 2 units.

## Iteration 280: 2026-12-07: fix (BUG-407, BUG-408, cost of revenue in parts and a first-quarter stray)
Picked: the user said "continue fix bug" (BUG-374 still with the user); branch qa/loop-3 off main c8a90a0. The bug407 worker (opus).
Did: a cost of goods and a cost of services shown as the cost of revenue are summed (BUG-407); a first quarter's stray is measured against another report of the same period (BUG-408 Q1/Q2). New BUG-430 (Q4 on two bases).
- RED: RED on HEAD's src: tests/test_cost_parts.py fails to import _cost_parts_summed (the worker's shimmed RED: 7 failed, 29 passed); GREEN. Mutants bug407 18/18 killed; covering specs rev44 (+2 requoted), vintage1, bug392, mc1-b397 (+requoted), valid2-b393 all killed (4 stale, stale at HEAD too)
- Moves: 0 medians, verdicts, owner-earnings verdicts, labels, scores; gross_margin 102 annual cells FY2007-18.
Result: BUG-407, BUG-408 VERIFIED. bug429 worker handed back options (KVUE label None -> near) -> to the user.
Gates: ruff All checks passed; mypy Success: no issues found in 84 source files; pytest 4859 passed, 2 skipped
Commit: (this commit) fix(parser): cost of revenue filed in parts is summed; a first quarter's stray cost is caught (BUG-407, BUG-408)
Since review 45: 3 units.

## Iteration 281: 2026-12-07: fix (BUG-429, KVUE read under its stored CIK)
Picked: the bug429 worker; the user chose option A (2026-12-07) after seeing KVUE's label move None -> near.
Did: on a ticker-map miss the collection reads the SEC under the CIK the database stores for the ticker.
- RED: RED on HEAD's src: 3 failed, 4 passed; GREEN. Mutants bug429 9/9 killed; covering bug309 2/2, bug358-359-373 8/8, bug232 25/25 (7 stale, stale at HEAD too)
- Moves: KVUE label None -> near (the user's decision); 0 medians, verdicts, owner-earnings verdicts.
Result: BUG-429 VERIFIED. The user also chose BUG-374 option A (applied next).
Gates: ruff All checks passed; mypy Success: no issues found in 84 source files; pytest 4866 passed, 2 skipped
Commit: (this commit) fix(fetch): a ticker the SEC's map no longer lists is read under its stored CIK (BUG-429)
Since review 45: 4 units.

## Iteration 282: 2026-12-08: fix (BUG-374, EBIT derived where no operating income is filed)
Picked: the bug374 set; the user chose option A (2026-12-07).
Did: per year, outside banks and insurers, EBIT = pretax income + interest expense where no operating income is tagged, marked as derived; only the Magic Formula reads it. Filed BUG-431 (InterestExpenseNonoperating).
- RED: RED on HEAD's src: 31 failed, 55 passed; GREEN. Mutants bug374 23/23, requoted-ttm1 2/2 killed; covering bug179 14/14, bug193 42/43 (m193_predictability_short_window_reason_changed survives at HEAD too, unrelated), bug193-requoted 1/1, bug197-199 2/2, bug198 28/28, bug353 20/20, industries-m5-2 77/77 (4 stale), ttm1 27/27 (2 stale), web2 13/13
- Moves (measured on 82276da): 0 medians, verdicts, owner-earnings verdicts, labels; Magic Formula ranked 314 -> 357.
Result: BUG-374 VERIFIED; BUG-431 filed.
Gates: ruff All checks passed; mypy Success: no issues found in 84 source files; pytest 4897 passed, 2 skipped
Commit: (this commit) fix(scores): EBIT is pretax income plus interest where no operating income is filed (BUG-374)
Since review 45: 5 units -> review 46 due.

## Iteration 283: 2026-12-08: code review 46 (82276da..4540680)
Picked: review cadence (5 units since review 45).
Did: 0 Critical; 1 Important (BUG-432 P2: BUG-407's per-filing summation mixes bases; FISV Q2s, BKR Q3 2017 cost above revenue, checked in the review's census); Minor BUG-433 (derived EBIT above EBITDA, 88 years); notes BUG-434 (map-load failure warned as a miss), BUG-435 (summed cost provenance), BUG-436 (no Magic Formula input oracle). Probes 6/6 fail at 4540680, pass at 82276da.
Result: 5 filed.
Commit: (this commit) qa: code review 46 (BUG-432..436)
Since review 46: 0 units.

## Iteration 284: 2026-12-08: fix (BUG-437, a delisted company isn't valued or ranked)
Picked: the bug437 worker; the user chose option A (2026-12-08).
Did: a company whose latest price is over 30 days before the median company's latest price day is marked delisted: valuations N/A with the reason, ranks left out, data kept.
- RED: RED on HEAD's src: 9 failed, 1 passed; GREEN. Mutants bug437 19/19, requoted 6/6 killed; covering bug193 40/41 (m193 short-window survives at HEAD too) 2 stale, bug353 19/19 1 stale, industries-m5-2 76/76 5 stale, ttm1 27/27 2 stale (the newly stale requoted in bug437-requoted)
- Moves: none on today's data (KVUE 21 days behind); KVUE is caught after the next refresh.
Result: BUG-437 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 4907 passed, 2 skipped
Commit: (this commit) fix(valuation): a company with no price for 30 days is delisted, not valued or ranked (BUG-437)
Since review 46: 1 unit.

## Iteration 285: 2026-12-08: fix (BUG-432, cost of revenue summed per period, code review 46)
Picked: the bug432 worker (review 46's Important; regression from BUG-407).
Did: an unproven filing reads the summed cost where an earlier-or-same-day filing proved the same period.
- RED: RED on HEAD's src: 5 failed, 20 passed; GREEN. Mutants bug432 8/8, bug407-requoted 3/3 killed; bug407 15/15 (3 stale, requoted); look-ahead 0 cells
- Moves: 0 medians, verdicts, labels, scores; gross margin CRL FY2012 77.18% -> 34.71%.
Result: BUG-432 VERIFIED; residual BUG-438 filed.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 4916 passed, 2 skipped
Commit: (this commit) fix(parser): a period proven summed is read summed in every filing that repeats it (BUG-432)
Since review 46: 2 units.

## Iteration 286: 2026-12-08: fix (BUG-434 map-load warning, BUG-435 summed cost provenance, code review 46)
Picked: the bug434 worker (review 46 Notes 2 and 3).
Did: a map that couldn't be loaded is named as such; a summed cost of revenue is tagged derived:cost_parts_summed.
- RED: 5 failed on HEAD's src; GREEN. Mutants 15/15 new killed (+3 requoted); covering bug429, bug407, bug432 killed.
- Moves: 0 values, medians, verdicts, labels; source_tags text only (121 annual, 324 vintage cells).
Result: BUG-434, BUG-435 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 4927 passed, 2 skipped
Commit: (this commit) fix: name a ticker map that failed to load; tag a summed cost of revenue derived (BUG-434, BUG-435)
Since review 46: 3 units.

## Iteration 287: 2026-12-08: QA tool (BUG-436, Magic Formula oracle, code review 46)
Picked: the bug436 worker (review 46 Note 1).
Did: an independent oracle for EBIT, earnings yield, return on capital and the Magic Formula rank.
- Tests 14 new (green on HEAD by design). Mutants bug436 15/15, bug374 23/23 killed.
- Real data (502 copy): 0 mismatches in every gate.
Result: BUG-436 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 4941 passed, 2 skipped
Commit: (this commit) qa(oracle): recompute the Magic Formula's EBIT, earnings yield and return on capital (BUG-436)
Since review 46: 4 units.

## Iteration 288: 2026-12-08: fix (BUG-433, EBITDA on EBIT's basis, the variant; code review 46)
Picked: the bug433 worker (user decision: align, measure first; then the variant after the strict rule's measurement).
Did: EBITDA = EBIT + D&A; the net-income fallback only where no operating or pretax income, named in ebitda_basis.
- RED: 15 failed, 48 passed on HEAD's src; GREEN. Mutants bug433 13/13, bug374 23/23, bug436 15/15 killed.
- Moves: 0 medians/verdicts; labels DOC, DVN, EMR, KKR; 4 stars; EBIT > EBITDA 93 -> 14. Applied at the user's standing OK.
Result: BUG-433 VERIFIED; filed BUG-439 (negative stored D&A).
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 4959 passed, 2 skipped
Commit: (this commit) fix(metrics): EBITDA on EBIT's basis; net-income fallback only without operating or pretax income (BUG-433)
Since review 46: 5 units (review 47 due).

## Iteration 289: 2026-12-08: tests (BUG-081 part 1, code review 7's surviving mutants)
Picked: the bug081 worker.
Did: 46 tests holding the ADS ratio, _filed_between, split-detection date, undo and unpriced rules.
- Mutants bug081 21/21 killed; tests green on HEAD's src (test-only).
Result: BUG-081 part 1 VERIFIED; reviews 9 and 10's survivors remain (BUG-081 OPEN).
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5005 passed, 2 skipped
Commit: (this commit) test: hold code review 7's surviving mutants of the ADS and split rules (BUG-081 part 1)
Since review 46: 5 units (review 47 running; test-only units not counted).

## Iteration 290: 2026-12-08: code review 47 (scope 5819b92..bcf77f2: BUG-434/435, BUG-436, BUG-433)
Picked: review 47 (5 units since review 46).
Did: an opus reviewer, `qa/evidence/review47.txt`: 0 Critical, 0 Important, 4 Minor, 5 Notes; mutants 6/12 killed (2 real gaps folded into BUG-440, the rest equivalent).
- Filed BUG-440 (quarterly summed-cost tag), BUG-441 (oracle ranked set), BUG-442 (scores_oracle ranks delisted), BUG-443 (docs).
- Checked clean: the _summed mark doesn't leak; coverage prefix; BUG-434 flag lifecycle (a wording-only race with workers); EBITDA rule recomputed on V.db 9020/9020; every EBITDA consumer on one basis; ebitda_basis migration.
Result: review 47 RECORDED.
Commit: (this commit) qa: code review 47 (BUG-440..443)
Since review 47: 0 units.

## Iteration 291: 2026-12-09: fix (BUG-440..443, code review 47's Minors)
Picked: the rev47fix worker.
Did: quarterly summed-cost tag; both oracles recompute the delisted set and gate the ranked count; docs.
- RED: 13 failed, 50 passed on HEAD's src; GREEN. Mutants bug440 5/5, bug441 9/9, bug442 8/8; covering bug435, bug432, bug436, bug437 killed.
- Moves: 0 values, medians, verdicts, labels; 7 quarterly source_tags. Oracles on V.db pass (magic 7/7, scores 14/14).
Result: BUG-440, 441, 442, 443 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5021 passed, 2 skipped
Commit: (this commit) fix: tag a summed first-quarter cost; oracles recompute the delisted set (BUG-440..443)
Since review 47: 1 unit.

## Iteration 292: 2026-12-09: tests (BUG-081 part 2, reviews 9 and 10's surviving mutants)
Picked: the bug081b worker.
Did: 62 tests holding the migration lock, ADS count, TTM counts, split-seam and EPS-scale rules.
- Mutants bug081b 31/32 killed (m92_own_nonpositive equivalent); tests green on HEAD's src (test-only).
Result: BUG-081 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5083 passed, 2 skipped
Commit: (this commit) test: hold reviews 9 and 10's surviving mutants (BUG-081 part 2)
Since review 47: 1 unit (test-only units not counted).

## Iteration 293: 2026-12-09: fix (BUG-439, negative D&A)
Picked: the bug439 worker (BUG-433 residual).
Did: a negative D&A fact gives way to the next tag; a proven sign-flipped filing is read by magnitude.
- RED: 13 failed on HEAD's src; GREEN. Mutants bug439 9/9; D&A specs killed (7 stale before). Look-ahead 0.
- Moves: 0 medians/verdicts; KKR OE verdict cheap -> None, KKR label near -> below, AES star 1 -> 2.5; applied at the user's standing OK (orchestrator's recommendation).
Result: BUG-439 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5096 passed, 2 skipped
Commit: (this commit) fix(parser): a negative D&A gives way to the filing's positive figure; a proven flip is read by magnitude (BUG-439)
Since review 47: 2 units.

## Iteration 294: 2026-12-09: fix (BUG-409, BUG-411 debt totals; BUG-410 WONTFIX)
Picked: the debt4 worker (BUG-331's residuals).
Did: HST's senior notes set aside beside the obligations total; MET's narrower obligations set aside beside its long-term debt line.
- RED: 13 failed, 22 passed on HEAD's src; GREEN. Mutants debt4 12/12, bug319-requoted-debt4 4/4; covering specs killed. Look-ahead 0.
- Moves: 0 medians, verdicts, labels, scores; HST/MET debt and valuation_history EV. BUG-410 WONTFIX (A); filed BUG-444 (Ford FY2018-25).
Result: BUG-409, BUG-411 VERIFIED; BUG-410 WONTFIX.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5115 passed, 2 skipped
Commit: (this commit) fix(parser): HST's notes and MET's narrower obligations give way to the balance sheet's debt (BUG-409, BUG-411)
Since review 47: 3 units.

## Iteration 295: 2026-12-09: fix (BUG-412, 413, 414 short-term debt)
Picked: the debt5 worker (BUG-259's split items).
Did: the balance sheet's identity, LongTermDebt and issuance costs decide whether borrowings hold the maturities; an earlier filing's noncurrent figure marks a LongTermDebt as a line; paper inside the maturities is counted once.
- RED: 16 failed on HEAD's src; GREEN. Mutants debt5 33/33, requoted 2/2; covering specs as at HEAD. Look-ahead 0.
- Moves: 0 medians, verdicts, OE verdicts, labels, scores; short-term debt at 12 filers.
Result: BUG-412, 413, 414 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5160 passed, 2 skipped
Commit: (this commit) fix(parser): short-term debt told from the balance sheet; paper inside maturities counted once (BUG-412..414)
Since review 47: 4 units.

## Iteration 296: 2026-12-09: fix (BUG-431 interest expense tags, with R1)
Picked: the bug431 worker (BUG-374 follow-up); held for the user, applied at their decision.
Did: InterestExpenseNonoperating/Operating read after InterestExpense; a trace of interest with no debt activity doesn't prove debt (R1).
- RED: 9 failed (431), 20 failed (R1 on 431); GREEN. Mutants 100/100 killed; stale ones stale at HEAD.
- Moves: 0 medians, verdicts, OE verdicts; labels EME, INCY, KKR, SRE, TYL; 6 stars; ~95 composites; MF ranked 357 -> 356.
Result: BUG-431 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5194 passed, 2 skipped
Commit: (this commit) fix(scores): read nonoperating interest expense; a trace of interest alone doesn't prove debt (BUG-431)
Since review 47: 5 units (review 48 due).

## Iteration 297: 2026-12-09: fix (BUG-268 provenance, BUG-300 docs)
Picked: the prov268 worker.
Did: a combined short-term debt is tagged derived:debt_combined; a stated paper names the 10-K it came from; the D&A order documented.
- RED: 7 failed on HEAD's src; GREEN. Mutants b268 6/6; covering specs as at HEAD. 0 values move (501-filer parse).
- Moves: none; provenance only (coverage counts 6,926 short-term debt periods as DERIVED).
Result: BUG-268, BUG-300 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5202 passed, 2 skipped
Commit: (this commit) fix(parser): a combined short-term debt and a stated paper name where they came from (BUG-268); D&A order documented (BUG-300)
Since review 47: 6 units (review 48 running).

## Iteration 298: 2026-12-09: code review 48 (scope 44194ad..77b5a9b: BUG-440..443, 081, 439, 409/411, 412-414, 431, 268/300)
Picked: review 48 (6 units since review 47).
Did: an opus reviewer, `qa/evidence/review48.txt`: 0 Critical, 0 Important, 2 Minor (docs), notes; mutants 25/31 killed (2 real gaps, 3 equivalent, 1 mis-specified then killed).
- Filed BUG-445 (R1 docs), BUG-446 (derived:debt_combined docs), BUG-447 (two surviving mutants).
- Checked clean: oracle independence in range; R1 the same in fundamentals, history, both oracles; no conflicting interest tags in the cache; no look-ahead; the rules agree across annual/quarterly/vintage/as-of; marks don't leak.
Result: review 48 RECORDED.
Commit: (this commit) qa: code review 48 (BUG-445..447)
Since review 48: 0 units.

## Iteration 299: 2026-12-09: fix (BUG-445..447, code review 48's findings)
Picked: the rev48fix worker.
Did: R1 and derived:debt_combined documented, pinned by doc tests; two tests kill review 48's surviving mutants.
- RED: 2 doc tests failed on HEAD's docs; GREEN. Mutants b447 2/2.
- Moves: none (docs and tests only).
Result: BUG-445, 446, 447 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5206 passed, 2 skipped
Commit: (this commit) docs: R1 and the combined short-term debt tag documented; review 48's mutants held (BUG-445..447)
Since review 48: 0 units (docs/tests only).

## Iteration 300: 2026-12-09: fix (BUG-415 current debt lines; BUG-417, 418, 444 WONTFIX)
Picked: the debt6 worker (BUG-259's split items, Ford).
Did: NotesAndLoansPayable(Current), OtherLongTermDebtCurrent and ConvertibleNotesPayableCurrent read where the balance sheet shows them as current debt; 417/418/444 closed as documented known gaps.
- RED: 13 failed, 17 guards pass on HEAD's src; GREEN. Mutants bug415 20/20; covering specs as at HEAD. Look-ahead 0.
- Moves: 0 medians, verdicts, stars; label CNP above -> near (boundary); composites at 4, MF ranks shift (XYZ ranked). Applied at the user's decision after the measurement.
Result: BUG-415 VERIFIED; BUG-417, 418, 444 WONTFIX (user, option A).
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5236 passed, 2 skipped
Commit: (this commit) fix(parser): read current debt filed as notes and loans, other or convertible current debt (BUG-415); known gaps 417/418/444
Since review 48: 1 unit.

## Iteration 301: 2026-12-09: fix (BUG-113 forward-dated balances; BUG-132, BUG-287 WONTFIX)
Picked: the store3 worker.
Did: a balance filed before its date is not read, like a flow (BUG-370); BUG-132's split mix documented; BUG-287 kept as BUG-179's design.
- RED: 5 failed on HEAD's src; GREEN. Mutants bug113 7/7, debt5 as at HEAD. Look-ahead 0; as-of oracle 0 differences.
- Moves: none (financials_annual_known loses LLY FY2014's early row).
Result: BUG-113 VERIFIED; BUG-132, BUG-287 WONTFIX (orchestrator per user's standing OK).
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5240 passed, 2 skipped
Commit: (this commit) fix(parser): a balance filed before its date isn't read (BUG-113); split mix documented (BUG-132), BUG-287 kept
Since review 48: 2 units.

## Iteration 302: 2026-12-09: BUG-152 verified, BUG-153 WONTFIX (docs); BUG-184 raised to P2
Picked: the price4 worker.
Did: README notes for an un-re-collected spin-off jump (152) and Yahoo's missing old splits (153); BUG-184 found to halve HON's current valuations.
- Moves: none (README only).
Result: BUG-152 VERIFIED (re-collection); BUG-153 WONTFIX; BUG-184 P2, option (b') decided on the user's standing OK.
Gates: README only; doc tests 2 passed in 0.27s
Commit: (this commit) docs: old splits and un-re-collected spin-offs on the charts (BUG-152, BUG-153); BUG-184 raised to P2
Since review 48: 2 units (docs only here).

## Iteration 303: 2026-12-10: fix (BUG-430 Q4 on one vintage, Q4-only; BUG-438)
Picked: the bug430 worker (user's decision to build and measure the Q4-only variant).
Did: a fourth quarter pairs the year with the same vintage's nine months; year-to-date cost summed where proven; the sum check accepts any view of the year.
- RED: 20 failed on HEAD's src; GREEN. Mutants 34/34. Look-ahead 5 pre-existing cells.
- Moves: 0 medians/verdicts; 8 labels (CCI, DOC, EXC, GE, MMM, NWSA, SRE, TT); quality score 5 drop, 5 rise. Q4-only chosen on the user's standing OK (full: 94 drops).
Result: BUG-430, BUG-438 VERIFIED; filed BUG-448 (Q2/Q3 residual).
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5274 passed, 2 skipped
Commit: (this commit) fix(parser): a fourth quarter differences one vintage's year and nine months (BUG-430, BUG-438)
Since review 48: 3 units.

## Iteration 304: 2026-12-10: fix (BUG-184 P2, HON's reverse split from its 10-Qs)
Picked: the price4 worker (option (b'), my call on the user's standing OK).
Did: filing_splits table stores the 10-Qs' restated splits; split_history splits a combined Yahoo factor by them; 13F reads split_history; oracles first (362c0fe).
- RED: 12 failed on HEAD's src; GREEN. Mutants 54/54 (1 stale at HEAD too). Look-ahead 0. Oracles pass.
- Moves: HON only: median base 79.09 -> 119.70, OE verdict expensive -> cheap; 0 labels; 13F Dodge & Cox HON no longer a sale.
Result: BUG-184 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5298 passed, 2 skipped
Commit: (this commit) fix(valuation): a reverse split HON's 10-Qs restate splits Yahoo's combined factor (BUG-184)
Since review 48: 4 units.

## Iteration 305: 2026-12-10: fix (BUG-416, BUG-420 quarterly debt; BUG-419, 421-424 WONTFIX)
Picked: the qdebt7 worker (BUG-259/294's split quarterly items).
Did: short-term debt kept on balance-sheet dates; quarters read a year end shown as several lines; the rest documented as known gaps.
- RED: 6 + 18 failed on HEAD's src; GREEN. Mutants bug416 2/2, bug420 20/20, requoted 319/171 killed. Look-ahead 0.
- Moves: 0 medians, verdicts, labels, stars, composites, Magic Formula; EQT historical value within its label.
Result: BUG-416 VERIFIED, BUG-420 VERIFIED in part; BUG-419, 421, 422, 423, 424 WONTFIX (orchestrator per user's standing OK).
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5333 passed, 2 skipped
Commit: (this commit) fix(parser): quarterly debt on balance-sheet dates and summed year-end lines (BUG-416, BUG-420); known gaps 419-424
Since review 48: 5 units (review 49 due).

## Iteration 306: 2026-12-10: BUG-223 WONTFIX (docs); BUG-375 investigated, B1 decided
Picked: the dim8 worker.
Did: confirmed neither V's class EPS/counts nor AES/TXT/PCAR's segment debt is in companyfacts; README documents both.
- Moves: none (README only).
Result: BUG-223 WONTFIX (feature proposal B for the user); BUG-375 OPEN, B1 to build and measure.
Gates: README only; doc tests 2 passed
Commit: (this commit) docs: figures filed only by class or segment aren't read (BUG-223, BUG-375)
Since review 48: 5 units (review 49 due).

## Iteration 307: 2026-12-10: code review 49 (scope 11c2604..8ad136e)
Picked: review 49 (5 units since review 48).
Did: an opus reviewer, `qa/evidence/review49.txt`: 0 Critical, 0 Important, 2 Minor (BUG-415's CRM example, placed-line tags), notes; mutants 59/62 killed (1 test gap, 2 equivalent).
- Filed BUG-449 (CRM docs), BUG-450 (placed-line provenance), BUG-451 (test gap, docstrings, latent window).
- Checked clean: filing_splits on old DBs and partial/fill runs; oracle independence; rules across paths; no look-ahead; docs otherwise accurate.
Result: review 49 RECORDED.
Commit: (this commit) qa: code review 49 (BUG-449..451)
Since review 49: 0 units.

## Iteration 308: 2026-12-17: fix (BUG-449..451, code review 49's findings)
Picked: the rev49fix worker's set (built 2026-12-10; heavy checks run by the orchestrator).
Did: CRM FY2014 documented both ways; placed current debt lines report the filing's concept; a test kills review 49's surviving mutant; docstrings; amendment repeats skipped in BUG-184's split window.
- RED: 13 failed on HEAD's src; GREEN. Mutants rev49fix 13/13, review 49 subset 39/39, b268 requoted 1/1.
- Parse compare over 504 filers: 0 value differences (short_term_debt tags only); split census identical; look-ahead 0 cells.
- Moves: none (provenance and docs only).
Result: BUG-449, 450, 451 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5354 passed, 2 skipped
Commit: (this commit) fix(parser): placed current debt lines keep the filing's tag; split window skips amendment repeats (BUG-449..451)
Since review 49: 1 unit.

## Iteration 309: 2026-12-17: fix (BUG-375 B1, debt issued with no debt tagged is unknown)
Picked: the dim8 worker's B1 set (built 2026-12-10; measured by the orchestrator 2026-12-17).
Did: issuance proves debt in read_debt / no_debt; the valuation history follows read_debt for never-LTD filers; oracles first (ccffb2a).
- RED on HEAD's src; GREEN. Mutants b375b1 19/19, requoted 12/12.
- Moves (user's DB copies): 0 medians/verdicts/OE; label VRTX near -> above (USER approved 2026-12-17); EPV N/A F/KKR/PCAR; 13 composites; 1,362 history months.
Result: BUG-375 VERIFIED (TXT FY2022-25 residual documented).
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5378 passed, 2 skipped
Commit: (this commit) fix(scores): long-term debt issued with no debt tagged reads debt unknown (BUG-375)
Since review 49: 2 units.

## Iteration 310: 2026-12-17: fix (BUG-382, annual vs quarterly debt at the same year end)
Picked: the bug382 worker (opus, base 28db6ed; sets b382a, b382b, b382doc stacked).
Did: EXC's year-end quarters read the noncurrent line before the total; TRGP's repeated LongTermDebt total set aside where the figures make it up; README known gaps for the filings' own disagreements.
- RED 8 failed on HEAD's src; GREEN. Mutants b382a 3/3, b382b 8/8, bug159 requoted 1/1, bug290, debt5.
- Moves: 0 medians/verdicts/OE/labels; composites ATO 58 -> 56, LNT 46 -> 44; TRGP FY2021 ROIC; 15 history rows (EXC, TRGP). Look-ahead 0.
- Filed BUG-452 (zero lines outrank real debt), BUG-453 (one side empty, PYPL FY2025).
Result: BUG-382 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5395 passed, 2 skipped
Commit: (this commit) fix(parser): year-end quarters read the noncurrent debt line; repeated debt totals set aside (BUG-382)
Since review 49: 3 units.

## Iteration 311: 2026-12-17: fix (BUG-452 zero debt lines, BUG-453 one-sided year ends)
Picked: the bug452 worker (opus, base c95f3ab; sets b452a, b453a, b453doc stacked).
Did: a zero long-term debt line gives way to a real figure where the filing's debt isn't all current; CME/ADI current debt concepts read; the rest documented.
- RED 10 failed on HEAD's src; GREEN. Mutants b452a 18/18, b453a 7/7, requoted 4/4.
- Moves: 0 medians/verdicts/OE/labels/composites; TSCO historical value 44.70 -> 44.79 (below); 258 history rows (CF, TWLO...). Look-ahead 0.
- Filed BUG-454 (LUV 2010 comparatives off scale; from the bug448 worker).
Result: BUG-452, 453 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5424 passed, 2 skipped
Commit: (this commit) fix(parser): a zero debt line gives way to real debt; CME/ADI current debt read (BUG-452, BUG-453)
Since review 49: 4 units.

## Iteration 312: 2026-12-17: fix (BUG-448, Q2/Q3 rungs on one vintage)
Picked: the bug448 worker (opus, base 28db6ed; applies on f848ed1).
Did: a Q2/Q3 rung is re-read on the other rung's vintage only where the filings show it safe (R1 neighbour filed before the restatement, R2 the vintage states the quarter, R3 no new negative neighbour).
- RED 7 failed on HEAD's src; GREEN. Mutants bug448 20/20; bug430q4, bug430B, bug438, bug275.
- Moves: 0 medians/verdicts/OE/scores; label DVN near -> above (USER approved 2026-12-17); 4 composites; 56 out-of-line quarters cleared, 2 made.
Result: BUG-448 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5437 passed, 2 skipped
Commit: (this commit) fix(parser): second and third quarters difference rungs from one vintage where the filings allow (BUG-448)
Since review 49: 5 units (review 50 due).

## Iteration 313: 2026-12-17: code review 50 (scope 02fbdc5..aad2478)
Picked: review 50 (5 units since review 49).
Did: an opus reviewer, `qa/evidence/review50.txt`: 0 Critical, 1 Important (BUG-448 moves 41 Q3s off stated figures), 0 Minor, 5 notes; mutants 63/71 killed (4 test gaps, 4 equivalent).
- Filed BUG-455 (P2, I1), BUG-456 (test gaps), BUG-457 (latent zero-beside-total edge).
- Checked clean: look-ahead (0 debt cells; only the 5 known JCI/ICE revenue cells); debt pipeline chain; BUG-375 paths and oracle independence; BUG-449..453, 382 against docs.
Result: review 50 RECORDED.
Commit: (this commit) qa: code review 50 (BUG-455..457)
Since review 50: 0 units.

## Iteration 314: 2026-12-17: fix (BUG-454, filings that lost their dollar scale)
Picked: the bug454 worker (opus, rebased onto aad2478).
Did: a filing whose shared dollar figures are mostly another filing's over 10^3/10^6 has its USD facts set aside (LUV's two 2011 10-Qs, ATO's first XBRL 10-Q, KMB's 2010 10-Q).
- RED 16 failed on HEAD's src; GREEN. Mutants b454 16/16, requoted 3/3, bug448.
- Moves: 0 medians/verdicts/OE/labels/scores; 179 history months at LUV and ATO. Look-ahead 0 new.
Result: BUG-454 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5455 passed, 2 skipped
Commit: (this commit) fix(parser): a filing that lost its dollar scale is set aside (BUG-454)
Since review 50: 1 unit.

## Iteration 315: 2026-12-17: fix (BUG-455..457, code review 50's findings)
Picked: the rev50fix worker (opus, base 7d04918; sets b455, b456, b457 stacked on c2e53e2).
Did: a rung beside a quarter that matches a stated figure is replaced only onto a stated figure; four tests kill review 50's survivors; the zero-beside-total shape censused (no real case) and pinned.
- RED 3 failed on HEAD's src; GREEN. Mutants b455 6/6, b456 4/4, b457 2/2, requoted bug448/review50, bug430q4, b454.
- Moves: 0 medians/verdicts/OE/labels/scores/composites; 41 quarters back on stated figures; 267 history rows. Look-ahead: only the 5 known cells.
Result: BUG-455, 456, 457 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest 5466 passed, 2 skipped
Commit: (this commit) fix(parser): a quarter its filings state keeps that figure; review 50's mutants held (BUG-455..457)
Since review 50: 2 units.

## Iteration 316: 2026-12-22: fix (BUG-458, BUG-459, DDM's trailing dividend)
Picked: found checking the live re-collection of 2026-12-22 (502 of 502, 0 errors); the user asked for both fixes.
Did: a latest payment over 3x the level before it is a one-off when it came sooner than 2/3 of the usual interval (COST's $30); the trailing year holds a year of a steady schedule when an ex-date drifts across its start (PKG 3 payments, LUV 5).
- RED: 6 tests failed on HEAD's src, then 3 more from real cases (a successor at another size; the nearest date a year before); GREEN.
- Moves over the 502 (DB copy): DDM at 10 companies; medians COST 426.79 -> 303.50, PKG 99.53 -> 122.51, LUV 15.27 -> 13.81, SKYD 1.38 -> 1.84; 0 other models, scores, indicators, ranges or warnings.
- Weekly over two years: trailing-dividend jumps over 15% 1,311 -> 177. Oracle's own version: 0 disagreements in 41,195 company-days; level 1 0 beyond, level 2 only RTX Lynch (hist_cagr 2.85% against -2.31%; there before this fix, not investigated).
- Mutants: not run.
Result: BUG-458, BUG-459 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest passed (4 shards, all exit 0)
Commit: (this commit) fix(valuation): DDM leaves out an early special and holds a full year of payments (BUG-458, BUG-459)
Since review 50: 3 units.

## Iteration 317: 2026-12-22: fix (BUG-460, the oracle's spin-off factor)
Picked: the user asked which side of RTX's Lynch mismatch was right: the code.
Did: the valuation oracle no longer applies a spin-off's or merger's price factor (not a simple ratio) to share counts and EPS.
- RED 1 failed on HEAD's oracle; GREEN. Oracle over the 502: level 1 0 beyond, level 2 0 beyond (1 before). No src change, no valuation moves.
Result: BUG-460 VERIFIED.
Gates: ruff All checks passed; mypy Success: no issues found in 85 source files; pytest passed (4 shards, all exit 0)
Commit: (this commit) fix(qa): the oracle leaves EPS off a spin-off's price factor (BUG-460)
Since review 50: 4 units.
