"""Replay the redacted Dec 13 evidence through the original role contracts, without HTTP."""
import argparse
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pypdf import PdfReader
from assurance_ledger.ict import document, document_agents
from assurance_ledger.ict.document_routes import ROLES
from assurance_ledger.ledger.canonical import canonical_bytes, read_json


def require(ok, message):
    if not ok:
        raise ValueError("三角色回放未通过 / " + message)


def digest(data):
    return sha256(data).hexdigest()


def replay(pdf):
    evidence_dir = ROOT / "examples/document-roles"
    data = read_json(evidence_dir / "recorded_case.json")
    calls = data["calls"]
    require(tuple(c["role"] for c in calls) == ROLES, "节点顺序")
    require(all(data[k] is False for k in ("submitted", "approved", "delivered")), "审批范围")
    for field in ("workflow_sha256", "execution_sha256", "raw_body_sha256"):
        hashes = {c[field] for c in calls}
        require(len(hashes) == 3 and all(re.fullmatch("[0-9a-f]{64}", h) for h in hashes), field)
    pdf = Path(pdf)
    snapshot = data["snapshot"]
    refs = [rows[0] for rows in snapshot.values() if len(rows) == 1]
    require(len(refs) == len(snapshot) == 2 and all(
        row["page"] == 63 and row["metric"] == "营业收入" and row["scope"] == "合并"
        and row["unit"] == "元" and row["fingerprint"] == digest(pdf.read_bytes())
        for row in refs), "原表定位")
    table = PdfReader(pdf).pages[62].extract_text()
    match = re.search(r"其中[：:]\s*营业收入\s+40\s+([\d,]+\.\d\d)\s+([\d,]+\.\d\d)", table)
    require(match is not None, "第 63 页营业收入行")
    current, prior = (Decimal(x.replace(",", "")) for x in match.groups())
    require({r["year"]: Decimal(r["value"]) for r in refs} == {2023: current, 2022: prior}, "两期原值")
    pct = ((current - prior) * 100 / prior).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    require(pct == Decimal("19.01"), "同比")
    seen = []

    def recorded(role, task):
        c = calls[len(seen)]
        require(role == c["role"] and c["http_status"] == 200 and c["status"] == "succeeded", role)
        prompt = evidence_dir / "prompts" / (role + ".txt")
        require(digest(prompt.read_bytes()) == c["system_prompt_sha256"], "系统提示词")
        require(digest(canonical_bytes(task)) == c["request_sha256"], "业务输入")
        require(digest(canonical_bytes(c["result"])) == c["output_sha256"], "角色输出")
        seen.append(role)
        return c["execution_sha256"], c["result"]

    sample = data["sample"]
    review = document_agents.advise(sample, snapshot, recorded)
    require(tuple(seen) == ROLES and review["report"]["issues"] == data["issues_before"]
            and len(data["issues_before"]) == 1, "原稿及调用次序")
    candidate = data["candidate"]
    require(candidate == {**sample, "summary": review["suggestion"]} and
            "下降19.01%" in sample["summary"] and candidate["summary"] ==
            sample["summary"].replace("下降19.01%", "增长19.01%"), "只纠正方向")
    require(document.check(candidate, snapshot)["issues"] == data["issues_after"] == [], "候选复核")
    totals = {k: Decimal(0) for k in ("list", "due", "cash")}
    windows = set()
    for c in calls:
        start, end = (datetime.fromisoformat(c[k]) for k in ("node_begin", "node_end"))
        require(end-start == timedelta(milliseconds=c["cloud_elapsed_ms"]) and end > start, "云端耗时")
        bill = c["billing"]
        windows.add(bill["window"])
        for t in (start, end):
            window = t.replace(minute=t.minute//5*5, second=0).strftime("%Y/%m/%d %H:%M:%S GMT+08:00")
            require(window == bill["window"], "计费窗口")
        rows = bill["rows"]
        require(len(rows) == 2 and {r["category"] for r in rows} == {"input", "output"}, "费用行")
        for row in rows:
            require(Decimal(row["rate"]) * row["tokens_from_rate"] / 1000 == Decimal(row["list"]), "费用换算")
        for k in totals:
            subtotal = sum(Decimal(row[k]) for row in rows)
            require(subtotal == Decimal(bill[k]), "节点费用")
            totals[k] += subtotal
    require(len(windows) == 3 and all(totals[k] == Decimal(data["totals_cny"][k]) for k in totals), "合计")
    require(sum(c["cloud_elapsed_ms"] for c in calls) == data["total_cloud_ms"] == 3953 and
            sum(Decimal(str(c["round_trip_s"])) for c in calls) == Decimal(str(data["total_round_trip_s"])), "计时")
    print("PASS 1 separate case / 3 recorded outputs / +19.01% / 3953 ms / list CNY",
          totals["list"], "/ cash at snapshot", totals["cash"], "/ candidate only")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path, help="original Kweichow Moutai 2023 annual report")
    replay(parser.parse_args().pdf)
