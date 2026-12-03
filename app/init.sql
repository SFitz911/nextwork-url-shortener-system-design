-- One row per short link. The code is never stored: it is just the id written in base 62.
CREATE TABLE links (
    id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    target  TEXT        NOT NULL CHECK (length(target) <= 2048),
    made_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
