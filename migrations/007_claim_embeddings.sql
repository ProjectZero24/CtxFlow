-- Claim embeddings for semantic near-duplicate detection (pgvector).
-- Additive and safe to apply more than once. The API also creates this table
-- at startup (researchos.claim_similarity.PgVectorClaimStore.ensure_schema),
-- so existing volumes do not need this file applied by hand.
-- 384 dimensions matches BAAI/bge-small-en-v1.5 (and the hash fallback).

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS project_claim_embeddings (
    project_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    embedding_model TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    embedding VECTOR(384) NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (project_id, claim_id, embedding_model)
);

CREATE INDEX IF NOT EXISTS project_claim_embeddings_hnsw_idx
    ON project_claim_embeddings USING hnsw (embedding vector_cosine_ops);

CREATE INDEX IF NOT EXISTS project_claim_embeddings_scope_idx
    ON project_claim_embeddings (project_id, embedding_model);
