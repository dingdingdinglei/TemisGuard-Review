"""Submit and, where possible, repair the same local business action."""

from . import finance

SUBMITTER = "abc-batch-program"


def exact_repair(state):
    """Only restore exact lookup data under the draft's own dimensions and unit."""
    claim = state["claim"]
    units = finance.MIDEA_UNITS if claim["company"] == finance.MIDEA else finance.UNITS
    if state["gate"] != "REWRITE" or claim["unit"] not in units:
        return None
    evidence = finance.query_report_table(
        claim["company"], claim["metric"], claim["period"], claim["consolidation_scope"])
    if evidence is None:
        return None
    value = finance.converted_value(evidence, claim["unit"])
    return {**claim, "value": format(value, "f"), "source_citation": evidence}


def guard_submit(service, action, draft):
    recipient, claim = draft["recipient"], draft["claim"]
    initial = service.submit(action, recipient, claim, owner=SUBMITTER)
    amendment = exact_repair(initial)
    current = initial
    if amendment is not None and amendment != claim:
        current = service.submit(action, recipient, amendment, owner=SUBMITTER)
    return initial, current
