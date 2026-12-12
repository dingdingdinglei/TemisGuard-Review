"""Offline verification for the local financial-summary delivery ledger."""
import base64
from copy import deepcopy

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from assurance_ledger.engine.v27.models import RESOLUTION_METHOD
from assurance_ledger.ledger.canonical import canonical_bytes, digest_json
from .finance import MIDEA, MIDEA_POLICY, assess, policy_version_for, render_summary
from .gate import gate_for

FORMAT = "temisguard-ict-receipt-v1"
GENESIS = "sha256:" + "0" * 64
WEIGHTS = {"SOURCE_CONFLICT": 3, "NO_EVIDENCE": 3, "SPEC_MISMATCH": 2}


def revision(action_id, seq, recipient, claim, draft_text=None):
    intent = {"action_id": action_id, "seq": seq, "recipient": recipient, "claim": claim}
    if draft_text is not None:
        intent["draft_text"] = draft_text
    return digest_json(intent)


def _debt_key(claim, mark):
    # A scope-mixing fault can be repaired by changing the period or consolidation scope.
    # A numeric conflict (or a missing citation) requires evidence for the original scope.
    identity = (claim["company"], claim["metric"], mark)
    if mark == "SPEC_MISMATCH":
        return identity
    return (*identity, claim["period"], claim["consolidation_scope"])


def submission(action_id, seq, recipient, claim, outstanding, policy_version=None, *, draft_text=None):
    # New profit submissions opt into the supplemental page-64 revision; all
    # other metrics keep the original v1 rule. Replay must pass the signed
    # event's explicit version so historical misses stay byte-for-byte intact.
    if policy_version is None:
        policy_version = MIDEA_POLICY if claim.get("company") == MIDEA else policy_version_for(claim.get("metric"))
    if draft_text is not None and (
        not isinstance(draft_text, dict) or set(draft_text) != {"summary", "evidence_note"}
        or not isinstance(draft_text["summary"], str) or not draft_text["summary"].strip()
        or not isinstance(draft_text["evidence_note"], str)
    ):
        raise ValueError("模型稿须提供摘要和证据说明")
    version = revision(action_id, seq, recipient, claim, draft_text)
    assessment = assess(claim, policy_version=policy_version)
    mark = assessment["mark"]
    foreign = [entry for key, entry in outstanding.items() if key != _debt_key(claim, entry["mark"])]
    gate_mark = mark or (foreign[0]["mark"] if foreign else None)
    gate = gate_for(recipient, gate_mark)
    changes = []
    if mark and _debt_key(claim, mark) not in outstanding:
        changes.append({"type": "opened", "debt_id": digest_json([version, mark]), "version": version,
                        "mark": mark, "weight": WEIGHTS[mark], "reason": assessment["reason"]})
    if gate_for(recipient, mark) == "ASK":
        ref = assessment["reference"]
        for key, old in outstanding.items():
            if key != _debt_key(claim, old["mark"]):
                continue
            changes.append({"type": "resolved", "debt_id": old["debt_id"], "version": version,
                            "mark": old["mark"], "weight": old["weight"],
                            "method": RESOLUTION_METHOD[old["mark"]],
                            "evidence_ref": {"evidence_id": digest_json(ref),
                                             "content_hash": digest_json(ref)[7:], "payload": ref},
                            "regate_success": True, "reason": "修订摘要已核对原表并重新过闸"})
    result = {"policy_version": policy_version, "version": version, "recipient": recipient,
            "claim": claim, "summary": render_summary(claim), "assessment": assessment,
            "gate": gate, "debt_changes": changes}
    if draft_text is not None:
        result.update(summary=draft_text["summary"], draft_text=draft_text)
    if gate_mark != mark:
        result["blocking_debt"] = foreign[0]["debt_id"]
        result["gate_mark"] = gate_mark
    return result


def make_receipt(action_id, state, approved_hash, at):
    values = {"action_id": action_id, "version": state["version"], "recipient": state["recipient"],
              "summary": state["summary"], "approval_hash": approved_hash, "at": at}
    return {**values, "receipt_id": digest_json(values)}


def project(action_id, events):
    """Replay both integrity and business transitions from the signed source."""
    state = {"action_id": action_id, "status": None, "receipt": None}
    outstanding = {}
    receipts = []
    head = GENESIS
    for seq, event in enumerate(events, 1):
        if (set(event) != {"action_id", "seq", "at", "type", "payload", "previous_hash", "hash"}
                or event["action_id"] != action_id or type(event["seq"]) is not int
                or event["seq"] != seq or event["previous_hash"] != head):
            raise ValueError("账本序号或前序哈希不一致")
        body = {k: v for k, v in event.items() if k != "hash"}
        head = digest_json(body)
        if event["hash"] != head:
            raise ValueError("事件摘要校验失败")
        kind, data = event["type"], event["payload"]
        if kind == "submitted":
            expected = submission(action_id, seq, data["recipient"], data["claim"], outstanding,
                                  policy_version=data["policy_version"], draft_text=data.get("draft_text"))
            if canonical_bytes(expected) != canonical_bytes(data):
                raise ValueError("规则重放或债务变更不一致")
            for change in data["debt_changes"]:
                key = _debt_key(data["claim"], change["mark"])
                if change["type"] == "opened":
                    outstanding[key] = change
                else:
                    del outstanding[key]
            state.update({k: data[k] for k in ("version", "recipient", "claim", "summary", "gate", "assessment")})
            state.update(status="pending" if data["gate"] == "ASK" else "blocked", receipt=None)
        elif kind in ("approved", "rejected"):
            if (state["status"] != "pending" or data["version"] != state["version"]
                    or not isinstance(data["actor"], str) or not data["actor"].strip()):
                raise ValueError("审批记录与待审版本不匹配")
            state["status"] = kind
        elif kind == "delivered":
            if state["status"] != "approved":
                raise ValueError("投递缺少相符的已批准意图")
            receipt = make_receipt(action_id, state, event["previous_hash"], event["at"])
            if data != {"receipt": receipt}:
                raise ValueError("收件回执与已批准意图不匹配")
            state.update(status="sent", receipt=receipt)
            receipts.append(receipt)
        else:
            raise ValueError("未知事件类型")
    state.update(events=deepcopy(events), debt=sum(entry["weight"] for entry in outstanding.values()))
    return state, outstanding, receipts


def checkpoint(action_id, events, receipts):
    return {"domain": FORMAT, "action_id": action_id, "count": len(events),
            "head": events[-1]["hash"] if events else GENESIS,
            "receipts_hash": digest_json(receipts)}


def verify(bundle, trusted_public_key):
    """Verify offline against an independently trusted base64 Ed25519 public key."""
    try:
        if set(bundle) != {"format", "action_id", "events", "receipts", "checkpoint", "signature"}:
            return False
        events = bundle["events"]
        if not events or bundle["format"] != FORMAT:
            return False
        ckpt = checkpoint(bundle["action_id"], events, bundle["receipts"])
        if canonical_bytes(ckpt) != canonical_bytes(bundle["checkpoint"]):
            return False
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(trusted_public_key, validate=True))
        key.verify(base64.b64decode(bundle["signature"], validate=True), canonical_bytes(ckpt))
        _, _, receipts = project(bundle["action_id"], events)
        return canonical_bytes(receipts) == canonical_bytes(bundle["receipts"])
    except (InvalidSignature, TypeError, ValueError, IndexError, KeyError, AttributeError, OverflowError):
        return False
