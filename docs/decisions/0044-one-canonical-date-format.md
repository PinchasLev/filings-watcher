# 0044. One canonical date format, enforced at write

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

SQLite has no date type: dates are text, and every date-window query compares them as text.
EDGAR's daily index files dates compact ("20261124"), and rows ingested from it kept that
shape, while 8-Ks, backfilled 10-Ks and everything else were ISO ("2026-11-24"). As text, an
ISO date sorts below a compact date of the same year, because a dash sorts below a digit.

So the realization tracker's "a material 8-K filed after this 10-K" test matched nothing for
any 10-K ingested from the daily index. On 2026-11-29 that was 477 of 1,359 stored 10-Ks,
everything since 2026-07-30, and none of their 260 flagged risks had ever been checked. Nothing
failed or alerted: the query was well-formed and simply returned no rows. The Form 4 tables
(~748k rows) and the three ingest cursors held compact dates too.

## Decision

Every calendar date the pipeline stores or compares is ISO `YYYY-MM-DD`, normalized where it
enters the system and enforced by the database. `filings_orchestrator.dates` is the one parser
(it accepts the compact, ISO and Atom shapes EDGAR uses); the daily-index parser and every
repository writer of a filing date go through it. Migration 029 rewrites the compact values
already stored and adds triggers that reject an insert or update of a non-ISO value on each
compared date column. Code never compares dates held in another shape.

## Alternatives considered

### Convert at comparison time

Wrap every comparison (`replace(filed_at, '-', '')`, or `date()`). Rejected: it relies on every
future query remembering to do it, which is exactly what failed. `date('20261124')` is also NULL
in SQLite, so the obvious wrapper silently drops rows.

### Store dates as integers or Julian days

Unambiguous ordering, but every existing query, the Go service and the operator console read
the text form. A larger migration for no gain over enforced ISO text, which already sorts
correctly.

### Normalize at the source only, without triggers

Fixes today's path but not the next one (a new ingest stream, a backfill script). The trigger
turns a wrong shape into a loud write failure instead of a silent wrong answer months later.

## Consequences

- Date-window queries are correct by construction; a new writer that passes a compact date
  fails its first insert.
- The fall-season 10-Ks enter realization tracking (about 260 risks, a few dollars of judging).
- A guarded column can no longer hold a partial or free-form date. Columns not yet guarded
  (Form 4 transaction, exercise and expiration dates) are ISO today; guard them before any
  query compares them.
- Test fixtures must use ISO dates.
