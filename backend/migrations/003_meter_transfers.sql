CREATE TABLE meter_scales (
    id uuid PRIMARY KEY,
    name text NOT NULL,
    meter text NOT NULL,
    anchor text NOT NULL,
    payload jsonb NOT NULL,
    active boolean NOT NULL DEFAULT true,
    request_key text,
    created_by uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    superseded_at timestamptz,
    CHECK (meter <> anchor),
    CHECK ((active) = (superseded_at IS NULL))
);
CREATE UNIQUE INDEX meter_scales_active_pairing
    ON meter_scales (least(meter, anchor), greatest(meter, anchor)) WHERE active;
CREATE TABLE meter_transfers (
    id uuid PRIMARY KEY,
    created_by uuid NOT NULL REFERENCES users(id),
    request_key text,
    request jsonb NOT NULL,
    status text NOT NULL CHECK (status IN ('accepted','deferred','out_of_range','unreachable')),
    decisions jsonb NOT NULL CHECK (jsonb_typeof(decisions) = 'array'),
    warning_lux double precision NOT NULL CHECK (warning_lux >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (created_by, request_key)
);
CREATE INDEX meter_transfers_recent ON meter_transfers (created_at DESC, id DESC);
CREATE INDEX meter_scales_recent ON meter_scales (created_at DESC, id DESC);
