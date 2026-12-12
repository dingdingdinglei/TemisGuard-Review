import json
from decimal import localcontext

import pytest

from assurance_ledger.ict import audit, draft_v6, finance as f, gate
from assurance_ledger.ict.guarded_draft import exact_repair
from assurance_ledger.ict.service import ReviewService


def sample():
    claim = f.original_claim("研发费用")
    claim.pop("data_origin")
    return {"recipient": "research@example.test", "claim": dict(claim, value="1.57", unit="亿元"),
            "summary": f"{f.COMPANY}2023年度研发费用为157,371,873.01元，按亿元口径约1.57亿元。",
            "evidence_note": "核验"}


def prepare(d):
    return draft_v6.prepare(json.dumps(d), sample())


def test_rounding_is_separate_and_strict():
    d = sample()
    assert f.assess(d["claim"])["mark"] == "SOURCE_CONFLICT"
    with localcontext() as ctx:
        ctx.prec = 5
        normalized, changes = prepare(d)
        assert changes and normalized["claim"]["value"] == "157371873.01"
        assert f.assess(normalized["claim"])["mark"] is None
    assert normalized["summary"] == d["summary"]
    assert prepare(normalized) == (normalized, [])


@pytest.mark.parametrize("key,val", [("value","1.58"),("value","1.570"),("unit","万元")])
def test_no_relaxed_tolerance(key,val):
    d=sample()
    d["claim"][key]=val
    out,_=prepare(d)
    assert f.assess(out["claim"])["mark"] == "SOURCE_CONFLICT"


@pytest.mark.parametrize("kind", ["missing","wrong_year","wrong_source","changed_value"])
def test_wrong_reference_or_summary_remains_blocked(kind):
    d=sample()
    if kind=="missing":
        d["claim"]["source_citation"]=None
    elif kind=="wrong_year":
        d["claim"]["source_citation"]["column"]="2022年度"
    elif kind=="wrong_source":
        d["claim"]["source_citation"]["page"]=64
    else:
        d["summary"]=d["summary"].replace("873.01","873.02")
    assert f.assess(prepare(d)[0]["claim"])["mark"]


@pytest.mark.parametrize("bad", ['{"recipient":','{"a":1,"a":2}',"{}{}",'{"a":NaN}',"[]"])
def test_bad_json_is_not_reconstructed(bad):
    with pytest.raises(ValueError):
        draft_v6.prepare(bad,sample())


def test_redundant_citation_and_identity():
    d=sample()
    d["source_citation"]=d["claim"]["source_citation"].copy()
    assert "source_citation" not in prepare(d)[0]
    d["source_citation"]["column"]="2022年度"
    with pytest.raises(ValueError):
        prepare(d)
    with pytest.raises(ValueError):
        prepare(dict(sample(), recipient="other@example.test"))


def test_aliases_require_consistent_source():
    d=sample()
    ref={"document":"贵州茅台 2023 年年度报告","printed_page":63,"table":"合并利润表",
         "line":"研发费用","column":"2023年度"}
    d["claim"]["source_citation"]=ref
    assert prepare(d)[0]["claim"]["source_citation"]==f.original_claim("研发费用")["source_citation"]
    for edit in ({"printed_page":64},{"row":"研发费用"},{"column":"2022年度"},{"extra":12}):
        with pytest.raises(ValueError):
            prepare(dict(d,claim=dict(d["claim"],source_citation={**ref,**edit})))
    out,_=prepare(dict(d,claim=dict(d["claim"],source_citation="引用文本")))
    assert f.assess(out["claim"])["mark"]=="NO_EVIDENCE"


def test_new_company_legacy_replay_and_repair(tmp_path):
    claim=dict(company=f.MIDEA, metric="营业利润", period="2023年度", unit="元",
               consolidation_scope="合并", value="40317441",source_citation=None)
    svc=ReviewService(tmp_path)
    first=svc.submit("cross","research@example.test",claim,"author")
    assert first["gate"]=="REWRITE"
    fixed=exact_repair(first)
    assert fixed["value"]=="40317441000"
    assert f.assess(fixed,policy_version=gate.POLICY_VERSION)["mark"]=="NO_EVIDENCE"
    second=svc.submit("cross","research@example.test",fixed,"author")
    assert second["gate"]=="ASK" and second["receipt"] is None
    assert second["events"][-1]["payload"]["policy_version"]==f.MIDEA_POLICY
    with pytest.raises(PermissionError):
        svc.decide("cross",second["version"],True,"author")
    assert f.query_report_table(f.MIDEA,"营业收入","2023年度","公司") is None
    assert gate.gate_for("outside@example.test", f.assess(fixed)["mark"]) == "DENY"

