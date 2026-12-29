CREATE TABLE upgrade_quotes (
    id uuid PRIMARY KEY, subscription uuid NOT NULL REFERENCES subscriptions,
    source_plan text NOT NULL, target_plan text NOT NULL,
    source_cents integer NOT NULL, target_cents integer NOT NULL CHECK(target_cents > source_cents),
    revision bigint NOT NULL, term_start timestamptz NOT NULL, term_end timestamptz NOT NULL,
    priced_at timestamptz NOT NULL, expires_at timestamptz NOT NULL,
    total_days integer NOT NULL CHECK (total_days BETWEEN 1 AND 31),
    remaining_days integer NOT NULL CHECK(remaining_days BETWEEN 1 AND total_days),
    amount_cents integer NOT NULL CHECK(amount_cents =
        (2::bigint*(target_cents-source_cents)*remaining_days+total_days)/(2*total_days)),
    CHECK(term_start <= priced_at AND priced_at < expires_at AND expires_at <= term_end),
    FOREIGN KEY(source_plan,source_cents) REFERENCES plans(version,monthly_cents),
    FOREIGN KEY(target_plan,target_cents) REFERENCES plans(version,monthly_cents),
    UNIQUE(id,subscription,target_plan,amount_cents)
);
CREATE TRIGGER immutable_quote BEFORE UPDATE OR DELETE ON upgrade_quotes FOR EACH ROW EXECUTE FUNCTION reject_change();

ALTER TABLE invoices
    DROP CONSTRAINT invoices_subscription_key,
    DROP CONSTRAINT invoices_subscription_plan_fkey,
    DROP CONSTRAINT invoices_plan_cents_fkey,
    DROP CONSTRAINT invoices_state_check,
    ADD COLUMN quote uuid UNIQUE,
    ADD COLUMN base_plan text GENERATED ALWAYS AS (CASE WHEN quote IS NULL THEN plan END) STORED,
    ADD FOREIGN KEY(subscription,base_plan) REFERENCES subscriptions(id,plan),
    ADD FOREIGN KEY(base_plan,cents) REFERENCES plans(version,monthly_cents),
    ADD FOREIGN KEY(quote,subscription,plan,cents) REFERENCES upgrade_quotes(id,subscription,target_plan,amount_cents),
    ADD CHECK(state IN ('open','paid','declined') AND (state <> 'declined' OR quote IS NOT NULL));
CREATE UNIQUE INDEX one_base_invoice ON invoices(subscription) WHERE quote IS NULL;
CREATE UNIQUE INDEX one_pending_upgrade ON invoices(subscription) WHERE quote IS NOT NULL AND state='open';
ALTER TABLE operations DROP CONSTRAINT operations_state_check,
    ADD CHECK(state IN ('queued','submitted','settled','declined'));

ALTER TABLE subscriptions ADD UNIQUE(id,workspace);
ALTER TABLE licenses DROP CONSTRAINT licenses_subscription_workspace_plan_fkey,
    ADD FOREIGN KEY(subscription,workspace) REFERENCES subscriptions(id,workspace);
ALTER TABLE seats DROP CONSTRAINT seats_workspace_cap_fkey,
    ADD FOREIGN KEY(workspace,cap) REFERENCES licenses(workspace,cap) ON UPDATE CASCADE;
CREATE TABLE license_history (
    movement uuid PRIMARY KEY REFERENCES journal, workspace text NOT NULL, subscription uuid NOT NULL,
    plan text NOT NULL, cap integer NOT NULL, starts timestamptz NOT NULL,
    agreed_end timestamptz NOT NULL, superseded_at timestamptz NOT NULL,
    replaced_by uuid NOT NULL UNIQUE REFERENCES journal,
    CHECK(starts <= superseded_at AND superseded_at < agreed_end),
    FOREIGN KEY(subscription,workspace) REFERENCES subscriptions(id,workspace),
    FOREIGN KEY(plan,cap) REFERENCES plans(version,cap)
);
CREATE TRIGGER immutable_license_history BEFORE UPDATE OR DELETE ON license_history FOR EACH ROW EXECUTE FUNCTION reject_change();
