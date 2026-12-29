"""The independently committed outcome of a local capture request."""

from uuid import uuid4


def lock_operation(db, operation):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(operation),))


def capture(db, op, clock):
    key = op["id"]
    lock_operation(db, key)
    saved = db.execute("SELECT * FROM captures WHERE operation=%s", (key,)).fetchone()
    if saved is not None:
        if (saved["cents"], saved["currency"]) != (op["cents"], op["currency"]):
            raise ValueError("Provider key conflict")
        return True
    if (
        op["quote"]
        and db.execute("SELECT 1 FROM decline_requests WHERE operation=%s", (key,)).fetchone()
    ):
        db.execute(
            """INSERT INTO declines VALUES (%s,%s,%s,%s) ON CONFLICT(operation) DO NOTHING""",
            (key, op["cents"], op["currency"], clock()),
        )
        return False
    event = uuid4()
    db.execute(
        "INSERT INTO captures VALUES (%s,%s,%s,%s,%s,%s)",
        (key, uuid4(), event, op["cents"], op["currency"], clock()),
    )
    db.execute("INSERT INTO deliveries(event_id) VALUES (%s)", (event,))
    return True
