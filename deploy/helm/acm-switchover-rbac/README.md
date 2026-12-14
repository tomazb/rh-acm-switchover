# ACM Switchover RBAC Helm Chart

> **Collection users:** This Helm chart is an implementation asset consumed internally by the
> `tomazb.acm_switchover.rbac_bootstrap` role via `playbooks/rbac_bootstrap.yml`. Use the
> collection playbook as your primary interface rather than running Helm directly. Direct Helm
> usage remains supported for operators who prefer Helm as their manifest delivery mechanism.

This Helm chart deploys RBAC resources for the ACM Switchover automation tool.

## TL;DR

```bash
helm install acm-switchover-rbac ./deploy/helm/acm-switchover-rbac
```

## Introduction

This chart bootstraps RBAC resources required for ACM Switchover operations on a Kubernetes cluster using the Helm package manager.

## Prerequisites

- Kubernetes 1.19+
- Helm 3.0+
- ACM (Advanced Cluster Management) installed, on a [supported version](../../../ansible_collections/tomazb/acm_switchover/docs/compatibility.md#acm-mce-and-openshift)

## Installing the Chart

### Install with default configuration

```bash
helm install acm-switchover-rbac ./deploy/helm/acm-switchover-rbac
```

### Install in custom namespace

```bash
helm install acm-switchover-rbac ./deploy/helm/acm-switchover-rbac \
  --set namespace=my-custom-namespace
```

### Install on a hub without Observability

Set `role.createObservability=false` to omit the operator and validator Roles and
RoleBindings in the Observability namespace.

```bash
helm install acm-switchover-rbac ./deploy/helm/acm-switchover-rbac \
  --set role.createObservability=false
```

### Install with custom ACM namespaces

If your ACM installation uses custom namespaces:

```bash
helm install acm-switchover-rbac ./deploy/helm/acm-switchover-rbac \
  --set role.namespaces.acm=my-acm-namespace \
  --set role.namespaces.backup=my-backup-namespace \
  --set role.namespaces.observability=my-observability-namespace \
  --set role.namespaces.mce=my-mce-namespace
```

## Uninstalling the Chart

```bash
helm uninstall acm-switchover-rbac
```

This removes all Kubernetes resources associated with the chart. It does not remove an opt-in
extension applied outside the chart, by `setup-rbac.sh` or the collection's `rbac_bootstrap`; see
[Cleanup](../../../docs/deployment/rbac-deployment.md#cleanup).

## Configuration

The following table lists the configurable parameters and their default values.

| Parameter | Description | Default |
|-----------|-------------|---------|
| `namespace` | Namespace for service accounts | `acm-switchover` |
| `serviceAccount.create` | Create service accounts | `true` |
| `serviceAccount.operator.name` | Operator service account name | `acm-switchover-operator` |
| `serviceAccount.operator.annotations` | Operator service account annotations | `{}` |
| `serviceAccount.operator.labels` | Operator service account labels | `{}` |
| `serviceAccount.validator.name` | Validator service account name | `acm-switchover-validator` |
| `serviceAccount.validator.annotations` | Validator service account annotations | `{}` |
| `serviceAccount.validator.labels` | Validator service account labels | `{}` |
| `clusterRole.create` | Create cluster roles | `true` |
| `clusterRole.operator.name` | Operator cluster role name | `acm-switchover-operator` |
| `clusterRole.validator.name` | Validator cluster role name | `acm-switchover-validator` |
| `clusterRole.importSecretRead.name` | Opt-in import Secret read cluster role and binding name | `acm-switchover-import-secret-read` |
| `clusterRoleBinding.create` | Create cluster role bindings | `true` |
| `role.create` | Create namespace-scoped roles | `true` |
| `role.createObservability` | Include the Observability Roles and RoleBindings | `true` |
| `role.namespaces.acm` | ACM namespace | `open-cluster-management` |
| `role.namespaces.backup` | ACM backup namespace | `open-cluster-management-backup` |
| `role.namespaces.observability` | ACM observability namespace | `open-cluster-management-observability` |
| `role.namespaces.mce` | Multicluster engine namespace | `multicluster-engine` |
| `roleBinding.create` | Create role bindings | `true` |
| `commonLabels` | Labels applied to all resources | See values.yaml |
| `commonAnnotations` | Annotations applied to all resources | `{}` |
| `environment` | Environment designation | `production` |
| `rbac.enabled` | Enable RBAC resource creation | `true` |
| `rbac.customOperatorRules` | Additional operator ClusterRole rules (cluster-wide; not checked; never add `secrets` or `*`) | `[]` |
| `rbac.customValidatorRules` | Additional read-only validator ClusterRole rules; verbs are limited to `get`, `list`, and `watch`, resources are not checked (never add `secrets` or `*`) | `[]` |
| `rbac.includeImportSecretReadClusterRole` | Add the opt-in import Secret read ClusterRole and ClusterRoleBinding: cluster-wide `get` on `secrets` for the operator service account | `false` |

The on/off parameters (every `*.create`, `role.createObservability`, `rbac.enabled` and both
`rbac.include*ClusterRole` switches) must be booleans. The templates read any non-empty string,
`"false"` included, as true, so `values.schema.json` refuses a string such as
`--set-string rbac.includeImportSecretReadClusterRole=false`. Pass them with `--set` or as YAML
`true`/`false`. A release whose stored values already hold such a string now fails an upgrade
that keeps them (`--reset-then-reuse-values` or `--reuse-values`); set the toggle again with
`--set <toggle>=false` (or `true`) in that upgrade.

## Examples

### Production Deployment with Annotations

```bash
helm install acm-switchover-rbac ./deploy/helm/acm-switchover-rbac \
  --set environment=production \
  --set serviceAccount.operator.annotations."vault\.hashicorp\.com/role"=acm-switchover \
  --set serviceAccount.operator.annotations."eks\.amazonaws\.com/role-arn"=arn:aws:iam::123456789012:role/acm-switchover
```

### Development Deployment

```bash
helm install acm-switchover-rbac ./deploy/helm/acm-switchover-rbac \
  --set environment=development \
  --set commonLabels."environment"=dev
```

### Add Custom Permissions

Create a `custom-values.yaml` file:

```yaml
rbac:
  customOperatorRules:
    - apiGroups: ["custom.example.com"]
      resources: ["customresources"]
      verbs: ["get", "list", "create"]
```

Operator custom rules may include the mutating verbs required by your environment.
Validator custom rules are always read-only: `rbac.customValidatorRules` accepts only
`get`, `list`, and `watch`. Helm rendering fails if validator custom rules include
mutating verbs such as `create`, `update`, `patch`, `delete`, or `*`.

The chart does not check the `apiGroups` or `resources` of custom rules, in either list, and
it does not check the verbs of `rbac.customOperatorRules` at all. Both lists are added to a
ClusterRole, so every custom rule applies in every namespace. **Do not add `secrets` or `*` to
either list.** A Secret rule there lets the service account read credentials anywhere on the
hub, including the Velero/OADP cloud credentials in `open-cluster-management-backup`, which the
shipped Roles deliberately leave out. The tool itself needs no custom rule.

```yaml
rbac:
  customValidatorRules:
    - apiGroups: ["custom.example.com"]
      resources: ["customresources"]
      verbs: ["get", "list", "watch"]
```

Install with custom values:

```bash
helm install acm-switchover-rbac ./deploy/helm/acm-switchover-rbac \
  -f custom-values.yaml
```

### Opt-in Import Secret Read Extension

Klusterlet verification after activation reads Secret `<cluster>-import` in each mapped
managed cluster's namespace on the new hub. The baseline operator role does not grant that
read. On the hub that becomes active, when managed clusters are mapped for klusterlet
verification, add the extension to the existing release:

```bash
helm upgrade acm-switchover-rbac ./deploy/helm/acm-switchover-rbac --reset-then-reuse-values \
  --set rbac.includeImportSecretReadClusterRole=true
```

`--reset-then-reuse-values` (Helm 3.14 or later) keeps the release's settings and takes the
chart defaults for values added since, such as `clusterRole.importSecretRead.name`.
`--reuse-values` alone keeps the defaults of the chart the release was installed from, so the
render fails on that missing name. With a Helm older than 3.14, use `--reuse-values` and add
`--set clusterRole.importSecretRead.name=acm-switchover-import-secret-read`.

For a new release, pass the same `--set` to `helm install`.

It renders one ClusterRole and one ClusterRoleBinding named
`acm-switchover-import-secret-read`, bound to the operator service account only. The rule is
`get` on `secrets` in every namespace, without `resourceNames`, `list` or `watch`: the
service account can read any Secret it names on that hub, including credentials. See
[RBAC requirements](../../../docs/deployment/rbac-requirements.md#optional-import-secret-read-extension)
before enabling it, and consider removing it once the switchover is finished. The validator
role never receives it, and the ACM policy in `deploy/acm-policies/` does not include it.

### Disable Certain Resources

```bash
# Install without ClusterRoles (use existing ones)
helm install acm-switchover-rbac ./deploy/helm/acm-switchover-rbac \
  --set clusterRole.create=false
```

## Using the Service Accounts

### Get Service Account Token

```bash
# Get operator token
kubectl create token acm-switchover-operator \
  -n acm-switchover \
  --duration=24h

# Get validator token
kubectl create token acm-switchover-validator \
  -n acm-switchover \
  --duration=24h
```

### Create kubeconfig for Service Account

```bash
# Create kubeconfig with operator permissions
kubectl config set-credentials acm-switchover-operator \
  --token=$(kubectl create token acm-switchover-operator -n acm-switchover --duration=24h)

kubectl config set-context acm-switchover \
  --cluster=your-cluster \
  --user=acm-switchover-operator

# Use the context
kubectl config use-context acm-switchover
```

### Run as Pod with Service Account

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: acm-switchover
  namespace: acm-switchover
spec:
  serviceAccountName: acm-switchover-operator
  containers:
  - name: switchover
    image: quay.io/tomazborstnar/acm-switchover:2
    args:
      - --primary-context=primary-hub
      - --secondary-context=secondary-hub
      - --method=passive
      - --old-hub-action=secondary
```

## Verification

### Verify Resources Created

```bash
# Check namespace
helm status acm-switchover-rbac

# List all resources
kubectl get sa,clusterrole,role,clusterrolebinding,rolebinding \
  -l app.kubernetes.io/name=acm-switchover-rbac

# Verify service accounts
kubectl get sa -n acm-switchover
```

### Test Permissions

```bash
# Test operator permissions
kubectl auth can-i list managedclusters \
  --as=system:serviceaccount:acm-switchover:acm-switchover-operator

# Test validator permissions (should be read-only)
kubectl auth can-i patch managedclusters \
  --as=system:serviceaccount:acm-switchover:acm-switchover-validator
# Should return "no"

kubectl auth can-i get managedclusters \
  --as=system:serviceaccount:acm-switchover:acm-switchover-validator
# Should return "yes"
```

## Upgrading

```bash
# Upgrade to new version
helm upgrade acm-switchover-rbac ./deploy/helm/acm-switchover-rbac

# Upgrade with new values
helm upgrade acm-switchover-rbac ./deploy/helm/acm-switchover-rbac \
  --set environment=staging
```

An upgrade from a chart before #694 replaces the rule lists of both profiles' Roles, which removes
the backup-namespace `secrets` and `configmaps` rules and narrows the observability `secrets` rule
to `thanos-object-storage`. Where the ACM policy (`deploy/acm-policies/policy-rbac.yaml`) also
governs the hub, an older policy that enforces puts the old rules back: follow
[Policy-governed hubs](../../../docs/deployment/rbac-deployment.md#policy-governed-hubs) first.
[Verify the Roles](../../../docs/deployment/rbac-deployment.md#verify-the-roles) gives the check;
run it with the release's Role names and namespaces (`helm get values <release> --all`).

## Troubleshooting

### Chart Installation Fails

```bash
# Dry-run to see what would be created
helm install acm-switchover-rbac ./deploy/helm/acm-switchover-rbac --dry-run --debug

# Template chart to see generated manifests
helm template acm-switchover-rbac ./deploy/helm/acm-switchover-rbac
```

### Permission Denied Errors

```bash
# Verify RBAC resources exist
kubectl get clusterrole acm-switchover-operator -o yaml

# Check role bindings
kubectl get rolebinding -n open-cluster-management-backup

# Test specific permission
kubectl auth can-i <verb> <resource> \
  --as=system:serviceaccount:acm-switchover:acm-switchover-operator
```

### Missing Namespaces

For a hub without Observability, leave its namespace absent and set
`role.createObservability=false`. Both form factors use the namespace as an
Observability signal during switchover, so manually creating an empty namespace
triggers checks for components that are missing. If another ACM namespace is absent,
verify that the corresponding component is installed and ready before installing the chart.

## License

MIT License - See repository LICENSE file

## Links

- [GitHub Repository](https://github.com/tomazb/rh-acm-switchover)
- [RBAC Requirements Documentation](../../../docs/deployment/rbac-requirements.md)
- [ACM Documentation](https://access.redhat.com/documentation/en-us/red_hat_advanced_cluster_management_for_kubernetes/)
