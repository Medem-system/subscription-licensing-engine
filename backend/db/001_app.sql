CREATE TABLE plans (
    version text PRIMARY KEY, monthly_cents integer NOT NULL CHECK (monthly_cents > 0),
    cap integer NOT NULL CHECK (cap > 0), scheduling boolean NOT NULL,
    UNIQUE (version, monthly_cents), UNIQUE (version, cap)
);
INSERT INTO plans VALUES ('starter-v1',1900,3,false),('professional-v1',4900,10,false),('enterprise-v1',14900,50,true);
CREATE FUNCTION reject_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'immutable record'; END $$;
CREATE TRIGGER catalog_history BEFORE UPDATE OR DELETE ON plans FOR EACH ROW EXECUTE FUNCTION reject_change();

CREATE TABLE workspaces (id text PRIMARY KEY, revision bigint NOT NULL DEFAULT 0);
CREATE TABLE members (
    workspace text REFERENCES workspaces, actor text NOT NULL,
    role text NOT NULL CHECK(role IN ('owner','member')),
    PRIMARY KEY (workspace,actor)
);
CREATE UNIQUE INDEX one_owner ON members(workspace) WHERE role='owner';
CREATE TABLE previews (
    id uuid PRIMARY KEY, workspace text NOT NULL REFERENCES workspaces,
    actor text NOT NULL, plan text NOT NULL REFERENCES plans,
    issued timestamptz NOT NULL, expires timestamptz NOT NULL CHECK(expires > issued),
    FOREIGN KEY(workspace,actor) REFERENCES members, UNIQUE (id,workspace,plan)
);
CREATE TABLE subscriptions (
    id uuid PRIMARY KEY, workspace text NOT NULL UNIQUE REFERENCES workspaces,
    plan text NOT NULL, preview uuid NOT NULL UNIQUE,
    accepted timestamptz NOT NULL, term_end timestamptz NOT NULL CHECK(term_end > accepted),
    state text NOT NULL CHECK(state IN ('pending','active','expired')),
    FOREIGN KEY(preview,workspace,plan) REFERENCES previews(id,workspace,plan),
    UNIQUE(id,workspace,plan), UNIQUE(id,plan)
);
CREATE TABLE invoices (
    id uuid PRIMARY KEY, subscription uuid NOT NULL UNIQUE, plan text NOT NULL,
    cents integer NOT NULL, currency text NOT NULL DEFAULT 'EUR' CHECK(currency='EUR'),
    state text NOT NULL CHECK(state IN ('open','paid')),
    FOREIGN KEY(subscription,plan) REFERENCES subscriptions(id,plan),
    FOREIGN KEY(plan,cents) REFERENCES plans(version,monthly_cents), UNIQUE(id,cents)
);
CREATE TABLE operations (
    id uuid PRIMARY KEY, invoice uuid NOT NULL UNIQUE REFERENCES invoices,
    state text NOT NULL CHECK(state IN ('queued','submitted','settled')),
    lease_until timestamptz, UNIQUE(id,invoice)
);
CREATE TABLE receipts (
    workspace text REFERENCES workspaces, actor text, route text, key text,
    request jsonb NOT NULL, response jsonb NOT NULL, PRIMARY KEY(workspace,actor,route,key)
);
CREATE TABLE inbox (
    event_id uuid PRIMARY KEY, movement uuid NOT NULL, operation uuid NOT NULL REFERENCES operations,
    processed boolean NOT NULL DEFAULT false
);
CREATE TABLE journal (
    movement uuid PRIMARY KEY, operation uuid UNIQUE NOT NULL, invoice uuid UNIQUE NOT NULL,
    cents integer NOT NULL, currency text NOT NULL CHECK(currency='EUR'), captured_at timestamptz NOT NULL,
    FOREIGN KEY(operation,invoice) REFERENCES operations(id,invoice),
    FOREIGN KEY(invoice,cents) REFERENCES invoices(id,cents)
);
CREATE TRIGGER journal_history BEFORE UPDATE OR DELETE ON journal FOR EACH ROW EXECUTE FUNCTION reject_change();
CREATE TABLE licenses (
    workspace text PRIMARY KEY, subscription uuid NOT NULL UNIQUE, plan text NOT NULL,
    movement uuid UNIQUE NOT NULL REFERENCES journal, cap integer NOT NULL,
    starts timestamptz NOT NULL, ends timestamptz NOT NULL CHECK(ends > starts),
    FOREIGN KEY(subscription,workspace,plan) REFERENCES subscriptions(id,workspace,plan),
    FOREIGN KEY(plan,cap) REFERENCES plans(version,cap), UNIQUE(workspace,cap)
);
CREATE TABLE seats (
    workspace text, actor text, slot integer NOT NULL, cap integer NOT NULL,
    CHECK(slot BETWEEN 1 AND cap), PRIMARY KEY(workspace,actor), UNIQUE(workspace,slot),
    FOREIGN KEY(workspace,actor) REFERENCES members, FOREIGN KEY(workspace,cap) REFERENCES licenses(workspace,cap)
);
CREATE TABLE exceptions (
    movement uuid PRIMARY KEY REFERENCES journal, reason text NOT NULL, state text NOT NULL DEFAULT 'open'
);
CREATE TABLE audit (
    sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    workspace text NOT NULL REFERENCES workspaces, actor text NOT NULL, action text NOT NULL,
    ref text NOT NULL, recorded_at timestamptz NOT NULL
);
CREATE TRIGGER audit_history BEFORE UPDATE OR DELETE ON audit FOR EACH ROW EXECUTE FUNCTION reject_change();
