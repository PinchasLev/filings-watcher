"""Draw the labelling sample for the "standing risk the company admits came true" check.

The ADI case: last year's cyber factor said "subject to *attempted* security breaches"; this
year's dropped "attempted" after a disclosed breach. The factor was edited, not added, so the
realization tracker never looked at it. The proposed first step asks, of an edited factor,
whether this year's text says a harm that last year's described as possible has now actually
happened to the company. This draws the candidates to label before anything is built.

Pool: edited factors (change_type 'changed') the materiality judge called material and
"worse". True admissions are rare, so the sample is stratified on whether the judge's own
explanation says something happened ("occurred", "experienced", "confirmed", ...); the stratum
is recorded so recall can be reweighted. At most two changes per company. Companies are split
tune/holdout exactly as the realization A/B did (sha256(cik) % 10 < 4 -> holdout).

Each item carries what changed in the factor, as sentences: those this year's text added and
those it dropped. The judge's explanation is NOT shown on the sheet, so labels are blind to it.

Reads production through the read-only /ops/query console on the tailnet:

    python orchestrator/eval/admission_sample.py OUT_DIR [--per-stratum 30] [--seed 20261129]

Writes OUT_DIR/admission_items.json (everything) and OUT_DIR/admission_sheet.md (to label).
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import html
import json
import random
import re
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path
from typing import Any

CONSOLE = "http://filings-watcher-host:8080/ops/query?sql="
JUDGE = "claude-haiku-4-5-20251001+materiality-fbabdf5b"
HAPPENED = re.compile(
    r"occurred|experienced|\bactual\b|confirm|suffered|happened|materiali[sz]ed|took place", re.I
)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z“\"(])")
# A period after these is not a sentence end ("the U.S. Supreme Court", "Acme Inc. and").
_ABBREV = re.compile(
    r"(?:\bU\.S|\bU\.K|\bInc|\bCo|\bCorp|\bLtd|\bNo|\bvs|\be\.g|\bi\.e|\bMr|\bMs|\bDr|\bSt|\bJr)\.$"
)
# Pair a dropped sentence with an added one this similar or more: an edit, not a rewrite.
EDIT_SIMILARITY = 0.6
MAX_PER_COMPANY = 2
MAX_SENTENCES = 6
MAX_SENTENCE_CHARS = 420


def _query(sql: str) -> list[list[str]]:
    body = urllib.request.urlopen(CONSOLE + urllib.parse.quote(sql), timeout=60).read().decode()
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S)
    if not rows:
        err = re.findall(r'class="[^"]*err[^"]*"[^>]*>(.*?)<', body, re.S)
        raise RuntimeError(html.unescape(err[0]) if err else "no table in response")
    return [
        [
            html.unescape(re.sub(r"<[^>]+>", "", c))
            for c in re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)
        ]
        for r in rows[1:]
    ]


def _paged(sql: str, size: int = 400) -> list[list[str]]:
    out: list[list[str]] = []
    while True:
        chunk = _query(f"{sql} LIMIT {size} OFFSET {len(out)}")
        out.extend(chunk)
        if len(chunk) < size:
            return out


def is_holdout(cik: str) -> bool:
    return int(hashlib.sha256(cik.encode()).hexdigest(), 16) % 10 < 4


def pool() -> list[dict[str, Any]]:
    keys = (
        "accession_number",
        "cik",
        "company",
        "filed_at",
        "change_seq",
        "current_block_index",
        "prior_accession_number",
        "prior_block_index",
        "category",
        "explanation",
    )
    rows = _paged(
        "SELECT c.accession_number, pf.cik, COALESCE(pf.company_name, pf.cik), pf.filed_at,"
        " c.change_seq, c.current_block_index, c.prior_accession_number, c.prior_block_index,"
        " v.category, v.explanation FROM block_changes c"
        " JOIN block_change_verdicts v ON v.accession_number=c.accession_number"
        " AND v.section=c.section AND v.model_id=c.model_id AND v.change_seq=c.change_seq"
        " JOIN periodic_filings pf ON pf.accession_number=c.accession_number"
        " WHERE c.change_type='changed' AND v.is_material=1 AND v.direction='worse'"
        f" AND v.judge_version='{JUDGE}' ORDER BY c.accession_number, c.change_seq"
    )
    out = []
    for r in rows:
        d: dict[str, Any] = dict(zip(keys, r, strict=True))
        d["change_seq"] = int(d["change_seq"])
        d["stratum"] = "happened" if HAPPENED.search(d["explanation"]) else "other"
        d["split"] = "holdout" if is_holdout(d["cik"]) else "tune"
        out.append(d)
    return out


def draw(candidates: list[dict[str, Any]], per_stratum: int, seed: int) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    picked: list[dict[str, Any]] = []
    per_company: dict[str, int] = defaultdict(int)
    for stratum in ("happened", "other"):
        group = [c for c in candidates if c["stratum"] == stratum]
        rng.shuffle(group)
        taken = 0
        for c in group:
            if taken == per_stratum:
                break
            if per_company[c["cik"]] >= MAX_PER_COMPANY:
                continue
            per_company[c["cik"]] += 1
            picked.append(c)
            taken += 1
    return picked


def _block(accession: str, index: str) -> tuple[str, str]:
    rows = _query(
        "SELECT COALESCE(heading, ''), block_text FROM filing_blocks"
        f" WHERE accession_number='{accession}' AND section='risk_factors'"
        f" AND block_index={int(index)}"
    )
    return (rows[0][0], rows[0][1]) if rows else ("", "")


def _sentences(text: str) -> list[str]:
    out: list[str] = []
    for piece in _SENTENCE.split(text):
        piece = piece.strip()
        if not piece:
            continue
        if out and _ABBREV.search(out[-1]):
            out[-1] += " " + piece
        else:
            out.append(piece)
    return out


def _key(s: str) -> str:
    """Comparison key: letters and digits only, so spacing and punctuation edits vanish."""
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def word_diff(old: str, new: str) -> str:
    """`new` with removed words as [-...-] and added words as {+...+}."""
    a, b = old.split(), new.split()
    out: list[str] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if op == "equal":
            out.extend(b[j1:j2])
            continue
        if i2 > i1:
            out.append("[-" + " ".join(a[i1:i2]) + "-]")
        if j2 > j1:
            out.append("{+" + " ".join(b[j1:j2]) + "+}")
    return " ".join(out)


def changed_sentences(prior: str, current: str) -> dict[str, list[str]]:
    """What changed in the factor, as sentences: `added` (new this year), `dropped` (gone
    from last year), and `edited` (a sentence changed in place, shown as a word diff). A
    sentence that differs only in spacing or punctuation is not a change."""
    p, c = _sentences(prior), _sentences(current)
    p_keys, c_keys = {_key(s) for s in p}, {_key(s) for s in c}
    added = [s for s in c if _key(s) not in p_keys]
    dropped = [s for s in p if _key(s) not in c_keys]
    edited: list[str] = []
    for old in list(dropped):
        best, score = None, 0.0
        for new in added:
            r = difflib.SequenceMatcher(a=old, b=new, autojunk=False).ratio()
            if r > score:
                best, score = new, r
        if best is not None and score >= EDIT_SIMILARITY:
            edited.append(word_diff(old, best))
            dropped.remove(old)
            added.remove(best)
    return {"added": added, "dropped": dropped, "edited": edited}


def _clip(sentences: list[str]) -> list[str]:
    out = [
        s if len(s) <= MAX_SENTENCE_CHARS else s[:MAX_SENTENCE_CHARS] + " [...]"
        for s in sentences[:MAX_SENTENCES]
    ]
    if len(sentences) > MAX_SENTENCES:
        out.append(f"[... {len(sentences) - MAX_SENTENCES} more]")
    return out


_QUESTION = (
    "Does THIS YEAR'S text say that a harm LAST YEAR'S text described only as possible (a "
    "risk, an attempt, a threat) has now actually happened to the company?\n\n"
    '- **Y**: yes, it now says the harm happened to the company ("we experienced a breach", '
    '"we were notified of delisting", "we recorded an impairment of $X").\n'
    "- **N**: no: new or sharper risk language, more examples, a new law, a bigger exposure, "
    "or a harm that happened to someone else or to the industry in general.\n"
    "- **?**: can't tell from the text.\n\n"
    "If the same kind of harm already happened last year (last year's text reported it too), "
    "label **Y** only when this year reports a NEW occurrence in the period, not the old one "
    "carried forward or re-described.\n\n"
    "Edited sentences show removed words as `[-...-]` and added words as `{+...+}`: a hedge "
    "dropped (`[-attempted-]` breaches, `[-could-]{+has+}`) is often the whole story.\n\n"
    "Label from the sentences alone. The judge's explanation is deliberately not shown."
)


def write_sheet(items: list[dict[str, Any]], path: Path) -> None:
    lines = ["# Admission check: labelling sheet", "", _QUESTION, ""]
    for i, it in enumerate(items, 1):
        lines += [
            f"## {i}. {it['company']} ({it['filed_at'][:4]} 10-K, {it['category']})",
            "",
            f"**Heading this year:** {it['heading'] or '(none)'}",
            "",
            "**Edited:**",
            "",
            *[f"> {s}" for s in _clip(it["edited"]) or ["(nothing)"]],
            "",
            "**Added this year:**",
            "",
            *[f"> {s}" for s in _clip(it["added"]) or ["(nothing)"]],
            "",
            "**Dropped from last year:**",
            "",
            *[f"> {s}" for s in _clip(it["dropped"]) or ["(nothing)"]],
            "",
            "**Label (Y / N / ?):** ",
            "",
            "**Note:** ",
            "",
        ]
    path.write_text("\n".join(lines))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out_dir")
    ap.add_argument("--per-stratum", type=int, default=30)
    ap.add_argument("--seed", type=int, default=20261129)
    args = ap.parse_args()
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)

    candidates = pool()
    items = draw(candidates, args.per_stratum, args.seed)
    for it in items:
        heading, current = _block(it["accession_number"], it["current_block_index"])
        _, prior = _block(it["prior_accession_number"], it["prior_block_index"])
        it["heading"] = heading
        it.update(changed_sentences(prior, current))
        it["current_text"], it["prior_text"] = current, prior
    meta = {
        "judge_version": JUDGE,
        "seed": args.seed,
        "pool": len(candidates),
        "pool_by_stratum": {
            s: sum(c["stratum"] == s for c in candidates) for s in ("happened", "other")
        },
        "pool_companies": len({c["cik"] for c in candidates}),
    }
    json.dump({"meta": meta, "items": items}, open(out / "admission_items.json", "w"), indent=1)
    write_sheet(items, out / "admission_sheet.md")
    by = defaultdict(int)
    for it in items:
        by[(it["stratum"], it["split"])] += 1
    print(json.dumps(meta), dict(by))


if __name__ == "__main__":
    main()
