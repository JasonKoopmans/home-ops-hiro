#!/usr/bin/env bash
# Read-only checks around a merge: is Flux quiet, and what did the merge change?
# Procedure: docs/runbook-review-dependency-pr.md
set -Eeuo pipefail

usage() {
    cat <<'USAGE'
Usage: flux-rollout-check.sh ready
       flux-rollout-check.sh snapshot FILE
       flux-rollout-check.sh watch FILE COMMIT

  ready     Exit 0 if every Flux resource that is not suspended is Ready and observed
  snapshot  Save the time and the Helm release revisions to FILE, before a merge
  watch     Wait until Flux has applied COMMIT and settled, then list what changed since FILE

Environment: KUBECONFIG, WATCH_TIMEOUT (seconds, default 900), WATCH_INTERVAL (15), STABLE_POLLS (4)
Exit codes: 0 fine, 1 not ready or failures found, 2 usage or a command failed, 3 watch timed out
USAGE
}

# An unexpected failure (API unreachable, bad JSON) must not look like "not ready".
trap 'echo "flux-rollout-check: command failed on line ${LINENO}" >&2; exit 2' ERR

RESOURCES=kustomizations.kustomize.toolkit.fluxcd.io,helmreleases.helm.toolkit.fluxcd.io
RESOURCES+=,gitrepositories.source.toolkit.fluxcd.io,ocirepositories.source.toolkit.fluxcd.io
RESOURCES+=,helmrepositories.source.toolkit.fluxcd.io,helmcharts.source.toolkit.fluxcd.io

command -v kubectl >/dev/null || { echo "kubectl not found" >&2; exit 2; }
if ! command -v jq >/dev/null; then
    command -v docker >/dev/null || { echo "jq not found, and no docker to run it" >&2; exit 2; }
    jq() { docker run --rm -i ghcr.io/jqlang/jq "$@"; }
fi

flux_json() { kubectl get "${RESOURCES}" -A -o json; }

# An OCI-type HelmRepository has no status at all, so it is never counted.
not_ready() {
    jq -r '.items[]
        | select(.spec.suspend != true)
        | select((.kind == "HelmRepository" and .spec.type == "oci") | not)
        | ([.status.conditions[]? | select(.type == "Ready")][0]) as $r
        | select($r.status != "True" or .status.observedGeneration != .metadata.generation)
        | "\(.kind)/\(.metadata.namespace)/\(.metadata.name): \(if .status.observedGeneration != .metadata.generation
            then "latest spec not observed yet" else ($r.reason // "no Ready condition") end)"'
}

release_revisions() {
    jq '[.items[] | select(.kind == "HelmRelease")
        | {key: "\(.metadata.namespace)/\(.metadata.name)",
           value: "v\(.status.history[0].version // 0) \(.status.history[0].chartVersion // "none")"}]
        | from_entries'
}

cmd_ready() {
    local json bad
    json="$(flux_json)"
    printf '%s' "${json}" | jq -r '.items[] | select(.spec.suspend == true)
        | "suspended (ignored): \(.kind)/\(.metadata.namespace)/\(.metadata.name)"'
    bad="$(printf '%s' "${json}" | not_ready)"
    if [[ -n "${bad}" ]]; then
        printf 'NOT READY\n%s\n' "${bad}"
        exit 1
    fi
    printf 'READY: %s Flux resources\n' "$(printf '%s' "${json}" | jq '.items | length')"
}

cmd_snapshot() {
    local json revisions
    json="$(flux_json)"
    revisions="$(printf '%s' "${json}" | release_revisions)"
    printf '%s' "${revisions}" | jq --arg t "$(date -u +%Y-%m-%dT%H:%M:%SZ)" '{time: $t, releases: .}' >"$1"
    echo "saved $1"
}

# Prints nothing once the commit is in the fetched revision and every Kustomization applied that revision.
not_applied() {
    local json="$1" commit="$2" head
    head="$(printf '%s' "${json}" | jq -r '.items[]
        | select(.kind == "GitRepository" and .metadata.name == "flux-system")
        | .status.artifact.revision | split(":")[1]')"
    # Flux can fetch a commit newer than the last local fetch.
    git cat-file -e "${head}^{commit}" 2>/dev/null || git fetch -q origin
    if ! git merge-base --is-ancestor "${commit}" "${head}"; then
        echo "Flux is still at ${head:0:8}"
        return
    fi
    printf '%s' "${json}" | jq -r --arg h "${head}" '[.items[]
        | select(.kind == "Kustomization" and .spec.suspend != true and .spec.sourceRef.name == "flux-system")
        | select((.status.lastAppliedRevision // "") | endswith($h) | not)]
        | if length > 0 then "\(length) Kustomizations not on \($h[0:8]) yet" else empty end'
}

cmd_watch() {
    local file="$1" commit since json pending bad stable=0 deadline
    commit="$(git rev-parse --verify "$2^{commit}")"
    since="$(jq -r .time <"${file}")"
    deadline=$((SECONDS + ${WATCH_TIMEOUT:-900}))
    while ((stable < ${STABLE_POLLS:-4})); do
        if ((SECONDS >= deadline)); then
            echo "TIMED OUT"
            exit 3
        fi
        json="$(flux_json)"
        pending="$(not_applied "${json}" "${commit}")"
        bad="$(printf '%s' "${json}" | not_ready)"
        if [[ -z "${pending}${bad}" ]]; then stable=$((stable + 1)); else stable=0; fi
        printf '%s %s; not ready: %s\n' "$(date -u +%H:%M:%S)" "${pending:-applied}" \
            "$(printf '%s' "${bad}" | awk 'END {print NR}')"
        [[ -z "${bad}" ]] || printf '%s\n' "${bad}" | awk 'NR <= 5 {print "  " $0}'
        ((stable >= ${STABLE_POLLS:-4})) || sleep "${WATCH_INTERVAL:-15}"
    done
    report "${file}" "${since}" "${json}"
}

report() {
    local file="$1" since="$2" json="$3" pods failures deploy logs
    echo "--- Helm releases changed since ${since}"
    { cat "${file}"; printf '%s' "${json}" | release_revisions; } | jq -rs '.[0].releases as $old | .[1] as $new
        | (($old + $new) | keys[]) as $k | select($old[$k] != $new[$k])
        | "\($k): \($old[$k] // "absent") -> \($new[$k] // "removed")"'

    echo "--- releases with failures"
    failures="$(printf '%s' "${json}" | jq -r '.items[]
        | select(.kind == "HelmRelease" and (.status.failures // 0) > 0)
        | "\(.metadata.namespace)/\(.metadata.name): \(.status.failures)"')"
    [[ -z "${failures}" ]] || printf '%s\n' "${failures}"

    pods="$(kubectl get pods -A -o json)"
    echo "--- pods started (Job pods left out)"
    printf '%s' "${pods}" | jq -r --arg t "${since}" '.items[]
        | select((.status.startTime // "") > $t and (.metadata.ownerReferences[0].kind // "") != "Job")
        | "\(.metadata.namespace)/\(.metadata.name) on \(.spec.nodeName) \(.status.phase)"'
    echo "--- containers restarted"
    printf '%s' "${pods}" | jq -r --arg t "${since}" '.items[] | . as $p | .status.containerStatuses[]?
        | select((.lastState.terminated.finishedAt // "") > $t)
        | "\($p.metadata.namespace)/\($p.metadata.name) \(.name): \(.lastState.terminated.reason)"'

    # A restarted controller only shows the log of its new pod.
    echo "--- Flux controller errors"
    for deploy in source-controller kustomize-controller helm-controller notification-controller flux-operator; do
        logs="$(kubectl -n flux-system logs "deploy/${deploy}" --since-time="${since}")"
        printf '%s: %s\n' "${deploy}" "$(printf '%s\n' "${logs}" | awk '/"level":"error"/ {n++} END {print n + 0}')"
    done
    [[ -z "${failures}" ]] || exit 1
}

case "${1:-}:$#" in
    ready:1) cmd_ready ;;
    snapshot:2) cmd_snapshot "$2" ;;
    watch:3) cmd_watch "$2" "$3" ;;
    -h:1 | --help:1) usage ;;
    *) usage >&2; exit 2 ;;
esac
