"""Static guardrails for the container bootstrap supply chain."""

import json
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
    release_job = workflow["jobs"]["publish-release"]

    assert build_job["permissions"]["security-events"] == "write"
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


def _run_registry_targets(tmp_path, ref_type, username, password):
    """Execute the registry-targets script; return the process and what it wrote to GITHUB_OUTPUT."""
    workflow = yaml.safe_load(CONTAINER_BUILD_WORKFLOW.read_text(encoding="utf-8"))
    steps = {step.get("id", step.get("name")): step for step in workflow["jobs"]["build-and-push"]["steps"]}
    step = steps["registry-targets"]
    assert step["env"].get("REF_TYPE") == "${{ github.ref_type }}"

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
        QUAY_USERNAME=username,
        QUAY_PASSWORD=password,
        REF_TYPE=ref_type,
    )
    proc = subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True, check=False)
    return proc, gh_output.read_text(encoding="utf-8")


def test_container_build_registry_targets_lowercases_mixed_case_owner(tmp_path):
    """registry-targets must lowercase mixed-case owners to align with docker/metadata-action."""
    proc, output = _run_registry_targets(tmp_path, "branch", "", "")
    assert proc.returncode == 0, proc.stderr
    assert "primary_image=ghcr.io/exampleowner/acm-switchover\n" in output
    assert "ghcr.io/exampleowner/acm-switchover\n" in output


@pytest.mark.parametrize(("username", "password"), [("", ""), ("user", ""), ("", "token")])
def test_release_tag_without_quay_credentials_fails(tmp_path, username, password):
    """A tag run without both Quay secrets must stop and give no registry to publish to (#573)."""
    proc, output = _run_registry_targets(tmp_path, "tag", username, password)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "::error::QUAY_USERNAME/QUAY_PASSWORD are not set" in proc.stdout
    assert output == ""


@pytest.mark.parametrize(
    ("ref_type", "username", "password", "images"),
    [
        ("branch", "", "", ["ghcr.io/exampleowner/acm-switchover"]),
        ("branch", "user", "token", ["quay.io/tomazborstnar/acm-switchover", "ghcr.io/exampleowner/acm-switchover"]),
        ("tag", "user", "token", ["quay.io/tomazborstnar/acm-switchover", "ghcr.io/exampleowner/acm-switchover"]),
    ],
    ids=["branch-ghcr-only", "branch-both", "tag-both"],
)
def test_registry_targets_with_usable_credentials(tmp_path, ref_type, username, password, images):
    """A branch run may go to GHCR alone; with both secrets every run publishes to both registries (#573)."""
    proc, output = _run_registry_targets(tmp_path, ref_type, username, password)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert output.split("images<<EOF\n")[1].splitlines() == [*images, "EOF"]
    assert f"primary_image={images[0]}\n" in output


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


_INDEX_DIGEST = "sha256:" + "c" * 64
_PLATFORM_DIGESTS = {"linux/amd64": "sha256:" + "a" * 64, "linux/arm64": "sha256:" + "b" * 64}
_ATTESTATION = {"digest": "sha256:" + "d" * 64, "platform": {"os": "unknown", "architecture": "unknown"}}
_RESOLVE_STEP = "Resolve the published image for each architecture"
# Records its arguments, answers `buildx imagetools inspect`, and fails a run on FAIL_PLATFORM.
_STUB_DOCKER = r"""#!/bin/bash
{ printf '%s\x1f' "$@"; printf '\x1e'; } >> "${DOCKER_LOG}"
if [[ "$1" == "buildx" ]]; then
  cat "${INDEX_FILE}"
  exit 0
fi
[[ " $* " != *" --platform ${FAIL_PLATFORM} "* ]]
"""


def _image_index(*platforms: str) -> dict:
    """An OCI index with the given platforms and one attestation, as buildx pushes it."""
    manifests = [
        {"digest": _PLATFORM_DIGESTS[platform], "platform": dict(zip(("os", "architecture"), platform.split("/")))}
        for platform in platforms
    ]
    return {"manifests": [*manifests, _ATTESTATION]}


class _ImageTestJob:
    """Runs the scripts of the test-container job on the host, with a stub `docker`."""

    def __init__(self, workflow: dict, directory: Path, index: dict, **job_env: str):
        self.steps = workflow["jobs"]["test-container"]["steps"]
        self.log = directory / "docker.log"
        self.github_env = directory / "github_env"
        self.github_env.write_text("", encoding="utf-8")
        (directory / "index.json").write_text(json.dumps(index), encoding="utf-8")
        docker = directory / "docker"
        docker.write_text(_STUB_DOCKER, encoding="utf-8")
        docker.chmod(0o755)
        self.env = {
            "PATH": f"{directory}:{os.environ['PATH']}",
            "DOCKER_LOG": str(self.log),
            "INDEX_FILE": str(directory / "index.json"),
            "GITHUB_ENV": str(self.github_env),
            **{name: str(value) for name, value in workflow["env"].items()},
            "GHCR_IMAGE_NAME": "ExampleOwner/acm-switchover",
            "IMAGE_DIGEST": _INDEX_DIGEST,
            "PUBLISH_QUAY": "true",
            **job_env,
        }

    def run(self, step: dict, fail_platform: str = "none") -> tuple[int, list[list[str]]]:
        """Return the step's exit code, under GitHub's default shell options, and the docker calls it made."""
        self.log.write_text("", encoding="utf-8")
        env = {**self.env, "FAIL_PLATFORM": fail_platform}
        proc = subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True, check=False)
        calls = [call.split("\x1f")[:-1] for call in self.log.read_text(encoding="utf-8").split("\x1e")[:-1]]
        return proc.returncode, calls

    def resolve(self) -> tuple[int, list[list[str]]]:
        """Run the resolve step and hand its GITHUB_ENV value to the later steps, as the runner does."""
        result = self.run(next(step for step in self.steps if step.get("name") == _RESOLVE_STEP))
        lines = self.github_env.read_text(encoding="utf-8").splitlines()
        if lines:
            assert (lines[0], lines[-1]) == ("IMAGES<<EOF", "EOF"), lines
            self.env["IMAGES"] = "\n".join(lines[1:-1])
        return result


def _job_graph_problems(workflow: dict) -> list[str]:
    """How the jobs, conditions, permissions and digest hand-over differ from "test what is published" (#664)."""
    jobs = workflow["jobs"]
    build, test, release = jobs["build-and-push"], jobs["test-container"], jobs["publish-release"]
    digest = "${{ needs.build-and-push.outputs.image_digest }}"
    build_steps = build["steps"]
    pushes = [step for step in build_steps if str(step.get("uses")).startswith("docker/build-push-action@")]
    release_steps = {step.get("id"): step for step in release["steps"]}
    test_env = test.get("env") or {}
    problems = []

    def expect(what: str, actual: object, expected: object) -> None:
        if actual != expected:
            problems.append(f"{what} is {actual!r}, expected {expected!r}")

    expect("the image push steps", [step.get("id") for step in pushes], ["build-and-push"])
    expect("image_digest", build["outputs"].get("image_digest"), "${{ steps.build-and-push.outputs.digest }}")
    # #578 finds the job by this exact name; a matrix would add a suffix to it.
    expect("the test job's name", test["name"], "Test Container Image")
    expect("the test job's strategy", test.get("strategy"), None)
    expect("the test job's needs", test["needs"], "build-and-push")
    expect(
        "the test job's if",
        test["if"],
        "github.ref == 'refs/heads/main' || startsWith(github.ref, 'refs/tags/v')"
        " || github.event_name == 'workflow_dispatch'",
    )
    expect("the test job's permissions", test.get("permissions"), {})
    expect("the test job's IMAGE_DIGEST", test_env.get("IMAGE_DIGEST"), digest)
    expect(
        "the test job's PUBLISH_QUAY", test_env.get("PUBLISH_QUAY"), "${{ needs.build-and-push.outputs.publish_quay }}"
    )
    expect("the release job's needs", release["needs"], ["build-and-push", "test-container"])
    # Without a status function such as always(), a failed or skipped need skips the job.
    expect("the release job's if", release["if"], "startsWith(github.ref, 'refs/tags/v')")
    expect("the release notes' IMAGE_DIGEST", release_steps["release-notes"]["env"].get("IMAGE_DIGEST"), digest)
    for name, job in (("test", test), ("release", release)):
        for part in (job, *job["steps"]):
            expect(f"{name} job: continue-on-error of {part.get('name')!r}", part.get("continue-on-error"), None)
    for step in test["steps"]:
        expect(f"the if of {step['name']!r}", step.get("if"), None)
        if "||" in step.get("run", ""):
            problems.append(f"{step['name']!r} holds `||`, which can hide a failure")

    # A tag run without Quay credentials stops here, so nothing that can publish may come first (#573).
    ids = [step.get("id") for step in build_steps]
    check = build_steps[ids.index("registry-targets")]
    expect("the if of the Quay credential check", check.get("if"), None)
    expect("continue-on-error of the Quay credential check", check.get("continue-on-error"), None)
    for step in build_steps[: ids.index("registry-targets")]:
        if str(step.get("uses")).startswith(("docker/login-action@", "docker/build-push-action@")):
            problems.append(f"{step['name']!r} runs before the Quay credential check")
    return problems


def _image_test_problems(workflow: dict, directory: Path) -> list[str]:
    """What the test job's scripts do wrong when they run: the image, the platforms, or a failure they hide."""
    job = _ImageTestJob(workflow, directory, _image_index(*_PLATFORM_DIGESTS))
    image = "quay.io/tomazborstnar/acm-switchover"
    code, calls = job.resolve()
    if (code, calls) != (0, [["buildx", "imagetools", "inspect", "--raw", f"{image}@{_INDEX_DIGEST}"]]):
        return [f"the resolve step exits {code} after {calls}"]
    expected = [(platform, f"{image}@{digest}") for platform, digest in _PLATFORM_DIGESTS.items()]
    checks = [step for step in job.steps if "run" in step and step["name"] != _RESOLVE_STEP]
    problems = [] if checks else ["there is no image test"]
    for step in checks:
        code, calls = job.run(step)
        tested = []
        for call in calls:
            position = next((i for i, word in enumerate(call) if "acm-switchover" in word), None)
            if call[0] != "run" or position is None or "--platform" not in call:
                problems.append(f"{step['name']!r} calls docker {call}")
                continue
            tested.append((call[call.index("--platform") + 1], call[position]))
            if "--entrypoint" not in call and call[position + 1 :] != ["--help"]:
                problems.append(f"{step['name']!r} passes {call[position + 1:]} to the CLI, not --help")
        if (code, tested) != (0, expected):
            problems.append(f"{step['name']!r} exits {code} and tests {tested}, not {expected}")
        for platform in _PLATFORM_DIGESTS:
            if job.run(step, fail_platform=platform)[0] == 0:
                problems.append(f"{step['name']!r} passes although it fails on {platform}")
    return problems


def test_release_tests_the_published_image(tmp_path):
    """A release needs a passed test of the pushed digest on both architectures (#664 item 1)."""
    workflow = yaml.safe_load(CONTAINER_BUILD_WORKFLOW.read_text(encoding="utf-8"))
    problems = _job_graph_problems(workflow)
    assert not problems, "\n".join(problems)
    problems = _image_test_problems(workflow, tmp_path)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        # (text in container-build.yml, its replacement, the problem the guard must report)
        pytest.param(
            "needs: [build-and-push, test-container]", "needs: [build-and-push]", "release job's needs", id="need"
        ),
        pytest.param(
            "    if: startsWith(github.ref, 'refs/tags/v')\n    permissions:\n      contents: write",
            "    if: always() && startsWith(github.ref, 'refs/tags/v')\n    permissions:\n      contents: write",
            "release job's if",
            id="release-after-a-failed-test",
        ),
        pytest.param(
            " || startsWith(github.ref, 'refs/tags/v') || github.event_name == 'workflow_dispatch'\n",
            "\n",
            "test job's if",
            id="tests-main-only",
        ),
        pytest.param(
            " || github.event_name == 'workflow_dispatch'\n",
            "\n",
            "test job's if",
            id="manual-run-skips-the-test",
        ),
        pytest.param(
            "    name: Test Container Image\n",
            "    name: Test Container Image\n    continue-on-error: true\n",
            "continue-on-error of 'Test Container Image'",
            id="job-may-fail",
        ),
        pytest.param(
            "    name: Test Container Image\n",
            "    name: Test Container Image\n    strategy:\n      matrix:\n        arch: [amd64, arm64]\n",
            "test job's strategy",
            id="matrix-renames-the-job",
        ),
        pytest.param(
            "    permissions: {}\n", "    permissions: write-all\n", "test job's permissions", id="permissions"
        ),
        pytest.param(
            "      - name: Test - Help command\n",
            "      - name: Test - Help command\n        continue-on-error: true\n",
            "continue-on-error of 'Test - Help command'",
            id="step-may-fail",
        ),
        pytest.param(
            "      - name: Test - Help command\n",
            "      - name: Test - Help command\n        if: github.ref == 'refs/heads/main'\n",
            "the if of 'Test - Help command'",
            id="step-skipped-for-tags",
        ),
        pytest.param('"${image}" --help\n', '"${image}" --help || true\n', "holds `||`", id="or-true"),
        pytest.param('"${image}" --help\n', '"${image}" --help | cat\n', "although it fails on linux/amd64", id="pipe"),
        pytest.param('"${image}" --help\n', '"${image}" --version\n', "passes ['--version'] to the CLI", id="version"),
        pytest.param('"${image}" --help\n', "acm-switchover:test --help\n", "'acm-switchover:test'", id="local-image"),
        pytest.param("for arch in amd64 arm64; do", "for arch in amd64; do", "tests [('linux/amd64'", id="one-arch"),
        pytest.param('${image}@${IMAGE_DIGEST}")"', '${image}:latest")"', "acm-switchover:latest", id="resolves-a-tag"),
        pytest.param(
            "image_digest: ${{ steps.build-and-push.outputs.digest }}",
            "image_digest: ${{ steps.meta.outputs.version }}",
            "image_digest is",
            id="output-is-not-the-digest",
        ),
        pytest.param(
            "        id: registry-targets\n",
            "        id: registry-targets\n        continue-on-error: true\n",
            "continue-on-error of the Quay credential check",
            id="quay-check-may-fail",
        ),
        pytest.param(
            "      - name: Determine registry targets\n",
            "      - name: Early login\n        uses: docker/login-action@v3\n\n      - name: Determine registry targets\n",
            "'Early login' runs before the Quay credential check",
            id="login-before-quay-check",
        ),
    ],
)
def test_release_image_guard_detects_changes(tmp_path, old, new, reason):
    """Each change to the workflow must make the guard name that change."""
    text = CONTAINER_BUILD_WORKFLOW.read_text(encoding="utf-8")
    assert text.count(old) == 1, f"container-build.yml holds the anchor {old!r} {text.count(old)} times"
    workflow = yaml.safe_load(text.replace(old, new))
    problems = _job_graph_problems(workflow) + _image_test_problems(workflow, tmp_path)
    assert any(reason in problem for problem in problems), "\n".join(problems) or "the guard found nothing"


@pytest.mark.parametrize(
    ("index", "job_env"),
    [
        (_image_index("linux/amd64"), {}),
        (_image_index("linux/amd64", "linux/arm64", "linux/arm64"), {}),
        ({"config": {}}, {}),
        (_image_index("linux/amd64", "linux/arm64"), {"IMAGE_DIGEST": ""}),
    ],
    ids=["no-arm64", "two-arm64", "not-an-index", "no-digest"],
)
def test_image_test_stops_without_one_image_per_architecture(tmp_path, index, job_env):
    """The resolve step must fail, and hand nothing on, when an architecture or the digest is missing (#664)."""
    workflow = yaml.safe_load(CONTAINER_BUILD_WORKFLOW.read_text(encoding="utf-8"))
    job = _ImageTestJob(workflow, tmp_path, index, **job_env)
    code, calls = job.resolve()
    assert code != 0
    assert bool(calls) is (not job_env), "only a missing digest stops the step before it reads the index"
    assert job.github_env.read_text(encoding="utf-8") == ""


def test_image_test_uses_ghcr_when_quay_is_not_published(tmp_path):
    """A `main` run without Quay credentials tests the GHCR image, whose name is lowercase (#664)."""
    workflow = yaml.safe_load(CONTAINER_BUILD_WORKFLOW.read_text(encoding="utf-8"))
    job = _ImageTestJob(workflow, tmp_path, _image_index(*_PLATFORM_DIGESTS), PUBLISH_QUAY="false")
    assert job.resolve()[0] == 0
    image = "ghcr.io/exampleowner/acm-switchover"
    assert job.env["IMAGES"].splitlines() == [f"{name} {image}@{digest}" for name, digest in _PLATFORM_DIGESTS.items()]


def test_image_labels_name_this_project():
    """The image is built here, so its vendor and URL labels must not name Red Hat (#573)."""
    label = re.search(r"^LABEL ((?:.*\\\n)*.*)$", _containerfile(), re.MULTILINE)
    assert label is not None, "Containerfile has no LABEL instruction"
    labels = dict(word.split("=", 1) for word in shlex.split(label.group(1).replace("\\\n", " ")))
    assert labels["vendor"] == "tomazb"
    assert labels["url"] == "https://github.com/tomazb/rh-acm-switchover"

    workflow = yaml.safe_load(CONTAINER_BUILD_WORKFLOW.read_text(encoding="utf-8"))
    meta = next(step for step in workflow["jobs"]["build-and-push"]["steps"] if step.get("id") == "meta")
    oci_labels = dict(line.split("=", 1) for line in meta["with"]["labels"].splitlines())
    assert oci_labels["org.opencontainers.image.vendor"] == "tomazb"


def test_release_action_runs_on_a_supported_node_version():
    """action-gh-release v1 declares node16 and v2 node20; v3 declares node24 (#573)."""
    workflow = yaml.safe_load(CONTAINER_BUILD_WORKFLOW.read_text(encoding="utf-8"))
    uses = [str(step.get("uses")) for step in workflow["jobs"]["publish-release"]["steps"]]
    assert [action for action in uses if action.startswith("softprops/")] == ["softprops/action-gh-release@v3"]
