CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE collections (
  org_id text NOT NULL REFERENCES organizations, name text NOT NULL,
  sensitivity text NOT NULL CHECK (sensitivity IN ('public','internal','restricted')),
  owner_team text NOT NULL CHECK (owner_team <> ''), cost_center text NOT NULL CHECK (cost_center <> ''),
  active_version int NOT NULL DEFAULT 1,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, name)
);
CREATE TABLE documents (
  org_id text NOT NULL, collection text NOT NULL, doc_id text NOT NULL, title text NOT NULL, source_uri text NOT NULL,
  content text NOT NULL, content_hash text NOT NULL, metadata jsonb NOT NULL DEFAULT '{}', status text NOT NULL DEFAULT 'current',
  effective_date date NOT NULL, allowed_roles text[] NOT NULL DEFAULT '{}', subtenant_id text,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, collection, doc_id), FOREIGN KEY (org_id, collection) REFERENCES collections (org_id, name)
);
CREATE TABLE chunks (
  org_id text NOT NULL, collection text NOT NULL, doc_id text NOT NULL, chunk_id text NOT NULL,
  index_version int NOT NULL, embedding_model text NOT NULL, section text NOT NULL, context_header text NOT NULL,
  text text NOT NULL, embedding vector(1536) NOT NULL, tsv tsvector NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, chunk_id),
  FOREIGN KEY (org_id, collection, doc_id) REFERENCES documents (org_id, collection, doc_id) ON DELETE CASCADE
);
CREATE INDEX chunks_tsv ON chunks USING gin (tsv);
CREATE INDEX chunks_vec ON chunks USING hnsw (embedding vector_cosine_ops);
ALTER TABLE model_catalog ADD COLUMN fallback_groups text[] NOT NULL DEFAULT '{}';
SELECT enable_tenant_rls('collections');
SELECT enable_tenant_rls('documents');
SELECT enable_tenant_rls('chunks');
