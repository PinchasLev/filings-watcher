"""Dates are stored in one shape, ISO YYYY-MM-DD, because SQLite compares them as text.

The regression this guards: EDGAR's daily index files dates compact ("20261124"), 10-Ks
ingested from it kept that shape, and "2026-11-26" > "20261124" is False as text, so no
later 8-K ever counted as "after" those 10-Ks and their risks never reached realization.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError

from filings_orchestrator.dates import iso_date, parse_filing_date
from filings_orchestrator.edgar.daily_index import DailyIndexEntry
from filings_orchestrator.persistence import apply_migrations, open_engine
from filings_orchestrator.persistence.repository import (
    _subsequent_event_after,
    advance_periodic_cursor,
    insert_periodic_filing,
)

MIGRATIONS_DIR = (Path(__file__).resolve().parent.parent / "db" / "migrations").resolve()


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    eng = open_engine(str(tmp_path / "filings.db"))
    apply_migrations(eng, migrations_dir=MIGRATIONS_DIR)
    return eng


def test_iso_date_accepts_every_edgar_shape() -> None:
    assert iso_date("20261124") == "2026-11-24"
    assert iso_date("2026-11-24") == "2026-11-24"
    assert iso_date("2026-11-24T09:05:09-04:00") == "2026-11-24"
    assert parse_filing_date(" 20261124 ").isoformat() == "2026-11-24"
    with pytest.raises(ValueError, match="unrecognised date format"):
        iso_date("Nov 24, 2026")


def test_daily_index_entry_is_iso_at_the_source() -> None:
    entry = DailyIndexEntry(
        cik="0000006281",
        company_name="ANALOG DEVICES INC",
        form="10-K",
        filed_at="20261124",
        accession_number="0000006281-26-000089",
        submission_path="edgar/data/6281/0000006281-26-000089.txt",
    )
    assert entry.filed_at == "2026-11-24"


def _ten_k(engine: Engine, filed_at: str) -> None:
    insert_periodic_filing(
        engine,
        accession_number="0000006281-26-000089",
        cik="0000006281",
        company_name="ANALOG DEVICES INC",
        form="10-K",
        filed_at=filed_at,
        period_of_report="2026-11-01",
        fiscal_year=2026,
        parsed=True,
        blocks=[],
        ingested_at="2026-11-25T00:00:00+00:00",
    )


def _eight_k(engine: Engine, filing_date: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO filings (accession_number, cik, company_name, form, filing_date,"
                " primary_document, primary_document_url, items_json, fetched_at) VALUES"
                " ('0000006281-26-000100', '0000006281', 'ANALOG DEVICES INC', '8-K', :d,"
                " 'a.htm', 'https://example/a.htm', '[]', 'x')"
            ),
            {"d": filing_date},
        )
        run_id = conn.execute(
            text(
                "INSERT INTO runs (stage, config_version, taxonomy_version, status, started_at)"
                " VALUES ('reduce', 'c', 't', 'succeeded', 'x') RETURNING run_id"
            )
        ).scalar()
        conn.execute(
            text(
                "INSERT INTO events (run_id, accession_number, event_type, event_domain,"
                " is_material, confidence, summary) VALUES (:r, '0000006281-26-000100',"
                " 'cybersecurity_incident', 'operations', 1, 0.9, 's')"
            ),
            {"r": run_id},
        )


def _later_eight_k_found(engine: Engine) -> bool:
    with engine.begin() as conn:
        return bool(
            conn.execute(
                text(f"SELECT {_subsequent_event_after('pf.filed_at')} FROM periodic_filings pf")
            ).scalar()
        )


def test_a_daily_index_10k_sees_the_8ks_filed_after_it(engine: Engine) -> None:
    # The 10-K arrives with the daily index's compact date; the 8-K two days later.
    _ten_k(engine, "20261124")
    _eight_k(engine, "2026-11-26")
    assert _later_eight_k_found(engine)


def test_an_8k_filed_before_the_10k_is_not_after_it(engine: Engine) -> None:
    _ten_k(engine, "20261124")
    _eight_k(engine, "2026-11-20")
    assert not _later_eight_k_found(engine)


def test_cursor_is_stored_iso(engine: Engine) -> None:
    advance_periodic_cursor(engine, "0000006281-26-000089", "20261124")
    with engine.begin() as conn:
        assert conn.execute(text("SELECT last_filed_at FROM periodic_ingest_cursor")).scalar() == (
            "2026-11-24"
        )


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO periodic_filings (accession_number, cik, form, filed_at, ingested_at)"
        " VALUES ('a', 'c', '10-K', '20261124', 'x')",
        "UPDATE periodic_filings SET filed_at = '20261124'",
        "UPDATE periodic_filings SET period_of_report = '20261101'",
        "INSERT INTO filings (accession_number, cik, company_name, form, filing_date,"
        " primary_document, primary_document_url, items_json, fetched_at) VALUES"
        " ('b', 'c', 'n', '8-K', '20261124', 'a', 'u', '[]', 'x')",
        "INSERT INTO periodic_ingest_cursor (id, last_accession_number, last_filed_at,"
        " updated_at) VALUES (1, 'a', '20261124', 'x')",
    ],
)
def test_the_database_rejects_a_compact_date(engine: Engine, sql: str) -> None:
    _ten_k(engine, "2026-11-24")  # a valid row for the UPDATE cases to fire on
    with pytest.raises(IntegrityError, match="must be an ISO date"), engine.begin() as conn:
        conn.execute(text(sql))


def test_migration_rewrites_compact_dates_already_stored(tmp_path: Path) -> None:
    # Bring a DB up to the migration before this one, store compact dates the way the old
    # ingest did, then apply the rest.
    before = tmp_path / "before"
    before.mkdir()
    for f in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if f.name < "029":
            shutil.copy(f, before / f.name)
    eng = open_engine(str(tmp_path / "filings.db"))
    apply_migrations(eng, migrations_dir=before)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO periodic_filings (accession_number, cik, form, filed_at, ingested_at)"
                " VALUES ('new', 'c', '10-K', '20261124', 'x'),"
                " ('old', 'c', '10-K', '2025-11-25', 'x')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO periodic_ingest_cursor (id, last_accession_number, last_filed_at,"
                " updated_at) VALUES (1, 'new', '20261124', 'x')"
            )
        )
    apply_migrations(eng, migrations_dir=MIGRATIONS_DIR)
    with eng.begin() as conn:
        rows = conn.execute(text("SELECT accession_number, filed_at FROM periodic_filings"))
        dates = {str(r[0]): str(r[1]) for r in rows}
        cursor = conn.execute(text("SELECT last_filed_at FROM periodic_ingest_cursor")).scalar()
    assert dates == {"new": "2026-11-24", "old": "2025-11-25"}
    assert cursor == "2026-11-24"
