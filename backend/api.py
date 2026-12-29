"""Local-only HTTP entry point. Synthetic actor headers are a demo fixture."""

import os
import re
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool

from . import licensing, purchases, upgrades
from .core import Stores, reject, utc_now
from .payments import receive


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Preview(Body):
    workspace_id: str
    offer_version: str


class Purchase(Body):
    workspace_id: str
    checkout_id: UUID
    consent: StrictBool


class UpgradeQuote(Body):
    target_offer: str


class UpgradeAcceptance(Body):
    quote_id: UUID
    consent: StrictBool


class Roster(Body):
    active_member_ids: list[str]


class Event(Body):
    event_id: UUID
    operation_id: UUID
    movement_id: UUID


def identity(x_demo_actor: Annotated[str | None, Header()] = None):
    if not x_demo_actor:
        reject(401, "demo_identity_required")
    return x_demo_actor


Actor = Annotated[str, Depends(identity)]
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


def create_app(stores, clock=utc_now):
    app = FastAPI(title="MEDEM Paid Workspace · Local sandbox", version="gate2-upgrade")

    @app.middleware("http")
    async def loopback_only(request: Request, call_next):
        if request.client is None or request.client.host not in ("127.0.0.1", "::1"):
            return JSONResponse({"detail": "local_demo_only"}, 403)
        if request.url.hostname not in ("127.0.0.1", "localhost", "::1"):
            return JSONResponse({"detail": "local_host_required"}, 403)
        return await call_next(request)

    @app.get("/v1/plans")
    def plans(actor: Actor):
        with stores.connect() as db:
            if not db.execute("SELECT 1 FROM members WHERE actor=%s", (actor,)).fetchone():
                reject(403, "unknown_demo_actor")
            rows = db.execute("SELECT * FROM plans ORDER BY monthly_cents").fetchall()
            return [dict(**row, currency="EUR", reports=True, export_csv=True) for row in rows]

    @app.post("/v1/checkout-previews", status_code=201)
    def preview(body: Preview, actor: Actor, key: Key):
        return purchases.command(
            stores,
            body.workspace_id,
            actor,
            "preview",
            key,
            body.model_dump(),
            lambda db: purchases.preview(db, body.workspace_id, actor, body.offer_version, clock()),
        )

    @app.post("/v1/subscriptions", status_code=202)
    def purchase(body: Purchase, actor: Actor, key: Key):
        return purchases.command(
            stores,
            body.workspace_id,
            actor,
            "purchase",
            key,
            body.model_dump(mode="json"),
            lambda db: purchases.purchase(
                db, body.workspace_id, actor, body.checkout_id, body.consent, clock()
            ),
        )

    @app.post("/v1/subscriptions/{sub}/quotes", status_code=201)
    def upgrade_quote(sub: UUID, body: UpgradeQuote, actor: Actor, key: Key):
        ws = upgrades.subscription_workspace(stores, sub, actor)
        return purchases.command(
            stores,
            ws,
            actor,
            f"quote/{sub}",
            key,
            body.model_dump(),
            lambda db: upgrades.quote(db, ws, sub, actor, body.target_offer, clock()),
        )

    @app.post("/v1/subscriptions/{sub}/plan-changes", status_code=202)
    def accept_upgrade(sub: UUID, body: UpgradeAcceptance, actor: Actor, key: Key):
        ws = upgrades.subscription_workspace(stores, sub, actor)
        return purchases.command(
            stores,
            ws,
            actor,
            f"upgrade/{sub}",
            key,
            body.model_dump(mode="json"),
            lambda db: upgrades.accept(db, ws, sub, actor, body.quote_id, body.consent, clock()),
        )

    @app.get("/v1/operations/{operation}")
    def operation(operation: UUID, actor: Actor):
        with stores.connect() as db:
            row = db.execute(
                """SELECT o.id,o.state,i.id AS invoice_id,i.cents AS amount_cents,i.currency,i.state AS invoice_state,m.role
                                FROM operations o JOIN invoices i ON i.id=o.invoice JOIN subscriptions s ON s.id=i.subscription
                                JOIN members m ON m.workspace=s.workspace AND m.actor=%s WHERE o.id=%s""",
                (actor, operation),
            ).fetchone()
            if not row:
                reject(404, "operation_not_found")
            if row.pop("role") != "owner":
                reject(403, "owner_required")
            return row

    @app.get("/v1/subscriptions/{subscription}")
    def subscription(subscription: UUID, actor: Actor, response: Response):
        with stores.connect() as db:
            row = db.execute(
                """SELECT s.*, coalesce(l.plan,s.plan) AS confirmed_or_initial_plan,w.revision FROM subscriptions s JOIN workspaces w ON w.id=s.workspace
                                LEFT JOIN licenses l ON l.subscription=s.id
                                JOIN members m ON m.workspace=w.id AND m.actor=%s WHERE s.id=%s""",
                (actor, subscription),
            ).fetchone()
            if not row:
                reject(404, "subscription_not_found")
            purchases.member(db, row["workspace"], actor, owner=True)
            row["initial_plan"] = row["plan"]
            row["plan"] = row.pop("confirmed_or_initial_plan")
            if row["state"] == "active" and clock() >= row["term_end"]:
                row["state"] = "expired"
            response.headers["ETag"] = f'"{row["revision"]}"'
            return row

    @app.get("/v1/workspaces/{workspace}/access")
    def access(workspace: str, capability: str, actor: Actor):
        with stores.connect() as db:
            purchases.member(db, workspace, actor)
            return licensing.access(db, workspace, actor, capability, clock())

    @app.put("/v1/workspaces/{workspace}/active-seats")
    def seats(workspace: str, body: Roster, actor: Actor, key: Key, if_match: Annotated[str, Header()]):
        if not re.fullmatch(r'"[0-9]{1,18}"', if_match):
            reject(422, "invalid_revision")
        revision = int(if_match[1:-1])
        return purchases.command(
            stores,
            workspace,
            actor,
            "roster",
            key,
            dict(**body.model_dump(), revision=revision),
            lambda db: licensing.replace_seats(
                db, workspace, actor, body.active_member_ids, revision, clock()
            ),
        )

    @app.post("/v1/simulator/events", status_code=202)
    def event(body: Event, actor: Actor, response: Response):
        if actor != "simulator":
            reject(403, "adapter_required")
        fresh = receive(stores, body.event_id, body.operation_id, body.movement_id)
        response.status_code = 202 if fresh else 200
        return {"event_id": body.event_id, "receipt": "saved" if fresh else "duplicate"}

    return app


def local_app():
    return create_app(Stores(os.environ["GATE1_RUN"]))
