"""Specialist orchestration with deterministic validation at every handoff.

Local calls are the default. Optional published agents may recommend a draft,
never sign it or decide whether it can be sent.
"""
from hashlib import sha256
from contextlib import closing
from io import StringIO

from assurance_ledger.ledger.canonical import canonical_bytes, digest_json, parse_json
from . import document
from .document_routes import ROLES, validate

PROMPTS = {
    "lookup": "核对各 cell 的来源。输出 {\"cells\":[所有单元格键],\"conflict\":布尔值}。"
              "必须逐个覆盖，金额按单位归一后冲突或缺证时为 true。",
    "calculate": "按正文次序输出 {\"requests\":[[本期单元格键,上期单元格键],...]}。"
                 "仅含需要同比的句子。不得自行更换口径或年份。",
    "revise": "仅根据已核对原值和复算结果修改错误。输出 {\"summary\":\"完整修订正文\"}。"
              "每句使用“2024年度合并营业收入为100元，同比增长10.00%。”格式。"
              "保留科目顺序、公司、范围、年度和同比要求。不得加入新断言。"
}


def _shape(report):
    return [(s.get("cell"), s.get("previous")) for s in report["sentences"]]


def advise(draft, snapshot, invoke=None):
    """Pass an immutable evidence view through retrieval, calculation and revision."""
    trace = []

    def agent(role, inputs, local):
        task = {"role": role, "instruction": PROMPTS[role], "input": inputs}
        if invoke:
            execution, output = invoke(role, task)
        else:
            execution, output = None, local
        if not isinstance(output, dict) or set(output) != set(local):
            raise ValueError(f"{role} 输出契约不匹配")
        trace.append({"role": role, "execution": execution, "request": digest_json(task),
                      "response": digest_json(output), "mode": "agentarts" if invoke else "local"})
        return output

    _, conflicts = document.lookup_agent(draft, snapshot)
    answer = agent("lookup", {"sources": snapshot}, {"cells": sorted(snapshot), "conflict": bool(conflicts)})
    cells = answer["cells"]
    if (not isinstance(cells, list) or not all(isinstance(x, str) for x in cells)
            or sorted(cells) != sorted(snapshot) or type(answer["conflict"]) is not bool):
        raise ValueError("检索结果必须完整覆盖申报项")
    report = document.check(draft, snapshot)
    result = {"snapshot": snapshot, "report": report, "suggestion": None, "trace": trace}
    if conflicts or answer["conflict"]:
        result["halt"] = "来源缺失或冲突，停止生成修订建议"
        return result

    requests = [[now, prev] for now, prev in _shape(report) if prev]
    if any(k not in cells for k in document_keys(report)):
        result["halt"] = "正文存在未申报或未识别的单元格"
        return result
    plan = agent("calculate", {"draft": draft, "sources": snapshot, "cells": cells},
                 {"requests": requests})
    if plan["requests"] != requests:
        raise ValueError("复算请求与期间、科目或口径不符")
    suggestion = document.revision_agent(draft, snapshot, report)
    if not suggestion:
        return result
    proposal = agent("revise", {"draft": draft, "sources": snapshot, "requests": requests,
                                "findings": report["sentences"]}, {"summary": suggestion})
    text = proposal["summary"]
    revised = {**draft, "summary": text}
    rechecked = document.check(revised, snapshot)
    if rechecked["issues"] or _shape(rechecked) != _shape(report):
        raise ValueError("修订改变核查范围或未通过复算")
    result["suggestion"] = text
    return result


def document_keys(report):
    for sentence in report["sentences"]:
        yield sentence.get("cell")
        if "previous" in sentence:
            yield sentence["previous"]


def _events(body, media):
    if media == "application/json":
        yield parse_json(body)
        return
    if media != "text/event-stream":
        raise ValueError("工作流响应格式不支持")
    import json
    fields = []
    for line in StringIO(body, newline=None):
        if not line.startswith("data:"):
            continue
        fields.append(line[5:].strip())
        data = "\n".join(fields)
        if data in ("[DONE]", "end"):
            break
        try:
            event = parse_json(data)
        except json.JSONDecodeError:
            continue
        yield event
        fields.clear()
    if fields and "\n".join(fields) not in ("[DONE]", "end"):
        raise ValueError("事件流 JSON 截断")


def published(routes, credentials, client):
    """Create a caller for three explicitly configured, distinct published routes."""
    from .agentarts_iam import build_request
    validate(routes)

    def request(role, task):
        query = canonical_bytes(task).decode()
        return build_request({"invoke_url": routes[role], "invoke_auth": "IAM",
                              "invoke_method": "POST", "invoke_mode": "published",
                              "inputs": {"query": query}, "input_sha256": sha256(query.encode()).hexdigest()},
                             credentials)

    # Validate every destination before the first network call.
    for role in ROLES:
        request(role, {})
    seen = set()

    def invoke(role, task):
        with closing(client.send(request(role, task), stream=True, follow_redirects=False)) as response:
            response.raise_for_status()
            raw = bytearray()
            for chunk in response.iter_bytes(chunk_size=32768):
                raw.extend(chunk)
                if len(raw) > 2_000_000:
                    raise ValueError("回包过大")
            events = _events(raw.decode(), response.headers.get("content-type", "").split(";")[0].strip())
            finished = []
            for event in events:
                if not isinstance(event, dict) or event.get("event") in ("exception", "error"):
                    raise ValueError("角色执行异常")
                if event.get("event") == "workflow_finished":
                    finished.append(event["data"])
        if len(finished) != 1:
            raise ValueError("工作流未唯一结束")
        outcome = finished[0]
        status = outcome["status"]
        eid = outcome["execution_id"]
        if (status.get("desc") != "succeeded" or type(status.get("code")) is not int or status["code"] != 1
                or not isinstance(eid, str) or not eid or eid in seen):
            raise ValueError("工作流未成功或执行编号重复")
        seen.add(eid)
        return eid, parse_json(outcome["outputs"]["responseContent"])

    return invoke
