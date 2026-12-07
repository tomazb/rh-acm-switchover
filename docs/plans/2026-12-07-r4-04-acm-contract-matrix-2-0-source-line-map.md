# R4-04 contract matrix for 2.0: shared-vector source line map

- **Governing issue:** [#422](https://github.com/tomazb/rh-acm-switchover/issues/422).
- **Design:** [`2026-12-01-r4-04-acm-contract-matrix-2-0-amendment.md`](2026-12-01-r4-04-acm-contract-matrix-2-0-amendment.md)
  §3 rule 6 and §7.2. **Plan:** [`../superpowers/plans/2026-12-06-issue-422-acm-contract-matrix-2-0.md`](../superpowers/plans/2026-12-06-issue-422-acm-contract-matrix-2-0.md),
  Task 6 and "Evidence to record in the repository".
- **Retrieved:** 2026-12-07, from `stolostron/cluster-backup-operator` (<https://github.com/stolostron/cluster-backup-operator>).
- **Consumer:** `tests/fixtures/r4_04_migration_evidence_vectors_gen.py`. Its per-lane tables (`TOKENS`,
  `LATEST`, `SORT`, `CORRELATED`, `TIMESTAMP` and `REF_TABLES`) hold the "New range" column below, and
  every `U<lane>` source reference in `tests/fixtures/r4_04_migration_evidence_vectors.json` is one of
  these 95 rows.

This is a text-identity lookup that moves each cited range from the August pin to the 2026-12-01 pin.
It is not a new source review (plan operator decision 1). The contract review is the design's §2.

## Pins

| Lane | August pin (old ranges) | 2026-12-01 pin (new ranges) |
|---|---|---|
| 2.14 | `8b489db488739e7d9adca50cb3be0eae79293f22` | `f424f4229a1ad8d53de07ca699d09cc6c1f339cc` (2.14.7) |
| 2.15 | `25b28b762355a14b4fb7f145efe173f73659e740` | `7359da0b03282cd16da6a0ffb5a9d583a08e9e65` (2.15.9) |
| 2.16 | `9efe77eaec2139f106c957051e2297dafc84b482` | `7605595e002b86d0fa50afe3390b302269205254` (2.16.7) |
| 2.17 | `c8578f94df09deab561e1aa5a7e9fc9b57f7d113` | `0538731187d36fd7d033515600a9674039a0c559` (2.17.4) |
| 5.0 | none; the "August range" column repeats the 2.17 August range at `c8578f94` | `a92dcaa6803cf9a05f97390b371145c7dc19b1ab` (5.0.1) |

The 2.12 (`74b54988…`) and 2.13 (`7a7b240b…`) lanes left the matrix (design §3 rule 1), so their
32 ranges are dropped, not translated.

## Method and result

**92 rows by identical text, 3 rows by diff alignment.**

1. **2.14–2.17, 79 rows.** The cited lines at the August pin must appear unchanged at the new pin,
   exactly once in the same file. The new range is where they appear. 77 rows pass.
2. **5.0, 16 rows.** The 2.17 new range must hold byte-identical text at `a92dcaa6`, on the same line
   numbers. All 16 rows pass, including `status`, whose 2.17 range comes from rule 3. The design
   (§7.2) says 2.17.4 and 5.0 share line numbers for every cited declaration, and this confirms it.
   The August-to-December count above therefore takes 15 of these rows from rule 2 and counts the
   5.0 `status` row with its 2.17 partner under rule 3.
3. **Diff alignment, 3 rows:** `status` on 2.16, 2.17 and 5.0. Rule 1 fails for the 2.16 and 2.17
   rows; the 5.0 row matches 2.17 text (rule 2) but its August provenance runs through the 2.17
   alignment. The new range is the old range carried through a line-level alignment of the two
   file versions (Python `difflib.SequenceMatcher`). The rows are marked **diff-aligned** in the
   table. Owner confirmation was requested on 2026-12-07; the rows
   are provisional until it is given.

Method check: the design (§3 rule 6) gives one translation, `restore_controller.go:554-566` at the
August pins. This method reproduces it: `571-583` at 2.14.7 and 2.15.9, and `573-585` at 2.16.7.

### The three diff-aligned rows

All three ranges sit inside `func (r *RestoreReconciler) initVeleroRestores` in
`controllers/restore_controller.go`. In each, the only textual change is the creation-event call:
`r.Recorder.Event(…)` becomes `r.Recorder.Eventf(…)` (controller-runtime v0.23 event API). This adds
two lines. The cited content, the `restore.Status.Velero*RestoreName` assignments, is byte-identical.

- **Whole function:** comparing the whole `initVeleroRestores` declaration, old pin against new pin,
  this hunk is the only difference on 2.16 (`9efe77ea` → `7605595e`) and on 2.17 (`c8578f94` →
  `0538731`). The declaration is byte-identical between `0538731` and `a92dcaa6`. No status write
  was added or moved outside the cited lines.
- **Where the change first appears:** `c8578f94`, the 2.17 commit the August amendment pinned, still
  has `r.Recorder.Event(`. The hunk arrives after it and is present at `0538731` and `a92dcaa6`. The
  design (§2.2) names this hunk only for 2.16.7. It also applies to the 2.17.4 and 5.0.1 pins. It
  changes the event call only, not status publication.

Reproduce a range diff (2.17 shown; for 2.16 use `9efe77ea…` lines 575-599 against
`7605595e…` lines 594-620):

```bash
f=controllers/restore_controller.go
raw() { gh api "repos/stolostron/cluster-backup-operator/contents/$f?ref=$1" -H 'Accept: application/vnd.github.raw'; }
diff <(raw c8578f94df09deab561e1aa5a7e9fc9b57f7d113 | sed -n 745,767p) \
     <(raw 0538731187d36fd7d033515600a9674039a0c559 | sed -n 764,788p)
```

#### `status`, lane 2.16

```diff
--- 9efe77ea:575-599
+++ 7605595e:594-620
@@ -6,11 +6,13 @@
 			}
 		} else {
 			newVeleroRestoreCreated = true
-			r.Recorder.Event(
+			r.Recorder.Eventf(
 				restore,
+				nil,
 				v1.EventTypeNormal,
-				"Velero restore created:",
-				veleroRestoresToCreate[key].Name,
+				"VeleroRestoreCreated",
+				"CreateRestore",
+				"Velero restore created: %s", veleroRestoresToCreate[key].Name,
 			)
 			switch key {
 			case ManagedClusters:
```

#### `status`, lane 2.17

```diff
--- c8578f94:745-767
+++ 05387311:764-788
@@ -6,11 +6,13 @@
 			}
 		} else {
 			newVeleroRestoreCreated = true
-			r.Recorder.Event(
+			r.Recorder.Eventf(
 				restore,
+				nil,
 				v1.EventTypeNormal,
-				"Velero restore created:",
-				veleroRestoresToCreate[key].Name,
+				"VeleroRestoreCreated",
+				"CreateRestore",
+				"Velero restore created: %s", veleroRestoresToCreate[key].Name,
 			)
 			switch key {
 			case ManagedClusters:
```

#### `status`, lane 5.0

```diff
--- c8578f94:745-767
+++ a92dcaa6:764-788
@@ -6,11 +6,13 @@
 			}
 		} else {
 			newVeleroRestoreCreated = true
-			r.Recorder.Event(
+			r.Recorder.Eventf(
 				restore,
+				nil,
 				v1.EventTypeNormal,
-				"Velero restore created:",
-				veleroRestoresToCreate[key].Name,
+				"VeleroRestoreCreated",
+				"CreateRestore",
+				"Velero restore created: %s", veleroRestoresToCreate[key].Name,
 			)
 			switch key {
 			case ManagedClusters:
```
## Reproducing one identical-text row

Row: 2.14, `restore_controller.go`, the design's translation (`554-566` → `571-583`). The two outputs
are equal:

```bash
f=controllers/restore_controller.go
raw() { gh api "repos/stolostron/cluster-backup-operator/contents/$f?ref=$1" -H 'Accept: application/vnd.github.raw'; }
diff <(raw 8b489db488739e7d9adca50cb3be0eae79293f22 | sed -n 554,566p) \
     <(raw f424f4229a1ad8d53de07ca699d09cc6c1f339cc | sed -n 571,583p) && echo identical
```

## Rows

File paths are relative to the upstream repository root. "Kind" is the generator's table name
(`TOKENS`…`TIMESTAMP` in lower case, otherwise the `REF_TABLES` key).

| # | Lane | Kind | File | August range | New range | Method |
|---|---|---|---|---|---|---|
| 1 | 2.14 | `cohort` | `controllers/restore.go` | 192-280 | 212-300 | identical text, exactly once |
| 2 | 2.14 | `correlated` | `controllers/restore.go` | 544-594 | 564-614 | identical text, exactly once |
| 3 | 2.14 | `hive` | `controllers/restore.go` | 510-546 | 530-566 | identical text, exactly once |
| 4 | 2.14 | `ignore_missing` | `controllers/restore.go` | 707-726 | 727-746 | identical text, exactly once |
| 5 | 2.14 | `latest` | `controllers/restore.go` | 509-536 | 529-556 | identical text, exactly once |
| 6 | 2.14 | `one_shot_types` | `controllers/restore.go` | 616-628 | 636-648 | identical text, exactly once |
| 7 | 2.14 | `only_mc` | `controllers/restore.go` | 614-628 | 634-648 | identical text, exactly once |
| 8 | 2.14 | `owner` | `controllers/restore.go` | 742 | 765 | identical text, exactly once |
| 9 | 2.14 | `shortcut` | `controllers/restore.go` | 509-587 | 529-607 | identical text, exactly once |
| 10 | 2.14 | `substitute` | `controllers/restore.go` | 674-677 | 694-697 | identical text, exactly once |
| 11 | 2.14 | `tokens` | `controllers/restore.go` | 65-72 | 65-72 | identical text, exactly once |
| 12 | 2.14 | `variant_requests` | `controllers/restore.go` | 614-632 | 634-652 | identical text, exactly once |
| 13 | 2.14 | `variant_substring` | `controllers/restore.go` | 568-580 | 588-600 | identical text, exactly once |
| 14 | 2.14 | `index` | `controllers/restore_controller.go` | 393-406 | 410-423 | identical text, exactly once |
| 15 | 2.14 | `legacy_active` | `controllers/restore_controller.go` | 723-726 | 740-743 | identical text, exactly once |
| 16 | 2.14 | `sort` | `controllers/restore_controller.go` | 488-489 | 505-506 | identical text, exactly once |
| 17 | 2.14 | `status` | `controllers/restore_controller.go` | 575-599 | 592-616 | identical text, exactly once |
| 18 | 2.14 | `sync_branch` | `controllers/restore_controller.go` | 502-527 | 519-544 | identical text, exactly once |
| 19 | 2.14 | `phases` | `api/v1beta1/restore_types.go` | 29-41 | 29-41 | identical text, exactly once |
| 20 | 2.14 | `name` | `controllers/utils.go` | 127-134 | 127-134 | identical text, exactly once |
| 21 | 2.14 | `timestamp` | `controllers/utils.go` | 141-148 | 141-148 | identical text, exactly once |
| 22 | 2.15 | `cohort` | `controllers/restore.go` | 192-280 | 212-300 | identical text, exactly once |
| 23 | 2.15 | `correlated` | `controllers/restore.go` | 544-594 | 564-614 | identical text, exactly once |
| 24 | 2.15 | `hive` | `controllers/restore.go` | 510-546 | 530-566 | identical text, exactly once |
| 25 | 2.15 | `ignore_missing` | `controllers/restore.go` | 707-726 | 727-746 | identical text, exactly once |
| 26 | 2.15 | `latest` | `controllers/restore.go` | 509-536 | 529-556 | identical text, exactly once |
| 27 | 2.15 | `one_shot_types` | `controllers/restore.go` | 616-628 | 636-648 | identical text, exactly once |
| 28 | 2.15 | `only_mc` | `controllers/restore.go` | 614-628 | 634-648 | identical text, exactly once |
| 29 | 2.15 | `owner` | `controllers/restore.go` | 742 | 765 | identical text, exactly once |
| 30 | 2.15 | `shortcut` | `controllers/restore.go` | 509-587 | 529-607 | identical text, exactly once |
| 31 | 2.15 | `substitute` | `controllers/restore.go` | 674-677 | 694-697 | identical text, exactly once |
| 32 | 2.15 | `tokens` | `controllers/restore.go` | 65-72 | 65-72 | identical text, exactly once |
| 33 | 2.15 | `variant_requests` | `controllers/restore.go` | 614-632 | 634-652 | identical text, exactly once |
| 34 | 2.15 | `variant_substring` | `controllers/restore.go` | 568-580 | 588-600 | identical text, exactly once |
| 35 | 2.15 | `index` | `controllers/restore_controller.go` | 393-406 | 410-423 | identical text, exactly once |
| 36 | 2.15 | `legacy_active` | `controllers/restore_controller.go` | 723-726 | 740-743 | identical text, exactly once |
| 37 | 2.15 | `sort` | `controllers/restore_controller.go` | 488-489 | 505-506 | identical text, exactly once |
| 38 | 2.15 | `status` | `controllers/restore_controller.go` | 575-599 | 592-616 | identical text, exactly once |
| 39 | 2.15 | `sync_branch` | `controllers/restore_controller.go` | 502-527 | 519-544 | identical text, exactly once |
| 40 | 2.15 | `phases` | `api/v1beta1/restore_types.go` | 29-41 | 29-41 | identical text, exactly once |
| 41 | 2.15 | `name` | `controllers/utils.go` | 126-133 | 126-133 | identical text, exactly once |
| 42 | 2.15 | `timestamp` | `controllers/utils.go` | 140-147 | 140-147 | identical text, exactly once |
| 43 | 2.16 | `cohort` | `controllers/restore.go` | 192-280 | 212-300 | identical text, exactly once |
| 44 | 2.16 | `correlated` | `controllers/restore.go` | 544-594 | 564-614 | identical text, exactly once |
| 45 | 2.16 | `hive` | `controllers/restore.go` | 510-546 | 530-566 | identical text, exactly once |
| 46 | 2.16 | `ignore_missing` | `controllers/restore.go` | 707-726 | 727-746 | identical text, exactly once |
| 47 | 2.16 | `latest` | `controllers/restore.go` | 509-536 | 529-556 | identical text, exactly once |
| 48 | 2.16 | `one_shot_types` | `controllers/restore.go` | 616-628 | 636-648 | identical text, exactly once |
| 49 | 2.16 | `only_mc` | `controllers/restore.go` | 614-628 | 634-648 | identical text, exactly once |
| 50 | 2.16 | `owner` | `controllers/restore.go` | 742 | 762 | identical text, exactly once |
| 51 | 2.16 | `shortcut` | `controllers/restore.go` | 509-587 | 529-607 | identical text, exactly once |
| 52 | 2.16 | `substitute` | `controllers/restore.go` | 674-677 | 694-697 | identical text, exactly once |
| 53 | 2.16 | `tokens` | `controllers/restore.go` | 65-72 | 65-72 | identical text, exactly once |
| 54 | 2.16 | `variant_requests` | `controllers/restore.go` | 614-632 | 634-652 | identical text, exactly once |
| 55 | 2.16 | `variant_substring` | `controllers/restore.go` | 568-580 | 588-600 | identical text, exactly once |
| 56 | 2.16 | `index` | `controllers/restore_controller.go` | 393-406 | 412-425 | identical text, exactly once |
| 57 | 2.16 | `legacy_active` | `controllers/restore_controller.go` | 723-726 | 744-747 | identical text, exactly once |
| 58 | 2.16 | `sort` | `controllers/restore_controller.go` | 488-489 | 507-508 | identical text, exactly once |
| 59 | 2.16 | `status` | `controllers/restore_controller.go` | 575-599 | 594-620 | **diff-aligned** (see below) |
| 60 | 2.16 | `sync_branch` | `controllers/restore_controller.go` | 502-527 | 521-546 | identical text, exactly once |
| 61 | 2.16 | `phases` | `api/v1beta1/restore_types.go` | 29-41 | 29-41 | identical text, exactly once |
| 62 | 2.16 | `name` | `controllers/utils.go` | 126-133 | 126-133 | identical text, exactly once |
| 63 | 2.16 | `timestamp` | `controllers/utils.go` | 140-147 | 140-147 | identical text, exactly once |
| 64 | 2.17 | `cohort` | `controllers/restore.go` | 206-256 | 226-276 | identical text, exactly once |
| 65 | 2.17 | `correlated` | `controllers/restore.go` | 630-674 | 650-694 | identical text, exactly once |
| 66 | 2.17 | `latest` | `controllers/restore.go` | 597-624 | 617-644 | identical text, exactly once |
| 67 | 2.17 | `one_shot_types` | `controllers/restore.go` | 692-723 | 712-743 | identical text, exactly once |
| 68 | 2.17 | `only_mc` | `controllers/restore.go` | 692-731 | 712-751 | identical text, exactly once |
| 69 | 2.17 | `owner` | `controllers/restore.go` | 828 | 848 | identical text, exactly once |
| 70 | 2.17 | `tokens` | `controllers/restore.go` | 65-72 | 65-72 | identical text, exactly once |
| 71 | 2.17 | `variant_requests` | `controllers/restore.go` | 53-73 | 53-73 | identical text, exactly once |
| 72 | 2.17 | `active` | `controllers/restore_controller.go` | 803-823 | 824-844 | identical text, exactly once |
| 73 | 2.17 | `index` | `controllers/restore_controller.go` | 516-529 | 535-548 | identical text, exactly once |
| 74 | 2.17 | `sort` | `controllers/restore_controller.go` | 611-612 | 630-631 | identical text, exactly once |
| 75 | 2.17 | `status` | `controllers/restore_controller.go` | 745-767 | 764-788 | **diff-aligned** (see below) |
| 76 | 2.17 | `sync_branch` | `controllers/restore_controller.go` | 656-692 | 675-711 | identical text, exactly once |
| 77 | 2.17 | `phases` | `api/v1beta1/restore_types.go` | 31-46 | 31-46 | identical text, exactly once |
| 78 | 2.17 | `name` | `controllers/utils.go` | 126-133 | 126-133 | identical text, exactly once |
| 79 | 2.17 | `timestamp` | `controllers/utils.go` | 140-147 | 140-147 | identical text, exactly once |
| 80 | 5.0 | `cohort` | `controllers/restore.go` | 206-256 | 226-276 | identical to the 2.17 new range at `a92dcaa6` |
| 81 | 5.0 | `correlated` | `controllers/restore.go` | 630-674 | 650-694 | identical to the 2.17 new range at `a92dcaa6` |
| 82 | 5.0 | `latest` | `controllers/restore.go` | 597-624 | 617-644 | identical to the 2.17 new range at `a92dcaa6` |
| 83 | 5.0 | `one_shot_types` | `controllers/restore.go` | 692-723 | 712-743 | identical to the 2.17 new range at `a92dcaa6` |
| 84 | 5.0 | `only_mc` | `controllers/restore.go` | 692-731 | 712-751 | identical to the 2.17 new range at `a92dcaa6` |
| 85 | 5.0 | `owner` | `controllers/restore.go` | 828 | 848 | identical to the 2.17 new range at `a92dcaa6` |
| 86 | 5.0 | `tokens` | `controllers/restore.go` | 65-72 | 65-72 | identical to the 2.17 new range at `a92dcaa6` |
| 87 | 5.0 | `variant_requests` | `controllers/restore.go` | 53-73 | 53-73 | identical to the 2.17 new range at `a92dcaa6` |
| 88 | 5.0 | `active` | `controllers/restore_controller.go` | 803-823 | 824-844 | identical to the 2.17 new range at `a92dcaa6` |
| 89 | 5.0 | `index` | `controllers/restore_controller.go` | 516-529 | 535-548 | identical to the 2.17 new range at `a92dcaa6` |
| 90 | 5.0 | `sort` | `controllers/restore_controller.go` | 611-612 | 630-631 | identical to the 2.17 new range at `a92dcaa6` |
| 91 | 5.0 | `status` | `controllers/restore_controller.go` | 745-767 | 764-788 | **diff-aligned** (see below) |
| 92 | 5.0 | `sync_branch` | `controllers/restore_controller.go` | 656-692 | 675-711 | identical to the 2.17 new range at `a92dcaa6` |
| 93 | 5.0 | `phases` | `api/v1beta1/restore_types.go` | 31-46 | 31-46 | identical to the 2.17 new range at `a92dcaa6` |
| 94 | 5.0 | `name` | `controllers/utils.go` | 126-133 | 126-133 | identical to the 2.17 new range at `a92dcaa6` |
| 95 | 5.0 | `timestamp` | `controllers/utils.go` | 140-147 | 140-147 | identical to the 2.17 new range at `a92dcaa6` |

