#!/usr/bin/env bash
# Fail when the vendored barman-cloud plugin manifest has a controller image tag that differs from
# its SIDECAR_IMAGE tag.
#
# Renovate bumps the controller `image:` line of the vendored manifest but cannot see the base64
# SIDECAR_IMAGE Secret, so the sidecar injected into every Postgres pod silently stays on the old
# version. On 2026-12-20 that skew (controller v0.16.0, sidecar v0.14.0) broke every restore with
# "no plugin supports the restore job hooks capability" once CNPG 1.31.0 landed.
#
# Usage: check-barman-sidecar-skew.sh [manifest]
set -o errexit
set -o nounset
set -o pipefail

manifest="${1:-kubernetes/apps/database/cloudnative-pg/app/plugin-barman-cloud-manifest.yaml}"

controller="$(grep -E '^\s+image: ghcr\.io/cloudnative-pg/plugin-barman-cloud:' "$manifest" | head -1 | sed -E 's/.*://')"
encoded="$(awk '/SIDECAR_IMAGE: \|/{getline a; getline b; gsub(/[ \t]/,"",a); gsub(/[ \t]/,"",b); print a b; exit}' "$manifest")"
sidecar_ref="$(printf '%s' "$encoded" | base64 -d 2>/dev/null || true)"
sidecar="${sidecar_ref##*:}"

if [ -z "$controller" ] || [ -z "$sidecar" ]; then
  echo "ERROR: could not read the controller tag ('$controller') or the SIDECAR_IMAGE tag ('$sidecar') from $manifest" >&2
  exit 2
fi

if [ "$controller" != "$sidecar" ]; then
  echo "ERROR: barman-cloud plugin version skew in $manifest" >&2
  echo "  controller image tag: $controller" >&2
  echo "  SIDECAR_IMAGE tag:    $sidecar ($sidecar_ref)" >&2
  echo "  Re-vendor the whole release manifest (see the file header), do not bump one line." >&2
  exit 1
fi

echo "OK: barman-cloud controller and sidecar are both $controller"
