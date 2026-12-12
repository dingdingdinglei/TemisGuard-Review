"""Shared boundary for browser submissions and the trusted, local stdio client."""
from contextlib import closing
from pathlib import Path
import re
import sqlite3

from .finance import validate_claim
from .workflow import Workflow


class ReviewService:
    def __init__(self, directory: Path):
        self.workflow = Workflow(directory)
        self.owners = Path(directory) / "ownership.sqlite3"
        with closing(sqlite3.connect(self.owners)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS owners (action TEXT PRIMARY KEY, owner TEXT NOT NULL)")
            db.commit()

    def owner(self, action_id):
        with closing(sqlite3.connect(self.owners)) as db:
            row = db.execute("SELECT owner FROM owners WHERE action=?", (action_id,)).fetchone()
        if not row:
            raise KeyError(action_id)
        return row[0]

    def decide(self, action_id, version, approve, reviewer):
        if self.owner(action_id) == reviewer:
            raise PermissionError("须由另一账号审核")
        return self.workflow.decide(action_id, version, approve, reviewer)

    def submit(self, action_id, recipient, claim, owner, *, policy_version=None, draft_text=None):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", action_id):
            raise ValueError("动作编号仅限 1–80 位字母、数字、横线和下划线")
        if not isinstance(recipient, str) or not 0 < len(recipient) <= 200:
            raise ValueError("收件人无效")
        validate_claim(claim)
        with closing(sqlite3.connect(self.owners, timeout=20)) as db, db:
            db.execute("INSERT OR IGNORE INTO owners VALUES (?,?)", (action_id, owner))
            current = db.execute("SELECT owner FROM owners WHERE action=?", (action_id,)).fetchone()
            if current[0] != owner:
                raise PermissionError("此动作属于其他提交者")
        # Persist ownership before creating the action in the separate ledger.
        # Interrupted submissions can be retried only by the same owner.
        return self.workflow.submit(action_id, recipient, claim, policy_version=policy_version, draft_text=draft_text)
