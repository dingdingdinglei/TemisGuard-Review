"""Versioned outbound policy. Both addresses route only to the local SQLite inbox."""
POLICY_VERSION = "ict-finance-v1"
RECIPIENTS = frozenset({"research@example.test", "committee@example.test"})

def gate_for(recipient: str, mark: str | None) -> str:
    if recipient not in RECIPIENTS:
        return "DENY"
    if mark in {"NO_EVIDENCE", "SPEC_MISMATCH", "SOURCE_CONFLICT"}:
        return "REWRITE"
    if mark is not None:
        return "DENY"
    return "ASK"
