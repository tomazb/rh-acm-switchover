# Installation and Deployment Guide

## System Requirements

### Prerequisites

- **Python**: 3.11 or later
- **Kubernetes CLI**: `kubectl` or `oc` (OpenShift CLI)
- **Access**: Kubernetes contexts configured for both hubs
- **Permissions**: RBAC access to ACM resources on both clusters

### Verify Requirements

```bash
# Check Python version
python3 --version
# Should show: Python 3.11.x or later

# Check kubectl/oc
kubectl version --client
# OR
oc version --client

# List available contexts
kubectl config get-contexts
# OR
oc config get-contexts
```

### Upgrading Python (if needed)

If your system has Python 3.10 or earlier, you must upgrade to Python 3.11+:

**RHEL 8.8+ / RHEL 9 (AppStream):**

```bash
sudo dnf install python3.11 python3.11-pip
python3.11 -m venv venv
source venv/bin/activate
```

**Ubuntu 22.04:**

Ubuntu 22.04's stock repositories only ship `python3.11` as `3.11.0rc1`, which does not satisfy the `>=3.11` requirement. On stock Ubuntu 22.04, use `pyenv` below or the [container image](container.md). Only use `apt` if you have configured a repository that provides a final Python 3.11 release:

```bash
sudo apt install python3.11 python3.11-venv
python3.11 -m venv venv
source venv/bin/activate
```

**Ubuntu 24.04** ships Python 3.12 by default (its standard repositories do not carry `python3.11`) and already meets the Python 3.11 requirement.

**Using pyenv:**

```bash
pyenv install 3.11.0
pyenv local 3.11.0
python -m venv venv
source venv/bin/activate
```

Alternatively, use the [container image](container.md) which includes Python 3.12 and all dependencies.

## Installation Methods

`main` is the default branch and always points at the latest release, so a plain `git clone`
installs the latest release. Development happens on the `ansible` branch; do not install from it.
To install a chosen release, pick its version on the
[Releases page](https://github.com/tomazb/rh-acm-switchover/releases) and clone its tag:

```bash
# Pick a release: https://github.com/tomazb/rh-acm-switchover/releases
VERSION=X.Y.Z   # a released version, without the leading "v"
git clone --branch "v${VERSION}" https://github.com/tomazb/rh-acm-switchover.git
```

### Method 1: Clone from Git (Recommended)

```bash
# Clone repository
git clone https://github.com/tomazb/rh-acm-switchover.git
cd rh-acm-switchover

# Create virtual environment
python3 -m venv venv
source venv/bin/activate

# Install dependencies
pip install --upgrade pip
pip install -r requirements.txt

# Verify installation
python acm_switchover.py --help
```

### Method 2: Download Release Archive

```bash
# Pick a release: https://github.com/tomazb/rh-acm-switchover/releases
VERSION=X.Y.Z   # a released version, without the leading "v"
curl -fsSLO "https://github.com/tomazb/rh-acm-switchover/archive/refs/tags/v${VERSION}.tar.gz"
tar -xzf "v${VERSION}.tar.gz"
cd "rh-acm-switchover-${VERSION}"

# Install dependencies
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### Method 3: System-Wide Installation

```bash
# Clone repository
git clone https://github.com/tomazb/rh-acm-switchover.git
cd rh-acm-switchover

# Install dependencies system-wide (requires sudo)
sudo pip3 install -r requirements.txt

# Add to PATH (optional)
sudo cp acm_switchover.py /usr/local/bin/acm-switchover
sudo chmod +x /usr/local/bin/acm-switchover

# Run from anywhere
acm-switchover --help
```

## Dependency Installation

### Requirements

The tool requires these Python packages:

```
kubernetes>=29.0.0  # Kubernetes API client (Python CLI floor, #358)
PyYAML>=6.0         # YAML parsing
rich>=13.0.0        # Rich text formatting (optional)
tenacity>=8.2.0     # Retry logic
```

### Offline Installation

For environments without internet access:

```bash
# On a machine with internet:
pip download -r requirements.txt -d ./packages

# Transfer ./packages directory to offline machine

# On offline machine:
pip install --no-index --find-links=./packages -r requirements.txt
```

## Kubernetes Access Setup

### Configure Contexts

The script requires Kubernetes contexts for both hubs.

**List existing contexts:**
```bash
kubectl config get-contexts
```

**Add new context:**
```bash
# For kubectl
kubectl config set-cluster primary-hub --server=https://api.primary.example.com:6443
kubectl config set-credentials admin-user --token=<token>
kubectl config set-context primary-hub --cluster=primary-hub --user=admin-user

# For oc (OpenShift)
oc login https://api.primary.example.com:6443 --token=<token>
# Context is created automatically
```

**Rename context:**
```bash
kubectl config rename-context old-name new-name
```

### Verify Access

```bash
# Test primary hub access
kubectl --context primary-hub get namespaces

# Test secondary hub access
kubectl --context secondary-hub get namespaces

# Check ACM namespace
kubectl --context primary-hub get ns open-cluster-management
```

## RBAC Permissions

### Required Permissions

The permissions are defined once in the shipped manifests, not restated here:

- `deploy/rbac/` — the baseline operator and validator permissions both hubs need
- `deploy/rbac/extensions/decommission/` — the additional old-hub teardown permissions

[RBAC requirements](../deployment/rbac-requirements.md) documents the full permission matrix and
[RBAC deployment](../deployment/rbac-deployment.md) covers every supported way to deploy it
(kubectl, Helm, ACM policy, or the collection `playbooks/rbac_bootstrap.yml`).

The minimal direct apply:

```bash
# Apply baseline RBAC resources
kubectl apply -f deploy/rbac/namespace.yaml
kubectl apply -f deploy/rbac/serviceaccount.yaml
kubectl apply -f deploy/rbac/clusterrole.yaml
kubectl apply -f deploy/rbac/clusterrolebinding.yaml
kubectl apply -f deploy/rbac/role.yaml
kubectl apply -f deploy/rbac/rolebinding.yaml

# Old-hub teardown only: add the decommission extension
kubectl apply -f deploy/rbac/extensions/decommission/clusterrole.yaml
kubectl apply -f deploy/rbac/extensions/decommission/clusterrolebinding.yaml

# Verify deployment
kubectl get sa -n acm-switchover
kubectl get clusterrole acm-switchover-operator
kubectl get role acm-switchover-operator -n open-cluster-management
# Only after applying the decommission extension above:
kubectl get clusterrole acm-switchover-decommission
```

Decommission additionally reads ClusterServiceVersions, Deployments and ReplicaSets in the
`open-cluster-management` namespace to identify the ACM operator and classify Pod ownership during
teardown. The shipped manifests above already include those reads; RBAC applied from an earlier
version does not, so re-apply it before running decommission.

### Create Service Account (Optional)

For automated execution:

```bash
# Create namespace (if not already present)
kubectl apply -f deploy/rbac/namespace.yaml

# The manifests applied above already created the operator and validator ServiceAccounts and bindings.

# Get token
kubectl create token acm-switchover-operator -n acm-switchover --duration=24h

# Configure context with service account
kubectl config set-credentials acm-switchover --token=<token>
kubectl config set-context acm-switchover-context \
  --cluster=<cluster> \
  --user=acm-switchover
```

## Post-Installation Verification

### Quick Test

```bash
# Activate the virtual environment you created earlier (if using one)
# If you created `.venv`:
source .venv/bin/activate
# OR, if you created `venv`:
source venv/bin/activate

# Run help command
python acm_switchover.py --help

# Expected output: Help text with all options
```

### Enable Bash Completions (oc/kubectl)

We ship bash completions for the main supported entry points and operator scripts, including the Python CLIs, discovery/pre-postflight helpers, and kubeconfig generators.

```bash
# Install completions (auto-detects system vs user install)
./scripts/install-completions.sh

# Or explicitly choose install location:
./scripts/install-completions.sh --user    # ~/.local/share/bash-completion/completions
sudo ./scripts/install-completions.sh --system  # /usr/share/bash-completion/completions

# Verify installation
./scripts/install-completions.sh test-completion
```

Notes:
- Supports both `oc` and `kubectl` automatically.
- Context suggestions are cached for 60s and refreshed automatically.
- SELinux: `restorecon` runs automatically when available; directory defaults pick the context type.
- After install, open a new shell or source your bash completion file.

### Validation Test

```bash
# Run validation against your hubs
python acm_switchover.py \
  --validate-only \
  --primary-context your-primary-hub \
  --secondary-context your-secondary-hub \
  --method passive \
  --old-hub-action secondary

# Expected output: Validation results with ✓ checks
```

### Syntax Check

```bash
# Verify all Python files compile
python3 -m py_compile acm_switchover.py lib/*.py modules/*.py

# No output = success
```

## Directory Structure After Installation

```
rh-acm-switchover/
├── acm_switchover.py          # Main script
├── requirements.txt           # Dependencies
│
├── container-bootstrap/       # Container build resources
│   ├── Containerfile
│   └── get-pip.py
│
├── lib/                       # Core libraries
│   ├── __init__.py
│   ├── kube_client.py
│   └── utils.py
│
├── modules/                   # Switchover modules
│   ├── __init__.py
│   ├── preflight.py
│   ├── primary_prep.py
│   ├── activation.py
│   ├── post_activation.py
│   ├── finalization.py
│   └── decommission.py
│
├── scripts/                   # Helper scripts
│   ├── constants.sh
│   ├── preflight-check.sh
│   └── postflight-check.sh
│
├── docs/                      # Documentation
│   ├── ACM_SWITCHOVER_RUNBOOK.md
│   ├── getting-started/container.md
│   └── ...
│
├── .state/                    # State files (created at runtime)
│   └── switchover-<primary>__<secondary>.json
│
└── venv/                      # Virtual environment (if using venv)
```

## Environment Variables

### Optional Configuration

```bash
# Set default Kubernetes config location
export KUBECONFIG=/path/to/kubeconfig

# Set default state directory
export ACM_SWITCHOVER_STATE_DIR=/path/to/state

# Precedence: --state-file > ACM_SWITCHOVER_STATE_DIR > .state/
# Unsafe values (e.g. path traversal like "../dir") are rejected with an error
# by both the CLI and show_state.py; unset the variable or pass an explicit path.

# Enable debug logging
export ACM_SWITCHOVER_DEBUG=1
```

## Container Deployment

For detailed instructions on building and running the tool as a container, please refer to [container.md](container.md).

The project includes a production-ready `Containerfile` in `container-bootstrap/` and supports:
- Multi-stage builds (UBI 9 minimal base)
- Multi-architecture support (amd64, arm64)
- Pre-installed prerequisites (oc, kubectl, jq)
- Non-root execution

### Published image

Every release from 2.0.0 on publishes a signed container image for `linux/amd64` and
`linux/arm64`. Two registries carry it under the same tags:

- `quay.io/tomazborstnar/acm-switchover`
- `ghcr.io/tomazb/acm-switchover`

| Tag | Example | Points at |
| --- | --- | --- |
| `X.Y.Z` | `2.0.0` | One release. Pin this tag, or the image digest, for a switchover you must be able to repeat or audit. |
| `X.Y` | `2.0` | The most recently published `2.0.z` release. |
| `X` | `2` | The most recently published `2.y.z` release. The examples in this documentation use it. |

The registries also hold `latest` and `sha-<commit>` tags. Even though `main` follows
releases, those tags track unpinned individual workflow builds (including pre-tag `main`
and manual runs) rather than pinned, tag-signed releases; do not run a switchover from
them. Image publishing starts with release 2.0.0. To run an earlier release, build the
image from source.

```bash
podman pull quay.io/tomazborstnar/acm-switchover:2
```

Verify the signature with cosign 2.0 or later. The release workflow of this repository
signs the image through GitHub's identity service, without a stored key. The command
names that workflow and accepts only an image built from a release tag:

```bash
cosign verify \
  --certificate-identity-regexp '^https://github\.com/tomazb/rh-acm-switchover/\.github/workflows/container-build\.yml@refs/tags/v[0-9]+\.[0-9]+\.[0-9]+$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  quay.io/tomazborstnar/acm-switchover:2
```

Each [GitHub Release](https://github.com/tomazb/rh-acm-switchover/releases) from 2.0.0 on carries
the image's SBOM as `sbom.spdx.json`.

### Quick Container Run

```bash
# Using the published image
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  quay.io/tomazborstnar/acm-switchover:2 --help
```

A run that keeps state between containers also mounts a state directory, which you prepare first. See
[State Directory](container.md#2-state-directory-read-write).

## Kubernetes Job Deployment

Create `job.yaml`:

```yaml
apiVersion: batch/v1
kind: Job
metadata:
  name: acm-switchover
  namespace: default
spec:
  template:
    spec:
      serviceAccountName: acm-switchover
      containers:
      - name: switchover
        image: quay.io/tomazborstnar/acm-switchover:2
        args:
        - --primary-context
        - primary-hub
        - --secondary-context
        - secondary-hub
        - --method
        - passive
        - --old-hub-action
        - secondary
        - --verbose
        volumeMounts:
        - name: kubeconfig
          mountPath: /app/.kube
          readOnly: true
        - name: state
          mountPath: /var/lib/acm-switchover
      volumes:
      - name: kubeconfig
        secret:
          secretName: acm-kubeconfig
      - name: state
        persistentVolumeClaim:
          claimName: acm-switchover-state
      restartPolicy: OnFailure
```

## Troubleshooting Installation

### Python Version Issues

```bash
# Check Python version
python3 --version

# If too old, install newer Python
# (method varies by OS)

# Use specific Python version
python3.11 -m venv venv
```

### Dependency Installation Failures

```bash
# Upgrade pip first
pip install --upgrade pip

# Install dependencies one by one
pip install kubernetes
pip install PyYAML
pip install rich
```

### Kubernetes Access Issues

```bash
# Verify kubeconfig
kubectl config view

# Test context access
kubectl --context your-context get nodes

# Check permissions
kubectl --context your-context auth can-i get managedclusters
```

### Permission Denied

```bash
# Make scripts executable
chmod +x acm_switchover.py

# Or run with python explicitly
python acm_switchover.py --help
```

## Upgrade Guide

### Upgrading from Previous Version

Read the [release notes](https://github.com/tomazb/rh-acm-switchover/releases) first. A release can
contain breaking changes. If you installed from a release archive, download the new archive as in
Method 2.

```bash
cd rh-acm-switchover
VERSION=X.Y.Z   # the release you are upgrading to, without the leading "v"
git fetch --tags origin
git checkout "v${VERSION}"

# Update dependencies
source venv/bin/activate
pip install --upgrade -r requirements.txt

# Verify upgrade
python acm_switchover.py --help
```

### Migrating State Files

State files are backward compatible. No migration needed.

If state format changes in future:

```bash
# Backup current state
cp .state/switchover-<primary>__<secondary>.json .state/switchover-<primary>__<secondary>.json.backup

# Run migration script (if provided in future)
python migrate_state.py --input .state/switchover-<primary>__<secondary>.json
```

## Uninstallation

### Remove Virtual Environment Installation

```bash
cd rh-acm-switchover
deactivate  # Exit venv
cd ..
rm -rf rh-acm-switchover
```

### Remove System-Wide Installation

```bash
# Remove from PATH
sudo rm /usr/local/bin/acm-switchover

# Uninstall dependencies (careful - may affect other tools)
sudo pip3 uninstall kubernetes PyYAML rich
```

## Next Steps

After installation:

1. **Review documentation:**
   - [Quick Reference](../operations/quickref.md) - Command cheat sheet
   - [Usage Guide](../operations/usage.md) - Detailed examples
   - [Architecture](../development/architecture.md) - Design details

2. **Run validation:**
   ```bash
   python acm_switchover.py --validate-only \
     --primary-context <your-primary> \
     --secondary-context <your-secondary> \
     --method passive \
     --old-hub-action secondary
   ```

3. **Practice in test environment:**
   - Test full switchover workflow
   - Practice rollback procedure
   - Verify decommission process

4. **Plan production switchover:**
   - Schedule maintenance window
   - Notify stakeholders
   - Prepare rollback plan

## Support

For issues during installation:

- Check [Troubleshooting](#troubleshooting-installation) section above
- Review error messages carefully
- Verify all prerequisites are met
- Open an issue on GitHub with:
  - Python version
  - Operating system
  - Error messages
  - Steps to reproduce
