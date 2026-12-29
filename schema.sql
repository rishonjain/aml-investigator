CREATE TABLE transactions (
  id text PRIMARY KEY, src text NOT NULL, dst text NOT NULL,
  amount double precision NOT NULL, currency text NOT NULL, format text NOT NULL,
  ts timestamptz NOT NULL, memo text NOT NULL DEFAULT ''
);
CREATE INDEX ON transactions (dst, ts);
CREATE INDEX ON transactions (src, ts);
CREATE TABLE cases (
  alert_id text PRIMARY KEY, account text NOT NULL, verdict text NOT NULL,
  summary text NOT NULL, cited jsonb NOT NULL, mode text NOT NULL,
  status text NOT NULL DEFAULT 'pending', created timestamptz NOT NULL DEFAULT now(), trace jsonb
);
CREATE TABLE audit (
  id serial PRIMARY KEY, alert_id text NOT NULL REFERENCES cases,
  decision text NOT NULL, at timestamptz NOT NULL DEFAULT now(), decided_by text
);
