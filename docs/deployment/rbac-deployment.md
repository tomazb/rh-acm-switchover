# RBAC Deployment Guide

This guide provides step-by-step instructions for deploying RBAC resources for the ACM Switchover tool.

## Table of Contents

1. [Prerequisites](#prerequisites)
2. [Deployment Options](#deployment-options)
3. [Quick Start](#quick-start)
4. [Deployment Methods](#deployment-methods)
5. [Upgrading RBAC Installed Before #694](#upgrading-rbac-installed-before-694)
6. [Validation](#validation)
7. [Usage](#usage)
8. [Troubleshooting](#troubleshooting)

## Prerequisites

- Kubernetes 1.19+ or OpenShift 4.11+
- ACM (Advanced Cluster Management) installed, on a [supported version](../../ansible_collections/tomazb/acm_switchover/docs/compatibility.md#acm-mce-and-openshift)
- `kubectl` or `oc` CLI configured
- Cluster admin privileges to create RBAC resources

## Deployment Options

Choose the deployment method that best fits your environment:

| Method | Best For | Complexity |
|--------|----------|------------|
| **kubectl apply** | Quick testing, simple deployments | Low |
| **Helm** | Template-based deployments, version management | Medium |
| **ACM Policy** | Multi-cluster governance, automated compliance | High |

## Quick Start

### Ansible Collection Bootstrap (Recommended)

The recommended operator path is the collection RBAC bootstrap playbook. It
applies the same least-privilege manifest set as `deploy/rbac/`, can generate a
service-account kubeconfig, and can validate the applied permissions through the
collection RBAC validator.

On a hub without Observability, the playbook reports the missing namespace, skips its
Roles and RoleBindings, and validates the remaining permissions when validation is enabled.

```bash
# Clone repository
git clone https://github.com/tomazb/rh-acm-switchover.git
cd rh-acm-switchover

# Bootstrap operator RBAC on a hub with an admin kubeconfig
ansible-playbook ansible_collections/tomazb/acm_switchover/playbooks/rbac_bootstrap.yml \
  -i ansible_collections/tomazb/acm_switchover/examples/inventory.yml \
  -e '{"acm_switchover_hubs":{"primary":{"kubeconfig":"/home/admin/.kube/admin.yaml","context":"primary-hub"}}}' \
  -e '{"acm_switchover_rbac_bootstrap":{"role":"operator","include_decommission":false,"include_import_secret_read":false,"generate_kubeconfigs":true,"validate_permissions":true,"token_duration":"24h","output_dir":"./kubeconfigs"}}'

# The playbook will:
# 1. Deploy selected RBAC resources (namespace, SA, roles, bindings)
# 2. Generate role-specific kubeconfig files with unique user names
# 3. Validate selected role permissions with the collection RBAC validator
```

The shipped inventory loads `examples/group_vars/all.yml`, whose `acm_switchover_execution`
sets `mode: execute`. `acm_switchover_rbac_bootstrap` above carries every key the
[variable reference](../../ansible_collections/tomazb/acm_switchover/docs/variable-reference.md#supplying-a-settings-dictionary)
lists for it: Ansible replaces a supplied dictionary as a whole, so the playbook refuses one
that leaves a key out, naming the key. To preview the bootstrap, or to change any execution
setting, supply the whole `acm_switchover_execution` dictionary from that example with your
values (for example `"mode":"dry_run"`), not one key.

The collection kubeconfig generator sanitizes context names containing `/` or
`:` for safe output filenames while using the original value for all cluster API
operations. For example, context `admin/api-prod.example.com:6443` generates a
file such as `kubeconfigs/admin_api-prod.example.com_6443-operator.yaml`.
Use an absolute kubeconfig path in JSON extra-vars; shell shortcuts such as `~`
are not expanded inside quoted JSON values.

Both `acm_switchover_hubs.primary.kubeconfig` and `acm_switchover_hubs.primary.context` are
required. Without either, or with an empty value, the playbook refuses before any cluster
request and names the missing field; it never applies RBAC to the kubeconfig's
`current-context` (#714), just as `setup-rbac.sh` and `acm_switchover.py --setup` require
`--admin-kubeconfig` and `--context` / `--primary-context`.

Set `acm_switchover_rbac_bootstrap.role` to `operator`, `validator`, or `both`.
The `both` profile applies both role-specific manifest sets and generates both
`<context>-operator.yaml` and `<context>-validator.yaml` when kubeconfig
generation is enabled. The baseline operator role includes the
`MultiClusterObservability` delete permission used by normal old-hub
finalization when observability is present; it does not include `ManagedCluster`
or `MultiClusterHub` delete permissions for decommission. Set
`acm_switchover_rbac_bootstrap.include_decommission=true` only for service
accounts that must run old-hub teardown; it is valid with `role: operator` or
`role: both`. Set `acm_switchover_rbac_bootstrap.include_import_secret_read=true`
on the hub that becomes active when managed clusters are mapped for klusterlet
verification: it applies the opt-in import Secret read extension (cluster-wide
`get` on Secrets, see
[RBAC requirements](rbac-requirements.md#optional-import-secret-read-extension)).
It is valid with `role: operator` or `role: both`.

To upgrade RBAC installed before #694, re-run the playbook for every profile installed on the hub
(`role: both` where both are); a run for one profile leaves the other's Roles unchanged. See
[Upgrading RBAC installed before #694](#upgrading-rbac-installed-before-694).

### Deprecated Bash Bootstrap

The legacy `scripts/setup-rbac.sh` wrapper remains for Python CLI compatibility,
but active operator guidance should prefer `playbooks/rbac_bootstrap.yml`.
The wrapper and Python `--setup` use the same namespace check and skip. Manifest
filtering uses Mike Farah's `yq` or Python 3 with PyYAML.

```bash
./scripts/setup-rbac.sh \
  --admin-kubeconfig ~/.kube/admin.yaml \
  --context primary-hub \
  --role operator
```

For legacy multi-hub script setup:

```bash
# Setup both hubs
./scripts/setup-rbac.sh --admin-kubeconfig ~/.kube/admin.yaml --context hub1 --role operator
./scripts/setup-rbac.sh --admin-kubeconfig ~/.kube/admin.yaml --context hub2 --role operator

# Generate merged kubeconfig for both hubs
./scripts/generate-merged-kubeconfig.sh \
  --output ~/switchover.yaml \
  hub1:operator,hub2:operator

# Use merged kubeconfig for switchover
export KUBECONFIG=~/switchover.yaml
python acm_switchover.py \
  --primary-context hub1-operator@... \
  --secondary-context hub2-operator@... \
  --method passive \
  --validate-only
```

### Python-Based Setup

You can also use the Python tool directly:

```bash
python acm_switchover.py \
  --setup \
  --admin-kubeconfig ~/.kube/admin.yaml \
  --primary-context primary-hub \
  --role operator \
  --method passive \
  --old-hub-action secondary
```

### Option 1: Direct kubectl/oc Apply

The raw manifests include the Observability Roles and RoleBindings. Use collection
bootstrap or the Helm option below on hubs without Observability.

```bash
# Clone repository
git clone https://github.com/tomazb/rh-acm-switchover.git
cd rh-acm-switchover

# Apply baseline RBAC resources
kubectl apply -f deploy/rbac/namespace.yaml
kubectl apply -f deploy/rbac/serviceaccount.yaml
kubectl apply -f deploy/rbac/clusterrole.yaml
kubectl apply -f deploy/rbac/clusterrolebinding.yaml
kubectl apply -f deploy/rbac/role.yaml
kubectl apply -f deploy/rbac/rolebinding.yaml

# Verify deployment
kubectl get sa,clusterrole,role -n acm-switchover
```

### Option 2: Helm

```bash
# Install Helm chart
helm install acm-switchover-rbac deploy/helm/acm-switchover-rbac/

# Install with optional decommission ClusterRole/ClusterRoleBinding
helm install acm-switchover-rbac deploy/helm/acm-switchover-rbac/ \
  --set rbac.includeDecommissionClusterRole=true

# On the hub that becomes active, with managed clusters mapped for klusterlet
# verification: add the opt-in import Secret read ClusterRole/ClusterRoleBinding
# to the existing release (use helm install with the same --set for a new release).
# --reset-then-reuse-values (Helm 3.14 or later) takes the chart defaults for values
# added since the release was installed; for an older Helm, see the chart README.
helm upgrade acm-switchover-rbac deploy/helm/acm-switchover-rbac/ --reset-then-reuse-values \
  --set rbac.includeImportSecretReadClusterRole=true

# Verify
helm status acm-switchover-rbac
kubectl get sa -n acm-switchover
```

## Deployment Methods

### Method 1: kubectl/oc Direct Apply

#### Step 1: Create Namespace

```bash
kubectl apply -f deploy/rbac/namespace.yaml
```

#### Step 2: Create Service Accounts

```bash
kubectl apply -f deploy/rbac/serviceaccount.yaml
```

#### Step 3: Create RBAC Resources

```bash
# Create ClusterRoles
kubectl apply -f deploy/rbac/clusterrole.yaml

# Create ClusterRoleBindings
kubectl apply -f deploy/rbac/clusterrolebinding.yaml

# Create namespace-scoped Roles
kubectl apply -f deploy/rbac/role.yaml

# Create RoleBindings
kubectl apply -f deploy/rbac/rolebinding.yaml
```

If the operator service account also needs old-hub teardown permissions for `ManagedCluster` and `MultiClusterHub` removal, apply the optional decommission extension too:

```bash
kubectl apply -f deploy/rbac/extensions/decommission/clusterrole.yaml
kubectl apply -f deploy/rbac/extensions/decommission/clusterrolebinding.yaml
```

In the `open-cluster-management` namespace the baseline operator Role carries the
namespaced `multiclusterhubs` list rule plus the decommission reads: `get` and `list` on
`clusterserviceversions`, `get` on `deployments` and `get` on `replicasets`. The
ClusterServiceVersion and Deployment reads capture the ACM operator identity before
teardown mutates anything and the ReplicaSet read classifies Pod ownership during the
drain; all three rules are read-only and operator-only, and
the validator Role in that namespace has none of them. No baseline namespace Role carries
any `delete` verb for the decommission families (`managedclusters`, `multiclusterhubs`,
`multiclusterobservabilities`). The baseline ClusterRole includes
`delete` on `multiclusterobservabilities` for normal finalization cleanup, and
the optional extension also carries the Hive `clusterdeployments` read used by
the decommission `preserveOnDelete` safety gate as `list` plus the named reads and
deletes needed to complete decommission. The extension grants `get` as well as
`delete` on `multiclusterobservabilities` so that it is self-consistent with the calls the
standalone teardown makes -- it reads the named MultiClusterObservability before deleting it
and again for its final absence proof. The same extension grants `get` as well as `delete` on
`managedclusters` for the UID-preconditioned ManagedCluster teardown named-GET and absence-proof
path (`list` stays on the baseline operator role). It grants `get` as well as `delete` on
`multiclusterhubs` for the same reason: the standalone teardown reads the named
MultiClusterHub before the UID-preconditioned delete and again for its absence proof.
MultiClusterHub is a namespace-scoped resource in `open-cluster-management`, and this
ClusterRole reaches it there without naming the namespace; `list` stays on the baseline
operator role. The baseline operator ClusterRole is bound to the same
service account and also grants those reads; the extension lists them so a validator or
certification run that inspects the extension alone still sees them.

On the hub that becomes active, when managed clusters are mapped for klusterlet
verification, apply the optional import Secret read extension too. Klusterlet verification
after activation reads Secret `<cluster>-import` in each mapped cluster's namespace there,
and the baseline role does not grant that read. The extension grants `get` on `secrets`
cluster-wide to the operator service account, so read
[its security note](rbac-requirements.md#optional-import-secret-read-extension) first:

```bash
kubectl apply -f deploy/rbac/extensions/import-secret-read/clusterrole.yaml
kubectl apply -f deploy/rbac/extensions/import-secret-read/clusterrolebinding.yaml
```

#### Step 4: Verify

```bash
kubectl get namespace acm-switchover
kubectl get sa -n acm-switchover
kubectl get clusterrole | grep acm-switchover
kubectl get role -n open-cluster-management-backup
```

### Method 2: Helm

#### Basic Installation

```bash
# Install with defaults
helm install acm-switchover-rbac deploy/helm/acm-switchover-rbac/

# Install in custom namespace
helm install acm-switchover-rbac deploy/helm/acm-switchover-rbac/ \
  --set namespace=my-namespace
```

#### Custom Values

On a hub without Observability, set `role.createObservability=false` to omit the
Observability Roles and RoleBindings.

Create a `values.yaml` file:

```yaml
# custom-values.yaml
namespace: acm-switchover

serviceAccount:
  operator:
    annotations:
      description: "My custom operator SA"

role:
  namespaces:
    backup: my-custom-backup-namespace
    observability: my-custom-observability-namespace
    mce: my-custom-mce-namespace

commonLabels:
  environment: production
  team: platform
```

Install with custom values:

```bash
helm install acm-switchover-rbac deploy/helm/acm-switchover-rbac/ \
  -f custom-values.yaml
```

`rbac.customOperatorRules` and `rbac.customValidatorRules` add rules to the operator and
validator **ClusterRoles**, so each custom rule applies in every namespace. The chart checks
only that validator custom rules use `get`, `list` or `watch`; it does not check the
`apiGroups` or `resources` of either list, nor the verbs of operator custom rules. Do not add
`secrets` or `*` there: a Secret rule would let the service account read credentials anywhere
on the hub, including the Velero/OADP cloud credentials in `open-cluster-management-backup`
that the shipped Roles leave out. The tool needs no custom rule.

#### Upgrade Existing Installation

```bash
# Upgrade to new configuration
helm upgrade acm-switchover-rbac deploy/helm/acm-switchover-rbac/ \
  -f custom-values.yaml

# Verify upgrade
helm history acm-switchover-rbac
```

An upgrade from a chart before #694 removes the `secrets` and `configmaps` rules from both
Roles in `open-cluster-management-backup` and narrows the Secret rule in
`open-cluster-management-observability` to `thanos-object-storage`. Upgrade the tool at the
same time: an older tool reviews that Secret read without its name and reports the narrowed
grant as missing. On a hub that the ACM policy also governs, follow
[Policy-governed hubs](#policy-governed-hubs) first.

### Method 3: ACM Policy Governance

Deploy RBAC resources via ACM Policy for multi-cluster enforcement:

```bash
# Apply policy to ACM hub
kubectl apply -f deploy/acm-policies/policy-rbac.yaml

# Check policy status
kubectl get policy -n open-cluster-management-policies

# View compliance across clusters
kubectl get policy policy-acm-switchover-rbac \
  -n open-cluster-management-policies \
  -o jsonpath='{.status.status[*].clustername}'
```

Managed clusters take their own policy, applied on the hub that governs them. It creates the
Roles in `open-cluster-management-agent` that klusterlet remediation and managed-cluster RBAC
preflight need.

**Upgrading:** read this before you apply the file to a hub where the policy already exists.
The policy's Roles now also grant `get` on the `open-cluster-management-agent` Namespace; a
Role applied before this change lacks the rule, and managed-cluster RBAC preflight reports
`agent_namespace_forbidden`. Re-apply the shipped file only where the policy on the hub was
deployed as shipped and not changed since: policy and templates in `enforce`, enabled, with the
shipped placement. Re-applying resets any change to those. Where the policy was changed, runs
in inform mode, or the Roles were created by hand, add the rule, without `resourceNames`,
through the configuration you already maintain or by hand on each managed cluster.
[rbac-requirements.md](rbac-requirements.md#managed-cluster-spoke-rbac) gives a `kubectl diff`
check that shows what re-applying would change, and the rule.

To deploy the policy, or to re-apply it where that check allows:

```bash
kubectl --context <governing-hub> apply -f deploy/acm-policies/policy-managed-cluster-rbac.yaml
```

For detailed ACM Policy usage, see [deploy/acm-policies/README.md](../../deploy/acm-policies/README.md).

The ACM Policy embeds the same baseline resources as `deploy/rbac/` and evaluates
Observability Roles and RoleBindings in a separate ConfigurationPolicy. With enforcement
enabled, the baseline template can apply its resources even if the Observability
template reports noncompliance for a missing namespace. Apply the cluster-scoped
decommission extension separately when the operator service account must run old-hub teardown.
The policy does not grant the optional import Secret read extension either; apply that
separately on the hub that becomes active when managed clusters are mapped for klusterlet
verification.

The hub policy's object templates use `complianceType: musthave`, which never removes rules
already on a Role. To remove the grants dropped in #694 from a hub governed by the policy, follow
[Upgrading RBAC installed before #694](#upgrading-rbac-installed-before-694).

## Upgrading RBAC Installed Before #694

#694 drops the `secrets` and `configmaps` rules from the operator and validator Roles in
`open-cluster-management-backup` and narrows the `secrets` rule in
`open-cluster-management-observability` to `resourceNames: [thanos-object-storage]`. Upgrade the
tool at the same time: an older tool reviews that Secret read without its name and reports the
narrowed grant as missing. How the old rules go away depends on how the RBAC was installed:

| Installed with | Upgrade |
| --- | --- |
| `kubectl apply -f deploy/rbac/` | `kubectl apply -f deploy/rbac/role.yaml` (both profiles are in the file) |
| `scripts/setup-rbac.sh` or `acm_switchover.py --setup` | Re-run for every installed profile: `--role both` where both are installed. The script defaults to `both`, `--setup` to `operator`. |
| Helm chart | `helm upgrade` (the chart renders both profiles). Verify with the release's Role names and namespaces, below. |
| Collection `rbac_bootstrap` | Re-run for every installed profile: `role: both` where both are installed, or once per profile. The role defaults to `operator`. |
| ACM policy (`policy-rbac.yaml`), `inform` or `enforce` | [Policy-governed hubs](#policy-governed-hubs), below |

Re-running a route for one profile leaves the other profile's Roles as they were. The opt-in
extensions under `deploy/rbac/extensions/` are unchanged and need no upgrade; the import Secret
read extension still grants the operator `get` on Secrets in every namespace, the backup namespace
included.

### Verify the Roles

Run on every hub, for the profiles installed there (`kubectl get` reports a profile that is not
installed as `NotFound`). The commands take the Role names and namespaces as variables, set below
to the names in `deploy/rbac/role.yaml`. `deploy/rbac/`, `setup-rbac.sh`, `--setup`,
`rbac_bootstrap` and the ACM policy always use those names. A Helm release can change them: the
chart names its Roles after `clusterRole.operator.name` and `clusterRole.validator.name` and puts
them in `role.namespaces.backup` and `role.namespaces.observability`. Read those values, and
`role.createObservability`, from the release:

```bash
helm --kube-context <hub> get values <release> -n <release-namespace> --all
```

Where a hub has Roles from a Helm release under other names or namespaces and Roles from another
route, such as the ACM policy, run the commands once for each set.

```bash
OPERATOR_ROLE=acm-switchover-operator
VALIDATOR_ROLE=acm-switchover-validator
BACKUP_NS=open-cluster-management-backup
OBSERVABILITY_NS=open-cluster-management-observability

kubectl --context <hub> get role "$OPERATOR_ROLE" "$VALIDATOR_ROLE" -n "$BACKUP_NS" \
  -o jsonpath='{range .items[*]}{.metadata.name}: {.rules[*].resources}{"\n"}{end}'
kubectl --context <hub> get role "$OPERATOR_ROLE" "$VALIDATOR_ROLE" -n "$OBSERVABILITY_NS" \
  -o jsonpath='{range .items[*]}{.metadata.name}:{range .rules[*]} {.resources}{.resourceNames}{end}{"\n"}{end}'
```

In the first output, no line lists `"secrets"` or `"configmaps"`. In the second, `["secrets"]` is
followed by `["thanos-object-storage"]` on every line; skip it where the Observability Roles are
not installed (`role.createObservability: false`). `kubectl auth can-i` is not a reliable check
for the operator: with the import Secret read extension it is allowed `get` on Secrets in every
namespace.

### Policy-Governed Hubs

A policy from before #694 still requires the old rules, and where it enforces it puts them back.
That holds on each hub the policy targets until the new templates reach that hub, not only until
the Policy on the governing hub is updated. Upgrade in this order:

1. **Update the Policy on the governing hub.** Apply the new `deploy/acm-policies/policy-rbac.yaml`,
   keeping your `remediationAction` and placement (carry any change you made to them into the new
   file). The new Policy names the Secret twice, so this prints `2`; the older one prints `0`:

   ```bash
   kubectl --context <governing-hub> get policy policy-acm-switchover-rbac \
     -n open-cluster-management-policies -o jsonpath='{.spec}' | grep -o thanos-object-storage | wc -l
   ```

2. **Confirm that the new templates reached each target hub.** The policy framework creates the
   Policy's two ConfigurationPolicies on each target hub, named as in the Policy, in that
   cluster's managed cluster namespace (for example `local-cluster` where the governing hub
   targets itself). The commands find them by name across all namespaces, so they do not depend
   on that namespace. On each target hub:

   ```bash
   kubectl --context <target-hub> get configurationpolicy -A \
     --field-selector metadata.name=policy-acm-switchover-baseline-rbac \
     -o jsonpath='{range .items[*].spec.object-templates[*].objectDefinition}{.kind} {.metadata.namespace}/{.metadata.name}: {.rules[*].resources}{"\n"}{end}' \
     | grep 'Role open-cluster-management-backup/'
   kubectl --context <target-hub> get configurationpolicy -A \
     --field-selector metadata.name=policy-acm-switchover-observability-rbac \
     -o jsonpath='{.items[*].spec}' | grep -o thanos-object-storage | wc -l
   ```

   The first prints the two backup Roles of the baseline template, and neither line lists
   `"secrets"` or `"configmaps"`. The second prints `2`; it prints `0` for the older template.
   Do not replace or delete any Role on that hub until both hold. If the first prints nothing,
   check on the governing hub whether the policy targets that hub at all:
   `kubectl --context <governing-hub> get policy open-cluster-management-policies.policy-acm-switchover-rbac -n <managed-cluster-name>`.
   `NotFound` means the policy does not govern it: upgrade that hub through its route in the table
   above. Otherwise the template has not arrived yet; wait and check again.
3. **Replace the Roles** on each target hub through the route in the table above that installed
   them, for every installed profile. `kubectl apply -f deploy/rbac/role.yaml` is an alternative
   only for Roles whose names and namespaces match that file, which include the Roles the policy
   creates. It does not touch Roles a Helm release created under other names or namespaces: upgrade
   such a release with `helm upgrade` as well. Each route replaces a Role's rule list, and
   `musthave` with the new templates finds nothing missing, so it adds nothing back.
4. **Verify the Roles** on each target hub as in [Verify the Roles](#verify-the-roles), for every
   Role set on the hub.
5. **Verify again after the policy has evaluated.** A late reconcile can still restore old rules.
   On each target hub, wait until both ConfigurationPolicies report an evaluation of their current
   generation (`evaluated` equals `generation`) at a time later than step 3, then repeat step 4:

   ```bash
   kubectl --context <target-hub> get configurationpolicy -A \
     -o jsonpath='{range .items[*]}{.metadata.name}: generation={.metadata.generation} evaluated={.status.lastEvaluatedGeneration} at={.status.lastEvaluated}{"\n"}{end}' \
     | grep policy-acm-switchover-
   ```

   The shipped policy sets no `evaluationInterval`, so the controller's default applies; upstream
   that default is `watch`, which evaluates again when a watched object changes. If `at` does not
   move after step 3 on your ACM version, wait a few minutes and repeat step 4.

Deleting Roles for the policy to re-create them replaces step 3 only on a hub where step 2 holds,
and only for the namespace whose ConfigurationPolicy enforces: `policy-acm-switchover-baseline-rbac`
owns the two Roles in `open-cluster-management-backup`, `policy-acm-switchover-observability-rbac`
the two in `open-cluster-management-observability`. Each carries its own mode:

```bash
kubectl --context <target-hub> get configurationpolicy -A \
  -o jsonpath='{range .items[*]}{.metadata.name}: {.spec.remediationAction}{"\n"}{end}' \
  | grep policy-acm-switchover-
```

Delete a namespace's Roles only where its line prints `enforce`. Do not delete them where it prints
`inform`, as shipped: nothing re-creates them, and the tool loses those permissions. After
deleting, continue with steps 4 and 5.

The hub backup includes root policies, so a restore from a backup taken before step 1 can bring
the older Policy back onto the restoring hub. Where it enforces, it can put the old rules back on
its targets before you update it again, and `musthave` with the new templates does not remove
them. After a switchover or restore, repeat the whole procedure, steps 1 to 5, for every hub the
now-active hub's policy targets: replace the Roles in step 3 even where they were upgraded before,
and run both verification passes.

## Validation

### Check RBAC Permissions

Use the built-in RBAC checker:

```bash
# Check operator permissions (baseline switchover access)
python check_rbac.py --role operator

# Check validator permissions (read-only access)
python check_rbac.py --role validator

# Check specific context
python check_rbac.py --context primary-hub --role operator

# Check both hubs
python check_rbac.py \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --role operator

# Include decommission permissions for ManagedCluster and MultiClusterHub teardown
# (requires the optional decommission RBAC extension)
# Note: check_rbac.py validates concrete roles, so --include-decommission is only
# valid with --role operator here. During setup/bootstrap, role=both applies and
# validates the operator decommission extension plus the validator profile.
python check_rbac.py --include-decommission --role operator

# Include the opt-in import Secret read extension (cluster-wide get on Secrets)
# that klusterlet verification needs on the new hub. Operator role only; in
# dual-hub mode it is checked on the secondary hub only.
python check_rbac.py --include-import-secret-read --role operator \
  --primary-context primary-hub --secondary-context secondary-hub
```

For a hub without Observability, run the checker for that context with
`--skip-observability`. On mixed deployments, check each hub separately so the
Observability permissions are still verified where they are needed.

### Manual Verification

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

### Comprehensive Permission Check

```bash
# List all permissions for operator
kubectl auth can-i --list \
  --as=system:serviceaccount:acm-switchover:acm-switchover-operator

# List all permissions for validator
kubectl auth can-i --list \
  --as=system:serviceaccount:acm-switchover:acm-switchover-validator
```

## Usage

### Generate Service Account Token

```bash
# Create short-lived token (24 hours - recommended default)
kubectl create token acm-switchover-operator \
  -n acm-switchover \
  --duration=24h

# Store in variable
SA_TOKEN=$(kubectl create token acm-switchover-operator \
  -n acm-switchover \
  --duration=24h)
```

### Generate kubeconfig for Service Account

Use the included helper script with the new `--user` and `--token-duration` flags:

```bash
# Generate kubeconfig for operator on current context
umask 077 && ./scripts/generate-sa-kubeconfig.sh acm-switchover acm-switchover-operator \
  > /tmp/operator-kubeconfig.yaml

# Generate with specific context and custom user name (prevents collisions)
umask 077 && ./scripts/generate-sa-kubeconfig.sh \
  --kubeconfig ~/.kube/admin.yaml \
  --context primary-hub \
  --user primary-operator \
  acm-switchover acm-switchover-operator \
  > /tmp/primary-operator.kubeconfig

# Generate with custom token duration (72 hours for long operations)
umask 077 && ./scripts/generate-sa-kubeconfig.sh \
  --context prod-hub \
  --user prod-operator \
  --token-duration 72h \
  acm-switchover acm-switchover-operator \
  > /tmp/operator-kubeconfig.yaml

# Test it
kubectl --kubeconfig=/tmp/operator-kubeconfig.yaml get managedclusters
```

#### Script Options

| Option | Description | Default |
|--------|-------------|---------|
| `--kubeconfig <path>` | Kubeconfig to read cluster metadata and token from | Current kubeconfig |
| `--context <ctx>` | Kubernetes context to use | Current context |
| `--user <name>` | Custom user name in kubeconfig | `<context>-<sa-name>` |
| `--token-duration <dur>` | Token validity duration | `24h` |

> **Tip**: Always use `--user` with unique names when generating kubeconfigs for
> multiple clusters to prevent credential collisions when merging.
>
> **Security**: Because `generate-sa-kubeconfig.sh` writes credentials to stdout,
> redirect with `umask 077` and keep resulting files at `0600`.

### Merging Kubeconfigs for Multi-Hub Operations

Use the `generate-merged-kubeconfig.sh` script for easy multi-hub kubeconfig creation:

```bash
# Generate merged kubeconfig for two hubs with operator role
./scripts/generate-merged-kubeconfig.sh hub1:operator,hub2:operator

# Specify custom output file and token duration
./scripts/generate-merged-kubeconfig.sh \
  --output ~/switchover-kubeconfig.yaml \
  --token-duration 72h \
  hub1:operator,hub2:operator

# Include managed clusters for managed-cluster RBAC and klusterlet validation
./scripts/generate-merged-kubeconfig.sh \
  --output ~/full-kubeconfig.yaml \
  hub1:operator,hub2:operator,managed1:operator
```

#### Merge Script Options

| Option | Description | Default |
|--------|-------------|---------|
| `--admin-kubeconfig <path>` | Admin kubeconfig for token generation | Current kubeconfig |
| `--output <file>` | Output merged kubeconfig file | `./merged-kubeconfig.yaml` |
| `--token-duration <dur>` | Token validity duration | `24h` |
| `--namespace <ns>` | Namespace where SAs exist | `acm-switchover` |

#### Manual Merging (Alternative)

If you prefer manual control:

```bash
# Generate kubeconfigs with unique user names
umask 077 && ./scripts/generate-sa-kubeconfig.sh --context primary-hub --user primary-operator \
  acm-switchover acm-switchover-operator \
  > /tmp/primary-operator.kubeconfig

umask 077 && ./scripts/generate-sa-kubeconfig.sh --context secondary-hub --user secondary-operator \
  acm-switchover acm-switchover-operator \
  > /tmp/secondary-operator.kubeconfig

# Merge kubeconfigs
KUBECONFIG="/tmp/primary-operator.kubeconfig:/tmp/secondary-operator.kubeconfig" \
  sh -c 'umask 077 && kubectl config view --flatten > /tmp/merged-operator.kubeconfig'

# Verify contexts are available
kubectl --kubeconfig=/tmp/merged-operator.kubeconfig config get-contexts
```

### Run Switchover with Service Account

```bash
# Export kubeconfig
export KUBECONFIG=/tmp/merged-operator.kubeconfig

# Run switchover (use context names from merged kubeconfig)
python acm_switchover.py \
  --primary-context default \
  --secondary-context default \
  --method passive \
  --old-hub-action secondary
```

## Bootstrap Scripts Reference

### setup-rbac.sh

Deprecated Bash wrapper for RBAC deployment and kubeconfig generation. Prefer
the collection `playbooks/rbac_bootstrap.yml` entrypoint for new operator
automation.

```bash
./scripts/setup-rbac.sh --admin-kubeconfig <path> --context <context> [OPTIONS]
```

| Option | Description | Default |
|--------|-------------|---------|
| `--admin-kubeconfig <path>` | **Required.** Path to kubeconfig with cluster-admin privileges | - |
| `--context <context>` | **Required.** Kubernetes context to deploy RBAC to | - |
| `--role <role>` | Role to deploy: `operator`, `validator`, `both` | `both` |
| `--include-decommission` | Also deploy and validate the opt-in decommission RBAC extension (operator or both only) | - |
| `--include-import-secret-read` | Also deploy and validate the opt-in import Secret read extension, cluster-wide `get` on Secrets for klusterlet verification (operator or both only) | - |
| `--token-duration <dur>` | Token validity duration | `24h` |
| `--output-dir <dir>` | Output directory for kubeconfigs | `./kubeconfigs` |
| `--skip-kubeconfig` | Skip kubeconfig generation | - |
| `--skip-validation` | Skip RBAC validation after deployment | - |
| `--dry-run` | Show what would be deployed without changes | - |

**Legacy example - Bash wrapper with decommission extension:**

```bash
./scripts/setup-rbac.sh \
  --admin-kubeconfig ~/.kube/admin.yaml \
  --context prod-hub \
  --role operator \
  --include-decommission \
  --token-duration 72h \
  --output-dir ~/prod-kubeconfigs
```

The generated operator kubeconfig is least-privilege by default. Add `--include-decommission` during setup, or apply `deploy/rbac/extensions/decommission/clusterrole.yaml` and `deploy/rbac/extensions/decommission/clusterrolebinding.yaml` separately, if that same service account must run `--decommission`. Add `--include-import-secret-read` on the hub that becomes active, or apply `deploy/rbac/extensions/import-secret-read/`, when managed clusters are mapped for klusterlet verification.

### generate-merged-kubeconfig.sh

Generate and merge kubeconfigs for multiple clusters.

```bash
./scripts/generate-merged-kubeconfig.sh [OPTIONS] <context:role>[,<context:role>...]
```

| Option | Description | Default |
|--------|-------------|---------|
| `--admin-kubeconfig <path>` | Admin kubeconfig for token generation | Current kubeconfig |
| `--output <file>` | Output merged kubeconfig file | `./merged-kubeconfig.yaml` |
| `--token-duration <dur>` | Token validity duration | `24h` |
| `--namespace <ns>` | Namespace where SAs exist | `acm-switchover` |
| `--managed-cluster` | Flag for managed cluster contexts | - |

**Example - Two hubs with different roles:**

```bash
./scripts/generate-merged-kubeconfig.sh \
  --output ~/switchover.yaml \
  --token-duration 24h \
  hub1:operator,hub2:operator,hub3:validator
```

## Troubleshooting

### Issue: Namespace Already Exists

```bash
# If namespace exists, skip namespace creation
kubectl apply -f deploy/rbac/serviceaccount.yaml
kubectl apply -f deploy/rbac/clusterrole.yaml
kubectl apply -f deploy/rbac/clusterrolebinding.yaml
kubectl apply -f deploy/rbac/role.yaml
kubectl apply -f deploy/rbac/rolebinding.yaml
```

### Issue: An ACM Namespace Is Missing

On a hub without Observability, leave `open-cluster-management-observability` absent.
The collection bootstrap, the Bash script and Python `--setup` skip its Roles,
RoleBindings and permission checks after confirming absence. A forbidden or failed read
stops bootstrap before applying RBAC. Both form factors use the namespace as an
Observability signal during switchover, so manually creating an empty namespace triggers
checks for components that are missing.

If another ACM namespace is missing, verify that the corresponding component is
installed and ready before applying RBAC.

### Issue: Permission Denied

```bash
# Check if you have admin privileges
kubectl auth can-i create clusterrole

# If not, ask cluster admin to apply RBAC resources
# Or use your existing admin credentials
```

### Issue: RoleBinding Creation Fails

```bash
# Check if namespace exists
kubectl get namespace open-cluster-management-backup

# If not, either create it or skip that RoleBinding
kubectl create namespace open-cluster-management-backup
```

### Issue: Helm Install Fails

```bash
# Debug with dry-run
helm install acm-switchover-rbac deploy/helm/acm-switchover-rbac/ --dry-run --debug

# Check template rendering
helm template acm-switchover-rbac deploy/helm/acm-switchover-rbac/

# Verify chart
helm lint deploy/helm/acm-switchover-rbac/
```

## Cleanup

### Remove All RBAC Resources

```bash
# With kubectl: -R also deletes the opt-in extensions under deploy/rbac/extensions/
kubectl delete -R -f deploy/rbac/ --ignore-not-found

# With Helm
helm uninstall acm-switchover-rbac

# With ACM Policy
kubectl delete -f deploy/acm-policies/policy-rbac.yaml
```

The opt-in decommission and import Secret read extensions bind to the operator service account
by name. Whichever method installed the baseline, remove the extensions explicitly as well:
`setup-rbac.sh` and the collection's `rbac_bootstrap` apply them separately, and the ACM policy
does not contain them. Otherwise a service account re-created later with the same name gets
cluster-wide `get` on Secrets, or the decommission deletes, back without opting in.

```bash
kubectl delete clusterrolebinding acm-switchover-import-secret-read acm-switchover-decommission --ignore-not-found
kubectl delete clusterrole acm-switchover-import-secret-read acm-switchover-decommission --ignore-not-found
```

Then check that the grants are gone. RBAC evaluates the service account's user name, so the
check works after the account is deleted. Each command must answer `no`:

```bash
oc auth can-i get secrets -A --as=system:serviceaccount:acm-switchover:acm-switchover-operator
oc auth can-i delete managedclusters --as=system:serviceaccount:acm-switchover:acm-switchover-operator
```

### Remove Specific Resources

```bash
# Remove just service accounts. Their ClusterRoleBindings stay and apply again to an account
# re-created with the same name; remove the extensions as shown above when that is not intended.
kubectl delete sa -n acm-switchover acm-switchover-operator acm-switchover-validator

# Remove just cluster roles
kubectl delete clusterrole acm-switchover-operator acm-switchover-validator

# Remove namespace (WARNING: removes everything)
kubectl delete namespace acm-switchover
```

## Best Practices

1. **Use GitOps**: Store RBAC manifests in Git and deploy via ArgoCD/Flux
2. **Separate Environments**: Use environment-specific Helm values files for dev/staging/prod
3. **Regular Audits**: Review RBAC permissions quarterly
4. **Least Privilege**: Use validator service account for read-only operations
5. **Token Rotation**: Regenerate service account tokens regularly
6. **Namespace Isolation**: Deploy RBAC in dedicated namespace
7. **Policy Enforcement**: Use ACM policies for multi-cluster governance

## Next Steps

- Review [RBAC Requirements](rbac-requirements.md)
- Check [Helm Chart README](../../deploy/helm/acm-switchover-rbac/README.md)
- Check [ACM Policy README](../../deploy/acm-policies/README.md)
- Run [RBAC validation](../../check_rbac.py)

## Support

For issues or questions:
- GitHub Issues: https://github.com/tomazb/rh-acm-switchover/issues
- Documentation: https://github.com/tomazb/rh-acm-switchover/tree/main/docs
