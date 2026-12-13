#!/usr/bin/env bash
# Read-only checks around a merge: is the cluster quiet, did the merge land, and what did it change or break?
# Procedure: docs/runbook-review-dependency-pr.md. Tests: scripts/flux-rollout-check.test.sh (run them after a change).
set -Eeuo pipefail

usage() {
    cat <<'USAGE'
Usage: flux-rollout-check.sh ready
       flux-rollout-check.sh snapshot FILE
       flux-rollout-check.sh watch FILE COMMIT

  ready     Exit 0 if every Flux resource is Ready and every workload is fully rolled out
  snapshot  Save the time, the Helm revisions and what is already unhealthy to FILE, before a merge
  watch     Wait until Flux has applied COMMIT and everything is healthy, then report what changed since
            FILE. The report is printed after a timeout too. Workloads already unhealthy in FILE are
            listed but not waited for.

Environment: KUBECONFIG, WATCH_TIMEOUT (seconds, default 900), WATCH_INTERVAL (15), STABLE_POLLS (4)
Exit codes: 0 fine, 1 not ready, or a Helm release failed on the way, 2 usage or a command failed,
            3 watch timed out
USAGE
}

# An unexpected failure must not look like "not ready". (Inside `watch`, a failed poll is retried instead.)
trap 'echo "flux-rollout-check: command failed on line ${LINENO}" >&2; exit 2' ERR

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FLUX=kustomizations.kustomize.toolkit.fluxcd.io,helmreleases.helm.toolkit.fluxcd.io
FLUX+=,gitrepositories.source.toolkit.fluxcd.io,ocirepositories.source.toolkit.fluxcd.io
FLUX+=,helmrepositories.source.toolkit.fluxcd.io,helmcharts.source.toolkit.fluxcd.io
FLUX+=,fluxinstances.fluxcd.controlplane.io
WORKLOADS=deployments.apps,statefulsets.apps,daemonsets.apps,pods

command -v kubectl >/dev/null || { echo "kubectl not found" >&2; exit 2; }
if ! command -v jq >/dev/null; then
    command -v docker >/dev/null || { echo "jq not found, and no docker to run it" >&2; exit 2; }
    jq() { docker run --rm -i ghcr.io/jqlang/jq "$@"; }
fi

get_json() { kubectl get "$1" -A -o json --request-timeout=30s; }

# FluxInstance has no spec.suspend; the operator uses an annotation.
JQ_SUSPENDED='def suspended: .spec.suspend == true
    or .metadata.annotations["fluxcd.controlplane.io/reconcile"] == "disabled";
    def id: "\(.kind)/\(.metadata.namespace)/\(.metadata.name)";'

suspended() { jq -r "${JQ_SUSPENDED}"' .items[] | select(suspended) | id'; }

# An OCI-type HelmRepository has no status at all. FluxInstance keeps observedGeneration in its conditions.
flux_not_ready() {
    jq -r "${JQ_SUSPENDED}"' .items[] | select(suspended | not)
        | select((.kind == "HelmRepository" and .spec.type == "oci") | not)
        | ([.status.conditions[]? | select(.type == "Ready")][0]) as $r
        | (.status.observedGeneration // $r.observedGeneration) as $seen
        | select($r.status != "True" or ($seen != null and $seen != .metadata.generation))
        | "\(id): \(if $r.status != "True" then "\($r.reason // "no Ready condition") \($r.message // "" | gsub("\\s+"; " ") | .[0:160])"
            else "latest spec not observed yet" end)"'
}

# One "id: reason" line per workload that is not fully rolled out. Pods that a ReplicaSet, StatefulSet or
# DaemonSet owns are judged through that owner; pods owned by an operator (CloudNativePG) or by nobody are judged
# directly. Job pods are ignored. OnDelete and partitioned rollouts are never "fully updated", so only
# availability counts there.
workloads_unhealthy() {
    jq -r "${JQ_SUSPENDED}"' .items[]
        | if .kind == "Deployment" then
            (.spec.replicas // 1) as $want
            | select(.status.observedGeneration != .metadata.generation or (.status.updatedReplicas // 0) < $want
                or (.status.availableReplicas // 0) < $want or (.status.replicas // 0) > $want)
            | "\(id): \(.status.updatedReplicas // 0) updated, \(.status.availableReplicas // 0) available of \($want)"
        elif .kind == "StatefulSet" then
            (.spec.replicas // 1) as $want
            | (.spec.updateStrategy.type == "OnDelete" or (.spec.updateStrategy.rollingUpdate.partition // 0) > 0) as $manual
            | select(.status.observedGeneration != .metadata.generation or (.status.readyReplicas // 0) < $want
                or (($manual | not) and (.status.updateRevision != .status.currentRevision)))
            | "\(id): \(.status.updatedReplicas // 0) updated, \(.status.readyReplicas // 0) ready of \($want)"
        elif .kind == "DaemonSet" then
            (.status.desiredNumberScheduled // 0) as $want
            | select(.status.observedGeneration != .metadata.generation or (.status.numberAvailable // 0) < $want
                or (.spec.updateStrategy.type != "OnDelete" and (.status.updatedNumberScheduled // 0) < $want))
            | "\(id): \(.status.updatedNumberScheduled // 0) updated, \(.status.numberAvailable // 0) available of \($want)"
        elif .kind == "Pod" then
            select((.metadata.ownerReferences[0].kind // "") as $o
                | ["ReplicaSet", "StatefulSet", "DaemonSet", "Job"] | index($o) | not)
            | select(.status.phase != "Succeeded")
            | select([.status.conditions[]? | select(.type == "Ready" and .status == "True")] | length == 0)
            | "\(id): \(.status.phase)"
        else empty end'
}

release_revisions() {
    jq '[.items[] | select(.kind == "HelmRelease")
        | {key: "\(.metadata.namespace)/\(.metadata.name)",
           value: {version: (.status.history[0].version // 0), chart: (.status.history[0].chartVersion // "none")}}]
        | from_entries'
}

# Releases whose latest install, upgrade, test or rollback went wrong after time $1. Other reasons
# (ArtifactFailed, DependencyNotReady) are normal for a moment during a Flux upgrade.
releases_failed_since() {
    jq -r --arg t "$1" '.items[] | select(.kind == "HelmRelease") | . as $h
        | ((.status.conditions[]? | select(.type == "Ready" and .status == "False" and .lastTransitionTime >= $t)
                | select(.reason | test("^(Install|Upgrade|Test|Rollback|Uninstall)|RetriesExceeded|MissingRollbackTarget"))
                | .reason),
           (.status.history[]? | select((.lastDeployed // "") >= $t and (.status | IN("deployed", "superseded") | not))
                | "revision \(.version) \(.status)"))
        | "\($h.metadata.namespace)/\($h.metadata.name): \(.)"'
}

# Drop the "id: reason" lines whose id is in $1 (ids separated by spaces; an id never contains one).
without() {
    awk -v ids="$1" 'BEGIN {n = split(ids, a, " "); for (i = 1; i <= n; i++) skip[a[i]] = 1}
        {id = $0; sub(/: .*/, "", id)} length($0) && !(id in skip)'
}

section() {
    echo "--- $1"
    if [[ -n "$2" ]]; then printf '%s\n' "$2"; else echo "none"; fi
}

cmd_ready() {
    local flux work bad
    flux="$(get_json "${FLUX}")"
    work="$(get_json "${WORKLOADS}")"
    if [[ "$(printf '%s' "${flux}" | jq '[.items[] | select(.kind == "Kustomization")] | length')" == 0 ]]; then
        echo "no Flux Kustomizations found: is KUBECONFIG the right cluster?" >&2
        exit 2
    fi
    section "suspended (not checked)" "$(printf '%s' "${flux}" | suspended)"
    bad="$(printf '%s' "${flux}" | flux_not_ready; printf '%s' "${work}" | workloads_unhealthy)"
    if [[ -n "${bad}" ]]; then
        section "NOT READY" "${bad}"
        exit 1
    fi
    echo "READY"
}

cmd_snapshot() {
    local now flux work revisions unhealthy
    now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    flux="$(get_json "${FLUX}")"
    work="$(get_json "${WORKLOADS}")"
    revisions="$(printf '%s' "${flux}" | release_revisions)"
    unhealthy="$(printf '%s' "${work}" | workloads_unhealthy)"
    printf '%s' "${revisions}" | jq --arg t "${now}" --arg u "${unhealthy}" \
        '{time: $t, releases: ., unhealthy: ($u | split("\n") | map(select(length > 0) | sub(": .*"; "")))}' >"$1"
    section "suspended (a merge will not deploy these)" "$(printf '%s' "${flux}" | suspended)"
    section "already unhealthy (watch will not wait for these)" "${unhealthy}"
    echo "saved $1"
}

# Prints why COMMIT is not live yet, or nothing once every Kustomization applied a revision that contains it.
# Runs inside `if ! poll`, where errexit is off, so each step checks its own result.
not_applied() {
    local head
    head="$(printf '%s' "${FLUX_JSON}" | jq -r '.items[]
        | select(.kind == "GitRepository" and .metadata.name == "flux-system")
        | .status.artifact.revision // "" | split(":") | last // ""')" || return 1
    [[ -n "${head}" ]] || { echo "Flux has no Git revision"; return 0; }
    # Flux can fetch a commit newer than the last local fetch.
    git -C "${REPO}" cat-file -e "${head}^{commit}" 2>/dev/null || git -C "${REPO}" fetch -q origin || return 1
    if ! git -C "${REPO}" merge-base --is-ancestor "$1" "${head}"; then
        echo "Flux is still at ${head:0:8}"
        return 0
    fi
    printf '%s' "${FLUX_JSON}" | jq -r --arg h "${head}" '[.items[]
        | select(.kind == "Kustomization" and .spec.suspend != true and .spec.sourceRef.name == "flux-system")
        | select((.status.lastAppliedRevision // "") | endswith($h) | not)]
        | if length > 0 then "\(length) Kustomizations not on \($h[0:8]) yet" else empty end'
}

# Sets FLUX_JSON, WORK_JSON, PENDING, BAD and adds to FAILED. Returns 1 if the cluster could not be read.
FLUX_JSON='' WORK_JSON='' PENDING='' BAD='' FAILED=''
poll() {
    local commit="$1" since="$2" known="$3" flux work flux_bad work_bad failed
    flux="$(get_json "${FLUX}")" || return 1
    work="$(get_json "${WORKLOADS}")" || return 1
    FLUX_JSON="${flux}" WORK_JSON="${work}"
    PENDING="$(not_applied "${commit}")" || return 1
    flux_bad="$(printf '%s' "${flux}" | flux_not_ready)" || return 1
    work_bad="$(printf '%s' "${work}" | workloads_unhealthy | without "${known//$'\n'/ }")" || return 1
    failed="$(printf '%s' "${flux}" | releases_failed_since "${since}")" || return 1
    BAD="$(printf '%s\n%s\n' "${flux_bad}" "${work_bad}" | awk 'length')"
    FAILED="$(printf '%s\n%s\n' "${FAILED}" "${failed}" | awk 'length && !seen[$0]++')"
}

cmd_watch() {
    local file="$1" commit since known stable=0 deadline timed_out=''
    git -C "${REPO}" cat-file -e "$2^{commit}" 2>/dev/null || git -C "${REPO}" fetch -q origin
    commit="$(git -C "${REPO}" rev-parse --verify "$2^{commit}")"
    since="$(jq -er .time <"${file}")"
    known="$(jq -r '.unhealthy[]' <"${file}")"
    deadline=$((SECONDS + ${WATCH_TIMEOUT:-900}))
    while ((stable < ${STABLE_POLLS:-4})); do
        if ((SECONDS >= deadline)); then
            timed_out=yes
            break
        fi
        if ! poll "${commit}" "${since}" "${known}"; then
            stable=0
            echo "$(date -u +%H:%M:%S) could not read the cluster, retrying"
        else
            if [[ -z "${PENDING}${BAD}" ]]; then stable=$((stable + 1)); else stable=0; fi
            printf '%s %s; not healthy: %s\n' "$(date -u +%H:%M:%S)" "${PENDING:-applied}" \
                "$(printf '%s' "${BAD}" | awk 'END {print NR}')"
            [[ -z "${BAD}" ]] || printf '%s\n' "${BAD}" | awk 'NR <= 5 {print "  " $0}'
        fi
        ((stable >= ${STABLE_POLLS:-4})) || sleep "${WATCH_INTERVAL:-15}"
    done

    if [[ -z "${FLUX_JSON}" ]]; then
        echo "TIMED OUT: the cluster could never be read"
        exit 3
    fi
    if [[ -n "${timed_out}" ]]; then
        echo "TIMED OUT. The report uses the last data that could be read."
        section "commit" "${PENDING:-applied}"
        section "still not healthy" "${BAD}"
    fi
    report "${file}" "${since}" "${known}"
    [[ -z "${timed_out}" ]] || exit 3
    [[ -z "${FAILED}" ]] || exit 1
}

report() {
    local file="$1" since="$2" known="$3" deploy logs replaced
    section "Helm releases changed since ${since}" "$({ cat "${file}"; printf '%s' "${FLUX_JSON}" | release_revisions; } |
        jq -rs '.[0].releases as $old | .[1] as $new | (($old + $new) | keys[]) as $k
            | select($old[$k] != $new[$k])
            | def show: if . == null then "absent" else "v\(.version) \(.chart)" end;
            "\($k): \($old[$k] | show) -> \($new[$k] | show)"
            + (if $old[$k] and $new[$k] and $new[$k].version - $old[$k].version > 1
                then " (more than one revision: retried, rolled back, or several merges)" else "" end)')"
    section "Helm releases that failed on the way" "${FAILED}"
    section "suspended (nothing deployed)" "$(printf '%s' "${FLUX_JSON}" | suspended)"
    section "already unhealthy before the merge (not waited for)" "${known}"

    # creationTimestamp, not startTime: a pod that cannot be scheduled has no startTime.
    section "pods created (Job pods left out)" "$(printf '%s' "${WORK_JSON}" | jq -r --arg t "${since}" '.items[]
        | select(.kind == "Pod" and .metadata.creationTimestamp >= $t and (.metadata.ownerReferences[0].kind // "") != "Job")
        | (if any(.status.conditions[]?; .type == "Ready" and .status == "True") then "Ready" else "NOT READY (\(.status.phase))" end) as $s
        | "\(.metadata.namespace)/\(.metadata.name) on \(.spec.nodeName // "no node"): \($s)"')"
    section "containers restarted" "$(printf '%s' "${WORK_JSON}" | jq -r --arg t "${since}" '.items[] | select(.kind == "Pod")
        | . as $p | (.status.initContainerStatuses[]?, .status.containerStatuses[]?)
        | select((.lastState.terminated.finishedAt // "") >= $t)
        | "\($p.metadata.namespace)/\($p.metadata.name) \(.name): \(.lastState.terminated.reason)"')"
    section "containers stuck now" "$(printf '%s' "${WORK_JSON}" | jq -r '.items[] | select(.kind == "Pod")
        | . as $p | (.status.initContainerStatuses[]?, .status.containerStatuses[]?)
        | select((.state.waiting.reason // "PodInitializing") | IN("PodInitializing", "ContainerCreating") | not)
        | "\($p.metadata.namespace)/\($p.metadata.name) \(.name): \(.state.waiting.reason)"')"

    echo "--- Flux controller errors"
    for deploy in source-controller kustomize-controller helm-controller notification-controller flux-operator; do
        replaced="$(printf '%s' "${WORK_JSON}" | jq -r --arg t "${since}" --arg d "${deploy}-" '[.items[]
            | select(.kind == "Pod" and .metadata.namespace == "flux-system" and .metadata.creationTimestamp >= $t)
            | select(.metadata.name | startswith($d)) | .metadata.creationTimestamp] | max // ""')"
        [[ -z "${replaced}" ]] || replaced=" (new pod at ${replaced}; the old pod's log is not counted)"
        if logs="$(kubectl -n flux-system logs "deploy/${deploy}" --since-time="${since}" --request-timeout=30s 2>/dev/null)"; then
            printf '%s: %s%s\n' "${deploy}" "$(printf '%s\n' "${logs}" | awk '/"level":"error"/ {n++} END {print n + 0}')" "${replaced}"
        else
            echo "${deploy}: log not readable"
        fi
    done
}

case "${1:-}:$#" in
    ready:1) cmd_ready ;;
    snapshot:2) cmd_snapshot "$2" ;;
    watch:3) cmd_watch "$2" "$3" ;;
    -h:1 | --help:1) usage ;;
    *) usage >&2; exit 2 ;;
esac
