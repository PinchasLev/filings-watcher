# Realization judge eval

Offline scoreboard for the risk-**materialization** judge (`change_detection/realization.py`). A
flagged risk "materializes" when the adverse **consequence** it warned of is disclosed in a
subsequent 8-K/6-K — a breach, a key executive actually departing, a downgrade/default, an
announced impairment, a lawsuit — **not** when the company merely does more of the risky thing
(issues debt, amends a facility, reshuffles a role). This harness measures how well the shipped
judge holds that line.

## Files

- `realization_gold.jsonl` — 50 real risk→events pairs pulled from production (6 companies we
  studied by hand + a 12-company breadth sample), each hand-labeled `gold_realized` + `gold_events`
  (which event index would count as the realization) against the consequence bar. Risk text and
  event summaries are inline, so the file is self-contained.
- `run_realization_eval.py` — imports the **live** `_SYSTEM_PROMPT` / `_build_user_prompt` (so the
  eval can never drift from what ships), runs the judge over the gold set, and prints
  precision/recall/F1, every disagreement, and the raw verdicts (edit a label and re-score for free
  without re-calling the model).
- `build_gold.py` — one-time script recording how the labels were authored and why (its rationale
  strings are the audit trail; it reads a `/tmp/pairs.json` dump that is no longer needed — the
  labeled data now lives in the jsonl).

## Result driving this change

`claude-sonnet-4-6` + the consequence prompt (`realization-49edc181`): **precision 1.0, recall
1.0** across all 50. Haiku on the identical prompt scores 0.50 / 1.0 — it speculates that an
earnings release "would reveal" a risk and reads an exec's move to a non-executive role as a
departure — so the judge runs on Sonnet. The prior bar (a risk realized by any concrete activity in
its domain) mis-tagged salient events wholesale (one merger "realizing" many risks; a CEO
appointment "realizing" a labor risk); the consequence bar removes that class.

## Re-run

```sh
uv run --project orchestrator python orchestrator/eval/run_realization_eval.py
```

Needs `ANTHROPIC_API_KEY`. Drift check: the printed `prompt_sha` must equal the hash inside
`realization_version()` — if you change the production prompt, re-run and re-check the number.

## Risk-factor segmentation check

`segmentation_check.py` compares a baseline copy of `change_detection/sectioning.py` with the
current one over real 10-Ks (fetched from EDGAR once and cached) and logs every italic-heading
candidate with the structural check's decision, so each cut can be read and labelled.
`segmentation_samples.json` holds the three samples used for the italic-heading change, drawn
from the latest 10-K per company in production: `prototype` (the 50 the rule was first fitted
on), `fresh_2` and `fresh_3` (new seeds, no overlap). `merged` = the filing had a block over
5,000 chars headed by a group label; `normal` = the rest.

```sh
git show main:orchestrator/src/filings_orchestrator/change_detection/sectioning.py > /tmp/base.py
EDGAR_USER_AGENT=... uv run --project orchestrator python orchestrator/eval/segmentation_check.py \
    --sample orchestrator/eval/segmentation_samples.json --set fresh_3 \
    --baseline /tmp/base.py --cache /tmp/seg_html --out /tmp/seg_results.json
```

### Result driving the italic-heading change

Labels by hand: a kept cut is right (a new factor starts), wrong (it cuts inside one factor),
or harmless (an intro paragraph or the summary list split off); a rejected cut is a miss if a
new factor started there.

- `prototype` (40 labelled cuts): 17 of 18 right cuts kept, 0 of 15 wrong ones.
- `fresh_2` (203 candidates; the check was then adjusted for bold sub-labels just before the
  heading, zero-width spaces, and a heading's period falling just outside the italics): after,
  2 wrong cuts kept, 1 miss (a heading split by a page break).
- `fresh_3` (404 candidates, checked BEFORE any further change, so out of sample): 292 kept, of
  which 270 right, 15 harmless, **7 wrong (2.4%)** — italic sub-headings inside one factor
  (IDT's list of providers, Legacy Education's accreditation types) — and **16 misses
  (recall ~94%)**. The misses were page footers ("Truist Financial Corporation 23"), lowercase
  brand names ("net2phone") and a non-italic apostrophe inside an italic heading; fixing those
  recovered 15, left one (a page-break-split heading), and changed no decision in `fresh_2`.

Largest blocks before -> after, for example: M&T 72k -> 8k chars (3 -> 34 blocks), UDR 63k ->
4k (5 -> 62), IDT 52k -> 9k (8 -> 83), Cintas 36k -> 19k, Truist 38k -> 9k. Filings that bold
their factor headings are untouched: in the `normal` strata 4 of 60 changed at all, each by an
intro paragraph or a real fix (Lowe's 4 -> 16 blocks).

Not fixed here: a span that starts in Item 1 (Targa) is a locate problem, and a heading broken
by a page break is still missed.
