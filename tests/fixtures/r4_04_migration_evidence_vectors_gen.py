"""Generate tests/fixtures/r4_04_migration_evidence_vectors.json.

Run ``python tests/fixtures/r4_04_migration_evidence_vectors_gen.py >
tests/fixtures/r4_04_migration_evidence_vectors.json`` after changing a vector.
The JSON is committed; tests/test_migration_evidence_parity.py requires it to
equal build() byte for byte, so the fixture is never hand-edited.
"""

import calendar
import copy
import hashlib
import json
import sys

NS = "open-cluster-management-backup"
ALL = ["2.14", "2.15", "2.16", "2.17", "5.0"]
LEGACY = ALL[:3]
# The active_2_17 lanes (2026-12-01 amendment section 3).
V17 = ALL[3:]
ABSENT = object()

LANES = {
    "2.14": ("f424f4229a1ad8d53de07ca699d09cc6c1f339cc", "legacy_2_12_2_16"),
    "2.15": ("7359da0b03282cd16da6a0ffb5a9d583a08e9e65", "legacy_2_12_2_16"),
    "2.16": ("7605595e002b86d0fa50afe3390b302269205254", "legacy_2_12_2_16"),
    "2.17": ("0538731187d36fd7d033515600a9674039a0c559", "active_2_17"),
    "5.0": ("a92dcaa6803cf9a05f97390b371145c7dc19b1ab", "active_2_17"),
}

# Per-lane pinned source ranges at the LANES commits. The August-pin ranges they replace and
# the method are in docs/plans/2026-12-07-r4-04-acm-contract-matrix-2-0-source-line-map.md.
TOKENS = {
    "2.14": "65-72",
    "2.15": "65-72",
    "2.16": "65-72",
    "2.17": "65-72",
    "5.0": "65-72",
}
LATEST = {
    "2.14": "529-556",
    "2.15": "529-556",
    "2.16": "529-556",
    "2.17": "617-644",
    "5.0": "617-644",
}
SORT = {
    "2.14": "505-506",
    "2.15": "505-506",
    "2.16": "507-508",
    "2.17": "630-631",
    "5.0": "630-631",
}
CORRELATED = {
    "2.14": "564-614",
    "2.15": "564-614",
    "2.16": "564-614",
    "2.17": "650-694",
    "5.0": "650-694",
}
TIMESTAMP = {
    "2.14": "141-148",
    "2.15": "140-147",
    "2.16": "140-147",
    "2.17": "140-147",
    "5.0": "140-147",
}


def refs(lanes, *kinds):
    out = []
    for lane in lanes:
        for kind in kinds:
            if kind == "tokens":
                out.append(f"{lane}:restore.go:{TOKENS[lane]}")
            elif kind == "latest":
                out.append(f"{lane}:restore.go:{LATEST[lane]}")
            elif kind == "sort":
                out.append(f"{lane}:restore_controller.go:{SORT[lane]}")
            elif kind == "correlated":
                out.append(f"{lane}:restore.go:{CORRELATED[lane]}")
            elif kind == "timestamp":
                out.append(f"{lane}:utils.go:{TIMESTAMP[lane]}")
    return out


def backup(
    name,
    phase="Completed",
    start="2024-01-01T12:00:00Z",
    completion="2024-01-01T12:05:00Z",
    uid=None,
    namespace=NS,
    errors=ABSENT,
    warnings=ABSENT,
):
    status = {}
    if phase is not ABSENT:
        status["phase"] = phase
    if start is not ABSENT:
        status["startTimestamp"] = start
    if completion is not ABSENT:
        status["completionTimestamp"] = completion
    if errors is not ABSENT:
        status["errors"] = errors
    if warnings is not ABSENT:
        status["warnings"] = warnings
    metadata = {"name": name, "uid": uid if uid is not None else f"uid-{name}"}
    if namespace is not ABSENT:
        metadata["namespace"] = namespace
    return {"metadata": metadata, "status": status}


def projection(raw, errors=0, warnings=0):
    return {
        "namespace": NS,
        "name": raw["metadata"]["name"],
        "uid": raw["metadata"]["uid"],
        "phase": "Completed",
        "completed_at": raw["status"]["completionTimestamp"],
        "errors": errors,
        "warnings": warnings,
    }


cases = []


def case(case_id, lanes, source_refs, function, inp, expect, r4_stricter=False):
    cases.append(
        {
            "id": case_id,
            "lanes": lanes,
            "source_refs": source_refs,
            "function": function,
            "input": inp,
            "expect": expect,
            "r4_stricter": r4_stricter,
        }
    )


def ok(result):
    return {"result": result}


def err(code):
    return {"error_code": code}


# --- controller contract matrix (August §5) ---------------------------------------------
for minor, (_, contract) in LANES.items():
    case(
        f"contract-{minor}",
        [minor],
        [],
        "controller_contract_for_acm_minor",
        {"minor": minor},
        ok(contract),
    )
for label, minor in [
    ("future", "2.18"),
    ("next-major", "5.1"),
    ("older", "2.11"),
    ("dropped-2.12", "2.12"),
    ("dropped-2.13", "2.13"),
    ("patch-level", "2.14.3"),
    ("empty", ""),
    ("float", 2.14),
    ("null", None),
]:
    # No pinned lane serves this minor; every pinned lane refuses it the same way.
    case(
        f"contract-unknown-{label}",
        ALL,
        [],
        "controller_contract_for_acm_minor",
        {"minor": minor},
        err("unknown_acm_minor"),
        True,
    )

# --- seven-field projection and eligibility (August §3) ---------------------------------
good = backup("acm-managed-clusters-schedule-20240101120000")
fn = "normalize_backup_evidence"
case("normalize-absent-counters-are-zero", ALL, [], fn, {"raw": good, "namespace": NS}, ok(projection(good)))
raw = backup("acm-managed-clusters-schedule-20240101120000", errors=0, warnings=0)
case("normalize-present-zero-counters-kept", ALL, [], fn, {"raw": raw, "namespace": NS}, ok(projection(raw)))
raw = backup("acm-managed-clusters-schedule-20240101120000", errors=0, warnings=7)
case("normalize-positive-warnings-kept", ALL, [], fn, {"raw": raw, "namespace": NS}, ok(projection(raw, 0, 7)))
raw = backup("acm-managed-clusters-schedule-20240101120000", completion="2024-01-01T14:05:00.25+02:00")
case("normalize-offset-completion-kept-verbatim", ALL, [], fn, {"raw": raw, "namespace": NS}, ok(projection(raw)))
raw = backup("acm-managed-clusters-schedule-20240101120000", errors=2)
case("normalize-errors-positive-rejected", ALL, [], fn, {"raw": raw, "namespace": NS}, err("backup_has_errors"), True)
for counter in ("errors", "warnings"):
    for label, value in [
        ("null", None),
        ("true", True),
        ("false", False),
        ("string", "0"),
        ("float", 0.0),
        ("negative", -1),
        ("list", []),
    ]:
        raw = backup("acm-managed-clusters-schedule-20240101120000", **{counter: value})
        case(
            f"normalize-{counter}-{label}-rejected",
            ALL,
            [],
            fn,
            {"raw": raw, "namespace": NS},
            err("malformed_backup_counter"),
            True,
        )
for label, phase in [("partially-failed", "PartiallyFailed"), ("failed", "Failed"), ("in-progress", "InProgress")]:
    raw = backup("acm-managed-clusters-schedule-20240101120000", phase=phase)
    case(
        f"normalize-phase-{label}-rejected",
        ALL,
        [],
        fn,
        {"raw": raw, "namespace": NS},
        err("backup_not_completed"),
        True,
    )
raw = backup("acm-managed-clusters-schedule-20240101120000", phase=ABSENT)
case("normalize-phase-absent-rejected", ALL, [], fn, {"raw": raw, "namespace": NS}, err("backup_not_completed"), True)
raw = backup("acm-managed-clusters-schedule-20240101120000", namespace="velero")
case(
    "normalize-namespace-mismatch-rejected",
    ALL,
    [],
    fn,
    {"raw": raw, "namespace": NS},
    err("backup_namespace_mismatch"),
    True,
)
raw = backup("acm-managed-clusters-schedule-20240101120000", namespace=ABSENT)
case(
    "normalize-namespace-absent-rejected",
    ALL,
    [],
    fn,
    {"raw": raw, "namespace": NS},
    err("backup_namespace_mismatch"),
    True,
)
for label, value in [
    ("absent", ABSENT),
    ("null", None),
    ("space-separator", "2024-01-01 12:05:00Z"),
    ("no-zone", "2024-01-01T12:05:00"),
    ("lowercase-zone", "2024-01-01T12:05:00z"),
    ("date-only", "2024-01-01"),
    ("out-of-range", "2024-13-01T12:05:00Z"),
    ("integer", 1704110700),
    ("empty", ""),
]:
    raw = backup("acm-managed-clusters-schedule-20240101120000", completion=value)
    case(
        f"normalize-completion-{label}-rejected",
        ALL,
        [],
        fn,
        {"raw": raw, "namespace": NS},
        err("malformed_completion_timestamp"),
        True,
    )
raw = backup("", uid="uid-1")
case("normalize-empty-name-rejected", ALL, [], fn, {"raw": raw, "namespace": NS}, err("malformed_backup"), True)
raw = backup("acm-managed-clusters-schedule-20240101120000")
raw["metadata"]["uid"] = ""
case("normalize-empty-uid-rejected", ALL, [], fn, {"raw": raw, "namespace": NS}, err("malformed_backup"), True)
raw = backup("acm-managed-clusters-schedule-20240101120000")
del raw["metadata"]["uid"]
case("normalize-missing-uid-rejected", ALL, [], fn, {"raw": raw, "namespace": NS}, err("malformed_backup"), True)
case("normalize-non-object-rejected", ALL, [], fn, {"raw": [], "namespace": NS}, err("malformed_backup"), True)
case(
    "normalize-status-not-object-rejected",
    ALL,
    [],
    fn,
    {"raw": {"metadata": good["metadata"], "status": "Completed"}, "namespace": NS},
    err("malformed_backup"),
    True,
)

# --- direct `latest` prediction (amendment-2 §1) ----------------------------------------
fn = "predict_latest_backup"
L = refs(ALL, "tokens", "latest", "sort")


def mc(stamp, **kw):
    return backup(f"acm-managed-clusters-schedule-{stamp}", **kw)


case(
    "latest-empty-inventory-none", ALL, L, fn, {"inventory": [], "resource_type": "ManagedClusters"}, ok(["none", None])
)
older = mc("20240101110000", start="2024-01-01T11:00:00Z")
newer = mc("20240101120000", start="2024-01-01T12:00:00Z")
case(
    "latest-selects-newest-start",
    ALL,
    L,
    fn,
    {"inventory": [older, newer], "resource_type": "ManagedClusters"},
    ok(["selected", newer]),
)
other = backup("acm-credentials-schedule-20240101130000", start="2024-01-01T13:00:00Z")
case(
    "latest-other-type-none",
    ALL,
    L,
    fn,
    {"inventory": [other], "resource_type": "ManagedClusters"},
    ok(["none", None]),
)
# HasPrefix, not Contains: the token carries no trailing hyphen.
glued = backup("acm-resources-schedulex-20240101130000", start="2024-01-01T13:00:00Z")
ordinary = backup("acm-resources-schedule-20240101120000", start="2024-01-01T12:00:00Z")
embedded = backup("x-acm-resources-schedule-20240101140000", start="2024-01-01T14:00:00Z")
generic = backup("acm-resources-generic-schedule-20240101150000", start="2024-01-01T15:00:00Z")
case(
    "latest-prefix-without-hyphen-included",
    ALL,
    L,
    fn,
    {"inventory": [ordinary, glued], "resource_type": "Resources"},
    ok(["selected", glued]),
)
case(
    "latest-embedded-token-excluded",
    ALL,
    L,
    fn,
    {"inventory": [ordinary, embedded], "resource_type": "Resources"},
    ok(["selected", ordinary]),
)
case(
    "latest-generic-not-an-ordinary-resources-candidate",
    ALL,
    L,
    fn,
    {"inventory": [ordinary, generic], "resource_type": "Resources"},
    ok(["selected", ordinary]),
)
case(
    "latest-generic-selects-generic",
    ALL,
    L,
    fn,
    {"inventory": [ordinary, generic], "resource_type": "ResourcesGeneric"},
    ok(["selected", generic]),
)
partial = mc("20240101120000", phase="PartiallyFailed", start="2024-01-01T12:00:00Z")
case(
    "latest-newer-partially-failed-selected",
    ALL,
    L,
    fn,
    {"inventory": [older, partial], "resource_type": "ManagedClusters"},
    ok(["selected", partial]),
)
case(
    "latest-selected-partially-failed-fails-eligibility",
    ALL,
    L,
    "normalize_backup_evidence",
    {"raw": partial, "namespace": NS},
    err("backup_not_completed"),
    True,
)
failed = mc("20240101120000", phase="Failed", start="2024-01-01T12:00:00Z")
case(
    "latest-raw-failed-excluded",
    ALL,
    L,
    fn,
    {"inventory": [older, failed], "resource_type": "ManagedClusters"},
    ok(["selected", older]),
)
no_status = {"metadata": {"name": "acm-managed-clusters-schedule-20240101130000", "uid": "u", "namespace": NS}}
case(
    "latest-status-absent-excluded",
    ALL,
    L,
    fn,
    {"inventory": [older, no_status], "resource_type": "ManagedClusters"},
    ok(["selected", older]),
)
late_start = mc("20240101110000", start="2024-01-01T12:30:00Z", completion="2024-01-01T12:31:00Z")
early_start = mc("20240101120000", start="2024-01-01T12:00:00Z", completion="2024-01-01T13:00:00Z")
case(
    "latest-orders-by-start-not-completion",
    ALL,
    L,
    fn,
    {"inventory": [early_start, late_start], "resource_type": "ManagedClusters"},
    ok(["selected", late_start]),
)
tie_a = mc("20240101120000", start="2024-01-01T12:00:00Z")
tie_b = mc("20240101120001", start="2024-01-01T12:00:00Z")
case(
    "latest-tie-at-maximum-blocks",
    ALL,
    L,
    fn,
    {"inventory": [older, tie_a, tie_b], "resource_type": "ManagedClusters"},
    err("latest_ambiguous"),
    True,
)
tie_offset = mc("20240101120002", start="2024-01-01T14:00:00+02:00")
case(
    "latest-tie-same-instant-different-offset-blocks",
    ALL,
    L,
    fn,
    {"inventory": [tie_a, tie_offset], "resource_type": "ManagedClusters"},
    err("latest_ambiguous"),
    True,
)
old_a = mc("20240101100000", start="2024-01-01T10:00:00Z")
old_b = mc("20240101100001", start="2024-01-01T10:00:00Z")
case(
    "latest-older-tie-selects-maximum",
    ALL,
    L,
    fn,
    {"inventory": [old_a, newer, old_b], "resource_type": "ManagedClusters"},
    ok(["selected", newer]),
)
case(
    "latest-tie-partially-failed-and-completed-blocks",
    ALL,
    L,
    fn,
    {"inventory": [tie_a, mc("20240101120009", phase="PartiallyFailed")], "resource_type": "ManagedClusters"},
    err("latest_ambiguous"),
    True,
)
for label, value in [
    ("missing", ABSENT),
    ("null", None),
    ("malformed", "yesterday"),
    ("no-zone", "2024-01-01T13:00:00"),
    ("integer", 1704114000),
]:
    case(
        f"latest-start-{label}-blocks",
        ALL,
        L,
        fn,
        {"inventory": [newer, mc("20240101130000", start=value)], "resource_type": "ManagedClusters"},
        err("latest_start_timestamp_invalid"),
        True,
    )
case(
    "latest-start-missing-on-excluded-phase-ignored",
    ALL,
    L,
    fn,
    {"inventory": [newer, mc("20240101130000", phase="Failed", start=ABSENT)], "resource_type": "ManagedClusters"},
    ok(["selected", newer]),
)
case(
    "latest-start-missing-on-other-type-ignored",
    ALL,
    L,
    fn,
    {
        "inventory": [newer, backup("acm-credentials-schedule-20240101130000", start=ABSENT)],
        "resource_type": "ManagedClusters",
    },
    ok(["selected", newer]),
)
cred = backup("acm-credentials-schedule-20240101120000")
hive = backup("acm-credentials-hive-schedule-20240101130000", start="2024-01-01T13:00:00Z")
case(
    "latest-credentials-ignores-hive-prefix",
    ALL,
    L,
    fn,
    {"inventory": [cred, hive], "resource_type": "Credentials"},
    ok(["selected", cred]),
)
for rtype in ("CredentialsHive", "CredentialsCluster", "CredentialsActive", "ResourcesGenericActive", "Validation"):
    case(
        f"latest-unsupported-type-{rtype}",
        ALL,
        [],
        fn,
        {"inventory": [newer], "resource_type": rtype},
        err("unsupported_resource_type"),
        True,
    )
case(
    "latest-inventory-not-a-list",
    ALL,
    [],
    fn,
    {"inventory": {"items": []}, "resource_type": "ManagedClusters"},
    err("malformed_inventory"),
    True,
)
case(
    "latest-item-without-name",
    ALL,
    [],
    fn,
    {"inventory": [newer, {"metadata": {}, "status": {}}], "resource_type": "ManagedClusters"},
    err("malformed_inventory"),
    True,
)
case(
    "latest-duplicate-name",
    ALL,
    [],
    fn,
    {"inventory": [newer, dict(newer)], "resource_type": "ManagedClusters"},
    err("malformed_inventory"),
    True,
)

# --- correlated prediction (amendment-2 §2) ---------------------------------------------
fn = "predict_correlated_backup"
C = refs(ALL, "tokens", "correlated", "timestamp")
CL = refs(LEGACY, "tokens", "correlated", "timestamp")
C17 = refs(V17, "tokens", "correlated", "timestamp")
SRC = "acm-resources-schedule-20240101120000"


def gen(name_suffix, **kw):
    return backup(f"acm-resources-generic-schedule-{name_suffix}", **kw)


exact = gen("20240101120000", start="2024-01-01T12:00:40Z")
near = gen("20240101120005", start="2024-01-01T12:00:05Z")
near2 = gen("20240101120010", start="2024-01-01T12:00:10Z")


def corr(inventory, source=SRC, rtype="ResourcesGeneric"):
    return {"inventory": inventory, "source_name": source, "resource_type": rtype}


case("correlated-exact-wins-over-fallbacks", ALL, C, fn, corr([near, exact, near2]), ok(["selected", exact]))
exact_bad = gen("20240101120000", phase="Failed", start=ABSENT)
case(
    "correlated-exact-failing-eligibility-still-selected",
    ALL,
    C,
    fn,
    corr([near, exact_bad]),
    ok(["selected", exact_bad]),
)
case(
    "correlated-exact-failing-eligibility-blocks",
    ALL,
    C,
    "normalize_backup_evidence",
    {"raw": exact_bad, "namespace": NS},
    err("backup_not_completed"),
    True,
)
manual_exact = backup("acm-resources-generic-schedule-manual")
case(
    "correlated-exact-with-unparseable-suffix-selected",
    ALL,
    C,
    fn,
    corr([manual_exact], source="acm-resources-schedule-manual"),
    ok(["selected", manual_exact]),
)
case(
    "correlated-no-hyphen-none",
    ALL,
    C,
    fn,
    corr([near, gen("x", start="2024-01-01T12:00:00Z")], source="acmresourcesschedule20240101120000"),
    ok(["none", None]),
)
for label, source in [
    ("non-digit", "acm-resources-schedule-manual"),
    ("short", "acm-resources-schedule-2024010112"),
    ("long", "acm-resources-schedule-202401011200000"),
    ("trailing-hyphen", "acm-resources-schedule-20240101120000-"),
    ("bad-month", "acm-resources-schedule-20241301120000"),
    ("bad-day", "acm-resources-schedule-20240230120000"),
    ("bad-second", "acm-resources-schedule-20240101120060"),
    ("zero-time", "acm-resources-schedule-00010101000000"),
]:
    case(f"correlated-source-{label}-none", ALL, C, fn, corr([near], source=source), ok(["none", None]))
# Only the text after the last hyphen is parsed; earlier hyphens are irrelevant.
case(
    "correlated-parses-after-last-hyphen-only",
    ALL,
    C,
    fn,
    corr([near], source="acm-resources-schedule--20240101120000"),
    ok(["selected", near]),
)
for label, start, expected in [
    ("plus-30-included", "2024-01-01T12:00:30Z", True),
    ("minus-30-included", "2024-01-01T11:59:30Z", True),
    ("plus-31-excluded", "2024-01-01T12:00:31Z", False),
    ("minus-31-excluded", "2024-01-01T11:59:29Z", False),
    ("plus-30-fraction-excluded", "2024-01-01T12:00:30.5Z", False),
    ("offset-within-range", "2024-01-01T14:00:20+02:00", True),
]:
    cand = gen("20240101115959", start=start)
    case(
        f"correlated-window-{label}",
        ALL,
        C,
        fn,
        corr([cand]),
        ok(["selected", cand] if expected else ["none", None]),
    )
nil_start = gen("20240101120003", start=None)
missing_start = gen("20240101120004", start=ABSENT)
case("correlated-nil-start-excluded", ALL, C, fn, corr([nil_start, missing_start]), ok(["none", None]))
case(
    "correlated-malformed-start-blocks",
    ALL,
    C,
    fn,
    corr([gen("20240101120003", start="noon")]),
    err("malformed_inventory"),
    True,
)
# Go zero time is no candidate even when a Backup starts within 30 s of it.
zero_near = gen("zero", start="0001-01-01T00:00:10Z")
case(
    "correlated-zero-time-none-despite-nearby-start",
    ALL,
    C,
    fn,
    corr([zero_near], source="acm-resources-schedule-00010101000000"),
    ok(["none", None]),
)
case(
    "correlated-empty-string-start-blocks",
    ALL,
    C,
    fn,
    corr([gen("20240101120003", start="")]),
    err("malformed_inventory"),
    True,
)
contains = backup("restore-acm-resources-generic-schedule-copy", start="2024-01-01T12:00:02Z")
case("correlated-non-prefix-contains-selected", ALL, C, fn, corr([contains]), ok(["selected", contains]))
not_generic = backup("acm-resources-schedule-20240101120001", start="2024-01-01T12:00:01Z")
case("correlated-zero-raw-none", ALL, C, fn, corr([not_generic]), ok(["none", None]))
failed_near = gen("20240101120005", phase="Failed", start="2024-01-01T12:00:05Z")
case("correlated-one-raw-any-phase-selected", ALL, C, fn, corr([failed_near]), ok(["selected", failed_near]))
case("correlated-two-raw-blocks", ALL, C, fn, corr([near, near2]), err("correlated_ambiguous"), True)
case(
    "correlated-two-raw-one-failed-blocks",
    ALL,
    C,
    fn,
    corr([failed_near, near2]),
    err("correlated_ambiguous"),
    True,
)
case(
    "correlated-target-from-name-not-source-status",
    ALL,
    C,
    fn,
    corr([backup(SRC, start="2024-01-01T13:00:00Z"), near]),
    ok(["selected", near]),
)
case("correlated-empty-inventory-none", ALL, C, fn, corr([]), ok(["none", None]))
cred_src = backup("acm-credentials-schedule-20240101120000")
case(
    "correlated-credentials-active-exact-is-source",
    V17,
    C17,
    fn,
    corr([cred_src], source=cred_src["metadata"]["name"], rtype="CredentialsActive"),
    ok(["selected", cred_src]),
)
case(
    "correlated-generic-active-exact",
    V17,
    C17,
    fn,
    corr([near, exact], rtype="ResourcesGenericActive"),
    ok(["selected", exact]),
)
hive_exact = backup("acm-credentials-hive-schedule-20240101120000")
case(
    "correlated-hive-exact-selected",
    LEGACY,
    CL,
    fn,
    corr([cred_src, hive_exact], source=cred_src["metadata"]["name"], rtype="CredentialsHive"),
    ok(["selected", hive_exact]),
)
cluster_near = backup("acm-credentials-cluster-schedule-20240101120010", start="2024-01-01T12:00:10Z")
case(
    "correlated-cluster-fallback-selected",
    LEGACY,
    CL,
    fn,
    corr([cred_src, cluster_near], source=cred_src["metadata"]["name"], rtype="CredentialsCluster"),
    ok(["selected", cluster_near]),
)
case(
    "correlated-hive-none",
    LEGACY,
    CL,
    fn,
    corr([cred_src], source=cred_src["metadata"]["name"], rtype="CredentialsHive"),
    ok(["none", None]),
)
for rtype in ("ManagedClusters", "Credentials", "Resources", "Validation"):
    case(
        f"correlated-unsupported-type-{rtype}",
        ALL,
        [],
        fn,
        corr([near], rtype=rtype),
        err("unsupported_resource_type"),
        True,
    )
for label, source in [("empty", ""), ("null", None), ("integer", 20240101120000)]:
    case(
        f"correlated-source-{label}-rejected",
        ALL,
        [],
        fn,
        corr([near], source=source),
        err("malformed_source_name"),
        True,
    )
case("correlated-inventory-not-a-list", ALL, [], fn, corr("nope"), err("malformed_inventory"), True)
case(
    "correlated-duplicate-exact-name",
    ALL,
    [],
    fn,
    corr([exact, dict(exact)]),
    err("malformed_inventory"),
    True,
)

# --- Timestamp and phase decoding details -------------------------------------------------
# Go time.Parse accepts a fractional-second tail ('.' or ',' then digits, only the first nine
# significant) after the seconds even though the layout 20060102150405 omits it.
fn = "predict_correlated_backup"
FRACTION = "acm-resources-schedule-20240101120000.5"
for label, source, start, expected in [
    ("period-inclusive-bound", FRACTION, "2024-01-01T12:00:30.5Z", True),
    ("period-past-bound", FRACTION, "2024-01-01T12:00:30.6Z", False),
    ("period-lower-bound", FRACTION, "2024-01-01T11:59:30.5Z", True),
    ("comma", "acm-resources-schedule-20240101120000,5", "2024-01-01T12:00:30.5Z", True),
    ("nine-digits", "acm-resources-schedule-20240101120000.123456789", "2024-01-01T12:00:30.123456789Z", True),
    ("tenth-digit-dropped", "acm-resources-schedule-20240101120000.1234567891", "2024-01-01T12:00:30.123456789Z", True),
    (
        "tenth-digit-past-bound",
        "acm-resources-schedule-20240101120000.1234567891",
        "2024-01-01T12:00:30.12345679Z",
        False,
    ),
    ("zero-date-with-fraction", "acm-resources-schedule-00010101000000.5", "0001-01-01T00:00:10Z", True),
]:
    cand = gen("fallback", start=start)
    case(
        f"correlated-source-fraction-{label}",
        ALL,
        C,
        fn,
        corr([cand], source=source),
        ok(["selected", cand] if expected else ["none", None]),
    )
for label, source in [
    ("separator-only", "acm-resources-schedule-20240101120000."),
    ("double-separator", "acm-resources-schedule-20240101120000..5"),
    ("trailing-text", "acm-resources-schedule-20240101120000.5x"),
    ("signed", "acm-resources-schedule-20240101120000.-5"),
    ("short-seconds", "acm-resources-schedule-2024010112000.5"),
]:
    case(
        f"correlated-source-fraction-{label}-none",
        ALL,
        C,
        fn,
        corr([gen("fallback", start="2024-01-01T12:00:00Z")], source=source),
        ok(["none", None]),
    )
cred_fraction = backup("acm-credentials-schedule-20240101120000.5")
hive_near = backup("acm-credentials-hive-schedule-manual", start="2024-01-01T12:00:20Z")
case(
    "correlated-hive-fraction-source-selected",
    LEGACY,
    CL,
    fn,
    corr([cred_fraction, hive_near], source=cred_fraction["metadata"]["name"], rtype="CredentialsHive"),
    ok(["selected", hive_near]),
)

# A present status.phase that is not a string fails the controller's typed LIST decode, so it
# is malformed inventory wherever it appears; an absent or null phase decodes to "".
for label, value in [("list", []), ("object", {}), ("integer", 42), ("boolean", True)]:
    bad = mc("20240101130000", phase=value)
    case(
        f"latest-phase-{label}-blocks",
        ALL,
        L,
        "predict_latest_backup",
        {"inventory": [newer, bad], "resource_type": "ManagedClusters"},
        err("malformed_inventory"),
        True,
    )
    case(
        f"latest-phase-{label}-on-other-type-blocks",
        ALL,
        L,
        "predict_latest_backup",
        {
            "inventory": [newer, backup("acm-credentials-schedule-20240101130000", phase=value)],
            "resource_type": "ManagedClusters",
        },
        err("malformed_inventory"),
        True,
    )
    case(
        f"correlated-phase-{label}-blocks",
        ALL,
        C,
        fn,
        corr([gen("20240101120005", phase=value, start="2024-01-01T12:00:05Z")]),
        err("malformed_inventory"),
        True,
    )
case(
    "latest-phase-null-excluded",
    ALL,
    L,
    "predict_latest_backup",
    {"inventory": [older, mc("20240101130000", phase=None)], "resource_type": "ManagedClusters"},
    ok(["selected", older]),
)

# Sub-second start ordering.
tenth = mc("20240101120001", start="2024-01-01T12:00:00.1Z")
fifth = mc("20240101120002", start="2024-01-01T12:00:00.2Z")
case(
    "latest-sub-second-newer-selected",
    ALL,
    L,
    "predict_latest_backup",
    {"inventory": [fifth, tenth], "resource_type": "ManagedClusters"},
    ok(["selected", fifth]),
)
for label, spelling in [("offset", "2024-01-01T14:00:00.5+02:00"), ("trailing-zero", "2024-01-01T12:00:00.50Z")]:
    case(
        f"latest-sub-second-tie-{label}-blocks",
        ALL,
        L,
        "predict_latest_backup",
        {
            "inventory": [mc("20240101120003", start="2024-01-01T12:00:00.5Z"), mc("20240101120004", start=spelling)],
            "resource_type": "ManagedClusters",
        },
        err("latest_ambiguous"),
        True,
    )

# Eligibility-applying selection: the only entry points whose result may be journaled.
fn = "select_latest_evidence"
case(
    "select-latest-returns-projection",
    ALL,
    L,
    fn,
    {"inventory": [older, newer], "resource_type": "ManagedClusters", "namespace": NS},
    ok(["selected", projection(newer)]),
)
case(
    "select-latest-none",
    ALL,
    L,
    fn,
    {"inventory": [], "resource_type": "ManagedClusters", "namespace": NS},
    ok(["none", None]),
)
case(
    "select-latest-partially-failed-blocks",
    ALL,
    L,
    fn,
    {"inventory": [older, partial], "resource_type": "ManagedClusters", "namespace": NS},
    err("backup_not_completed"),
    True,
)
case(
    "select-latest-namespace-mismatch-blocks",
    ALL,
    L,
    fn,
    {"inventory": [older, newer], "resource_type": "ManagedClusters", "namespace": "velero"},
    err("backup_namespace_mismatch"),
    True,
)
case(
    "select-latest-ambiguous-blocks",
    ALL,
    L,
    fn,
    {"inventory": [tie_a, tie_b], "resource_type": "ManagedClusters", "namespace": NS},
    err("latest_ambiguous"),
    True,
)
fn = "select_correlated_evidence"
case(
    "select-correlated-exact-returns-projection",
    ALL,
    C,
    fn,
    dict(corr([near, exact]), namespace=NS),
    ok(["selected", projection(exact)]),
)
case("select-correlated-none", ALL, C, fn, dict(corr([]), namespace=NS), ok(["none", None]))
case(
    "select-correlated-failed-exact-blocks",
    ALL,
    C,
    fn,
    dict(corr([near, exact_bad]), namespace=NS),
    err("backup_not_completed"),
    True,
)
case(
    "select-correlated-failed-fallback-blocks",
    ALL,
    C,
    fn,
    dict(corr([failed_near]), namespace=NS),
    err("backup_not_completed"),
    True,
)
case(
    "select-correlated-ambiguous-blocks",
    ALL,
    C,
    fn,
    dict(corr([near, near2]), namespace=NS),
    err("correlated_ambiguous"),
    True,
)

# --- Task 2b: child evidence (August §5, amendment-2 §§3-4) --------------------------------
REF_TABLES = {
    "name": {
        "2.14": "utils.go:127-134",
        "2.15": "utils.go:126-133",
        "2.16": "utils.go:126-133",
        "2.17": "utils.go:126-133",
        "5.0": "utils.go:126-133",
    },
    "owner": {
        "2.14": "restore.go:765",
        "2.15": "restore.go:765",
        "2.16": "restore.go:762",
        "2.17": "restore.go:848",
        "5.0": "restore.go:848",
    },
    "index": {
        "2.14": "restore_controller.go:410-423",
        "2.15": "restore_controller.go:410-423",
        "2.16": "restore_controller.go:412-425",
        "2.17": "restore_controller.go:535-548",
        "5.0": "restore_controller.go:535-548",
    },
    "status": {
        "2.14": "restore_controller.go:592-616",
        "2.15": "restore_controller.go:592-616",
        "2.16": "restore_controller.go:594-620",
        "2.17": "restore_controller.go:764-788",
        "5.0": "restore_controller.go:764-788",
    },
    "phases": {
        "2.14": "restore_types.go:29-41",
        "2.15": "restore_types.go:29-41",
        "2.16": "restore_types.go:29-41",
        "2.17": "restore_types.go:31-46",
        "5.0": "restore_types.go:31-46",
    },
    "cohort": {
        "2.14": "restore.go:212-300",
        "2.15": "restore.go:212-300",
        "2.16": "restore.go:212-300",
        "2.17": "restore.go:226-276",
        "5.0": "restore.go:226-276",
    },
    "only_mc": {
        "2.14": "restore.go:634-648",
        "2.15": "restore.go:634-648",
        "2.16": "restore.go:634-648",
        "2.17": "restore.go:712-751",
        "5.0": "restore.go:712-751",
    },
    "one_shot_types": {
        "2.14": "restore.go:636-648",
        "2.15": "restore.go:636-648",
        "2.16": "restore.go:636-648",
        "2.17": "restore.go:712-743",
        "5.0": "restore.go:712-743",
    },
    "substitute": {
        "2.14": "restore.go:694-697",
        "2.15": "restore.go:694-697",
        "2.16": "restore.go:694-697",
    },
    "ignore_missing": {
        "2.14": "restore.go:727-746",
        "2.15": "restore.go:727-746",
        "2.16": "restore.go:727-746",
    },
    "hive": {
        "2.14": "restore.go:530-566",
        "2.15": "restore.go:530-566",
        "2.16": "restore.go:530-566",
    },
    "active": {
        "2.17": "restore_controller.go:824-844",
        "5.0": "restore_controller.go:824-844",
    },
}


def refs2(lanes, *kinds):
    return [f"{lane}:{REF_TABLES[kind][lane]}" for lane in lanes for kind in kinds if lane in REF_TABLES[kind]]


R = "acm-restore"
RUID = "uid-acm-restore"
ACM_API = "cluster.open-cluster-management.io/v1beta1"


def owner_ref(api=ACM_API, kind="Restore", name=R, uid=RUID, controller=True):
    ref = {"apiVersion": api, "kind": kind, "name": name, "uid": uid, "blockOwnerDeletion": True}
    if controller is not ABSENT:
        ref["controller"] = controller
    return ref


def child(name, backup_name, phase="Completed", refs=None, namespace=NS, uid=None):
    metadata = {"name": name, "uid": uid if uid is not None else f"uid-{name}", "namespace": namespace}
    metadata["ownerReferences"] = [owner_ref()] if refs is None else refs
    status = {} if phase is ABSENT else {"phase": phase}
    return {
        "apiVersion": "velero.io/v1",
        "kind": "Restore",
        "metadata": metadata,
        "spec": {"backupName": backup_name},
        "status": status,
    }


def entry(raw):
    return {
        "namespace": raw["metadata"]["namespace"],
        "name": raw["metadata"]["name"],
        "uid": raw["metadata"]["uid"],
        "backup_name": raw["spec"]["backupName"],
        "phase": "Completed",
    }


def lists(**by_category):
    out = {key: [] for key in VELERO_LISTS}
    for key, raws in by_category.items():
        out[key] = sorted((entry(raw) for raw in raws), key=lambda item: item["name"])
    return out


VELERO_LISTS = [
    "managed_clusters",
    "credentials",
    "resources",
    "resources_generic",
    "activation_credentials",
    "activation_resources",
    "activation_resources_generic",
]
MC_B = "acm-managed-clusters-schedule-20240101120000"
CRED_B = "acm-credentials-schedule-20240101120000"
RES_B = "acm-resources-schedule-20240101120000"
GEN_B = "acm-resources-generic-schedule-20240101120000"


def gname(backup_name, active=False):
    return (f"{R}-{backup_name}")[:252] + ("-active" if active else "")


def proj(name):
    return projection(backup(name))


def status4(mc="", cred="", res="", gen=""):
    return {
        "veleroManagedClustersRestoreName": mc,
        "veleroCredentialsRestoreName": cred,
        "veleroResourcesRestoreName": res,
        "veleroGenericResourcesRestoreName": gen,
    }


# generated_child_name ------------------------------------------------------------------------
fn = "generated_child_name"
case("child-name-plain", ALL, refs2(ALL, "name"), fn, {"acm_restore_name": R, "backup_name": MC_B}, ok(gname(MC_B)))
long_restore = "r" * 200
long_backup = "b" * 51
case(
    "child-name-252-kept",
    ALL,
    refs2(ALL, "name"),
    fn,
    {"acm_restore_name": long_restore, "backup_name": long_backup},
    ok(long_restore + "-" + long_backup),
)
case(
    "child-name-253-truncated",
    ALL,
    refs2(ALL, "name"),
    fn,
    {"acm_restore_name": long_restore, "backup_name": long_backup + "c"},
    ok(long_restore + "-" + long_backup),
)
case(
    "child-name-active-appended-after-truncation",
    V17,
    refs2(V17, "name", "active"),
    fn,
    {"acm_restore_name": long_restore, "backup_name": long_backup + "cdef", "active_suffix": True},
    ok(long_restore + "-" + long_backup + "-active"),
)
for label, restore_name, backup_name in [("empty-restore", "", MC_B), ("empty-backup", R, ""), ("null", None, MC_B)]:
    case(
        f"child-name-{label}-rejected",
        ALL,
        [],
        fn,
        {"acm_restore_name": restore_name, "backup_name": backup_name},
        err("malformed_child_name_input"),
        True,
    )

# validate_velero_child / is_owned_by -----------------------------------------------------------
OWN = refs2(ALL, "owner", "index")
fn = "validate_velero_child"
good_child = child(gname(MC_B), MC_B)


def vchild(raw, expected=MC_B, owner_name=R, owner_uid=RUID, namespace=NS):
    return {
        "raw": raw,
        "namespace": namespace,
        "owner_name": owner_name,
        "owner_uid": owner_uid,
        "expected_backup_name": expected,
    }


case("child-valid-five-fields", ALL, OWN, fn, vchild(good_child), ok(entry(good_child)))
for label, api in [("v1", "cluster.open-cluster-management.io/v1"), ("v2", "cluster.open-cluster-management.io/v2")]:
    raw = child(gname(MC_B), MC_B, refs=[owner_ref(api=api)])
    case(f"child-owner-served-version-{label}-accepted", ALL, OWN, fn, vchild(raw), ok(entry(raw)), True)
raw = child(
    gname(MC_B),
    MC_B,
    refs=[owner_ref(controller=False), owner_ref(api="v1", kind="ConfigMap", name="x", controller=False)],
)
raw["metadata"]["ownerReferences"].append(owner_ref())
case("child-owner-non-controller-refs-ignored", ALL, OWN, fn, vchild(raw), ok(entry(raw)), True)
for label, ref in [
    ("group", owner_ref(api="velero.io/v1")),
    ("core-group", owner_ref(api="v1")),
    ("no-version", owner_ref(api="cluster.open-cluster-management.io/")),
    ("kind", owner_ref(kind="BackupSchedule")),
    ("name", owner_ref(name="other-restore")),
    ("uid", owner_ref(uid="uid-other")),
]:
    raw = child(gname(MC_B), MC_B, refs=[ref])
    case(f"child-owner-wrong-{label}", ALL, OWN, fn, vchild(raw), err("velero_restore_owner_mismatch"), True)
for label, owner_refs in [
    ("no-refs", []),
    ("controller-absent", [owner_ref(controller=ABSENT)]),
    ("controller-false", [owner_ref(controller=False)]),
]:
    raw = child(gname(MC_B), MC_B, refs=owner_refs)
    case(f"child-owner-{label}", ALL, OWN, fn, vchild(raw), err("velero_restore_owner_missing"), True)
raw = child(gname(MC_B), MC_B, refs=[owner_ref(controller="true")])
case("child-owner-controller-not-boolean", ALL, OWN, fn, vchild(raw), err("malformed_velero_restore"), True)
raw = child(gname(MC_B), MC_B)
del raw["metadata"]["ownerReferences"]
case("child-owner-refs-absent", ALL, OWN, fn, vchild(raw), err("velero_restore_owner_missing"), True)
for label, owner_refs in [
    ("duplicate", [owner_ref(), owner_ref()]),
    ("conflicting", [owner_ref(), owner_ref(name="other-restore", uid="uid-other")]),
]:
    raw = child(gname(MC_B), MC_B, refs=owner_refs)
    case(f"child-owner-{label}-controllers", ALL, OWN, fn, vchild(raw), err("velero_restore_owner_ambiguous"), True)
raw = child(gname(MC_B), CRED_B)
case("child-wrong-backup-name", ALL, OWN, fn, vchild(raw), err("velero_restore_backup_mismatch"), True)
for label, phase in [
    ("partially-failed", "PartiallyFailed"),
    ("failed", "Failed"),
    ("failed-validation", "FailedValidation"),
    ("in-progress", "InProgress"),
    ("new", "New"),
    ("empty", ""),
    ("lowercase", "completed"),
]:
    raw = child(gname(MC_B), MC_B, phase=phase)
    case(f"child-phase-{label}", ALL, OWN, fn, vchild(raw), err("velero_restore_not_completed"), True)
for label, phase in [("absent", ABSENT), ("null", None)]:
    raw = child(gname(MC_B), MC_B, phase=phase)
    case(f"child-phase-{label}", ALL, OWN, fn, vchild(raw), err("velero_restore_phase_missing"), True)
for label, phase in [("list", []), ("integer", 1), ("object", {})]:
    raw = child(gname(MC_B), MC_B, phase=phase)
    case(f"child-phase-{label}-malformed", ALL, OWN, fn, vchild(raw), err("velero_restore_phase_malformed"), True)
raw = child(gname(MC_B), MC_B, namespace="velero")
case("child-namespace-mismatch", ALL, OWN, fn, vchild(raw), err("velero_restore_namespace_mismatch"), True)
raw = child(gname(MC_B), MC_B, uid="")
case("child-empty-uid", ALL, OWN, fn, vchild(raw), err("malformed_velero_restore"), True)
raw = child("", MC_B)
case("child-empty-name", ALL, OWN, fn, vchild(raw), err("malformed_velero_restore"), True)
raw = child(gname(MC_B), MC_B)
del raw["spec"]["backupName"]
case("child-backup-name-absent", ALL, OWN, fn, vchild(raw), err("malformed_velero_restore"), True)
raw = child(gname(MC_B), MC_B, refs="not-a-list")
case("child-owner-refs-not-a-list", ALL, OWN, fn, vchild(raw), err("malformed_velero_restore"), True)
case("child-not-an-object", ALL, OWN, fn, vchild([]), err("malformed_velero_restore"), True)
case(
    "child-empty-expectation-rejected",
    ALL,
    OWN,
    fn,
    vchild(good_child, owner_uid=""),
    err("malformed_child_expectation"),
    True,
)

fn = "is_owned_by"
for label, owner_refs, expected in [
    ("exact", [owner_ref()], True),
    ("same-uid-other-kind", [owner_ref(kind="BackupSchedule")], False),
    ("same-uid-other-group", [owner_ref(api="velero.io/v1")], False),
    ("same-name-other-uid", [owner_ref(uid="uid-previous")], False),
    ("other-served-version", [owner_ref(api="cluster.open-cluster-management.io/v1")], True),
    ("second-controller-ours", [owner_ref(name="other-restore", uid="uid-other"), owner_ref()], True),
    ("same-name-other-group", [owner_ref(api="velero.io/v1", uid="uid-other")], False),
    ("unrelated", [owner_ref(name="other-restore", uid="uid-other")], False),
    ("non-controller", [owner_ref(controller=False)], False),
    ("no-refs", [], False),
]:
    case(
        f"owned-by-{label}",
        ALL,
        OWN,
        fn,
        {"raw": child(gname(MC_B), MC_B, refs=owner_refs), "owner_name": R, "owner_uid": RUID},
        ok(expected),
        False,
    )
case(
    "owned-by-malformed-refs",
    ALL,
    OWN,
    fn,
    {"raw": child(gname(MC_B), MC_B, refs=[None]), "owner_name": R, "owner_uid": RUID},
    err("malformed_velero_restore"),
    True,
)

# passive_patch_cohort ---------------------------------------------------------------------------
fn = "passive_patch_cohort"
hist_failed = child(f"{R}-acm-credentials-schedule-20231231120000", "acm-credentials-schedule-20231231120000", "Failed")
cur_mc = child(gname(MC_B), MC_B)
cur_cred = child(gname(CRED_B), CRED_B)
cur_cred_active = child(gname(CRED_B, True), CRED_B)
case(
    "cohort-legacy-is-entire-owner-list",
    LEGACY,
    refs2(LEGACY, "cohort", "index"),
    fn,
    {
        "controller_contract": "legacy_2_12_2_16",
        "owner_children": [hist_failed, cur_mc],
        "status_names": status4(mc=gname(MC_B)),
    },
    ok([hist_failed, cur_mc]),
)
case(
    "cohort-2.17-all-status-empty-is-entire-owner-list",
    V17,
    refs2(V17, "cohort"),
    fn,
    {"controller_contract": "active_2_17", "owner_children": [hist_failed, cur_mc], "status_names": status4()},
    ok([hist_failed, cur_mc]),
)
case(
    "cohort-2.17-current-and-active-variants",
    V17,
    refs2(V17, "cohort"),
    fn,
    {
        "controller_contract": "active_2_17",
        "owner_children": [cur_cred_active, hist_failed, cur_mc, cur_cred],
        "status_names": status4(mc=gname(MC_B), cred=gname(CRED_B)),
    },
    ok([cur_cred_active, cur_mc, cur_cred]),
)
case(
    "cohort-2.17-active-status-includes-base",
    V17,
    refs2(V17, "cohort"),
    fn,
    {
        "controller_contract": "active_2_17",
        "owner_children": [cur_cred, cur_cred_active, hist_failed],
        "status_names": status4(cred=gname(CRED_B, True)),
    },
    ok([cur_cred, cur_cred_active]),
)
x2 = child("x-active-active", CRED_B)
x1 = child("x-active", CRED_B)
x0 = child("x", CRED_B)
case(
    "cohort-2.17-active-stripped-once",
    V17,
    refs2(V17, "cohort"),
    fn,
    {
        "controller_contract": "active_2_17",
        "owner_children": [x0, x1, x2],
        "status_names": status4(cred="x-active-active"),
    },
    ok([x2]),
)
case(
    "cohort-2.17-active-base-matches-double",
    V17,
    refs2(V17, "cohort"),
    fn,
    {"controller_contract": "active_2_17", "owner_children": [x0, x1, x2], "status_names": status4(cred="x-active")},
    ok([x0, x1]),
)
inner = child("a-active-b", CRED_B)
inner_stripped = child("a-b", CRED_B)
case(
    "cohort-2.17-inner-active-not-stripped",
    V17,
    refs2(V17, "cohort"),
    fn,
    {
        "controller_contract": "active_2_17",
        "owner_children": [inner, inner_stripped],
        "status_names": status4(cred="a-active-b"),
    },
    ok([inner]),
)
case(
    "cohort-unknown-contract",
    ALL,
    [],
    fn,
    {"controller_contract": "legacy", "owner_children": [], "status_names": status4()},
    err("unknown_controller_contract"),
    True,
)
case(
    "cohort-status-names-extra-key",
    ALL,
    [],
    fn,
    {"controller_contract": "active_2_17", "owner_children": [], "status_names": dict(status4(), phase="Enabled")},
    err("malformed_status_names"),
    True,
)
case(
    "cohort-status-name-not-string",
    ALL,
    [],
    fn,
    {
        "controller_contract": "active_2_17",
        "owner_children": [],
        "status_names": dict(status4(), veleroResourcesRestoreName=None),
    },
    err("malformed_status_names"),
    True,
)
case(
    "cohort-duplicate-child-name",
    ALL,
    [],
    fn,
    {"controller_contract": "legacy_2_12_2_16", "owner_children": [cur_mc, cur_mc], "status_names": status4()},
    err("malformed_owner_children"),
    True,
)

# acm_phase_accepts ------------------------------------------------------------------------------
fn = "acm_phase_accepts"
for contract, lanes in (("legacy_2_12_2_16", LEGACY), ("active_2_17", V17)):
    for kind in ("passive_restore", "full_restore", "passive_patch"):
        for phase in (
            "Finished",
            "Enabled",
            "EnabledWithErrors",
            "FinishedWithErrors",
            "Error",
            "Unknown",
            "Running",
            "",
            None,
            7,
        ):
            accepted = phase == "Finished" or (kind == "passive_patch" and phase == "Enabled")
            case(
                f"acm-phase-{contract}-{kind}-{phase}",
                lanes,
                refs2(lanes, "phases"),
                fn,
                {"mutation_kind": kind, "controller_contract": contract, "phase": phase},
                ok(accepted),
                not accepted,
            )
case(
    "acm-phase-unknown-kind",
    ALL,
    [],
    fn,
    {"mutation_kind": "sync", "controller_contract": "active_2_17", "phase": "Finished"},
    err("unsupported_mutation_kind"),
    True,
)

# one_shot_required_predictions / freeze_one_shot_backups -----------------------------------------
fn = "one_shot_required_predictions"


def req(resource_type, selection, decision, freeze_as, source_category=None):
    return {
        "resource_type": resource_type,
        "selection": selection,
        "source_category": source_category,
        "decision": decision,
        "freeze_as": freeze_as,
    }


PASSIVE_LEGACY_REQS = [
    req("ManagedClusters", "latest", "required", "managed_clusters"),
    req("Credentials", "latest", "required", "activation_credentials"),
    req("ResourcesGeneric", "latest", "optional", "activation_resources_generic"),
]
FULL_COMMON_REQS = [
    req("ManagedClusters", "concrete", "required", "managed_clusters"),
    req("Credentials", "concrete", "required", "credentials"),
    req("Resources", "concrete", "required", "resources"),
    req("ResourcesGeneric", "correlated", "required", "resources_generic", "resources"),
]
case(
    "predictions-passive-restore-legacy",
    LEGACY,
    refs2(LEGACY, "one_shot_types", "substitute", "ignore_missing"),
    fn,
    {"mutation_kind": "passive_restore", "controller_contract": "legacy_2_12_2_16"},
    ok(PASSIVE_LEGACY_REQS),
)
case(
    "predictions-passive-restore-2.17",
    V17,
    refs2(V17, "one_shot_types"),
    fn,
    {"mutation_kind": "passive_restore", "controller_contract": "active_2_17"},
    ok([req("ManagedClusters", "latest", "required", "managed_clusters")]),
)
case(
    "predictions-full-restore-legacy",
    LEGACY,
    refs2(LEGACY, "hive", "ignore_missing"),
    fn,
    {"mutation_kind": "full_restore", "controller_contract": "legacy_2_12_2_16"},
    ok(
        FULL_COMMON_REQS
        + [
            req("CredentialsHive", "correlated", "none_required", None, "credentials"),
            req("CredentialsCluster", "correlated", "none_required", None, "credentials"),
        ]
    ),
    True,
)
case(
    "predictions-full-restore-2.17",
    V17,
    refs2(V17, "one_shot_types", "active"),
    fn,
    {"mutation_kind": "full_restore", "controller_contract": "active_2_17"},
    ok(
        FULL_COMMON_REQS
        + [
            req("CredentialsActive", "correlated", "equals", "credentials", "credentials"),
            req("ResourcesGenericActive", "correlated", "equals", "resources_generic", "resources"),
        ]
    ),
)
for label, kind, contract, code in [
    ("passive-patch", "passive_patch", "active_2_17", "unsupported_mutation_kind"),
    ("unknown-kind", "restore", "active_2_17", "unsupported_mutation_kind"),
    ("unknown-contract", "full_restore", "active_2_18", "unknown_controller_contract"),
]:
    case(
        f"predictions-{label}-rejected",
        ALL,
        [],
        fn,
        {"mutation_kind": kind, "controller_contract": contract},
        err(code),
        True,
    )

fn = "freeze_one_shot_backups"
PR_L = refs2(LEGACY, "one_shot_types", "substitute", "ignore_missing") + refs(LEGACY, "latest")
mc_b = backup(MC_B)
cred_b = backup(CRED_B)
res_b = backup(RES_B)
gen_b = backup(GEN_B)
gen_new = backup("acm-resources-generic-schedule-20240101130000", start="2024-01-01T13:00:00Z")


def freeze(kind, contract, inventory, concrete=None):
    return {
        "mutation_kind": kind,
        "controller_contract": contract,
        "inventory": inventory,
        "namespace": NS,
        "concrete_backups": concrete,
    }


case(
    "freeze-passive-legacy-with-generic",
    LEGACY,
    PR_L,
    fn,
    freeze("passive_restore", "legacy_2_12_2_16", [mc_b, cred_b, gen_b, res_b]),
    ok(
        {
            "managed_clusters": projection(mc_b),
            "activation_credentials": projection(cred_b),
            "activation_resources_generic": projection(gen_b),
        }
    ),
)
case(
    "freeze-passive-legacy-without-generic",
    LEGACY,
    PR_L,
    fn,
    freeze("passive_restore", "legacy_2_12_2_16", [mc_b, cred_b, res_b]),
    ok({"managed_clusters": projection(mc_b), "activation_credentials": projection(cred_b)}),
)
case(
    "freeze-passive-legacy-generic-newest-of-two",
    LEGACY,
    PR_L,
    fn,
    freeze("passive_restore", "legacy_2_12_2_16", [mc_b, cred_b, gen_b, gen_new]),
    ok(
        {
            "managed_clusters": projection(mc_b),
            "activation_credentials": projection(cred_b),
            "activation_resources_generic": projection(gen_new),
        }
    ),
)
case(
    "freeze-passive-legacy-generic-tie-blocks",
    LEGACY,
    PR_L,
    fn,
    freeze("passive_restore", "legacy_2_12_2_16", [mc_b, cred_b, gen_b, backup(GEN_B + "0")]),
    err("latest_ambiguous"),
    True,
)
case(
    "freeze-passive-legacy-credentials-missing-blocks",
    LEGACY,
    PR_L,
    fn,
    freeze("passive_restore", "legacy_2_12_2_16", [mc_b, gen_b]),
    err("required_prediction_missing"),
)
case(
    "freeze-passive-2.17-only-managed-clusters",
    V17,
    refs2(V17, "one_shot_types") + refs(V17, "latest"),
    fn,
    freeze("passive_restore", "active_2_17", [mc_b, cred_b, gen_b, res_b]),
    ok({"managed_clusters": projection(mc_b)}),
)
case(
    "freeze-passive-2.17-managed-clusters-missing-blocks",
    V17,
    refs2(V17, "one_shot_types") + refs(V17, "latest"),
    fn,
    freeze("passive_restore", "active_2_17", [cred_b]),
    err("required_prediction_missing"),
)
case(
    "freeze-passive-rejects-concrete-backups",
    V17,
    [],
    fn,
    freeze("passive_restore", "active_2_17", [mc_b], {"managed_clusters": projection(mc_b)}),
    err("concrete_backups_invalid"),
    True,
)
FULL_CONCRETE = {
    "managed_clusters": projection(mc_b),
    "credentials": projection(cred_b),
    "resources": projection(res_b),
}
FULL_FROZEN = dict(FULL_CONCRETE, resources_generic=projection(gen_b))
for lanes, contract in ((LEGACY, "legacy_2_12_2_16"), (V17, "active_2_17")):
    tag = "legacy" if contract.startswith("legacy") else "2.17"
    case(
        f"freeze-full-{tag}",
        lanes,
        refs(lanes, "correlated"),
        fn,
        freeze("full_restore", contract, [mc_b, cred_b, res_b, gen_b], FULL_CONCRETE),
        ok(FULL_FROZEN),
    )
    case(
        f"freeze-full-{tag}-generic-missing-blocks",
        lanes,
        refs(lanes, "correlated"),
        fn,
        freeze("full_restore", contract, [mc_b, cred_b, res_b], FULL_CONCRETE),
        err("required_prediction_missing"),
        True,
    )
    case(
        f"freeze-full-{tag}-concrete-missing-category",
        lanes,
        [],
        fn,
        freeze("full_restore", contract, [mc_b, cred_b, res_b, gen_b], {"managed_clusters": projection(mc_b)}),
        err("concrete_backups_invalid"),
        True,
    )
hive_b = backup("acm-credentials-hive-schedule-20240101120000")
cluster_b = backup("acm-credentials-cluster-schedule-20240101120010", start="2024-01-01T12:00:10Z")
cluster_failed = backup("acm-credentials-cluster-schedule-20240101120000", phase="Failed")
for label, extra in [("hive-exact", hive_b), ("cluster-fallback", cluster_b), ("cluster-failed-exact", cluster_failed)]:
    case(
        f"freeze-full-legacy-{label}-selected-blocks",
        LEGACY,
        refs2(LEGACY, "hive") + refs(LEGACY, "correlated"),
        fn,
        freeze("full_restore", "legacy_2_12_2_16", [mc_b, cred_b, res_b, gen_b, extra], FULL_CONCRETE),
        err("legacy_credential_variant_selected"),
        True,
    )
case(
    "freeze-full-2.17-ignores-hive-backup",
    V17,
    refs(V17, "correlated"),
    fn,
    freeze("full_restore", "active_2_17", [mc_b, cred_b, res_b, gen_b, hive_b], FULL_CONCRETE),
    ok(FULL_FROZEN),
)
odd_cred = backup("acm-credentials-schedule-manual-x")
odd_active = backup("acm-credentials-schedule-x")
case(
    "freeze-full-2.17-active-prediction-differs-blocks",
    V17,
    refs2(V17, "active") + refs(V17, "correlated"),
    fn,
    freeze(
        "full_restore",
        "active_2_17",
        [mc_b, odd_cred, res_b, gen_b, odd_active],
        dict(FULL_CONCRETE, credentials=projection(odd_cred)),
    ),
    err("active_prediction_mismatch"),
    True,
)
nohyphen_cred = backup("acmcredentials")
case(
    "freeze-full-2.17-active-prediction-none-blocks",
    V17,
    refs2(V17, "active") + refs(V17, "correlated"),
    fn,
    freeze(
        "full_restore",
        "active_2_17",
        [mc_b, nohyphen_cred, res_b, gen_b],
        dict(FULL_CONCRETE, credentials=projection(nohyphen_cred)),
    ),
    err("active_prediction_mismatch"),
    True,
)

# predict_one_shot_child_names ------------------------------------------------------------------
fn = "predict_one_shot_child_names"
PASSIVE_LEGACY_FROZEN = {
    "managed_clusters": proj(MC_B),
    "activation_credentials": proj(CRED_B),
    "activation_resources_generic": proj(GEN_B),
}


def names_input(kind, contract, frozen, restore_name=R):
    return {
        "mutation_kind": kind,
        "controller_contract": contract,
        "acm_restore_name": restore_name,
        "frozen_backups": frozen,
    }


case(
    "names-passive-legacy",
    LEGACY,
    refs2(LEGACY, "name", "status"),
    fn,
    names_input("passive_restore", "legacy_2_12_2_16", PASSIVE_LEGACY_FROZEN),
    ok({"ManagedClusters": gname(MC_B), "Credentials": gname(CRED_B), "ResourcesGeneric": gname(GEN_B)}),
)
case(
    "names-full-2.17",
    V17,
    refs2(V17, "name", "active"),
    fn,
    names_input("full_restore", "active_2_17", FULL_FROZEN),
    ok(
        {
            "ManagedClusters": gname(MC_B),
            "Credentials": gname(CRED_B),
            "Resources": gname(RES_B),
            "ResourcesGeneric": gname(GEN_B),
            "CredentialsActive": gname(CRED_B, True),
            "ResourcesGenericActive": gname(GEN_B, True),
        }
    ),
)
# 248 characters + "-acm" fills the 252-character budget, so every role truncates to one name.
colliding_restore = "r" * 248
for lanes, kind, contract, frozen in [
    (LEGACY, "passive_restore", "legacy_2_12_2_16", PASSIVE_LEGACY_FROZEN),
    (LEGACY, "full_restore", "legacy_2_12_2_16", FULL_FROZEN),
    (V17, "full_restore", "active_2_17", FULL_FROZEN),
]:
    tag = "legacy" if contract.startswith("legacy") else "2.17"
    case(
        f"names-{kind}-{tag}-truncation-collision-blocks",
        lanes,
        refs2(lanes, "name"),
        fn,
        names_input(kind, contract, frozen, colliding_restore),
        err("generated_name_collision"),
        True,
    )
case(
    "names-passive-2.17-single-role-never-collides",
    V17,
    refs2(V17, "name"),
    fn,
    names_input("passive_restore", "active_2_17", {"managed_clusters": proj(MC_B)}, colliding_restore),
    ok({"ManagedClusters": (colliding_restore + "-" + MC_B)[:252]}),
)
case(
    "names-frozen-category-not-allowed",
    V17,
    [],
    fn,
    names_input("passive_restore", "active_2_17", PASSIVE_LEGACY_FROZEN),
    err("frozen_backups_invalid"),
    True,
)

# one_shot_completion -----------------------------------------------------------------------------
fn = "one_shot_completion"
c_mc = child(gname(MC_B), MC_B)
c_cred = child(gname(CRED_B), CRED_B)
c_res = child(gname(RES_B), RES_B)
c_gen = child(gname(GEN_B), GEN_B)
c_cred_act = child(gname(CRED_B, True), CRED_B)
c_gen_act = child(gname(GEN_B, True), GEN_B)


def one_shot(kind, contract, frozen, status, children, phase="Finished"):
    return {
        "mutation_kind": kind,
        "controller_contract": contract,
        "acm_restore_name": R,
        "acm_restore_uid": RUID,
        "namespace": NS,
        "frozen_backups": frozen,
        "status_names": status,
        "namespace_restores": children,
        "acm_phase": phase,
    }


OS_L = refs2(LEGACY, "status", "owner", "one_shot_types")
OS_17 = refs2(V17, "status", "owner", "one_shot_types", "active")
PL = ("passive_restore", "legacy_2_12_2_16")
PASSIVE_LEGACY_STATUS = status4(mc=gname(MC_B), cred=gname(CRED_B), gen=gname(GEN_B))
case(
    "one-shot-passive-legacy-with-generic",
    LEGACY,
    OS_L,
    fn,
    one_shot(*PL, PASSIVE_LEGACY_FROZEN, PASSIVE_LEGACY_STATUS, [c_gen, c_mc, c_cred]),
    ok(lists(managed_clusters=[c_mc], activation_credentials=[c_cred], activation_resources_generic=[c_gen])),
)
PASSIVE_LEGACY_NO_GEN = {"managed_clusters": proj(MC_B), "activation_credentials": proj(CRED_B)}
case(
    "one-shot-passive-legacy-without-generic",
    LEGACY,
    OS_L,
    fn,
    one_shot(*PL, PASSIVE_LEGACY_NO_GEN, status4(mc=gname(MC_B), cred=gname(CRED_B)), [c_mc, c_cred]),
    ok(lists(managed_clusters=[c_mc], activation_credentials=[c_cred])),
)
case(
    "one-shot-passive-legacy-generic-absent-but-published-blocks",
    LEGACY,
    OS_L,
    fn,
    one_shot(*PL, PASSIVE_LEGACY_NO_GEN, PASSIVE_LEGACY_STATUS, [c_mc, c_cred, c_gen]),
    err("unexpected_status_name"),
    True,
)
case(
    "one-shot-passive-legacy-generic-absent-but-owner-child-blocks",
    LEGACY,
    OS_L,
    fn,
    one_shot(*PL, PASSIVE_LEGACY_NO_GEN, status4(mc=gname(MC_B), cred=gname(CRED_B)), [c_mc, c_cred, c_gen]),
    err("owner_child_unfrozen_backup"),
    True,
)
no_backup_child = child(f"{R}-extra", MC_B)
del no_backup_child["spec"]["backupName"]
case(
    "one-shot-passive-legacy-owner-child-without-backup-name-blocks",
    LEGACY,
    OS_L,
    fn,
    one_shot(*PL, PASSIVE_LEGACY_NO_GEN, status4(mc=gname(MC_B), cred=gname(CRED_B)), [c_mc, c_cred, no_backup_child]),
    err("malformed_velero_restore"),
    True,
)
case(
    "one-shot-passive-legacy-credentials-status-missing-blocks",
    LEGACY,
    OS_L,
    fn,
    one_shot(*PL, PASSIVE_LEGACY_NO_GEN, status4(mc=gname(MC_B)), [c_mc, c_cred]),
    err("required_status_name_missing"),
    True,
)
case(
    "one-shot-passive-legacy-status-child-not-owned-blocks",
    LEGACY,
    OS_L,
    fn,
    one_shot(*PL, PASSIVE_LEGACY_NO_GEN, status4(mc=gname(MC_B), cred=gname(CRED_B)), [c_mc]),
    err("required_child_missing"),
    True,
)
case(
    "one-shot-passive-legacy-empty-owner-list-blocks",
    LEGACY,
    OS_L,
    fn,
    one_shot(*PL, PASSIVE_LEGACY_NO_GEN, status4(mc=gname(MC_B), cred=gname(CRED_B)), []),
    err("required_child_missing"),
    True,
)
newer_mc = child(f"{R}-acm-managed-clusters-schedule-20240101130000", "acm-managed-clusters-schedule-20240101130000")
case(
    "one-shot-passive-legacy-status-child-bound-to-unfrozen-backup-blocks",
    LEGACY,
    OS_L,
    fn,
    one_shot(
        *PL, PASSIVE_LEGACY_NO_GEN, status4(mc=newer_mc["metadata"]["name"], cred=gname(CRED_B)), [newer_mc, c_cred]
    ),
    err("velero_restore_backup_mismatch"),
    True,
)
case(
    "one-shot-passive-legacy-extra-owner-child-unfrozen-backup-blocks",
    LEGACY,
    OS_L,
    fn,
    one_shot(*PL, PASSIVE_LEGACY_NO_GEN, status4(mc=gname(MC_B), cred=gname(CRED_B)), [c_mc, c_cred, newer_mc]),
    err("owner_child_unfrozen_backup"),
    True,
)
case(
    "one-shot-passive-legacy-finished-with-errors-blocks",
    LEGACY,
    OS_L,
    fn,
    one_shot(
        *PL, PASSIVE_LEGACY_NO_GEN, status4(mc=gname(MC_B), cred=gname(CRED_B)), [c_mc, c_cred], "FinishedWithErrors"
    ),
    err("acm_phase_not_accepted"),
    True,
)
case(
    "one-shot-passive-legacy-enabled-blocks",
    LEGACY,
    OS_L,
    fn,
    one_shot(*PL, PASSIVE_LEGACY_NO_GEN, status4(mc=gname(MC_B), cred=gname(CRED_B)), [c_mc, c_cred], "Enabled"),
    err("acm_phase_not_accepted"),
    True,
)
case(
    "one-shot-passive-2.17-only-managed-clusters",
    V17,
    OS_17,
    fn,
    one_shot("passive_restore", "active_2_17", {"managed_clusters": proj(MC_B)}, status4(mc=gname(MC_B)), [c_mc]),
    ok(lists(managed_clusters=[c_mc])),
)
case(
    "one-shot-passive-2.17-credentials-child-unfrozen-blocks",
    V17,
    OS_17,
    fn,
    one_shot(
        "passive_restore",
        "active_2_17",
        {"managed_clusters": proj(MC_B)},
        status4(mc=gname(MC_B), cred=gname(CRED_B)),
        [c_mc, c_cred],
    ),
    err("owner_child_unfrozen_backup"),
    True,
)
case(
    "one-shot-passive-2.17-legacy-category-rejected",
    V17,
    [],
    fn,
    one_shot("passive_restore", "active_2_17", PASSIVE_LEGACY_NO_GEN, status4(mc=gname(MC_B)), [c_mc]),
    err("frozen_backups_invalid"),
    True,
)
failed_mc = child(gname(MC_B), MC_B, phase="PartiallyFailed")
case(
    "one-shot-passive-2.17-partially-failed-blocks",
    V17,
    OS_17,
    fn,
    one_shot("passive_restore", "active_2_17", {"managed_clusters": proj(MC_B)}, status4(mc=gname(MC_B)), [failed_mc]),
    err("velero_restore_not_completed"),
    True,
)
FULL_STATUS = status4(mc=gname(MC_B), cred=gname(CRED_B), res=gname(RES_B), gen=gname(GEN_B))
FL = ("full_restore", "legacy_2_12_2_16")
F17 = ("full_restore", "active_2_17")
case(
    "one-shot-full-legacy",
    LEGACY,
    OS_L,
    fn,
    one_shot(*FL, FULL_FROZEN, FULL_STATUS, [c_mc, c_cred, c_res, c_gen]),
    ok(lists(managed_clusters=[c_mc], credentials=[c_cred], resources=[c_res], resources_generic=[c_gen])),
)
case(
    "one-shot-full-legacy-generic-status-missing-blocks",
    LEGACY,
    OS_L,
    fn,
    one_shot(*FL, FULL_FROZEN, dict(FULL_STATUS, veleroGenericResourcesRestoreName=""), [c_mc, c_cred, c_res, c_gen]),
    err("required_status_name_missing"),
    True,
)
FULL_17_CHILDREN = [c_mc, c_cred, c_cred_act, c_res, c_gen, c_gen_act]
case(
    "one-shot-full-2.17",
    V17,
    OS_17,
    fn,
    one_shot(*F17, FULL_FROZEN, FULL_STATUS, FULL_17_CHILDREN),
    ok(
        lists(
            managed_clusters=[c_mc],
            credentials=[c_cred, c_cred_act],
            resources=[c_res],
            resources_generic=[c_gen, c_gen_act],
        )
    ),
)
case(
    "one-shot-full-2.17-credentials-active-missing-blocks",
    V17,
    OS_17,
    fn,
    one_shot(*F17, FULL_FROZEN, FULL_STATUS, [c for c in FULL_17_CHILDREN if c is not c_cred_act]),
    err("active_child_missing"),
    True,
)
case(
    "one-shot-full-2.17-generic-active-missing-blocks",
    V17,
    OS_17,
    fn,
    one_shot(*F17, FULL_FROZEN, FULL_STATUS, [c for c in FULL_17_CHILDREN if c is not c_gen_act]),
    err("active_child_missing"),
    True,
)
c_cred_act_failed = child(gname(CRED_B, True), CRED_B, phase="Failed")
case(
    "one-shot-full-2.17-credentials-active-failed-blocks",
    V17,
    OS_17,
    fn,
    one_shot(*F17, FULL_FROZEN, FULL_STATUS, [c_mc, c_cred, c_cred_act_failed, c_res, c_gen, c_gen_act]),
    err("velero_restore_not_completed"),
    True,
)
c_gen_act_dup = child(gname(GEN_B, True) + "-2", GEN_B)
case(
    "one-shot-full-2.17-generic-active-duplicated-blocks",
    V17,
    OS_17,
    fn,
    one_shot(*F17, FULL_FROZEN, FULL_STATUS, FULL_17_CHILDREN + [c_gen_act_dup]),
    err("active_child_ambiguous"),
    True,
)
c_cred_act_foreign = child(gname(CRED_B, True), CRED_B, refs=[owner_ref(uid="uid-other")])
case(
    "one-shot-full-2.17-active-child-foreign-owner-blocks",
    V17,
    OS_17,
    fn,
    one_shot(*F17, FULL_FROZEN, FULL_STATUS, [c_mc, c_cred, c_cred_act_foreign, c_res, c_gen, c_gen_act]),
    err("active_child_missing"),
    True,
)
case(
    "one-shot-full-2.17-running-blocks",
    V17,
    OS_17,
    fn,
    one_shot(*F17, FULL_FROZEN, FULL_STATUS, FULL_17_CHILDREN, "Running"),
    err("acm_phase_not_accepted"),
    True,
)
case(
    "one-shot-full-legacy-status-name-resolves-to-other-role-blocks",
    LEGACY,
    OS_L,
    fn,
    one_shot(
        *FL, FULL_FROZEN, dict(FULL_STATUS, veleroResourcesRestoreName=gname(CRED_B)), [c_mc, c_cred, c_res, c_gen]
    ),
    err("velero_restore_backup_mismatch"),
    True,
)
case(
    "one-shot-passive-patch-kind-rejected",
    ALL,
    [],
    fn,
    one_shot("passive_patch", "active_2_17", {"managed_clusters": proj(MC_B)}, status4(mc=gname(MC_B)), [c_mc]),
    err("unsupported_mutation_kind"),
    True,
)

# passive_patch_completion ---------------------------------------------------------------------------
fn = "passive_patch_completion"
ACT_CRED_B = "acm-credentials-schedule-20240102120000"
ACT_RES_B = "acm-resources-schedule-20240102120000"
ACT_GEN_B = "acm-resources-generic-schedule-20240102120000"
PATCH_FROZEN = {
    "managed_clusters": proj(MC_B),
    "activation_credentials": proj(ACT_CRED_B),
    "activation_resources": proj(ACT_RES_B),
    "activation_resources_generic": proj(ACT_GEN_B),
}
# Children from the sync cycle before the patch, bound to older Backups.
old_cred = child(gname(CRED_B), CRED_B)
old_res = child(gname(RES_B), RES_B)
old_gen = child(gname(GEN_B), GEN_B)
old_failed = child(f"{R}-acm-resources-schedule-20231231120000", "acm-resources-schedule-20231231120000", "Failed")
PRE = status4(cred=gname(CRED_B), res=gname(RES_B), gen=gname(GEN_B))
p_mc = child(gname(MC_B), MC_B)
p_cred = child(gname(ACT_CRED_B), ACT_CRED_B)
p_gen = child(gname(ACT_GEN_B), ACT_GEN_B)
p_res = child(gname(ACT_RES_B), ACT_RES_B)
p_cred_act = child(gname(ACT_CRED_B, True), ACT_CRED_B)
p_gen_act = child(gname(ACT_GEN_B, True), ACT_GEN_B)


def patch(contract, status, children, phase="Enabled", pre=PRE, frozen=PATCH_FROZEN):
    return {
        "controller_contract": contract,
        "acm_restore_name": R,
        "acm_restore_uid": RUID,
        "namespace": NS,
        "frozen_backups": frozen,
        "precondition_status_names": pre,
        "status_names": status,
        "namespace_restores": children,
        "acm_phase": phase,
    }


PP_L = refs2(LEGACY, "only_mc", "status", "cohort", "owner")
PP_17 = refs2(V17, "only_mc", "status", "cohort", "owner", "active")
LEG = "legacy_2_12_2_16"
A17 = "active_2_17"
LEG_POST = status4(mc=gname(MC_B), cred=gname(ACT_CRED_B), res=gname(RES_B), gen=gname(ACT_GEN_B))
LEG_CHILDREN = [old_cred, old_res, old_gen, p_mc, p_cred, p_gen]
for phase in ("Enabled", "Finished"):
    case(
        f"patch-legacy-happy-{phase}",
        LEGACY,
        PP_L,
        fn,
        patch(LEG, LEG_POST, LEG_CHILDREN, phase),
        ok(lists(managed_clusters=[p_mc], activation_credentials=[p_cred], activation_resources_generic=[p_gen])),
    )
case(
    "patch-legacy-changed-resources-bound",
    LEGACY,
    PP_L,
    fn,
    patch(LEG, dict(LEG_POST, veleroResourcesRestoreName=gname(ACT_RES_B)), LEG_CHILDREN + [p_res]),
    ok(
        lists(
            managed_clusters=[p_mc],
            activation_credentials=[p_cred],
            activation_resources=[p_res],
            activation_resources_generic=[p_gen],
        )
    ),
)
case(
    "patch-legacy-changed-resources-wrong-backup-blocks",
    LEGACY,
    PP_L,
    fn,
    patch(
        LEG,
        dict(LEG_POST, veleroResourcesRestoreName=gname(RES_B) + "-x"),
        LEG_CHILDREN + [child(gname(RES_B) + "-x", RES_B)],
    ),
    err("velero_restore_backup_mismatch"),
    True,
)
case(
    "patch-legacy-historical-failure-blocks",
    LEGACY,
    PP_L,
    fn,
    patch(LEG, LEG_POST, LEG_CHILDREN + [old_failed]),
    err("velero_restore_not_completed"),
    True,
)
case(
    "patch-legacy-unchanged-credentials-old-backup-blocks",
    LEGACY,
    PP_L,
    fn,
    patch(LEG, dict(LEG_POST, veleroCredentialsRestoreName=gname(CRED_B)), LEG_CHILDREN),
    err("velero_restore_backup_mismatch"),
    True,
)
case(
    "patch-legacy-generic-status-missing-blocks",
    LEGACY,
    PP_L,
    fn,
    patch(LEG, dict(LEG_POST, veleroGenericResourcesRestoreName=""), LEG_CHILDREN, pre=status4(cred=gname(CRED_B))),
    err("required_status_name_missing"),
    True,
)
case(
    "patch-legacy-missing-mc-association-blocks",
    LEGACY,
    PP_L,
    fn,
    patch(LEG, dict(LEG_POST, veleroManagedClustersRestoreName=""), LEG_CHILDREN),
    err("required_status_name_missing"),
    True,
)
case(
    "patch-legacy-enabled-with-errors-blocks",
    LEGACY,
    PP_L + refs2(LEGACY, "phases"),
    fn,
    patch(LEG, LEG_POST, LEG_CHILDREN, "EnabledWithErrors"),
    err("acm_phase_not_accepted"),
    True,
)
case(
    "patch-precondition-mc-not-empty-blocks",
    LEGACY,
    [],
    fn,
    patch(LEG, LEG_POST, LEG_CHILDREN, pre=dict(PRE, veleroManagedClustersRestoreName="old")),
    err("precondition_status_invalid"),
    True,
)
case(
    "patch-missing-activation-category-blocks",
    LEGACY,
    [],
    fn,
    patch(LEG, LEG_POST, LEG_CHILDREN, frozen={k: v for k, v in PATCH_FROZEN.items() if k != "activation_resources"}),
    err("frozen_backups_invalid"),
    True,
)
# 2.17: the sync cycle before the patch left credentials/resources/generic children and statuses.
P17_POST = dict(PRE, veleroManagedClustersRestoreName=gname(MC_B))
P17_CHILDREN = [old_cred, old_res, old_gen, old_failed, p_mc, p_cred_act, p_gen_act]
for phase in ("Enabled", "Finished"):
    case(
        f"patch-2.17-happy-{phase}",
        V17,
        PP_17,
        fn,
        patch(A17, P17_POST, P17_CHILDREN, phase),
        ok(
            lists(
                managed_clusters=[p_mc],
                activation_credentials=[p_cred_act],
                activation_resources_generic=[p_gen_act],
            )
        ),
    )
case(
    "patch-2.17-enabled-with-errors-blocks",
    V17,
    PP_17 + refs2(V17, "phases"),
    fn,
    patch(A17, P17_POST, P17_CHILDREN, "EnabledWithErrors"),
    err("acm_phase_not_accepted"),
    True,
)
case(
    "patch-2.17-enabled-without-active-child-proof-blocks",
    V17,
    PP_17,
    fn,
    patch(A17, P17_POST, [c for c in P17_CHILDREN if c is not p_gen_act]),
    err("active_child_missing"),
    True,
)
case(
    "patch-2.17-enabled-with-running-active-child-blocks",
    V17,
    PP_17,
    fn,
    patch(
        A17,
        P17_POST,
        [c for c in P17_CHILDREN if c is not p_cred_act] + [child(gname(ACT_CRED_B, True), ACT_CRED_B, "InProgress")],
    ),
    err("velero_restore_not_completed"),
    True,
)
case(
    "patch-2.17-active-child-bound-to-wrong-backup-blocks",
    V17,
    PP_17,
    fn,
    patch(A17, P17_POST, [c for c in P17_CHILDREN if c is not p_cred_act] + [child(gname(CRED_B, True), CRED_B)]),
    err("velero_restore_backup_mismatch"),
    True,
)
case(
    "patch-2.17-missing-mc-association-blocks",
    V17,
    PP_17,
    fn,
    patch(A17, PRE, P17_CHILDREN),
    err("required_status_name_missing"),
    True,
)
case(
    "patch-2.17-changed-generic-bound",
    V17,
    PP_17,
    fn,
    patch(A17, dict(P17_POST, veleroGenericResourcesRestoreName=gname(ACT_GEN_B)), P17_CHILDREN + [p_gen]),
    ok(
        lists(
            managed_clusters=[p_mc],
            activation_credentials=[p_cred_act],
            activation_resources_generic=[p_gen, p_gen_act],
        )
    ),
)
case(
    "patch-2.17-changed-resources-wrong-backup-blocks",
    V17,
    PP_17,
    fn,
    patch(
        A17,
        dict(P17_POST, veleroResourcesRestoreName=gname(RES_B) + "-x"),
        P17_CHILDREN + [child(gname(RES_B) + "-x", RES_B)],
    ),
    err("velero_restore_backup_mismatch"),
    True,
)
case(
    "patch-2.17-cleared-association-blocks",
    V17,
    PP_17,
    fn,
    patch(A17, dict(P17_POST, veleroCredentialsRestoreName=""), P17_CHILDREN),
    err("status_name_cleared"),
    True,
)
# Current cohort: MC plus the status-tracked sync children and their -active variants. A failure in
# a current-cohort member blocks; the historical failure outside it does not.
old_gen_failed = child(gname(GEN_B), GEN_B, "Failed")
case(
    "patch-2.17-current-cohort-failure-blocks",
    V17,
    PP_17,
    fn,
    patch(A17, P17_POST, [c for c in P17_CHILDREN if c is not old_gen] + [old_gen_failed]),
    err("velero_restore_not_completed"),
    True,
)
case(
    "patch-2.17-old-uid-child-outside-locators-ignored",
    V17,
    PP_17,
    fn,
    patch(A17, P17_POST, P17_CHILDREN + [child("stray", ACT_CRED_B, "Failed", refs=[owner_ref(uid="uid-previous")])]),
    ok(lists(managed_clusters=[p_mc], activation_credentials=[p_cred_act], activation_resources_generic=[p_gen_act])),
    False,
)


# --- Task 2c: migration journal (July §§1/1a/4/4a, August §§2-6 and 10, amendment-2 §§3-5) -------------
# Journal vectors cite the design documents as "<lane>:<document>:<lines>": J is the July design,
# A the August amendment and C the controller child-evidence amendment, all under docs/plans/.
DOCS = {
    "J": "2026-07-29-migration-evidence-design.md",
    "A": "2026-08-27-r4-04-current-base-design-amendment.md",
    "C": "2026-09-30-r4-04-controller-child-evidence-amendment.md",
    "E": "2026-10-15-managed-cluster-expectation-safety-design.md",
}


def drefs(lanes, *spots):
    out = []
    for lane in lanes:
        for spot in spots:
            doc, lines = spot.split(":")
            out.append(f"{lane}:{DOCS[doc]}:{lines}")
    return out


DELETE = object()
ACT = "active_2_17"
JRUN = "5b7c9a1e-3f2d-4c8b-9e6a-0d1f2a3b4c5d"
JOP = "9d8c7b6a-5f4e-4d3c-8b2a-1f0e9d8c7b6a"
OTHER_UUID = "00000000-0000-4000-8000-000000000001"
MC_F = "veleroManagedClustersBackupName"
CREDS_F = "veleroCredentialsBackupName"
RES_F = "veleroResourcesBackupName"
MINOR = {LEG: "2.14", ACT: "2.17"}
JLANES = {LEG: LEGACY, ACT: V17}
KINDS = [
    ("passive_patch", LEG),
    ("passive_patch", ACT),
    ("passive_restore", LEG),
    ("passive_restore", ACT),
    ("full_restore", LEG),
    ("full_restore", ACT),
]
T_RESOLVED = "2024-01-01T12:30:00Z"
T_VERIFIED = "2024-01-01T13:00:00Z"
T_COMPLETED = "2024-01-01T13:05:00Z"
T_NAMES = "2024-01-01T13:06:00Z"
T_POST_NAMES = "2024-01-01T14:00:00Z"
T_POST_DONE = "2024-01-01T14:05:00Z"
T_REVALIDATED = "2024-01-01T15:00:00Z"
T_INTENT = "2024-01-01T15:01:00Z"
T_ACCEPTED = "2024-01-01T15:02:00Z"
T_ABSENT = "2024-01-01T15:03:00Z"
T_RECOVERY = "2024-01-01T15:04:00Z"
T_REPAIR = "2024-01-01T16:00:00+02:00"
NORMALIZED = {MC_F: "skip", CREDS_F: "latest", RES_F: "latest"}
COPIED = ["namespace", "name", "uid", "generation", "activation_method", "mutation_kind"]
COPIED += ["cleanup_before_restore", "spec_fingerprint"]
WAIVED_FLAG = "skip-managed-cluster-expectations"
REPAIR = {
    "actor": "operator@example.com",
    "acknowledged_at": T_REPAIR,
    "reason": "the Restore was deleted by this run; confirmed from the audit log",
    "run_id": JRUN,
    "operation_id": JOP,
    "inspected_evidence": ["audit-log:restore-delete", "oc get restore"],
}


def tag(kind, contract):
    return f"{kind.replace('_', '-')}-{'legacy' if contract == LEG else '2.17'}"


def waiver(scope, **kw):
    out = {
        "flag": WAIVED_FLAG,
        "journaled_at": T_NAMES,
        "actor": "operator@example.com",
        "reason": "the expected ManagedCluster list is stale",
        "request_id": None,
        "scope": scope,
        "outcome": "waived",
    }
    out.update(kw)
    return {key: value for key, value in out.items() if value is not DELETE}


def precondition(**kw):
    out = {
        "generation": 3,
        "resource_version": "1001",
        "backup_fields_raw": {MC_F: "skip", CREDS_F: "latest", RES_F: "latest"},
        "backup_fields_normalized": dict(NORMALIZED),
        "status_restore_names": PRE,
    }
    out.update(kw)
    return out


def jbackups(kind, contract):
    if kind == "passive_patch":
        return copy.deepcopy(PATCH_FROZEN)
    if kind == "passive_restore":
        out = {"managed_clusters": proj(MC_B)}
        if contract == LEG:
            out.update(activation_credentials=proj(CRED_B), activation_resources_generic=proj(GEN_B))
        return out
    return {
        "managed_clusters": proj(MC_B),
        "credentials": proj(CRED_B),
        "resources": proj(RES_B),
        "resources_generic": proj(GEN_B),
    }


def completed_children(kind, contract):
    """Return the raw children of a completed transaction, per child list."""
    if kind == "passive_patch":
        active = contract == ACT
        return {
            "managed_clusters": [p_mc],
            "activation_credentials": [p_cred_act if active else p_cred],
            "activation_resources_generic": [p_gen_act if active else p_gen],
        }
    out = {"managed_clusters": [child(gname(MC_B), MC_B)]}
    if kind == "passive_restore":
        if contract == LEG:
            out["activation_credentials"] = [child(gname(CRED_B), CRED_B)]
            out["activation_resources_generic"] = [child(gname(GEN_B), GEN_B)]
        return out
    out["credentials"] = [child(gname(CRED_B), CRED_B)]
    out["resources"] = [child(gname(RES_B), RES_B)]
    out["resources_generic"] = [child(gname(GEN_B), GEN_B)]
    if contract == ACT:
        out["credentials"].append(child(gname(CRED_B, True), CRED_B))
        out["resources_generic"].append(child(gname(GEN_B, True), GEN_B))
    return out


def fingerprint(restore):
    """Compute the spec fingerprint independently of both modules (August §6)."""
    keys = ("activation_method", "mutation_kind", "backup_fields", "cleanup_before_restore")
    text = json.dumps({key: restore[key] for key in keys}, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def cleanup_record(state, restore=None, accepted=None, reason="absent_without_completion"):
    out = {
        "operation_id": None,
        "state": state,
        "namespace": None,
        "name": None,
        "uid": None,
        "generation": None,
        "activation_method": None,
        "mutation_kind": None,
        "cleanup_before_restore": None,
        "spec_fingerprint": None,
        "backup_fields": {},
        "intent_at": None,
        "final_get_resource_version": None,
        "delete_accepted_at": None,
        "absence_verified_at": None,
        "completed_at": None,
        "recovery": None,
        "repair": None,
    }
    if state == "not_started":
        return out
    out.update({key: restore[key] for key in COPIED})
    out.update(operation_id=JOP, intent_at=T_INTENT, backup_fields=copy.deepcopy(restore["backup_fields"]))
    if accepted is None:
        accepted = state in ("delete_accepted", "completed")
    if accepted:
        out.update(final_get_resource_version="2002", delete_accepted_at=T_ACCEPTED)
    if state == "completed":
        out.update(absence_verified_at=T_ABSENT, completed_at=T_ABSENT)
    if state in ("recovery_required", "repaired"):
        out["recovery"] = {
            "required_at": T_RECOVERY,
            "reason_code": reason,
            "observed_uid": None,
            "observed_resource_version": None,
        }
    if state == "repaired":
        out["repair"] = copy.deepcopy(REPAIR)
    return out


def journal(kind, contract, stage="pre", state="not_started", accepted=None):
    """Return a valid journal: pre-mutation, completed, post (post-activation done) or revalidated."""
    restore = {
        "namespace": NS,
        "name": R,
        "uid": RUID if kind == "passive_patch" else None,
        "generation": None,
        "activation_method": "full" if kind == "full_restore" else "passive",
        "mutation_kind": kind,
        "acm_minor": MINOR[contract],
        "controller_contract": contract,
        "backup_fields": {MC_F: MC_B, CREDS_F: CRED_B, RES_F: RES_B} if kind == "full_restore" else {MC_F: "latest"},
        "cleanup_before_restore": "CleanupRestored",
        "spec_fingerprint": None,
        "backup_names_verified_at": None,
        "completed_at": None,
        "names_verified_at": None,
        "teardown_revalidated_at": None,
        "velero_restores": lists(),
    }
    if kind == "passive_patch":
        restore["passive_patch_precondition"] = precondition()
    doc = {
        "schema_version": 2,
        "run_id": JRUN,
        "resolved_at": T_RESOLVED,
        "backups": jbackups(kind, contract),
        "restore": restore,
        "cleanup": cleanup_record("not_started"),
        "post_activation": {"names_verified_at": None, "completed_at": None},
        "waiver": None,
    }
    if stage == "pre":
        return doc
    restore.update(uid=RUID, generation=4, backup_names_verified_at=T_VERIFIED, completed_at=T_COMPLETED)
    restore.update(names_verified_at=T_NAMES, spec_fingerprint=fingerprint(restore))
    restore["velero_restores"] = lists(**completed_children(kind, contract))
    if stage in ("post", "revalidated"):
        doc["post_activation"] = {"names_verified_at": T_POST_NAMES, "completed_at": T_POST_DONE}
    if stage == "revalidated":
        restore["teardown_revalidated_at"] = T_REVALIDATED
        doc["cleanup"] = cleanup_record(state, restore, accepted)
    return doc


def at(doc, path):
    target = doc
    for part in path.split("."):
        target = target[int(part)] if part.isdigit() else target[part]
    return target


def mut(doc, **changes):
    """Return a deep copy with each dotted path ("__" separated) set, or removed with DELETE."""
    out = copy.deepcopy(doc)
    for path, value in changes.items():
        *parents, last = path.split("__")
        target = at(out, ".".join(parents)) if parents else out
        if last.isdigit():
            last = int(last)
        if value is DELETE:
            del target[last]
        else:
            target[last] = value
    return out


def jcase(case_id, lanes, spots, candidate, expect, r4_stricter=False):
    result = ok(candidate) if expect is None else err(expect)
    case(
        case_id,
        lanes,
        drefs(lanes, *spots),
        "validate_migration_journal",
        {"candidate": candidate},
        result,
        r4_stricter,
    )


FULL_L = journal("full_restore", LEG, "completed")
FULL_17 = journal("full_restore", ACT, "completed")
PATCH_L = journal("passive_patch", LEG, "completed")
PATCH_17 = journal("passive_patch", ACT, "completed")
PR_LEG = journal("passive_restore", LEG, "completed")
DONE_L = journal("full_restore", LEG, "revalidated")

# validate_migration_journal: accepted lifecycle states ------------------------------------------------
SHAPE = ("J:96-149", "A:152-169", "C:277-284")
for kind, contract in KINDS:
    lanes = JLANES[contract]
    if kind != "passive_patch":
        jcase(
            f"journal-pre-mutation-{tag(kind, contract)}", lanes, SHAPE + ("J:238-243",), journal(kind, contract), None
        )
    jcase(
        f"journal-completed-{tag(kind, contract)}",
        lanes,
        ("J:290-317", "A:544-612", "C:186-234"),
        journal(kind, contract, "completed"),
        None,
    )
for contract in (LEG, ACT):
    jcase(
        f"journal-passive-patch-pre-patch-null-generation-{tag('x', contract)[2:]}",
        JLANES[contract],
        ("C:267-272", "A:327-357"),
        journal("passive_patch", contract),
        None,
    )
    jcase(
        f"journal-passive-patch-accepted-patch-{tag('x', contract)[2:]}",
        JLANES[contract],
        ("C:267-272", "J:238-243"),
        mut(journal("passive_patch", contract), restore__generation=4),
        None,
    )
PARTIAL = mut(
    journal("full_restore", LEG),
    restore__uid=RUID,
    restore__generation=4,
    restore__backup_names_verified_at=T_VERIFIED,
    restore__velero_restores__managed_clusters=[entry(child(gname(MC_B), MC_B))],
)
PARTIAL["restore"]["spec_fingerprint"] = fingerprint(PARTIAL["restore"])
jcase("journal-partial-bundle", LEGACY, ("J:305-317", "J:345-366"), PARTIAL, None)
jcase(
    "journal-partial-bundle-children-only",
    LEGACY,
    ("J:345-366", "A:537-542"),
    mut(journal("full_restore", LEG), restore__velero_restores__credentials=[entry(child(gname(CRED_B), CRED_B))]),
    None,
)
jcase(
    "journal-passive-restore-legacy-without-generic-completed",
    LEGACY,
    ("C:161-167", "C:245-250", "C:285-289"),
    mut(
        PR_LEG,
        backups__activation_resources_generic=DELETE,
        restore__velero_restores__activation_resources_generic=[],
    ),
    None,
)
jcase(
    "journal-full-2.17-three-credentials-before-completion",
    V17,
    ("C:186-234", "A:537-542"),
    mut(
        journal("full_restore", ACT),
        restore__velero_restores__credentials=[
            entry(child(gname(CRED_B), CRED_B)),
            entry(child(gname(CRED_B, True), CRED_B)),
            entry(child(gname(CRED_B) + "-x", CRED_B)),
        ],
    ),
    None,
)
jcase(
    "journal-passive-patch-activation-resources-consumed",
    LEGACY,
    ("A:572-580",),
    mut(PATCH_L, restore__velero_restores__activation_resources=[entry(p_res)]),
    None,
)
jcase(
    "journal-passive-patch-completed-activation-waived",
    LEGACY,
    ("A:624-635", "J:454-470"),
    mut(PATCH_L, restore__names_verified_at=None, waiver=waiver("activation")),
    None,
)
jcase(
    "journal-post-activation-completed",
    LEGACY,
    ("J:545-552",),
    journal("full_restore", LEG, "post"),
    None,
)
jcase(
    "journal-post-activation-waived",
    LEGACY,
    ("J:545-552", "J:566-571"),
    mut(
        journal("full_restore", LEG, "post"),
        post_activation__names_verified_at=None,
        waiver=waiver("both", request_id="CHG-1234"),
    ),
    None,
)
jcase(
    "journal-teardown-revalidated",
    LEGACY,
    ("J:614-653",),
    journal("full_restore", LEG, "revalidated"),
    None,
)
NON_ASCII = {
    "managed_clusters": "acm-managed-clusters-schedule-čćž-20240101120000",
    "credentials": "acm-credentials-schedule-ü-20240101120000",
    "resources": "acm-resources-schedule-日本-20240101120000",
}
FULL_UNICODE = copy.deepcopy(FULL_L)
for category, name in NON_ASCII.items():
    FULL_UNICODE["backups"][category]["name"] = name
    FULL_UNICODE["restore"]["velero_restores"][category] = [entry(child(gname(name), name))]
FULL_UNICODE["restore"]["backup_fields"] = {
    MC_F: NON_ASCII["managed_clusters"],
    CREDS_F: NON_ASCII["credentials"],
    RES_F: NON_ASCII["resources"],
}
FULL_UNICODE["restore"]["spec_fingerprint"] = fingerprint(FULL_UNICODE["restore"])
jcase("journal-full-non-ascii-backup-names", LEGACY, ("J:275-288", "A:662-686"), FULL_UNICODE, None)
CLEANUP_SPOTS = ("J:203-228", "J:657-672")
for state in ("intent_persisted", "delete_accepted", "recovery_required", "completed", "repaired"):
    jcase(
        f"journal-cleanup-{state.replace('_', '-')}",
        LEGACY,
        CLEANUP_SPOTS,
        journal("full_restore", LEG, "revalidated", state),
        None,
    )
for state in ("recovery_required", "repaired"):
    jcase(
        f"journal-cleanup-{state.replace('_', '-')}-after-accepted-delete",
        LEGACY,
        CLEANUP_SPOTS,
        journal("full_restore", LEG, "revalidated", state, accepted=True),
        None,
    )
jcase(
    "journal-cleanup-recovery-with-observed-replacement",
    V17,
    ("J:198-201", "J:746-748"),
    mut(
        journal("passive_patch", ACT, "revalidated", "recovery_required"),
        cleanup__recovery__reason_code="replacement_uid",
        cleanup__recovery__observed_uid="uid-replacement",
        cleanup__recovery__observed_resource_version="3003",
    ),
    None,
)
jcase(
    "journal-precondition-upstream-normalization-accepted",
    ALL,
    ("A:359-384",),
    mut(
        journal("passive_patch", LEG),
        restore__passive_patch_precondition__backup_fields_raw={
            MC_F: "\xa0SK\u0130P\t",
            CREDS_F: " Latest\u3000",
            RES_F: "LATEST\n",
        },
    ),
    None,
)

# validate_migration_journal: rejects, in check order -----------------------------------------------------
PRE_L = journal("full_restore", LEG)
jcase("journal-not-an-object", ALL, SHAPE, [PRE_L], "malformed_journal")
jcase("journal-missing-waiver-key", ALL, SHAPE, mut(PRE_L, waiver=DELETE), "malformed_journal")
jcase(
    "journal-schema-version-1",
    ALL,
    ("A:165-167", "C:277-279"),
    mut(PRE_L, schema_version=1),
    "unsupported_schema_version",
)
jcase("journal-schema-version-bool", ALL, SHAPE, mut(PRE_L, schema_version=True), "unsupported_schema_version")
jcase("journal-schema-version-string", ALL, SHAPE, mut(PRE_L, schema_version="2"), "unsupported_schema_version")
jcase("journal-run-id-not-uuid", ALL, SHAPE, mut(PRE_L, run_id="run-1"), "malformed_journal")
jcase("journal-resolved-at-not-rfc3339", ALL, SHAPE, mut(PRE_L, resolved_at="2024-01-01 12:30:00"), "malformed_journal")
jcase("journal-backups-not-an-object", ALL, SHAPE, mut(PRE_L, backups=[]), "malformed_journal")
jcase("journal-waiver-wrong-type", ALL, SHAPE, mut(PRE_L, waiver=False), "malformed_journal")
for name, path, value in (
    ("missing-velero-restores", "restore__velero_restores", DELETE),
    ("missing-cleanup-before-restore", "restore__cleanup_before_restore", DELETE),
    ("missing-acm-minor", "restore__acm_minor", DELETE),
    ("unknown-mutation-kind", "restore__mutation_kind", "passive"),
    ("unknown-acm-minor", "restore__acm_minor", "2.18"),
    ("unknown-controller-contract", "restore__controller_contract", "legacy"),
    ("unknown-activation-method", "restore__activation_method", "patch"),
    ("empty-namespace", "restore__namespace", ""),
    ("empty-uid", "restore__uid", ""),
    ("bool-generation", "restore__generation", True),
    ("string-generation", "restore__generation", "4"),
    ("uppercase-fingerprint", "restore__spec_fingerprint", "A" * 64),
    ("short-fingerprint", "restore__spec_fingerprint", "a" * 63),
    ("malformed-completed-at", "restore__completed_at", "2024-01-01T13:05:00"),
    ("cleanup-before-restore-none", "restore__cleanup_before_restore", "None"),
    ("backup-fields-not-an-object", "restore__backup_fields", [MC_B]),
    ("velero-restores-missing-list", "restore__velero_restores__activation_resources", DELETE),
    ("velero-restores-extra-list", "restore__velero_restores__credentials_active", []),
    ("velero-restores-list-not-a-list", "restore__velero_restores__resources", {}),
    ("precondition-on-full-restore", "restore__passive_patch_precondition", precondition()),
):
    jcase(f"journal-restore-{name}", ALL, SHAPE + ("A:309-325",), mut(PRE_L, **{path: value}), "malformed_restore")
jcase(
    "journal-restore-passive-patch-without-precondition",
    ALL,
    ("A:327-357",),
    mut(journal("passive_patch", LEG), restore__passive_patch_precondition=DELETE),
    "malformed_restore",
)
jcase(
    "journal-full-restore-with-passive-method",
    ALL,
    ("J:166-171", "A:309-325"),
    mut(PRE_L, restore__activation_method="passive"),
    "activation_method_mismatch",
)
jcase(
    "journal-passive-restore-with-full-method",
    ALL,
    ("J:166-171", "A:309-325"),
    mut(journal("passive_restore", ACT), restore__activation_method="full"),
    "activation_method_mismatch",
)
jcase(
    "journal-contract-not-the-minor-contract",
    ALL,
    ("A:309-325", "C:284"),
    mut(PRE_L, restore__acm_minor="2.17"),
    "controller_contract_mismatch",
)
CATEGORY_SPOTS = ("A:213-242", "C:285-289")
for name, doc, path, value in (
    ("full-missing-resources-generic", PRE_L, "backups__resources_generic", DELETE),
    ("full-with-activation-credentials", PRE_L, "backups__activation_credentials", proj(CRED_B)),
    ("full-unknown-category", PRE_L, "backups__credentials_hive", proj(CRED_B)),
    ("patch-missing-activation-resources", journal("passive_patch", LEG), "backups__activation_resources", DELETE),
    ("patch-with-credentials", journal("passive_patch", LEG), "backups__credentials", proj(CRED_B)),
    (
        "passive-restore-legacy-missing-credentials",
        journal("passive_restore", LEG),
        "backups__activation_credentials",
        DELETE,
    ),
    (
        "passive-restore-legacy-with-resources",
        journal("passive_restore", LEG),
        "backups__activation_resources",
        proj(RES_B),
    ),
    (
        "passive-restore-2.17-with-credentials",
        journal("passive_restore", ACT),
        "backups__activation_credentials",
        proj(CRED_B),
    ),
    (
        "passive-restore-2.17-with-generic",
        journal("passive_restore", ACT),
        "backups__activation_resources_generic",
        proj(GEN_B),
    ),
):
    # Only a legacy passive_restore requires activation_credentials (amendment-2 §5.4).
    lanes = V17 if "2.17" in name else LEGACY if name == "passive-restore-legacy-missing-credentials" else ALL
    jcase(f"journal-categories-{name}", lanes, CATEGORY_SPOTS, mut(doc, **{path: value}), "invalid_category_set")
for name, path, value, stricter in (
    ("extra-field", "backups__credentials__start", "2024-01-01T12:00:00Z", False),
    ("missing-warnings", "backups__credentials__warnings", DELETE, False),
    ("errors-nonzero", "backups__credentials__errors", 1, False),
    ("warnings-negative", "backups__credentials__warnings", -1, False),
    ("warnings-bool", "backups__credentials__warnings", True, False),
    ("phase-partially-failed", "backups__credentials__phase", "PartiallyFailed", False),
    ("completed-at-malformed", "backups__credentials__completed_at", "yesterday", False),
    ("empty-namespace", "backups__credentials__namespace", "", False),
    ("empty-uid", "backups__credentials__uid", "", False),
    ("name-latest", "backups__credentials__name", "latest", False),
    ("name-skip", "backups__credentials__name", "skip", False),
    ("name-normalizes-to-latest", "backups__credentials__name", " Latest", True),
):
    jcase(
        f"journal-backup-projection-{name}",
        ALL,
        ("A:173-211", "J:160-164"),
        mut(PRE_L, **{path: value}),
        "malformed_backup_projection",
        stricter,
    )
for name, doc, fields in (
    ("passive-restore-concrete", journal("passive_restore", LEG), {MC_F: MC_B}),
    ("passive-patch-uppercase-latest", journal("passive_patch", LEG), {MC_F: "Latest"}),
    ("passive-with-skipped-field", journal("passive_restore", ACT), {MC_F: "latest", CREDS_F: "skip"}),
    ("full-latest", PRE_L, {MC_F: "latest", CREDS_F: CRED_B, RES_F: RES_B}),
    ("full-not-the-frozen-name", PRE_L, {MC_F: MC_B, CREDS_F: CRED_B, RES_F: RES_B + "-x"}),
    ("full-missing-resources", PRE_L, {MC_F: MC_B, CREDS_F: CRED_B}),
    ("full-with-generic-key", PRE_L, {MC_F: MC_B, CREDS_F: CRED_B, RES_F: RES_B, "veleroGenericBackupName": GEN_B}),
):
    jcase(
        f"journal-backup-fields-{name}",
        ALL,
        ("J:151-196", "A:399-402", "C:109-122"),
        mut(doc, restore__backup_fields=fields),
        "invalid_backup_fields",
    )
PP_PRE = journal("passive_patch", LEG)
PC = "restore__passive_patch_precondition"
for name, changes, stricter in (
    ("generation-zero", {f"{PC}__generation": 0}, False),
    ("generation-bool", {f"{PC}__generation": True}, False),
    ("resource-version-empty", {f"{PC}__resource_version": ""}, False),
    ("extra-key", {f"{PC}__uid": RUID}, False),
    ("raw-missing-key", {f"{PC}__backup_fields_raw__{RES_F}": DELETE}, False),
    ("raw-empty", {f"{PC}__backup_fields_raw__{MC_F}": "", f"{PC}__backup_fields_normalized__{MC_F}": ""}, False),
    ("raw-not-normalized-value", {f"{PC}__backup_fields_raw__{MC_F}": "latest"}, False),
    (
        "normalized-latest-managed-clusters",
        {f"{PC}__backup_fields_raw__{MC_F}": "latest", f"{PC}__backup_fields_normalized__{MC_F}": "latest"},
        False,
    ),
    ("raw-with-non-go-space", {f"{PC}__backup_fields_raw__{MC_F}": "skip\x1c"}, False),
    (
        "status-managed-clusters-non-empty",
        {f"{PC}__status_restore_names__veleroManagedClustersRestoreName": "x"},
        False,
    ),
    ("status-name-not-a-string", {f"{PC}__status_restore_names__veleroResourcesRestoreName": None}, False),
    ("status-missing-generic", {f"{PC}__status_restore_names__veleroGenericResourcesRestoreName": DELETE}, False),
):
    jcase(
        f"journal-precondition-{name}",
        ALL,
        ("A:327-357", "A:372-384"),
        mut(PP_PRE, **changes),
        "invalid_precondition",
        stricter,
    )
CHILD_SPOTS = ("A:511-542", "C:277-284")
VR = "restore__velero_restores"
MC_ENTRY = entry(child(gname(MC_B), MC_B))
for name, doc, changes, code in (
    ("entry-extra-field", FULL_L, {f"{VR}__managed_clusters__0__owner": R}, "malformed_child_entry"),
    ("entry-missing-uid", FULL_L, {f"{VR}__managed_clusters__0__uid": DELETE}, "malformed_child_entry"),
    ("entry-failed-phase", FULL_L, {f"{VR}__resources__0__phase": "Failed"}, "malformed_child_entry"),
    ("entry-not-an-object", FULL_L, {f"{VR}__resources__0": gname(RES_B)}, "malformed_child_entry"),
    ("entry-other-namespace", FULL_L, {f"{VR}__resources__0__namespace": "default"}, "child_namespace_mismatch"),
    (
        "list-for-absent-category",
        FULL_L,
        {f"{VR}__activation_credentials": [entry(child(gname(CRED_B), CRED_B))]},
        "child_list_not_permitted",
    ),
    (
        "passive-restore-credentials-in-full-list",
        journal("passive_restore", LEG),
        {f"{VR}__credentials": [entry(child(gname(CRED_B), CRED_B))]},
        "child_list_not_permitted",
    ),
    (
        "passive-restore-generic-without-category",
        mut(journal("passive_restore", LEG), backups__activation_resources_generic=DELETE),
        {f"{VR}__activation_resources_generic": [entry(child(gname(GEN_B), GEN_B))]},
        "child_list_not_permitted",
    ),
    ("entry-other-backup", FULL_L, {f"{VR}__resources__0__backup_name": GEN_B}, "child_backup_mismatch"),
    (
        "unsorted",
        FULL_17,
        {f"{VR}__credentials": list(reversed(FULL_17["restore"]["velero_restores"]["credentials"]))},
        "child_list_unsorted",
    ),
    ("identical-duplicate", FULL_L, {f"{VR}__managed_clusters": [MC_ENTRY, MC_ENTRY]}, "duplicate_child_name"),
    (
        "same-name-different-uid",
        FULL_L,
        {f"{VR}__managed_clusters": [MC_ENTRY, dict(MC_ENTRY, uid="uid-other")]},
        "duplicate_child_name",
    ),
):
    jcase(f"journal-children-{name}", ALL, CHILD_SPOTS, mut(doc, **changes), code)
jcase(
    "journal-waiver-missing-actor",
    ALL,
    ("J:454-470",),
    mut(PRE_L, waiver=waiver("both", actor=DELETE)),
    "malformed_waiver",
)
jcase(
    "journal-waiver-empty-reason", ALL, ("J:454-470",), mut(PRE_L, waiver=waiver("both", reason="")), "malformed_waiver"
)
jcase("journal-waiver-unknown-scope", ALL, ("J:454-470",), mut(PRE_L, waiver=waiver("all")), "malformed_waiver")
jcase(
    "journal-waiver-outcome-passed",
    ALL,
    ("J:454-470",),
    mut(PRE_L, waiver=waiver("both", outcome="passed")),
    "malformed_waiver",
)
jcase(
    "journal-waiver-extra-key", ALL, ("J:454-470",), mut(PRE_L, waiver=waiver("both", expected=[])), "malformed_waiver"
)
jcase(
    "journal-waiver-request-id-empty",
    ALL,
    ("J:454-470",),
    mut(PRE_L, waiver=waiver("both", request_id="")),
    "malformed_waiver",
)
jcase(
    "journal-post-activation-missing-completed-at",
    ALL,
    ("J:135-137",),
    mut(PRE_L, post_activation__completed_at=DELETE),
    "invalid_post_activation",
)
jcase(
    "journal-post-activation-malformed-timestamp",
    ALL,
    ("J:135-137",),
    mut(PRE_L, post_activation__names_verified_at="soon"),
    "invalid_post_activation",
)
for name, path, value in (
    ("unknown-state", "cleanup__state", "deleting"),
    ("missing-mutation-kind", "cleanup__mutation_kind", DELETE),
    ("missing-cleanup-before-restore", "cleanup__cleanup_before_restore", DELETE),
    ("operation-id-not-uuid", "cleanup__operation_id", "op-1"),
    ("string-generation", "cleanup__generation", "4"),
    ("backup-fields-null", "cleanup__backup_fields", None),
    ("backup-field-empty-value", "cleanup__backup_fields", {MC_F: ""}),
    ("recovery-not-an-object", "cleanup__recovery", "absent"),
):
    jcase(
        f"journal-cleanup-shape-{name}",
        ALL,
        ("J:118-149", "C:282-283"),
        mut(PRE_L, **{path: value}),
        "malformed_cleanup",
    )
RR = journal("full_restore", LEG, "revalidated", "recovery_required")
RP = journal("full_restore", LEG, "revalidated", "repaired")
for name, changes in (
    ("unknown-reason", {"cleanup__recovery__reason_code": "operator_deleted"}),
    ("missing-required-at", {"cleanup__recovery__required_at": DELETE}),
    ("extra-key", {"cleanup__recovery__detail": "x"}),
    ("half-observed-pair", {"cleanup__recovery__observed_uid": "uid-replacement"}),
):
    jcase(f"journal-recovery-{name}", ALL, ("J:133", "J:198-201"), mut(RR, **changes), "malformed_recovery")
for name, changes in (
    ("empty-inspected-evidence", {"cleanup__repair__inspected_evidence": []}),
    ("inspected-evidence-empty-reference", {"cleanup__repair__inspected_evidence": [""]}),
    ("missing-actor", {"cleanup__repair__actor": DELETE}),
    ("extra-key", {"cleanup__repair__state": "repaired"}),
    ("run-id-not-uuid", {"cleanup__repair__run_id": "run"}),
):
    jcase(f"journal-repair-{name}", ALL, ("J:134", "J:766-787"), mut(RP, **changes), "malformed_repair")
DA = journal("full_restore", LEG, "revalidated", "delete_accepted")
CO = journal("full_restore", LEG, "revalidated", "completed")
IP = journal("full_restore", LEG, "revalidated", "intent_persisted")
for name, doc, changes in (
    ("not-started-with-operation-id", PRE_L, {"cleanup__operation_id": JOP}),
    ("not-started-with-backup-fields", PRE_L, {"cleanup__backup_fields": {MC_F: MC_B}}),
    ("not-started-with-mutation-kind", PRE_L, {"cleanup__mutation_kind": "full_restore"}),
    ("not-started-with-cleanup-before-restore", PRE_L, {"cleanup__cleanup_before_restore": "CleanupRestored"}),
    ("intent-without-intent-at", IP, {"cleanup__intent_at": None}),
    ("intent-without-cleanup-before-restore", IP, {"cleanup__cleanup_before_restore": None}),
    ("intent-with-empty-backup-fields", IP, {"cleanup__backup_fields": {}}),
    ("intent-with-accepted-delete", IP, {"cleanup__delete_accepted_at": T_ACCEPTED}),
    ("intent-with-recovery", IP, {"cleanup__recovery": RR["cleanup"]["recovery"]}),
    ("delete-accepted-without-resource-version", DA, {"cleanup__final_get_resource_version": None}),
    ("delete-accepted-with-absence", DA, {"cleanup__absence_verified_at": T_ABSENT}),
    ("recovery-with-half-accepted-pair", RR, {"cleanup__delete_accepted_at": T_ACCEPTED}),
    ("recovery-without-recovery", RR, {"cleanup__recovery": None}),
    ("recovery-with-repair", RR, {"cleanup__repair": REPAIR}),
    ("completed-without-absence", CO, {"cleanup__absence_verified_at": None}),
    ("completed-with-recovery", CO, {"cleanup__recovery": RR["cleanup"]["recovery"]}),
    ("repaired-with-absence", RP, {"cleanup__absence_verified_at": T_ABSENT}),
    ("repaired-with-completion", RP, {"cleanup__completed_at": T_ABSENT}),
    ("repaired-without-repair", RP, {"cleanup__repair": None}),
):
    jcase(
        f"journal-cleanup-state-{name}", ALL, ("J:203-220", "C:282-283"), mut(doc, **changes), "invalid_cleanup_state"
    )
jcase(
    "journal-passive-patch-without-uid",
    ALL,
    ("C:267-272",),
    mut(journal("passive_patch", LEG), restore__uid=None),
    "patch_identity_missing",
)
jcase(
    "journal-fingerprint-mismatch",
    ALL,
    ("J:275-288", "A:662-686"),
    mut(PARTIAL, restore__spec_fingerprint="0" * 64),
    "fingerprint_mismatch",
)
jcase(
    "journal-fingerprint-without-mutation-kind",
    ALL,
    ("A:662-686",),
    mut(
        PARTIAL,
        restore__spec_fingerprint=hashlib.sha256(
            json.dumps(
                {
                    "activation_method": "full",
                    "backup_fields": PARTIAL["restore"]["backup_fields"],
                    "cleanup_before_restore": "CleanupRestored",
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("ascii")
        ).hexdigest(),
    ),
    "fingerprint_mismatch",
)
for name in ("uid", "generation", "spec_fingerprint", "backup_names_verified_at"):
    jcase(
        f"journal-completed-without-{name.replace('_', '-')}",
        ALL,
        ("J:305-317", "J:345-352"),
        mut(FULL_L, **{f"restore__{name}": None}),
        "incomplete_bundle",
    )
COUNT_SPOTS = ("C:186-234", "A:544-612")
for name, doc, lanes, changes in (
    ("full-legacy-no-generic-child", FULL_L, LEGACY, {f"{VR}__resources_generic": []}),
    ("full-legacy-no-managed-clusters-child", FULL_L, LEGACY, {f"{VR}__managed_clusters": []}),
    ("full-2.17-one-credentials-child", FULL_17, V17, {f"{VR}__credentials__1": DELETE}),
    ("full-2.17-one-generic-child", FULL_17, V17, {f"{VR}__resources_generic__1": DELETE}),
    (
        "full-2.17-three-credentials-children",
        FULL_17,
        V17,
        {
            f"{VR}__credentials": FULL_17["restore"]["velero_restores"]["credentials"]
            + [entry(child(gname(CRED_B, True) + "x", CRED_B))]
        },
    ),
    ("passive-restore-legacy-no-generic-child", PR_LEG, LEGACY, {f"{VR}__activation_resources_generic": []}),
    ("passive-restore-legacy-no-credentials-child", PR_LEG, LEGACY, {f"{VR}__activation_credentials": []}),
    (
        "passive-restore-2.17-no-child",
        journal("passive_restore", ACT, "completed"),
        V17,
        {f"{VR}__managed_clusters": []},
    ),
    ("passive-patch-legacy-no-generic-child", PATCH_L, LEGACY, {f"{VR}__activation_resources_generic": []}),
    ("passive-patch-2.17-no-credentials-child", PATCH_17, V17, {f"{VR}__activation_credentials": []}),
):
    jcase(f"journal-completion-count-{name}", lanes, COUNT_SPOTS, mut(doc, **changes), "completion_child_count")
jcase(
    "journal-passive-patch-completed-names-unverified",
    ALL,
    ("A:624-635",),
    mut(PATCH_L, restore__names_verified_at=None),
    "activation_names_unverified",
)
jcase(
    "journal-passive-patch-completed-post-activation-waiver-only",
    ALL,
    ("A:624-635", "J:459-466"),
    mut(PATCH_L, restore__names_verified_at=None, waiver=waiver("post_activation")),
    "activation_names_unverified",
)
jcase(
    "journal-teardown-revalidated-before-post-activation",
    ALL,
    ("J:614-619", "J:647-649"),
    mut(FULL_L, restore__teardown_revalidated_at=T_REVALIDATED),
    "teardown_revalidation_premature",
)
jcase(
    "journal-teardown-revalidated-before-completion",
    ALL,
    ("J:614-619",),
    mut(PRE_L, restore__teardown_revalidated_at=T_REVALIDATED, post_activation__completed_at=T_POST_DONE),
    "teardown_revalidation_premature",
)
POST = journal("full_restore", LEG, "post")
jcase(
    "journal-post-activation-completed-names-unverified",
    ALL,
    ("J:545-552",),
    mut(POST, post_activation__names_verified_at=None),
    "post_activation_names_unverified",
)
jcase(
    "journal-post-activation-completed-activation-waiver-only",
    ALL,
    ("J:545-552", "J:459-466"),
    mut(POST, post_activation__names_verified_at=None, waiver=waiver("activation")),
    "post_activation_names_unverified",
)
jcase(
    "journal-repair-run-id-mismatch",
    ALL,
    ("J:216-218", "J:774"),
    mut(RP, cleanup__repair__run_id=OTHER_UUID),
    "repair_identity_mismatch",
)
jcase(
    "journal-repair-operation-id-mismatch",
    ALL,
    ("J:216-218", "J:774"),
    mut(RP, cleanup__repair__operation_id=OTHER_UUID),
    "repair_identity_mismatch",
)
for name, path, value in (
    ("namespace", "cleanup__namespace", "default"),
    ("uid", "cleanup__uid", "uid-other"),
    ("generation", "cleanup__generation", 5),
    ("activation-method", "cleanup__activation_method", "passive"),
    ("mutation-kind", "cleanup__mutation_kind", "passive_restore"),
    ("spec-fingerprint", "cleanup__spec_fingerprint", "0" * 64),
    ("backup-fields", "cleanup__backup_fields", {MC_F: MC_B}),
):
    jcase(
        f"journal-cleanup-copy-{name}",
        ALL,
        ("J:187-196", "J:220-228", "C:282-283"),
        mut(IP, **{path: value}),
        "cleanup_copy_mismatch",
    )
for name, changes in (
    ("teardown-revalidation", {"restore__teardown_revalidated_at": None}),
    (
        "teardown-revalidation-and-post-activation-completion",
        {"restore__teardown_revalidated_at": None, "post_activation__completed_at": None},
    ),
):
    jcase(
        f"journal-cleanup-without-{name}",
        ALL,
        ("J:614-619", "J:621-653"),
        mut(IP, **changes),
        "cleanup_prerequisite_missing",
    )
# With teardown revalidation still recorded, a missing post-activation completion is caught by the
# lifecycle check first: teardown revalidation may not precede post-activation completion.
jcase(
    "journal-cleanup-teardown-revalidated-without-post-activation-completion",
    ALL,
    ("J:614-619", "J:621-653"),
    mut(IP, post_activation__completed_at=None),
    "teardown_revalidation_premature",
)

# canonical_restore_projection and restore_spec_fingerprint (July §1a, August §6) --------------------------
FP_SPOTS = ("J:275-288", "A:662-686")
for label, doc in (
    ("passive-patch", journal("passive_patch", LEG)),
    ("passive-restore", journal("passive_restore", ACT)),
    ("full-restore", FULL_L),
    ("non-ascii", FULL_UNICODE),
):
    restore = doc["restore"]
    keys = ("activation_method", "mutation_kind", "backup_fields", "cleanup_before_restore")
    case(
        f"projection-{label}",
        ALL,
        drefs(ALL, *FP_SPOTS),
        "canonical_restore_projection",
        {"journal": doc},
        ok({key: restore[key] for key in keys}),
    )
    case(
        f"fingerprint-golden-{label}",
        ALL,
        drefs(ALL, *FP_SPOTS),
        "restore_spec_fingerprint",
        {"journal": doc},
        ok(fingerprint(restore)),
    )
for name, doc, code in (
    ("not-an-object", "journal", "malformed_restore"),
    ("missing-restore", {"backups": {}}, "malformed_restore"),
    ("missing-mutation-kind", mut(PRE_L, restore__mutation_kind=DELETE), "malformed_restore"),
    ("backup-field-not-a-string", mut(PRE_L, restore__backup_fields={MC_F: 1}), "malformed_restore"),
):
    for label, fn in (("projection", "canonical_restore_projection"), ("fingerprint", "restore_spec_fingerprint")):
        case(f"{label}-{name}", ALL, drefs(ALL, *FP_SPOTS), fn, {"journal": doc}, err(code))

# normalize_child_list (August §5 "Journaled child evidence", amendment-2 §5.3) ------------------------
fn = "normalize_child_list"
E_MC, E_CRED = entry(child(gname(MC_B), MC_B)), entry(child(gname(CRED_B), CRED_B))
E_EARLY = entry(child("a-" + gname(CRED_B), CRED_B))
NCL = drefs(ALL, "A:537-542", "C:280-281")
case("child-list-sorts", ALL, NCL, fn, {"entries": [E_MC, E_CRED, E_EARLY]}, ok([E_EARLY, E_CRED, E_MC]))
case("child-list-collapses-identical-duplicate", ALL, NCL, fn, {"entries": [E_MC, E_CRED, E_MC]}, ok([E_CRED, E_MC]))
case("child-list-empty", ALL, NCL, fn, {"entries": []}, ok([]))
case(
    "child-list-conflicting-duplicate-blocks",
    ALL,
    NCL,
    fn,
    {"entries": [E_MC, dict(E_MC, uid="uid-other")]},
    err("conflicting_child_evidence"),
)
case("child-list-not-a-list", ALL, NCL, fn, {"entries": E_MC}, err("malformed_child_entry"))
case("child-list-entry-without-name", ALL, NCL, fn, {"entries": [dict(E_MC, name="")]}, err("malformed_child_entry"))

# validate_cleanup_transition (July §4a state machine) --------------------------------------------------
fn = "validate_cleanup_transition"
CT = drefs(ALL, "J:657-672")
C_NS = cleanup_record("not_started")
DR = DONE_L["restore"]
C_IP = cleanup_record("intent_persisted", DR)
C_DA = cleanup_record("delete_accepted", DR)
C_RR = cleanup_record("recovery_required", DR)
C_RR_ACC = cleanup_record("recovery_required", DR, accepted=True)
C_CO = cleanup_record("completed", DR)
C_RP = cleanup_record("repaired", DR)
C_RP_ACC = cleanup_record("repaired", DR, accepted=True)
C_DA_RETRY = dict(C_DA, final_get_resource_version="2010", delete_accepted_at="2024-01-01T15:10:00Z")


def ctrans(case_id, previous, candidate, expect):
    result = ok(candidate) if expect is None else err(expect)
    case(case_id, ALL, CT, fn, {"previous_cleanup": previous, "candidate_cleanup": candidate}, result)


for name, previous, candidate in (
    ("not-started-idempotent", C_NS, C_NS),
    ("not-started-to-intent", C_NS, C_IP),
    ("intent-idempotent", C_IP, C_IP),
    ("intent-to-delete-accepted", C_IP, C_DA),
    ("intent-to-recovery", C_IP, C_RR),
    ("delete-accepted-retry", C_DA, C_DA_RETRY),
    ("delete-accepted-to-completed", C_DA, C_CO),
    ("delete-accepted-to-recovery", C_DA, C_RR_ACC),
    ("recovery-idempotent", C_RR, C_RR),
    ("recovery-to-repaired", C_RR, C_RP),
    ("recovery-after-accepted-to-repaired", C_RR_ACC, C_RP_ACC),
    ("completed-idempotent", C_CO, C_CO),
    ("repaired-idempotent", C_RP, C_RP),
):
    ctrans(f"cleanup-edge-{name}", previous, candidate, None)
for name, previous, candidate in (
    ("not-started-to-delete-accepted", C_NS, C_DA),
    ("not-started-to-completed", C_NS, C_CO),
    ("intent-to-completed", C_IP, C_CO),
    ("intent-to-repaired", C_IP, C_RP),
    ("intent-to-not-started", C_IP, C_NS),
    ("delete-accepted-to-intent", C_DA, C_IP),
    ("delete-accepted-to-repaired", C_DA, C_RP_ACC),
    ("recovery-to-completed", C_RR_ACC, C_CO),
    ("recovery-to-intent", C_RR, C_IP),
    ("completed-to-recovery", C_CO, C_RR_ACC),
    ("completed-to-not-started", C_CO, C_NS),
    ("repaired-to-recovery", C_RP, C_RR),
    ("repaired-to-completed", C_RP_ACC, C_CO),
):
    ctrans(f"cleanup-edge-{name}-blocks", previous, candidate, "invalid_cleanup_transition")
for name, previous, candidate in (
    ("intent-rewrites-intent-at", C_IP, dict(C_IP, intent_at="2024-01-01T15:09:00Z")),
    ("intent-to-delete-accepted-new-operation", C_IP, dict(C_DA, operation_id=OTHER_UUID)),
    ("retry-rewrites-intent-at", C_DA, dict(C_DA_RETRY, intent_at="2024-01-01T15:09:00Z")),
    ("completed-rewrites-accepted-pair", C_DA, dict(C_CO, delete_accepted_at="2024-01-01T15:10:00Z")),
    ("recovery-drops-accepted-pair", C_DA, C_RR),
    ("recovery-invents-accepted-pair", C_IP, C_RR_ACC),
    ("recovery-rewritten", C_RR, dict(C_RR, recovery=dict(C_RR["recovery"], required_at=T_REPAIR))),
    ("repaired-rewrites-recovery", C_RR, dict(C_RP, recovery=dict(C_RP["recovery"], reason_code="replacement_uid"))),
    ("repaired-drops-accepted-pair", C_RR_ACC, C_RP),
    ("completed-rewritten", C_CO, dict(C_CO, completed_at="2024-01-01T15:30:00Z")),
):
    ctrans(f"cleanup-edge-{name}-blocks", previous, candidate, "frozen_field_changed")
ctrans("cleanup-edge-invalid-candidate-blocks", C_IP, dict(C_DA, delete_accepted_at=None), "invalid_cleanup_state")
ctrans("cleanup-edge-invalid-previous-blocks", dict(C_NS, state="deleting"), C_IP, "malformed_cleanup")
# The direct helper sees only the two cleanup records, so it binds the repair to their operation.
OP_1 = "00000000-0000-4000-8000-000000000001"
OP_2 = "00000000-0000-4000-8000-000000000002"
ctrans(
    "cleanup-edge-repair-names-another-operation-blocks",
    dict(C_RR, operation_id=OP_1),
    dict(C_RP, operation_id=OP_1, repair=dict(C_RP["repair"], operation_id=OP_2)),
    "repair_identity_mismatch",
)

# validate_journal_transition (July §§1a/4a, August §§4-5 and 10) --------------------------------------
fn = "validate_journal_transition"
JT = ("J:220-228", "J:354-366", "A:537-542", "A:777-788")


def jtrans(case_id, lanes, spots, previous, candidate, expect):
    result = ok(candidate) if expect is None else err(expect)
    case(case_id, lanes, drefs(lanes, *spots), fn, {"previous": previous, "candidate": candidate}, result)


for kind, contract in KINDS:
    jtrans(
        f"transition-freeze-write-{tag(kind, contract)}",
        JLANES[contract],
        ("A:152-163", "J:92-94"),
        None,
        journal(kind, contract),
        None,
    )
jtrans("transition-freeze-write-completed-blocks", ALL, ("A:152-163",), None, FULL_L, "invalid_freeze_write")
jtrans("transition-freeze-write-with-cleanup-blocks", ALL, ("A:152-163",), None, IP, "invalid_freeze_write")
jtrans("transition-freeze-write-invalid-blocks", ALL, ("A:152-163",), None, mut(PRE_L, run_id=""), "malformed_journal")
jtrans("transition-invalid-previous-blocks", ALL, ("A:165-169",), mut(PRE_L, run_id=""), PRE_L, "malformed_journal")
PP_PATCHED = mut(journal("passive_patch", LEG), restore__generation=4)
for name, lanes, previous, candidate in (
    ("idempotent", ALL, PRE_L, PRE_L),
    ("pre-to-partial", LEGACY, PRE_L, PARTIAL),
    ("partial-to-completed", LEGACY, PARTIAL, FULL_L),
    ("pre-to-completed", LEGACY, PRE_L, FULL_L),
    ("passive-patch-accepted", LEGACY, journal("passive_patch", LEG), PP_PATCHED),
    ("passive-patch-completed", LEGACY, PP_PATCHED, PATCH_L),
    ("completed-to-post", LEGACY, FULL_L, POST),
    ("post-to-revalidated", LEGACY, POST, journal("full_restore", LEG, "revalidated")),
    ("cleanup-intent", LEGACY, journal("full_restore", LEG, "revalidated"), IP),
    ("cleanup-delete-accepted", LEGACY, IP, DA),
    ("cleanup-retry", LEGACY, DA, mut(DA, cleanup=C_DA_RETRY)),
    ("cleanup-completed", LEGACY, DA, CO),
    ("cleanup-repaired", LEGACY, RR, RP),
    (
        "child-added-before-existing",
        LEGACY,
        PARTIAL,
        mut(PARTIAL, **{f"{VR}__managed_clusters": [entry(child("a-" + gname(MC_B), MC_B)), MC_ENTRY]}),
    ),
    ("waiver-recorded", LEGACY, PRE_L, mut(PRE_L, waiver=waiver("both"))),
):
    jtrans(f"transition-{name}", lanes, JT, previous, candidate, None)
for name, previous, candidate in (
    ("run-id", PRE_L, mut(PRE_L, run_id=OTHER_UUID)),
    ("resolved-at", PRE_L, mut(PRE_L, resolved_at=T_VERIFIED)),
    ("backup-uid", PRE_L, mut(PRE_L, backups__credentials__uid="uid-replacement")),
    ("backup-warnings", PRE_L, mut(PRE_L, backups__credentials__warnings=1)),
    (
        "category-removed",
        journal("passive_restore", LEG),
        mut(journal("passive_restore", LEG), backups__activation_resources_generic=DELETE),
    ),
    (
        "category-added",
        mut(journal("passive_restore", LEG), backups__activation_resources_generic=DELETE),
        journal("passive_restore", LEG),
    ),
    ("restore-name", PRE_L, mut(PRE_L, restore__name="acm-restore-2")),
    ("acm-minor", PRE_L, mut(PRE_L, restore__acm_minor="2.15")),
    (
        "precondition",
        journal("passive_patch", LEG),
        mut(journal("passive_patch", LEG), restore__passive_patch_precondition__resource_version="1002"),
    ),
    ("restore-uid", PARTIAL, mut(PARTIAL, restore__uid="uid-replacement")),
    ("restore-generation", PARTIAL, mut(PARTIAL, restore__generation=5)),
    ("restore-uid-cleared", PARTIAL, mut(PARTIAL, restore__uid=None)),
    ("backup-names-verified-at", PARTIAL, mut(PARTIAL, restore__backup_names_verified_at=T_COMPLETED)),
    ("completed-at", FULL_L, mut(FULL_L, restore__completed_at=T_NAMES)),
    ("names-verified-at", FULL_L, mut(FULL_L, restore__names_verified_at=T_COMPLETED)),
    ("post-activation-completed-at", POST, mut(POST, post_activation__completed_at=T_REVALIDATED)),
    ("post-activation-names-cleared", POST, mut(POST, post_activation__names_verified_at=None, waiver=waiver("both"))),
    (
        "teardown-revalidated-at",
        journal("full_restore", LEG, "revalidated"),
        mut(journal("full_restore", LEG, "revalidated"), restore__teardown_revalidated_at=T_INTENT),
    ),
):
    jtrans(f"transition-{name}-changed-blocks", ALL, JT, previous, candidate, "frozen_field_changed")
for name, previous, candidate in (
    ("child-removed", PARTIAL, mut(PARTIAL, **{f"{VR}__managed_clusters": []})),
    (
        "child-uid-rewritten",
        PARTIAL,
        mut(PARTIAL, **{f"{VR}__managed_clusters__0__uid": "uid-other"}),
    ),
):
    jtrans(f"transition-{name}-blocks", ALL, JT, previous, candidate, "child_entry_rewritten")
jtrans(
    "transition-cleanup-skips-intent-blocks",
    ALL,
    ("J:657-672",),
    journal("full_restore", LEG, "revalidated"),
    DA,
    "invalid_cleanup_transition",
)
jtrans("transition-cleanup-terminal-blocks", ALL, ("J:668-670",), CO, RR, "invalid_cleanup_transition")
jtrans(
    "transition-cleanup-retry-rewrites-operation-blocks",
    ALL,
    ("J:663",),
    DA,
    mut(DA, cleanup=dict(C_DA_RETRY, operation_id=OTHER_UUID)),
    "frozen_field_changed",
)

# validate_waiver (July §2 and §4) ---------------------------------------------------------------------
fn = "validate_waiver"
WV = drefs(ALL, "J:454-470", "J:566-571")
NAMES = ["cluster-a", "cluster-b"]


def wcase(case_id, candidate, expected_names, scope, expect):
    result = ok(candidate) if expect is None else err(expect)
    inp = {"candidate": candidate, "expected_names": expected_names, "scope": scope}
    case(case_id, ALL, WV, fn, inp, result)


wcase("waiver-activation", waiver("activation"), NAMES, "activation", None)
wcase("waiver-both-covers-post-activation", waiver("both", request_id="CHG-1"), NAMES, "post_activation", None)
wcase("waiver-both-covers-both", waiver("both"), NAMES, "both", None)
wcase("waiver-null-blocks", None, NAMES, "activation", "malformed_waiver")
wcase("waiver-missing-reason-blocks", waiver("activation", reason=DELETE), NAMES, "activation", "malformed_waiver")
wcase(
    "waiver-journaled-at-malformed-blocks",
    waiver("activation", journaled_at="now"),
    NAMES,
    "activation",
    "malformed_waiver",
)
wcase("waiver-scope-not-covered-blocks", waiver("activation"), NAMES, "post_activation", "waiver_scope_mismatch")
wcase("waiver-partial-scope-for-both-blocks", waiver("post_activation"), NAMES, "both", "waiver_scope_mismatch")
wcase("waiver-unknown-requested-scope-blocks", waiver("both"), NAMES, "teardown", "waiver_scope_mismatch")
wcase("waiver-no-expected-names-blocks", waiver("both"), [], "activation", "waiver_expected_names_empty")
wcase("waiver-expected-names-not-a-list-blocks", waiver("both"), "cluster-a", "activation", "malformed_expected_names")
wcase("waiver-expected-name-empty-blocks", waiver("both"), ["cluster-a", ""], "activation", "malformed_expected_names")

# validate_repair (July §4a "Resume and operator repair") ------------------------------------------------
fn = "validate_repair"
RPS = drefs(ALL, "J:216-218", "J:766-787")
RR_ACC = journal("full_restore", LEG, "revalidated", "recovery_required", accepted=True)


def rcase(case_id, candidate, doc, expect):
    result = expect if isinstance(expect, dict) else err(expect)
    case(case_id, ALL, RPS, fn, {"candidate": candidate, "journal": doc}, result)


rcase("repair-recovery-required", REPAIR, RR, ok(dict(RR["cleanup"], state="repaired", repair=REPAIR)))
rcase(
    "repair-preserves-accepted-delete",
    REPAIR,
    RR_ACC,
    ok(dict(RR_ACC["cleanup"], state="repaired", repair=REPAIR)),
)
rcase("repair-delete-accepted-blocks", REPAIR, DA, "repair_not_permitted")
rcase("repair-completed-blocks", REPAIR, CO, "repair_not_permitted")
rcase("repair-repaired-blocks", REPAIR, RP, "repair_not_permitted")
rcase("repair-missing-actor-blocks", dict(REPAIR, actor=""), RR, "malformed_repair")
rcase("repair-extra-key-blocks", dict(REPAIR, absence_verified_at=T_ABSENT), RR, "malformed_repair")
rcase("repair-no-inspected-evidence-blocks", dict(REPAIR, inspected_evidence=[]), RR, "malformed_repair")
rcase("repair-run-id-mismatch-blocks", dict(REPAIR, run_id=OTHER_UUID), RR, "repair_identity_mismatch")
rcase("repair-operation-id-mismatch-blocks", dict(REPAIR, operation_id=OTHER_UUID), RR, "repair_identity_mismatch")
rcase("repair-invalid-journal-blocks", REPAIR, mut(RR, cleanup__recovery=None), "invalid_cleanup_state")

# validate_waiver_request / validate_repair_request (plan Task 6: the operator inputs) ----------------------
# The request is the journal record minus what journaling adds, held to the same field rules.
fn = "validate_waiver_request"
WREQ = {key: value for key, value in waiver("activation").items() if key not in ("flag", "journaled_at", "outcome")}


def wrcase(case_id, candidate, expect):
    case(case_id, ALL, WV, fn, {"candidate": candidate}, ok(candidate) if expect is None else err(expect))


wrcase("waiver-request-activation", WREQ, None)
wrcase("waiver-request-both-with-request-id", dict(WREQ, scope="both", request_id="CHG-1"), None)
wrcase("waiver-request-post-activation", dict(WREQ, scope="post_activation"), None)
wrcase("waiver-request-null-blocks", None, "malformed_waiver")
wrcase("waiver-request-missing-scope-blocks", {k: v for k, v in WREQ.items() if k != "scope"}, "malformed_waiver")
wrcase("waiver-request-null-scope-blocks", dict(WREQ, scope=None), "malformed_waiver")
wrcase("waiver-request-unknown-scope-blocks", dict(WREQ, scope="teardown"), "malformed_waiver")
wrcase("waiver-request-empty-actor-blocks", dict(WREQ, actor=""), "malformed_waiver")
wrcase("waiver-request-null-reason-blocks", dict(WREQ, reason=None), "malformed_waiver")
wrcase("waiver-request-empty-request-id-blocks", dict(WREQ, request_id=""), "malformed_waiver")
wrcase("waiver-request-journal-field-blocks", dict(WREQ, outcome="waived"), "malformed_waiver")

fn = "validate_repair_request"
RREQ = {key: value for key, value in REPAIR.items() if key != "acknowledged_at"}


def rrcase(case_id, candidate, expect):
    case(case_id, ALL, RPS, fn, {"candidate": candidate}, ok(candidate) if expect is None else err(expect))


rrcase("repair-request-complete", RREQ, None)
rrcase("repair-request-null-blocks", None, "malformed_repair")
rrcase("repair-request-empty-actor-blocks", dict(RREQ, actor=""), "malformed_repair")
rrcase("repair-request-null-reason-blocks", dict(RREQ, reason=None), "malformed_repair")
rrcase("repair-request-no-evidence-blocks", dict(RREQ, inspected_evidence=[]), "malformed_repair")
rrcase(
    "repair-request-empty-evidence-item-blocks", dict(RREQ, inspected_evidence=["audit-log", ""]), "malformed_repair"
)
rrcase("repair-request-run-id-not-uuid-blocks", dict(RREQ, run_id="run-1"), "malformed_repair")
rrcase(
    "repair-request-operation-id-missing-blocks",
    {k: v for k, v in RREQ.items() if k != "operation_id"},
    "malformed_repair",
)
rrcase("repair-request-journal-field-blocks", dict(RREQ, acknowledged_at=T_REPAIR), "malformed_repair")

# --- Selection, ownership and completion refinements --------------------------------------
# a non-string resource type is an unsupported type, never an uncoded TypeError.
for label, rtype in [("list", []), ("object", {}), ("null", None)]:
    for fn_name, inp in [
        ("predict_latest_backup", {"inventory": [], "resource_type": rtype}),
        ("select_latest_evidence", {"inventory": [], "resource_type": rtype, "namespace": NS}),
        ("predict_correlated_backup", {"inventory": [], "source_name": SRC, "resource_type": rtype}),
        ("select_correlated_evidence", {"inventory": [], "source_name": SRC, "resource_type": rtype, "namespace": NS}),
    ]:
        case(f"{fn_name}-resource-type-{label}-rejected", ALL, [], fn_name, inp, err("unsupported_resource_type"), True)

# the 2.17 -active equality predictions run through select_correlated_evidence, so a selected
# Backup that fails the seven-field projection blocks even when its name matches.
fn = "freeze_one_shot_backups"
for label, inventory in [
    ("credentials-failed", [mc_b, backup(CRED_B, phase="Failed"), res_b, gen_b]),
    ("credentials-errors", [mc_b, backup(CRED_B, errors=1), res_b, gen_b]),
]:
    case(
        f"freeze-full-2.17-active-equals-{label}-blocks",
        V17,
        refs2(V17, "active") + refs(V17, "correlated"),
        fn,
        freeze("full_restore", "active_2_17", inventory, FULL_CONCRETE),
        err("backup_not_completed" if label == "credentials-failed" else "backup_has_errors"),
        True,
    )

# passive_patch generated names are predicted before the PATCH (amendment-2 section 4.2). The
# activation-only requests plus the ordinary sync-branch requests from the frozen activation
# Backups are the roles; historical owner children are not.
fn = "predict_passive_patch_child_names"
REF_TABLES["sync_branch"] = {
    "2.14": "restore_controller.go:519-544",
    "2.15": "restore_controller.go:519-544",
    "2.16": "restore_controller.go:521-546",
    "2.17": "restore_controller.go:675-711",
    "5.0": "restore_controller.go:675-711",
}
# Legacy activation renames the activation-step Credentials and ResourcesGeneric children with
# "-active" when those options are not skip (U2.12 restore_controller.go:549-552 and equivalents);
# the sync branch's unsuffixed Credentials output is the one the hive/cluster shortcut shares (D §1.2).
REF_TABLES["legacy_active"] = {
    "2.14": "restore_controller.go:740-743",
    "2.15": "restore_controller.go:740-743",
    "2.16": "restore_controller.go:744-747",
}
case(
    "patch-names-legacy",
    LEGACY,
    refs2(LEGACY, "name", "only_mc", "sync_branch", "legacy_active"),
    fn,
    {"controller_contract": LEG, "acm_restore_name": R, "frozen_backups": PATCH_FROZEN},
    ok(
        {
            "ManagedClusters": gname(MC_B),
            "CredentialsActive": gname(ACT_CRED_B, True),
            "ResourcesGenericActive": gname(ACT_GEN_B, True),
            "Credentials": gname(ACT_CRED_B),
            "Resources": gname(ACT_RES_B),
            "ResourcesGeneric": gname(ACT_GEN_B),
        }
    ),
)
case(
    "patch-names-legacy-active-collision-blocks",
    LEGACY,
    refs2(LEGACY, "name", "legacy_active"),
    fn,
    {
        "controller_contract": LEG,
        "acm_restore_name": R,
        "frozen_backups": dict(PATCH_FROZEN, activation_resources=proj(ACT_CRED_B + "-active")),
    },
    err("generated_name_collision"),
    True,
)
case(
    "patch-names-2.17",
    V17,
    refs2(V17, "name", "only_mc", "active", "sync_branch"),
    fn,
    {"controller_contract": A17, "acm_restore_name": R, "frozen_backups": PATCH_FROZEN},
    ok(
        {
            "ManagedClusters": gname(MC_B),
            "CredentialsActive": gname(ACT_CRED_B, True),
            "ResourcesGenericActive": gname(ACT_GEN_B, True),
            "Credentials": gname(ACT_CRED_B),
            "Resources": gname(ACT_RES_B),
            "ResourcesGeneric": gname(ACT_GEN_B),
        }
    ),
)
for lanes, contract in ((LEGACY, LEG), (V17, A17)):
    tag = "legacy" if contract == LEG else "2.17"
    case(
        f"patch-names-{tag}-truncation-collision-blocks",
        lanes,
        refs2(lanes, "name"),
        fn,
        {"controller_contract": contract, "acm_restore_name": colliding_restore, "frozen_backups": PATCH_FROZEN},
        err("generated_name_collision"),
        True,
    )
case(
    "patch-names-missing-category-rejected",
    LEGACY,
    [],
    fn,
    {
        "controller_contract": LEG,
        "acm_restore_name": R,
        "frozen_backups": {k: v for k, v in PATCH_FROZEN.items() if k != "activation_resources"},
    },
    err("frozen_backups_invalid"),
    True,
)
case(
    "patch-names-unknown-contract-rejected",
    ALL,
    [],
    fn,
    {"controller_contract": "legacy", "acm_restore_name": R, "frozen_backups": PATCH_FROZEN},
    err("unknown_controller_contract"),
    True,
)

# membership is the exact controller owner (group, kind, name and UID); a status-named child
# is validated straight from the namespace list, so an impostor at a required locator still blocks.
fn = "one_shot_completion"
imp_mc = child(gname(MC_B), MC_B, refs=[owner_ref(uid="uid-previous")])
case(
    "one-shot-impostor-at-required-locator-blocks",
    ALL,
    OS_L + OS_17,
    fn,
    one_shot("passive_restore", A17, {"managed_clusters": proj(MC_B)}, status4(mc=gname(MC_B)), [imp_mc]),
    err("velero_restore_owner_mismatch"),
    True,
)
old_uid_child = child("stale", "acm-managed-clusters-schedule-20231231120000", "Failed", refs=[owner_ref(uid="uid-x")])
case(
    "one-shot-old-uid-child-outside-locators-ignored",
    V17,
    OS_17,
    fn,
    one_shot("passive_restore", A17, {"managed_clusters": proj(MC_B)}, status4(mc=gname(MC_B)), [c_mc, old_uid_child]),
    ok(lists(managed_clusters=[c_mc])),
)
fn = "passive_patch_completion"
for lanes, contract, post, children in ((LEGACY, LEG, LEG_POST, LEG_CHILDREN), (V17, A17, P17_POST, P17_CHILDREN)):
    tag = "legacy" if contract == LEG else "2.17"
    case(
        f"patch-{tag}-impostor-at-required-locator-blocks",
        lanes,
        PP_L if contract == LEG else PP_17,
        fn,
        patch(contract, post, [c for c in children if c is not p_mc] + [imp_mc]),
        err("velero_restore_owner_mismatch"),
        True,
    )

# an unused one-shot status locator is not itself a completion condition; only the legacy
# immutable absence of activation_resources_generic requires an empty generic locator.
fn = "one_shot_completion"
case(
    "one-shot-passive-2.17-unused-locator-on-role-child-accepted",
    V17,
    OS_17,
    fn,
    one_shot(
        "passive_restore", A17, {"managed_clusters": proj(MC_B)}, status4(mc=gname(MC_B), cred=gname(MC_B)), [c_mc]
    ),
    ok(lists(managed_clusters=[c_mc])),
)
case(
    "one-shot-passive-legacy-unused-resources-locator-accepted",
    LEGACY,
    OS_L,
    fn,
    one_shot(*PL, PASSIVE_LEGACY_NO_GEN, status4(mc=gname(MC_B), cred=gname(CRED_B), res=gname(MC_B)), [c_mc, c_cred]),
    ok(lists(managed_clusters=[c_mc], activation_credentials=[c_cred])),
)

# every non-empty current status locator resolves to an exact-owner Completed child, even
# when unchanged; unchanged historical ordinary children are not rebound to activation Backups.
fn = "passive_patch_completion"
case(
    "patch-2.17-unchanged-locator-child-missing-blocks",
    V17,
    PP_17,
    fn,
    patch(A17, P17_POST, [c for c in P17_CHILDREN if c is not old_cred]),
    err("required_child_missing"),
    True,
)
case(
    "patch-legacy-unchanged-locator-child-missing-blocks",
    LEGACY,
    PP_L,
    fn,
    patch(LEG, LEG_POST, [c for c in LEG_CHILDREN if c is not old_res]),
    err("required_child_missing"),
    True,
)
case(
    "patch-2.17-unchanged-locator-child-running-blocks",
    V17,
    PP_17,
    fn,
    patch(A17, P17_POST, [c for c in P17_CHILDREN if c is not old_res] + [child(gname(RES_B), RES_B, "InProgress")]),
    err("velero_restore_not_completed"),
    True,
)
case(
    "patch-2.17-unchanged-locator-impostor-blocks",
    V17,
    PP_17,
    fn,
    patch(
        A17,
        P17_POST,
        [c for c in P17_CHILDREN if c is not old_gen] + [child(gname(GEN_B), GEN_B, refs=[owner_ref(uid="uid-x")])],
    ),
    err("velero_restore_owner_mismatch"),
    True,
)
# a current-cohort -active member of the credentials or generic locator is bound to its
# activation category; a matching frozen-bound -active child elsewhere does not mask it.
for label, extra in [
    ("credentials", child(gname(CRED_B, True), CRED_B)),
    ("generic", child(gname(GEN_B, True), GEN_B)),
]:
    case(
        f"patch-2.17-current-{label}-active-member-wrong-backup-blocks",
        V17,
        PP_17,
        fn,
        patch(A17, P17_POST, P17_CHILDREN + [extra]),
        err("velero_restore_backup_mismatch"),
        True,
    )
cur_cred_act_bound = child(gname(CRED_B, True), ACT_CRED_B)
case(
    "patch-2.17-current-credentials-active-member-bound-accepted",
    V17,
    PP_17,
    fn,
    patch(A17, P17_POST, [c for c in P17_CHILDREN if c is not p_cred_act] + [cur_cred_act_bound]),
    ok(
        lists(
            managed_clusters=[p_mc],
            activation_credentials=[cur_cred_act_bound],
            activation_resources_generic=[p_gen_act],
        )
    ),
)

case(
    "one-shot-namespace-list-duplicate-name-rejected",
    V17,
    [],
    "one_shot_completion",
    one_shot("passive_restore", A17, {"managed_clusters": proj(MC_B)}, status4(mc=gname(MC_B)), [c_mc, c_mc]),
    err("malformed_restore_list"),
    True,
)


# --- Journal freeze, waiver, recovery and concrete-Backup rules -----------------------------
# The first write carries no verification or completion evidence (August §10).
fn = "validate_journal_transition"
for name, changes in (
    ("names-verified", {"restore__names_verified_at": T_NAMES}),
    ("backup-names-verified", {"restore__backup_names_verified_at": T_VERIFIED}),
):
    jtrans(
        f"transition-freeze-write-{name}-blocks",
        ALL,
        ("A:152-163", "A:779-788"),
        None,
        mut(PRE_L, **changes),
        "invalid_freeze_write",
    )
# The first write precedes every mutation: no accepted generation, no fingerprint, no child
# evidence, and no Restore UID for a one-shot create (July §1 steps 1-3, amendment-2 §5.1).
# passive_patch persists its UID before the PATCH, covered by the accept vectors above.
for name, changes in (
    ("generation", {"restore__generation": FULL_L["restore"]["generation"]}),
    ("spec-fingerprint", {"restore__spec_fingerprint": FULL_L["restore"]["spec_fingerprint"]}),
    ("child-entries", {"restore__velero_restores": FULL_L["restore"]["velero_restores"]}),
    ("one-shot-uid", {"restore__uid": FULL_L["restore"]["uid"]}),
):
    jtrans(
        f"transition-freeze-write-{name}-blocks",
        ALL,
        ("J:92-115", "J:238-243", "C:267-272"),
        None,
        mut(PRE_L, **changes),
        "invalid_freeze_write",
    )
# Every pinned controller lists Velero Backups only in the ACM Restore's namespace
# (U2.12-2.13/restore.go:371,646; U2.14-2.16/restore.go:378,653; U2.17/restore.go:466,747).
jcase(
    "journal-backup-outside-restore-namespace-blocks",
    ALL,
    ("A:199-206",),
    mut(PRE_L, backups__credentials__namespace="another-namespace"),
    "backup_namespace_mismatch",
)
# Post-activation evidence follows restore completion (July §1).
for name, changes in (
    ("names-verified", {"post_activation__names_verified_at": T_POST_NAMES}),
    ("completed", {"post_activation__completed_at": T_POST_DONE, "waiver": waiver("both")}),
):
    jcase(
        f"journal-post-activation-{name}-before-restore-blocks",
        ALL,
        ("J:136-137",),
        mut(PRE_L, **changes),
        "post_activation_premature",
    )
jtrans(
    "transition-freeze-write-post-activation-blocks",
    ALL,
    ("A:152-163", "J:136-137"),
    None,
    mut(PRE_L, post_activation__names_verified_at=T_POST_NAMES),
    "post_activation_premature",
)
# An existing field is reconciled, never rewritten: the waiver included (July §1a).
WAIVED_PRE = mut(PRE_L, waiver=waiver("activation"))
for name, candidate in (
    ("widened", mut(WAIVED_PRE, waiver=waiver("both"))),
    ("actor-changed", mut(WAIVED_PRE, waiver=waiver("activation", actor="another@example.com"))),
    ("cleared", mut(WAIVED_PRE, waiver=None)),
):
    jtrans(f"transition-waiver-{name}-blocks", ALL, JT + ("J:454-470",), WAIVED_PRE, candidate, "frozen_field_changed")
jtrans("transition-waiver-kept", ALL, JT, WAIVED_PRE, WAIVED_PRE, None)
# Completed child evidence is final: no child is added after restore completion (August §5).
jtrans(
    "transition-child-added-after-completion-blocks",
    ALL,
    JT + ("A:511-543",),
    FULL_L,
    mut(FULL_L, **{f"{VR}__managed_clusters": [entry(child("a-" + gname(MC_B), MC_B)), MC_ENTRY]}),
    "frozen_field_changed",
)
# A replacement seen while polling follows an accepted DELETE (July §4a).
jcase(
    "journal-recovery-replacement-during-poll-after-accepted-delete",
    ALL,
    ("J:196-201", "J:665", "J:715-716"),
    mut(RR_ACC, cleanup__recovery__reason_code="replacement_during_poll"),
    None,
)
jcase(
    "journal-recovery-replacement-during-poll-without-accepted-delete-blocks",
    ALL,
    ("J:196-201", "J:665", "J:715-716"),
    mut(RR, cleanup__recovery__reason_code="replacement_during_poll"),
    "invalid_cleanup_state",
)
# full_restore takes its concrete Backups as complete seven-field projections (amendment-2 §3).
fn = "freeze_one_shot_backups"
for name, change in (
    ("alias-name", {"name": "latest"}),
    ("padded-alias-name", {"name": " Skip "}),
    ("other-namespace", {"namespace": "elsewhere"}),
    ("missing-uid", {"uid": DELETE}),
    ("extra-field", {"start": "2024-01-01T12:00:00Z"}),
    ("not-completed", {"phase": "PartiallyFailed"}),
    ("bad-completion", {"completed_at": "2024-01-01 12:05:00"}),
    ("errors", {"errors": 1}),
    ("bool-warnings", {"warnings": True}),
):
    concrete = copy.deepcopy(FULL_CONCRETE)
    concrete["credentials"].update(change)
    concrete["credentials"] = {key: value for key, value in concrete["credentials"].items() if value is not DELETE}
    case(
        f"freeze-full-legacy-concrete-{name}-blocks",
        LEGACY,
        drefs(LEGACY, "C:103-183", "A:171-212"),
        fn,
        freeze("full_restore", "legacy_2_12_2_16", [mc_b, cred_b, res_b, gen_b], concrete),
        err("concrete_backups_invalid"),
        True,
    )

# The public helpers the journal validator shares with the evidence model (August §§3-4).
NS_20240101T120500Z = calendar.timegm((2024, 1, 1, 12, 5, 0)) * 10**9
fn = "rfc3339_ns"
for name, value, result in (
    ("zulu", "2024-01-01T12:05:00Z", NS_20240101T120500Z),
    ("offset", "2024-01-01T14:05:00+02:00", NS_20240101T120500Z),
    ("fraction", "2024-01-01T12:05:00.123456789Z", NS_20240101T120500Z + 123456789),
    ("lowercase-zone", "2024-01-01T12:05:00z", None),
    ("space-separator", "2024-01-01 12:05:00Z", None),
    ("not-a-string", 1704110700, None),
):
    case(f"rfc3339-{name}", ALL, drefs(ALL, "A:171-212"), fn, {"value": value}, ok(result))
fn = "go_normalize"
for name, value, result in (
    ("trims-and-lowers", " \tLatest\u2003", "latest"),
    ("dotted-capital-i", "SK\u0130P", "skip"),
    ("keeps-non-go-space", "\x1cskip", "\x1cskip"),
):
    case(f"go-normalize-{name}", ALL, drefs(ALL, "A:359-428"), fn, {"value": value}, ok(result))
fn = "validate_backup_projection"
case(
    "backup-projection-accepted",
    ALL,
    drefs(ALL, "A:171-212"),
    fn,
    {"value": projection(cred_b), "namespace": NS},
    ok(projection(cred_b)),
)
for name, value, namespace in (
    ("alias-name", dict(projection(cred_b), name="latest"), NS),
    ("other-namespace", projection(cred_b), "elsewhere"),
    ("extra-field", dict(projection(cred_b), start="2024-01-01T12:00:00Z"), NS),
    ("negative-warnings", dict(projection(cred_b), warnings=-1), NS),
    ("not-an-object", [], NS),
):
    case(
        f"backup-projection-{name}-rejected",
        ALL,
        drefs(ALL, "A:171-212"),
        fn,
        {"value": value, "namespace": namespace},
        err("malformed_backup_projection"),
        True,
    )


# Design-document sections for the cases that pin R4-04 rules rather than a controller source line.
DEFAULT_SPOTS = {
    "controller_contract_for_acm_minor": ("A:456-483",),
    "normalize_backup_evidence": ("A:171-212",),
    "predict_latest_backup": ("C:47-71", "A:244-265"),
    "select_latest_evidence": ("C:47-71", "A:244-265"),
    "predict_correlated_backup": ("C:72-102", "A:266-303"),
    "select_correlated_evidence": ("C:72-102", "A:266-303"),
    "one_shot_required_predictions": ("C:103-183",),
    "freeze_one_shot_backups": ("C:103-183",),
    "generated_child_name": ("C:184-264",),
    "predict_one_shot_child_names": ("C:184-264",),
    "one_shot_completion": ("C:184-264",),
    "passive_patch_cohort": ("A:544-616",),
    "passive_patch_completion": ("A:544-616",),
    "predict_passive_patch_child_names": ("A:544-616", "C:236-264"),
    "acm_phase_accepts": ("A:617-642",),
    "passive_patch_required_predictions": ("A:213-243", "A:359-428"),
    "freeze_passive_patch_backups": ("A:213-243", "A:359-428"),
}

# passive_patch auxiliary Backup freeze (A §3 "Journal categories" and §4 step 4; C §§1-2). Under the
# patched skip->latest/latest/latest sync Restore every lane resolves ManagedClusters, Credentials,
# Resources and ResourcesGeneric by direct `latest`; 2.17 also resolves CredentialsActive and
# ResourcesGenericActive as the latest Credentials/ResourcesGeneric Backup correlated from its own
# name, which must be that same Backup. R4-04 requires all four categories (the journal does).
PP_REQ_L = refs(LEGACY, "tokens", "latest", "sort") + refs2(LEGACY, "only_mc", "sync_branch")
PP_REQ_17 = refs(V17, "tokens", "latest", "sort", "correlated") + refs2(V17, "only_mc", "sync_branch", "active")
PP_LANES = ((LEGACY, LEG, PP_REQ_L, "legacy"), (V17, A17, PP_REQ_17, "2.17"))
PATCH_LATEST_REQS = [
    req("ManagedClusters", "latest", "required", "managed_clusters"),
    req("Credentials", "latest", "required", "activation_credentials"),
    req("Resources", "latest", "required", "activation_resources"),
    req("ResourcesGeneric", "latest", "required", "activation_resources_generic"),
]
fn = "passive_patch_required_predictions"
case("patch-predictions-legacy", LEGACY, PP_REQ_L, fn, {"controller_contract": LEG}, ok(PATCH_LATEST_REQS))
case(
    "patch-predictions-2.17",
    V17,
    PP_REQ_17,
    fn,
    {"controller_contract": A17},
    ok(
        PATCH_LATEST_REQS
        + [
            req("CredentialsActive", "correlated", "equals", "activation_credentials", "activation_credentials"),
            req(
                "ResourcesGenericActive",
                "correlated",
                "equals",
                "activation_resources_generic",
                "activation_resources_generic",
            ),
        ]
    ),
)
case(
    "patch-predictions-unknown-contract-rejected",
    ALL,
    [],
    fn,
    {"controller_contract": "legacy"},
    err("unknown_controller_contract"),
    True,
)

fn = "freeze_passive_patch_backups"
NEW = "2024-01-02T12:00:00Z"
PATCH_INVENTORY = [
    backup(MC_B),
    backup(CRED_B),
    backup(ACT_CRED_B, start=NEW),
    backup(RES_B),
    backup(ACT_RES_B, start=NEW),
    backup(GEN_B),
    backup(ACT_GEN_B, start=NEW),
]
PREFIX_OF = {
    "managed_clusters": "acm-managed-clusters-schedule",
    "activation_credentials": "acm-credentials-schedule",
    "activation_resources": "acm-resources-schedule-",
    "activation_resources_generic": "acm-resources-generic-schedule",
}


def pfreeze(contract, inventory):
    return {"controller_contract": contract, "inventory": inventory, "namespace": NS}


for lanes, contract, spots, tag in PP_LANES:
    # The derived freeze is the PATCH_FROZEN evidence every passive_patch vector above uses.
    case(f"patch-freeze-{tag}", lanes, spots, fn, pfreeze(contract, PATCH_INVENTORY), ok(PATCH_FROZEN))
    for category, prefix in PREFIX_OF.items():
        inventory = [raw for raw in PATCH_INVENTORY if not raw["metadata"]["name"].startswith(prefix)]
        case(
            f"patch-freeze-{tag}-{category}-missing-blocks",
            lanes,
            spots,
            fn,
            pfreeze(contract, inventory),
            err("required_prediction_missing"),
            category == "activation_resources_generic",
        )
    for label, extra in (
        ("credentials", backup("acm-credentials-schedule-20240102120001", start=NEW)),
        ("resources", backup("acm-resources-schedule-20240102120001", start=NEW)),
        ("generic", backup("acm-resources-generic-schedule-20240102120001", start=NEW)),
    ):
        case(
            f"patch-freeze-{tag}-{label}-latest-tie-blocks",
            lanes,
            spots,
            fn,
            pfreeze(contract, PATCH_INVENTORY + [extra]),
            err("latest_ambiguous"),
            True,
        )
    for label, extra in (
        ("credentials", backup("acm-credentials-schedule-20240103120000", "PartiallyFailed", "2024-01-03T12:00:00Z")),
        ("generic", backup("acm-resources-generic-schedule-20240103120000", "PartiallyFailed", "2024-01-03T12:00:00Z")),
    ):
        case(
            f"patch-freeze-{tag}-newest-{label}-partially-failed-blocks",
            lanes,
            spots,
            fn,
            pfreeze(contract, PATCH_INVENTORY + [extra]),
            err("backup_not_completed"),
            True,
        )
    failed_newest = backup("acm-resources-schedule-20240103120000", "Failed", "2024-01-03T12:00:00Z")
    case(
        f"patch-freeze-{tag}-newest-failed-resources-not-a-candidate",
        lanes,
        spots,
        fn,
        pfreeze(contract, PATCH_INVENTORY + [failed_newest]),
        ok(PATCH_FROZEN),
    )
    case(
        f"patch-freeze-{tag}-unknown-contract-rejected",
        lanes,
        [],
        fn,
        pfreeze("active_2_18", PATCH_INVENTORY),
        err("unknown_controller_contract"),
        True,
    )

# Issue #634 reuses this freeze in preflight and reports independent failures together.
for method, activation_method, kind in (
    ("passive", "patch", "passive_patch"),
    ("passive", "restore", "passive_restore"),
    ("full", "patch", "full_restore"),
):
    case(
        f"activation-method-{kind}",
        ALL,
        refs(ALL, "latest"),
        "activation_mutation_kind",
        {"method": method, "activation_method": activation_method},
        ok(kind),
    )

for lanes, contract, spots, tag in PP_LANES:
    args = {"kind": "passive_patch", "contract": contract, "inventory": PATCH_INVENTORY, "namespace": NS}
    case(f"activation-freeze-{tag}", lanes, spots, "freeze_activation_backups", args, ok(PATCH_FROZEN))
    names = {category: item["name"] for category, item in sorted(PATCH_FROZEN.items())}
    selected = ", ".join(f"{category}={name}" for category, name in names.items())
    case(
        f"activation-preflight-{tag}",
        lanes,
        spots,
        "check_activation_backups",
        args,
        ok(
            {
                "eligible": True,
                "message": f"Secondary hub Backups eligible for activation ({selected})",
                "backups": names,
            }
        ),
    )

# Issue #680: a full restore whose newest Credentials Backup is from a later schedule run than its
# ManagedClusters and Resources Backups must be refused in preflight, as activation refuses it.
FULL_PREFLIGHT_NAMES = {category: item["name"] for category, item in sorted(FULL_FROZEN.items())}
later_cred = backup("acm-credentials-schedule-20240101130000", start="2024-01-01T13:00:00Z")
for lanes, contract in ((LEGACY, LEG), (V17, A17)):
    tag = "legacy" if contract == LEG else "2.17"
    args = {"kind": "full_restore", "contract": contract, "inventory": [mc_b, cred_b, res_b, gen_b], "namespace": NS}
    selected = ", ".join(f"{category}={name}" for category, name in FULL_PREFLIGHT_NAMES.items())
    case(
        f"activation-preflight-full-{tag}",
        lanes,
        refs(lanes, "latest", "correlated", "timestamp"),
        "check_activation_backups",
        args,
        ok(
            {
                "eligible": True,
                "message": f"Secondary hub Backups eligible for activation ({selected})",
                "backups": FULL_PREFLIGHT_NAMES,
            }
        ),
    )
    case(
        f"activation-preflight-full-{tag}-mixed-generation-refused",
        lanes,
        refs(lanes, "latest", "timestamp"),
        "check_activation_backups",
        dict(args, inventory=[mc_b, cred_b, later_cred, res_b, gen_b]),
        ok(
            {
                "eligible": False,
                "message": "mixed_backup_generation: the Backups come from different schedule runs. Unpause the"
                " BackupSchedule if paused, wait for a clean set to sync to the destination hub, or roll back.",
                "backups": {},
            }
        ),
        True,
    )

# A latest generic Backup whose name is not "<token>-<suffix>": the legacy lanes take it directly; 2.17's
# ResourcesGenericActive request correlates from its name (exact hit, fallback or none) and must land
# on the same Backup.
odd_gen = backup("acm-resources-generic-schedulex-20240102120000", start="2024-01-02T12:00:00Z")
odd_inventory = [raw for raw in PATCH_INVENTORY if raw["metadata"]["name"] != ACT_GEN_B] + [odd_gen]
odd_frozen = dict(PATCH_FROZEN, activation_resources_generic=projection(odd_gen))
case(
    "patch-freeze-legacy-noncanonical-generic-taken-directly",
    LEGACY,
    PP_REQ_L,
    fn,
    pfreeze(LEG, odd_inventory),
    ok(odd_frozen),
)
case(
    "patch-freeze-2.17-generic-active-fallback-to-same-backup",
    V17,
    PP_REQ_17,
    fn,
    pfreeze(A17, odd_inventory),
    ok(odd_frozen),
)
exact_other = backup("acm-resources-generic-schedule-20240102120000", start="2024-01-01T09:00:00Z")
case(
    "patch-freeze-2.17-generic-active-exact-hit-other-backup-blocks",
    V17,
    PP_REQ_17,
    fn,
    pfreeze(A17, odd_inventory + [exact_other]),
    err("active_prediction_mismatch"),
    True,
)
far_gen = backup("acm-resources-generic-schedulex-20240102120000", start="2024-01-02T13:00:00Z")
near_copy = backup("copy-acm-resources-generic-schedule", start="2024-01-02T12:00:05Z")
far_inventory = [raw for raw in PATCH_INVENTORY if raw["metadata"]["name"] != ACT_GEN_B] + [far_gen, near_copy]
case(
    "patch-freeze-2.17-generic-active-fallback-other-backup-blocks",
    V17,
    PP_REQ_17,
    fn,
    pfreeze(A17, far_inventory),
    err("active_prediction_mismatch"),
    True,
)
case(
    "patch-freeze-2.17-generic-active-fallback-ambiguous-blocks",
    V17,
    PP_REQ_17,
    fn,
    pfreeze(A17, odd_inventory + [near_copy]),
    err("correlated_ambiguous"),
    True,
)
manual_gen = backup("acm-resources-generic-schedulex-manual", start="2024-01-02T12:00:00Z")
case(
    "patch-freeze-2.17-generic-active-none-blocks",
    V17,
    PP_REQ_17,
    fn,
    pfreeze(A17, [raw for raw in PATCH_INVENTORY if raw["metadata"]["name"] != ACT_GEN_B] + [manual_gen]),
    err("active_prediction_mismatch"),
    True,
)
case(
    "patch-freeze-legacy-generic-without-timestamp-taken-directly",
    LEGACY,
    PP_REQ_L,
    fn,
    pfreeze(LEG, [raw for raw in PATCH_INVENTORY if raw["metadata"]["name"] != ACT_GEN_B] + [manual_gen]),
    ok(dict(PATCH_FROZEN, activation_resources_generic=projection(manual_gen))),
)
odd_cred = backup("acm-credentials-schedulex-manual", start="2024-01-02T12:00:00Z")
case(
    "patch-freeze-2.17-credentials-active-none-blocks",
    V17,
    PP_REQ_17,
    fn,
    pfreeze(A17, [raw for raw in PATCH_INVENTORY if raw["metadata"]["name"] != ACT_CRED_B] + [odd_cred]),
    err("active_prediction_mismatch"),
    True,
)

# --- PR C Task 7: legacy passive_patch hive/cluster requests (PR C decisions amendment §1.2) -----
# D is the PR C decisions amendment. On the legacy lanes the sync branch can request CredentialsHive
# and CredentialsCluster from `latest`: the controller selects the latest Credentials Backup and, when
# its spec.orLabelSelectors is non-empty, returns that same Backup; otherwise it correlates the hive
# and cluster tokens from its name (U2.12-2.16 restore.go getVeleroBackupName).
DOCS["D"] = "2026-09-30-r4-04-pr-c-decisions-amendment.md"
REF_TABLES["shortcut"] = {
    "2.14": "restore.go:529-607",
    "2.15": "restore.go:529-607",
    "2.16": "restore.go:529-607",
}
REF_TABLES["variant_requests"] = {
    "2.14": "restore.go:634-652",
    "2.15": "restore.go:634-652",
    "2.16": "restore.go:634-652",
    "2.17": "restore.go:53-73",
    "5.0": "restore.go:53-73",
}
REF_TABLES["variant_substring"] = {
    "2.14": "restore.go:588-600",
    "2.15": "restore.go:588-600",
    "2.16": "restore.go:588-600",
}
DEFAULT_SPOTS["predict_passive_patch_credential_variants"] = ("D:61-78",)
DEFAULT_SPOTS["require_no_credential_variant_children"] = ("D:79-94",)
DEFAULT_SPOTS["require_same_backup_generation"] = ("J:88-91",)
VAR_L = refs2(LEGACY, "shortcut", "variant_requests", "sync_branch") + refs(LEGACY, "latest", "sort")
VAR_C = VAR_L + refs(LEGACY, "correlated", "timestamp")
HIVE_EXACT = backup("acm-credentials-hive-schedule-20240102120000", start=NEW)
CLUSTER_EXACT = backup("acm-credentials-cluster-schedule-20240102120000", start=NEW)
HIVE_NEAR = backup("acm-credentials-hive-schedule-20240102120010", start="2024-01-02T12:00:10Z")
HIVE_NEAR2 = backup("acm-credentials-hive-schedule-20240102120020", start="2024-01-02T12:00:20Z")
CLUSTER_NEAR = backup("acm-credentials-cluster-schedule-20240102120015", start="2024-01-02T12:00:15Z")
HIVE_FAR = backup("acm-credentials-hive-schedule-20240102130000", start="2024-01-02T13:00:00Z")


def with_selectors(raw, selectors):
    raw = copy.deepcopy(raw)
    raw["spec"] = {} if selectors is ABSENT else {"orLabelSelectors": selectors}
    return raw


SELECTORS = [{"matchExpressions": [{"key": "cluster.open-cluster-management.io/type", "operator": "Exists"}]}]
CRED_SHORTCUT = with_selectors(backup(ACT_CRED_B, start=NEW), SELECTORS)
CRED_PLAIN = with_selectors(backup(ACT_CRED_B, start=NEW), [])


def variants(inventory, contract=LEG, frozen=None, namespace=NS):
    others = [raw for raw in PATCH_INVENTORY if raw["metadata"]["name"] != ACT_CRED_B]
    return {
        "controller_contract": contract,
        "inventory": others + inventory,
        "activation_credentials": proj(ACT_CRED_B) if frozen is None else frozen,
        "namespace": namespace,
    }


fn = "predict_passive_patch_credential_variants"
case("variants-legacy-shortcut", LEGACY, VAR_L, fn, variants([CRED_SHORTCUT]), ok("shortcut"))
case(
    "variants-legacy-shortcut-with-dedicated-backups-unselected",
    LEGACY,
    VAR_L,
    fn,
    variants([CRED_SHORTCUT, HIVE_EXACT, CLUSTER_EXACT]),
    ok("shortcut"),
)
case("variants-legacy-no-candidate", LEGACY, VAR_C, fn, variants([CRED_PLAIN, HIVE_FAR]), ok("no_candidate"))
case(
    "variants-legacy-no-candidate-without-spec",
    LEGACY,
    VAR_C,
    fn,
    variants([with_selectors(backup(ACT_CRED_B, start=NEW), ABSENT)]),
    ok("no_candidate"),
)
case(
    "variants-legacy-null-selectors-no-candidate",
    LEGACY,
    VAR_C,
    fn,
    variants([with_selectors(backup(ACT_CRED_B, start=NEW), None)]),
    ok("no_candidate"),
)
for label, extra in [
    ("hive-exact", [HIVE_EXACT]),
    ("hive-fallback", [HIVE_NEAR]),
    ("cluster-only-exact", [CLUSTER_EXACT]),
    ("cluster-only-fallback", [CLUSTER_NEAR]),
]:
    case(
        f"variants-legacy-{label}-blocks",
        LEGACY,
        VAR_C,
        fn,
        variants([CRED_PLAIN] + extra),
        err("legacy_credential_variant_selected"),
        True,
    )
case(
    "variants-legacy-fallback-ambiguous-blocks",
    LEGACY,
    VAR_C,
    fn,
    variants([CRED_PLAIN, HIVE_NEAR, HIVE_NEAR2]),
    err("correlated_ambiguous"),
    True,
)
newer_cred = with_selectors(backup("acm-credentials-schedule-20240103120000", start="2024-01-03T12:00:00Z"), SELECTORS)
case(
    "variants-legacy-latest-credentials-moved-blocks",
    LEGACY,
    VAR_L,
    fn,
    variants([CRED_SHORTCUT, newer_cred]),
    err("credential_variant_source_mismatch"),
    True,
)
case(
    "variants-legacy-frozen-credentials-missing-blocks",
    LEGACY,
    VAR_L,
    fn,
    variants([]),
    err("credential_variant_source_mismatch"),
    True,
)
tied_cred = with_selectors(backup("acm-credentials-schedule-20240102120000x", start=NEW), SELECTORS)
case(
    "variants-legacy-latest-tie-blocks",
    LEGACY,
    VAR_L,
    fn,
    variants([CRED_SHORTCUT, tied_cred]),
    err("latest_ambiguous"),
    True,
)
for label, selectors in [("string", "matchLabels"), ("object", {"matchLabels": {}})]:
    case(
        f"variants-legacy-selectors-{label}-malformed-blocks",
        LEGACY,
        VAR_L,
        fn,
        variants([with_selectors(backup(ACT_CRED_B, start=NEW), selectors)]),
        err("malformed_inventory"),
        True,
    )
malformed_spec = backup(ACT_CRED_B, start=NEW)
malformed_spec["spec"] = ["orLabelSelectors"]
case(
    "variants-legacy-spec-malformed-blocks",
    LEGACY,
    VAR_L,
    fn,
    variants([malformed_spec]),
    err("malformed_inventory"),
    True,
)
case(
    "variants-2.17-not-requested",
    V17,
    refs2(V17, "variant_requests"),
    fn,
    variants([CRED_PLAIN, HIVE_EXACT], A17),
    ok("not_requested"),
)
for label, contract, frozen, code in [
    ("unknown-contract", "legacy", None, "unknown_controller_contract"),
    ("empty-name", LEG, dict(proj(ACT_CRED_B), name=""), "frozen_backups_invalid"),
    ("null-projection", A17, [], "frozen_backups_invalid"),
    ("missing-field", LEG, {k: v for k, v in proj(ACT_CRED_B).items() if k != "warnings"}, "frozen_backups_invalid"),
    ("other-namespace", LEG, dict(proj(ACT_CRED_B), namespace="other"), "frozen_backups_invalid"),
    ("other-namespace-2.17", A17, dict(proj(ACT_CRED_B), namespace="other"), "frozen_backups_invalid"),
]:
    case(
        f"variants-{label}-rejected",
        ALL,
        [],
        fn,
        variants([CRED_SHORTCUT], contract, frozen),
        err(code),
        True,
    )
# Codex pre-PR finding 1: the selected latest Credentials Backup must be the frozen object,
# all seven fields, before either branch is permitted; a same-name replacement is refused.
for label, live, code in [
    ("replaced-uid", backup(ACT_CRED_B, start=NEW, uid="uid-replacement"), "credential_variant_source_mismatch"),
    (
        "completed-at",
        backup(ACT_CRED_B, start=NEW, completion="2024-01-01T12:06:00Z"),
        "credential_variant_source_mismatch",
    ),
    ("warnings", backup(ACT_CRED_B, start=NEW, warnings=2), "credential_variant_source_mismatch"),
    ("errors", backup(ACT_CRED_B, start=NEW, errors=1), "backup_has_errors"),
    ("phase", backup(ACT_CRED_B, start=NEW, phase="PartiallyFailed"), "backup_not_completed"),
    ("namespace", backup(ACT_CRED_B, start=NEW, namespace="other"), "backup_namespace_mismatch"),
]:
    for branch, selectors in [("shortcut", SELECTORS), ("no-candidate", [])]:
        case(
            f"variants-legacy-{label}-{branch}-frozen-mismatch-blocks",
            LEGACY,
            VAR_L,
            fn,
            variants([with_selectors(live, selectors)]),
            err(code),
            True,
        )
case(
    "variants-legacy-frozen-warnings-differ-blocks",
    LEGACY,
    VAR_L,
    fn,
    variants([CRED_SHORTCUT], frozen=dict(proj(ACT_CRED_B), warnings=1)),
    err("credential_variant_source_mismatch"),
    True,
)

fn = "require_no_credential_variant_children"
VARC_L = refs2(LEGACY, "variant_substring", "owner", "index")
hive_child = child(gname(HIVE_EXACT["metadata"]["name"]), HIVE_EXACT["metadata"]["name"])
cluster_child_later = child(gname(CLUSTER_NEAR["metadata"]["name"]), CLUSTER_NEAR["metadata"]["name"])
contains_child = child(f"{R}-copy-of-hive", "copy-acm-credentials-hive-schedule")
foreign_hive = child(gname(HIVE_EXACT["metadata"]["name"]) + "-x", HIVE_EXACT["metadata"]["name"])
foreign_hive["metadata"]["ownerReferences"] = [owner_ref(uid="uid-previous")]


def no_variants(children, contract=LEG, owner_name=R, owner_uid=RUID):
    return {
        "controller_contract": contract,
        "acm_restore_name": owner_name,
        "acm_restore_uid": owner_uid,
        "namespace_restores": children,
    }


case("variant-children-legacy-clean", LEGACY, VARC_L, fn, no_variants(LEG_CHILDREN), ok(None))
for label, extra in [
    ("historical-hive", child(gname(HIVE_EXACT["metadata"]["name"]), HIVE_EXACT["metadata"]["name"], "Failed")),
    ("current-hive", hive_child),
    ("later-cluster", cluster_child_later),
    ("contains-token", contains_child),
]:
    case(
        f"variant-children-legacy-{label}-blocks",
        LEGACY,
        VARC_L,
        fn,
        no_variants(LEG_CHILDREN + [extra]),
        err("credential_variant_child"),
        True,
    )
case(
    "variant-children-legacy-foreign-owner-ignored",
    LEGACY,
    VARC_L,
    fn,
    no_variants(LEG_CHILDREN + [foreign_hive]),
    ok(None),
)
case(
    "variant-children-2.17-not-requested",
    V17,
    refs2(V17, "variant_requests"),
    fn,
    no_variants(LEG_CHILDREN + [hive_child], A17),
    ok(None),
)
bad_backup_name = child(gname("x"), "x")
bad_backup_name["spec"]["backupName"] = 7
for label, inp, code in [
    ("malformed-backup-name", no_variants(LEG_CHILDREN + [bad_backup_name]), "malformed_velero_restore"),
    ("malformed-list", no_variants({"items": []}), "malformed_restore_list"),
    ("empty-owner", no_variants(LEG_CHILDREN, owner_uid=""), "malformed_child_expectation"),
    ("unknown-contract", no_variants(LEG_CHILDREN, "active"), "unknown_controller_contract"),
]:
    case(f"variant-children-{label}-rejected", ALL, [], fn, inp, err(code), True)

# passive_patch_completion: the D §1.2 rule 3 backstop and the rule 4 shared unsuffixed child.
fn = "passive_patch_completion"
VARP_L = PP_L + refs2(LEGACY, "variant_substring", "shortcut")
shared_cred = child(gname(ACT_CRED_B), ACT_CRED_B)
active_cred = child(gname(ACT_CRED_B, True), ACT_CRED_B)
SHARED_POST = dict(LEG_POST, veleroCredentialsRestoreName=gname(ACT_CRED_B, True))
SHARED_CHILDREN = [old_cred, old_res, old_gen, p_mc, active_cred, p_gen]
case(
    "patch-legacy-shared-credentials-child-journaled",
    LEGACY,
    VARP_L,
    fn,
    patch(LEG, SHARED_POST, SHARED_CHILDREN + [shared_cred]),
    ok(
        lists(
            managed_clusters=[p_mc],
            activation_credentials=[active_cred, shared_cred],
            activation_resources_generic=[p_gen],
        )
    ),
)
case(
    "patch-legacy-shared-credentials-child-absent-not-required",
    LEGACY,
    VARP_L,
    fn,
    patch(LEG, SHARED_POST, SHARED_CHILDREN),
    ok(lists(managed_clusters=[p_mc], activation_credentials=[active_cred], activation_resources_generic=[p_gen])),
)
foreign_shared = child(gname(ACT_CRED_B), ACT_CRED_B, refs=[owner_ref(uid="uid-previous")])
wrong_shared = child(gname(ACT_CRED_B), CRED_B)
running_shared = child(gname(ACT_CRED_B), ACT_CRED_B, "InProgress")
for label, extra, code in [
    ("foreign-owner", foreign_shared, "velero_restore_owner_mismatch"),
    ("wrong-backup", wrong_shared, "velero_restore_backup_mismatch"),
    ("not-completed", running_shared, "velero_restore_not_completed"),
]:
    case(
        f"patch-legacy-shared-credentials-child-{label}-blocks",
        LEGACY,
        VARP_L,
        fn,
        patch(LEG, SHARED_POST, SHARED_CHILDREN + [extra]),
        err(code),
        True,
    )
for label, extra in [("historical-hive", hive_child), ("later-cluster", cluster_child_later)]:
    case(
        f"patch-legacy-{label}-child-blocks-completion",
        LEGACY,
        VARP_L,
        fn,
        patch(LEG, LEG_POST, LEG_CHILDREN + [extra]),
        err("credential_variant_child"),
        True,
    )
case(
    "patch-2.17-hive-named-child-outside-cohort-ignored",
    V17,
    PP_17,
    fn,
    patch(A17, P17_POST, P17_CHILDREN + [child("stray-hive", HIVE_EXACT["metadata"]["name"], refs=[])]),
    ok(lists(managed_clusters=[p_mc], activation_credentials=[p_cred_act], activation_resources_generic=[p_gen_act])),
)

# --- PR C Task 7: the full_restore same-generation rule (July design §1) ---------------------------
fn = "require_same_backup_generation"
GEN_ALL = refs(ALL, "timestamp")
case("generation-same", ALL, GEN_ALL, fn, {"backup_names": [MC_B, CRED_B, RES_B]}, ok(1704110400000000000), True)
case(
    "generation-same-fraction",
    ALL,
    GEN_ALL,
    fn,
    {"backup_names": [MC_B + ".5", CRED_B + ".50"]},
    ok(1704110400500000000),
    True,
)
case(
    "generation-mixed-blocks",
    ALL,
    GEN_ALL,
    fn,
    {"backup_names": [MC_B, "acm-credentials-schedule-20240101120001", RES_B]},
    err("mixed_backup_generation"),
    True,
)
for label, names, code in [
    ("no-hyphen", [MC_B, "manual"], "backup_generation_unparseable"),
    ("bad-suffix", [MC_B, "acm-credentials-schedule-2024"], "backup_generation_unparseable"),
    ("zero-time", ["acm-managed-clusters-schedule-00010101000000"], "backup_generation_unparseable"),
    ("empty-list", [], "malformed_backup_names"),
    ("empty-name", [MC_B, ""], "malformed_backup_names"),
    ("not-a-list", MC_B, "malformed_backup_names"),
]:
    case(f"generation-{label}-rejected", ALL, [], fn, {"backup_names": names}, err(code), True)


# --- Post-activation completion evidence (plan Task 9) ------------------------------------------
# J §2 waiver scope, §3 strict inventory, §4 completion strictly last; A §7 additive expectations.
PA_DONE = journal("full_restore", LEG, "completed")
PA_POST = journal("full_restore", LEG, "post")
PA_NAMED = mut(PA_DONE, post_activation__names_verified_at=T_POST_NAMES)
PA_PRE = journal("full_restore", LEG)
PA_REQ = {
    "scope": "post_activation",
    "actor": "operator@example.com",
    "reason": "the list is stale",
    "request_id": None,
}
PA_WAIVER = dict(PA_REQ, flag=WAIVED_FLAG, journaled_at=T_POST_NAMES, outcome="waived")
PA_BOTH = waiver("both")
PA_ACTIVATION = mut(PA_DONE, restore__names_verified_at=T_NAMES, waiver=waiver("activation"))

fn = "require_completed_restore"
PJ = drefs(ALL, "J:543-552", "A:777-800")
case("post-activation-journal-completed", ALL, PJ, fn, {"journal": PA_DONE}, ok(PA_DONE))
case("post-activation-journal-post-completed", ALL, PJ, fn, {"journal": PA_POST}, ok(PA_POST))
case("post-activation-journal-absent-blocks", ALL, PJ, fn, {"journal": None}, err("journal_required"))
case("post-activation-journal-pre-completion-blocks", ALL, PJ, fn, {"journal": PA_PRE}, err("restore_not_completed"))
case(
    "post-activation-journal-invalid-blocks",
    ALL,
    PJ,
    fn,
    {"journal": mut(PA_DONE, waiver=False)},
    err("malformed_journal"),
)

fn = "require_post_activation_completed"
case("post-activation-marker-with-evidence", ALL, PJ, fn, {"journal": PA_POST}, ok(PA_POST))
case(
    "post-activation-marker-without-completion-blocks",
    ALL,
    PJ,
    fn,
    {"journal": PA_NAMED},
    err("post_activation_not_completed"),
)
case("post-activation-marker-pre-completion-blocks", ALL, PJ, fn, {"journal": PA_PRE}, err("restore_not_completed"))
case("post-activation-marker-no-journal-blocks", ALL, PJ, fn, {"journal": None}, err("journal_required"))

fn = "post_activation_waiver"
PW = drefs(ALL, "J:446-470", "J:543-552")


def pwcase(case_id, doc, requested, expect, names=NAMES):
    inp = {
        "journal": doc,
        "requested": requested,
        "expected_names": names,
        "flag": WAIVED_FLAG,
        "journaled_at": T_POST_NAMES,
    }
    case(case_id, ALL, PW, fn, inp, expect if isinstance(expect, dict) else err(expect))


NO_WAIVER = ok({"waiver": None, "record": False})
pwcase("post-activation-waiver-none", PA_DONE, None, NO_WAIVER)
pwcase("post-activation-waiver-request-journaled", PA_DONE, PA_REQ, ok({"waiver": PA_WAIVER, "record": True}))
pwcase(
    "post-activation-waiver-request-id-journaled",
    PA_DONE,
    dict(PA_REQ, request_id="CHG-7"),
    ok({"waiver": dict(PA_WAIVER, request_id="CHG-7"), "record": True}),
)
# Activation journals activation and both scopes; post-activation journals only its own scope.
pwcase("post-activation-waiver-both-request-not-journaled", PA_DONE, dict(PA_REQ, scope="both"), NO_WAIVER)
pwcase("post-activation-waiver-activation-request-ignored", PA_DONE, dict(PA_REQ, scope="activation"), NO_WAIVER)
pwcase("post-activation-waiver-after-name-check-not-journaled", PA_NAMED, PA_REQ, NO_WAIVER)
pwcase(
    "post-activation-waiver-journaled-both-reused",
    mut(PA_DONE, waiver=PA_BOTH),
    None,
    ok({"waiver": PA_BOTH, "record": False}),
)
pwcase(
    "post-activation-waiver-journaled-both-same-request",
    mut(PA_DONE, waiver=PA_BOTH),
    {key: PA_BOTH[key] for key in ("scope", "actor", "reason", "request_id")},
    ok({"waiver": PA_BOTH, "record": False}),
)
pwcase(
    "post-activation-waiver-journaled-post-reused",
    mut(PA_DONE, waiver=PA_WAIVER),
    PA_REQ,
    ok({"waiver": PA_WAIVER, "record": False}),
)
pwcase("post-activation-waiver-journaled-activation-does-not-cover", PA_ACTIVATION, None, NO_WAIVER)
pwcase(
    "post-activation-waiver-different-actor-blocks",
    mut(PA_DONE, waiver=PA_BOTH),
    {"scope": "both", "actor": "other@example.com", "reason": PA_BOTH["reason"], "request_id": None},
    "waiver_request_mismatch",
)
pwcase("post-activation-waiver-different-scope-blocks", PA_ACTIVATION, PA_REQ, "waiver_request_mismatch")
pwcase("post-activation-waiver-no-names-blocks", PA_DONE, PA_REQ, "waiver_expected_names_empty", names=[])
pwcase(
    "post-activation-waiver-both-no-names-blocks",
    PA_DONE,
    dict(PA_REQ, scope="both"),
    "waiver_expected_names_empty",
    names=[],
)
pwcase(
    "post-activation-waiver-activation-request-no-post-names",
    PA_DONE,
    dict(PA_REQ, scope="activation"),
    NO_WAIVER,
    names=[],
)
pwcase(
    "post-activation-waiver-journaled-no-names-blocks",
    mut(PA_DONE, waiver=PA_BOTH),
    None,
    "waiver_expected_names_empty",
    names=[],
)
pwcase("post-activation-waiver-malformed-request-blocks", PA_DONE, dict(PA_REQ, actor=""), "malformed_waiver")
pwcase("post-activation-waiver-unknown-scope-blocks", PA_DONE, dict(PA_REQ, scope="all"), "malformed_waiver")
pwcase("post-activation-waiver-no-journal-blocks", None, PA_REQ, "journal_required")
pwcase("post-activation-waiver-pre-completion-blocks", PA_PRE, None, "restore_not_completed")

fn = "managed_cluster_readiness"
PR = drefs(ALL, "J:446-470", "J:473-490", "A:693-748")


def mcl(name, available="True", joined="True", **extra):
    conditions = []
    if available is not None:
        conditions.append({"type": "ManagedClusterConditionAvailable", "status": available})
    if joined is not None:
        conditions.append({"type": "ManagedClusterJoined", "status": joined})
    out = {"metadata": {"name": name}, "status": {"conditions": conditions}}
    out.update(extra)
    return out


LOCAL = mcl("local-cluster")


def ready(names, missing=(), pending=(), code=None, waived=False):
    return {
        "ready": code is None,
        "code": code,
        "names": sorted(names),
        "missing": list(missing),
        "pending": list(pending),
        "count": len(names),
        "names_waived": waived,
    }


def prcase(case_id, items, expect, names=NAMES, minimum=2, waived=False):
    inp = {"items": items, "expected_names": names, "min_managed_clusters": minimum, "names_waived": waived}
    case(case_id, ALL, PR, fn, inp, ok(expect) if expect.get("names") is not None else expect)


AB = [LOCAL, mcl("cluster-b"), mcl("cluster-a")]
prcase("readiness-all-ready", AB, ready(NAMES))
prcase("readiness-extra-cluster-ready", AB + [mcl("cluster-c")], ready(NAMES + ["cluster-c"]))
prcase("readiness-empty-inventory", [], ready([], NAMES, code="inventory_empty"))
# An explicit zero floor with no expected name permits an empty destination, local-cluster
# included (a hub with self-management disabled has none); any expectation keeps the refusal.
prcase("readiness-empty-inventory-no-expectation", [], ready([]), names=[], minimum=0)
prcase("readiness-empty-inventory-floor-one", [], ready([], code="inventory_empty"), names=[], minimum=1)
prcase(
    "readiness-empty-inventory-zero-floor-names-waived",
    [],
    ready([], NAMES, code="inventory_empty", waived=True),
    minimum=0,
    waived=True,
)
prcase("readiness-only-local-zero-floor", [LOCAL], ready([]), names=[], minimum=0)
prcase("readiness-only-local-floor-one", [LOCAL], ready([], code="count_below_minimum"), names=[], minimum=1)
prcase(
    "readiness-missing-name",
    [LOCAL, mcl("cluster-a")],
    ready(["cluster-a"], ["cluster-b"], code="expected_names_missing"),
)
prcase(
    "readiness-missing-name-zero-floor",
    [LOCAL, mcl("cluster-a")],
    ready(["cluster-a"], ["cluster-b"], code="expected_names_missing"),
    minimum=0,
)
prcase(
    "readiness-missing-name-waived",
    [LOCAL, mcl("cluster-a"), mcl("cluster-c")],
    ready(["cluster-a", "cluster-c"], ["cluster-b"], waived=True),
    waived=True,
)
prcase(
    "readiness-waiver-never-lifts-the-floor",
    [LOCAL, mcl("cluster-a")],
    ready(["cluster-a"], ["cluster-b"], code="count_below_minimum", waived=True),
    waived=True,
)
prcase(
    "readiness-waiver-never-lifts-readiness",
    [LOCAL, mcl("cluster-a", available="False"), mcl("cluster-c")],
    ready(["cluster-a", "cluster-c"], ["cluster-b"], ["cluster-a"], code="clusters_not_ready", waived=True),
    waived=True,
)
prcase(
    "readiness-floor-above-names",
    AB,
    ready(NAMES, code="count_below_minimum"),
    minimum=3,
)
prcase(
    "readiness-not-available",
    [LOCAL, mcl("cluster-a", available="False"), mcl("cluster-b")],
    ready(NAMES, pending=["cluster-a"], code="clusters_not_ready"),
)
prcase(
    "readiness-not-joined",
    [LOCAL, mcl("cluster-a"), mcl("cluster-b", joined=None)],
    ready(NAMES, pending=["cluster-b"], code="clusters_not_ready"),
)
prcase(
    "readiness-no-status",
    [LOCAL, mcl("cluster-a"), {"metadata": {"name": "cluster-b"}}],
    ready(NAMES, pending=["cluster-b"], code="clusters_not_ready"),
)
prcase(
    "readiness-local-cluster-not-required-ready",
    [mcl("local-cluster", available="False"), mcl("cluster-a"), mcl("cluster-b")],
    ready(NAMES),
)
prcase(
    "readiness-missing-name-precedes-pending",
    [LOCAL, mcl("cluster-a", available="Unknown")],
    ready(["cluster-a"], ["cluster-b"], ["cluster-a"], code="expected_names_missing"),
)
prcase("readiness-items-not-a-list-blocks", {"items": []}, err("malformed_inventory"))
prcase("readiness-nameless-cluster-blocks", [LOCAL, {"metadata": {}}], err("malformed_inventory"))
prcase("readiness-non-object-cluster-blocks", [LOCAL, "cluster-a"], err("malformed_inventory"))
prcase("readiness-status-not-object-blocks", [LOCAL, mcl("cluster-a", status=[])], err("malformed_inventory"))
prcase(
    "readiness-conditions-not-list-blocks",
    [LOCAL, mcl("cluster-a", status={"conditions": {}})],
    err("malformed_inventory"),
)
prcase(
    "readiness-condition-not-object-blocks",
    [LOCAL, mcl("cluster-a", status={"conditions": ["Available"]})],
    err("malformed_inventory"),
)
prcase("readiness-expected-names-malformed-blocks", AB, err("malformed_expected_names"), names=["cluster-a", ""])
prcase("readiness-negative-floor-blocks", AB, err("malformed_expectation"), minimum=-1)
prcase("readiness-boolean-floor-blocks", AB, err("malformed_expectation"), minimum=True)
prcase("readiness-waiver-flag-malformed-blocks", AB, err("malformed_expectation"), waived="yes")

# #340 E1: the expected set is derived only from the members of a positively complete strict
# primary LIST (the callers refuse every other read outcome as inventory_unreadable); a
# malformed or repeated member refuses the whole derivation instead of lowering it.
fn = "expected_managed_cluster_names"
PE = drefs(ALL, "E:40-92")


def pecase(case_id, items, expect):
    case(case_id, ALL, PE, fn, {"items": items}, expect)


pecase("expected-names-empty-inventory-is-zero", [], ok([]))
pecase("expected-names-local-cluster-only-is-zero", [LOCAL], ok([]))
pecase("expected-names-sorted-non-local", [mcl("cluster-b"), LOCAL, mcl("cluster-a")], ok(NAMES))
pecase("expected-names-readiness-ignored", [mcl("cluster-a", available="False", joined=None)], ok(["cluster-a"]))
pecase("expected-names-items-not-a-list-blocks", {"items": []}, err("malformed_inventory"))
pecase("expected-names-items-absent-blocks", None, err("malformed_inventory"))
pecase("expected-names-nameless-member-blocks", [mcl("cluster-a"), {"metadata": {}}], err("malformed_inventory"))
pecase("expected-names-empty-name-blocks", [mcl("cluster-a"), {"metadata": {"name": ""}}], err("malformed_inventory"))
pecase(
    "expected-names-non-string-name-blocks", [mcl("cluster-a"), {"metadata": {"name": 7}}], err("malformed_inventory")
)
pecase("expected-names-metadata-not-object-blocks", [mcl("cluster-a"), {"metadata": "x"}], err("malformed_inventory"))
pecase("expected-names-non-object-member-blocks", [mcl("cluster-a"), "cluster-b"], err("malformed_inventory"))
pecase("expected-names-duplicate-blocks", [mcl("cluster-a"), mcl("cluster-a")], err("duplicate_managed_cluster"))
pecase("expected-names-duplicate-local-blocks", [LOCAL, LOCAL], err("duplicate_managed_cluster"))

fn = "post_activation_names_evidence"
PN = drefs(ALL, "J:446-470", "J:543-552")
READY = ready(NAMES)
READY_WAIVED = ready(NAMES + ["cluster-c"], waived=True)


def pncase(case_id, doc, readiness, waiver_record, expect):
    inp = {"journal": doc, "readiness": readiness, "waiver": waiver_record, "now": T_POST_NAMES}
    case(case_id, ALL, PN, fn, inp, expect if isinstance(expect, dict) else err(expect))


pncase("names-evidence-recorded", PA_DONE, READY, None, ok({"candidate": PA_NAMED, "write": True}))
pncase("names-evidence-kept-on-resume", PA_POST, READY, None, ok({"candidate": PA_POST, "write": False}))
case(
    "names-evidence-kept-at-a-later-time",
    ALL,
    PN,
    fn,
    {"journal": PA_NAMED, "readiness": READY, "waiver": None, "now": T_REVALIDATED},
    ok({"candidate": PA_NAMED, "write": False}),
)
pncase(
    "names-evidence-waiver-journaled",
    PA_DONE,
    READY_WAIVED,
    PA_WAIVER,
    ok({"candidate": mut(PA_DONE, waiver=PA_WAIVER), "write": True}),
)
pncase(
    "names-evidence-journaled-waiver-kept",
    mut(PA_DONE, waiver=PA_BOTH),
    READY_WAIVED,
    PA_BOTH,
    ok({"candidate": mut(PA_DONE, waiver=PA_BOTH), "write": False}),
)
pncase(
    "names-evidence-not-ready-blocks",
    PA_DONE,
    ready(["cluster-a"], ["cluster-b"], code="expected_names_missing"),
    None,
    "managed_clusters_not_ready",
)
pncase("names-evidence-waived-decision-without-waiver-blocks", PA_DONE, READY_WAIVED, None, "readiness_waiver_mismatch")
pncase("names-evidence-waiver-with-enforced-decision-blocks", PA_DONE, READY, PA_WAIVER, "readiness_waiver_mismatch")
pncase("names-evidence-activation-waiver-blocks", PA_DONE, READY_WAIVED, waiver("activation"), "waiver_scope_mismatch")
pncase(
    "names-evidence-different-waiver-blocks",
    mut(PA_DONE, waiver=PA_BOTH),
    READY_WAIVED,
    PA_WAIVER,
    "frozen_field_changed",
)
pncase("names-evidence-malformed-waiver-blocks", PA_DONE, READY_WAIVED, dict(PA_WAIVER, actor=""), "malformed_waiver")
pncase("names-evidence-malformed-readiness-blocks", PA_DONE, {"ready": True}, None, "malformed_readiness")
pncase("names-evidence-pre-completion-blocks", PA_PRE, READY, None, "restore_not_completed")
pncase("names-evidence-no-journal-blocks", None, READY, None, "journal_required")

fn = "post_activation_completion"
PC = drefs(ALL, "J:543-552")
PA_NAMED_DONE = mut(PA_NAMED, post_activation__completed_at=T_POST_DONE)
PA_WAIVED = mut(PA_DONE, waiver=PA_WAIVER)


def pccase(case_id, doc, expect):
    case(
        case_id, ALL, PC, fn, {"journal": doc, "now": T_POST_DONE}, expect if isinstance(expect, dict) else err(expect)
    )


pccase("completion-after-name-check", PA_NAMED, ok({"candidate": PA_NAMED_DONE, "write": True}))
pccase("completion-kept-on-resume", PA_POST, ok({"candidate": PA_POST, "write": False}))
case(
    "completion-kept-at-a-later-time",
    ALL,
    PC,
    fn,
    {"journal": PA_POST, "now": T_REVALIDATED},
    ok({"candidate": PA_POST, "write": False}),
)
pccase(
    "completion-under-post-activation-waiver",
    PA_WAIVED,
    ok({"candidate": mut(PA_WAIVED, post_activation__completed_at=T_POST_DONE), "write": True}),
)
pccase(
    "completion-under-both-waiver",
    mut(PA_DONE, waiver=PA_BOTH),
    ok({"candidate": mut(PA_DONE, waiver=PA_BOTH, post_activation__completed_at=T_POST_DONE), "write": True}),
)
pccase("completion-without-name-check-blocks", PA_DONE, "post_activation_names_unverified")
pccase("completion-under-activation-waiver-blocks", PA_ACTIVATION, "post_activation_names_unverified")
pccase("completion-pre-completion-blocks", PA_PRE, "restore_not_completed")
pccase("completion-no-journal-blocks", None, "journal_required")


# --- Restore-cleanup transaction (plan Task 10) -----------------------------------------------
# J §1 cleanup invariants, §4a barrier, state machine, final pre-delete boundary, resume and
# repair; A §6 projection; C §3.1 passive `latest` projection. Inputs are journals plus the
# one strict live read (None for a proven 404) each step consumes.
CL_POST = journal("full_restore", LEG, "post")
CL_REVAL = journal("full_restore", LEG, "revalidated")
CL_INTENT = journal("full_restore", LEG, "revalidated", "intent_persisted")
CL_ACCEPTED = journal("full_restore", LEG, "revalidated", "delete_accepted")
CL_DONE = journal("full_restore", LEG, "revalidated", "completed")
CL_RECOVERY = journal("full_restore", LEG, "revalidated", "recovery_required")
CL_RECOVERY_ACCEPTED = journal("full_restore", LEG, "revalidated", "recovery_required", accepted=True)
CL_REPAIRED = journal("full_restore", LEG, "revalidated", "repaired")
CL_PA_DONE = journal("full_restore", LEG, "completed")
CL_REQUEST = {key: value for key, value in REPAIR.items() if key != "acknowledged_at"}
CL_REPLACEMENT = "uid-replacement"
CL_SPOTS = {
    "barrier": "J:621-653",
    "machine": "J:655-683",
    "boundary": "J:685-731",
    "resume": "J:733-765",
    "repair": "J:766-791",
    "states": "J:198-229",
}


def cl_tag(kind, contract):
    return f"{kind.replace('_', '-')}-{'legacy' if contract == LEG else '2.17'}"


def cl_refs(*spots):
    return drefs(ALL, *(CL_SPOTS[spot] for spot in spots))


def live_restore(kind, contract, uid=RUID, rv="2002", generation=4, spec=None, metadata=None):
    """A strict live ACM Restore holding exactly the journaled owned projection."""
    restore = journal(kind, contract, "post")["restore"]
    if kind == "passive_patch":
        owned = {MC_F: "latest", CREDS_F: "latest", RES_F: "latest", "syncRestoreWithNewBackups": True}
    elif kind == "passive_restore":
        owned = {MC_F: "latest", CREDS_F: "skip", RES_F: "skip"}
    else:
        owned = dict(restore["backup_fields"])
    owned["cleanupBeforeRestore"] = "CleanupRestored"
    owned.update(spec or {})
    meta = {"name": R, "namespace": NS, "uid": uid, "resourceVersion": rv, "generation": generation}
    meta.update(metadata or {})
    return {"apiVersion": ACM_API, "kind": "Restore", "metadata": meta, "spec": owned}


LIVE_FULL = live_restore("full_restore", LEG)
LIVE_REPLACEMENT = live_restore("full_restore", LEG, uid=CL_REPLACEMENT, rv="3003")
# Responses a strict read may never classify: truncated to the identity pair, another
# locator, or not a Restore of the ACM API.
TRUNCATED = {"metadata": {"uid": RUID, "resourceVersion": "123"}}
TRUNCATED_REPLACEMENT = {"metadata": {"uid": CL_REPLACEMENT, "resourceVersion": "123"}}
WRONG_NAME = mut(LIVE_FULL, metadata__name="other-restore")
WRONG_API = mut(LIVE_FULL, apiVersion="velero.io/v1")
NO_KIND = mut(LIVE_FULL, kind=DELETE)
MALFORMED_READS = [
    ("truncated", TRUNCATED, "malformed_restore_read"),
    ("truncated-replacement", TRUNCATED_REPLACEMENT, "malformed_restore_read"),
    ("wrong-locator", WRONG_NAME, "restore_locator_mismatch"),
    ("wrong-api", WRONG_API, "malformed_restore_read"),
    ("no-kind", NO_KIND, "malformed_restore_read"),
    (
        "replacement-at-another-locator",
        mut(LIVE_REPLACEMENT, metadata__namespace="default"),
        "restore_locator_mismatch",
    ),
]


def recovered(doc, reason, now, observed=None):
    out = mut(doc, cleanup__state="recovery_required")
    out["cleanup"]["recovery"] = {
        "required_at": now,
        "reason_code": reason,
        "observed_uid": observed[0] if observed else None,
        "observed_resource_version": observed[1] if observed else None,
    }
    return out


fn = "cleanup_schedule"
case(
    "cleanup-schedule-shared-bounds",
    ALL,
    cl_refs("boundary"),
    fn,
    {},
    ok({"attempts": 4, "poll_delays": [0] + [5] * 60, "poll_timeout": 300, "request_timeout": 30}),
)

fn = "cleanup_step"


def stok(case_id, doc, step, repair_requested=False, spots=("resume",)):
    inp = {"journal": doc, "repair_requested": repair_requested}
    case(case_id, ALL, cl_refs(*spots), fn, inp, ok({"step": step}))


def sterr(case_id, doc, code, repair_requested=False, spots=("resume",)):
    inp = {"journal": doc, "repair_requested": repair_requested}
    case(case_id, ALL, cl_refs(*spots), fn, inp, err(code))


stok("cleanup-step-not-started-revalidates", CL_POST, "revalidate", spots=("barrier", "resume"))
stok("cleanup-step-revalidated-timestamp-is-not-fresh-success", CL_REVAL, "revalidate", spots=("barrier", "resume"))
stok("cleanup-step-intent-deletes", CL_INTENT, "delete")
stok("cleanup-step-delete-accepted-retries-the-delete", CL_ACCEPTED, "delete")
stok("cleanup-step-completed-is-terminal", CL_DONE, "terminal")
stok("cleanup-step-repaired-is-terminal", CL_REPAIRED, "terminal")
stok("cleanup-step-recovery-with-repair-request", CL_RECOVERY, "repair", True, ("repair",))
sterr("cleanup-step-recovery-blocks", CL_RECOVERY, "cleanup_recovery_required")
sterr("cleanup-step-recovery-after-accepted-delete-blocks", CL_RECOVERY_ACCEPTED, "cleanup_recovery_required")
sterr("cleanup-step-repair-request-on-completed-refused", CL_DONE, "repair_not_permitted", True, ("repair",))
sterr("cleanup-step-repair-request-on-repaired-refused", CL_REPAIRED, "repair_not_permitted", True, ("repair",))
sterr("cleanup-step-repair-request-on-not-started-refused", CL_POST, "repair_not_permitted", True, ("repair",))
sterr("cleanup-step-repair-request-on-intent-refused", CL_INTENT, "repair_not_permitted", True, ("repair",))
sterr("cleanup-step-no-journal-blocks", None, "journal_required")
sterr("cleanup-step-pre-completion-blocks", PA_PRE, "restore_not_completed")
sterr("cleanup-step-post-activation-incomplete-blocks", CL_PA_DONE, "post_activation_not_completed")
sterr("cleanup-step-invalid-journal-blocks", mut(CL_INTENT, cleanup__intent_at=None), "invalid_cleanup_state")
sterr("cleanup-step-repair-flag-malformed", CL_RECOVERY, "malformed_cleanup_input", "yes")

fn = "teardown_revalidated"
TR = cl_refs("barrier")
case(
    "teardown-revalidated-recorded-once",
    ALL,
    TR,
    fn,
    {"journal": CL_POST, "now": T_REVALIDATED},
    ok({"candidate": CL_REVAL, "write": True}),
)
case(
    "teardown-revalidated-kept-on-a-later-pass",
    ALL,
    TR,
    fn,
    {"journal": CL_REVAL, "now": T_INTENT},
    ok({"candidate": CL_REVAL, "write": False}),
)
case(
    "teardown-revalidated-after-intent-refused",
    ALL,
    TR,
    fn,
    {"journal": CL_INTENT, "now": T_REVALIDATED},
    err("cleanup_state_mismatch"),
)
case(
    "teardown-revalidated-before-post-activation-blocks",
    ALL,
    TR,
    fn,
    {"journal": CL_PA_DONE, "now": T_REVALIDATED},
    err("post_activation_not_completed"),
)

fn = "cleanup_intent"
CI = cl_refs("machine", "states")
for kind, contract in KINDS:
    case(
        f"cleanup-intent-copies-the-restore-{cl_tag(kind, contract)}",
        JLANES[contract],
        drefs(JLANES[contract], CL_SPOTS["machine"], CL_SPOTS["states"]),
        fn,
        {"journal": journal(kind, contract, "revalidated"), "operation_id": JOP, "now": T_INTENT},
        ok({"candidate": journal(kind, contract, "revalidated", "intent_persisted")}),
    )
case(
    "cleanup-intent-without-teardown-revalidation-blocks",
    ALL,
    CI,
    fn,
    {"journal": CL_POST, "operation_id": JOP, "now": T_INTENT},
    err("teardown_not_revalidated"),
)
case(
    "cleanup-intent-never-minted-twice",
    ALL,
    CI,
    fn,
    {"journal": CL_INTENT, "operation_id": OTHER_UUID, "now": T_INTENT},
    err("cleanup_state_mismatch"),
)
case(
    "cleanup-intent-operation-id-not-a-uuid",
    ALL,
    CI,
    fn,
    {"journal": CL_REVAL, "operation_id": "op-1", "now": T_INTENT},
    err("malformed_cleanup"),
)
case(
    "cleanup-intent-malformed-time",
    ALL,
    CI,
    fn,
    {"journal": CL_REVAL, "operation_id": JOP, "now": "soon"},
    err("malformed_cleanup"),
)

fn = "pre_delete"
PD = cl_refs("boundary", "resume")


def pdcase(case_id, doc, live, expect, lanes=ALL):
    inp = {"journal": doc, "live": live, "now": T_RECOVERY}
    case(case_id, lanes, drefs(lanes, CL_SPOTS["boundary"], CL_SPOTS["resume"]), fn, inp, expect)


DELETE_DECISION = ok({"action": "delete", "uid": RUID, "resource_version": "2002"})
for kind, contract in KINDS:
    pdcase(
        f"pre-delete-binds-the-journaled-restore-{cl_tag(kind, contract)}",
        journal(kind, contract, "revalidated", "intent_persisted"),
        live_restore(kind, contract),
        DELETE_DECISION,
        JLANES[contract],
    )
pdcase("pre-delete-retries-from-delete-accepted", CL_ACCEPTED, LIVE_FULL, DELETE_DECISION)
pdcase(
    "pre-delete-status-only-change-binds-the-new-resource-version",
    CL_INTENT,
    live_restore("full_restore", LEG, rv="2009"),
    ok({"action": "delete", "uid": RUID, "resource_version": "2009"}),
)
pdcase(
    "pre-delete-absent-without-completion-recovers",
    CL_INTENT,
    None,
    ok({"action": "recover", "candidate": recovered(CL_INTENT, "absent_without_completion", T_RECOVERY)}),
)
pdcase(
    "pre-delete-absent-after-accepted-delete-recovers",
    CL_ACCEPTED,
    None,
    ok({"action": "recover", "candidate": recovered(CL_ACCEPTED, "absent_without_completion", T_RECOVERY)}),
)
pdcase(
    "pre-delete-replacement-recovers-and-is-kept",
    CL_INTENT,
    LIVE_REPLACEMENT,
    ok(
        {
            "action": "recover",
            "candidate": recovered(CL_INTENT, "replacement_uid", T_RECOVERY, (CL_REPLACEMENT, "3003")),
        }
    ),
)
pdcase(
    "pre-delete-replacement-after-accepted-delete-recovers",
    CL_ACCEPTED,
    LIVE_REPLACEMENT,
    ok(
        {
            "action": "recover",
            "candidate": recovered(CL_ACCEPTED, "replacement_uid", T_RECOVERY, (CL_REPLACEMENT, "3003")),
        }
    ),
)
pdcase(
    "pre-delete-replacement-without-resource-version-blocks",
    CL_INTENT,
    mut(LIVE_REPLACEMENT, metadata__resourceVersion=DELETE),
    err("malformed_restore_read"),
)
pdcase("pre-delete-missing-uid-blocks", CL_INTENT, mut(LIVE_FULL, metadata__uid=""), err("malformed_restore_read"))
pdcase(
    "pre-delete-metadata-not-an-object-blocks", CL_INTENT, mut(LIVE_FULL, metadata=[]), err("malformed_restore_read")
)
pdcase("pre-delete-spec-not-an-object-blocks", CL_INTENT, mut(LIVE_FULL, spec=None), err("malformed_restore_read"))
pdcase("pre-delete-live-not-an-object-blocks", CL_INTENT, ["restore"], err("malformed_restore_read"))
pdcase(
    "pre-delete-locator-mismatch-blocks",
    CL_INTENT,
    mut(LIVE_FULL, metadata__namespace="default"),
    err("restore_locator_mismatch"),
)
pdcase(
    "pre-delete-generation-drift-blocks",
    CL_INTENT,
    live_restore("full_restore", LEG, generation=5),
    err("restore_spec_drift"),
)
pdcase(
    "pre-delete-boolean-generation-blocks",
    CL_INTENT,
    mut(LIVE_FULL, metadata__generation=True),
    err("restore_spec_drift"),
)
pdcase(
    "pre-delete-backup-field-drift-blocks",
    CL_INTENT,
    live_restore("full_restore", LEG, spec={RES_F: RES_B + "-other"}),
    err("restore_spec_drift"),
)
pdcase(
    "pre-delete-latest-alias-on-a-concrete-field-blocks",
    CL_INTENT,
    live_restore("full_restore", LEG, spec={CREDS_F: "latest"}),
    err("restore_spec_drift"),
)
pdcase(
    "pre-delete-cleanup-policy-drift-blocks",
    CL_INTENT,
    live_restore("full_restore", LEG, spec={"cleanupBeforeRestore": "None"}),
    err("restore_spec_drift"),
)
pdcase(
    "pre-delete-passive-patch-uppercase-latest-blocks",
    journal("passive_patch", LEG, "revalidated", "intent_persisted"),
    live_restore("passive_patch", LEG, spec={MC_F: "Latest"}),
    err("restore_spec_drift"),
    LEGACY,
)
pdcase(
    "pre-delete-passive-restore-skip-field-touched-blocks",
    journal("passive_restore", LEG, "revalidated", "intent_persisted"),
    live_restore("passive_restore", LEG, spec={CREDS_F: "latest"}),
    err("restore_spec_drift"),
    LEGACY,
)
pdcase(
    "pre-delete-passive-restore-skip-field-dropped-blocks",
    journal("passive_restore", LEG, "revalidated", "intent_persisted"),
    mut(live_restore("passive_restore", LEG), spec__veleroResourcesBackupName=DELETE),
    err("restore_spec_drift"),
    LEGACY,
)
pdcase(
    "pre-delete-float-generation-blocks",
    CL_INTENT,
    mut(LIVE_FULL, metadata__generation=4.0),
    err("restore_spec_drift"),
)
for name, read, code in MALFORMED_READS:
    pdcase(f"pre-delete-{name}-response-blocks", CL_INTENT, read, err(code))
pdcase("pre-delete-before-intent-refused", CL_REVAL, LIVE_FULL, err("cleanup_state_mismatch"))
pdcase("pre-delete-after-completion-refused", CL_DONE, LIVE_FULL, err("cleanup_state_mismatch"))
pdcase("pre-delete-under-recovery-refused", CL_RECOVERY, None, err("cleanup_state_mismatch"))

fn = "delete_outcome"
ACCEPTED_RESULT = {"accepted": True, "reason": "ok", "uid": RUID, "resource_version": "2002"}


def docase(case_id, doc, result, expect, attempt=1, resource_version="2002", now=T_ACCEPTED):
    inp = {"journal": doc, "result": result, "resource_version": resource_version, "attempt": attempt, "now": now}
    case(case_id, ALL, cl_refs("machine", "boundary"), fn, inp, expect)


docase(
    "delete-accepted-records-the-audit-pair",
    CL_INTENT,
    ACCEPTED_RESULT,
    ok({"outcome": "accepted", "candidate": CL_ACCEPTED}),
)
docase(
    "delete-accepted-again-rewrites-only-the-audit-pair",
    CL_ACCEPTED,
    dict(ACCEPTED_RESULT, resource_version="2005"),
    ok(
        {
            "outcome": "accepted",
            "candidate": mut(
                CL_ACCEPTED, cleanup__final_get_resource_version="2005", cleanup__delete_accepted_at=T_ABSENT
            ),
        }
    ),
    resource_version="2005",
    now=T_ABSENT,
)
docase(
    "delete-conflict-retries-the-full-validation",
    CL_INTENT,
    {"accepted": False, "reason": "precondition_failed"},
    ok({"outcome": "retry"}),
)
docase(
    "delete-conflict-on-the-last-retry-retries",
    CL_INTENT,
    {"accepted": False, "reason": "precondition_failed"},
    ok({"outcome": "retry"}),
    attempt=3,
)
docase(
    "delete-conflict-retries-exhausted-blocks",
    CL_INTENT,
    {"accepted": False, "reason": "precondition_failed"},
    err("cleanup_conflict_retries_exhausted"),
    attempt=4,
)
docase(
    "delete-not-found-rereads-the-locator",
    CL_ACCEPTED,
    {"accepted": False, "reason": "not_found"},
    ok({"outcome": "retry"}),
)
docase(
    "delete-unverifiable-is-not-accepted",
    CL_INTENT,
    {"accepted": False, "reason": "unverifiable"},
    err("delete_not_accepted"),
)
docase(
    "delete-http-accepted-but-unverified-is-not-accepted",
    CL_INTENT,
    {"accepted": False, "http_accepted": True, "reason": "malformed_response"},
    err("delete_not_accepted"),
)
docase(
    "delete-accepted-flag-without-ok-reason-is-not-accepted",
    CL_INTENT,
    {"accepted": True, "reason": "predicted"},
    err("delete_not_accepted"),
)
docase("delete-result-not-an-object", CL_INTENT, "ok", err("delete_not_accepted"))
docase(
    "delete-accepted-for-another-uid-blocks",
    CL_INTENT,
    dict(ACCEPTED_RESULT, uid=CL_REPLACEMENT),
    err("malformed_delete_result"),
)
docase(
    "delete-accepted-for-another-resource-version-blocks",
    CL_INTENT,
    dict(ACCEPTED_RESULT, resource_version="2001"),
    err("malformed_delete_result"),
)
docase("delete-attempt-zero-malformed", CL_INTENT, ACCEPTED_RESULT, err("malformed_cleanup_input"), attempt=0)
docase("delete-attempt-boolean-malformed", CL_INTENT, ACCEPTED_RESULT, err("malformed_cleanup_input"), attempt=True)
docase("delete-after-completion-refused", CL_DONE, ACCEPTED_RESULT, err("cleanup_state_mismatch"))

fn = "absence_poll"


def apcase(case_id, doc, live, expect):
    case(case_id, ALL, cl_refs("boundary"), fn, {"journal": doc, "live": live, "now": T_RECOVERY}, expect)


apcase("absence-poll-same-uid-pending", CL_ACCEPTED, LIVE_FULL, ok({"state": "pending"}))
apcase("absence-poll-first-absence", CL_ACCEPTED, None, ok({"state": "absent"}))
apcase(
    "absence-poll-replacement-recovers",
    CL_ACCEPTED,
    LIVE_REPLACEMENT,
    ok(
        {
            "state": "recover",
            "candidate": recovered(CL_ACCEPTED, "replacement_during_poll", T_RECOVERY, (CL_REPLACEMENT, "3003")),
        }
    ),
)
apcase(
    "absence-poll-malformed-read-blocks", CL_ACCEPTED, mut(LIVE_FULL, metadata__uid=None), err("malformed_restore_read")
)
apcase("absence-poll-before-accepted-delete-refused", CL_INTENT, None, err("cleanup_state_mismatch"))
for name, read, code in MALFORMED_READS:
    apcase(f"absence-poll-{name}-response-blocks", CL_ACCEPTED, read, err(code))

fn = "final_absence"


def facase(case_id, doc, live, expect):
    case(case_id, ALL, cl_refs("boundary", "machine"), fn, {"journal": doc, "live": live, "now": T_ABSENT}, expect)


facase("final-absence-completes-the-cleanup", CL_ACCEPTED, None, ok({"state": "completed", "candidate": CL_DONE}))
facase(
    "final-absence-replacement-recovers",
    CL_ACCEPTED,
    LIVE_REPLACEMENT,
    ok(
        {
            "state": "recover",
            "candidate": recovered(CL_ACCEPTED, "replacement_during_poll", T_ABSENT, (CL_REPLACEMENT, "3003")),
        }
    ),
)
facase("final-absence-same-uid-not-confirmed", CL_ACCEPTED, LIVE_FULL, err("absence_not_confirmed"))
facase(
    "final-absence-malformed-read-blocks", CL_ACCEPTED, mut(LIVE_FULL, metadata__uid=7), err("malformed_restore_read")
)
facase("final-absence-before-accepted-delete-refused", CL_INTENT, None, err("cleanup_state_mismatch"))
facase("final-absence-after-completion-refused", CL_DONE, None, err("cleanup_state_mismatch"))
for name, read, code in MALFORMED_READS:
    facase(f"final-absence-{name}-response-blocks", CL_ACCEPTED, read, err(code))

fn = "repair_cleanup"


def rpcase(case_id, doc, request, live, expect):
    inp = {"journal": doc, "request": request, "live": live, "now": T_REPAIR}
    case(case_id, ALL, cl_refs("repair"), fn, inp, expect)


rpcase("repair-acknowledges-the-recovery", CL_RECOVERY, CL_REQUEST, None, ok({"candidate": CL_REPAIRED}))
rpcase(
    "repair-keeps-the-accepted-delete-evidence",
    CL_RECOVERY_ACCEPTED,
    CL_REQUEST,
    None,
    ok({"candidate": journal("full_restore", LEG, "revalidated", "repaired", accepted=True)}),
)
rpcase("repair-live-locator-refused", CL_RECOVERY, CL_REQUEST, LIVE_REPLACEMENT, err("repair_locator_occupied"))
rpcase("repair-live-journaled-restore-refused", CL_RECOVERY, CL_REQUEST, LIVE_FULL, err("repair_locator_occupied"))
rpcase(
    "repair-other-run-refused", CL_RECOVERY, dict(CL_REQUEST, run_id=OTHER_UUID), None, err("repair_identity_mismatch")
)
rpcase(
    "repair-other-operation-refused",
    CL_RECOVERY,
    dict(CL_REQUEST, operation_id=OTHER_UUID),
    None,
    err("repair_identity_mismatch"),
)
rpcase("repair-empty-actor-refused", CL_RECOVERY, dict(CL_REQUEST, actor=""), None, err("malformed_repair"))
rpcase(
    "repair-no-evidence-refused", CL_RECOVERY, dict(CL_REQUEST, inspected_evidence=[]), None, err("malformed_repair")
)
rpcase("repair-request-carrying-a-time-refused", CL_RECOVERY, REPAIR, None, err("malformed_repair"))
rpcase("repair-on-completed-refused", CL_DONE, CL_REQUEST, None, err("repair_not_permitted"))
rpcase("repair-on-intent-refused", CL_INTENT, CL_REQUEST, None, err("repair_not_permitted"))
rpcase("repair-malformed-live-read-refused", CL_RECOVERY, CL_REQUEST, ["restore"], err("malformed_restore_read"))
rpcase(
    "repair-truncated-live-read-refused", CL_RECOVERY, CL_REQUEST, TRUNCATED_REPLACEMENT, err("malformed_restore_read")
)

fn = "require_locator_absent"


def lacase(case_id, doc, live, expect):
    case(case_id, ALL, cl_refs("resume", "repair"), fn, {"journal": doc, "live": live}, expect)


lacase("locator-absent-after-completion", CL_DONE, None, ok({}))
lacase("locator-absent-after-repair", CL_REPAIRED, None, ok({}))
lacase("locator-replacement-after-completion-blocks", CL_DONE, LIVE_REPLACEMENT, err("locator_occupied"))
lacase("locator-replacement-after-repair-blocks", CL_REPAIRED, LIVE_REPLACEMENT, err("locator_occupied"))
lacase("locator-malformed-read-blocks", CL_DONE, ["restore"], err("malformed_restore_read"))
lacase("locator-truncated-read-blocks", CL_DONE, TRUNCATED_REPLACEMENT, err("malformed_restore_read"))
lacase("locator-gate-under-recovery-blocks", CL_RECOVERY, None, err("cleanup_not_terminal"))
lacase("locator-gate-before-completion-blocks", CL_ACCEPTED, None, err("cleanup_not_terminal"))
lacase("locator-gate-before-intent-blocks", CL_REVAL, None, err("cleanup_not_terminal"))
lacase("locator-gate-without-journal-blocks", None, None, err("journal_required"))

fn = "generic_cleanup_restores"
OTHER_RESTORES = [
    {"metadata": {"name": "restore-acm-passive-sync", "namespace": NS}, "spec": {"syncRestoreWithNewBackups": True}},
    {"metadata": {"name": "restore-acm-full", "namespace": NS}, "spec": {}},
]


def gccase(case_id, doc, restores, expect):
    case(case_id, ALL, cl_refs("boundary"), fn, {"journal": doc, "restores": restores}, expect)


gccase("generic-cleanup-after-completion-keeps-the-others", CL_DONE, OTHER_RESTORES, ok({"restores": OTHER_RESTORES}))
gccase("generic-cleanup-after-repair-keeps-the-others", CL_REPAIRED, [], ok({"restores": []}))
gccase(
    "generic-cleanup-never-routes-the-journaled-locator",
    CL_DONE,
    OTHER_RESTORES + [LIVE_REPLACEMENT],
    err("locator_occupied"),
)
gccase("generic-cleanup-before-terminal-blocks", CL_ACCEPTED, OTHER_RESTORES, err("cleanup_not_terminal"))
gccase("generic-cleanup-unnamed-restore-blocks", CL_DONE, [{"metadata": {}}], err("malformed_inventory"))
gccase("generic-cleanup-inventory-not-a-list", CL_DONE, {"items": []}, err("malformed_inventory"))

# --- Old-hub evidence gate (plan Task 11) -------------------------------------------------------
# J §4 gate (the complete §1a bundle, post-activation completion, teardown revalidation, terminal
# cleanup and a fresh locator read) and §2 waiver: the waiver satisfies only the two expected-name
# predicates. Every "waived-*" vector carries a waiver covering both predicates, so a refusal
# there proves the waiver bypasses nothing else.
fn = "require_old_hub_evidence"
OH_SPOTS = ("J:375-375", "J:543-601", "J:452-471")
OH_WAIVER = waiver("both")
OH_WAIVED = mut(CL_DONE, waiver=OH_WAIVER, restore__names_verified_at=None, post_activation__names_verified_at=None)


def ohcase(case_id, doc, live, expect):
    case(case_id, ALL, drefs(ALL, *OH_SPOTS), fn, {"journal": doc, "live": live}, expect)


for kind, contract in KINDS:
    ohcase(
        f"old-hub-gate-{cl_tag(kind, contract)}-completed-and-absent",
        journal(kind, contract, "revalidated", "completed"),
        None,
        ok({}),
    )
ohcase("old-hub-gate-repaired-and-absent", CL_REPAIRED, None, ok({}))
ohcase("old-hub-gate-waiver-covers-both-name-checks", OH_WAIVED, None, ok({}))
ohcase(
    "old-hub-gate-activation-waiver-covers-the-activation-name-check",
    mut(CL_DONE, waiver=waiver("activation"), restore__names_verified_at=None),
    None,
    ok({}),
)
ohcase(
    "old-hub-gate-post-activation-waiver-covers-the-post-activation-name-check",
    mut(CL_DONE, waiver=waiver("post_activation"), post_activation__names_verified_at=None),
    None,
    ok({}),
)
ohcase(
    "old-hub-gate-unverified-activation-names-block",
    mut(CL_DONE, restore__names_verified_at=None),
    None,
    err("activation_names_unverified"),
)
ohcase(
    "old-hub-gate-post-activation-waiver-leaves-activation-names-blocking",
    mut(CL_DONE, waiver=waiver("post_activation"), restore__names_verified_at=None),
    None,
    err("activation_names_unverified"),
)
ohcase(
    "old-hub-gate-activation-waiver-leaves-post-activation-names-blocking",
    mut(CL_DONE, waiver=waiver("activation"), post_activation__names_verified_at=None),
    None,
    err("post_activation_names_unverified"),
)
ohcase("old-hub-gate-without-journal-blocks", None, None, err("journal_required"))
ohcase("old-hub-gate-occupied-locator-blocks", CL_DONE, LIVE_REPLACEMENT, err("locator_occupied"))
ohcase("old-hub-gate-malformed-read-blocks", CL_DONE, ["restore"], err("malformed_restore_read"))
ohcase("old-hub-gate-truncated-read-blocks", CL_DONE, TRUNCATED_REPLACEMENT, err("malformed_restore_read"))
ohcase(
    "old-hub-gate-missing-evidence-reports-the-first-gap",
    mut(CL_REVAL, restore__names_verified_at=None),
    LIVE_FULL,
    err("cleanup_not_terminal"),
)
for case_id, doc, code in (
    ("identity-uid", mut(OH_WAIVED, restore__uid=None), "incomplete_bundle"),
    ("identity-generation", mut(OH_WAIVED, restore__generation=None), "incomplete_bundle"),
    ("identity-locator", mut(OH_WAIVED, cleanup__name="restore-acm-other"), "cleanup_copy_mismatch"),
    ("fingerprint", mut(OH_WAIVED, restore__spec_fingerprint="0" * 64), "fingerprint_mismatch"),
    ("provenance-verification", mut(OH_WAIVED, restore__backup_names_verified_at=None), "incomplete_bundle"),
    ("provenance-children", mut(OH_WAIVED, restore__velero_restores__managed_clusters=[]), "completion_child_count"),
    ("completion", mut(OH_WAIVED, restore__completed_at=None), "teardown_revalidation_premature"),
    (
        "post-activation-completion",
        mut(OH_WAIVED, post_activation__completed_at=None),
        "teardown_revalidation_premature",
    ),
    ("teardown-revalidation", mut(OH_WAIVED, restore__teardown_revalidated_at=None), "cleanup_prerequisite_missing"),
    ("cleanup-not-started", mut(CL_REVAL, waiver=OH_WAIVER), "cleanup_not_terminal"),
    ("cleanup-intent", mut(CL_INTENT, waiver=OH_WAIVER), "cleanup_not_terminal"),
    ("cleanup-delete-accepted", mut(CL_ACCEPTED, waiver=OH_WAIVER), "cleanup_not_terminal"),
    ("cleanup-recovery", mut(CL_RECOVERY, waiver=OH_WAIVER), "cleanup_not_terminal"),
    (
        "repair-identity",
        mut(CL_REPAIRED, waiver=OH_WAIVER, cleanup__repair__run_id=OTHER_UUID),
        "repair_identity_mismatch",
    ),
):
    ohcase(f"old-hub-gate-waived-{case_id}-blocks", doc, None, err(code))
ohcase("old-hub-gate-waived-occupied-locator-blocks", OH_WAIVED, LIVE_REPLACEMENT, err("locator_occupied"))


# --- Cleanup polling deadline (Task 10 review round 2) ------------------------------------------
# J §4a "poll within a fixed timeout": the deadline bounds every read and every classification.
fn = "poll_read_timeout"
for case_id, remaining, expect in (
    ("poll-read-timeout-full-budget-capped", 300, ok(30)),
    ("poll-read-timeout-floors-the-budget", 29.9, ok(29)),
    ("poll-read-timeout-one-second", 1.0, ok(1)),
    ("poll-read-timeout-floors-below-two", 1.7, ok(1)),
    ("poll-read-timeout-under-a-second-skips-the-read", 0.999, ok(None)),
    ("poll-read-timeout-fraction-skips-the-read", 0.2, ok(None)),
    ("poll-read-timeout-spent-budget", 0, ok(None)),
    ("poll-read-timeout-past-deadline", -5, ok(None)),
    ("poll-read-timeout-boolean-malformed", True, err("malformed_cleanup_input")),
    ("poll-read-timeout-text-malformed", "10", err("malformed_cleanup_input")),
):
    case(case_id, ALL, cl_refs("boundary"), fn, {"remaining": remaining}, expect)

fn = "require_within_deadline"
for case_id, remaining, expect in (
    ("within-deadline-with-budget", 0.1, ok({})),
    ("within-deadline-at-the-deadline", 0, ok({})),
    ("within-deadline-just-past-refused", -0.1, err("poll_deadline_passed")),
    ("within-deadline-boolean-malformed", False, err("malformed_cleanup_input")),
    ("within-deadline-text-malformed", "0", err("malformed_cleanup_input")),
):
    case(case_id, ALL, cl_refs("boundary"), fn, {"remaining": remaining}, expect)


def build():
    """Return the fixture text: a readable header, then one compact case per line."""
    for c in cases:
        if not c["source_refs"]:
            c["source_refs"] = drefs(c["lanes"], *DEFAULT_SPOTS[c["function"]])
    ids = [c["id"] for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate case id")
    header = {
        "fixture_format": 1,
        "lanes": {m: {"controller_sha": sha, "controller_contract": contract} for m, (sha, contract) in LANES.items()},
    }
    lines = [json.dumps(case, sort_keys=True, separators=(",", ":"), ensure_ascii=True) for case in cases]
    return json.dumps(header, indent=2)[:-2] + ',\n  "cases": [\n    ' + ",\n    ".join(lines) + "\n  ]\n}\n"


if __name__ == "__main__":
    sys.stdout.write(build())
