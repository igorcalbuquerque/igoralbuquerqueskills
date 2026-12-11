CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE embedding_models (id int PRIMARY KEY, name text NOT NULL, active boolean NOT NULL);
CREATE UNIQUE INDEX one_active_model ON embedding_models (active) WHERE active;
CREATE TABLE chunks (
    id         bigint PRIMARY KEY,
    tenant_id  int NOT NULL,
    document_id bigint NOT NULL,
    model_id   int NOT NULL REFERENCES embedding_models (id),
    body       text NOT NULL,
    deleted_at timestamptz,
    embedding  vector(64) NOT NULL
);
CREATE INDEX chunks_tenant_idx ON chunks (tenant_id);
