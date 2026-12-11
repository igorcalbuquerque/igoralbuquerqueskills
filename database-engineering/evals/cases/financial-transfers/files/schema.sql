CREATE TABLE accounts (
    id          bigint PRIMARY KEY,
    currency    char(3) NOT NULL,
    balance     numeric(18,2) NOT NULL DEFAULT 0,
    daily_limit numeric(18,2)
);

CREATE TABLE transfers (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    idempotency_key text NOT NULL UNIQUE,
    from_account    bigint NOT NULL REFERENCES accounts (id),
    to_account      bigint NOT NULL REFERENCES accounts (id),
    amount          numeric(18,2) NOT NULL,
    currency        char(3) NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE entries (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transfer_id bigint NOT NULL REFERENCES transfers (id),
    account_id  bigint NOT NULL REFERENCES accounts (id),
    amount      numeric(18,2) NOT NULL
);

CREATE TABLE outbox (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    topic      text NOT NULL,
    payload    jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX transfers_from_created_idx ON transfers (from_account, created_at);
