"""Durable local approval workflow. Each SQLite transaction seals its own event head."""
import base64
from contextlib import closing, contextmanager
from copy import deepcopy
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from assurance_ledger.ledger.canonical import canonical_bytes, digest_json, parse_json, utc_iso
from . import audit
from .finance import MIDEA, MIDEA_POLICY, policy_version_for, validate_claim


class Workflow:
    def __init__(self, directory: Path):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        self.database = directory / "ict.sqlite3"
        with closing(sqlite3.connect(self.database, timeout=30)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS events(
                    action TEXT NOT NULL, seq INTEGER NOT NULL, body TEXT NOT NULL,
                    PRIMARY KEY(action,seq));
                CREATE TABLE IF NOT EXISTS inbox(
                    action TEXT NOT NULL, version TEXT NOT NULL, seq INTEGER NOT NULL, body TEXT NOT NULL,
                    PRIMARY KEY(action,version), UNIQUE(action,seq));
                CREATE TABLE IF NOT EXISTS checkpoints(
                    action TEXT PRIMARY KEY, body TEXT NOT NULL, signature TEXT NOT NULL);
            """)
            # Serializes first-run key creation across API and MCP processes.
            db.execute("BEGIN IMMEDIATE")
            path = directory / "ict-signing.key"
            if not path.exists():
                if db.execute("SELECT 1 FROM checkpoints LIMIT 1").fetchone():
                    raise ValueError("已有签名账本但缺少原签名密钥")
                key = Ed25519PrivateKey.generate()
                with NamedTemporaryFile(dir=directory, delete=False) as temp:
                    temp.write(key.private_bytes_raw())
                    temp.flush()
                    os.fsync(temp.fileno())
                os.replace(temp.name, path)
            self._key = Ed25519PrivateKey.from_private_bytes(path.read_bytes())
            self.public_key = base64.b64encode(self._key.public_key().public_bytes_raw()).decode("ascii")
            db.commit()

    @contextmanager
    def _transaction(self, write=False):
        with closing(sqlite3.connect(self.database, timeout=30)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def _read(self, db, action_id):
        events = [parse_json(r[0]) for r in db.execute(
            "SELECT body FROM events WHERE action=? ORDER BY seq", (action_id,))]
        receipts = [parse_json(r[0]) for r in db.execute(
            "SELECT body FROM inbox WHERE action=? ORDER BY seq", (action_id,))]
        row = db.execute("SELECT body,signature FROM checkpoints WHERE action=?", (action_id,)).fetchone()
        if row is None and not events and not receipts:
            return None
        if row is None:
            raise ValueError("缺少签名检查点")
        bundle = {"format": audit.FORMAT, "action_id": action_id, "events": events, "receipts": receipts,
                  "checkpoint": parse_json(row[0]), "signature": row[1]}
        if not audit.verify(bundle, self.public_key):
            raise ValueError("账本或模拟收件箱核验失败")
        return bundle

    def _append(self, db, action_id, events, receipts, kind, payload, at=None):
        body = {"action_id": action_id, "seq": len(events) + 1, "at": at or utc_iso(), "type": kind,
                "payload": payload, "previous_hash": events[-1]["hash"] if events else audit.GENESIS}
        event = {**body, "hash": digest_json(body)}
        db.execute("INSERT INTO events VALUES (?,?,?)",
                   (action_id, event["seq"], canonical_bytes(event).decode()))
        events.append(event)
        ckpt = audit.checkpoint(action_id, events, receipts)
        signature = base64.b64encode(self._key.sign(canonical_bytes(ckpt))).decode("ascii")
        db.execute("INSERT OR REPLACE INTO checkpoints VALUES (?,?,?)",
                   (action_id, canonical_bytes(ckpt).decode(), signature))

    def submit(self, action_id: str, recipient: str, claim: dict, *, policy_version=None, draft_text=None):
        if not isinstance(action_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", action_id):
            raise ValueError("动作编号无效")
        if not isinstance(recipient, str) or not 0 < len(recipient) <= 200:
            raise ValueError("收件人无效")
        claim = deepcopy(claim)
        draft_text = deepcopy(draft_text)
        validate_claim(claim)
        with self._transaction(write=True) as db:
            old = self._read(db, action_id)
            events = old["events"] if old else []
            receipts = old["receipts"] if old else []
            state, outstanding, _ = audit.project(action_id, events)
            if policy_version is None:
                policy_version = MIDEA_POLICY if claim.get("company") == MIDEA else policy_version_for(claim["metric"])
            last_submission = next((event["payload"] for event in reversed(events)
                                    if event["type"] == "submitted"), None)
            if (last_submission and last_submission["policy_version"] == policy_version
                    and last_submission.get("draft_text") == draft_text
                    and state["recipient"] == recipient and canonical_bytes(state["claim"]) == canonical_bytes(claim)):
                return state
            data = audit.submission(action_id, len(events) + 1, recipient, claim, outstanding,
                                    policy_version=policy_version, draft_text=draft_text)
            self._append(db, action_id, events, receipts, "submitted", data)
            return audit.project(action_id, events)[0]

    def decide(self, action_id: str, version: str, approve: bool, actor: str):
        if not isinstance(actor, str) or not actor.strip() or len(actor) > 200 or type(approve) is not bool:
            raise ValueError("审批人或决定无效")
        # The signed approval commits before delivery. A crash in between can be resumed by retry.
        with self._transaction(write=True) as db:
            bundle = self._read(db, action_id)
            if bundle is None:
                raise KeyError(action_id)
            events, receipts = bundle["events"], bundle["receipts"]
            state = audit.project(action_id, events)[0]
            self._same_version(state, version)
            if (approve and state["status"] == "sent") or (not approve and state["status"] == "rejected"):
                return state
            if state["status"] == "pending":
                kind = "approved" if approve else "rejected"
                self._append(db, action_id, events, receipts, kind, {"version": version, "actor": actor})
                if not approve:
                    return audit.project(action_id, events)[0]
            elif not (approve and state["status"] == "approved"):
                raise ValueError("当前状态不允许此审批操作")
        return self._deliver(action_id, version)

    @staticmethod
    def _same_version(state, version):
        if state["version"] != version:
            raise ValueError("摘要版本或收件人已变更，须重新审核")

    def _deliver(self, action_id, version):
        with self._transaction(write=True) as db:
            bundle = self._read(db, action_id)
            events, receipts = bundle["events"], bundle["receipts"]
            state = audit.project(action_id, events)[0]
            self._same_version(state, version)
            if state["status"] == "sent":
                return state
            if state["status"] != "approved":
                raise ValueError("缺少已提交的有效批准")
            at = utc_iso()
            receipt = audit.make_receipt(action_id, state, events[-1]["hash"], at)
            db.execute("INSERT INTO inbox VALUES (?,?,?,?)",
                       (action_id, version, len(events) + 1, canonical_bytes(receipt).decode()))
            receipts.append(receipt)
            self._append(db, action_id, events, receipts, "delivered", {"receipt": receipt}, at)
            return audit.project(action_id, events)[0]

    def export(self, action_id):
        with self._transaction() as db:
            bundle = self._read(db, action_id)
            if bundle is None:
                raise KeyError(action_id)
            return bundle

    def state(self, action_id):
        return audit.project(action_id, self.export(action_id)["events"])[0]
