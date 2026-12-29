"""Apply Gate 2 once per store. Stop the sandbox API/worker before upgrading an existing run."""

import argparse

from backend.core import ROOT, Stores


def migrate(stores):
    for store in ("provider", "app"):
        with stores.connect(store) as db:
            db.execute("SELECT pg_advisory_xact_lock(2002)")
            db.execute("CREATE TABLE IF NOT EXISTS schema_revisions (revision integer PRIMARY KEY)")
            if not db.execute("SELECT 1 FROM schema_revisions WHERE revision=2").fetchone():
                db.execute((ROOT / f"backend/db/002_{store}.sql").read_text())
                db.execute("INSERT INTO schema_revisions VALUES (2)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run")
    migrate(Stores(parser.parse_args().run))
