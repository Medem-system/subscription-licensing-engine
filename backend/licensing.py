from .core import audit, reject


def grant(db, workspace, now):
    return db.execute(
        """SELECT l.*, p.scheduling FROM licenses l JOIN plans p ON p.version=l.plan
                         WHERE l.workspace=%s AND l.starts<=%s AND l.ends>%s""",
        (workspace, now, now),
    ).fetchone()


def access(db, workspace, actor, capability, now):
    if capability not in ("reports", "edit_report", "export_csv", "schedule_reports"):
        reject(422, "unknown_capability")
    active = grant(db, workspace, now)
    if not active:
        return {"allowed": False, "reason": "no_current_paid_grant"}
    seated = db.execute(
        "SELECT 1 FROM seats WHERE workspace=%s AND actor=%s", (workspace, actor)
    ).fetchone()
    if not seated and capability != "reports":
        return {"allowed": False, "reason": "read_only_seat"}
    allowed = capability != "schedule_reports" or active["scheduling"]
    return {
        "allowed": allowed,
        "reason": "included" if allowed else "plan_excludes_feature",
        "offer_version": active["plan"],
        "valid_until": active["ends"],
    }


def replace_seats(db, workspace, actor, actors, revision, now):
    current = db.execute("SELECT revision FROM workspaces WHERE id=%s", (workspace,)).fetchone()[
        "revision"
    ]
    if current != revision:
        reject(412, "revision_changed")
    active = grant(db, workspace, now)
    if not active:
        reject(409, "no_current_paid_grant")
    if len(actors) > active["cap"]:
        reject(409, "seat_limit")
    if actor not in actors or len(set(actors)) != len(actors):
        reject(422, "invalid_roster")
    eligible = db.execute(
        "SELECT actor FROM members WHERE workspace=%s AND actor=ANY(%s)", (workspace, actors)
    ).fetchall()
    if len(eligible) != len(actors):
        reject(422, "ineligible_member")
    db.execute("DELETE FROM seats WHERE workspace=%s", (workspace,))
    for slot, selected in enumerate(actors, 1):
        db.execute("INSERT INTO seats VALUES (%s,%s,%s,%s)", (workspace, selected, slot, active["cap"]))
    db.execute("UPDATE workspaces SET revision=revision+1 WHERE id=%s", (workspace,))
    audit(db, workspace, actor, "roster_replaced", revision + 1, now)
    return {"active_member_ids": actors, "revision": revision + 1}
