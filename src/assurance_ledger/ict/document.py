"""Replayable multi-claim policy. All decisions are pure functions of signed inputs."""
from fractions import Fraction
import re

from assurance_ledger.ledger.canonical import digest_json
from .disclosures import ALIASES, amount, cell_id, identity
from .gate import gate_for

POLICY = "ict-document-v1"
WRITERS = {"开发者", "平台管理员"}
REVIEWERS = {"值班人员", "平台管理员"}
AMOUNT = r"-?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
FACT = re.compile(
    rf"(?P<year>[0-9]{{4}})年(?:度)?(?:的)?(?P<scope>合并|母公司)(?:口径|利润表(?:显示|中)?[，,：:]?)?"
    rf"(?P<metric>[^，。；;]{{1,48}}?)(?:为|达|是|：|:)(?P<value>{AMOUNT})(?P<unit>亿元|万元|千元|元)"
    r"(?:[，,]同比(?:(?P<direction>增长|上升|增加|下降|减少|降低)(?P<rate>[0-9]{1,18}(?:\.[0-9]{1,2})?)%|(?P<flat>持平)))?"
)
DIRECTIONS = {"增长": "增长", "上升": "增长", "增加": "增长", "下降": "下降", "减少": "下降", "降低": "下降"}


def growth(current, previous):
    if previous <= 0:
        raise ValueError("上期数非正，不能按常规同比核验")
    delta = current - previous
    # Exact rational arithmetic until rounding to 0.01 percentage point.
    points = int(abs(delta) * 10000 / Fraction(previous) + Fraction(1, 2))
    direction = "增长" if delta > 0 else "下降" if delta < 0 else "持平"
    return direction, f"{points // 100}.{points % 100:02d}"


def declarations(draft):
    if not isinstance(draft, dict) or set(draft) != {"company", "summary", "claims"}:
        raise ValueError("需要公司、正文及申报的原表单元格")
    company, text, claims = draft["company"], draft["summary"], draft["claims"]
    if (not isinstance(company, str) or not 0 < len(company.strip()) <= 120 or
            not isinstance(text, str) or not 0 < len(text.strip()) <= 3000 or
            not isinstance(claims, list) or not 1 <= len(claims) <= 32):
        raise ValueError("正文限 3000 字，须申报 1–32 个原表单元格")
    keys = {}
    for claim in claims:
        if (not isinstance(claim, dict) or set(claim) != {"scope", "metric", "year"} or
                claim["scope"] not in ("合并", "母公司") or type(claim["year"]) is not int or
                not 1900 <= claim["year"] <= 2199 or not isinstance(claim["metric"], str) or
                not 0 < len(claim["metric"]) <= 48):
            raise ValueError("申报项必须有口径、科目和四位年度")
        key = cell_id(company, **claim)
        if key in keys:
            raise ValueError("重复申报同一单元格")
        keys[key] = claim
    return keys


def retrieve(draft, catalog):
    return {k: catalog.get(k, []) for k in declarations(draft)}


def lookup_agent(draft, snapshot):
    """Reconcile every registered source for each declared slot, without voting."""
    slots = declarations(draft)
    if slots.keys() != snapshot.keys():
        raise ValueError("来源快照与申报范围不匹配")
    values, issues = {}, []
    for key, slot in slots.items():
        refs = snapshot[key]
        if not refs:
            issues.append(f"{slot['year']} 年{slot['metric']}缺少来源")
            continue
        if (any(identity(r) != key for r in refs) or
                len({r["source"] for r in refs}) != len(refs)):
            raise ValueError("来源定位或唯一性不符")
        amounts = {amount(r["value"], r["unit"]) for r in refs}
        if len(amounts) != 1:
            issues.append(f"{slot['year']} 年{slot['metric']}多份披露金额冲突")
            continue
        values[key] = amounts.pop()
    return values, issues


def affected(edges, dirty):
    changed = set(dirty)
    while True:
        more = {node for node, parents in edges.items() if changed.intersection(parents)} - changed
        if not more:
            return sorted(changed.difference(dirty))
        changed.update(more)


def check(draft, snapshot):
    values, issues = lookup_agent(draft, snapshot)
    edges, used, results = {}, set(), []
    summary, company = draft["summary"].strip(), draft["company"]
    if summary.startswith(company):
        summary = summary[len(company):].lstrip(" ，,：:")
    parts = re.split(r"[。；;\n]+|[，,](?=\s*[0-9]{4}年)", summary.rstrip("。；;\n"))
    if not summary or len(parts) > 48:
        raise ValueError("正文须包含 1–48 条可定位的语句")
    for i, raw in enumerate(parts, 1):
        label = f"第{i}句"
        row = {"text": raw.strip(), "issues": [], "id": label}
        results.append(row)
        sentence = re.sub(r"[ \t\u3000]", "", raw).replace("％", "%")
        m = None if re.search(r"[0-9]\s+[0-9]", raw) else FACT.fullmatch(sentence)
        if not m:
            row["issues"].append("句式未覆盖或含额外断言，请拆句核对")
            continue
        metric = ALIASES.get(m["metric"], m["metric"])
        year, scope = int(m["year"]), m["scope"]
        key = cell_id(company, scope, metric, year)
        used.add(key)
        edges[label] = [key]
        row.update(metric=metric, year=year, scope=scope, cell=key)
        if key not in values:
            row["issues"].append("申报来源不可用" if key in snapshot else "正文金额未申报")
        else:
            try:
                if amount(m["value"], m["unit"]) != values[key]:
                    row["issues"].append("正文金额与原表不符")
            except ValueError as exc:
                row["issues"].append(str(exc))
        if m["direction"] or m["flat"]:
            previous = cell_id(company, scope, metric, year-1)
            used.add(previous)
            node = "同比/" + key
            edges[node] = [key, previous]
            edges[label].append(node)
            row["previous"] = previous
            if previous not in values or key not in values:
                row["issues"].append("同比须同时提供两期同口径原值")
                continue
            try:
                direction, rate = growth(values[key], values[previous])
            except ValueError as exc:
                row["issues"].append(str(exc))
                continue
            row["computed"] = direction if direction == "持平" else direction + rate + "%"
            if (DIRECTIONS.get(m["direction"], "持平") != direction or
                    Fraction(m["rate"] or "0") != Fraction(rate)):
                row["issues"].append("同比方向或增幅有误，应为" + row["computed"])
    missing = set(snapshot) - used
    if missing:
        issues.append(f"有 {len(missing)} 个申报项未与正文关联")
    for row in results:
        issues.extend(row["id"] + " · " + msg for msg in row["issues"])
    return {"sentences": results, "issues": issues, "edges": edges}


def revision_agent(draft, snapshot, report):
    """Suggest a complete replacement only when the exact set of facts is known."""
    if not report["issues"]:
        return None
    values, conflicts = lookup_agent(draft, snapshot)
    if conflicts:
        return None
    corrected = []
    for row in report["sentences"]:
        key = row.get("cell")
        if key not in values or ("previous" in row and "computed" not in row):
            return None
        ref = snapshot[key][0]
        sentence = f"{row['year']}年度{row['scope']}{row['metric']}为{ref['value']}{ref['unit']}"
        if "computed" in row:
            sentence += "，同比" + row["computed"]
        corrected.append(sentence)
    text = draft["company"] + "，" + "。".join(corrected) + "。"
    if len(text) <= 3000 and not check({**draft, "summary": text}, snapshot)["issues"]:
        return text
    return None


def submission(action, seq, draft, snapshot, recipient, author, role):
    if not isinstance(author, str) or not author.strip() or role not in WRITERS:
        raise ValueError("提交身份或角色无效")
    if not isinstance(recipient, str) or not 0 < len(recipient) <= 200:
        raise ValueError("收件地址无效")
    report = check(draft, snapshot)
    gate = gate_for(recipient, "SOURCE_CONFLICT" if report["issues"] else None)
    decision = {"author": author, "author_role": role, "recipient": recipient,
                "policy_version": POLICY, "draft": draft, "snapshot": snapshot, "report": report,
                "gate": gate, "summary": draft["summary"]}
    decision["version"] = digest_json([action, seq, decision])
    return decision


def invalidation(state, changed, source):
    relevant = sorted(set(changed) & state["snapshot"].keys())
    if not relevant:
        raise ValueError("没有关联变更")
    return {"version": state["version"], "source": source, "cells": relevant,
            "affected": affected(state["report"]["edges"], relevant)}


def replay(action, seq, data, state):
    if state["status"] is not None and state.get("author") != data["author"]:
        raise ValueError("提交者变更或混用了单项核查")
    expected = submission(action, seq, data["draft"], data["snapshot"], data["recipient"],
                          data["author"], data["author_role"])
    if digest_json(data) != digest_json(expected):
        raise ValueError("整稿规则重放不符")
    state.update(data, status="pending" if data["gate"] == "ASK" else "blocked",
                 receipt=None, invalidated=[], mode="document")


def validate_decision(state, data):
    if (data.get("actor") == state["author"] or data.get("role") not in REVIEWERS or
            data.get("policy_version") != POLICY or
            set(data) != {"actor", "role", "policy_version", "version"}):
        raise ValueError("需由独立审核角色对当前规则版本作出决定")
