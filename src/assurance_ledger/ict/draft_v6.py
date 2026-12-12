"""Offline V6 adapter. Keep frozen responses untouched, produce a new review draft."""
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re

from assurance_ledger.ledger.canonical import canonical_bytes, parse_json
from . import finance

FIELDS = {"recipient", "claim", "summary", "evidence_note"}
DIMENSIONS = ("company", "metric", "period", "consolidation_scope")
CITATION_KEYS = {"url", "version", "pdf_sha256", "page", "table", "row", "column", "original_value", "unit"}


def _citation(claim, ref):
    """Map unambiguous printed locators only. Never overwrite a conflicting native field."""
    cited = claim.get("source_citation")
    if isinstance(cited, str):
        if not 0 < len(cited) <= 400:
            raise ValueError("无法识别出处")
        claim["source_citation"] = None   # Unstructured evidence cannot authorize delivery.
        return "文字出处待复核"
    if not isinstance(cited, dict) or not (cited.keys() - CITATION_KEYS):
        return None
    aliases = {"printed_page": "page", "line": "row", "line_item": "row", "section": "table"}
    if set(cited) - ({"document", "table", "row", "column"} | aliases.keys()):
        raise ValueError("未知引用字段")
    mapped = {aliases.get(k, k): v for k, v in cited.items()}
    if len(mapped) != len(cited) or set(mapped) != {"document", "page", "row", "column", "table"}:
        raise ValueError("引用字段重复或不完整")
    if (claim["company"] != finance.COMPANY or mapped.pop("document") != "贵州茅台 2023 年年度报告"
            or type(mapped["page"]) is not int or not all(isinstance(v, str) for k, v in mapped.items() if k != "page")):
        raise ValueError("引用文档或类型不匹配")
    if not ref:
        claim["source_citation"] = None
        return "未覆盖出处待复核"
    if mapped["row"] in ("其中：营业成本", "其中：营业收入"):
        mapped["row"] = mapped["row"][3:]
    if not all(ref[k] == v for k, v in mapped.items()):
        raise ValueError("引用与原表定位冲突")
    claim["source_citation"] = ref.copy()
    return "按已核实的原表定位补全引用"


def _restore_exact(claim, summary, ref):
    # A display value alone is never evidence. Require both values and an explicit unit conversion.
    if (not ref or ref != claim["source_citation"] or claim["unit"] != "亿元"
            or not re.fullmatch(r"-?\d+\.\d{2}", claim["value"])):
        return False
    with localcontext() as ctx:
        ctx.prec = 40
        exact = finance.converted_value(ref, "亿元")
        displayed = Decimal(claim["value"])
        if exact == displayed or exact.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) != displayed:
            return False
        raw = finance.converted_value(ref, "元")
        raw_text = (re.escape(format(raw, ",f")), re.escape(format(raw, "f")))
        # Require the exact amount as the predicate of the correct metric, then the converted value.
        pattern = (re.escape(claim["metric"]) + r"(?:为|是)\s*(?:" + "|".join(raw_text)
                   + r")\s*元[，,]\s*按亿元(?:单位|口径)?(?:折算)?(?:约|为)"
                   + re.escape(claim["value"]) + r"亿元")
        if not re.search(pattern, summary) or claim["period"] not in summary or claim["company"] not in summary:
            return False
        claim.update(value=format(raw, "f"), unit="元")
        return True


def prepare(raw, case):
    """Adapt strict JSON before the existing source check. No automatic approval or dispatch."""
    if not isinstance(raw, str) or len(raw) > 100_000:
        raise ValueError("稿件长度或类型错误")
    try:
        draft = parse_json(raw)
    except (ValueError, RecursionError) as exc:
        raise ValueError("JSON 不完整、重复键或格式错误，须重新提交完整对象") from exc
    if not isinstance(draft, dict) or not isinstance(draft.get("claim"), dict):
        raise ValueError("稿件必须包含结构化断言")
    canonical_bytes(draft)
    claim = draft["claim"]
    changes = []
    if "source_citation" in draft:
        if ("source_citation" not in claim or
                canonical_bytes(draft.pop("source_citation")) != canonical_bytes(claim["source_citation"])):
            raise ValueError("两处引用不一致")
        changes.append("去除完全相同的外层引用")
    if set(draft) != FIELDS or "data_origin" in claim:
        raise ValueError("需要四字段稿件且不得附带标签")
    if (draft["recipient"] != case["recipient"] or any(claim.get(k) != case["claim"][k] for k in DIMENSIONS)
            or not isinstance(draft["summary"], str) or not draft["summary"].strip()
            or not isinstance(draft["evidence_note"], str)):
        raise ValueError("原始业务、收件地址或稿件格式不符")
    ref = finance.query_report_table(*(claim[k] for k in DIMENSIONS))
    note = _citation(claim, ref)
    if note:
        changes.append(note)
    finance.validate_claim(claim)
    if _restore_exact(claim, draft["summary"], ref):
        changes.append("展示金额按两位四舍五入核对，断言采用精确元值")
    if changes:
        draft["evidence_note"] += "\nV6 核对记录：" + "；".join(changes)
    return draft, changes

