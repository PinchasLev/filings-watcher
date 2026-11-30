-- 031: filing_diffs comparability.
--
-- A year-over-year diff is only meaningful when both years' Risk Factors sections were
-- captured. When one side is a fraction of the other (a section cut short by a parsing
-- miss, or a summary list taken for the whole section), every factor on the larger side
-- reads as added or dropped, and a run of false "new risk" changes follows. Such a diff is
-- now recorded as not comparable: the row stays (so the filing is not retried forever) with
-- no block changes and the size ratio that disqualified it.
--
--   comparable  1 = a real diff; 0 = the two sections' sizes differ too much to compare.
--   size_ratio  prior section characters / current section characters.

ALTER TABLE filing_diffs ADD COLUMN comparable INTEGER NOT NULL DEFAULT 1;
ALTER TABLE filing_diffs ADD COLUMN size_ratio REAL;
