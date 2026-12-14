"""Pinned disclosure catalogue and explicit local registration of additional tables."""
from collections import defaultdict
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
import re
from time import perf_counter

from assurance_ledger.ledger.canonical import canonical_bytes, digest_json, parse_json
from . import finance

ALIASES = {"营收": "营业收入", "营业收入合计": "营业收入", "营业总收入合计": "营业总收入",
           "研发支出（费用化）": "研发费用", "净利润合计": "净利润"}
UNITS = {"元": 1, "千元": 1000, "万元": 10000, "亿元": 100000000}


def amount(value, unit):
    if unit not in UNITS or not isinstance(value, str) or not re.fullmatch(
            r"-?(?:[0-9]{1,24}|[0-9]{1,3}(?:,[0-9]{3}){1,7})(?:\.[0-9]{1,10})?", value):
        raise ValueError("金额须为十进制原值，单位须为元、千元、万元或亿元")
    return Fraction(value.replace(",", "")) * UNITS[unit]


def cell_id(company, scope, metric, year):
    return digest_json([company, scope, ALIASES.get(metric, metric), year])


def identity(row):
    return cell_id(row["company"], row["scope"], row["metric"], row["year"])


def base_rows():
    for company, rows in ((finance.COMPANY, finance.ALL_ROWS), (finance.MIDEA, finance.MIDEA_ROWS)):
        for metric in rows:
            for period in finance.PERIODS:
                ref = finance.query_report_table(company, metric, period, "合并")
                yield dict(company=company, metric=metric, year=int(period[:4]), scope="合并",
                           unit=ref["unit"], value=ref["original_value"], page=ref["page"],
                           table=ref["table"], column=ref["column"], row=ref["row"],
                           source=ref["url"], fingerprint=ref["pdf_sha256"])


def catalog(db):
    by_id = defaultdict(list)
    for row in base_rows():
        by_id[identity(row)].append(row)
    for (body,) in db.execute("SELECT body FROM disclosures ORDER BY source"):
        for row in parse_json(body)["cells"]:
            by_id[identity(row)].append(row)
    return dict(by_id)


def options(db):
    return [{k: refs[0][k] for k in ("company", "scope", "metric", "year")} |
            {"sources": len(refs)} for refs in catalog(db).values()]


def register(db, source, csv_path: Path, reference: Path, original: Path, human_seconds):
    """Only invoked by an operator on the state host, never from a writer's request."""
    from .csv_source import read_cells
    start = perf_counter()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", source):
        raise ValueError("来源编号须为 1–64 位字母、数字、横线或下划线")
    if type(human_seconds) is not int or human_seconds < 0 or human_seconds > 10**8:
        raise ValueError("人工核对秒数无效，未计时填 0")
    if csv_path.samefile(reference):
        raise ValueError("登记表和独立核对底稿不能是同一文件")
    if max(csv_path.stat().st_size, reference.stat().st_size) > 2_000_000:
        raise ValueError("登记表或核对底稿过大")
    if not original.is_file() or not original.stat().st_size:
        raise ValueError("披露文件为空")
    with original.open("rb") as stream:
        from hashlib import file_digest
        fingerprint = file_digest(stream, "sha256").hexdigest()

    def read(path):
        data = path.read_bytes()
        cells = {}
        for raw in read_cells(data):
            metric = ALIASES.get(raw["metric"], raw["metric"])
            # The claim parser treats these characters as delimiters.
            if re.search(r"[，。；;,\n]", metric) or len(metric) > 48:
                raise ValueError("科目名超出支持范围")
            key = identity(raw)
            if key in cells:
                raise ValueError("别名归一后存在重复单元格")
            cells[key] = {**raw, "metric": metric, "row": raw["metric"],
                          "source": source, "fingerprint": fingerprint}
        return cells, sha256(data).hexdigest()

    cells, digest = read(csv_path)
    expected, reference_digest = read(reference)
    if cells != expected:
        raise ValueError("登记金额、表头、单位或原表定位与核对底稿不一致")
    if len({x["company"] for x in cells.values()}) != 1:
        raise ValueError("每个来源限一家公司的披露文件")
    old = db.execute("SELECT body FROM disclosures WHERE source=?", (source,)).fetchone()
    prior = {identity(r): r for r in parse_json(old[0])["cells"]} if old else {}
    if prior and next(iter(cells.values()))["company"] != next(iter(prior.values()))["company"]:
        raise ValueError("不同公司的报告请使用不同的来源编号")
    if any(row["fingerprint"] == fingerprint and row["source"] != source
           for group in catalog(db).values() for row in group):
        raise ValueError("同一披露原件不能作为两个独立来源")
    # Retain the pinned historical reference for unmodified rows. A new
    # document hash alone must not invalidate unrelated statements.
    for key, row in cells.items():
        if key in prior and {**prior[key], "fingerprint": fingerprint} == row:
            cells[key] = prior[key]
    changed = sorted(k for k in cells.keys() | prior.keys() if cells.get(k) != prior.get(k))
    log = dict(source=source, original_sha256=fingerprint, csv_sha256=digest,
               reference_sha256=reference_digest, count=len(cells),
               declared_human_seconds=human_seconds or None,
               parse_compare_ms=round((perf_counter() - start)*1000))
    body = canonical_bytes({**log, "cells": list(cells.values())}).decode()
    db.execute("INSERT OR REPLACE INTO disclosures VALUES (?,?)", (source, body))
    db.execute("INSERT INTO disclosure_history(source,body) VALUES (?,?)", (source, body))
    return log, changed
