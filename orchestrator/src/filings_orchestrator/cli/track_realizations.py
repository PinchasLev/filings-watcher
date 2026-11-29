"""CLI: track whether flagged risks materialize in subsequent 8-K/6-K filings (Phase 2b).

The Risk Radar's first "track update." A resumable reconciler: finds flagged specific risks
that need a realization (re)check — no verdict yet, or a not-realized verdict whose company
has filed a new material 8-K since — and for each, asks Claude whether any subsequent 8-K
DIRECTLY realizes that risk (a strict, evidenced, segment-to-risk line). The verdict is
stored with a checked_through watermark, so the risk keeps being tracked as filings land
rather than being judged once and frozen.

Depends on the specificity stage (only specific risks are tracked) and on ingested 8-K/6-K
events. LLM-bearing, so it is cost-capped like the judge (ADR 0029). Bounded per run via
--limit; a backlog drains across runs. Output is JSON-line events to stdout.
"""

from __future__ import annotations

import os
import sys
from collections import Counter
from datetime import UTC, datetime
from functools import partial
from typing import Any, NamedTuple

from opentelemetry import trace
from sqlalchemy import Engine

from filings_orchestrator.alerting import ALERT, emit_alert
from filings_orchestrator.change_detection import (
    DEFAULT_JUDGE_MODEL,
    DEFAULT_REALIZATION_MODEL,
    DEFAULT_VERIFIER_MODEL,
    EVENT_EXHIBIT_CHARS,
    EVENT_SOURCE_CHARS,
    MAX_EVENT_PAGES,
    MAX_EVENTS,
    RealizationEvent,
    build_realization_judge,
    build_realization_verifier,
    judge_realization,
    judge_version,
    realization_evidence_is_grounded,
    realization_is_grounded,
    realization_version,
    verifier_tag,
    verify_realization,
)
from filings_orchestrator.classify.exhibits import render_exhibits
from filings_orchestrator.classify.retry import with_retries
from filings_orchestrator.config import MissingConfigError, get_config_int, load_config
from filings_orchestrator.cost import db_llm_call_sink, set_cost_sink
from filings_orchestrator.log_events import emit
from filings_orchestrator.otel_setup import setup_otel
from filings_orchestrator.persistence import open_engine
from filings_orchestrator.persistence.repository import (
    RiskToTrack,
    SubsequentEvent,
    advance_realization_watermark,
    daily_cost_usd,
    insert_risk_realization,
    load_filing_document,
    load_subsequent_material_events,
    select_risks_needing_realization,
)

# Risks checked per run — one LLM call per page of events; a backlog drains across runs.
_DEFAULT_MAX_PER_RUN = 100
# How much the judge is shown lives with the judge (change_detection/realization.py), where it
# feeds the version: a change to any of these re-judges rather than mixing into old verdicts.
_MAX_EVENTS = MAX_EVENTS
_MAX_EVENT_PAGES = MAX_EVENT_PAGES
_MAX_EVENT_SOURCE_CHARS = EVENT_SOURCE_CHARS
_MAX_EVENT_EXHIBIT_CHARS = EVENT_EXHIBIT_CHARS


def _event_source_text(engine: Engine, accession_number: str, item: str) -> str:
    """The disclosure text the judge quotes from for one candidate 8-K: the anchored Item body
    (bounded), falling back to all Item bodies then the document text when the anchor is absent,
    followed by the filing's EX-99 exhibits within their own budget. The exhibits are rendered by
    the classifier's `render_exhibits`, so the judge reads them in the same order and labelling the
    classifier does, and a quote taken from a press release is checked against it like any other.
    Empty when the body was not stored, in which case the judge falls back to the summary."""
    doc = load_filing_document(engine, accession_number)
    if doc is None:
        return ""
    anchored = [s.text for s in doc.items if item and s.number == item and s.text.strip()]
    parts = anchored or [s.text for s in doc.items if s.text.strip()] or [doc.text]
    body = "\n\n".join(p.strip() for p in parts if p.strip())[:_MAX_EVENT_SOURCE_CHARS]
    if not doc.exhibits:
        return body
    return body + "\n\n" + render_exhibits(doc, budget=_MAX_EVENT_EXHIBIT_CHARS).block


class _CheckFailed(Exception):
    """A judge or verifier call kept failing; the risk is left for the next run."""


class _PageOutcome(NamedTuple):
    """What one page of events produced: the judge's verdict, the event it claimed (if any),
    and that event again only if every check passed. `rejected_by`/`rejected_detail` say which
    check refused a claim."""

    verdict: Any
    claimed: SubsequentEvent | None
    realizing: SubsequentEvent | None
    rejected_by: str | None
    rejected_detail: str


def _judge_page(
    model: object,
    verifier: object | None,
    *,
    risk: RiskToTrack,
    events: list[SubsequentEvent],
    candidates: list[RealizationEvent],
    model_name: str,
    verifier_model_name: str,
    cache_shared_prefix: bool,
) -> _PageOutcome:
    """Judge one page of a risk's events and vet any claim: the quote gate, the evidence gate,
    then the verifier. Raises _CheckFailed when a call keeps failing."""
    try:
        verdict = with_retries(
            partial(
                judge_realization,
                model,
                risk_text=risk.risk_text,
                risk=risk.explanation,
                events=candidates,
                model_name=model_name,
                accession_number=risk.accession_number,
                cache_shared_prefix=cache_shared_prefix,
            ),
            log_context={"accession": risk.accession_number, "change_seq": risk.change_seq},
        )
    except Exception as exc:
        emit(
            "realization_failed",
            accession_number=risk.accession_number,
            change_seq=risk.change_seq,
            error_class=type(exc).__name__,
            message=str(exc),
        )
        raise _CheckFailed from exc

    # Realized only when the model's event_index maps to a real candidate (strict).
    idx = verdict.event_index
    realizing = (
        events[idx - 1] if (verdict.is_realized and idx and 1 <= idx <= len(events)) else None
    )
    # The claim exactly as the judge made it, kept whether or not a gate goes on to refuse it. A
    # refused claim is stored with is_realized=0 and never reaches the page, but it is the only
    # record of what the gate turned down — without it a rejection is indistinguishable in the
    # data from the judge simply finding nothing.
    claimed = realizing
    # Bounded-operator gate: a realized verdict must cite a quote that appears verbatim in the
    # realizing 8-K's disclosure. An ungrounded "quote" (fabricated or paraphrased) is downgraded
    # to not-realized, so an unverifiable materialization is never surfaced.
    if realizing is not None and not realization_is_grounded(verdict, candidates):
        emit(
            "realization_quote_ungrounded",
            accession_number=risk.accession_number,
            change_seq=risk.change_seq,
            realizing_accession=realizing.accession_number,
        )
        # No detail to record: the gate's whole objection is that the stored quote is not a span
        # of the realizing filing, and the quote and that filing are both kept.
        return _PageOutcome(verdict, claimed, None, "quote", "")
    # Second gate, on the sentence the page actually renders. A verified quote proves the
    # citation is real; it does not stop the surrounding sentence from asserting a title, figure,
    # or attribution the filing never made. Evidence that cannot be traced back to the quote, the
    # risk factor, or the disclosure is not shown.
    if realizing is not None:
        grounded, unsupported = realization_evidence_is_grounded(
            verdict, candidates, risk_text=risk.risk_text
        )
        if not grounded:
            emit(
                "realization_evidence_ungrounded",
                accession_number=risk.accession_number,
                change_seq=risk.change_seq,
                realizing_accession=realizing.accession_number,
                unsupported=", ".join(unsupported),
            )
            return _PageOutcome(verdict, claimed, None, "evidence", ", ".join(unsupported))
    # Third check, on the judgment rather than the citation: the gates above prove the quote and
    # the sentence are real, not that the event is this risk landing. The verifier sees the one
    # claim on its own and confirms it only if the filing states the harm. A failed call leaves
    # the risk for the next run, never stored unchecked.
    if realizing is not None and verifier is not None:
        assert verdict.event_index is not None  # realizing is set only for a valid index
        try:
            check = with_retries(
                partial(
                    verify_realization,
                    verifier,
                    risk_text=risk.risk_text_long or risk.risk_text,
                    company=risk.company,
                    event=candidates[verdict.event_index - 1],
                    quote=verdict.quote,
                    evidence=verdict.evidence,
                    model_name=verifier_model_name,
                    accession_number=risk.accession_number,
                ),
                log_context={"accession": risk.accession_number, "change_seq": risk.change_seq},
            )
        except Exception as exc:
            emit(
                "realization_verify_failed",
                accession_number=risk.accession_number,
                change_seq=risk.change_seq,
                error_class=type(exc).__name__,
                message=str(exc),
            )
            raise _CheckFailed from exc
        if not check.confirmed:
            emit(
                "realization_verifier_rejected",
                accession_number=risk.accession_number,
                change_seq=risk.change_seq,
                realizing_accession=realizing.accession_number,
            )
            return _PageOutcome(verdict, claimed, None, "verifier", check.reasoning)
    return _PageOutcome(verdict, claimed, realizing, None, "")


def realization_pass(
    engine: Engine,
    model: object,
    *,
    model_name: str,
    judge_ver: str,
    realization_ver: str,
    limit: int,
    recheck_not_realized: bool = False,
    verifier: object | None = None,
    verifier_model_name: str = DEFAULT_VERIFIER_MODEL,
) -> dict[str, int]:
    """Judge up to `limit` risks needing a realization (re)check. A risk whose call keeps
    failing is left for the next run (no row stored).

    Every material event after the 10-K is read, in pages of MAX_EVENTS, oldest first: the
    judge stops at the first page with a claim that passes every check. A claim refused on one
    page does not stop the next; when no page realizes the risk, the first refused claim is the
    one recorded. A recheck reads only the events after the watermark the stored verdict was
    already judged against (all of them under `recheck_not_realized`), and when nothing new
    realizes the risk it only moves the watermark, keeping the claim already recorded.

    With a `verifier`, every claim that clears the quote and evidence gates is checked once more,
    on its own, before it may read as realized (see `change_detection.verification`)."""
    realized = not_realized = failed = 0
    rejected = Counter[str]()
    pages_judged = 0
    risks = select_risks_needing_realization(
        engine,
        judge_version=judge_ver,
        realization_version=realization_ver,
        limit=limit,
        recheck_not_realized=recheck_not_realized,
    )
    # Selection orders by accession, so a 10-K's risks are judged back-to-back and the events
    # block one of them writes to the cache is the block the next one reads. A 10-K that
    # contributes a single risk has no second reader, and paying the write premium for an entry
    # nothing reads costs more than sending the block plainly.
    risks_per_filing = Counter(r.accession_number for r in risks)
    ceiling = _MAX_EVENTS * _MAX_EVENT_PAGES
    for risk in risks:
        incremental = risk.checked_through is not None and not recheck_not_realized
        after = risk.checked_through if incremental and risk.checked_through else risk.filed_at
        events = load_subsequent_material_events(
            engine, cik=risk.cik, after=after, limit=ceiling + 1
        )
        if not events:
            continue  # raced away — the gap required subsequent events
        if len(events) > ceiling:
            events = events[:ceiling]
            emit(
                "realization_events_truncated",
                accession_number=risk.accession_number,
                change_seq=risk.change_seq,
                pages=_MAX_EVENT_PAGES,
                checked_through=events[-1].filing_date,
            )

        examined: list[SubsequentEvent] = []
        decided: _PageOutcome | None = None  # the page whose claim passed every check
        first_refused: _PageOutcome | None = None
        last: _PageOutcome | None = None
        try:
            for start in range(0, len(events), _MAX_EVENTS):
                page = events[start : start + _MAX_EVENTS]
                candidates = [
                    RealizationEvent(
                        e.filing_date,
                        e.event_type,
                        e.item,
                        e.summary,
                        _event_source_text(engine, e.accession_number, e.item),
                    )
                    for e in page
                ]
                last = _judge_page(
                    model,
                    verifier,
                    risk=risk,
                    events=page,
                    candidates=candidates,
                    model_name=model_name,
                    verifier_model_name=verifier_model_name,
                    cache_shared_prefix=risks_per_filing[risk.accession_number] > 1,
                )
                pages_judged += 1
                examined.extend(page)
                if last.rejected_by:
                    rejected[last.rejected_by] += 1
                    first_refused = first_refused or last
                if last.realizing is not None:
                    decided = last
                    break
        except _CheckFailed:
            failed += 1
            continue
        assert last is not None  # events is non-empty, so at least one page was judged

        checked_through = max(e.filing_date for e in examined)
        judged_at = datetime.now(UTC).isoformat()
        record = decided or first_refused
        if record is None and incremental:
            # Nothing new realizes it and nothing was claimed: keep the stored claim, if any,
            # and move the watermark so these events are not read again.
            advance_realization_watermark(
                engine,
                risk=risk,
                judge_version=judge_ver,
                realization_version=realization_ver,
                checked_through=checked_through,
                judged_at=judged_at,
            )
            not_realized += 1
            continue
        record = record or last
        claimed = record.claimed
        insert_risk_realization(
            engine,
            risk=risk,
            judge_version=judge_ver,
            realization_version=realization_ver,
            is_realized=record.realizing is not None,
            realizing_accession=claimed.accession_number if claimed else None,
            realizing_event_type=claimed.event_type if claimed else None,
            realizing_item=(claimed.item or None) if claimed else None,
            evidence=record.verdict.evidence if claimed else "",
            quote=record.verdict.quote if claimed else "",
            confidence=record.verdict.confidence,
            checked_through=checked_through,
            judged_at=judged_at,
            rejected_by=record.rejected_by,
            rejected_detail=record.rejected_detail,
        )
        if record.realizing is not None:
            realized += 1
        else:
            not_realized += 1
    return {
        "realized": realized,
        "not_realized": not_realized,
        "failed": failed,
        "candidates": len(risks),
        # Judge calls this run; above `candidates` when risks were read across several pages.
        "pages_judged": pages_judged,
        # Verdicts the model returned as realized and a gate downgraded. Folded into
        # not_realized they are indistinguishable from a genuine miss, which is how an
        # over-strict gate stayed hidden; counted here, a gate that starts eating true
        # positives shows up in the run summary.
        "quote_rejected": rejected["quote"],
        "evidence_rejected": rejected["evidence"],
        # Claims that cleared both gates and the verifier then declined: the precision check's
        # own counter, so a verifier that starts refusing everything shows up in the summary.
        "verifier_rejected": rejected["verifier"],
    }


def main() -> None:
    setup_otel()
    import argparse

    parser = argparse.ArgumentParser(
        prog="track-realizations",
        description="Track whether flagged risks materialize in subsequent 8-K/6-K filings.",
    )
    parser.add_argument("--model", help=f"Realization model (default {DEFAULT_REALIZATION_MODEL}).")
    parser.add_argument(
        "--judge-model",
        help=f"Judge model whose material risks to track (default {DEFAULT_JUDGE_MODEL}).",
    )
    parser.add_argument(
        "--limit", type=int, help=f"Max risks to check (default {_DEFAULT_MAX_PER_RUN})."
    )
    parser.add_argument(
        "--recheck-not-realized",
        action="store_true",
        help=(
            "Re-judge every not-realized verdict against the events it has already seen, "
            "instead of only those whose company has filed since. Run once by hand after a "
            "change to the grounding gates; not for the timer."
        ),
    )
    args = parser.parse_args()

    try:
        config = load_config()
    except MissingConfigError as e:
        emit("tick_failed", source="realization", error_class="MissingConfigError", message=str(e))
        sys.exit(2)

    os.environ["ANTHROPIC_API_KEY"] = config.anthropic_api_key
    os.environ["LANGSMITH_API_KEY"] = config.langsmith_api_key
    os.environ["LANGSMITH_PROJECT"] = config.langsmith_project
    os.environ["LANGSMITH_TRACING"] = "true" if config.langsmith_tracing else "false"

    model_name = args.model or DEFAULT_REALIZATION_MODEL
    judge_model = args.judge_model or DEFAULT_JUDGE_MODEL
    limit = args.limit or get_config_int("MAX_REALIZATION_RISKS_PER_RUN", _DEFAULT_MAX_PER_RUN)
    engine = open_engine(config.filings_db_path)
    set_cost_sink(db_llm_call_sink(engine))

    tracer = trace.get_tracer("filings_orchestrator")
    with tracer.start_as_current_span("tick") as span:
        started = datetime.now(UTC)
        emit(
            "tick_started",
            source="realization",
            started_at=started.isoformat(),
            model=model_name,
            limit=limit,
        )

        today_utc = datetime.now(UTC).date().isoformat()
        spend_today = daily_cost_usd(engine, today_utc)
        if spend_today >= config.anthropic_daily_cost_cap_usd:
            emit(
                "tick_failed",
                source="realization",
                error_class="cost_cap_exceeded",
                daily_spend_usd=round(spend_today, 6),
                cap_usd=config.anthropic_daily_cost_cap_usd,
            )
            emit_alert(
                engine,
                ALERT,
                "Daily cost cap reached — risk realization tracking paused",
                body=(
                    f"Today's Anthropic spend (${spend_today:.2f}) reached the daily cap "
                    f"(${config.anthropic_daily_cost_cap_usd:.2f}). Risk realization tracking is "
                    f"paused until the cap resets at 00:00 UTC."
                ),
                dedup_key=f"cost_cap:{today_utc}",
            )
            sys.exit(1)

        counts = realization_pass(
            engine,
            build_realization_judge(model_name),
            model_name=model_name,
            judge_ver=judge_version(judge_model),
            realization_ver=realization_version(model_name, verifier=verifier_tag()),
            limit=limit,
            recheck_not_realized=args.recheck_not_realized,
            verifier=build_realization_verifier(),
            verifier_model_name=DEFAULT_VERIFIER_MODEL,
        )

        duration_ms = int((datetime.now(UTC) - started).total_seconds() * 1000)
        span.set_attribute("source", "realization")
        span.set_attribute("realized", counts["realized"])
        emit(
            "tick_completed",
            source="realization",
            duration_ms=duration_ms,
            model=model_name,
            **counts,
        )


if __name__ == "__main__":
    main()
