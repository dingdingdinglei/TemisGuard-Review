"""Offline, no network and no delivery. Run with the report PDF only."""
import argparse
from collections import Counter
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from assurance_ledger.ict import finance as f, gate


def check(condition, error):
    if not condition:
        raise ValueError(error)


def extract(pdf):
    from pypdf import PdfReader
    check(sha256(pdf.read_bytes()).hexdigest() == f.MIDEA_SHA256, "年报原件指纹不匹配")
    text = PdfReader(pdf).pages[160].extract_text()
    dense = re.sub(r"\s+", "", text)
    for s in ("160美的集团股份有限公司", "2023年度合并及公司利润表", "金额单位为人民币千元",
              "2023年度2022年度2023年度2022年度合并合并公司公司"):
        check(s in dense, "表头或页码不一致 "+s)
    cells = {}
    for metric, expected in f.MIDEA_ROWS.items():
        # Match the actual row and capture all four columns before choosing the two consolidated ones.
        prefix = {"净利润":"四、", "利润总额":"三、", "营业利润":"二、",
                  "营业收入":"其中：", "营业总收入":"一、"}[metric]
        matches = re.findall(re.escape(prefix) + r"\s*" + re.escape(metric) + r"(?:\s*(?:四|十八)\(\d+\),?)*"
                             + r"\s+([\d,]+)\s+([\d,]+)\s+([\d,]+)\s+([\d,]+)(?=\s|$)", text)
        check(len(matches) == 1, "行定位不唯一 "+metric)
        values = [s.replace(",", "") for s in matches[0]]
        check(tuple(values[:2]) == expected, "独立文本提取与登记金额不一致 "+metric)
        cells[metric] = values
    return cells


def cross_tests(cells):
    results = []
    for metric, values in cells.items():
        for i, period in enumerate(f.PERIODS):
            ref = f.query_report_table(f.MIDEA, metric, period, "合并")
            base = dict(company=f.MIDEA, metric=metric, period=period, consolidation_scope="合并",
                        unit="千元", value=values[i], source_citation=ref)
            def test(label, expected, **change):
                claim = {**base, **change}
                verdict = f.assess(claim)
                check(verdict["mark"] == expected, f"{metric} {period} {label}")
                results.append(dict(metric=metric, period=period, scenario=label,
                                    value=claim["value"], unit=claim["unit"], citation=claim["source_citation"],
                                    expected_mark=expected, actual_mark=verdict["mark"],
                                    gate=gate.gate_for("research@example.test", verdict["mark"])))
            test("原值", None)
            test("精确换算为亿元", None, unit="亿元", value=format(Decimal(values[i]) / 100000, "f"))
            test("同年错金额", "SOURCE_CONFLICT", value=str(int(values[i])+1))
            test("引用错年度", "SPEC_MISMATCH", source_citation=f.query_report_table(
                f.MIDEA, metric, f.PERIODS[1-i], "合并"))
            test("公司列冒充合并", "SOURCE_CONFLICT", value=values[i+2])
            test("千元错写为元", "SOURCE_CONFLICT", unit="元")
            test("缺引文", "NO_EVIDENCE", source_citation=None)
            test("串用茅台出处", "NO_EVIDENCE", source_citation=f.original_claim()["source_citation"])
    return results


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf",type=Path)
    cases=cross_tests(extract(parser.parse_args().pdf))
    check(len(cases)==80,"80 cases expected")
    print("PASS",len(cases),Counter(r["gate"] for r in cases))
