import calendar
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from fastapi import HTTPException
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[1]


def utc_now():
    return datetime.now(UTC)


def boundary(anchor: datetime, months: int) -> datetime:
    """Always calculate from the original UTC acceptance instant."""
    if anchor.tzinfo is None or months < 1:
        raise ValueError("An aware timestamp and positive month count are required")
    anchor = anchor.astimezone(UTC)
    year, month = divmod(anchor.year * 12 + anchor.month - 1 + months, 12)
    month += 1
    day = min(anchor.day, calendar.monthrange(year, month)[1])
    return anchor.replace(year=year, month=month, day=day)


@dataclass(frozen=True)
class Stores:
    run: str

    def __post_init__(self):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,32}", self.run):
            raise ValueError("Invalid local run name")

    def connect(self, store="app", *, admin=False):
        if store not in ("app", "provider"):
            raise ValueError("Unknown store")
        runtime = os.environ.get("BILLING_PG_DIR", ".local")
        if runtime not in (".local", "runtime.nosync"):
            raise ValueError("Unsupported project cluster directory")
        return psycopg.connect(
            host=str(ROOT / runtime / "socket"),
            port=55463,
            user="sandbox",
            dbname="postgres" if admin else f"g1_{self.run}_{store}",
            autocommit=admin,
            row_factory=dict_row,
            options="-c timezone=UTC",
        )


def reject(status, code):
    raise HTTPException(status, code)


def audit(db, workspace, actor, action, ref, now):
    db.execute(
        "INSERT INTO audit(workspace,actor,action,ref,recorded_at) VALUES (%s,%s,%s,%s,%s)",
        (workspace, actor, action, str(ref), now),
    )
