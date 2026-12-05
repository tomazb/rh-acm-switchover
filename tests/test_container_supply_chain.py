"""Static guardrails for the container bootstrap supply chain."""

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
CONTAINERFILE = REPO_ROOT / "container-bootstrap" / "Containerfile"
CONTAINER_BUILD_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "container-build.yml"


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

    assert "ARG OC_VERSION=4.21" in content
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
