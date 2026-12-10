-- Migration 001: Full-text search on chunk content
--
-- Adds a tsvector column to document_chunks so the keyword search path can use
-- PostgreSQL BM25-style ts_rank instead of JSONB array membership + ORDER BY id DESC.
--
-- Safe to run on a live database:
--   Step 1 is a metadata-only ALTER (instant, no table rewrite).
--   Step 2 backfills in a single UPDATE — run in smaller batches if the table is large.
--   Step 3 builds the GIN index without holding a write lock (CONCURRENTLY).
--   Step 4 installs a trigger so new inserts stay up to date automatically.
--
-- Run once; the application code falls back to JSONB keyword search automatically
-- until this migration completes, so partial state is safe.

-- Step 1: Add the column (instant — no table rewrite, no lock)
ALTER TABLE document_chunks ADD COLUMN IF NOT EXISTS tsv_content tsvector;

-- Step 2: Backfill existing rows.
-- For very large tables, replace with a batched loop:
--   UPDATE document_chunks SET tsv_content = to_tsvector('english', coalesce(content, ''))
--   WHERE id IN (SELECT id FROM document_chunks WHERE tsv_content IS NULL LIMIT 50000);
-- Repeat until 0 rows updated.
UPDATE document_chunks
SET tsv_content = to_tsvector('english', coalesce(content, ''))
WHERE tsv_content IS NULL;

-- Step 3: GIN index for fast tsquery lookups (CONCURRENTLY = no write lock)
CREATE INDEX CONCURRENTLY IF NOT EXISTS document_chunks_tsv_gin
    ON document_chunks USING GIN (tsv_content);

-- Step 4: Index on document_id alone for efficient chunk lookups by document
-- The existing (project_id, document_id) composite index cannot serve
-- WHERE document_id IN (...) queries without a project_id filter.
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_document_chunks_document_id
    ON document_chunks (document_id);

-- Step 6: Trigger to keep tsv_content current on INSERT / content UPDATE
CREATE OR REPLACE FUNCTION trg_chunk_tsv_update()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.tsv_content := to_tsvector('english', coalesce(NEW.content, ''));
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS chunk_tsv_update ON document_chunks;
CREATE TRIGGER chunk_tsv_update
    BEFORE INSERT OR UPDATE OF content ON document_chunks
    FOR EACH ROW EXECUTE FUNCTION trg_chunk_tsv_update();
