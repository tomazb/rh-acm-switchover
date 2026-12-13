"""Integration tests for bash scripts with mocked oc/jq commands.

These tests use temporary mock binaries in PATH to simulate various cluster states
and validate the scripts' logic end-to-end without requiring actual cluster access.

Test categories:
- Success paths: All validation checks pass
- Failure scenarios: Version mismatches, backups in progress, missing resources
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from lib.constants import OBSERVABILITY_NAMESPACE

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"


@pytest.fixture
def fake_bootstrap_client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    mock_bin = tmp_path / "bin"
    mock_bin.mkdir()
    applied = tmp_path / "applied.jsonl"
    validation = tmp_path / "validation.jsonl"
    client = mock_bin / "kubectl"
    client.write_text(
        f"""#!{sys.executable}
import json
import os
import sys
from pathlib import Path

import yaml

args = [arg for arg in sys.argv[1:] if not arg.startswith(("--kubeconfig=", "--context="))]
namespace = "{OBSERVABILITY_NAMESPACE}"
status = os.environ.get("FAKE_OBSERVABILITY_STATUS", "absent")
if args[:3] == ["get", "namespace", namespace]:
    if status == "forbidden":
        sys.exit("Forbidden: cannot read the Observability namespace")
    if status == "absent":
        sys.exit(0 if "--ignore-not-found=true" in args else "NotFound")
    print("namespace/" + namespace)
elif args[0] == "apply":
    with Path(args[args.index("-f") + 1]).open() as source:
        objects = [obj for obj in yaml.safe_load_all(source) if obj]
    with Path(os.environ["FAKE_APPLIED"]).open("a") as log:
        for obj in objects:
            if obj["kind"] == os.environ.get("FAKE_APPLY_ERROR"):
                sys.exit("admission rejected the RBAC resource")
            target = obj["metadata"].get("namespace", "")
            if target == namespace and status == "absent":
                sys.exit("NotFound: the Observability namespace is absent")
            print(json.dumps([obj["kind"], target, obj["metadata"]["name"]]), file=log)
elif args[:2] == ["config", "view"]:
    expression = args[-1]
    if "certificate-authority-data" in expression:
        print("Zml4dHVyZQ==")
    elif ".server" in expression:
        print("https://127.0.0.1")
    else:
        print("fixture-hub")
elif args[:2] == ["create", "token"]:
    print("fixture-token")
elif args[:1] == ["cluster-info"] or args[:2] == ["auth", "can-i"] or args[:2] == ["get", "serviceaccount"]:
    pass
else:
    sys.exit("Unexpected kubectl request: " + repr(args))
""",
        encoding="utf-8",
    )
    client.chmod(0o700)
    python = mock_bin / "python3"
    python.write_text(
        f"""#!{sys.executable}
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
if Path(args[0]).name != "check_rbac.py":
    os.execv(sys.executable, [sys.executable, *args])
with Path(os.environ["FAKE_VALIDATION"]).open("a") as log:
    print(json.dumps(args[1:]), file=log)
assert Path(os.environ["KUBECONFIG"]).is_file()
assert ("--skip-observability" in args) == (os.environ.get("FAKE_OBSERVABILITY_STATUS", "absent") == "absent")
""",
        encoding="utf-8",
    )
    python.chmod(0o700)
    monkeypatch.setenv("PATH", str(mock_bin) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("FAKE_APPLIED", str(applied))
    monkeypatch.setenv("FAKE_VALIDATION", str(validation))
    return applied, validation


@pytest.mark.parametrize(
    ("entrypoint", "role", "status"),
    [("bash", "both", "absent"), ("cli", "operator", "absent"), ("bash", "validator", "present")],
)
def test_rbac_bootstrap_applies_for_discovered_observability(
    tmp_path, monkeypatch, fake_bootstrap_client, entrypoint, role, status
):
    monkeypatch.setenv("FAKE_OBSERVABILITY_STATUS", status)
    config = tmp_path / "admin.yaml"
    config.touch()
    output_dir = tmp_path / "kubeconfigs"
    context_arg = "--context" if entrypoint == "bash" else "--primary-context"
    options = [
        "--admin-kubeconfig",
        str(config),
        context_arg,
        "fixture-hub",
        "--output-dir",
        str(output_dir),
        "--role",
        role,
    ]
    if entrypoint == "bash":
        code, output = run_script("setup-rbac.sh", *options)
    else:
        result = subprocess.run(
            [sys.executable, str(REPO_ROOT / "acm_switchover.py"), "--setup", *options],
            capture_output=True,
            text=True,
            timeout=30,
        )
        code, output = result.returncode, result.stdout + result.stderr

    assert code == 0, output
    applied, validation = fake_bootstrap_client
    selected = {"operator", "validator"} if role == "both" else {role}
    expected = []
    for path in (REPO_ROOT / "deploy/rbac").glob("*.yaml"):
        for obj in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            if not obj:
                continue
            metadata = obj["metadata"]
            namespace = metadata.get("namespace", "")
            if metadata["labels"]["app.kubernetes.io/role"] in selected | {"common"} and (
                namespace != OBSERVABILITY_NAMESPACE or status == "present"
            ):
                expected.append([obj["kind"], namespace, metadata["name"]])
    assert sorted(map(json.loads, applied.read_text(encoding="utf-8").splitlines())) == sorted(expected)
    assert len(list(output_dir.glob("*.yaml"))) == len(selected)
    expected_checks = [["--role", target] for target in sorted(selected)]
    if status == "absent":
        for check in expected_checks:
            check.append("--skip-observability")
        assert output.count(f"Skipping Observability Roles and RoleBindings because {OBSERVABILITY_NAMESPACE}") == 1
    assert sorted(map(json.loads, validation.read_text(encoding="utf-8").splitlines())) == expected_checks


def test_rbac_bootstrap_forbidden_namespace_read_fails_before_applying(tmp_path, monkeypatch, fake_bootstrap_client):
    monkeypatch.setenv("FAKE_OBSERVABILITY_STATUS", "forbidden")
    config = tmp_path / "admin.yaml"
    config.touch()
    code, output = run_script("setup-rbac.sh", "--admin-kubeconfig", str(config), "--context", "fixture-hub")

    assert code != 0, output
    assert "Forbidden: cannot read the Observability namespace" in output
    assert "Skipping Observability" not in output
    assert not any(path.exists() for path in fake_bootstrap_client)


@pytest.mark.parametrize("role", ["both", "operator"])
def test_rbac_bootstrap_preserves_apply_error(tmp_path, monkeypatch, fake_bootstrap_client, role):
    monkeypatch.setenv("FAKE_APPLY_ERROR", "Role")
    config = tmp_path / "admin.yaml"
    config.touch()
    code, output = run_script(
        "setup-rbac.sh", "--admin-kubeconfig", str(config), "--context", "fixture-hub", "--role", role
    )

    assert code != 0, output
    assert "admission rejected the RBAC resource" in output


def strip_ansi(text: str) -> str:
    """Remove ANSI color codes from text."""
    ansi_pattern = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")
    return ansi_pattern.sub("", text)


def run_script(script_name: str, *args: str, env=None):
    """Run a bash script with optional environment override."""
    script_path = SCRIPTS_DIR / script_name
    assert script_path.exists(), f"Script not found: {script_path}"
    cmd = ["bash", str(script_path), *args]

    use_env = os.environ.copy()
    if env:
        use_env.update(env)

    proc = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=use_env,
        timeout=30,
    )
    output = strip_ansi(proc.stdout)
    return proc.returncode, output


def run_setup_rbac_sanitize(context: str):
    """Execute the real sanitize_context() function from setup-rbac.sh."""
    content = (SCRIPTS_DIR / "setup-rbac.sh").read_text(encoding="utf-8")
    match = re.search(r"sanitize_context\(\)\s*\{.*?^\}", content, re.MULTILINE | re.DOTALL)
    assert match, "sanitize_context() definition not found in setup-rbac.sh"

    proc = subprocess.run(
        ["bash", "-lc", f"{match.group(0)}; sanitize_context {subprocess.list2cmdline([context])}"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return proc


class TestScriptArgumentSafety:
    """Regression tests for shell argument handling hardening."""

    def test_setup_rbac_uses_array_based_kubectl_args(self):
        content = (SCRIPTS_DIR / "setup-rbac.sh").read_text(encoding="utf-8")

        assert 'KUBECTL_ARGS=(--kubeconfig="$ADMIN_KUBECONFIG" --context="$CONTEXT")' in content
        assert 'kubectl "${KUBECTL_ARGS[@]}"' in content

    def test_setup_rbac_supports_opt_in_decommission_extension(self):
        content = (SCRIPTS_DIR / "setup-rbac.sh").read_text(encoding="utf-8")

        assert "--include-decommission" in content
        assert "extensions/decommission/clusterrole.yaml" in content
        assert "extensions/decommission/clusterrolebinding.yaml" in content

    def test_setup_rbac_supports_opt_in_import_secret_read_extension(self):
        content = (SCRIPTS_DIR / "setup-rbac.sh").read_text(encoding="utf-8")

        assert "--include-import-secret-read" in content
        # The post-deployment check validates the extension it applied (#628).
        assert "check_args+=(--include-import-secret-read)" in content

    def test_generate_sa_kubeconfig_uses_array_based_context_args(self):
        content = (SCRIPTS_DIR / "generate-sa-kubeconfig.sh").read_text(encoding="utf-8")

        assert "KUBECTL_CONTEXT_ARGS=()" in content
        assert 'KUBECTL_CONTEXT_ARGS+=(--context="$CONTEXT")' in content
        assert 'kubectl "${KUBECTL_CONTEXT_ARGS[@]}"' in content

    def test_generate_sa_kubeconfig_supports_explicit_kubeconfig_args(self):
        content = (SCRIPTS_DIR / "generate-sa-kubeconfig.sh").read_text(encoding="utf-8")

        assert "--kubeconfig" in content
        assert 'KUBECTL_ARGS+=(--kubeconfig="$KUBECONFIG_PATH")' in content
        assert 'kubectl "${KUBECTL_ARGS[@]}" config view' in content

    def test_setup_rbac_forwards_admin_kubeconfig_to_generator(self):
        content = (SCRIPTS_DIR / "setup-rbac.sh").read_text(encoding="utf-8")

        assert '--kubeconfig "$ADMIN_KUBECONFIG"' in content

    def test_setup_rbac_uses_hardened_kubeconfig_defaults_and_writes(self):
        content = (SCRIPTS_DIR / "setup-rbac.sh").read_text(encoding="utf-8")

        assert 'TOKEN_DURATION="${DEFAULT_TOKEN_DURATION}"' in content
        assert 'install -d -m 700 "$OUTPUT_DIR"' in content
        assert "umask 077" in content
        assert '> "$output_file"' in content
        assert 'chmod 600 "$output_file"' in content

    def test_generate_sa_kubeconfig_defaults_to_24h(self):
        constants = (SCRIPTS_DIR / "constants.sh").read_text(encoding="utf-8")
        content = (SCRIPTS_DIR / "generate-sa-kubeconfig.sh").read_text(encoding="utf-8")
        merged_content = (SCRIPTS_DIR / "generate-merged-kubeconfig.sh").read_text(encoding="utf-8")
        setup_content = (SCRIPTS_DIR / "setup-rbac.sh").read_text(encoding="utf-8")

        assert 'DEFAULT_TOKEN_DURATION="24h"' in constants
        assert 'DURATION="${DEFAULT_TOKEN_DURATION}"' in content
        assert 'TOKEN_DURATION="${DEFAULT_TOKEN_DURATION}"' in merged_content
        assert 'TOKEN_DURATION="${DEFAULT_TOKEN_DURATION}"' in setup_content
        assert "default: ${DEFAULT_TOKEN_DURATION}" in content

    def test_setup_rbac_preserves_generator_stderr_on_kubeconfig_failure(self):
        content = (SCRIPTS_DIR / "setup-rbac.sh").read_text(encoding="utf-8")

        assert '> "$output_file" 2>/dev/null' not in content
        assert 'local error_file="${output_file}.err"' in content
        assert 'cat "$error_file" >&2' in content


def write_shared_jq_mock(mock_bin: Path) -> None:
    """Create a mock jq that handles minimal cases and delegates to real jq."""
    jq_script = mock_bin / "jq"
    jq_script.write_text(
        r"""#!/bin/bash
# Mock jq that handles minimal cases and delegates to real jq when available

ALL_ARGS=("$@")

# Get the jq expression (first non-flag argument) without shifting args
EXPR=""
EXIT_STATUS=0
skip_next=0
for ((i=0; i<${#ALL_ARGS[@]}; i++)); do
    arg="${ALL_ARGS[$i]}"
    if [[ $skip_next -gt 0 ]]; then
        skip_next=$((skip_next-1))
        continue
    fi
    case "$arg" in
        -e|--exit-status)
            EXIT_STATUS=1
            ;;
        -r|--raw-output|-c|--compact-output) ;;
        --arg)
            skip_next=2
            ;;
        -*) ;;
        *)
            EXPR="$arg"
            break
            ;;
    esac
done

# Read stdin
INPUT=$(cat)

# Handle common expressions; otherwise delegate to real jq
case "$EXPR" in
    ".items[0]")
        if [[ -n "${REAL_JQ:-}" ]]; then
            printf "%s" "$INPUT" | "$REAL_JQ" "$EXPR" 2>/dev/null || echo "null"
        else
            printf "%s" "$INPUT" | python3 -c 'import json,sys; d=json.loads(sys.stdin.read() or "{}"); i=d.get("items", []); print(json.dumps(i[0]) if isinstance(i, list) and i else "null")' 2>/dev/null || echo "null"
        fi
        exit 0
        ;;
    ".items | length")
        # Prefer real jq if available; otherwise return 0 for stability
        if [[ -n "${REAL_JQ:-}" ]]; then
            printf "%s" "$INPUT" | "$REAL_JQ" -r "$EXPR" 2>/dev/null || echo "0"
        else
            printf "%s" "$INPUT" | python3 -c 'import json,sys; d=json.loads(sys.stdin.read() or "{}"); i=d.get("items", []); print(len(i) if isinstance(i, list) else 0)' 2>/dev/null || echo "0"
        fi
        ;;
    ".items[0].metadata.name")
        if [[ -n "${REAL_JQ:-}" ]]; then
            printf "%s" "$INPUT" | "$REAL_JQ" -r "$EXPR" 2>/dev/null || echo ""
        else
            printf "%s" "$INPUT" | python3 -c 'import json,sys; d=json.loads(sys.stdin.read() or "{}"); i=d.get("items", []); print(i[0].get("metadata", {}).get("name","") if isinstance(i, list) and i else "")' 2>/dev/null || echo ""
        fi
        ;;
    ".items[0].spec.useManagedServiceAccount // false")
        if [[ -n "${REAL_JQ:-}" ]]; then
            printf "%s" "$INPUT" | "$REAL_JQ" -r "$EXPR" 2>/dev/null || echo "false"
        else
            if echo "$INPUT" | grep -q '"useManagedServiceAccount"[[:space:]]*:[[:space:]]*true'; then
                echo "true"
            else
                echo "false"
            fi
        fi
        ;;
    *"syncRestoreWithNewBackups"*".metadata.name"*)
        if [[ -n "${REAL_JQ:-}" ]]; then
            printf "%s" "$INPUT" | "$REAL_JQ" -r "$EXPR" 2>/dev/null || echo ""
        else
            printf "%s" "$INPUT" | python3 -c 'import json,sys; d=json.loads(sys.stdin.read() or "{}"); out=""; 
items=[item for item in d.get("items", []) if item.get("spec", {}).get("syncRestoreWithNewBackups") is True]
items.sort(key=lambda item: item.get("metadata", {}).get("creationTimestamp", ""), reverse=True)
if items:
    out=items[0].get("metadata", {}).get("name", "")
print(out)' 2>/dev/null || echo ""
        fi
        ;;
    *".status.phase"*)
        if [[ -n "${REAL_JQ:-}" ]]; then
            printf "%s" "$INPUT" | "$REAL_JQ" -r "$EXPR" 2>/dev/null || echo "unknown"
        else
            PHASE=$(echo "$INPUT" | sed -n 's/.*"phase"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -1)
            echo "${PHASE:-unknown}"
        fi
        ;;
    *".status.lastMessage"*)
        if [[ -n "${REAL_JQ:-}" ]]; then
            printf "%s" "$INPUT" | "$REAL_JQ" -r "$EXPR" 2>/dev/null || echo ""
        else
            echo "$INPUT" | sed -n 's/.*"lastMessage"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -1
        fi
        ;;
    *".type==\"Ready\""*".status==\"True\""* )
        if [[ -n "${REAL_JQ:-}" ]]; then
            printf "%s" "$INPUT" | "$REAL_JQ" -r "$EXPR" 2>/dev/null || echo "0"
        else
            printf "%s" "$INPUT" | python3 -c 'import json,sys; d=json.loads(sys.stdin.read() or "{}"); c=0
for item in d.get("items", []):
    for cond in item.get("status", {}).get("conditions", []):
        if cond.get("type")=="Ready" and cond.get("status")=="True":
            c+=1; break
print(c)' 2>/dev/null || echo "0"
        fi
        ;;
    ".items | type == \"array\""|"(.items | type == \"array\") and all(.items[]; type == \"object\")"|"if (.items[0] | type == \"object\") and (.items[0].spec | type == \"object\") then if (.items[0].spec | has(\"paused\") | not) or (.items[0].spec.paused == false) then \"false\" elif .items[0].spec.paused == true then \"true\" else \"invalid\" end else \"invalid\" end")
        if [[ -n "${REAL_JQ:-}" ]]; then
            printf "%s" "$INPUT" | "$REAL_JQ" "${ALL_ARGS[@]}" 2>/dev/null
            exit $?
        elif [[ "$EXPR" == '.items | type == "array"' ]]; then
            printf "%s" "$INPUT" | python3 -c 'import json,sys
raw=sys.stdin.read()
if not raw.strip():
    sys.exit(4)
try:
    d=json.loads(raw)
except json.JSONDecodeError:
    sys.exit(5)
ok=isinstance(d, dict) and isinstance(d.get("items"), list)
print("true" if ok else "false")
sys.exit(0 if ok else 1)' 2>/dev/null
            exit $?
        elif [[ "$EXPR" == '(.items | type == "array") and all(.items[]; type == "object")' ]]; then
            printf "%s" "$INPUT" | python3 -c 'import json,sys
raw=sys.stdin.read()
if not raw.strip():
    sys.exit(4)
try:
    d=json.loads(raw)
except json.JSONDecodeError:
    sys.exit(5)
items=d.get("items") if isinstance(d, dict) else None
ok=isinstance(items, list) and all(isinstance(x, dict) for x in items)
print("true" if ok else "false")
sys.exit(0 if ok else 1)' 2>/dev/null
            exit $?
        else
            printf "%s" "$INPUT" | python3 -c 'import json,sys
d=json.loads(sys.stdin.read() or "{}")
items=d.get("items", []) if isinstance(d, dict) else []
first=items[0] if isinstance(items, list) and items else None
spec=first.get("spec") if isinstance(first, dict) else None
if not isinstance(first, dict) or not isinstance(spec, dict):
    print("invalid")
elif "paused" not in spec or spec["paused"] is False:
    print("false")
elif spec["paused"] is True:
    print("true")
else:
    print("invalid")' 2>/dev/null || echo "invalid"
            exit 0
        fi
        ;;
    *)
        if [[ -n "${REAL_JQ:-}" ]]; then
            if [[ "$EXIT_STATUS" -eq 1 ]]; then
                printf "%s" "$INPUT" | "$REAL_JQ" "${ALL_ARGS[@]}" 2>/dev/null
                exit $?
            fi
            printf "%s" "$INPUT" | "$REAL_JQ" "${ALL_ARGS[@]}" 2>/dev/null || echo ""
        else
            if [[ "$EXPR" == *".status.phase"* ]]; then
                printf "%s" "$INPUT" | python3 -c 'import json,sys; d=json.loads(sys.stdin.read() or "{}"); print(d.get("status", {}).get("phase", "unknown"))' 2>/dev/null || echo "unknown"
            elif [[ "$EXPR" == *".status.lastMessage"* ]]; then
                printf "%s" "$INPUT" | python3 -c 'import json,sys; d=json.loads(sys.stdin.read() or "{}"); print(d.get("status", {}).get("lastMessage", ""))' 2>/dev/null || echo ""
            elif [[ "$EXPR" == *"syncRestoreWithNewBackups"* && "$EXPR" == *".metadata.name"* ]]; then
                printf "%s" "$INPUT" | python3 -c 'import json,sys; d=json.loads(sys.stdin.read() or "{}"); out=""; 
items=[item for item in d.get("items", []) if item.get("spec", {}).get("syncRestoreWithNewBackups") is True]
items.sort(key=lambda item: item.get("metadata", {}).get("creationTimestamp", ""), reverse=True)
if items:
    out=items[0].get("metadata", {}).get("name", "")
print(out)' 2>/dev/null || echo ""
            elif [[ "$EXPR" == *".type==\"Ready\""* && "$EXPR" == *".status==\"True\""* && "$EXPR" == *"| length"* ]]; then
                printf "%s" "$INPUT" | python3 -c 'import json,sys; d=json.loads(sys.stdin.read() or "{}"); c=0
for item in d.get("items", []):
    for cond in item.get("status", {}).get("conditions", []):
        if cond.get("type")=="Ready" and cond.get("status")=="True":
            c+=1; break
print(c)' 2>/dev/null || echo "0"
            elif [[ "$EXPR" == ".items | length" ]]; then
                printf "%s" "$INPUT" | python3 -c 'import json,sys; d=json.loads(sys.stdin.read() or "{}"); i=d.get("items", []); print(len(i) if isinstance(i, list) else 0)' 2>/dev/null || echo "0"
            elif [[ "$EXPR" == ".items[0].metadata.name" ]]; then
                printf "%s" "$INPUT" | python3 -c 'import json,sys; d=json.loads(sys.stdin.read() or "{}"); i=d.get("items", []); print(i[0].get("metadata", {}).get("name","") if isinstance(i, list) and i else "")' 2>/dev/null || echo ""
            elif [[ "$EXPR" == '.metadata.name // ""' ]]; then
                printf "%s" "$INPUT" | python3 -c 'import json,sys
d=json.loads(sys.stdin.read() or "{}")
m=d.get("metadata") if isinstance(d, dict) else None
n=m.get("name") if isinstance(m, dict) else None
print(n if isinstance(n, str) else "")' 2>/dev/null || echo ""
            elif [[ "$EXPR" == '.spec.paused // false' ]]; then
                printf "%s" "$INPUT" | python3 -c 'import json,sys
d=json.loads(sys.stdin.read() or "{}")
s=d.get("spec") if isinstance(d, dict) else None
p=s.get("paused") if isinstance(s, dict) else None
print("false" if p in (None, False) else ("true" if p is True else str(p)))' 2>/dev/null || echo ""
            elif [[ "$EXPR" == ".items[0].spec.useManagedServiceAccount // false" ]]; then
                printf "%s" "$INPUT" | python3 -c 'import json,sys; d=json.loads(sys.stdin.read() or "{}"); i=d.get("items", []); print("true" if isinstance(i, list) and i and i[0].get("spec", {}).get("useManagedServiceAccount") is True else "false")' 2>/dev/null || echo "false"
            else
                echo ""
            fi
        fi
        ;;
esac
""",
        encoding="utf-8",
    )
    jq_script.chmod(jq_script.stat().st_mode | stat.S_IEXEC)


class TestSharedJqMock:
    """Regression tests for the lightweight jq shim used by script integration tests."""

    def test_items_zero_returns_first_element_without_real_jq(self, tmp_path):
        mock_bin = tmp_path / "bin"
        mock_bin.mkdir()
        write_shared_jq_mock(mock_bin)

        env = os.environ.copy()
        env.pop("REAL_JQ", None)

        proc = subprocess.run(
            [str(mock_bin / "jq"), ".items[0]"],
            input='{"items":[{"metadata":{"name":"cluster1"}}]}',
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            check=False,
        )

        assert proc.returncode == 0
        assert proc.stdout.strip() == '{"metadata": {"name": "cluster1"}}'

    def test_items_zero_returns_null_and_success_when_items_missing(self, tmp_path):
        mock_bin = tmp_path / "bin"
        mock_bin.mkdir()
        write_shared_jq_mock(mock_bin)

        env = os.environ.copy()
        env.pop("REAL_JQ", None)

        proc = subprocess.run(
            [str(mock_bin / "jq"), ".items[0]"],
            input='{"kind":"List"}',
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            check=False,
        )

        assert proc.returncode == 0
        assert proc.stdout.strip() == "null"

    @pytest.mark.parametrize(
        ("expr", "payload", "expected_rc", "expected_out"),
        [
            ('.items | type == "array"', '{"items":[]}', 0, "true"),
            ('.items | type == "array"', '{"items":"bad"}', 1, "false"),
            ('.items | type == "array"', "not-json", 5, ""),
            ('.items | type == "array"', "", 4, ""),
            ('(.items | type == "array") and all(.items[]; type == "object")', '{"items":[]}', 0, "true"),
            ('(.items | type == "array") and all(.items[]; type == "object")', '{"items":[{}]}', 0, "true"),
            ('(.items | type == "array") and all(.items[]; type == "object")', '{"items":["x"]}', 1, "false"),
            ('(.items | type == "array") and all(.items[]; type == "object")', '{"items":"bad"}', 1, "false"),
            ('(.items | type == "array") and all(.items[]; type == "object")', "not-json", 5, ""),
        ],
    )
    def test_items_is_array_exit_status_without_real_jq(self, tmp_path, expr, payload, expected_rc, expected_out):
        mock_bin = tmp_path / "bin"
        mock_bin.mkdir()
        write_shared_jq_mock(mock_bin)

        env = os.environ.copy()
        env.pop("REAL_JQ", None)

        proc = subprocess.run(
            [str(mock_bin / "jq"), "-e", expr],
            input=payload,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            check=False,
        )

        assert proc.returncode == expected_rc
        assert proc.stdout.strip() == expected_out

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            ('{"items":[{"spec":{"paused":false}}]}', "false"),
            ('{"items":[{"spec":{}}]}', "false"),
            ('{"items":[{"spec":{"paused":true}}]}', "true"),
            ('{"items":[{}]}', "invalid"),
            ('{"items":[{"spec":null}]}', "invalid"),
            ('{"items":[{"spec":{"paused":null}}]}', "invalid"),
            ('{"items":[{"spec":{"paused":"false"}}]}', "invalid"),
            ('{"items":[{"spec":{"paused":"yes"}}]}', "invalid"),
            ('{"items":[null]}', "invalid"),
            ('{"items":[{"spec":"bad"}]}', "invalid"),
        ],
    )
    def test_paused_state_guard_without_real_jq(self, tmp_path, payload, expected):
        mock_bin = tmp_path / "bin"
        mock_bin.mkdir()
        write_shared_jq_mock(mock_bin)

        env = os.environ.copy()
        env.pop("REAL_JQ", None)

        expr = (
            'if (.items[0] | type == "object") and (.items[0].spec | type == "object") '
            'then if (.items[0].spec | has("paused") | not) or (.items[0].spec.paused == false) then "false" '
            'elif .items[0].spec.paused == true then "true" else "invalid" end else "invalid" end'
        )
        proc = subprocess.run(
            [str(mock_bin / "jq"), "-r", expr],
            input=payload,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            check=False,
        )

        assert proc.returncode == 0
        assert proc.stdout.strip() == expected


@pytest.fixture
def mock_oc_success(tmp_path):
    """Create mocked oc/jq binaries that simulate successful validation."""
    mock_bin = tmp_path / "bin"
    mock_bin.mkdir()

    # Create comprehensive mock oc script
    oc_script = mock_bin / "oc"
    oc_script.write_text(
        """#!/bin/bash
# Mock oc command for success scenarios

case "$*" in
    # Context checks
    "config get-contexts primary-ok")
        exit 0
        ;;
    "config get-contexts secondary-ok")
        exit 0
        ;;
    
    # Namespace checks
    "--context=primary-ok get namespace open-cluster-management")
        exit 0
        ;;
    "--context=primary-ok get namespace open-cluster-management-backup")
        exit 0
        ;;
    "--context=secondary-ok get namespace open-cluster-management")
        exit 0
        ;;
    "--context=secondary-ok get namespace open-cluster-management-backup")
        exit 0
        ;;
    "--context=primary-ok get namespace openshift-adp")
        exit 0
        ;;
    "--context=secondary-ok get namespace openshift-adp")
        exit 0
        ;;
    
    # ACM version checks - match both short (mch) and full API group names
    *"--context=primary-ok"*"get "*"multiclusterhub"*"-n open-cluster-management"*"currentVersion"*)
        echo "2.11.0"
        exit 0
        ;;
    *"--context=secondary-ok"*"get "*"multiclusterhub"*"-n open-cluster-management"*"currentVersion"*)
        echo "2.11.0"
        exit 0
        ;;
    
    # OADP/Velero checks (using BACKUP_NAMESPACE from constants.sh)
    "--context=primary-ok get pods -n open-cluster-management-backup -l app.kubernetes.io/name=velero --no-headers")
        echo "velero-xyz   1/1   Running"
        exit 0
        ;;
    "--context=secondary-ok get pods -n open-cluster-management-backup -l app.kubernetes.io/name=velero --no-headers")
        echo "velero-abc   1/1   Running"
        exit 0
        ;;
    
    # DPA checks - match both short 'dpa' and full API group name
    *"--context=primary-ok"*"get "*"dataprotectionapplication"*"-n open-cluster-management-backup"*"--no-headers"*)
        echo "dpa-config   Reconciled"
        exit 0
        ;;
    *"--context=secondary-ok"*"get "*"dataprotectionapplication"*"-n open-cluster-management-backup"*"--no-headers"*)
        echo "dpa-config   Reconciled"
        exit 0
        ;;
    *"--context=primary-ok"*"get "*"dataprotectionapplication"*"-n open-cluster-management-backup"*"items[0].metadata.name"*)
        echo "dpa-config"
        exit 0
        ;;
    *"--context=secondary-ok"*"get "*"dataprotectionapplication"*"-n open-cluster-management-backup"*"items[0].metadata.name"*)
        echo "dpa-config"
        exit 0
        ;;
    *"--context=primary-ok"*"get "*"dataprotectionapplication"*"dpa-config"*"-n open-cluster-management-backup"*"Reconciled"*)
        echo "True"
        exit 0
        ;;
    *"--context=secondary-ok"*"get "*"dataprotectionapplication"*"dpa-config"*"-n open-cluster-management-backup"*"Reconciled"*)
        echo "True"
        exit 0
        ;;
    
    # BackupStorageLocation checks (Check 7) - match both short and full API group names
    *"--context=primary-ok"*"get "*"backupstoragelocation"*"-n open-cluster-management-backup"*"--no-headers"*)
        echo "default   Available"
        exit 0
        ;;
    *"--context=secondary-ok"*"get "*"backupstoragelocation"*"-n open-cluster-management-backup"*"--no-headers"*)
        echo "default   Available"
        exit 0
        ;;
    *"get "*"backupstoragelocation"*"open-cluster-management-backup"*"status.phase"*)
        echo "Available"
        exit 0
        ;;
    *"--context=primary-ok"*"get "*"backupstoragelocation"*"default"*"-n open-cluster-management-backup"*"-o json"*)
        cat << 'BSL_JSON'
{"status":{"conditions":[{"type":"Available","status":"True"}]}}
BSL_JSON
        exit 0
        ;;
    *"--context=secondary-ok"*"get "*"backupstoragelocation"*"default"*"-n open-cluster-management-backup"*"-o json"*)
        cat << 'BSL_JSON'
{"status":{"conditions":[{"type":"Available","status":"True"}]}}
BSL_JSON
        exit 0
        ;;
    *"--context=secondary-ok"*"get "*"backupstoragelocation"*"-n open-cluster-management-backup"*"-o json"*)
        cat << 'BSL_JSON'
{"items":[{"metadata":{"name":"default"},"status":{"phase":"Available","conditions":[{"type":"Available","status":"True"}]}}]}
BSL_JSON
        exit 0
        ;;
    
    # Cluster Health checks (Check 8) - nodes and clusteroperators
    "--context=primary-ok get nodes --no-headers")
        echo "master-0   Ready   control-plane   10d   v1.28.0"
        echo "master-1   Ready   control-plane   10d   v1.28.0"
        echo "master-2   Ready   control-plane   10d   v1.28.0"
        echo "worker-0   Ready   worker          10d   v1.28.0"
        exit 0
        ;;
    "--context=secondary-ok get nodes --no-headers")
        echo "master-0   Ready   control-plane   10d   v1.28.0"
        echo "master-1   Ready   control-plane   10d   v1.28.0"
        echo "master-2   Ready   control-plane   10d   v1.28.0"
        echo "worker-0   Ready   worker          10d   v1.28.0"
        exit 0
        ;;
    *"--context=primary-ok get nodes"*"-o json"*)
        # JSON output for nodes - all Ready
        cat << 'NODES_JSON'
{"items":[
  {"metadata":{"name":"master-0"},"status":{"conditions":[{"type":"Ready","status":"True"}]}},
  {"metadata":{"name":"master-1"},"status":{"conditions":[{"type":"Ready","status":"True"}]}},
  {"metadata":{"name":"master-2"},"status":{"conditions":[{"type":"Ready","status":"True"}]}},
  {"metadata":{"name":"worker-0"},"status":{"conditions":[{"type":"Ready","status":"True"}]}}
]}
NODES_JSON
        exit 0
        ;;
    *"--context=secondary-ok get nodes"*"-o json"*)
        # JSON output for nodes - all Ready
        cat << 'NODES_JSON'
{"items":[
  {"metadata":{"name":"master-0"},"status":{"conditions":[{"type":"Ready","status":"True"}]}},
  {"metadata":{"name":"master-1"},"status":{"conditions":[{"type":"Ready","status":"True"}]}},
  {"metadata":{"name":"master-2"},"status":{"conditions":[{"type":"Ready","status":"True"}]}},
  {"metadata":{"name":"worker-0"},"status":{"conditions":[{"type":"Ready","status":"True"}]}}
]}
NODES_JSON
        exit 0
        ;;
    "--context=primary-ok get clusteroperators --no-headers")
        echo "authentication                      True   False   False   10d"
        echo "console                             True   False   False   10d"
        echo "etcd                                True   False   False   10d"
        echo "kube-apiserver                      True   False   False   10d"
        echo "machine-config                      True   False   False   10d"
        exit 0
        ;;
    "--context=secondary-ok get clusteroperators --no-headers")
        echo "authentication                      True   False   False   10d"
        echo "console                             True   False   False   10d"
        echo "etcd                                True   False   False   10d"
        echo "kube-apiserver                      True   False   False   10d"
        echo "machine-config                      True   False   False   10d"
        exit 0
        ;;
    *"get clusteroperators"*"-o json"*)
        # JSON output for clusteroperators - all healthy
        cat << 'CO_JSON'
{"items":[
  {"metadata":{"name":"authentication"},"status":{"conditions":[{"type":"Available","status":"True"},{"type":"Degraded","status":"False"},{"type":"Progressing","status":"False"}]}},
  {"metadata":{"name":"console"},"status":{"conditions":[{"type":"Available","status":"True"},{"type":"Degraded","status":"False"},{"type":"Progressing","status":"False"}]}},
  {"metadata":{"name":"etcd"},"status":{"conditions":[{"type":"Available","status":"True"},{"type":"Degraded","status":"False"},{"type":"Progressing","status":"False"}]}}
]}
CO_JSON
        exit 0
        ;;
    
    # ClusterVersion checks (for upgrade status)
    *"get clusterversion version -o json"*)
        # ClusterVersion output - stable, no upgrade in progress
        cat << 'CV_JSON'
{"status":{"desired":{"version":"4.14.10"},"conditions":[{"type":"Available","status":"True"},{"type":"Progressing","status":"False","message":"Cluster version is 4.14.10"},{"type":"Degraded","status":"False"}]}}
CV_JSON
        exit 0
        ;;
    
    # BackupSchedule checks (for useManagedServiceAccount) - MUST be before backup patterns!
    *"--context=primary-ok"*"get "*"backupschedule"*"-n open-cluster-management-backup"*"-o json"*)
        cat << 'BACKUPSCHEDULE_JSON'
{"items":[{"metadata":{"name":"schedule-acm"},"spec":{"useManagedServiceAccount":true,"veleroSchedule":"0 */4 * * *"}}]}
BACKUPSCHEDULE_JSON
        exit 0
        ;;
    *"--context=primary-ok"*"get "*"backupschedule"*"schedule-acm"*"-n open-cluster-management-backup"*"jsonpath='{.spec.veleroSchedule}'"*)
        echo "0 */4 * * *"
        exit 0
        ;;
    *"--context=new-hub"*"get "*"backupschedule"*"schedule-acm"*"-n open-cluster-management-backup"*"jsonpath='{.spec.veleroSchedule}'"*)
        echo "0 */4 * * *"
        exit 0
        ;;
    
    # Backup checks - match both short 'backup' and full API group name
    *"--context=primary-ok"*"get "*"backup"*"-n open-cluster-management-backup"*"--no-headers"*)
        echo "backup-20241124   Finished"
        exit 0
        ;;
    *"--context=new-hub"*"get "*"backup"*"-n open-cluster-management-backup"*"status.startTimestamp"*)
        # Postflight latest-Backup rows: start|creation|name|phase. MOCK_BACKUP_ROWS replaces them;
        # the default is one Backup that has not started, created at MOCK_LATEST_BACKUP_TIME.
        if [[ -n "${MOCK_BACKUP_ROWS:-}" ]]; then
            printf '%s\n' "$MOCK_BACKUP_ROWS"
        else
            printf '|%s|backup-3|%s\n' "${MOCK_LATEST_BACKUP_TIME:-$(date -u +"%Y-%m-%dT%H:%M:%SZ")}" "${MOCK_LATEST_BACKUP_PHASE-Completed}"
        fi
        exit 0
        ;;
    *"get "*"backup"*"range .items"*)
        # In-flight Backup LIST (name<TAB>phase per line): none, unless MOCK_BACKUP_LISTINGS names a
        # directory whose files 1, 2, ... answer successive calls (the last one repeats). A file
        # <n>.fail makes call n fail instead.
        if [[ -n "${MOCK_BACKUP_LISTINGS:-}" ]]; then
            call=$(( $(cat "$MOCK_BACKUP_LISTINGS/calls" 2>/dev/null || echo 0) + 1 ))
            echo "$call" > "$MOCK_BACKUP_LISTINGS/calls"
            if [[ -f "$MOCK_BACKUP_LISTINGS/$call.fail" ]]; then
                echo "Error from server (ServiceUnavailable): the server is currently unable to handle the request" >&2
                exit 1
            fi
            if [[ ! -f "$MOCK_BACKUP_LISTINGS/$call" ]]; then
                call=$(ls "$MOCK_BACKUP_LISTINGS" | grep -E '^[0-9]+$' | sort -n | tail -1)
            fi
            cat "$MOCK_BACKUP_LISTINGS/$call"
        fi
        exit 0
        ;;
    *"--sort-by=.metadata.creationTimestamp"*"items[-1:].metadata.name"*)
        # Latest backup name query
        echo "${MOCK_PRIMARY_LATEST_BACKUP:-backup-20241124}"
        exit 0
        ;;
    *"get "*"backup"*"${MOCK_PRIMARY_LATEST_BACKUP:-backup-20241124}"*"-n open-cluster-management-backup"*"status.phase"*)
        # Latest backup phase query
        echo "${MOCK_PRIMARY_LATEST_BACKUP_PHASE:-Finished}"
        exit 0
        ;;
    
    # ClusterDeployment checks
    *"get "*"clusterdeployment"*"--all-namespaces -o json"*)
        # No Hive clusters
        echo '{"items":[]}'
        exit 0
        ;;
    "--context=primary-ok get clusterdeployment --all-namespaces --no-headers")
        # No Hive clusters
        exit 0
        ;;
    
    # Passive sync restore check - discovery by syncRestoreWithNewBackups=true (match both short and full API group)
    # Order matters: more specific patterns first
    *"--context=secondary-ok"*"get "*"restore"*"restore-acm-passive-sync"*"-n open-cluster-management-backup"*"jsonpath"*"phase"*)
        echo "Enabled"
        exit 0
        ;;
    # Single restore GET with -o json (for detailed status check)
    *"--context=secondary-ok"*"get "*"restore"*"restore-acm-passive-sync"*"-n open-cluster-management-backup"*"-o json"*)
        cat << 'SINGLE_RESTORE_JSON'
{"metadata":{"name":"restore-acm-passive-sync"},"spec":{"syncRestoreWithNewBackups":true},"status":{"phase":"Enabled"}}
SINGLE_RESTORE_JSON
        exit 0
        ;;
    # List all restores
    *"--context=secondary-ok"*"get "*"restore"*"-n open-cluster-management-backup"*"-o json"*)
        cat << 'RESTORE_JSON'
{"items":[{"metadata":{"name":"restore-acm-passive-sync"},"spec":{"syncRestoreWithNewBackups":true},"status":{"phase":"Enabled"}}]}
RESTORE_JSON
        exit 0
        ;;
    # Fallback check for well-known name (not needed since discovery finds it, but keep for robustness)
    *"--context=secondary-ok"*"get "*"restore"*"restore-acm-passive-sync"*"-n open-cluster-management-backup"*)
        exit 0
        ;;
    
    # Observability checks
    "--context=primary-ok get namespace open-cluster-management-observability")
        exit 0
        ;;
    "--context=primary-ok get mco observability -n open-cluster-management-observability")
        exit 0
        ;;
    "--context=secondary-ok get namespace open-cluster-management-observability")
        exit 0
        ;;
    "--context=secondary-ok get secret thanos-object-storage -n open-cluster-management-observability")
        exit 0
        ;;
    
    # ACM 2.14+ autoImportStrategy checks (Check 11)
    "--context=primary-ok get namespace multicluster-engine")
        exit 0
        ;;
    "--context=secondary-ok get namespace multicluster-engine")
        exit 0
        ;;
    "--context=primary-ok get configmap import-controller-config -n multicluster-engine")
        # ConfigMap not found means default ImportOnly is used (which is OK for ACM < 2.14)
        exit 1
        ;;
    "--context=secondary-ok get configmap import-controller-config -n multicluster-engine")
        # ConfigMap not found means default ImportOnly is used
        exit 1
        ;;
    
    # Secondary hub managed clusters for Check 11 cluster count  
    "--context=secondary-ok get managedclusters --no-headers")
        echo "local-cluster   True"
        exit 0
        ;;
    
    # Postflight checks - Restore: empty after finalization
    # jsonpath pattern MUST come before -o json (jsonpath contains "json" so would match both)
    *"--context=new-hub"*"get "*"restore"*"-n open-cluster-management-backup"*"jsonpath"*)
        # Fallback jsonpath query - return empty so RESTORE_NAME is empty
        exit 0
        ;;
    *"--context=new-hub"*"get "*"restore"*"-n open-cluster-management-backup"*"-o json"*)
        echo '{"items":[]}'
        exit 0
        ;;
    # ManagedCluster checks - match both short and full API group names
    *"--context=new-hub"*"get "*"managedcluster"*"--no-headers"*)
        echo "local-cluster   True"
        echo "cluster1        True"
        echo "cluster2        True"
        exit 0
        ;;
    *"--context=new-hub"*"get "*"managedcluster"*"-o json"*)
        cat << 'EOF'
{
  "items": [
    {
      "metadata": {"name": "local-cluster"},
      "status": {
        "conditions": [
          {"type": "ManagedClusterConditionAvailable", "status": "True"},
          {"type": "ManagedClusterJoined", "status": "True"}
        ]
      }
    },
    {
      "metadata": {"name": "cluster1"},
      "status": {
        "conditions": [
          {"type": "ManagedClusterConditionAvailable", "status": "True"},
          {"type": "ManagedClusterJoined", "status": "True"}
        ]
      }
    },
    {
      "metadata": {"name": "cluster2"},
      "status": {
        "conditions": [
          {"type": "ManagedClusterConditionAvailable", "status": "True"},
          {"type": "ManagedClusterJoined", "status": "True"}
        ]
      }
    }
  ]
}
EOF
        exit 0
        ;;
    # Simple get managedclusters without options (may be either old or new format)
    *"--context=new-hub"*"get "*"managedcluster"*)
        echo "NAME           STATUS   AGE"
        echo "local-cluster  True     30d"
        echo "cluster1       True     20d"
        echo "cluster2       True     15d"
        exit 0
        ;;
    "--context=new-hub get namespace open-cluster-management-observability")
        exit 0
        ;;
    *"--context=new-hub"*"get "*"multiclusterobservability.observability.open-cluster-management.io"*"observability"*"jsonpath"*)
        echo "True"
        exit 0
        ;;
    *"--context=new-hub"*"get "*"multiclusterobservability.observability.open-cluster-management.io"*"observability"*" -o json"*)
        cat << 'MCO_JSON'
{"metadata":{"name":"observability"},"status":{"conditions":[{"type":"Ready","status":"True"}]}}
MCO_JSON
        exit 0
        ;;
    "--context=new-hub get pods -n open-cluster-management-observability -l "*"app=observability-grafana"*" --no-headers")
        echo "observability-grafana-1 Running"
        exit 0
        ;;
    "--context=new-hub get pods -n open-cluster-management-observability -l "*"app=observability-observatorium-api"*" --no-headers")
        echo "observability-observatorium-api-1 Running"
        exit 0
        ;;
    "--context=new-hub get pods -n open-cluster-management-observability -l "*"app=observability-thanos-query"*" --no-headers")
        echo "observability-thanos-query-1 Running"
        exit 0
        ;;
    "--context=new-hub get pods -n open-cluster-management-observability --no-headers")
        # For error check
        echo "pod-ok Running"
        exit 0
        ;;
    "--context=new-hub get pods -n open-cluster-management-observability -l "*"app.kubernetes.io/name=observatorium-api"*" --no-headers")
        echo "observatorium-api-1 Running"
        exit 0
        ;;
    "--context=new-hub get pods -n open-cluster-management-observability -l "*"app.kubernetes.io/name=observatorium-api"*" -o jsonpath="*"")
        echo "2024-11-24T10:00:00Z"
        exit 0
        ;;
    "--context=new-hub get route grafana -n open-cluster-management-observability -o jsonpath="*"")
        echo "grafana.example.com"
        exit 0
        ;;
    *"--context=new-hub"*"get "*"backupschedule"*"-n open-cluster-management-backup"*"--no-headers"*)
        echo "schedule-acm"
        exit 0
        ;;
    *"--context=new-hub"*"get "*"backupschedule"*"jsonpath"*"spec.paused"*)
        echo "false"
        exit 0
        ;;
    *"--context=new-hub"*"get "*"backupschedule"*"schedule-acm"*"jsonpath"*"status.phase"*)
        # MOCK_SCHEDULE_PHASE may be set to an empty string; MOCK_SCHEDULE_PHASE_RC fails the read.
        if [[ "${MOCK_SCHEDULE_PHASE_RC:-0}" != "0" ]]; then
            echo "Error from server (Forbidden): backupschedules is forbidden" >&2
            exit "$MOCK_SCHEDULE_PHASE_RC"
        fi
        printf '%s' "${MOCK_SCHEDULE_PHASE-Enabled}"
        exit 0
        ;;
    *"--context=new-hub"*"get "*"backupschedule"*"schedule-acm"*"jsonpath"*"status.lastMessage"*)
        printf '%s' "${MOCK_SCHEDULE_LAST_MESSAGE:-}"
        exit 0
        ;;
    *"--context=new-hub"*"get "*"backupschedule"*"-n open-cluster-management-backup"*"-o json"*)
        cat << NEWHUB_BS_JSON
{"items":[{"metadata":{"name":"schedule-acm"},"spec":{"paused":${MOCK_SCHEDULE_PAUSED:-false},"veleroSchedule":"0 */4 * * *"}}]}
NEWHUB_BS_JSON
        exit 0
        ;;
    *"--context=new-hub"*"get "*"backupschedule"*"-n open-cluster-management-backup"*"items[0].metadata.name"*)
        echo "schedule-acm"
        exit 0
        ;;
    *"--context=new-hub"*"get "*"backupschedule"*"schedule-acm"*"-n open-cluster-management-backup"*"spec.paused"*)
        echo "false"
        exit 0
        ;;
    *"--context=new-hub"*"get "*"backup"*"-n open-cluster-management-backup"*"--sort-by"*"--no-headers"*)
        echo "backup-1"
        echo "backup-2"
        echo "backup-3"
        exit 0
        ;;
    *"--context=new-hub"*"logs"*"-n open-cluster-management-backup"*"deployment/velero"*)
        # Return empty logs to avoid errors
        exit 0
        ;;
    *"--context=new-hub"*"get "*"backupstoragelocation"*"-n open-cluster-management-backup"*"--no-headers"*)
        echo "default   Available"
        exit 0
        ;;
    *"--context=new-hub"*"get "*"backupstoragelocation"*"default"*"-n open-cluster-management-backup"*"status.phase"*)
        echo "Available"
        exit 0
        ;;
    *"--context=new-hub"*"get "*"backupstoragelocation"*"default"*"-n open-cluster-management-backup"*"-o json"*)
        cat << 'BSL_JSON'
{"status":{"conditions":[{"type":"Available","status":"True"}]}}
BSL_JSON
        exit 0
        ;;
    *"--context=new-hub"*"get "*"backupstoragelocation"*"-n open-cluster-management-backup"*"-o json"*)
        cat << 'BSL_JSON'
{"items":[{"metadata":{"name":"default"},"status":{"phase":"Available","conditions":[{"type":"Available","status":"True"}]}}]}
BSL_JSON
        exit 0
        ;;
    *"get "*"restore"*"lastMessage"*)
        echo ""
        exit 0
        ;;
    # MCH checks for new-hub - match both short and full API group names
    *"--context=new-hub"*"get "*"multiclusterhub"*"-n open-cluster-management"*"--no-headers"*)
        echo "multiclusterhub"
        exit 0
        ;;
    *"--context=new-hub"*"get "*"multiclusterhub"*"-n open-cluster-management"*"currentVersion"*)
        echo "${MOCK_NEW_HUB_ACM_VERSION:-2.11.0}"
        exit 0
        ;;
    *"--context=new-hub"*"get "*"multiclusterhub"*"-n open-cluster-management"*"items[0].metadata.name"*)
        echo "multiclusterhub"
        exit 0
        ;;
    *"--context=new-hub"*"get "*"multiclusterhub"*"multiclusterhub"*"-n open-cluster-management"*"status.phase"*)
        echo "Running"
        exit 0
        ;;
    "--context=new-hub get pods -n open-cluster-management --no-headers")
        echo "pod1   1/1   Running"
        echo "pod2   1/1   Running"
        exit 0
        ;;
    
    # ACM 2.14+ autoImportStrategy checks for new-hub  
    "--context=new-hub get namespace multicluster-engine")
        exit 0
        ;;
    "--context=new-hub get configmap import-controller-config -n multicluster-engine")
        # ConfigMap not found means default ImportOnly is used (which is OK for ACM < 2.14)
        exit 1
        ;;
    
    *)
        # Default: don't fail, just return empty
        exit 0
        ;;
esac
""",
        encoding="utf-8",
    )
    oc_script.chmod(oc_script.stat().st_mode | stat.S_IEXEC)

    # Create shared mock jq for consistency with other fixtures
    write_shared_jq_mock(mock_bin)

    # Build environment with mocked PATH
    env = os.environ.copy()
    env["REAL_JQ"] = shutil.which("jq") or ""
    env["PATH"] = f"{mock_bin}:{env.get('PATH', '')}"

    return env


@pytest.fixture
def mock_oc_version_mismatch(tmp_path):
    """Create mocked oc that simulates version mismatch between hubs."""
    mock_bin = tmp_path / "bin"
    mock_bin.mkdir()

    oc_script = mock_bin / "oc"
    oc_script.write_text(
        """#!/bin/bash
case "$*" in
    "config get-contexts"*) exit 0 ;;
    *"get namespace"*) exit 0 ;;
    # Match both short (mch) and full API group names for MCH version check
    *"--context=primary-ok"*"get "*"multiclusterhub"*"-n open-cluster-management"*"currentVersion"*)
        echo "2.11.0"
        exit 0
        ;;
    *"--context=secondary-ok"*"get "*"multiclusterhub"*"-n open-cluster-management"*"currentVersion"*)
        echo "2.10.5"
        exit 0
        ;;
    # OADP checks - return empty output with exit 0 to avoid pipefail
    *"get pods"*"velero"*"--no-headers"*) exit 0 ;;
    # DPA checks - return empty output with exit 0 to avoid pipefail
    *"get "*"dataprotectionapplication"*"--no-headers"*) exit 0 ;;
    *"get "*"dataprotectionapplication"*"metadata.name"*) exit 0 ;;
    *"get dpa"*"--no-headers"*) exit 0 ;;
    *"get dpa"*"metadata.name"*) exit 0 ;;
    # Backup checks - return empty output with exit 0 to avoid pipefail
    *"get "*"backup"*"--no-headers"*) exit 0 ;;
    *"get "*"backup"*"range .items"*) exit 0 ;;
    # Passive restore checks
    *"get restore"*"-o json"*) echo '{"items":[]}'; exit 0 ;;
    *"get restore restore-acm-passive-sync"*) exit 1 ;;
    # ClusterDeployment
    *"get "*"clusterdeployment"*"--all-namespaces -o json"*) echo '{"items":[]}'; exit 0 ;;
    *"get "*"clusterdeployment"*"--all-namespaces --no-headers"*) exit 0 ;;
    # Mocks needed for Check 11 (Auto-Import Strategy)
    *"get configmap import-controller-config"*)
        echo 'Error from server (NotFound): configmaps "import-controller-config" not found' >&2
        exit 1
        ;;
    *"get "*"managedcluster"*"--no-headers"*)
        echo "local-cluster   True"
        exit 0
        ;;
    *) exit 0 ;;
esac
""",
        encoding="utf-8",
    )
    oc_script.chmod(oc_script.stat().st_mode | stat.S_IEXEC)

    write_shared_jq_mock(mock_bin)

    env = os.environ.copy()
    env["REAL_JQ"] = shutil.which("jq") or ""
    env["PATH"] = f"{mock_bin}:{env.get('PATH', '')}"
    return env


@pytest.fixture
def mock_oc_backup_in_progress(mock_oc_success, tmp_path, request):
    """mock_oc_success, whose preflight passes, with one Backup that stays in an in-flight phase."""
    phase = getattr(request, "param", "InProgress")
    return _preflight_wait_env(mock_oc_success, tmp_path, f"backup-ongoing\t{phase}\n")


@pytest.fixture
def mock_oc_postflight_newest_restore(tmp_path):
    """Create mocked oc/jq binaries that expose multiple passive restores out of order."""
    mock_bin = tmp_path / "bin"
    mock_bin.mkdir()

    oc_script = mock_bin / "oc"
    oc_script.write_text(
        """#!/bin/bash
case "$*" in
    "config get-contexts new-hub")
        exit 0
        ;;
    *"--context=new-hub"*"get "*"restore"*"-n open-cluster-management-backup"*"-o json"*)
        cat << 'RESTORE_JSON'
{"items":[
  {"metadata":{"name":"older-passive-sync","creationTimestamp":"2026-03-29T09:00:00Z"},"spec":{"syncRestoreWithNewBackups":true},"status":{"phase":"Finished"}},
  {"metadata":{"name":"newer-passive-sync","creationTimestamp":"2026-03-30T09:00:00Z"},"spec":{"syncRestoreWithNewBackups":true},"status":{"phase":"Finished"}}
]}
RESTORE_JSON
        exit 0
        ;;
    *"get "*"backupschedule"*"paused"*)
        echo "false"
        exit 0
        ;;
    *"get "*"managedcluster"*"--no-headers"*)
        echo "cluster1   True   True"
        exit 0
        ;;
    *"get "*"managedcluster"*"-o json"*)
        cat << 'MC_JSON'
{"items":[{"metadata":{"name":"cluster1"},"status":{"conditions":[{"type":"ManagedClusterConditionAvailable","status":"True"},{"type":"ManagedClusterJoined","status":"True"}]}}]}
MC_JSON
        exit 0
        ;;
    *) exit 0 ;;
esac
""",
        encoding="utf-8",
    )
    oc_script.chmod(oc_script.stat().st_mode | stat.S_IEXEC)

    write_shared_jq_mock(mock_bin)

    env = os.environ.copy()
    env["REAL_JQ"] = shutil.which("jq") or ""
    env["PATH"] = f"{mock_bin}:{env.get('PATH', '')}"
    return env


# ============================================================================
# Integration Tests - Success Paths
# ============================================================================


@pytest.mark.integration
def test_preflight_success_passive_method(mock_oc_success):
    """Test preflight validation success with passive method."""
    code, out = run_script(
        "preflight-check.sh",
        "--primary-context",
        "primary-ok",
        "--secondary-context",
        "secondary-ok",
        "--method",
        "passive",
        env=mock_oc_success,
    )

    assert code == 0, f"Expected exit 0, got {code}. Output:\n{out}"
    assert "ALL CRITICAL CHECKS PASSED" in out
    assert "Failed:          0" in out
    assert "Passive sync" in out.lower() or "Method 1" in out  # Should check passive sync
    assert "Observability namespace exists" in out
    assert "MultiClusterObservability CR found" in out
    assert "'thanos-object-storage' secret exists" in out
    assert "autoImportStrategy not applicable" in out
    # #418: the mock hubs run ACM 2.11.0, which has no pinned controller contract. The
    # Python CLI and the collection refuse it at preflight; this script only warns.
    assert "Primary hub ACM 2.11.0 has no pinned controller contract (unknown_acm_minor)" in out
    assert "Secondary hub ACM 2.11.0 has no pinned controller contract (unknown_acm_minor)" in out


@pytest.mark.integration
def test_preflight_success_full_method(mock_oc_success):
    """Test preflight validation success with full method."""
    code, out = run_script(
        "preflight-check.sh",
        "--primary-context",
        "primary-ok",
        "--secondary-context",
        "secondary-ok",
        "--method",
        "full",
        env=mock_oc_success,
    )

    assert code == 0, f"Expected exit 0, got {code}. Output:\n{out}"
    assert "ALL CRITICAL CHECKS PASSED" in out
    assert "Method 2" in out


@pytest.mark.integration
def test_postflight_success(mock_oc_success):
    """Test postflight verification success."""
    code, out = run_script(
        "postflight-check.sh",
        "--new-hub-context",
        "new-hub",
        env=mock_oc_success,
    )

    # Postflight may have warnings (like Joined count) but should show success
    # Exit code 0 = perfect, exit code 1 with warnings but no failures = acceptable
    assert code in (
        0,
        1,
    ), f"Expected success (0) or warnings (1), got {code}. Output:\n{out}"

    # Must have found clusters and show verification passed or be close to passing
    assert "2 managed cluster(s)" in out
    assert "Failed:          0" in out  # No critical failures

    # Observability checks
    assert "Observability namespace exists" in out
    assert "MultiClusterObservability CR is Ready" in out
    assert "observability-grafana: 1 pod(s) running" in out
    assert "Grafana route accessible" in out

    # Either fully passed or had only warnings
    if code == 0:
        assert "SWITCHOVER VERIFICATION PASSED" in out
    else:
        # Exit 1 but only from warnings (not failures)
        assert "Warnings:" in out


@pytest.mark.integration
@pytest.mark.parametrize(
    "version,expected",
    [
        ("2.13.9", "✓ New hub: ACM version 2.13.9 (autoImportStrategy check not applicable for versions < 2.14)"),
        ("5.0.1", "✓ New hub: Using default autoImportStrategy (ImportOnly) - correct post-switchover state"),
    ],
)
def test_postflight_auto_import_check_follows_the_new_hub_version(mock_oc_success, version, expected):
    """#423: a 5.0.1 new hub takes the ACM 2.14+ autoImportStrategy branch; 2.13 does not."""
    code, out = run_script(
        "postflight-check.sh",
        "--new-hub-context",
        "new-hub",
        env={**mock_oc_success, "MOCK_NEW_HUB_ACM_VERSION": version},
    )

    assert code == 0, out
    assert expected in out, out
    assert "Failed:          0" in out, out


@pytest.mark.integration
def test_postflight_warns_for_queued_latest_backup(mock_oc_success):
    """A queued latest Backup is a warning that names its phase, not a failure (#429)."""
    code, out = run_script(
        "postflight-check.sh",
        "--new-hub-context",
        "new-hub",
        env={**mock_oc_success, "MOCK_LATEST_BACKUP_PHASE": "Queued"},
    )

    assert code == 0, out
    assert "⚠ Latest backup: 'backup-3' is Queued" in out, out
    assert "Failed:          0" in out, out


@pytest.mark.integration
def test_postflight_warns_for_a_long_queued_latest_backup(mock_oc_success):
    """An in-flight latest Backup older than the age threshold warns; it is not "too old" (#429)."""
    created = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    code, out = run_script(
        "postflight-check.sh",
        "--new-hub-context",
        "new-hub",
        env={**mock_oc_success, "MOCK_LATEST_BACKUP_PHASE": "Queued", "MOCK_LATEST_BACKUP_TIME": created},
    )

    assert code == 0, out
    assert "Backup 'backup-3' running longer than expected" in out, out
    assert "too old" not in out and "older than" not in out, out
    assert "Failed:          0" in out, out


@pytest.mark.integration
@pytest.mark.parametrize("phase", ["Paused", "FailedValidation"])
def test_postflight_fails_for_unknown_latest_phase(mock_oc_success, phase):
    """A phase outside the in-flight set still fails postflight (#429)."""
    code, out = run_script(
        "postflight-check.sh",
        "--new-hub-context",
        "new-hub",
        env={**mock_oc_success, "MOCK_LATEST_BACKUP_PHASE": phase},
    )

    assert code != 0, out
    assert f"✗ Latest backup: 'backup-3' failed or in unexpected state: {phase}" in out, out
    assert "Failed:          1" in out, out


@pytest.mark.integration
def test_postflight_fails_for_an_old_failed_validation_latest_backup(mock_oc_success):
    """An old FailedValidation latest Backup is too old; it is not "running longer than expected" (#429)."""
    created = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    code, out = run_script(
        "postflight-check.sh",
        "--new-hub-context",
        "new-hub",
        env={**mock_oc_success, "MOCK_LATEST_BACKUP_PHASE": "FailedValidation", "MOCK_LATEST_BACKUP_TIME": created},
    )

    assert code != 0, out
    assert "✗ Latest backup: 'backup-3' failed or in unexpected state: FailedValidation" in out, out
    # The mocked BackupSchedule gives no interval, so the default ten-minute threshold applies.
    assert "✗ Latest backup is older than 10 minutes" in out, out
    assert "running longer than expected" not in out, out
    assert "Failed:          2" in out, out


def _utc(delta):
    return (datetime.now(timezone.utc) - delta).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.mark.integration
def test_postflight_measures_a_synced_backup_from_its_start_time(mock_oc_success):
    """A Backup synced from storage just now but started days ago is too old, not fresh (#682)."""
    rows = f"{_utc(timedelta(days=3))}|{_utc(timedelta(seconds=5))}|acm-synced|Completed"
    code, out = run_script(
        "postflight-check.sh", "--new-hub-context", "new-hub", env={**mock_oc_success, "MOCK_BACKUP_ROWS": rows}
    )

    assert code != 0, out
    assert "✓ Latest backup: 'acm-synced' (Phase: Completed, Started: " in out, out
    assert "✗ Latest backup is older than 10 minutes" in out, out
    assert "Latest backup age OK" not in out, out


@pytest.mark.integration
@pytest.mark.parametrize("synced_first", [True, False])
def test_postflight_picks_the_latest_backup_by_start_time(mock_oc_success, synced_first):
    """The synced Backup is the newest by creation; the genuine one is the newest to run (#682)."""
    genuine = f"{_utc(timedelta(minutes=2))}|{_utc(timedelta(minutes=3))}|acm-genuine|Completed"
    synced = f"{_utc(timedelta(days=3))}|{_utc(timedelta(seconds=5))}|acm-synced|Completed"
    rows = "\n".join([synced, genuine] if synced_first else [genuine, synced])
    code, out = run_script(
        "postflight-check.sh", "--new-hub-context", "new-hub", env={**mock_oc_success, "MOCK_BACKUP_ROWS": rows}
    )

    assert code == 0, out
    assert "✓ Latest backup: 'acm-genuine' (Phase: Completed, Started: " in out, out
    assert "Latest backup age OK" in out, out
    assert "acm-synced" not in out, out


@pytest.mark.integration
def test_postflight_uses_creation_time_for_a_backup_that_has_not_started(mock_oc_success):
    """A queued Backup has no start time yet; it is the latest and is timed from creation (#682)."""
    queued = f"|{_utc(timedelta(seconds=30))}|acm-queued|Queued"
    genuine = f"{_utc(timedelta(minutes=2))}|{_utc(timedelta(minutes=3))}|acm-genuine|Completed"
    code, out = run_script(
        "postflight-check.sh",
        "--new-hub-context",
        "new-hub",
        env={**mock_oc_success, "MOCK_BACKUP_ROWS": f"{genuine}\n{queued}"},
    )

    assert code == 0, out
    assert "⚠ Latest backup: 'acm-queued' is Queued (Created: " in out, out
    assert "Failed:          0" in out, out


def _run_postflight_with_schedule(mock_env, **schedule_env):
    """Run postflight against mock_oc_success with the BackupSchedule knobs in schedule_env."""
    return run_script("postflight-check.sh", "--new-hub-context", "new-hub", env={**mock_env, **schedule_env})


@pytest.mark.integration
def test_postflight_passes_an_enabled_backup_schedule(mock_oc_success):
    """An unpaused BackupSchedule in phase Enabled passes section 5 (#596, unchanged)."""
    code, out = _run_postflight_with_schedule(mock_oc_success, MOCK_SCHEDULE_PHASE="Enabled")

    assert code == 0, out
    assert "✓ BackupSchedule status: Enabled" in out, out
    assert "Failed:          0" in out, out


@pytest.mark.integration
@pytest.mark.parametrize("phase", ["FailedValidation", "Failed", "Unknown", "Paused", "SomethingNew"])
def test_postflight_fails_an_unhealthy_backup_schedule_phase(mock_oc_success, phase):
    """An unpaused BackupSchedule whose phase is not Enabled, New or empty fails (#596).

    FailedValidation and Failed are upstream's "will not trigger backups" phases; Unknown means a
    Velero schedule has no phase; Paused contradicts spec.paused=false; any other value is unknown
    to this script. None proves the schedule produces backups.
    """
    message = "Velero schedules initialization failed: boom"
    code, out = _run_postflight_with_schedule(
        mock_oc_success, MOCK_SCHEDULE_PHASE=phase, MOCK_SCHEDULE_LAST_MESSAGE=message
    )

    assert code == 1, out
    assert f"✗ BackupSchedule 'schedule-acm' is in phase {phase} (expected Enabled): {message}" in out, out
    assert f"BackupSchedule status: {phase}" not in out, out
    assert "Failed:          1" in out, out
    assert "SWITCHOVER VERIFICATION PASSED" not in out, out


@pytest.mark.integration
def test_postflight_fails_an_unhealthy_backup_schedule_phase_without_message(mock_oc_success):
    """A failed phase with no status.lastMessage still fails and names the phase (#596)."""
    code, out = _run_postflight_with_schedule(mock_oc_success, MOCK_SCHEDULE_PHASE="FailedValidation")

    assert code == 1, out
    assert "✗ BackupSchedule 'schedule-acm' is in phase FailedValidation (expected Enabled)\n" in out, out
    assert "Failed:          1" in out, out


@pytest.mark.integration
def test_postflight_prints_the_schedule_message_on_one_line(mock_oc_success):
    """The controller message is flattened: no line breaks, no backslash escapes for echo -e (#596)."""
    code, out = _run_postflight_with_schedule(
        mock_oc_success, MOCK_SCHEDULE_PHASE="Failed", MOCK_SCHEDULE_LAST_MESSAGE="first line\nsecond\\tline"
    )

    assert code == 1, out
    assert "✗ BackupSchedule 'schedule-acm' is in phase Failed (expected Enabled): first line secondtline\n" in out, out


@pytest.mark.integration
def test_postflight_keeps_failing_a_backup_collision(mock_oc_success):
    """BackupCollision keeps its existing failure and resolution text (#596, unchanged)."""
    code, out = _run_postflight_with_schedule(mock_oc_success, MOCK_SCHEDULE_PHASE="BackupCollision")

    assert code == 1, out
    assert "✗ BackupSchedule in BackupCollision state (needs recreation)" in out, out
    assert "Resolution: Delete and recreate the BackupSchedule resource" in out, out
    assert "Failed:          1" in out, out


@pytest.mark.integration
@pytest.mark.parametrize(
    ("phase", "expected"),
    [
        ("New", "⚠ BackupSchedule 'schedule-acm' is in phase New: not verified (the controller has not enabled"),
        ("", "⚠ BackupSchedule 'schedule-acm' reports no status.phase: not verified (the controller has not"),
    ],
)
def test_postflight_warns_on_a_not_yet_reconciled_backup_schedule(mock_oc_success, phase, expected):
    """New and an empty phase occur briefly after creation upstream: a warning, never a pass (#596)."""
    code, out = _run_postflight_with_schedule(mock_oc_success, MOCK_SCHEDULE_PHASE=phase)

    assert code == 0, out
    assert expected in out, out
    assert "BackupSchedule status:" not in out, out
    assert "Could not read status.phase" not in out, out
    assert "Failed:          0" in out, out


@pytest.mark.integration
def test_postflight_fails_when_the_backup_schedule_phase_cannot_be_read(mock_oc_success):
    """A failed read of status.phase fails and is told apart from an empty phase (#596)."""
    code, out = _run_postflight_with_schedule(mock_oc_success, MOCK_SCHEDULE_PHASE_RC="1")

    assert code == 1, out
    assert "✗ Could not read status.phase of BackupSchedule 'schedule-acm': not verified" in out, out
    assert "reports no status.phase" not in out, out
    assert "BackupSchedule status:" not in out, out
    assert "Failed:          1" in out, out


@pytest.mark.integration
def test_postflight_keeps_failing_a_paused_backup_schedule(mock_oc_success):
    """A paused BackupSchedule fails as before; its phase is not consulted (#596, unchanged)."""
    code, out = _run_postflight_with_schedule(
        mock_oc_success, MOCK_SCHEDULE_PAUSED="true", MOCK_SCHEDULE_PHASE="FailedValidation"
    )

    assert code == 1, out
    assert "✗ BackupSchedule 'schedule-acm' is paused (should be enabled on new hub)" in out, out
    # Check 1 also fails: the mock has no Restore and the schedule is paused.
    assert "✗ No restore resources found on new hub and BackupSchedule is paused" in out, out
    assert "is in phase" not in out, out
    assert "Failed:          2" in out, out


@pytest.mark.integration
def test_postflight_prefers_newest_passive_restore(mock_oc_postflight_newest_restore):
    """Postflight should report the newest passive restore when several candidates exist."""
    code, out = run_script(
        "postflight-check.sh",
        "--new-hub-context",
        "new-hub",
        env=mock_oc_postflight_newest_restore,
    )

    assert code in (0, 1), f"Expected script execution, got {code}. Output:\n{out}"
    assert "Latest restore 'newer-passive-sync' completed successfully" in out
    assert "older-passive-sync" not in out


# ============================================================================
# Integration Tests - Failure Scenarios
# ============================================================================


@pytest.mark.integration
@pytest.mark.parametrize("method", ["passive", "full"])
def test_preflight_version_mismatch_fails(mock_oc_version_mismatch, method):
    """Test that version mismatch between hubs causes failure."""
    code, out = run_script(
        "preflight-check.sh",
        "--primary-context",
        "primary-ok",
        "--secondary-context",
        "secondary-ok",
        "--method",
        method,
        env=mock_oc_version_mismatch,
    )

    assert code == 1, f"Expected exit 1 (failure), got {code}"
    assert "VALIDATION FAILED" in out
    assert "version mismatch" in out.lower() or "2.11.0" in out


@pytest.mark.integration
@pytest.mark.parametrize("mock_oc_backup_in_progress", ["InProgress", "Queued", "ReadyToStart"], indirect=True)
def test_preflight_backup_in_progress_fails(mock_oc_backup_in_progress):
    """A Backup in any in-flight phase is waited for, then fails after the bound (#429)."""
    code, out = _run_preflight_with(mock_oc_backup_in_progress)

    assert code == 1, f"Expected exit 1 (failure), got {code}. Output:\n{out}"
    assert "VALIDATION FAILED" in out
    assert "⚠ Primary hub: Backup(s) in progress; waiting up to 2s for completion..." in out, out
    assert "✗ Primary hub: Backup(s) in progress after waiting 2s: backup-ongoing" in out, out
    # The baseline passes, so the wait's verdict is the only failure. The first LIST and two polls.
    assert "Failed:          1" in out, out
    assert _listing_calls(mock_oc_backup_in_progress) == 3


def _backup_listings(tmp_path, *listings):
    """Successive answers, one name<TAB>phase per line, for the mocked in-flight Backup LIST.

    A listing of None makes that call fail.
    """
    directory = tmp_path / "backup-listings"
    directory.mkdir()
    for call, listing in enumerate(listings, start=1):
        if listing is None:
            (directory / f"{call}.fail").touch()
        else:
            (directory / str(call)).write_text(listing, encoding="utf-8")
    return str(directory)


def _preflight_wait_env(env, tmp_path, *listings, **overrides):
    """mock_oc_success answers for a preflight wait: scripted LISTs, a 2s bound and 1s polls."""
    return {
        **env,
        "BACKUP_IN_PROGRESS_WAIT_SECONDS": "2",
        "BACKUP_IN_PROGRESS_POLL_SECONDS": "1",
        "MOCK_BACKUP_LISTINGS": _backup_listings(tmp_path, *listings),
        **overrides,
    }


def _listing_calls(env):
    return int((Path(env["MOCK_BACKUP_LISTINGS"]) / "calls").read_text(encoding="utf-8"))


def _run_preflight_with(env):
    return run_script(
        "preflight-check.sh",
        "--primary-context",
        "primary-ok",
        "--secondary-context",
        "secondary-ok",
        "--method",
        "passive",
        env=env,
    )


@pytest.mark.integration
def test_preflight_backup_named_error_is_not_read_as_a_query_failure(mock_oc_success, tmp_path):
    """A Backup named "error" that stays queued fails the wait; it is not taken for a failed query (#429)."""
    env = _preflight_wait_env(mock_oc_success, tmp_path, "error\tQueued\nbackup-ongoing\tCompleted\n")

    code, out = _run_preflight_with(env)

    assert code == 1, out
    assert "✗ Primary hub: Backup(s) in progress after waiting 2s: error" in out, out
    assert "Failed to query backup progress" not in out, out
    assert "Failed:          1" in out, out
    assert _listing_calls(env) == 3


@pytest.mark.integration
def test_preflight_wait_does_not_claim_completion_for_a_failed_backup(mock_oc_success, tmp_path):
    """A queued Backup that ends in FailedValidation is not reported as completed (#429)."""
    env = _preflight_wait_env(
        mock_oc_success,
        tmp_path,
        "backup-ongoing\tQueued\n",
        "backup-ongoing\tFailedValidation\n",
        MOCK_PRIMARY_LATEST_BACKUP="backup-ongoing",
        MOCK_PRIMARY_LATEST_BACKUP_PHASE="FailedValidation",
    )

    code, out = _run_preflight_with(env)

    assert code == 1, out
    assert "✓ Primary hub: No Backup remains in progress after 1s" in out, out
    assert "Backups completed within" not in out, out
    assert "✗ Primary hub: Latest backup 'backup-ongoing' in unexpected state: FailedValidation" in out, out
    assert "Failed:          1" in out, out
    assert _listing_calls(env) == 2


@pytest.mark.integration
@pytest.mark.parametrize(
    "listings,message,calls",
    [
        ((None,), "✗ Primary hub: Failed to query backups for in-progress status", 1),
        (("backup-ongoing\tQueued\n", None), "✗ Primary hub: Failed to query backup progress during wait", 2),
    ],
    ids=["first-list", "during-wait"],
)
def test_preflight_fails_when_the_backup_progress_query_fails(mock_oc_success, tmp_path, listings, message, calls):
    """A failed in-flight Backup LIST fails preflight and is never read as an empty list (#429)."""
    env = _preflight_wait_env(mock_oc_success, tmp_path, *listings)

    code, out = _run_preflight_with(env)

    assert code == 1, out
    assert message in out, out
    assert "Error from server (ServiceUnavailable)" in out, out
    assert "No backups in progress" not in out, out
    assert "No Backup remains in progress" not in out, out
    assert "Backup(s) in progress after waiting" not in out, out
    assert "Failed:          1" in out, out
    assert _listing_calls(env) == calls


@pytest.mark.integration
@pytest.mark.parametrize("phase", ["Completed", "FailedValidation", "PartiallyFailed"])
def test_preflight_does_not_wait_for_a_backup_outside_the_in_flight_phases(mock_oc_success, tmp_path, phase):
    """Only the in-flight phases start the wait; any other phase is not in progress (#429)."""
    env = _preflight_wait_env(mock_oc_success, tmp_path, f"backup-other\t{phase}\n")

    code, out = _run_preflight_with(env)

    assert code == 0, out
    assert "✓ Primary hub: No backups in progress" in out, out
    assert "waiting up to" not in out, out
    assert "Failed:          0" in out, out
    assert _listing_calls(env) == 1


@pytest.mark.integration
def test_preflight_missing_namespace_fails():
    """Test that missing namespace causes validation failure."""
    # Without mock, oc command won't be found or will fail on context
    # This just confirms that the failure happens, not from arg parsing
    code, out = run_script(
        "preflight-check.sh",
        "--primary-context",
        "nonexistent-primary",
        "--secondary-context",
        "nonexistent-secondary",
        "--method",
        "passive",
    )

    # Will fail - either from missing oc (127) or validation (1)
    assert code != 0, "Expected failure, got success (exit 0)"
    assert code != 2, "Expected validation/runtime failure, not arg error (exit 2)"


@pytest.mark.integration
def test_postflight_missing_restore_fails():
    """Test that missing restore resource causes postflight failure."""
    # Use real env - will fail on missing context
    code, out = run_script(
        "postflight-check.sh",
        "--new-hub-context",
        "nonexistent-hub",
    )

    # Will fail - either from validation (1) or command not found (127)
    assert code != 0, "Expected failure, got success (exit 0)"
    assert code != 2, "Expected validation/runtime failure, not arg error (exit 2)"


# ============================================================================
# F2/F3: Argo CD Detection Shell Tests
# ============================================================================


def _write_argocd_test_harness(mock_bin: Path, oc_body: str) -> dict:
    """Create a test harness that sources lib-common.sh and calls check_argocd_acm_resources.

    Returns env dict with mock_bin in PATH.
    """
    oc_script = mock_bin / "oc"
    oc_script.write_text(f"#!/bin/bash\n{oc_body}\n", encoding="utf-8")
    oc_script.chmod(oc_script.stat().st_mode | stat.S_IEXEC)

    write_shared_jq_mock(mock_bin)

    # Create a test runner that sources the libs and calls the function
    runner = mock_bin / "run_argocd_check.sh"
    runner.write_text(
        f"""#!/bin/bash
set -uo pipefail
export SCRIPT_DIR="{SCRIPTS_DIR}"
source "$SCRIPT_DIR/constants.sh"
source "$SCRIPT_DIR/lib-common.sh"
CLUSTER_CLI_BIN="oc"
GITOPS_DETECTION_ENABLED=1
check_argocd_acm_resources "$1" "$2"
exit $?
""",
        encoding="utf-8",
    )
    runner.chmod(runner.stat().st_mode | stat.S_IEXEC)

    env = os.environ.copy()
    env["REAL_JQ"] = shutil.which("jq") or ""
    env["PATH"] = f"{mock_bin}:{env.get('PATH', '')}"
    return env


def _run_argocd_check(mock_bin: Path, env: dict, context: str = "test-ctx", label: str = "Test hub") -> tuple:
    """Run the argocd check harness and return (exit_code, stripped_output)."""
    proc = subprocess.run(
        [str(mock_bin / "run_argocd_check.sh"), context, label],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
        timeout=10,
    )
    return proc.returncode, strip_ansi(proc.stdout)


@pytest.mark.integration
def test_argocd_f3_forbidden_crd_access_not_reported_as_crd_not_found(tmp_path):
    """F3: Forbidden CRD access must produce an auth/RBAC warning, not 'CRD not found'."""
    mock_bin = tmp_path / "bin"
    mock_bin.mkdir()

    env = _write_argocd_test_harness(
        mock_bin,
        """case "$*" in
    *"get crd applications.argoproj.io"*)
        echo "Error from server (Forbidden): clusterroles.rbac.authorization.k8s.io is forbidden" >&2
        exit 1
        ;;
    *) exit 0 ;;
esac""",
    )

    rc, out = _run_argocd_check(mock_bin, env)
    assert rc == 0
    assert "auth/RBAC denied" in out
    assert "CRD not found" not in out


@pytest.mark.integration
def test_argocd_f3_transient_api_failure_not_reported_as_crd_not_found(tmp_path):
    """F3: Transient API failure must produce an API error warning, not 'CRD not found'."""
    mock_bin = tmp_path / "bin"
    mock_bin.mkdir()

    env = _write_argocd_test_harness(
        mock_bin,
        """case "$*" in
    *"get crd applications.argoproj.io"*)
        echo "Error from server: etcdserver: request timed out" >&2
        exit 1
        ;;
    *) exit 0 ;;
esac""",
    )

    rc, out = _run_argocd_check(mock_bin, env)
    assert rc == 0
    assert "API error" in out
    assert "CRD not found" not in out


@pytest.mark.integration
def test_argocd_f3_real_crd_absence_still_says_not_found(tmp_path):
    """F3: Genuine CRD absence must still produce the 'CRD not found' pass message."""
    mock_bin = tmp_path / "bin"
    mock_bin.mkdir()

    env = _write_argocd_test_harness(
        mock_bin,
        """case "$*" in
    *"get crd applications.argoproj.io"*)
        echo 'Error from server (NotFound): customresourcedefinitions.apiextensions.k8s.io "applications.argoproj.io" not found' >&2
        exit 1
        ;;
    *) exit 0 ;;
esac""",
    )

    rc, out = _run_argocd_check(mock_bin, env)
    assert rc == 0
    assert "CRD not found" in out


@pytest.mark.integration
def test_argocd_f2_operator_install_detects_apps_outside_instance_namespace(tmp_path):
    """F2: Operator-installed Argo CD must detect Applications living outside the instance namespace."""
    mock_bin = tmp_path / "bin"
    mock_bin.mkdir()

    # The Application lives in 'team-a' namespace, not in 'openshift-gitops' (the instance namespace)
    env = _write_argocd_test_harness(
        mock_bin,
        r"""case "$*" in
    *"get crd applications.argoproj.io"*)
        echo "NAME  CREATED AT"
        echo "applications.argoproj.io  2024-01-01"
        exit 0
        ;;
    *"get crd argocds.argoproj.io"*)
        echo "NAME  CREATED AT"
        echo "argocds.argoproj.io  2024-01-01"
        exit 0
        ;;
    *"get argocds.argoproj.io -A -o json"*)
        echo '{"items":[{"metadata":{"namespace":"openshift-gitops","name":"openshift-gitops"}}]}'
        exit 0
        ;;
    *"get applications.argoproj.io -A -o json"*)
        cat << 'EOF'
{"items":[{"metadata":{"namespace":"team-a","name":"acm-policies"},"spec":{},"status":{"resources":[{"kind":"Policy","namespace":"open-cluster-management","name":"enforce-labels"}]}}]}
EOF
        exit 0
        ;;
    *) exit 0 ;;
esac""",
    )

    rc, out = _run_argocd_check(mock_bin, env)
    assert rc == 0
    assert "ACM resources" in out
    assert "acm-policies" in out.lower() or "team-a" in out


@pytest.mark.integration
def test_argocd_app_list_forbidden_warns_not_false_clean(tmp_path):
    """CRD exists but Application list is Forbidden must warn, not report 'No Applications found'."""
    mock_bin = tmp_path / "bin"
    mock_bin.mkdir()

    # CRD check succeeds, but listing Applications is denied
    env = _write_argocd_test_harness(
        mock_bin,
        r"""case "$*" in
    *"get crd applications.argoproj.io"*)
        echo "NAME  CREATED AT"
        echo "applications.argoproj.io  2024-01-01"
        exit 0
        ;;
    *"get crd argocds.argoproj.io"*)
        exit 1
        ;;
    *"get applications.argoproj.io -A -o json"*)
        echo "Error from server (Forbidden): applications.argoproj.io is forbidden: User cannot list resource" >&2
        exit 1
        ;;
    *) exit 0 ;;
esac""",
    )

    rc, out = _run_argocd_check(mock_bin, env)
    assert rc == 0
    assert "Unable to list Argo CD Applications" in out
    assert "cannot determine GitOps risk" in out
    assert "No Argo CD Applications found" not in out


@pytest.mark.integration
def test_argocd_app_list_api_error_warns_not_false_clean(tmp_path):
    """CRD exists but Application list hits API error must warn, not report 'No Applications found'."""
    mock_bin = tmp_path / "bin"
    mock_bin.mkdir()

    # CRD check succeeds, but listing Applications gets a transient error
    env = _write_argocd_test_harness(
        mock_bin,
        r"""case "$*" in
    *"get crd applications.argoproj.io"*)
        echo "NAME  CREATED AT"
        echo "applications.argoproj.io  2024-01-01"
        exit 0
        ;;
    *"get crd argocds.argoproj.io"*)
        exit 1
        ;;
    *"get applications.argoproj.io -A -o json"*)
        echo "Error from server: etcdserver: leader changed" >&2
        exit 1
        ;;
    *) exit 0 ;;
esac""",
    )

    rc, out = _run_argocd_check(mock_bin, env)
    assert rc == 0
    assert "Unable to list Argo CD Applications" in out
    assert "cannot determine GitOps risk" in out
    assert "No Argo CD Applications found" not in out


# ============================================================================
# F4: Setup Filename Sanitization Tests
# ============================================================================


@pytest.mark.integration
class TestSetupRbacSanitization:
    """Tests for F4: sanitize_context() in setup-rbac.sh."""

    def test_sanitize_context_replaces_slashes(self, tmp_path):
        """Context names with '/' must be sanitized to '_' in filenames."""
        result = run_setup_rbac_sanitize("admin/api-ci-aws")
        assert result.returncode == 0
        assert re.fullmatch(r"admin_api-ci-aws_[0-9a-f]{8}", result.stdout.strip())

    def test_sanitize_context_replaces_colons(self, tmp_path):
        """Context names with ':' must be sanitized to '_' in filenames."""
        result = run_setup_rbac_sanitize("default/api.example.com:6443/admin")
        assert result.returncode == 0
        assert re.fullmatch(r"default_api\.example\.com_6443_admin_[0-9a-f]{8}", result.stdout.strip())

    def test_sanitize_context_preserves_safe_chars(self, tmp_path):
        """Safe characters (alphanumeric, dot, underscore, dash) must remain unchanged."""
        result = run_setup_rbac_sanitize("prod-hub.example_01")
        assert result.returncode == 0
        assert re.fullmatch(r"prod-hub\.example_01_[0-9a-f]{8}", result.stdout.strip())

    def test_sanitize_context_appends_unique_hash_for_colliding_slugs(self):
        """Distinct contexts with the same sanitized slug must still produce unique outputs."""
        slash_result = run_setup_rbac_sanitize("admin/api-ci-aws")
        colon_result = run_setup_rbac_sanitize("admin:api-ci-aws")

        assert slash_result.returncode == 0
        assert colon_result.returncode == 0
        assert slash_result.stdout.strip().startswith("admin_api-ci-aws_")
        assert colon_result.stdout.strip().startswith("admin_api-ci-aws_")
        assert slash_result.stdout.strip() != colon_result.stdout.strip()

    def test_setup_script_uses_sanitized_context_in_filenames(self):
        """setup-rbac.sh must use SANITIZED_CONTEXT, not raw CONTEXT, in output filenames."""
        content = (SCRIPTS_DIR / "setup-rbac.sh").read_text(encoding="utf-8")
        # Kubeconfig generation should use sanitized context
        assert "${SANITIZED_CONTEXT}-operator" in content
        assert "${SANITIZED_CONTEXT}-validator" in content
        # Raw CONTEXT should NOT appear in filename-building patterns
        assert "${CONTEXT}-operator.yaml" not in content
        assert "${CONTEXT}-validator.yaml" not in content

    def test_setup_script_still_uses_raw_context_for_cluster_operations(self):
        """setup-rbac.sh must still use raw CONTEXT for kubectl --context."""
        content = (SCRIPTS_DIR / "setup-rbac.sh").read_text(encoding="utf-8")
        assert '--context="$CONTEXT"' in content or "--context=$CONTEXT" in content


def _env_with_oc_override(tmp_path: Path, base_env: dict, override_case: str) -> dict:
    """Wrap the mock_oc_success binary to override specific oc calls in a test."""
    orig_oc = tmp_path / "bin" / "oc"
    override_bin = tmp_path / "override_bin"
    override_bin.mkdir(exist_ok=True)
    wrapper = override_bin / "oc"
    wrapper.write_text(
        f"""#!/bin/bash
case "$*" in
{override_case}
esac
exec "{orig_oc}" "$@"
""",
        encoding="utf-8",
    )
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
    env = dict(base_env)
    env["PATH"] = f"{override_bin}:{env['PATH']}"
    return env


@pytest.fixture
def mock_postflight_hubs(tmp_path, mock_oc_success):
    """Healthy new hub and an old hub with a paused schedule and no active observability pods."""
    env = _env_with_oc_override(
        tmp_path,
        mock_oc_success,
        r"""    "--context=old-hub get "*)
        resource=${3%%.*}
        read_id=$resource
        if [[ $resource == pods ]]; then
            case "$*" in
                *name=thanos-compact*) read_id=compactor ;;
                *name=observatorium-api*) read_id=observatorium-api ;;
                *)
                    calls=$(cat "$MOCK_POD_CALLS" 2>/dev/null || echo 0)
                    read_id=pod-fallback-$((calls + 1))
                    echo "$((calls + 1))" > "$MOCK_POD_CALLS"
                    ;;
            esac
        fi
        if [[ "$read_id" == "${MOCK_OLD_READ_ERROR:-}" ]]; then
            echo "Error from server (Forbidden): $read_id read denied" >&2
            exit 1
        fi
        case "$resource $*" in
            "managedcluster "*"-o json")
                echo '{"items":[{"metadata":{"name":"cluster1"},"status":{"conditions":[{"type":"ManagedClusterConditionAvailable","status":"Unknown"}]}}]}'
                ;;
            "managedcluster "*) echo "cluster1 Unknown" ;;
            "backupschedule "*"-o json")
                printf '{"items":[{"metadata":{"name":"schedule-old"},"spec":{"paused":%s}}]}\n' "${MOCK_OLD_PAUSED:-true}"
                ;;
            "backupschedule "*"spec.paused"*) echo "${MOCK_OLD_PAUSED:-true}" ;;
            "backupschedule "*) echo schedule-old ;;
            "namespace "*"open-cluster-management-observability"*)
                if [[ -z "${MOCK_OLD_NO_OBSERVABILITY:-}" ]]; then
                    echo 'namespace/open-cluster-management-observability'
                fi
                ;;
            "multiclusterobservability "*)
                if [[ -z "${MOCK_OLD_NO_MCO:-}" ]]; then
                    echo '{"metadata":{"name":"observability"}}'
                elif [[ "$*" != *"--ignore-not-found"* ]]; then
                    echo "Error from server (NotFound): observability not found" >&2
                    exit 1
                fi
                ;;
            "restore "*"-o json") echo '{"items":[]}' ;;
            "multiclusterhub "*"-o name"|"multiclusterhub "*"--no-headers")
                if [[ -z "${MOCK_OLD_DECOMMISSIONED:-}" ]]; then
                    echo 'multiclusterhub.operator.open-cluster-management.io/multiclusterhub'
                fi
                ;;
            "pods "*)
                if [[ "$read_id" == compactor && -n "${MOCK_OLD_OBS_ACTIVE:-}" ]]; then
                    echo 'thanos-compact-1 Pending'
                fi
                ;;
        esac
        exit 0
        ;;""",
    )
    env["MOCK_POD_CALLS"] = str(tmp_path / "pod-calls")
    return env


def _postflight_compare(env, **overrides):
    return run_script(
        "postflight-check.sh",
        "--new-hub-context",
        "new-hub",
        "--old-hub-context",
        "old-hub",
        env={**env, **overrides},
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    "decommissioned,expected",
    [("", "ACM still installed"), ("1", "ACM has been decommissioned")],
    ids=["installed", "empty-multiclusterhub-list"],
)
def test_postflight_with_optional_old_hub(mock_postflight_hubs, decommissioned, expected):
    """The old-hub comparison passes when the fixture proves the old hub is safe."""
    code, out = _postflight_compare(mock_postflight_hubs, MOCK_OLD_DECOMMISSIONED=decommissioned)

    assert code == 0, out
    assert "7. Comparing with Old Hub" in out
    assert "Old hub BackupSchedule is paused (expected)" in out
    assert "scaled to 0 (expected)" in out
    assert f"Old hub: {expected}" in out
    assert "SWITCHOVER VERIFICATION PASSED" in out


@pytest.mark.integration
@pytest.mark.parametrize(
    "read_id,resource,misleading_line",
    [
        ("managedcluster", "ManagedClusters", "on old hub show as Unknown/Unavailable"),
        ("backupschedule", "BackupSchedules", "Old hub BackupSchedule is paused"),
        ("namespace", "Observability namespace", "scaled to 0 (expected)"),
        ("multiclusterobservability", "MultiClusterObservability", "CR not present (expected)"),
        ("compactor", "Thanos compactor pods", "scaled to 0 (expected)"),
        ("observatorium-api", "observatorium-api pods", "scaled to 0 (expected)"),
        ("pod-fallback-1", "Thanos compactor pods", "scaled to 0 (expected)"),
        ("pod-fallback-2", "observatorium-api pods", "scaled to 0 (expected)"),
        ("restore", "Restores", "Old hub has no restore configured"),
        ("multiclusterhub", "MultiClusterHubs", "ACM has been decommissioned"),
    ],
)
def test_postflight_fails_each_unreadable_old_hub_resource(mock_postflight_hubs, read_id, resource, misleading_line):
    """A single old-hub read error is enough to fail an otherwise passing comparison."""
    code, out = _postflight_compare(mock_postflight_hubs, MOCK_OLD_READ_ERROR=read_id)

    assert code == 1, out
    assert f"✗ Old hub: Could not read {resource}" in out
    assert f"Error from server (Forbidden): {read_id} read denied" in out
    assert misleading_line not in out
    assert "Failed:          1" in out
    assert "✗ VERIFICATION FAILED" in out


@pytest.mark.integration
def test_postflight_fails_for_unpaused_old_hub_schedule(mock_postflight_hubs):
    code, out = _postflight_compare(mock_postflight_hubs, MOCK_OLD_PAUSED="false")

    assert code == 1, out
    assert "✗ Old hub BackupSchedule" in out
    assert "is not paused" in out
    assert "Failed:          1" in out


@pytest.mark.integration
def test_postflight_fails_for_active_old_hub_observability(mock_postflight_hubs):
    code, out = _postflight_compare(mock_postflight_hubs, MOCK_OLD_OBS_ACTIVE="1")

    assert code == 1, out
    assert "✗ Old hub: MultiClusterObservability is still active (thanos-compact=1, observatorium-api=0)" in out
    assert "scaled to 0 (expected)" not in out
    assert "Failed:          1" in out


@pytest.mark.integration
@pytest.mark.parametrize("missing", ["namespace", "MCO"])
def test_postflight_passes_when_old_hub_observability_is_absent(mock_postflight_hubs, missing):
    env = (
        {"MOCK_OLD_NO_OBSERVABILITY": "1", "MOCK_OLD_READ_ERROR": "multiclusterobservability"}
        if missing == "namespace"
        else {"MOCK_OLD_NO_MCO": "1"}
    )
    code, out = _postflight_compare(mock_postflight_hubs, **env)

    assert code == 0, out
    if missing == "MCO":
        assert "MultiClusterObservability CR not present (expected)" in out
    assert "scaled to 0 (expected)" not in out


@pytest.mark.integration
def test_postflight_reports_failed_new_hub_annotation_read(tmp_path, mock_oc_success):
    env = _env_with_oc_override(
        tmp_path,
        mock_oc_success,
        r"""    "--context=new-hub get managedcluster.cluster.open-cluster-management.io -o json")
        calls=$(cat "$MOCK_MC_CALLS" 2>/dev/null || echo 0)
        echo "$((calls + 1))" > "$MOCK_MC_CALLS"
        if [[ "$calls" -eq 2 ]]; then
            echo "Error from server (Timeout): managedcluster annotation read timed out" >&2
            exit 1
        fi
        ;;""",
    )
    env["MOCK_MC_CALLS"] = str(tmp_path / "mc-calls")
    code, out = run_script("postflight-check.sh", "--new-hub-context", "new-hub", env=env)

    assert code == 1, out
    assert "✗ New hub: Could not read ManagedClusters for disable-auto-import annotations" in out
    assert "Error from server (Timeout): managedcluster annotation read timed out" in out
    assert "No clusters have disable-auto-import annotation" not in out
    assert "Failed:          1" in out


@pytest.mark.integration
def test_postflight_flags_accepted_managedcluster_waiting_to_join(tmp_path, mock_oc_success):
    pending = {
        "metadata": {"name": "cluster1"},
        "status": {"conditions": [{"type": "HubAcceptedManagedCluster", "status": "True"}]},
    }
    joined = {
        "metadata": {"name": "cluster2"},
        "status": {
            "conditions": [
                {"type": "HubAcceptedManagedCluster", "status": "True"},
                {"type": "ManagedClusterJoined", "status": "True"},
                {"type": "ManagedClusterConditionAvailable", "status": "True"},
            ]
        },
    }
    env = _env_with_oc_override(
        tmp_path,
        mock_oc_success,
        f"""    "--context=new-hub get managedcluster.cluster.open-cluster-management.io -o json")
        echo '{json.dumps({"items": [pending, joined]})}'
        exit 0
        ;;""",
    )
    code, out = run_script("postflight-check.sh", "--new-hub-context", "new-hub", env=env)

    assert code == 1, out  # The same cluster also fails the availability check.
    assert "⚠ 1 cluster(s) accepted by the hub but waiting to join" in out
    assert "No clusters stuck in Pending Import" not in out


@pytest.mark.integration
def test_postflight_attributes_restore_cleanup_to_finalization(mock_oc_success):
    code, out = run_script("postflight-check.sh", "--new-hub-context", "new-hub", env=mock_oc_success)

    assert code == 0, out
    assert "Finalization removes switchover Restore objects before enabling BackupSchedule" in out
    assert "OADP deletes Restore objects" not in out


@pytest.mark.integration
def test_postflight_checks_backup_age_when_phase_is_empty(mock_oc_success):
    code, out = run_script(
        "postflight-check.sh",
        "--new-hub-context",
        "new-hub",
        env={**mock_oc_success, "MOCK_LATEST_BACKUP_PHASE": "", "MOCK_LATEST_BACKUP_TIME": "2024-11-24T10:00:00Z"},
    )

    assert code == 1, out
    assert "✗ Latest backup: 'backup-3' failed or in unexpected state: (phase missing)" in out
    assert "✗ Latest backup is older than 10 minutes" in out
    assert "Failed:          2" in out


@pytest.mark.integration
class TestValidationFailClosedAndMergedContexts:
    """Regression tests for #472 (fail-closed script checks) and #473 (:6443 contexts)."""

    def test_preflight_check11_fails_closed_on_clusterdeployment_api_error(self, tmp_path, mock_oc_success):
        """Preflight Check 11 must fail on API/RBAC errors instead of reporting no ClusterDeployments."""
        env = _env_with_oc_override(
            tmp_path,
            mock_oc_success,
            """    "--context=primary-ok get clusterdeployment.hive.openshift.io --all-namespaces -o json")
        echo "Error from server (Forbidden): clusterdeployments.hive.openshift.io is forbidden" >&2
        exit 1
        ;;""",
        )
        code, out = run_script(
            "preflight-check.sh",
            "--primary-context",
            "primary-ok",
            "--secondary-context",
            "secondary-ok",
            "--method",
            "passive",
            env=env,
        )
        assert code == 1, f"Expected preflight failure on Check 11 error, got {code}. Output:\n{out}"
        assert "Failed to query ClusterDeployments" in out
        assert "Forbidden" in out
        assert "No ClusterDeployments found" not in out

    def test_preflight_check11_fails_closed_on_malformed_json(self, tmp_path, mock_oc_success):
        """Preflight Check 11 must fail when ClusterDeployment query returns malformed JSON."""
        env = _env_with_oc_override(
            tmp_path,
            mock_oc_success,
            """    "--context=primary-ok get clusterdeployment.hive.openshift.io --all-namespaces -o json")
        echo "not-valid-json"
        exit 0
        ;;""",
        )
        code, out = run_script(
            "preflight-check.sh",
            "--primary-context",
            "primary-ok",
            "--secondary-context",
            "secondary-ok",
            "--method",
            "passive",
            env=env,
        )
        assert code == 1, f"Expected preflight failure on malformed JSON, got {code}. Output:\n{out}"
        assert "Failed to parse ClusterDeployments JSON response" in out

    @pytest.mark.parametrize(
        "err_lines",
        [
            "echo 'error: the server doesn'\\''t have a resource type \"clusterdeployment\"' >&2",
            'echo \'error: no matches for kind "ClusterDeployment" in version "hive.openshift.io/v1"\' >&2',
        ],
        ids=["resource-type-absent", "no-matches-hive-v1"],
    )
    def test_preflight_check11_passes_when_hive_crd_absent(self, tmp_path, mock_oc_success, err_lines):
        """Preflight Check 11 passes only when oc reports the Hive ClusterDeployment CRD is absent."""
        env = _env_with_oc_override(
            tmp_path,
            mock_oc_success,
            f"""    "--context=primary-ok get clusterdeployment.hive.openshift.io --all-namespaces -o json")
        {err_lines}
        exit 1
        ;;""",
        )
        code, out = run_script(
            "preflight-check.sh",
            "--primary-context",
            "primary-ok",
            "--secondary-context",
            "secondary-ok",
            "--method",
            "passive",
            env=env,
        )
        assert code == 0, f"Expected preflight pass when Hive CRD absent, got {code}. Output:\n{out}"
        assert "Hive ClusterDeployment CRD not found" in out

    @pytest.mark.parametrize(
        "err_lines",
        [
            (
                'echo "Error from server (Forbidden): clusterdeployments.hive.openshift.io is forbidden" >&2\n'
                "        echo 'error: the server doesn'\\''t have a resource type \"clusterdeployment\"' >&2"
            ),
            'echo \'error: no matches for kind "Other" in version "example.com/v1"\' >&2',
        ],
        ids=["mixed-forbidden-and-missing", "unrelated-kind"],
    )
    def test_preflight_check11_fails_closed_on_ambiguous_or_unrelated_errors(
        self, tmp_path, mock_oc_success, err_lines
    ):
        """Preflight Check 11 must reject mixed RBAC/missing stderr and unrelated kind errors."""
        env = _env_with_oc_override(
            tmp_path,
            mock_oc_success,
            f"""    "--context=primary-ok get clusterdeployment.hive.openshift.io --all-namespaces -o json")
        {err_lines}
        exit 1
        ;;""",
        )
        code, out = run_script(
            "preflight-check.sh",
            "--primary-context",
            "primary-ok",
            "--secondary-context",
            "secondary-ok",
            "--method",
            "passive",
            env=env,
        )
        assert code == 1, f"Expected preflight failure on Check 11 error, got {code}. Output:\n{out}"
        assert "Failed to query ClusterDeployments" in out
        assert "Hive ClusterDeployment CRD not found" not in out

    def test_preflight_check11_fails_closed_on_non_object_items(self, tmp_path, mock_oc_success):
        """Preflight Check 11 must fail cleanly to summary when .items contains non-objects."""
        env = _env_with_oc_override(
            tmp_path,
            mock_oc_success,
            """    "--context=primary-ok get clusterdeployment.hive.openshift.io --all-namespaces -o json")
        echo '{"items":["x"]}'
        exit 0
        ;;""",
        )
        code, out = run_script(
            "preflight-check.sh",
            "--primary-context",
            "primary-ok",
            "--secondary-context",
            "secondary-ok",
            "--method",
            "passive",
            env=env,
        )
        assert code == 1, f"Expected preflight failure on non-object .items[], got {code}. Output:\n{out}"
        assert "Failed to parse ClusterDeployments JSON response" in out
        assert "Total Checks:" in out

    @staticmethod
    def _with_jq16_empty_exit0(tmp_path, env):
        """Wrap mock jq to mirror jq 1.6 exiting 0 with empty stdout on empty/whitespace input."""
        inner_jq = shutil.which("jq", path=env["PATH"])
        assert inner_jq, "Expected jq binary on test PATH"
        jq16_bin = tmp_path / "jq16_bin"
        jq16_bin.mkdir()
        jq16_wrapper = jq16_bin / "jq"
        jq16_wrapper.write_text(
            f"""#!/bin/bash
INPUT=$(cat)
if [[ -z "${{INPUT//[[:space:]]/}}" ]]; then
    exit 0
fi
printf '%s' "$INPUT" | "{inner_jq}" "$@"
""",
            encoding="utf-8",
        )
        jq16_wrapper.chmod(0o755)
        env["PATH"] = f"{jq16_bin}:{env['PATH']}"
        return env

    @pytest.mark.parametrize("payload_cmd", [":", "printf '   \\n'"], ids=["empty", "whitespace"])
    @pytest.mark.parametrize("emulate_jq16", [False, True], ids=["default-jq", "jq16-empty-exit-0"])
    def test_preflight_check11_fails_closed_on_empty_stdout(self, tmp_path, mock_oc_success, payload_cmd, emulate_jq16):
        """Preflight Check 11 must fail closed on empty/whitespace oc stdout even with jq 1.6 exit-0 behavior."""
        env = _env_with_oc_override(
            tmp_path,
            mock_oc_success,
            f"""    "--context=primary-ok get clusterdeployment.hive.openshift.io --all-namespaces -o json")
        {payload_cmd}
        exit 0
        ;;""",
        )
        if emulate_jq16:
            self._with_jq16_empty_exit0(tmp_path, env)

        code, out = run_script(
            "preflight-check.sh",
            "--primary-context",
            "primary-ok",
            "--secondary-context",
            "secondary-ok",
            "--method",
            "passive",
            env=env,
        )
        assert code == 1, f"Expected preflight failure on empty ClusterDeployments stdout, got {code}. Output:\n{out}"
        assert "Failed to parse ClusterDeployments JSON response" in out
        assert "No ClusterDeployments found" not in out

    @pytest.mark.parametrize("payload_cmd", [":", "printf '   \\n'"], ids=["empty", "whitespace"])
    @pytest.mark.parametrize("emulate_jq16", [False, True], ids=["default-jq", "jq16-empty-exit-0"])
    def test_postflight_check1_fails_closed_on_empty_backupschedule_stdout(
        self, tmp_path, mock_oc_success, payload_cmd, emulate_jq16
    ):
        """Postflight Check 1 must fail closed on empty/whitespace BackupSchedule stdout even with jq 1.6."""
        env = _env_with_oc_override(
            tmp_path,
            mock_oc_success,
            f"""    "--context=new-hub get restore.cluster.open-cluster-management.io"*"-o json")
        echo '{{"items":[]}}'
        exit 0
        ;;
    "--context=new-hub get restore.cluster.open-cluster-management.io"*)
        exit 0
        ;;
    "--context=new-hub get backupschedule.cluster.open-cluster-management.io -n open-cluster-management-backup -o json")
        {payload_cmd}
        exit 0
        ;;""",
        )
        if emulate_jq16:
            self._with_jq16_empty_exit0(tmp_path, env)

        code, out = run_script(
            "postflight-check.sh",
            "--new-hub-context",
            "new-hub",
            env=env,
        )
        assert code == 1, f"Expected postflight failure on empty BackupSchedule stdout, got {code}. Output:\n{out}"
        assert "invalid JSON response" in out
        assert "No restore objects found (expected:" not in out

    @pytest.mark.parametrize(
        ("bs_branch", "expected_msg"),
        [
            (
                'echo "Error from server (Forbidden): backupschedules is forbidden" >&2; exit 1',
                "failed to query BackupSchedule",
            ),
            (
                "echo '{\"items\":[]}'; exit 0",
                "No restore resources or BackupSchedule found on new hub",
            ),
            (
                'echo \'{"items":[{"metadata":{"name":"schedule-acm"},"spec":{"paused":true}}]}\'; exit 0',
                "BackupSchedule is paused",
            ),
            (
                "echo '{\"items\":[{}]}'; exit 0",
                "invalid BackupSchedule spec or spec.paused value",
            ),
            (
                'echo \'{"items":[{"spec":null}]}\'; exit 0',
                "invalid BackupSchedule spec or spec.paused value",
            ),
            (
                'echo \'{"items":[{"spec":{"paused":null}}]}\'; exit 0',
                "invalid BackupSchedule spec or spec.paused value",
            ),
            (
                'echo \'{"items":[{"metadata":{"name":"schedule-acm"},"spec":{"paused":"false"}}]}\'; exit 0',
                "invalid BackupSchedule spec or spec.paused value",
            ),
            (
                'echo \'{"items":[{"metadata":{"name":"schedule-acm"},"spec":{"paused":"yes"}}]}\'; exit 0',
                "invalid BackupSchedule spec or spec.paused value",
            ),
            (
                "echo '{\"items\":[null]}'; exit 0",
                "invalid BackupSchedule spec or spec.paused value",
            ),
        ],
        ids=[
            "api-error",
            "missing-schedule",
            "paused-schedule",
            "missing-spec",
            "null-spec",
            "null-paused",
            "string-false-paused",
            "invalid-paused",
            "null-item",
        ],
    )
    def test_postflight_check1_fails_closed_when_no_restores_and_backupschedule_unhealthy(
        self, tmp_path, mock_oc_success, bs_branch, expected_msg
    ):
        """Postflight Check 1 must fail closed instead of false-PASS when restores are absent."""
        env = _env_with_oc_override(
            tmp_path,
            mock_oc_success,
            f"""    "--context=new-hub get restore.cluster.open-cluster-management.io"*"-o json")
        echo '{{"items":[]}}'
        exit 0
        ;;
    "--context=new-hub get restore.cluster.open-cluster-management.io"*)
        exit 0
        ;;
    "--context=new-hub get backupschedule.cluster.open-cluster-management.io -n open-cluster-management-backup -o json")
        {bs_branch}
        ;;""",
        )
        code, out = run_script(
            "postflight-check.sh",
            "--new-hub-context",
            "new-hub",
            env=env,
        )
        assert code == 1, f"Expected postflight failure ({expected_msg}), got {code}. Output:\n{out}"
        assert expected_msg in out
        assert "No restore objects found (expected:" not in out

    @pytest.mark.parametrize(
        "bs_json",
        [
            '{"items":[{"metadata":{"name":"schedule-acm"},"spec":{"paused":false,"veleroSchedule":"0 */4 * * *"}}]}',
            '{"items":[{"metadata":{"name":"schedule-acm"},"spec":{"veleroSchedule":"0 */4 * * *"}}]}',
        ],
        ids=["paused-false", "paused-omitted"],
    )
    def test_postflight_check1_passes_when_no_restores_and_backupschedule_active(
        self, tmp_path, mock_oc_success, bs_json
    ):
        """Postflight Check 1 reports expected cleanup PASS when BackupSchedule is active."""
        env = _env_with_oc_override(
            tmp_path,
            mock_oc_success,
            f"""    "--context=new-hub get restore.cluster.open-cluster-management.io"*"-o json")
        echo '{{"items":[]}}'
        exit 0
        ;;
    "--context=new-hub get restore.cluster.open-cluster-management.io"*)
        exit 0
        ;;
    "--context=new-hub get backupschedule.cluster.open-cluster-management.io -n open-cluster-management-backup -o json")
        echo '{bs_json}'
        exit 0
        ;;
    "--context=new-hub get backupschedule.cluster.open-cluster-management.io --no-headers")
        echo ""
        exit 0
        ;;""",
        )
        code, out = run_script(
            "postflight-check.sh",
            "--new-hub-context",
            "new-hub",
            env=env,
        )
        assert code == 0, f"Expected postflight pass, got {code}. Output:\n{out}"
        assert "Failed:          0" in out
        assert "No restore objects found (expected: BackupSchedule is enabled" in out

    def test_generate_merged_kubeconfig_preserves_openshift_port_colons(self, tmp_path):
        """#473: OpenShift contexts with :6443 and :admin must not be truncated by %%:*."""
        mock_bin = tmp_path / "bin"
        mock_bin.mkdir()
        call_log = tmp_path / "kubectl_calls.log"
        out_file = tmp_path / "merged.yaml"
        ctx = "default/api-cluster:6443/kube:admin"

        kubectl_script = mock_bin / "kubectl"
        kubectl_script.write_text(
            f"""#!/bin/bash
printf '%s\\n' "$*" >> "{call_log}"
case "$*" in
    *"get serviceaccount"*)
        exit 0
        ;;
    *"--minify"*".clusters[0].name"*)
        echo "api-cluster"
        exit 0
        ;;
    *"config view"*".contexts[?(@.name=="*)
        if [[ "$*" == *"@.name=='{ctx}'"* ]]; then
            echo "api-cluster"
            exit 0
        fi
        exit 1
        ;;
    *"config view"*".clusters[?(@.name=='api-cluster')].cluster.server"*)
        echo "https://api.example.com:6443"
        exit 0
        ;;
    *"config view"*".clusters[?(@.name=='api-cluster')].cluster.certificate-authority-data"*)
        echo "Y2EtZGF0YQ=="
        exit 0
        ;;
    *"create token"*)
        echo "fake-sa-token"
        exit 0
        ;;
    *"config view -o jsonpath="*".clusters[0].name"*)
        echo "api-cluster"
        exit 0
        ;;
    *"config view --merge --flatten"*)
        printf 'apiVersion: v1\\nkind: Config\\ncontexts:\\n- name: %s\\n' "{ctx}"
        exit 0
        ;;
    *"config get-contexts -o name"*)
        echo "{ctx}"
        exit 0
        ;;
esac
echo "Unexpected kubectl call: $*" >&2
exit 1
""",
            encoding="utf-8",
        )
        kubectl_script.chmod(kubectl_script.stat().st_mode | stat.S_IEXEC)

        env = os.environ.copy()
        env["PATH"] = f"{mock_bin}:{env.get('PATH', '')}"

        code, out = run_script(
            "generate-merged-kubeconfig.sh",
            "--output",
            str(out_file),
            f"{ctx}:operator",
            env=env,
        )

        assert code == 0, f"Expected exit 0 for OpenShift context with colons, got {code}. Output:\n{out}"
        assert out_file.exists()
        logged_calls = call_log.read_text(encoding="utf-8")
        assert f"--context={ctx} get serviceaccount" in logged_calls
        assert f"--context={ctx} create token" in logged_calls
        assert f"@.name=='{ctx}'" in logged_calls
        assert "--context=default/api-cluster " not in logged_calls

    def test_generate_merged_kubeconfig_rejects_empty_context_with_colon_role(self, tmp_path):
        """Empty context before :role (e.g. ':operator') must be rejected."""
        mock_bin = tmp_path / "bin"
        mock_bin.mkdir()
        (mock_bin / "kubectl").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        (mock_bin / "kubectl").chmod(0o755)
        env = os.environ.copy()
        env["PATH"] = f"{mock_bin}:{env.get('PATH', '')}"

        code, out = run_script(
            "generate-merged-kubeconfig.sh",
            "--output",
            str(tmp_path / "merged.yaml"),
            ":operator",
            env=env,
        )
        assert code == 1
        assert "context name cannot be empty" in out

    def test_generate_merged_kubeconfig_avoids_temp_path_and_cluster_collisions(self, tmp_path):
        """Distinct contexts normalizing identically must get unique staging files and cluster names."""
        mock_bin = tmp_path / "bin"
        mock_bin.mkdir()
        merge_kubeconfig_log = tmp_path / "merge_kubeconfig.txt"
        staged_dump = tmp_path / "staged_configs.json"
        out_file = tmp_path / "merged.yaml"

        kubectl_script = mock_bin / "kubectl"
        kubectl_script.write_text(
            f"""#!/bin/bash
case "$*" in
    *"get serviceaccount"*)
        exit 0
        ;;
    *"config view"*".contexts[?(@.name=='prod:6443')]"*)
        echo "cluster-a"
        exit 0
        ;;
    *"config view"*".contexts[?(@.name=='prod_6443')]"*)
        echo "cluster-b"
        exit 0
        ;;
    *"config view"*".clusters[?(@.name=='cluster-a')].cluster.server"*)
        echo "https://a.example.com:6443"
        exit 0
        ;;
    *"config view"*".clusters[?(@.name=='cluster-b')].cluster.server"*)
        echo "https://b.example.com:6443"
        exit 0
        ;;
    *"config view"*".cluster.certificate-authority-data"*)
        echo "Y2EtZGF0YQ=="
        exit 0
        ;;
    *"create token"*)
        echo "fake-sa-token"
        exit 0
        ;;
    *"config view -o jsonpath="*".clusters[0].name"*)
        "{sys.executable}" -c 'import os, yaml; d = yaml.safe_load(open(os.environ["KUBECONFIG"])); print(d["clusters"][0]["name"])'
        exit 0
        ;;
    *"config view --merge --flatten"*)
        printf '%s' "$KUBECONFIG" > "{merge_kubeconfig_log}"
        "{sys.executable}" -c 'import json, os, yaml; files = [yaml.safe_load(open(p)) for p in os.environ["KUBECONFIG"].split(":") if p]; open("{staged_dump}", "w").write(json.dumps(files))'
        printf 'apiVersion: v1\\nkind: Config\\ncontexts:\\n- name: prod:6443\\n- name: prod_6443\\n'
        exit 0
        ;;
    *"config get-contexts -o name"*)
        printf 'prod:6443\\nprod_6443\\n'
        exit 0
        ;;
esac
echo "Unexpected kubectl call: $*" >&2
exit 1
""",
            encoding="utf-8",
        )
        kubectl_script.chmod(kubectl_script.stat().st_mode | stat.S_IEXEC)

        env = os.environ.copy()
        env["PATH"] = f"{mock_bin}:{env.get('PATH', '')}"

        code, out = run_script(
            "generate-merged-kubeconfig.sh",
            "--output",
            str(out_file),
            "prod:6443:operator,prod_6443:operator",
            env=env,
        )

        assert code == 0, f"Expected exit 0, got {code}. Output:\n{out}"
        merge_paths = merge_kubeconfig_log.read_text(encoding="utf-8").split(":")
        assert len(merge_paths) == 2
        assert len(set(merge_paths)) == 2
        assert merge_paths[0].endswith("/1-prod_6443-operator.yaml")
        assert merge_paths[1].endswith("/2-prod_6443-operator.yaml")

        staged = json.loads(staged_dump.read_text(encoding="utf-8"))
        assert len(staged) == 2
        assert [cfg["contexts"][0]["name"] for cfg in staged] == [
            "prod:6443-operator@cluster-a",
            "prod_6443-operator@cluster-b",
        ]
        assert [cfg["contexts"][0]["context"]["user"] for cfg in staged] == [
            "prod:6443-operator",
            "prod_6443-operator",
        ]
        assert [cfg["clusters"][0]["name"] for cfg in staged] == ["1-prod_6443-cluster", "2-prod_6443-cluster"]
        assert [cfg["contexts"][0]["context"]["cluster"] for cfg in staged] == [
            "1-prod_6443-cluster",
            "2-prod_6443-cluster",
        ]
        assert [cfg["clusters"][0]["cluster"]["server"] for cfg in staged] == [
            "https://a.example.com:6443",
            "https://b.example.com:6443",
        ]


class TestSetupRbacImportSecretReadExtension:
    """#628: setup-rbac.sh applies the opt-in import Secret read extension only when asked."""

    @staticmethod
    def _run(tmp_path, *extra):
        mock_bin = tmp_path / "bin"
        mock_bin.mkdir()
        calls = tmp_path / "kubectl.log"
        kubectl = mock_bin / "kubectl"
        kubectl.write_text(f'#!/bin/bash\nprintf "%s\\n" "$*" >> {calls}\nexit 0\n', encoding="utf-8")
        kubectl.chmod(0o755)
        admin = tmp_path / "admin.kubeconfig"
        admin.write_text("apiVersion: v1\nkind: Config\n", encoding="utf-8")
        code, output = run_script(
            "setup-rbac.sh",
            "--admin-kubeconfig",
            str(admin),
            "--context",
            "hub",
            "--skip-kubeconfig",
            *extra,
            env={"PATH": f"{mock_bin}:{os.environ.get('PATH', '')}"},
        )
        applied = calls.read_text(encoding="utf-8") if calls.exists() else ""
        return code, output, applied

    def test_flag_applies_both_extension_manifests(self, tmp_path):
        code, output, applied = self._run(tmp_path, "--role", "both", "--include-import-secret-read")

        assert code == 0, output
        extension = REPO_ROOT / "deploy" / "rbac" / "extensions" / "import-secret-read"
        assert f"apply -f {extension / 'clusterrole.yaml'}" in applied
        assert f"apply -f {extension / 'clusterrolebinding.yaml'}" in applied
        assert "Include import Secret read RBAC: true" in output

    def test_default_applies_no_extension(self, tmp_path):
        code, output, applied = self._run(tmp_path, "--role", "both")

        assert code == 0, output
        assert "import-secret-read" not in applied
        assert "Include import Secret read RBAC: false" in output

    def test_validator_role_is_refused_before_any_call(self, tmp_path):
        code, output, applied = self._run(tmp_path, "--role", "validator", "--include-import-secret-read")

        assert code == 1
        assert "--include-import-secret-read requires --role operator or --role both" in output
        assert applied == ""

    @pytest.mark.parametrize("status", ["absent", "present"])
    def test_extension_and_its_validation_do_not_depend_on_observability(
        self, tmp_path, monkeypatch, fake_bootstrap_client, status
    ):
        """With #631, a hub without Observability skips only its Roles; the extension still applies."""
        monkeypatch.setenv("FAKE_OBSERVABILITY_STATUS", status)
        config = tmp_path / "admin.yaml"
        config.touch()
        code, output = run_script(
            "setup-rbac.sh",
            "--admin-kubeconfig",
            str(config),
            "--context",
            "fixture-hub",
            "--output-dir",
            str(tmp_path / "kubeconfigs"),
            "--role",
            "operator",
            "--include-import-secret-read",
        )

        assert code == 0, output
        applied_log, validation_log = fake_bootstrap_client
        applied = [tuple(json.loads(line)) for line in applied_log.read_text(encoding="utf-8").splitlines()]
        assert [obj for obj in applied if obj[2] == "acm-switchover-import-secret-read"] == [
            ("ClusterRole", "", "acm-switchover-import-secret-read"),
            ("ClusterRoleBinding", "", "acm-switchover-import-secret-read"),
        ]
        assert any(obj[1] == OBSERVABILITY_NAMESPACE for obj in applied) is (status == "present")
        expected_check = ["--role", "operator", "--include-import-secret-read"]
        if status == "absent":
            expected_check.append("--skip-observability")
        checks = [json.loads(line) for line in validation_log.read_text(encoding="utf-8").splitlines()]
        assert checks == [expected_check]
