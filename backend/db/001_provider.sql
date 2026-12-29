CREATE TABLE captures (
    operation uuid PRIMARY KEY, movement uuid NOT NULL UNIQUE,
    event_id uuid NOT NULL UNIQUE, cents integer NOT NULL CHECK(cents>0),
    currency text NOT NULL CHECK(currency='EUR'), captured_at timestamptz NOT NULL
);
CREATE TABLE deliveries (
    event_id uuid PRIMARY KEY REFERENCES captures(event_id), acknowledged boolean NOT NULL DEFAULT false
);
CREATE FUNCTION immutable_capture() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'immutable provider capture'; END $$;
CREATE TRIGGER preserve_capture BEFORE UPDATE OR DELETE ON captures FOR EACH ROW EXECUTE FUNCTION immutable_capture();
