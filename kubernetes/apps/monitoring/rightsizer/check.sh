#!/usr/bin/env bash
# Runs every test inside the KRR image the CronJob uses. Run it after changing a script or bumping KRR.
set -euo pipefail
cd "$(dirname "$0")"
tag=$(awk '$1 == "tag:" {print $2}' app/helmrelease.yaml)
docker run --rm --network none -e PYTHONPATH=/app -v "$PWD:/w:ro" "docker.io/robustadev/krr:$tag" \
  python -B -m unittest discover -s /w/tests
