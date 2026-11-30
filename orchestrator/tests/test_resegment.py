"""Tests for re-segmenting a stored 10-K: replacing its blocks must drop exactly what was
derived from the old ones (its embeddings; its own diff chain and that of the next filing
that was diffed against it), leave everything else alone, and hand the gaps back to the
embed / diff reconcilers. Hermetic: a tmp SQLite with migrations applied."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import Engine, text

from filings_orchestrator.change_detection.sectioning import RiskFactorBlock, _block_hash
from filings_orchestrator.cli.resegment_periodic import _changed
from filings_orchestrator.persistence import apply_migrations, open_engine
from filings_orchestrator.persistence.repository import (
    StoredPeriodicFiling,
    list_segmented_periodic_filings,
    load_block_hashes,
    resegment_periodic_filing,
    select_filings_needing_diff,
    select_unembedded_blocks,
)

MIGRATIONS_DIR = (Path(__file__).resolve().parent.parent / "db" / "migrations").resolve()
SECTION = "risk_factors"
MODEL = "voyage-test"
DERIVED = (
    "risk_realizations",
    "change_specificity",
    "block_change_verdicts",
    "filing_change_synthesis",
    "block_changes",
    "filing_diffs",
)


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    eng = open_engine(str(tmp_path / "filings.db"))
    apply_migrations(eng, migrations_dir=MIGRATIONS_DIR)
    return eng


def _filing(conn: object, acc: str, cik: str, period: str, n_blocks: int) -> None:
    conn.execute(  # type: ignore[attr-defined]
        text(
            "INSERT INTO periodic_filings (accession_number, cik, company_name, form, filed_at,"
            " period_of_report, fiscal_year, parsed, block_count, ingested_at) VALUES"
            " (:a, :c, 'Acme', '10-K', :p, :p, 2025, 1, :n, '2026-01-01')"
        ),
        {"a": acc, "c": cik, "p": period, "n": n_blocks},
    )
    for i in range(n_blocks):
        body = f"{acc} block {i}"
        conn.execute(  # type: ignore[attr-defined]
            text("INSERT INTO filing_blocks VALUES (:a, :s, :i, NULL, :t, :h)"),
            {"a": acc, "s": SECTION, "i": i, "t": body, "h": _block_hash(body)},
        )
        conn.execute(  # type: ignore[attr-defined]
            text("INSERT INTO filing_block_embeddings VALUES (:a, :s, :i, :m, 2, '[0,1]', 'x')"),
            {"a": acc, "s": SECTION, "i": i, "m": MODEL},
        )


def _diff_chain(conn: object, acc: str, prior: str) -> None:
    """A diff of `acc` against `prior` with one change carried all the way to a realization."""
    p = {"a": acc, "s": SECTION, "m": MODEL, "pr": prior}
    for sql in (
        "INSERT INTO filing_diffs (accession_number, section, model_id, prior_accession_number,"
        " added_count, changed_count, carried_count, dropped_count, computed_at)"
        " VALUES (:a, :s, :m, :pr, 1, 0, 0, 0, 'x')",
        "INSERT INTO block_changes (accession_number, section, model_id, change_seq,"
        " change_type, current_block_index, prior_block_index, prior_accession_number)"
        " VALUES (:a, :s, :m, 0, 'added', 0, NULL, :pr)",
        "INSERT INTO block_change_verdicts (accession_number, section, model_id, change_seq,"
        " judge_version, is_material, confidence, judged_at) VALUES (:a, :s, :m, 0, 'j', 1,"
        " 0.9, 'x')",
        "INSERT INTO filing_change_synthesis (accession_number, section, model_id,"
        " judge_version, synthesis_version, headline_direction, material_count, worse_count,"
        " eased_count, neutral_count, thesis, top_effects, synthesized_at) VALUES"
        " (:a, :s, :m, 'j', 'sv', 'worse', 1, 1, 0, 0, 't', '[]', 'x')",
        "INSERT INTO change_specificity (accession_number, section, model_id, change_seq,"
        " judge_version, catalog_version, specificity_version, is_specific, confidence,"
        " classified_at) VALUES (:a, :s, :m, 0, 'j', 'c', 'spv', 1, 0.8, 'x')",
        "INSERT INTO risk_realizations (accession_number, section, model_id, change_seq,"
        " judge_version, realization_version, is_realized, judged_at) VALUES"
        " (:a, :s, :m, 0, 'j', 'rv', 0, 'x')",
    ):
        conn.execute(text(sql), p)  # type: ignore[attr-defined]


@pytest.fixture
def corpus(engine: Engine) -> Engine:
    """Acme: Y1 <- Y2 <- Y3 (each diffed against the year before). Other Co: one diffed pair."""
    with engine.begin() as conn:
        _filing(conn, "Y1", "0000000001", "2023-12-31", 2)
        _filing(conn, "Y2", "0000000001", "2024-12-31", 2)
        _filing(conn, "Y3", "0000000001", "2025-12-31", 2)
        _filing(conn, "O1", "0000000002", "2024-12-31", 2)
        _filing(conn, "O2", "0000000002", "2025-12-31", 2)
        _diff_chain(conn, "Y2", "Y1")
        _diff_chain(conn, "Y3", "Y2")
        _diff_chain(conn, "O2", "O1")
    return engine


def _count(engine: Engine, table: str, acc: str) -> int:
    with engine.begin() as conn:
        return int(
            conn.execute(
                text(f"SELECT count(*) FROM {table} WHERE accession_number = :a"), {"a": acc}
            ).scalar()
            or 0
        )


def _new_blocks(n: int) -> list[RiskFactorBlock]:
    return [
        RiskFactorBlock(index=i, heading=None, text=f"new {i}", block_hash=_block_hash(f"new {i}"))
        for i in range(n)
    ]


def test_scan_counts_without_writing(corpus: Engine) -> None:
    counts = resegment_periodic_filing(corpus, accession_number="Y2", blocks=None)
    # Y2's own chain and Y3's (diffed against Y2): one row per table each.
    assert all(counts[t] == 2 for t in DERIVED)
    assert counts["filing_block_embeddings"] == 2
    assert counts["dependent_filings"] == 1
    for t in DERIVED:
        assert _count(corpus, t, "Y2") == 1 and _count(corpus, t, "Y3") == 1
    assert load_block_hashes(corpus, accession_number="Y2") == [
        _block_hash("Y2 block 0"),
        _block_hash("Y2 block 1"),
    ]


def test_apply_drops_exactly_the_derived_rows(corpus: Engine) -> None:
    scanned = resegment_periodic_filing(corpus, accession_number="Y2", blocks=None)
    applied = resegment_periodic_filing(corpus, accession_number="Y2", blocks=_new_blocks(3))
    assert applied == scanned  # the scan's counts are what apply really drops
    for t in DERIVED:
        assert _count(corpus, t, "Y2") == 0
        assert _count(corpus, t, "Y3") == 0  # diffed against Y2's old blocks
        assert _count(corpus, t, "O2") == 1  # another company: untouched
    assert _count(corpus, "filing_block_embeddings", "Y2") == 0
    assert _count(corpus, "filing_block_embeddings", "Y1") == 2  # prior year: untouched
    assert _count(corpus, "filing_block_embeddings", "Y3") == 2  # its blocks did not change
    assert load_block_hashes(corpus, accession_number="Y2") == [
        b.block_hash for b in _new_blocks(3)
    ]
    with corpus.begin() as conn:
        assert (
            conn.execute(
                text("SELECT block_count FROM periodic_filings WHERE accession_number = 'Y2'")
            ).scalar()
            == 3
        )


def test_reconcilers_pick_the_gaps_back_up(corpus: Engine) -> None:
    resegment_periodic_filing(corpus, accession_number="Y2", blocks=_new_blocks(3))
    unembedded = select_unembedded_blocks(corpus, MODEL, 100)
    assert {(b.accession_number, b.block_index) for b in unembedded} == {
        ("Y2", i) for i in range(3)
    }
    # Y3 is fully embedded and has lost its diff, so it is ready to re-diff now; Y2 waits
    # for its embeddings.
    ready = {c.accession_number for c in select_filings_needing_diff(corpus, SECTION, MODEL, 100)}
    assert ready == {"Y3"}


def test_empty_refetch_is_never_treated_as_a_change(corpus: Engine) -> None:
    stored = StoredPeriodicFiling("Y2", "0000000001", "Acme", "10-K", "2024-12-31")
    assert _changed(corpus, stored, []) is False
    same = [
        RiskFactorBlock(
            index=i, heading=None, text=f"Y2 block {i}", block_hash=_block_hash(f"Y2 block {i}")
        )
        for i in range(2)
    ]
    assert _changed(corpus, stored, same) is False
    assert _changed(corpus, stored, _new_blocks(2)) is True


def test_list_filters_by_cik(corpus: Engine) -> None:
    accs = [
        f.accession_number for f in list_segmented_periodic_filings(corpus, ciks=["0000000002"])
    ]
    assert accs == ["O1", "O2"]
