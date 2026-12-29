"""Choose a definitive simulator decline for a queued adjustment before running the worker."""

import argparse
from uuid import UUID

from backend.core import Stores
from backend.simulator import lock_operation


def decline_next(stores, operation):
    with stores.connect() as db:
        eligible = db.execute(
            """SELECT 1 FROM operations o JOIN invoices i ON i.id=o.invoice
                                 WHERE o.id=%s AND o.state='queued' AND i.quote IS NOT NULL""",
            (operation,),
        ).fetchone()
        if not eligible:
            raise ValueError("Expected a queued upgrade operation")
    with stores.connect("provider") as db:
        lock_operation(db, operation)
        if db.execute("SELECT 1 FROM captures WHERE operation=%s", (operation,)).fetchone():
            raise ValueError("Operation already captured")
        db.execute("INSERT INTO decline_requests VALUES (%s) ON CONFLICT DO NOTHING", (operation,))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run")
    parser.add_argument("operation", type=UUID)
    args = parser.parse_args()
    decline_next(Stores(args.run), args.operation)
