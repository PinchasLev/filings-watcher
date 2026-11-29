"""CLI: re-segment stored 10-Ks after a change to the Risk Factors sectioning.

Raw filing HTML is not stored, so a sectioning change only reaches filings segmented
after it. This re-fetches stored filings from EDGAR, re-segments them with the current
code, and for each filing whose blocks come out different replaces them and drops what
was derived from the old ones (see `resegment_periodic_filing`). The embed, diff, judge,
synthesize, specificity and realization timers then rebuild those filings.

Two steps, so the destructive one is short and reviewable:

    resegment-periodic --scan affected.json        # read-only: find what changed
    resegment-periodic --apply affected.json       # re-fetch those, replace, invalidate

The scan writes no rows; it lists each affected filing with the derived row counts that
would be dropped. Apply re-fetches only the listed filings and re-checks each against
what is stored, so a filing already re-segmented is skipped and a second run is a no-op.
Stop the change-detection timers (scan-periodic, embed-blocks, diff-filings,
judge-changes, synthesize-changes, classify-specificity, track-realizations) while
applying, so no stage reads a filing's old blocks mid-replacement.

Deterministic, no LLM. A one-off operator tool, never timered. JSON-line events.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from typing import Any

from filings_orchestrator.change_detection import segment_risk_factors
from filings_orchestrator.change_detection.sectioning import RiskFactorBlock
from filings_orchestrator.config import MissingConfigError, get_config_str, require_env
from filings_orchestrator.edgar import EdgarClient
from filings_orchestrator.edgar.document import fetch_markup_text
from filings_orchestrator.edgar.filing_resolver import resolve_filing
from filings_orchestrator.log_events import emit
from filings_orchestrator.otel_setup import setup_otel
from filings_orchestrator.persistence import open_engine
from filings_orchestrator.persistence.repository import (
    StoredPeriodicFiling,
    list_segmented_periodic_filings,
    load_block_hashes,
    resegment_periodic_filing,
)

_DEFAULT_RATE = 4.0  # two requests per filing; EDGAR allows 10/sec


def _segment(client: EdgarClient, f: StoredPeriodicFiling) -> list[RiskFactorBlock]:
    filing = resolve_filing(
        cik=f.cik,
        accession_number=f.accession_number,
        company_name=f.company_name,
        form=f.form,
        filed_at=f.filed_at,
        client=client,
    )
    markup = fetch_markup_text(client, filing.primary_document_url)
    return segment_risk_factors(markup) if markup else []


def _changed(engine: Any, f: StoredPeriodicFiling, blocks: list[RiskFactorBlock]) -> bool:
    if not blocks:
        # Never wipe a filing's blocks because a re-fetch came back empty (EDGAR hiccup,
        # a document now served differently): that is not a sectioning change.
        return False
    stored = load_block_hashes(engine, accession_number=f.accession_number)
    return stored != [b.block_hash for b in blocks]


def main() -> None:
    setup_otel()
    parser = argparse.ArgumentParser(
        prog="resegment-periodic",
        description="Re-segment stored 10-Ks after a sectioning change (scan, then apply).",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--scan", metavar="OUT", help="Find affected filings; write OUT (JSON).")
    mode.add_argument("--apply", metavar="IN", help="Re-segment the filings listed in IN.")
    parser.add_argument("--ciks", default="", help="Scan only these CIKs (comma-separated).")
    parser.add_argument("--rate", type=float, default=_DEFAULT_RATE, help="EDGAR requests/sec.")
    args = parser.parse_args()

    try:
        edgar_user_agent = require_env("EDGAR_USER_AGENT")
    except MissingConfigError as e:
        emit(
            "tick_failed",
            source="resegment_periodic",
            error_class="MissingConfigError",
            message=str(e),
        )
        sys.exit(2)
    engine = open_engine(
        get_config_str("FILINGS_DB_PATH", default="/var/lib/filings-watcher/filings.db")
    )

    if args.scan:
        ciks = [f"{int(c):010d}" for c in args.ciks.split(",") if c.strip()]
        targets = list_segmented_periodic_filings(engine, ciks=ciks or None)
    else:
        listed = json.load(open(args.apply))["affected"]
        wanted = {a["accession_number"] for a in listed}
        targets = [
            f for f in list_segmented_periodic_filings(engine) if f.accession_number in wanted
        ]

    started = datetime.now(UTC)
    source = "resegment_periodic_scan" if args.scan else "resegment_periodic_apply"
    emit("tick_started", source=source, started_at=started.isoformat(), filings=len(targets))
    stats = {"filings": 0, "affected": 0, "applied": 0, "unchanged": 0, "errors": 0}
    totals: dict[str, int] = {}
    affected: list[dict[str, Any]] = []

    with EdgarClient(user_agent=edgar_user_agent, rate_limit_per_second=args.rate) as client:
        for f in targets:
            stats["filings"] += 1
            try:
                blocks = _segment(client, f)
                if not _changed(engine, f, blocks):
                    stats["unchanged"] += 1
                    continue
                old_count = len(load_block_hashes(engine, accession_number=f.accession_number))
                counts = resegment_periodic_filing(
                    engine,
                    accession_number=f.accession_number,
                    blocks=None if args.scan else blocks,
                )
            except Exception as exc:
                stats["errors"] += 1
                emit(
                    "resegment_error",
                    accession_number=f.accession_number,
                    error_class=type(exc).__name__,
                    message=str(exc),
                )
                continue
            stats["affected"] += 1
            if args.apply:
                stats["applied"] += 1
            for table, n in counts.items():
                totals[table] = totals.get(table, 0) + n
            row = {
                "accession_number": f.accession_number,
                "cik": f.cik,
                "company_name": f.company_name,
                "filed_at": f.filed_at,
                "blocks_before": old_count,
                "blocks_after": len(blocks),
                "derived_rows": counts,
            }
            affected.append(row)
            emit("resegment_filing", applied=bool(args.apply), **row)

    if args.scan:
        with open(args.scan, "w") as fh:
            json.dump(
                {"scanned_at": started.isoformat(), "totals": totals, "affected": affected},
                fh,
                indent=1,
            )
    emit(
        "tick_completed",
        source=source,
        duration_ms=int((datetime.now(UTC) - started).total_seconds() * 1000),
        companies=len({a["cik"] for a in affected}),
        derived_rows=totals,
        **stats,
    )


if __name__ == "__main__":
    main()
