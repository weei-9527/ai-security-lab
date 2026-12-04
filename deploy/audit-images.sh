#!/usr/bin/env bash
# Only immutable image files, never the deployed data volumes, enter the scanner.
set -euo pipefail
umask 077
if [ "$#" -ne 3 ]; then
  printf '%s\n' 'usage: audit-images.sh OUTPUT_DIR WEB_IMAGE PROXY_IMAGE' >&2
  exit 2
fi

asl_trivy_image='aquasec/trivy:0.76.2@sha256:8f6bb947dbc528902e11f2f5be52f7b519f6a39d5d148f41166f2040499768fb'
asl_audit_parent=$(dirname -- "$1")
mkdir -p "$asl_audit_parent"
mkdir -m 700 "$1"
asl_audit_output=$(realpath "$1")
asl_audit_stage=$(mktemp -d)
trap 'rm -rf -- "$asl_audit_stage"' EXIT
mkdir "$asl_audit_stage/cache"
asl_audit_user="$(id -u):$(id -g)"
asl_audit_web="$2"
asl_audit_proxy="$3"

asl_web_id=$(docker image inspect --format '{{.Id}}' "$asl_audit_web")
asl_proxy_id=$(docker image inspect --format '{{.Id}}' "$asl_audit_proxy")
docker run --rm -i --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --entrypoint python "$asl_web_id" - < deploy/collect_python_notices.py > "$asl_audit_output/python-notices.json"

docker pull "$asl_trivy_image"
asl_trivy_run=(docker run --rm --read-only --cap-drop ALL --security-opt no-new-privileges
  --user "$asl_audit_user" --tmpfs /tmp:rw,nosuid,nodev
  -e TRIVY_SKIP_VERSION_CHECK=true -e TRIVY_DISABLE_TELEMETRY=true
  --mount "type=bind,src=$asl_audit_stage/cache,dst=/cache")
"${asl_trivy_run[@]}" "$asl_trivy_image" image --cache-dir /cache --download-db-only \
  --db-repository ghcr.io/aquasecurity/trivy-db:2 --no-progress
cp "$asl_audit_stage/cache/db/metadata.json" "$asl_audit_output/vulnerability-db.json"

scan_image() {
  local label="$1" image="$2"
  local input="$asl_audit_stage/image.tar"
  docker save --output "$input" "$image"
  docker image inspect "$image" > "$asl_audit_stage/inspect.json"
  python3 - "$input" "$asl_audit_stage/inspect.json" <<'PY' > "$asl_audit_output/$label.image.json"
import json
import sys
from pathlib import Path
sys.path.insert(0, "deploy")
from summarize_audit import saved_image_identity
image, = json.loads(Path(sys.argv[2]).read_text())
print(json.dumps(saved_image_identity(Path(sys.argv[1]), image), sort_keys=True))
PY
  local offline=("${asl_trivy_run[@]}" --network none
    --mount "type=bind,src=$input,dst=/input/image.tar,readonly"
    --mount "type=bind,src=$asl_audit_output,dst=/output"
    "$asl_trivy_image" image --cache-dir /cache --offline-scan --skip-db-update --skip-java-db-update
    --no-progress --input /input/image.tar)
  "${offline[@]}" --format cyclonedx --output "/output/$label.cdx.json"
  "${offline[@]}" --scanners vuln,license --format json --output "/output/$label.scan.json"
  rm -- "$input"
}
scan_image web "$asl_audit_web"
scan_image proxy "$asl_audit_proxy"

python3 deploy/summarize_audit.py "$asl_audit_output" deploy/requirements.txt \
  --commit "$(git rev-parse HEAD)" --scanner "$asl_trivy_image" \
  --web-id "$asl_web_id" --proxy-id "$asl_proxy_id"
