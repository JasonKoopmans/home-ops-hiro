# Runbook: removing an application

> **Use the two-phase GitOps pattern below — never use `kubectl delete` directly.** Direct deletions bypass Flux's inventory tracking and will be re-applied on the next reconciliation.

## How Flux Cleanup Works in This Repo

- `cluster-apps` has `prune: true` and `deletionPolicy: WaitForTermination`, and patches this onto every child Kustomization.
- App Kustomizations have `prune: true`: Flux tracks every resource it applies and deletes resources that disappear from source.
- When a Flux **Kustomization CR is deleted**, Flux finalizes it by pruning its full inventory — HelmReleases, PVCs, ConfigMaps, Secrets, etc.
- When a **HelmRelease is deleted**, the Helm controller runs `helm uninstall`, removing all Helm-managed resources.

## Two-Phase Removal

Use the Taskfile tasks. Each phase is its own pull request: the tasks edit and commit on your current branch but do not push, because `main` only takes pull requests and Flux acts on `origin/main`.

```sh
# Phase 1: remove the HelmRelease → once merged, Flux triggers helm uninstall (pods, services, routes)
git fetch origin && git switch -c feat/<app-name>-removal-1 origin/main
task app:decommission:phase1 path=<namespace-group>/<app-name>
# Push, open a PR, merge it

# Verify the HelmRelease and all pods are gone before continuing
kubectl get helmrelease,pods -n <namespace> | grep <app-name>

# Phase 2: remove the Kustomization entry and all app files → once merged, Flux prunes remaining resources
git fetch origin && git switch -c feat/<app-name>-removal-2 origin/main
task app:decommission:phase2 path=<namespace-group>/<app-name>
# Push, open a PR, merge it
```

Or manually:

**Phase 1** — Edit `kubernetes/apps/<group>/<app>/app/kustomization.yaml` and remove `./helmrelease.yaml` from the resources list. Merge that as a PR. The app's Kustomization remains alive so Flux prunes only the HelmRelease, triggering `helm uninstall`.

**Phase 2** — Remove `./<app>/ks.yaml` from `kubernetes/apps/<group>/kustomization.yaml`, then delete the entire app directory. Merge that as a second PR. Flux prunes the Kustomization and all remaining tracked resources (PVCs, OCIRepository, ConfigMaps, Secrets).

## Watchouts

**Shared resource names:** The convention is one OCIRepository per app, named after the app, so removals are self-contained. If you ever encounter a resource shared by multiple apps (same name, same namespace, shipped by more than one Kustomization), transfer ownership first: remove it from the departing app's `app/kustomization.yaml` during Phase 1, verify the surviving app still reconciles, then run Phase 2. Check with:

```sh
grep -r "kind: OCIRepository" kubernetes/apps/<group>/
```

**Other apps that name it:** `git grep <app-name>` before phase 1. A KEDA trigger, an alert's regex or a shared volume's affinity
can break when the app goes. Settings held inside another app's database (Prowlarr's app list) are not in Git.

**PVC data:** Phase 2 deletes PVCs and, with Longhorn's `Delete` reclaim policy, the underlying volumes. Take a Longhorn snapshot/backup before Phase 2 if the data needs to be preserved.

**S3 backups outlive the app.** Deleting the volume does not delete its Longhorn backups, and nothing removes them later. Keep them as the last copy, or delete them once the owner is sure: [gotchas-storage](gotchas-storage.md#backups-of-a-deleted-volume-stay-in-s3-until-someone-deletes-them).

**Apps without a HelmRelease:** If the app uses only raw manifests, skip Phase 1 — the Kustomization prune handles full cleanup.
