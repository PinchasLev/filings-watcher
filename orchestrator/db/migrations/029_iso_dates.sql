-- One canonical form for every date the pipeline compares: ISO YYYY-MM-DD.
--
-- Dates are text in SQLite and are compared as text. EDGAR's daily index files dates
-- compact (20261124), and rows ingested from it kept that shape while everything else
-- is ISO. As text, an ISO date always sorts below a compact one of the same year (a
-- dash sorts below a digit), so "8-K filed after this 10-K" matched nothing for every
-- 10-K ingested from the daily index, and none of their risks reached the realization
-- tracker. Ingest now normalizes at the source (filings_orchestrator.dates).
--
-- This migration rewrites the compact values already stored, then guards each column:
-- an insert or update that is not exactly YYYY-MM-DD is rejected, so a date in another
-- shape fails loudly at write time instead of silently skewing a comparison later.

UPDATE periodic_filings
   SET filed_at = substr(filed_at, 1, 4) || '-' || substr(filed_at, 5, 2) || '-' || substr(filed_at, 7, 2)
 WHERE filed_at GLOB '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]';

UPDATE insider_filings
   SET filed_at = substr(filed_at, 1, 4) || '-' || substr(filed_at, 5, 2) || '-' || substr(filed_at, 7, 2)
 WHERE filed_at GLOB '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]';

UPDATE insider_transactions
   SET filed_at = substr(filed_at, 1, 4) || '-' || substr(filed_at, 5, 2) || '-' || substr(filed_at, 7, 2)
 WHERE filed_at GLOB '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]';

UPDATE insider_derivative_transactions
   SET filed_at = substr(filed_at, 1, 4) || '-' || substr(filed_at, 5, 2) || '-' || substr(filed_at, 7, 2)
 WHERE filed_at GLOB '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]';

UPDATE ingest_cursor
   SET last_filed_at = substr(last_filed_at, 1, 4) || '-' || substr(last_filed_at, 5, 2) || '-' || substr(last_filed_at, 7, 2)
 WHERE last_filed_at GLOB '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]';

UPDATE form4_ingest_cursor
   SET last_filed_at = substr(last_filed_at, 1, 4) || '-' || substr(last_filed_at, 5, 2) || '-' || substr(last_filed_at, 7, 2)
 WHERE last_filed_at GLOB '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]';

UPDATE periodic_ingest_cursor
   SET last_filed_at = substr(last_filed_at, 1, 4) || '-' || substr(last_filed_at, 5, 2) || '-' || substr(last_filed_at, 7, 2)
 WHERE last_filed_at GLOB '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]';

-- Guards. NULL stays allowed where the column allows it.

CREATE TRIGGER periodic_filings_filed_at_iso_insert
BEFORE INSERT ON periodic_filings
WHEN NEW.filed_at NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'periodic_filings.filed_at must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER periodic_filings_filed_at_iso_update
BEFORE UPDATE OF filed_at ON periodic_filings
WHEN NEW.filed_at NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'periodic_filings.filed_at must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER periodic_filings_period_iso_insert
BEFORE INSERT ON periodic_filings
WHEN NEW.period_of_report IS NOT NULL
 AND NEW.period_of_report NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'periodic_filings.period_of_report must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER periodic_filings_period_iso_update
BEFORE UPDATE OF period_of_report ON periodic_filings
WHEN NEW.period_of_report IS NOT NULL
 AND NEW.period_of_report NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'periodic_filings.period_of_report must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER insider_filings_filed_at_iso_insert
BEFORE INSERT ON insider_filings
WHEN NEW.filed_at NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'insider_filings.filed_at must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER insider_filings_filed_at_iso_update
BEFORE UPDATE OF filed_at ON insider_filings
WHEN NEW.filed_at NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'insider_filings.filed_at must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER insider_transactions_filed_at_iso_insert
BEFORE INSERT ON insider_transactions
WHEN NEW.filed_at NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'insider_transactions.filed_at must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER insider_transactions_filed_at_iso_update
BEFORE UPDATE OF filed_at ON insider_transactions
WHEN NEW.filed_at NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'insider_transactions.filed_at must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER insider_derivative_transactions_filed_at_iso_insert
BEFORE INSERT ON insider_derivative_transactions
WHEN NEW.filed_at NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'insider_derivative_transactions.filed_at must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER insider_derivative_transactions_filed_at_iso_update
BEFORE UPDATE OF filed_at ON insider_derivative_transactions
WHEN NEW.filed_at NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'insider_derivative_transactions.filed_at must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER filings_filing_date_iso_insert
BEFORE INSERT ON filings
WHEN NEW.filing_date NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'filings.filing_date must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER filings_filing_date_iso_update
BEFORE UPDATE OF filing_date ON filings
WHEN NEW.filing_date NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'filings.filing_date must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER risk_realizations_checked_through_iso_insert
BEFORE INSERT ON risk_realizations
WHEN NEW.checked_through IS NOT NULL
 AND NEW.checked_through NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'risk_realizations.checked_through must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER risk_realizations_checked_through_iso_update
BEFORE UPDATE OF checked_through ON risk_realizations
WHEN NEW.checked_through IS NOT NULL
 AND NEW.checked_through NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'risk_realizations.checked_through must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER ingest_cursor_iso
BEFORE UPDATE OF last_filed_at ON ingest_cursor
WHEN NEW.last_filed_at IS NOT NULL
 AND NEW.last_filed_at NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'ingest_cursor.last_filed_at must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER ingest_cursor_iso_insert
BEFORE INSERT ON ingest_cursor
WHEN NEW.last_filed_at IS NOT NULL
 AND NEW.last_filed_at NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'ingest_cursor.last_filed_at must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER form4_ingest_cursor_iso
BEFORE UPDATE OF last_filed_at ON form4_ingest_cursor
WHEN NEW.last_filed_at IS NOT NULL
 AND NEW.last_filed_at NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'form4_ingest_cursor.last_filed_at must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER form4_ingest_cursor_iso_insert
BEFORE INSERT ON form4_ingest_cursor
WHEN NEW.last_filed_at IS NOT NULL
 AND NEW.last_filed_at NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'form4_ingest_cursor.last_filed_at must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER periodic_ingest_cursor_iso
BEFORE UPDATE OF last_filed_at ON periodic_ingest_cursor
WHEN NEW.last_filed_at IS NOT NULL
 AND NEW.last_filed_at NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'periodic_ingest_cursor.last_filed_at must be an ISO date YYYY-MM-DD');
END;

CREATE TRIGGER periodic_ingest_cursor_iso_insert
BEFORE INSERT ON periodic_ingest_cursor
WHEN NEW.last_filed_at IS NOT NULL
 AND NEW.last_filed_at NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
BEGIN
    SELECT RAISE(ABORT, 'periodic_ingest_cursor.last_filed_at must be an ISO date YYYY-MM-DD');
END;
