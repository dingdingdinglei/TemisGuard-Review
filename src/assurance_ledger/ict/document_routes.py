"""Read-only routing checks for the three new document workflows. No IAM or HTTP."""
from pathlib import Path
import re
from urllib.parse import urlsplit

from assurance_ledger.ledger.canonical import read_json

ROLES = ("lookup", "calculate", "revise")
RUNTIMES = {role: "temisguard-doc-" + role for role in ROLES}
DEFAULT_ROUTES = Path(__file__).resolve().parents[3] / "deploy/ict/document-roles/routes.json"


def validate(routes, *, require_all=True):
    if not isinstance(routes, dict) or set(routes) != set(ROLES):
        raise ValueError("路由须完整且仅包含 lookup、calculate、revise")
    pending = []
    for role in ROLES:
        url = routes[role]
        if url is None:
            pending.append(role)
            continue
        if not isinstance(url, str) or not re.fullmatch(
            r"https://defaultgw-[a-z0-9]+\.cn-southwest-2\.huaweicloud-agentarts\.com"
            + "/runtimes/" + RUNTIMES[role] + "/invocations", url
        ):
            raise ValueError(f"{role} 仅允许贵阳一独立运行时 {RUNTIMES[role]} 的正式地址")
    if pending and require_all:
        raise ValueError("尚缺经核对的发布地址 " + "、".join(pending))
    return pending


def inspect(path=DEFAULT_ROUTES):
    routes = read_json(path)
    pending = validate(routes, require_all=False)
    return {
        "scope": "仅校验本地映射，不验证云端状态和可执行性",
        "roles": [
            {"role": role, "runtime": RUNTIMES[role], "configured": role not in pending,
             "path": urlsplit(routes[role]).path if role not in pending else None}
            for role in ROLES
        ],
        "configured_count": len(ROLES) - len(pending),
        "missing": pending,
        "outbound_requests": 0,
    }
