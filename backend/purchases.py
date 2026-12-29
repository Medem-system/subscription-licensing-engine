from datetime import timedelta
from uuid import uuid4

from fastapi.encoders import jsonable_encoder
from psycopg.types.json import Jsonb

from .core import audit, boundary, reject


def member(db, workspace, actor, owner=False):
    row = db.execute(
        "SELECT role FROM members WHERE workspace=%s AND actor=%s", (workspace, actor)
    ).fetchone()
    if not row:
        reject(404, "workspace_not_found")
    if owner and row["role"] != "owner":
        reject(403, "owner_required")


def command(stores, workspace, actor, route, key, payload, action):
    with stores.connect() as db:
        member(db, workspace, actor, owner=True)
        db.execute("SELECT id FROM workspaces WHERE id=%s FOR UPDATE", (workspace,))
        member(db, workspace, actor, owner=True)
        identity = (workspace, actor, route, key)
        prior = db.execute(
            "SELECT * FROM receipts WHERE (workspace,actor,route,key)=(%s,%s,%s,%s)", identity
        ).fetchone()
        if prior:
            if prior["request"] != payload:
                reject(409, "key_conflict")
            return prior["response"]
        result = jsonable_encoder(action(db))
        db.execute(
            "INSERT INTO receipts VALUES (%s,%s,%s,%s,%s,%s)", (*identity, Jsonb(payload), Jsonb(result))
        )
        return result


def preview(db, workspace, actor, plan, now):
    offer = db.execute("SELECT * FROM plans WHERE version=%s", (plan,)).fetchone()
    if not offer:
        reject(422, "unknown_offer")
    checkout = uuid4()
    expires = now + timedelta(minutes=5)
    db.execute(
        "INSERT INTO previews VALUES (%s,%s,%s,%s,%s,%s)",
        (checkout, workspace, actor, plan, now, expires),
    )
    audit(db, workspace, actor, "checkout_preview", checkout, now)
    return {
        "checkout_id": checkout,
        "offer_version": plan,
        "amount_cents": offer["monthly_cents"],
        "currency": "EUR",
        "expires_at": expires,
        "previewed_at": now,
        "estimated_end_if_accepted_now": boundary(now, 1),
        "term_rule": "One calendar month from server acceptance in UTC, clamped to month end",
    }


def purchase(db, workspace, actor, checkout, consent, now):
    if not consent:
        reject(422, "explicit_consent_required")
    p = db.execute(
        """SELECT p.*, monthly_cents FROM previews p JOIN plans ON version=p.plan
                      WHERE p.id=%s AND p.workspace=%s AND p.actor=%s""",
        (checkout, workspace, actor),
    ).fetchone()
    if not p:
        reject(404, "checkout_not_found")
    if now >= p["expires"]:
        reject(410, "checkout_expired")
    if db.execute("SELECT 1 FROM subscriptions WHERE workspace=%s", (workspace,)).fetchone():
        reject(409, "workspace_already_purchased")
    subscription, invoice, operation = uuid4(), uuid4(), uuid4()
    end = boundary(now, 1)
    db.execute(
        "INSERT INTO subscriptions VALUES (%s,%s,%s,%s,%s,%s,'pending')",
        (subscription, workspace, p["plan"], checkout, now, end),
    )
    db.execute(
        "INSERT INTO invoices(id,subscription,plan,cents,state) VALUES (%s,%s,%s,%s,'open')",
        (invoice, subscription, p["plan"], p["monthly_cents"]),
    )
    db.execute("INSERT INTO operations(id,invoice,state) VALUES (%s,%s,'queued')", (operation, invoice))
    audit(db, workspace, actor, "terms_accepted", checkout, now)
    audit(db, workspace, actor, "purchase_queued", operation, now)
    return {
        "subscription_id": subscription,
        "invoice_id": invoice,
        "operation_id": operation,
        "checkout_id": checkout,
        "accepted_at": now,
        "term_end": end,
        "amount_cents": p["monthly_cents"],
        "currency": "EUR",
        "status_url": f"/v1/operations/{operation}",
        "state": "pending",
    }
