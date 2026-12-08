"""Static guardrails for the container bootstrap supply chain."""

import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import acm_switchover
from lib.validation import InputValidator

REPO_ROOT = Path(__file__).resolve().parents[1]
CONTAINERFILE = REPO_ROOT / "container-bootstrap" / "Containerfile"
CONTAINER_GUIDE = REPO_ROOT / "docs" / "getting-started" / "container.md"
CONTAINER_BUILD_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "container-build.yml"
DOCKERIGNORE = REPO_ROOT / ".dockerignore"
CONTAINERIGNORE = REPO_ROOT / ".containerignore"


def _containerfile() -> str:
    return CONTAINERFILE.read_text(encoding="utf-8")


def _section(content: str, start: str, end: str) -> str:
    if start not in content or end not in content:
        raise ValueError(f"Section markers '{start}' or '{end}' not found in content")
    return content.split(start, 1)[1].split(end, 1)[0]


def test_container_base_images_are_digest_pinned():
    """Every image source must include an immutable digest."""
    from_lines = [line.strip() for line in _containerfile().splitlines() if line.startswith("FROM ")]

    assert from_lines, "Containerfile must declare at least one base image"
    for line in from_lines:
        parts = line.split()
        image_parts = [part for part in parts[1:] if not part.startswith("--")]
        assert image_parts, f"Could not find image name in FROM line: {line}"
        image = image_parts[0]
        assert "@sha256:" in image, f"Base image is not digest-pinned: {line}"
        assert ":latest" not in image, f"Base image still uses a mutable latest tag: {line}"


def test_openshift_client_default_tracks_supported_stream_with_mirror_checksum():
    """The bundled OpenShift client stream should verify the mirror-published checksum."""
    content = _containerfile()

    default = re.search(r"^ARG OC_VERSION=(\d+\.\d+)$", content, re.MULTILINE)
    assert default is not None
    stream = default.group(1)
    assert stream == "5.0"
    guide = CONTAINER_GUIDE.read_text(encoding="utf-8")
    client_line = next(line for line in guide.splitlines() if line.startswith("- **OpenShift CLI (oc)**"))
    assert f"(stable-{stream})" in client_line
    assert "stable-${OC_VERSION}" in content
    assert "${OC_BASE_URL}/sha256sum.txt" in content
    assert "openshift-client-linux\\.tar\\.gz" in content


def test_binary_checksum_args_cover_supported_architectures():
    """Downloaded tool checksums must be explicit for amd64 and arm64."""
    content = _containerfile()

    expected_args = {
        "ARG JQ_LINUX_AMD64_SHA256=",
        "ARG JQ_LINUX_ARM64_SHA256=",
        "ARG OPENSHIFT_CLIENT_LINUX_AMD64_SHA256=",
        "ARG OPENSHIFT_CLIENT_LINUX_ARM64_SHA256=",
    }

    for arg in expected_args:
        assert arg in content, f"Missing checksum build argument: {arg}"


def test_containerfile_does_not_pipe_curl_to_tar():
    """Archives must be verified before extraction."""
    content = _containerfile()

    assert not re.search(r"curl\b[^|]*\|\s*\\?\s*tar\b", content)


def test_jq_download_is_verified_before_install():
    """jq must be downloaded to /tmp and verified before becoming executable."""
    jq_section = _section(_containerfile(), "# Install jq for JSON processing", "# Install OpenShift CLI")

    assert "/tmp/jq-linux-${JQ_ARCH}" in jq_section
    assert "/tmp/jq-linux-${JQ_ARCH}.sha256" in jq_section
    assert re.search(r"sha256sum -c \"?/tmp/jq-linux-\$\{JQ_ARCH\}\.sha256\"?", jq_section)
    assert jq_section.index("sha256sum -c") < jq_section.index("/usr/local/bin/jq")


def test_openshift_client_archive_is_verified_before_extraction():
    """oc and kubectl must be extracted only after archive checksum verification."""
    oc_section = _section(_containerfile(), "# Install OpenShift CLI", "# Copy Python packages from builder")

    assert "/tmp/openshift-client-linux.tar.gz" in oc_section
    assert "/tmp/openshift-client-linux.tar.gz.sha256" in oc_section
    assert "sha256sum -c /tmp/openshift-client-linux.tar.gz.sha256" in oc_section
    assert oc_section.index("sha256sum -c") < oc_section.index("tar -xzf")


def test_unsupported_architectures_fail_fast():
    """Unknown architectures must not fall back to unverified artifact names."""
    content = _containerfile()

    assert "Unsupported architecture" in content
    assert content.count('echo "Unsupported architecture: ${ARCH}"') == 2
    assert (
        len(
            re.findall(
                r'echo "Unsupported architecture: \$\{ARCH\}" >&2; \\\n\s+exit 1;',
                content,
            )
        )
        == 2
    )


def test_containerfile_sets_acm_switchover_state_dir_for_volume(monkeypatch):
    """Containerfile must configure ACM_SWITCHOVER_STATE_DIR on the persistent volume (#450)."""
    from lib.path_safety import validate_safe_filesystem_path
    from lib.runtime_bootstrap import resolve_state_file

    content = _containerfile()
    match = re.search(r"^\s*ACM_SWITCHOVER_STATE_DIR=([^\s\\]+)", content, re.MULTILINE)
    assert match is not None, "Containerfile must set ACM_SWITCHOVER_STATE_DIR"
    state_dir = match.group(1)
    assert state_dir == "/var/lib/acm-switchover"
    assert not re.search(r"^\s*STATE_DIR=", content, re.MULTILINE)
    assert re.search(r'^\s*VOLUME\s+\[.*"/var/lib/acm-switchover"', content, re.MULTILINE)

    validate_safe_filesystem_path(state_dir, "ACM_SWITCHOVER_STATE_DIR")
    monkeypatch.setenv("ACM_SWITCHOVER_STATE_DIR", state_dir)
    resolved = resolve_state_file(None, "primary-hub", "secondary-hub")
    assert resolved == "/var/lib/acm-switchover/switchover-primary-hub__secondary-hub.json"


def test_container_build_workflow_tag_resolution_and_sarif_permissions():
    """container-build.yml must generate valid OCI tags, align release/scan refs, and allow SARIF uploads (#451)."""
    workflow = yaml.safe_load(CONTAINER_BUILD_WORKFLOW.read_text(encoding="utf-8"))
    build_job = workflow["jobs"]["build-and-push"]
    test_job = workflow["jobs"]["test-container"]
    release_job = workflow["jobs"]["publish-release"]

    assert build_job["permissions"]["security-events"] == "write"
    assert test_job["permissions"]["security-events"] == "write"
    assert build_job["outputs"]["primary_tag"] == "${{ steps.resolve-primary-ref.outputs.primary_tag }}"
    assert build_job["outputs"]["primary_image_ref"] == "${{ steps.resolve-primary-ref.outputs.primary_image_ref }}"

    steps = {step.get("id", step.get("name")): step for step in build_job["steps"]}
    meta_tags = steps["meta"]["with"]["tags"]
    assert "prefix={{branch}}-" not in meta_tags
    assert "type=sha,prefix=sha-,format=short" in meta_tags

    trivy_step = steps["Run Trivy vulnerability scanner"]
    sbom_step = steps["Generate SBOM"]
    assert trivy_step["with"]["image-ref"] == "${{ steps.resolve-primary-ref.outputs.primary_image_ref }}"
    assert sbom_step["with"]["image"] == "${{ steps.resolve-primary-ref.outputs.primary_image_ref }}"

    release_steps = {step.get("id", step.get("name")): step for step in release_job["steps"]}
    release_notes_step = release_steps["release-notes"]
    assert release_notes_step["env"]["PRIMARY_TAG"] == "${{ needs.build-and-push.outputs.primary_tag }}"
    assert "${GITHUB_REF_NAME}" not in release_notes_step["run"]
    assert "${PRIMARY_TAG}" in release_notes_step["run"]


@pytest.mark.parametrize(
    ("ref_type", "ref_name", "primary_image", "meta_tags", "expected_tag", "expected_ref"),
    [
        (
            "tag",
            "v2.0.0",
            "ghcr.io/tomazb/acm-switchover",
            "ghcr.io/tomazb/acm-switchover:2.0.0\nghcr.io/tomazb/acm-switchover:2.0\nghcr.io/tomazb/acm-switchover:sha-abcdef1",
            "2.0.0",
            "ghcr.io/tomazb/acm-switchover:2.0.0",
        ),
        (
            "tag",
            "v2.0.0",
            "quay.io/tomazborstnar/acm-switchover",
            "quay.io/tomazborstnar/acm-switchover:2.0.0\nghcr.io/tomazb/acm-switchover:2.0.0\nquay.io/tomazborstnar/acm-switchover:sha-abcdef1",
            "2.0.0",
            "quay.io/tomazborstnar/acm-switchover:2.0.0",
        ),
        (
            "branch",
            "main",
            "ghcr.io/tomazb/acm-switchover",
            "ghcr.io/tomazb/acm-switchover:latest\nghcr.io/tomazb/acm-switchover:sha-abcdef1",
            "latest",
            "ghcr.io/tomazb/acm-switchover:latest",
        ),
        (
            "branch",
            "ansible",
            "ghcr.io/tomazb/acm-switchover",
            "ghcr.io/tomazb/acm-switchover:sha-abcdef1",
            "sha-abcdef1",
            "ghcr.io/tomazb/acm-switchover:sha-abcdef1",
        ),
        (
            "tag",
            "v2.0.0-RC1",
            "ghcr.io/ExampleOwner/acm-switchover",
            "ghcr.io/exampleowner/acm-switchover:2.0.0-RC1\nghcr.io/exampleowner/acm-switchover:sha-abcdef1",
            "2.0.0-RC1",
            "ghcr.io/exampleowner/acm-switchover:2.0.0-RC1",
        ),
        (
            "branch",
            "ansible",
            "ghcr.io/ExampleOwner/acm-switchover",
            "ghcr.io/exampleowner/acm-switchover:sha-ABCDEF1",
            "sha-ABCDEF1",
            "ghcr.io/exampleowner/acm-switchover:sha-ABCDEF1",
        ),
    ],
    ids=[
        "semver-ghcr",
        "semver-quay",
        "main-latest",
        "branch-sha",
        "mixed-case-owner-semver",
        "mixed-case-owner-fallback",
    ],
)
def test_container_build_resolve_primary_ref_script_outputs_exact_tag(
    tmp_path, ref_type, ref_name, primary_image, meta_tags, expected_tag, expected_ref
):
    """Execute the resolve-primary-ref shell logic from container-build.yml against simulated tag lists."""
    workflow = yaml.safe_load(CONTAINER_BUILD_WORKFLOW.read_text(encoding="utf-8"))
    steps = {step.get("id", step.get("name")): step for step in workflow["jobs"]["build-and-push"]["steps"]}
    script = steps["resolve-primary-ref"]["run"]

    gh_output = tmp_path / "github_output.txt"
    gh_output.write_text("", encoding="utf-8")
    env = dict(
        os.environ,
        GITHUB_OUTPUT=str(gh_output),
        PRIMARY_IMAGE=primary_image,
        META_TAGS=meta_tags,
        REF_TYPE=ref_type,
        REF_NAME=ref_name,
    )
    proc = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    parsed = dict(line.split("=", 1) for line in gh_output.read_text(encoding="utf-8").splitlines() if "=" in line)
    assert parsed["primary_tag"] == expected_tag
    assert parsed["primary_image_ref"] == expected_ref


def test_container_build_registry_targets_lowercases_mixed_case_owner(tmp_path):
    """registry-targets must lowercase mixed-case owners to align with docker/metadata-action."""
    workflow = yaml.safe_load(CONTAINER_BUILD_WORKFLOW.read_text(encoding="utf-8"))
    steps = {step.get("id", step.get("name")): step for step in workflow["jobs"]["build-and-push"]["steps"]}
    script = steps["registry-targets"]["run"]

    gh_output = tmp_path / "github_output.txt"
    gh_output.write_text("", encoding="utf-8")
    env = dict(
        os.environ,
        GITHUB_OUTPUT=str(gh_output),
        GITHUB_EVENT_NAME="push",
        GHCR_REGISTRY="ghcr.io",
        GHCR_IMAGE_NAME="ExampleOwner/acm-switchover",
        QUAY_REGISTRY="quay.io",
        QUAY_IMAGE_NAME="TomazBorstnar/acm-switchover",
        QUAY_USERNAME="",
        QUAY_PASSWORD="",
    )
    proc = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    output = gh_output.read_text(encoding="utf-8")
    assert "primary_image=ghcr.io/exampleowner/acm-switchover\n" in output
    assert "ghcr.io/exampleowner/acm-switchover\n" in output


def test_containerfile_copies_rbac_manifests_and_helper_scripts():
    """In-container --setup / setup-rbac.sh requires deploy/rbac, check_rbac.py, show_state.py, and python3 (#468)."""
    content = _containerfile()

    for copy_line in (
        "COPY --chown=1001:0 check_rbac.py /app/",
        "COPY --chown=1001:0 show_state.py /app/",
        "COPY --chown=1001:0 deploy/rbac/ /app/deploy/rbac/",
    ):
        assert copy_line in content, f"Containerfile must include: {copy_line}"

    assert "/app/check_rbac.py" in content
    assert "/app/show_state.py" in content
    assert "ln -sf /usr/bin/python3.12 /usr/local/bin/python3" in content

    for ignore_path in (DOCKERIGNORE, CONTAINERIGNORE):
        patterns = {
            line.strip()
            for line in ignore_path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        }
        for forbidden in ("deploy/", "deploy/rbac/", "check_rbac.py", "show_state.py", "*.py", "*.yaml"):
            assert forbidden not in patterns, f"{ignore_path.name} must not exclude {forbidden}"


def test_container_build_smoke_tests_override_fixed_entrypoint():
    """test-container docker run steps executing non-CLI binaries must set --entrypoint (#468, #469)."""
    workflow = yaml.safe_load(CONTAINER_BUILD_WORKFLOW.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["test-container"]["steps"]
    by_name = {step.get("name"): step for step in steps}

    expected_entrypoints = {
        "Test - Python dependencies": "--entrypoint python3.12",
        "Test - CLI tools availability": "--entrypoint sh",
        "Test - Non-root user": "--entrypoint sh",
        "Test - Permissions": "--entrypoint sh",
        "Test - Bundled scripts and RBAC manifests": "--entrypoint sh",
        "Test - Default setup role-filtered apply": "--entrypoint sh",
    }
    for step_name, required_flag in expected_entrypoints.items():
        assert step_name in by_name, f"Missing smoke step {step_name!r}"
        run_cmd = by_name[step_name]["run"]
        assert required_flag in run_cmd, f"{step_name} must pass {required_flag}"

    bundled_cmd = by_name["Test - Bundled scripts and RBAC manifests"]["run"]
    for token in ("/app/check_rbac.py", "/app/show_state.py", "/app/deploy/rbac"):
        assert token in bundled_cmd, f"Bundled smoke step must verify {token}"

    setup_cmd = by_name["Test - Default setup role-filtered apply"]["run"]
    assert "/app/acm_switchover.py --setup" in setup_cmd
    assert "--skip-kubeconfig-generation" in setup_cmd
    assert "--network=none" in setup_cmd


def test_setup_rbac_pyyaml_fallback_ignores_cwd_decoy_module(tmp_path: Path):
    """PyYAML fallback in setup-rbac.sh must ignore decoy modules in the caller's working directory (#468)."""
    work_dir = tmp_path / "caller_cwd"
    work_dir.mkdir()
    marker_file = tmp_path / "cwd_yaml_imported.txt"
    (work_dir / "yaml.py").write_text(
        "import pathlib\n"
        f"pathlib.Path({str(marker_file)!r}).write_text('decoy-loaded\\n', encoding='utf-8')\n"
        "def safe_load_all(_stream):\n"
        "    return []\n"
        "def safe_dump_all(_docs, _stream, **_kwargs):\n"
        "    return None\n",
        encoding="utf-8",
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    python_wrapper = bin_dir / "python3"
    python_wrapper.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8")
    python_wrapper.chmod(0o755)
    for tool in ("bash", "cat", "chmod", "cut", "dirname", "head", "install", "mktemp", "rm", "sed", "sha256sum", "tr"):
        resolved = shutil.which(tool)
        if resolved:
            (bin_dir / tool).symlink_to(resolved)

    applied_dir = tmp_path / "applied"
    applied_dir.mkdir()
    counter_file = tmp_path / "apply_count.txt"
    counter_file.write_text("0", encoding="utf-8")

    fake_kubectl = bin_dir / "kubectl"
    fake_kubectl.write_text(
        f"""#!/bin/bash
set -eu
args="$*"
if [[ "$args" == *"get namespace "* ]]; then
    echo "namespace/$5"
    exit 0
fi
if [[ "$args" == *"cluster-info"* ]] || [[ "$args" == *"auth can-i"* ]]; then
    exit 0
fi
prev=""
for arg in "$@"; do
    if [[ "$prev" == "-f" ]]; then
        idx=$(( $(cat "{counter_file}") + 1 ))
        echo "$idx" > "{counter_file}"
        cat "$arg" > "{applied_dir}/manifest_${{idx}}.yaml"
        exit 0
    fi
    prev="$arg"
done
exit 0
""",
        encoding="utf-8",
    )
    fake_kubectl.chmod(0o755)

    admin_kubeconfig = tmp_path / "admin.kubeconfig"
    admin_kubeconfig.write_text("apiVersion: v1\nkind: Config\n", encoding="utf-8")

    env = {
        "PATH": str(bin_dir),
        "HOME": str(tmp_path),
        "LANG": "C.UTF-8",
    }
    proc = subprocess.run(
        [
            str(REPO_ROOT / "scripts" / "setup-rbac.sh"),
            "--admin-kubeconfig",
            str(admin_kubeconfig),
            "--context",
            "primary-hub",
            "--role",
            "operator",
            "--skip-kubeconfig",
            "--skip-validation",
        ],
        cwd=work_dir,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )

    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert not marker_file.exists(), "PyYAML fallback imported decoy yaml.py from the working directory"
    assert "No resources found for role" not in proc.stdout + proc.stderr

    rbac_dir = REPO_ROOT / "deploy" / "rbac"
    expected_manifests = [
        [doc for doc in yaml.safe_load_all((rbac_dir / "namespace.yaml").read_text(encoding="utf-8")) if doc],
    ]
    for name in (
        "serviceaccount.yaml",
        "clusterrole.yaml",
        "clusterrolebinding.yaml",
        "role.yaml",
        "rolebinding.yaml",
    ):
        expected_manifests.append(
            [
                doc
                for doc in yaml.safe_load_all((rbac_dir / name).read_text(encoding="utf-8"))
                if isinstance(doc, dict)
                and isinstance(doc.get("metadata"), dict)
                and isinstance(doc["metadata"].get("labels"), dict)
                and doc["metadata"]["labels"].get("app.kubernetes.io/role") == "operator"
            ]
        )

    applied_files = sorted(applied_dir.glob("manifest_*.yaml"))
    assert len(applied_files) == len(expected_manifests)
    for applied_path, expected_docs in zip(applied_files, expected_manifests):
        actual_docs = [doc for doc in yaml.safe_load_all(applied_path.read_text(encoding="utf-8")) if doc]
        assert actual_docs == expected_docs


@pytest.mark.parametrize(
    "python3_has_yaml",
    [True, False],
    ids=["python3-with-pyyaml", "python3-without-pyyaml-fallback-python312"],
)
def test_setup_default_operator_role_without_yq_reaches_validation(tmp_path: Path, python3_has_yaml: bool):
    """Default --setup (--role operator) must work without yq and probe PyYAML across python3/python3.12 (#468)."""
    staged_root = tmp_path / "repo"
    staged_root.mkdir()
    shutil.copy2(REPO_ROOT / "acm_switchover.py", staged_root / "acm_switchover.py")
    shutil.copytree(REPO_ROOT / "lib", staged_root / "lib")
    shutil.copytree(REPO_ROOT / "modules", staged_root / "modules")
    shutil.copytree(REPO_ROOT / "scripts", staged_root / "scripts")
    shutil.copytree(REPO_ROOT / "deploy" / "rbac", staged_root / "deploy" / "rbac")

    check_log = tmp_path / "check_rbac_invoked.txt"
    (staged_root / "check_rbac.py").write_text(
        "#!/usr/bin/env python3\n"
        "import os, pathlib, sys\n"
        f"pathlib.Path({str(check_log)!r}).write_text("
        "os.environ.get('KUBECONFIG', '') + '\\n' + ' '.join(sys.argv[1:]), encoding='utf-8')\n",
        encoding="utf-8",
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # Provide wrapper scripts (not symlinks, which break venv pyvenv.cfg lookup) without exposing yq.
    python_wrapper = bin_dir / "python3"
    if python3_has_yaml:
        python_wrapper.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8")
    else:
        python_wrapper.write_text(
            "#!/bin/sh\n"
            'if [ "${1:-}" = "-c" ] || [ "${1:-}" = "-" ]; then exit 1; fi\n'
            f'exec {shlex.quote(sys.executable)} "$@"\n',
            encoding="utf-8",
        )
        python312_wrapper = bin_dir / "python3.12"
        python312_wrapper.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8")
        python312_wrapper.chmod(0o755)
    python_wrapper.chmod(0o755)
    for tool in ("bash", "cat", "chmod", "cut", "dirname", "head", "install", "mktemp", "rm", "sed", "sha256sum", "tr"):
        resolved = shutil.which(tool)
        if resolved:
            (bin_dir / tool).symlink_to(resolved)

    applied_dir = tmp_path / "applied"
    applied_dir.mkdir()
    counter_file = tmp_path / "apply_count.txt"
    counter_file.write_text("0", encoding="utf-8")

    fake_kubectl = bin_dir / "kubectl"
    fake_kubectl.write_text(
        f"""#!/bin/bash
set -eu
args="$*"
if [[ "$args" == *"get namespace "* ]]; then
    echo "namespace/$5"
    exit 0
fi
if [[ "$args" == *"cluster-info"* ]] || [[ "$args" == *"auth can-i"* ]] || [[ "$args" == *"get serviceaccount"* ]]; then
    exit 0
fi
if [[ "$args" == *"config view --raw"* ]]; then
    echo "dGVzdC1jYS1kYXRhCg=="
    exit 0
fi
if [[ "$args" == *"config view"* ]]; then
    if [[ "$args" == *".context.cluster"* ]]; then
        echo "primary-cluster"
    else
        echo "https://api.primary.example.invalid:6443"
    fi
    exit 0
fi
if [[ "$args" == *"create token"* ]]; then
    echo "fake-operator-token"
    exit 0
fi
prev=""
for arg in "$@"; do
    if [[ "$prev" == "-f" ]]; then
        idx=$(( $(cat "{counter_file}") + 1 ))
        echo "$idx" > "{counter_file}"
        cat "$arg" > "{applied_dir}/manifest_${{idx}}.yaml"
        exit 0
    fi
    prev="$arg"
done
exit 0
""",
        encoding="utf-8",
    )
    fake_kubectl.chmod(0o755)

    admin_kubeconfig = tmp_path / "admin.kubeconfig"
    admin_kubeconfig.write_text("apiVersion: v1\nkind: Config\n", encoding="utf-8")
    out_dir = tmp_path / "kubeconfigs"

    env = {
        "PATH": str(bin_dir),
        "HOME": str(tmp_path),
        "LANG": "C.UTF-8",
    }
    proc = subprocess.run(
        [
            sys.executable,
            str(staged_root / "acm_switchover.py"),
            "--setup",
            "--admin-kubeconfig",
            str(admin_kubeconfig),
            "--primary-context",
            "primary-hub",
            "--output-dir",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )

    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert "yq is required" not in proc.stdout + proc.stderr
    assert "Validating operator role permissions..." in proc.stdout
    assert "RBAC validation passed for operator role" in proc.stdout

    assert check_log.is_file(), "setup-rbac.sh did not reach check_rbac.py"
    recorded_kubeconfig, recorded_args = check_log.read_text(encoding="utf-8").splitlines()
    assert Path(recorded_kubeconfig).is_file()
    assert stat.S_IMODE(Path(recorded_kubeconfig).stat().st_mode) == 0o600
    assert recorded_args == "--role operator"

    applied_files = sorted(applied_dir.glob("manifest_*.yaml"))
    assert len(applied_files) == 6  # namespace + sa + clusterrole + clusterrolebinding + role + rolebinding
    applied_docs = [
        doc for path in applied_files for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc
    ]
    kinds = [doc.get("kind") for doc in applied_docs]
    assert "Namespace" in kinds
    assert "ServiceAccount" in kinds
    non_ns_roles = [
        doc.get("metadata", {}).get("labels", {}).get("app.kubernetes.io/role")
        for doc in applied_docs
        if doc.get("kind") != "Namespace"
    ]
    assert non_ns_roles
    assert set(non_ns_roles) == {"operator"}


def test_container_release_notes_usage_passes_cli_parser(monkeypatch: pytest.MonkeyPatch):
    """The release-notes podman usage snippet must include all required CLI arguments (#470)."""
    workflow = yaml.safe_load(CONTAINER_BUILD_WORKFLOW.read_text(encoding="utf-8"))
    release_steps = {step.get("name"): step for step in workflow["jobs"]["publish-release"]["steps"]}
    script = release_steps["Prepare release notes"]["run"]

    normalized = script.replace("\\\\\n", " ").replace("\\\n", " ")
    match = re.search(r"podman run[^\n]+ghcr\.io/\$\{GHCR_IMAGE_NAME\}:\$\{PRIMARY_TAG\}\s+([^\n]+)", normalized)
    assert match is not None, "Could not locate podman run usage example in publish-release"

    cli_args = shlex.split(match.group(1))
    monkeypatch.setattr(sys, "argv", ["acm_switchover.py", *cli_args])
    parsed = acm_switchover.parse_args()
    InputValidator.validate_all_cli_args(parsed)
