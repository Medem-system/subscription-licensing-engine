-- Local simulator fixture and terminal decline evidence. Neither table records cash.
CREATE TABLE decline_requests (operation uuid PRIMARY KEY);
CREATE TABLE declines (
    operation uuid PRIMARY KEY REFERENCES decline_requests, requested_cents integer NOT NULL CHECK(requested_cents>0),
    currency text NOT NULL CHECK(currency='EUR'), declined_at timestamptz NOT NULL
);
CREATE TRIGGER immutable_decline BEFORE UPDATE OR DELETE ON declines FOR EACH ROW EXECUTE FUNCTION immutable_capture();
