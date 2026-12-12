"""Offline lookup against a pinned public report. Currency amounts are exact decimal strings."""
from copy import deepcopy
from decimal import Decimal, localcontext
import re

from .gate import POLICY_VERSION as LEGACY_POLICY_VERSION

COMPANY = "贵州茅台酒股份有限公司（600519）"
URL = "https://www.moutai.com.cn/mtgf/articleFileDir/2024-05/07/e7471b99e4e84c7e9dcf1e591174c08e.pdf"
PDF_SHA256 = "2125ff97a452ea79b0d784e2432f7d224b6aecc330b644b593477d69e22f4ed1"
VERSION = "2023年年度报告"
TABLE = "合并利润表"
PAGE = 63
SCOPE = "合并"
ORIGINAL = "真实原始数据"
INJECTED = "人为注入测试故障"
NEUTRAL_ORIGIN = "待核查业务输入"
UNSPECIFIED = "来源未标注"  # Preserve replay of already-signed cloud records.
ALLOWED_ORIGINS = frozenset({ORIGINAL, INJECTED, NEUTRAL_ORIGIN, UNSPECIFIED})
UNITS = {"元": 1, "万元": 10_000, "亿元": 100_000_000}
# Printed columns 2023年度 and 2022年度.
ROWS = {
    "营业收入": ("147693604994.14", "124099843771.99"),
    "营业成本": ("11867273851.78", "10093468616.63"),
    "销售费用": ("4648613585.82", "3297724190.94"),
    "管理费用": ("9729389252.31", "9012191073.63"),
    "研发费用": ("157371873.01", "135185680.40"),
    "税金及附加": ("22234175898.60", "18495818534.22"),
    "利息收入": ("2866725322.31", "3454115583.98"),
    "营业总收入": ("150560330316.45", "127553959355.97"),
}
# Page 64 continues the same consolidated income statement. Kept separate from
# ROWS so the frozen page-63 experiment fixture and its consumers stay intact.
PROFIT_METRIC = "营业利润"
PROFIT_PAGE = 64
SUPPLEMENTAL_ROWS = {PROFIT_METRIC: ("103708655208.38", "87879521782.39")}
SUPPLEMENTAL_PAGES = {PROFIT_METRIC: PROFIT_PAGE}
ALL_ROWS = {**ROWS, **SUPPLEMENTAL_ROWS}
ALL_PAGES = {**{metric: PAGE for metric in ROWS}, **SUPPLEMENTAL_PAGES}
PROFIT_POLICY_VERSION = "ict-finance-v2"
MIDEA_POLICY = "ict-midea-v1"
MIDEA = "美的集团股份有限公司（000333）"
MIDEA_URL = "https://static.cninfo.com.cn/finalpage/2024-03-28/1219429374.PDF"
MIDEA_SHA256 = "22f4915d91ada74a37eab8d074aef4c15420f3b1a8b5f5bd5777c00f97d58b86"
# Printed p.160 (PDF 161), first two numeric columns only, amounts in CNY thousands.
MIDEA_ROWS = {
    "营业总收入": ("373709804", "345708706"),
    "营业收入": ("372037280", "343917531"),
    "营业利润": ("40317441", "34763272"),
    "利润总额": ("40277163", "34955931"),
    "净利润": ("33745352", "29810231"),
}
MIDEA_UNITS = {**UNITS, "千元": 1000}
SUPPORTED_POLICY_VERSIONS = frozenset({LEGACY_POLICY_VERSION, PROFIT_POLICY_VERSION, MIDEA_POLICY})
PERIODS = ("2023年度", "2022年度")


def policy_version_for(metric):
    """Only the newly evidenced profit row changes policy; everything else stays v1."""
    return PROFIT_POLICY_VERSION if metric == PROFIT_METRIC else LEGACY_POLICY_VERSION


def _midea_ref(metric, period):
    if metric not in MIDEA_ROWS or period not in PERIODS:
        return None
    return {"url": MIDEA_URL, "version": VERSION, "pdf_sha256": MIDEA_SHA256,
            "page": 160, "table": "合并及公司利润表", "row": metric,
            "column": period + "合并", "original_value": MIDEA_ROWS[metric][PERIODS.index(period)],
            "unit": "千元"}


def converted_value(ref, unit):
    """Exact conversion independent of caller decimal precision."""
    with localcontext() as ctx:
        ctx.prec = 40
        return Decimal(ref["original_value"]) * MIDEA_UNITS[ref["unit"]] / MIDEA_UNITS[unit]


def _rows_for_policy(policy_version, metric):
    if policy_version not in SUPPORTED_POLICY_VERSIONS:
        raise ValueError("没有该历史策略版本的本地回放器")
    if policy_version == PROFIT_POLICY_VERSION:
        # The new revision exists solely to admit the page-64 profit row.
        if metric != PROFIT_METRIC:
            raise ValueError("新策略版本仅适用于营业利润")
        return ALL_ROWS, ALL_PAGES
    return ROWS, {name: PAGE for name in ROWS}


def _lookup(metric, period, rows, pages):
    if metric not in rows or period not in PERIODS:
        return None
    value = rows[metric][PERIODS.index(period)]
    return {"url": URL, "version": VERSION, "pdf_sha256": PDF_SHA256, "page": pages[metric],
            "table": TABLE, "row": metric, "column": period, "original_value": value, "unit": "元"}


def query_report_table(company: str, metric: str, period: str, consolidation_scope: str):
    if company == MIDEA and consolidation_scope == SCOPE:
        return _midea_ref(metric, period)
    if company != COMPANY or consolidation_scope != SCOPE:
        return None
    return _lookup(metric, period, ALL_ROWS, ALL_PAGES)


def original_claim(metric="营业收入", period=PERIODS[0]):
    citation = query_report_table(COMPANY, metric, period, SCOPE)
    if citation is None:
        raise ValueError("原表没有该指标或期间")
    return {"company": COMPANY, "metric": metric, "period": period, "unit": "元",
            "consolidation_scope": SCOPE, "value": citation["original_value"],
            "source_citation": citation, "data_origin": ORIGINAL}


def normalize_claim_origin(claim, *, force_neutral=False):
    """Fill a neutral data_origin when blind-test or business callers omit it."""
    if not isinstance(claim, dict):
        return claim
    if "data_origin" in claim and (not force_neutral or not isinstance(claim["data_origin"], str)
                                   or claim["data_origin"] not in ALLOWED_ORIGINS):
        return claim
    normalized = deepcopy(claim)
    normalized["data_origin"] = NEUTRAL_ORIGIN
    return normalized


def validate_claim(claim):
    required = {"company", "metric", "period", "unit", "consolidation_scope", "value", "source_citation"}
    if not isinstance(claim, dict) or not required <= claim.keys() <= required | {"data_origin"}:
        raise ValueError("需要完整的结构化断言；首版仅支持原表直取指标")
    for key in required - {"source_citation"}:
        if not isinstance(claim[key], str) or not (0 < len(claim[key]) <= 120):
            raise ValueError(f"无效字段 {key}")
    if "data_origin" in claim and (not isinstance(claim["data_origin"], str) or claim["data_origin"] not in ALLOWED_ORIGINS):
        raise ValueError("数据来源标记无效")
    if not re.fullmatch(r"-?[0-9]{1,16}(?:\.[0-9]{1,12})?", claim["value"]):
        raise ValueError("数值必须是十进制金额字符串")
    citation = claim["source_citation"]
    if citation is not None and not isinstance(citation, dict):
        raise ValueError("出处应为对象或 null")
    if isinstance(citation, dict):
        if set(citation) - {"url","version","pdf_sha256","page","table","row","column","original_value","unit"}:
            raise ValueError("出处字段无效")
        if any(type(v) not in (str, int) or len(str(v)) > 400 for v in citation.values()):
            raise ValueError("出处字段类型或长度无效")


def assess(claim, *, policy_version=None):
    validate_claim(claim)
    if policy_version is None:
        policy_version = MIDEA_POLICY if claim["company"] == MIDEA else policy_version_for(claim["metric"])
    if policy_version == MIDEA_POLICY:
        if claim["company"] != MIDEA:
            raise ValueError("美的年报策略不能跨公司使用")
        company, rows, units = MIDEA, MIDEA_ROWS, MIDEA_UNITS
        ref = _midea_ref(claim["metric"], claim["period"]) if claim["consolidation_scope"] == SCOPE else None
    else:
        # Explicit legacy versions must still replay out-of-corpus claims as misses.
        company, units = COMPANY, UNITS
        rows, pages = _rows_for_policy(policy_version, claim["metric"])
        ref = (_lookup(claim["metric"], claim["period"], rows, pages)
               if claim["company"] == company and claim["consolidation_scope"] == SCOPE else None)
    def finding(mark, reason):
        return {"mark": mark, "reason": reason, "reference": ref}
    if claim["company"] != company or claim["metric"] not in rows:
        return finding("NO_EVIDENCE", "固定语料中没有支持此公司或指标的行")
    if ref is None or claim["unit"] not in units:
        return finding("SPEC_MISMATCH", "期间、统计范围或单位与原表不可比")
    cited = claim["source_citation"]
    if not cited:
        return finding("NO_EVIDENCE", "缺少财报原页及行列定位")
    if cited != ref:
        if company == MIDEA and cited.get("pdf_sha256") != MIDEA_SHA256:
            return finding("NO_EVIDENCE", "引文不属于已核对的美的年报")
        if cited.get("column") != ref["column"] and (company == MIDEA or cited.get("column") in PERIODS):
            return finding("SPEC_MISMATCH", "断言期间与所引原表列不一致")
        return finding("NO_EVIDENCE", "给出的出处与固定原件的页码、表格、行列或原值不符")
    if Decimal(claim["value"]) != converted_value(ref, claim["unit"]):
        return finding("SOURCE_CONFLICT", "同口径换算后与原表数值不一致")
    return finding(None, "原表定位和数值均已核对")


def render_summary(claim):
    validate_claim(claim)
    return (f'{claim["company"]}{claim["period"]}（{claim["consolidation_scope"]}）'
            f'{claim["metric"]}为 {claim["value"]} {claim["unit"]}。')


def samples():
    good = original_claim()
    def change(**changes):
        return dict(deepcopy(good), data_origin=INJECTED, **changes)
    return {"原表": good, "同口径数字冲突": change(value="147693604995.14"),
            "等值单位换算": dict(deepcopy(good), value="1476.9360499414", unit="亿元"),
            "期间混写": change(period="2023年第四季度"), "缺引用可补证": change(source_citation=None),
            "原表无依据": change(metric="预测营业收入", source_citation=None)}
