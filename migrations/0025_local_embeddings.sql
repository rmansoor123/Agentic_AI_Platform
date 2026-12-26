-- Vectors now come from a local model with 384 numbers instead of 1536 (ADR-0029). Old and new cannot be compared, so the
-- old ones are dropped here and scripts/migrate.py makes new ones from the stored text right after, before anything starts.
DROP INDEX chunks_vec;
ALTER TABLE chunks ALTER COLUMN embedding DROP NOT NULL;
ALTER TABLE chunks ALTER COLUMN embedding TYPE vector(384) USING NULL;
ALTER TABLE memories ALTER COLUMN embedding DROP NOT NULL;
ALTER TABLE memories ALTER COLUMN embedding TYPE vector(384) USING NULL;
CREATE INDEX chunks_vec ON chunks USING hnsw (embedding vector_cosine_ops);
-- No row may be written without a vector. NOT VALID: rows from before are filled first, then migrate.py validates.
ALTER TABLE chunks ADD CONSTRAINT has_vector CHECK (embedding IS NOT NULL) NOT VALID;
ALTER TABLE memories ADD CONSTRAINT has_vector CHECK (embedding IS NOT NULL) NOT VALID;
