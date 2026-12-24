# Container Usage Guide

## Published image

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

## Prerequisites Included in Container

The container image includes:

- **Python 3.12** - Runtime environment
- **OpenShift CLI (oc)** - Kubernetes API client (stable-5.0)
- **kubectl** - Kubernetes command-line tool (via oc)
- **jq** - JSON processor for debugging
- **curl** - HTTP client for downloads
- **Python packages**:
  - `kubernetes>=29.0.0`
  - `PyYAML>=6.0`
  - `rich>=13.0.0`
  - `tenacity>=8.2.0`

## Image Details

- **Base Image**: Red Hat UBI 9 Minimal
- **Architectures**: linux/amd64, linux/arm64
- **User**: Non-root (UID 1001)
- **Size**: ~200-250MB compressed

## Quick Start

### Basic Usage

```bash
# Display help
podman run --rm quay.io/tomazborstnar/acm-switchover:2 --help

# Validate switchover prerequisites
podman run --rm \
  -v ~/.kube:/app/.kube:ro \
  quay.io/tomazborstnar/acm-switchover:2 \
  --validate-only \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --method passive \
  --old-hub-action secondary
```

## Volume Mounts

### Required Volumes

#### 1. Kubeconfig (Read-Only)

Mount your Kubernetes configuration:

```bash
-v ~/.kube:/app/.kube:ro
```

**Alternative**: Use custom kubeconfig location:

```bash
-v /path/to/kubeconfig:/config:ro \
-e KUBECONFIG=/config/kubeconfig
```

#### 2. State Directory (Read-Write)

Mount a directory for state persistence:

```bash
-v ./state:/var/lib/acm-switchover
```

This ensures state files survive container restarts and enable resume capability.

Podman does not create the directory, and the container's user (UID 1001, group 0) must be able to
write to it. Prepare it once, in the directory you run the examples from:

```bash
mkdir -p state
chmod g+rwx state
```

This is enough for rootless podman, where the container's group 0 is your own group. When containers
run as root on the host, run `sudo chown 1001:0 state` instead of the `chmod`.

## Complete Examples

### 1. Validation Only

```bash
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  quay.io/tomazborstnar/acm-switchover:2 \
  --validate-only \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --method passive \
  --old-hub-action secondary
```

### 2. Dry-Run Mode

```bash
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  -v "$(pwd)/state:/var/lib/acm-switchover" \
  quay.io/tomazborstnar/acm-switchover:2 \
  --dry-run \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --method passive \
  --old-hub-action secondary
```

### 3. Execute Switchover (Passive Sync)

```bash
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  -v "$(pwd)/state:/var/lib/acm-switchover" \
  quay.io/tomazborstnar/acm-switchover:2 \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --method passive \
  --old-hub-action secondary
```

### 4. Execute Switchover (Full Restore)

```bash
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  -v "$(pwd)/state:/var/lib/acm-switchover" \
  quay.io/tomazborstnar/acm-switchover:2 \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --method full \
  --old-hub-action secondary
```

### 5. Reverse Switchover (Switch Back to Original Primary)

To switch back to your original primary hub after a successful switchover, perform a reverse switchover by swapping the context values:

```bash
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  -v "$(pwd)/state:/var/lib/acm-switchover" \
  quay.io/tomazborstnar/acm-switchover:2 \
  --primary-context secondary-hub \
  --secondary-context primary-hub \
  --method passive \
  --old-hub-action secondary
```

> **Note**: The `--rollback` flag was removed in v1.3.0. Use a reverse switchover instead.

### 6. Decommission Old Hub

```bash
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  quay.io/tomazborstnar/acm-switchover:2 \
  --decommission \
  --primary-context old-hub
```

### 7. Resume from Interruption

```bash
# State is automatically resumed from the default state directory.
# In containers, set ACM_SWITCHOVER_STATE_DIR to control where state is written.
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  -v "$(pwd)/state:/var/lib/acm-switchover" \
  -e ACM_SWITCHOVER_STATE_DIR=/var/lib/acm-switchover \
  quay.io/tomazborstnar/acm-switchover:2 \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --method passive \
  --old-hub-action secondary
```

## Environment Variables

### Supported Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `KUBECONFIG` | `/app/.kube/config` | Path to Kubernetes config file |
| `ACM_SWITCHOVER_STATE_DIR` | `/var/lib/acm-switchover` | Directory for state files |
| `PYTHONUNBUFFERED` | `1` | Disable Python output buffering |
| `LOG_LEVEL` | - | Set logging verbosity (not implemented yet) |

### Example with Environment Variables

```bash
podman run -it --rm \
  -v /custom/kubeconfig:/config:ro \
  -v "$(pwd)/state:/var/lib/acm-switchover/custom" \
  -e KUBECONFIG=/config/config \
  -e ACM_SWITCHOVER_STATE_DIR=/var/lib/acm-switchover/custom \
  quay.io/tomazborstnar/acm-switchover:2 \
  --validate-only \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --method passive \
  --old-hub-action secondary
```

## Advanced Usage

### Running with Verbose Logging

```bash
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  -v "$(pwd)/state:/var/lib/acm-switchover" \
  quay.io/tomazborstnar/acm-switchover:2 \
  --verbose \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --method passive \
  --old-hub-action secondary
```

### Using Specific Version

```bash
# Pin one release
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  quay.io/tomazborstnar/acm-switchover:2.0.0 \
  --help

# Follow the 2.0 patch releases
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  quay.io/tomazborstnar/acm-switchover:2.0 \
  --help
```

### Interactive Shell (Debugging)

```bash
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  --entrypoint /bin/bash \
  quay.io/tomazborstnar/acm-switchover:2

# Inside container:
$ oc version
$ jq --version
$ python3 acm_switchover.py --help
```

### Inspect Container Prerequisites

```bash
# Check installed tools
podman run --rm --entrypoint sh quay.io/tomazborstnar/acm-switchover:2 \
  -c "oc version --client && jq --version && python3 --version"
```

## OpenShift/Kubernetes Integration

### Running as a Job

```yaml
apiVersion: batch/v1
kind: Job
metadata:
  name: acm-switchover-validate
  namespace: acm-automation
spec:
  template:
    spec:
      containers:
      - name: acm-switchover
        image: quay.io/tomazborstnar/acm-switchover:2
        args:
          - "--validate-only"
          - "--primary-context"
          - "primary-hub"
          - "--secondary-context"
          - "secondary-hub"
          - "--method"
          - "passive"
          - "--old-hub-action"
          - "secondary"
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
      restartPolicy: Never
  backoffLimit: 3
```

### Running as a CronJob

```yaml
apiVersion: batch/v1
kind: CronJob
metadata:
  name: acm-switchover-validation
  namespace: acm-automation
spec:
  schedule: "0 2 * * *"  # Daily at 2 AM
  jobTemplate:
    spec:
      template:
        spec:
          containers:
          - name: acm-switchover
            image: quay.io/tomazborstnar/acm-switchover:2
            args:
              - "--validate-only"
              - "--primary-context"
              - "primary-hub"
              - "--secondary-context"
              - "secondary-hub"
              - "--method"
              - "passive"
              - "--old-hub-action"
              - "secondary"
            volumeMounts:
            - name: kubeconfig
              mountPath: /app/.kube
              readOnly: true
          volumes:
          - name: kubeconfig
            secret:
              secretName: acm-kubeconfig
          restartPolicy: OnFailure
```

## Security Considerations

### Non-Root User

The container runs as a non-root user (UID 1001) for security:

```bash
# Verify non-root execution
podman run --rm --entrypoint id quay.io/tomazborstnar/acm-switchover:2
# Output: uid=1001(acm-switchover) gid=0(root) groups=0(root)
```

### Read-Only Kubeconfig

Always mount kubeconfig as read-only:

```bash
-v ~/.kube:/app/.kube:ro  # Note the :ro flag
```

### Rootless Podman

Use rootless podman for additional security:

```bash
# Run as regular user (no sudo)
podman run --rm \
  -v ~/.kube:/app/.kube:ro \
  quay.io/tomazborstnar/acm-switchover:2 --help
```

### Image Verification

To verify the image signature and find the SBOM, see [Published image](#published-image).

## Troubleshooting

### Permission Denied on State Directory

```bash
# Ensure the state directory exists and is writable (see "State Directory" above)
mkdir -p state
chmod g+rwx state

podman run -it --rm \
  -v "$(pwd)/state:/var/lib/acm-switchover" \
  quay.io/tomazborstnar/acm-switchover:2 --help
```

### Kubeconfig Not Found

```bash
# Verify kubeconfig path
ls -la ~/.kube/config

# Use explicit KUBECONFIG
podman run -it --rm \
  -v ~/.kube:/config:ro \
  -e KUBECONFIG=/config/config \
  quay.io/tomazborstnar/acm-switchover:2 \
  --validate-only \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --method passive \
  --old-hub-action secondary
```

### Context Not Found

```bash
# List available contexts in container
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  --entrypoint oc \
  quay.io/tomazborstnar/acm-switchover:2 \
  config get-contexts
```

### SELinux Issues (RHEL/Fedora)

```bash
# Add :Z flag for SELinux relabeling
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro,Z \
  -v "$(pwd)/state:/var/lib/acm-switchover:Z" \
  quay.io/tomazborstnar/acm-switchover:2 --help
```

## Building Custom Image

### Build from Source

```bash
# Clone repository
git clone https://github.com/tomazb/rh-acm-switchover.git
cd rh-acm-switchover

# Build with podman
podman build -f container-bootstrap/Containerfile -t localhost/acm-switchover:custom .

# Build with docker
docker build -f container-bootstrap/Containerfile -t localhost/acm-switchover:custom .
```

To run a locally built image, use its name, for example `localhost/acm-switchover:custom`, in place of the
published image name in the examples in this guide.

### Build Multi-Arch Image

```bash
# Build for both architectures into a local manifest list
podman build --platform linux/amd64,linux/arm64 \
  -f container-bootstrap/Containerfile \
  --manifest localhost/acm-switchover:multi-arch .
```

Building for an architecture other than the host's runs the `RUN` steps under emulation, so the build host
needs `qemu-user-static`.

### Customize OC Stream

The image ships `stable-5.0`, the newest supported OpenShift client stream. Red Hat says a newer
`oc` client on an older server "might provide options and features that might not be compatible
with the accessed server." [Red Hat OpenShift CLI compatibility matrix](https://docs.redhat.com/en/documentation/openshift_container_platform/5.0/html/cli_tools/openshift-cli-oc)

Use `--build-arg OC_VERSION=<X.Y>` to build an image with the client stream that matches your hub.

```bash
# Build for an OpenShift 4.21 hub
podman build \
  --build-arg OC_VERSION=4.21 \
  -f container-bootstrap/Containerfile \
  -t localhost/acm-switchover:oc421 .
```

By default, the build downloads the matching checksum from the same OpenShift mirror stream before
extracting the archive. To pin a specific archive checksum, override
`OPENSHIFT_CLIENT_LINUX_AMD64_SHA256` and `OPENSHIFT_CLIENT_LINUX_ARM64_SHA256`.

The image also verifies `jq` during the build. Override `JQ_VERSION` only together with the matching
`JQ_LINUX_AMD64_SHA256` and `JQ_LINUX_ARM64_SHA256` values from the upstream jq checksum file.

## Best Practices

1. **Pin an exact release tag** (`X.Y.Z`) or the image digest in production
2. **Mount kubeconfig read-only** (`:ro`) for security
3. **Use validate-only mode** first to check prerequisites
4. **Persist state directory** to enable resume capability
5. **Use non-root user** (default) for better security

## Related Documentation

- **[Quick Reference](../operations/quickref.md)** - Command cheat sheet (includes container commands)
- **[CI/CD Setup](../development/ci.md)** - Guide for setting up the build pipeline
- **[Usage Guide](../operations/usage.md)** - General usage scenarios and examples
- **[Changelog](../../CHANGELOG.md)** - Release history
- **[Releases](https://github.com/tomazb/rh-acm-switchover/releases)** - Published releases


## Support

For issues or questions:

- GitHub Issues: <https://github.com/tomazb/rh-acm-switchover/issues>
- Documentation: [docs/README.md](../README.md)
