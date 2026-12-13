#!/usr/bin/env bash
# Tests for flux-rollout-check.sh against a fake kubectl. Needs git, and jq or docker. Never contacts a cluster.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(mktemp -d)" || exit 2
trap 'rm -rf "${ROOT:?}"' EXIT
HEAD="$(git -C "${HERE}" rev-parse HEAD)"
PARENT="$(git -C "${HERE}" rev-parse HEAD~1)"
FAILS=0
CASE=0

# Answers the Nth "get flux" call from flux.N.json if that exists, else flux.json; the same for workloads.
# FAIL_FLUX_CALL names the call that fails, or "all".
mkdir "${ROOT}/bin"
cat >"${ROOT}/bin/kubectl" <<'FAKE'
#!/usr/bin/env bash
case "$*" in
    *logs*) [[ -z "${FAIL_LOGS:-}" ]] || exit 1; echo '{"level":"error"}'; exit ;;
    *kustomizations*) kind=flux ;;
    *deployments*) kind=work ;;
    *) echo "unexpected call: $*" >&2; exit 9 ;;
esac
n=$(($(cat "${T}/${kind}.n") + 1))
echo "${n}" >"${T}/${kind}.n"
if [[ "${kind}" == flux && ( "${FAIL_FLUX_CALL:-}" == "${n}" || "${FAIL_FLUX_CALL:-}" == all ) ]]; then
    echo "connection refused" >&2
    exit 1
fi
file="${T}/${kind}.${n}.json"
[[ -f "${file}" ]] || file="${T}/${kind}.json"
# Like the real one, return only the kinds that were asked for.
if [[ "$*" == *fluxinstances* ]]; then cat "${file}"; else sed 's/"kind":"FluxInstance"/"kind":"NotAskedFor"/; s/Progressing/Hidden/' "${file}"; fi
FAKE
chmod +x "${ROOT}/bin/kubectl"
export PATH="${ROOT}/bin:${PATH}" WATCH_INTERVAL=0 STABLE_POLLS=2

OK='"conditions":[{"type":"Ready","status":"True","reason":"Ok"}]'
meta() { printf '"metadata":{"namespace":"%s","name":"%s","generation":1,"creationTimestamp":"%s"%s}' "$1" "$2" "${3:-2020-01-01T00:00:00Z}" "${4:-}"; }
GIT="{\"kind\":\"GitRepository\",$(meta flux-system flux-system),\"spec\":{},\"status\":{\"observedGeneration\":1,\"artifact\":{\"revision\":\"main@sha1:${HEAD}\"},${OK}}}"
KS="{\"kind\":\"Kustomization\",$(meta a app),\"spec\":{\"sourceRef\":{\"name\":\"flux-system\"}},\"status\":{\"observedGeneration\":1,\"lastAppliedRevision\":\"main@sha1:${HEAD}\",${OK}}}"
hr() { # version, conditions, extra spec, extra history
    printf '{"kind":"HelmRelease",%s,"spec":{%s},"status":{"observedGeneration":1,"history":[{"version":%s,"chartVersion":"1.0.%s","status":"deployed","lastDeployed":"2020-01-01T00:00:00Z"}%s],%s}}' \
        "$(meta a app)" "${3:-}" "$1" "$1" "${4:-}" "${2:-${OK}}"
}
cond() { printf '"conditions":[{"type":"Ready","status":"%s","reason":"%s","lastTransitionTime":"2099-01-01T00:00:00Z"}]' "$1" "$2"; }
deploy() { # name, available
    printf '{"kind":"Deployment",%s,"spec":{"replicas":1},"status":{"observedGeneration":1,"replicas":1,"updatedReplicas":1,"availableReplicas":%s}}' "$(meta a "$1")" "$2"
}
pod() { # name, owner kind, ready, extra status
    printf '{"kind":"Pod",%s,"spec":{},"status":{"phase":"Pending","conditions":[{"type":"Ready","status":"%s"}]%s}}' \
        "$(meta a "$1" 2099-01-01T00:00:00Z ",\"ownerReferences\":[{\"kind\":\"$2\"}]")" "$3" "${4:-}"
}
items() { local IFS=,; printf '{"items":[%s]}' "$*"; }
rewind() { echo 0 >"${T}/flux.n"; echo 0 >"${T}/work.n"; }
# A new directory per case, with a healthy cluster in it.
reset() {
    CASE=$((CASE + 1))
    export T="${ROOT}/${CASE}" WATCH_TIMEOUT=60
    mkdir "${T}"
    unset FAIL_FLUX_CALL FAIL_LOGS
    rewind
    items "${GIT}" "${KS}" "$(hr 1)" >"${T}/flux.json"
    items "$(deploy web 1)" >"${T}/work.json"
}
snapshot() { "${HERE}/flux-rollout-check.sh" snapshot "${T}/before.json" >/dev/null || echo "snapshot failed"; rewind; }

# check NAME WANT_EXIT WANT_REGEX ARGS...   (a regex starting with ! must not match)
check() {
    local name="$1" want="$2" regex="$3" out rc found=no expected=yes
    shift 3
    out="$("${HERE}/flux-rollout-check.sh" "$@" 2>&1)"
    rc=$?
    [[ "${regex}" != !* ]] || expected=no
    if grep -Eq -- "${regex#!}" <<<"${out}"; then found=yes; fi
    if [[ "${rc}" == "${want}" && "${found}" == "${expected}" ]]; then
        echo "ok   ${name}"
    else
        FAILS=$((FAILS + 1))
        printf 'FAIL %s: exit %s (want %s), want /%s/\n%s\n' "${name}" "${rc}" "${want}" "${regex}" "${out}"
    fi
}
watch() { check "$1" "$2" "$3" watch "${T}/before.json" "${HEAD}"; }

reset; check "ready: healthy" 0 '^READY' ready
reset; items >"${T}/flux.json"; check "ready: wrong cluster" 2 'right cluster' ready
reset; export FAIL_FLUX_CALL=1; check "ready: API error is not 'not ready'" 2 'command failed' ready
reset; check "unknown command" 2 'Usage' bogus

# A Flux upgrade is tracked by FluxInstance only.
reset; items "${GIT}" "${KS}" "{\"kind\":\"FluxInstance\",$(meta flux-system flux),\"spec\":{},\"status\":{$(cond Unknown Progressing)}}" >"${T}/flux.json"
check "ready: FluxInstance progressing" 1 'FluxInstance/flux-system/flux: Progressing' ready

# Flux can be Ready while the workloads are not.
reset; items "$(deploy web 0)" >"${T}/work.json"; check "ready: deployment unavailable" 1 'Deployment/a/web' ready
reset; items "$(pod pg-1 Cluster False)" >"${T}/work.json"; check "ready: operator-owned pod" 1 'Pod/a/pg-1' ready
reset; items "$(pod job-1 Job False)" >"${T}/work.json"; check "ready: Job pod ignored" 0 '^READY' ready
reset; snapshot; watch "watch: settles" 0 '!NOT READY'
reset; snapshot; items "$(deploy web 0)" >"${T}/work.1.json"
watch "watch: waits for a rollout, then settles" 0 'not healthy: 1'
reset; snapshot; items "$(deploy web 0)" >"${T}/work.json"; export WATCH_TIMEOUT=2
watch "watch: broken workload never settles" 3 'Deployment/a/web: 1 updated, 0 available of 1'
reset; items "$(deploy old 0)" "$(deploy older 0)" >"${T}/work.json"; snapshot
watch "watch: already unhealthy is listed, not waited for" 0 '^Deployment/a/older$'

# Init containers, and a pod that was never scheduled (no startTime).
INIT=',"initContainerStatuses":[{"name":"config","state":{"waiting":{"reason":"CrashLoopBackOff"}},"lastState":{"terminated":{"reason":"OOMKilled","finishedAt":"2099-01-01T00:00:00Z"}}}]'
reset; snapshot; items "$(pod cni DaemonSet False "${INIT}")" >"${T}/work.json"
watch "watch: init container restart" 0 'a/cni config: OOMKilled'
rewind; watch "watch: init container stuck" 0 'a/cni config: CrashLoopBackOff'
rewind; watch "watch: unscheduled pod" 0 'a/cni on no node: NOT READY'

# API errors while the cluster is unsteady.
reset; snapshot; export FAIL_FLUX_CALL=2; watch "watch: survives an API error" 0 'retrying'
reset; snapshot; export FAIL_FLUX_CALL=all WATCH_TIMEOUT=1; watch "watch: API never answers" 3 'never be read'
reset; snapshot; export FAIL_LOGS=1; watch "watch: unreadable log does not cut the report" 0 'flux-operator: log not readable'

# A timeout still prints the report.
reset; snapshot; items "${GIT}" "${KS}" "$(hr 3 "$(cond False RollbackSucceeded)")" >"${T}/flux.json"; export WATCH_TIMEOUT=2
watch "watch: timeout still reports" 3 'a/app: v1 1.0.1 -> v3 1.0.3 \(more than one'
rewind; watch "watch: timeout names the failed release" 3 '^a/app: RollbackSucceeded'

# A failure that recovered is still reported.
reset; snapshot; items "${GIT}" "${KS}" "$(hr 2 "$(cond False UpgradeFailed)")" >"${T}/flux.1.json"
watch "watch: failed, then recovered" 1 '^a/app: UpgradeFailed'
reset; snapshot; items "${GIT}" "${KS}" "$(hr 3 '' '' ',{"version":2,"status":"failed","lastDeployed":"2099-01-01T00:00:00Z"}')" >"${T}/flux.json"
watch "watch: failure only in history" 1 'a/app: revision 2 failed'
reset; snapshot; items "${GIT}" "${KS}" "$(hr 1 "$(cond False ArtifactFailed)")" >"${T}/flux.1.json"
watch "watch: a passing source error is not a failure" 0 '!^a/app: ArtifactFailed'

reset; snapshot; items "${GIT}" "${KS}" "$(hr 1 '' '"suspend":true')" >"${T}/flux.json"
watch "watch: suspended release is named" 0 'HelmRelease/a/app'

reset; snapshot
items "{\"kind\":\"Pod\",$(meta flux-system helm-controller-x 2099-01-01T00:00:00Z ',"ownerReferences":[{"kind":"ReplicaSet"}]'),\"spec\":{},\"status\":{}}" >"${T}/work.json"
watch "watch: replaced controller is flagged" 0 'helm-controller: 1 \(new pod at'

# The commit has to be live, not only everything Ready.
reset; snapshot; items "${GIT//${HEAD}/${PARENT}}" "${KS}" >"${T}/flux.json"; export WATCH_TIMEOUT=2
watch "watch: commit not fetched" 3 'Flux is still at'
reset; snapshot; items "${GIT}" "${KS//${HEAD}/${PARENT}}" >"${T}/flux.json"; export WATCH_TIMEOUT=2
watch "watch: commit not applied" 3 '1 Kustomizations not on'

if [[ "${FAILS}" != 0 ]]; then
    echo "${FAILS} failed"
    exit 1
fi
echo "all passed"
