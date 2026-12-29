"""Initialize a new disposable pair. Refuse an existing run, never reset it."""

import argparse

from psycopg import sql

from backend.core import ROOT, Stores
from demo.migrate import migrate


def provision(stores, *, gate1_only=False):
    with stores.connect(admin=True) as db:
        # Serialize provisioning a given run.
        db.execute("SELECT pg_advisory_lock(hashtext(%s))", (stores.run,))
        names = [f"g1_{stores.run}_{store}" for store in ("app", "provider")]
        if db.execute("SELECT 1 FROM pg_database WHERE datname=ANY(%s)", (names,)).fetchone():
            raise ValueError("Run exists. Choose a new run name.")
        for name in names:
            db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    for store in ("app", "provider"):
        with stores.connect(store) as db:
            db.execute((ROOT / f"backend/db/001_{store}.sql").read_text())
    with stores.connect() as db:
        db.execute("INSERT INTO workspaces(id) VALUES ('alpha'),('beta')")
        for ws, actors in {"alpha": ["alice", "amy", "ada", "ann"], "beta": ["bob", "ben"]}.items():
            for i, actor in enumerate(actors):
                db.execute(
                    "INSERT INTO members VALUES (%s,%s,%s)", (ws, actor, "owner" if i == 0 else "member")
                )

    if not gate1_only:
        migrate(stores)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run")
    provision(Stores(parser.parse_args().run))
