"""Compare risk-factor segmentation before and after a change, on real 10-Ks.

Runs a BASELINE copy of `sectioning.py` (e.g. `git show main:<path> > /tmp/base.py`) and the
current module over the same filings, prints per-filing block counts and largest-block sizes,
and logs every italic-heading candidate with the structural check's decision, so the cuts can be
read and labelled by hand. HTML is fetched from EDGAR once and cached.

    uv run --project orchestrator python orchestrator/eval/segmentation_check.py \\
        --sample orchestrator/eval/segmentation_samples.json --set fresh_2 \\
        --baseline /tmp/base.py --cache /tmp/seg_html --out /tmp/seg_results.json

Needs EDGAR_USER_AGENT. No database, no LLM.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
from typing import Any

import filings_orchestrator.change_detection.sectioning as current
from filings_orchestrator.edgar import EdgarClient
from filings_orchestrator.edgar.document import fetch_markup_text
from filings_orchestrator.edgar.filing_resolver import resolve_filing


def _fetch(filings: list[dict[str, str]], cache: Path) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    missing = [f for f in filings if not (cache / f"{f['accession_number']}.html").exists()]
    if not missing:
        return
    with EdgarClient(user_agent=os.environ["EDGAR_USER_AGENT"], rate_limit_per_second=2) as c:
        for f in missing:
            filing = resolve_filing(
                cik=f["cik"],
                accession_number=f["accession_number"],
                company_name=f["company_name"],
                form=f["form"],
                filed_at=f["filed_at"],
                client=c,
            )
            html = fetch_markup_text(c, filing.primary_document_url) or ""
            (cache / f"{f['accession_number']}.html").write_text(html)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", required=True)
    ap.add_argument("--set", required=True, help="which sample set in the file")
    ap.add_argument("--baseline", required=True, help="path to the baseline sectioning.py")
    ap.add_argument("--cache", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    filings = json.load(open(args.sample))[args.set]
    cache = Path(args.cache)
    _fetch(filings, cache)

    spec = importlib.util.spec_from_file_location("baseline_sectioning", args.baseline)
    assert spec is not None and spec.loader is not None
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)

    log: list[dict[str, Any]] = []
    real_keep = current._keep_italic_cut

    def logged_keep(previous: str, heading: str, piece: str, after_bold: bool) -> bool:
        kept = real_keep(previous, heading, piece, after_bold=after_bold)
        log.append(
            {
                "kept": kept,
                "heading": heading,
                "left_tail": previous[-240:],
                "right_head": piece[:320],
                "right_chars": len(piece),
            }
        )
        return kept

    current._keep_italic_cut = logged_keep
    results = []
    for f in filings:
        html = (cache / f"{f['accession_number']}.html").read_text()
        log.clear()
        before = baseline.segment_risk_factors(html)
        after = current.segment_risk_factors(html)
        rec = {
            "company": f["company_name"],
            "accession_number": f["accession_number"],
            "stratum": f["stratum"],
            "blocks_before": len(before),
            "blocks_after": len(after),
            "max_chars_before": max((len(b.text) for b in before), default=0),
            "max_chars_after": max((len(b.text) for b in after), default=0),
            "unchanged": [b.block_hash for b in before] == [b.block_hash for b in after],
            "candidates": list(log),
        }
        results.append(rec)
        kept = sum(c["kept"] for c in log)
        print(
            f"{rec['company'][:32]:32s} {rec['stratum']:6s} "
            f"blocks {rec['blocks_before']:3d} -> {rec['blocks_after']:3d}  "
            f"max {rec['max_chars_before']:6d} -> {rec['max_chars_after']:6d}  "
            f"candidates {len(log):3d} kept {kept:3d}{'' if rec['unchanged'] else '  CHANGED'}"
        )
    json.dump(results, open(args.out, "w"), indent=1)


if __name__ == "__main__":
    main()
