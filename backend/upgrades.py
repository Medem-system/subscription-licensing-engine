"""Price and accept one upgrade within an already paid UTC term."""

from datetime import timedelta
from uuid import uuid4

from .core import audit, reject
from .licensing import grant

DAY = timedelta(days=1)


def pricing(start, end, now, delta_cents):
    if not start <= now < end or delta_cents <= 0:
        raise ValueError("An active term and a positive price difference are required")
    total, remainder = divmod(end - start, DAY)
    if remainder or not total:
        raise ValueError("Term boundaries must share the original UTC time of day")
    whole, residual = divmod(end - now, DAY)
    remaining = whole + bool(residual)
    numerator = delta_cents * remaining
    cents = (2 * numerator + total) // (2 * total)
    next_boundary = end - (remaining - 1) * DAY
    return total, remaining, cents, min(now + timedelta(minutes=5), next_boundary, end)


def subscription_workspace(stores, sub, actor):
    with stores.connect() as db:
        row = db.execute(
            """SELECT s.workspace FROM subscriptions s JOIN members m USING(workspace)
                            WHERE s.id=%s AND m.actor=%s""",
            (sub, actor),
        ).fetchone()
        if not row:
            reject(404, "subscription_not_found")
        return row["workspace"]


def context(db, ws, sub, now):
    row = db.execute(
        """SELECT s.accepted,s.term_end,w.revision FROM subscriptions s
                        JOIN workspaces w ON w.id=s.workspace WHERE s.id=%s AND w.id=%s""",
        (sub, ws),
    ).fetchone()
    active = grant(db, ws, now)
    if not active or active["subscription"] != sub:
        reject(409, "no_current_paid_grant")
    if db.execute(
        "SELECT 1 FROM invoices WHERE subscription=%s AND quote IS NOT NULL AND state='open'", (sub,)
    ).fetchone():
        reject(409, "upgrade_pending")
    return row, active


def quote(db, ws, sub, actor, target, now):
    term, active = context(db, ws, sub, now)
    prices = db.execute(
        """SELECT old.monthly_cents AS source, new.monthly_cents AS target
                           FROM plans old, plans new WHERE old.version=%s AND new.version=%s""",
        (active["plan"], target),
    ).fetchone()
    if not prices or prices["target"] <= prices["source"]:
        reject(422, "higher_offer_required")
    total, remaining, cents, expires = pricing(
        term["accepted"], term["term_end"], now, prices["target"] - prices["source"]
    )
    q = db.execute(
        """INSERT INTO upgrade_quotes VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                      RETURNING *""",
        (
            uuid4(),
            sub,
            active["plan"],
            target,
            prices["source"],
            prices["target"],
            term["revision"],
            term["accepted"],
            term["term_end"],
            now,
            expires,
            total,
            remaining,
            cents,
        ),
    ).fetchone()
    audit(db, ws, actor, "upgrade_quoted", q["id"], now)
    return dict(q, currency="EUR")


def accept(db, ws, sub, actor, quote_id, consent, now):
    if not consent:
        reject(422, "explicit_consent_required")
    q = db.execute(
        "SELECT * FROM upgrade_quotes WHERE id=%s AND subscription=%s", (quote_id, sub)
    ).fetchone()
    if not q:
        reject(404, "quote_not_found")
    if db.execute("SELECT 1 FROM invoices WHERE quote=%s", (quote_id,)).fetchone():
        reject(409, "quote_consumed")
    if now >= q["expires_at"]:
        reject(410, "quote_expired")
    term, active = context(db, ws, sub, now)
    if term["revision"] != q["revision"] or active["plan"] != q["source_plan"]:
        reject(412, "revision_changed")
    invoice, operation = uuid4(), uuid4()
    db.execute(
        """INSERT INTO invoices(id,subscription,plan,cents,state,quote) VALUES (%s,%s,%s,%s,'open',%s)""",
        (invoice, sub, q["target_plan"], q["amount_cents"], quote_id),
    )
    db.execute("INSERT INTO operations(id,invoice,state) VALUES (%s,%s,'queued')", (operation, invoice))
    db.execute("UPDATE workspaces SET revision=revision+1 WHERE id=%s", (ws,))
    audit(db, ws, actor, "upgrade_accepted", quote_id, now)
    return {
        "quote_id": quote_id,
        "subscription_id": sub,
        "invoice_id": invoice,
        "operation_id": operation,
        "amount_cents": q["amount_cents"],
        "currency": "EUR",
        "accepted_at": now,
        "term_end": q["term_end"],
        "status_url": f"/v1/operations/{operation}",
        "state": "queued",
    }


def activate(db, bill, movement, now):
    # The workspace lock protects the archive and replacement of the effective grant.
    db.execute(
        """INSERT INTO license_history
                  SELECT movement,workspace,subscription,plan,cap,starts,ends,%s,%s FROM licenses
                  WHERE workspace=%s""",
        (now, movement, bill["workspace"]),
    )
    updated = db.execute(
        """UPDATE licenses SET plan=%s,cap=%s,starts=%s,movement=%s
                            WHERE workspace=%s AND plan=(SELECT source_plan FROM upgrade_quotes WHERE id=%s)""",
        (bill["plan"], bill["cap"], now, movement, bill["workspace"], bill["quote"]),
    )
    if updated.rowcount != 1:
        raise RuntimeError("Confirmed grant does not match the accepted upgrade")
