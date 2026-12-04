#!/usr/bin/env bash
set -euo pipefail
umask 077
asl_smoke_root=$(mktemp -d)
export COMPOSE_PROJECT_NAME="asl-smoke-$(basename "$asl_smoke_root" | tr -cd 'a-z0-9' | cut -c1-18)"
export ASL_DATA_DIR="$asl_smoke_root/data"
export ASL_TLS_CERT_FILE="$asl_smoke_root/cert.pem"
export ASL_TLS_KEY_FILE="$asl_smoke_root/key.pem"
export ASL_UID
ASL_UID=$(id -u)
export ASL_GID
ASL_GID=$(id -g)
export ASL_TLS_UID="$ASL_UID" ASL_TLS_GID="$ASL_GID"
export ASL_SITE_HOST=localhost ASL_HTTPS_PORT=0 ASL_BIND_ADDR=127.0.0.1
export ASL_IMAGE="$COMPOSE_PROJECT_NAME:local"
export ASL_PROXY_IMAGE="$COMPOSE_PROJECT_NAME-proxy:local"
export ASL_CONFIG_DIR="$PWD/examples"
cleanup() {
  local status=$?
  if [ "$status" -ne 0 ]; then docker compose logs --no-color >&2 || true; fi
  docker compose down --remove-orphans >/dev/null 2>&1 || true
}
trap cleanup EXIT

check_https() {
  local bound
  bound=$(docker compose port proxy 8443)
  local url="https://localhost:${bound##*:}"
  curl --noproxy '*' --silent --show-error --fail --max-time 3 --retry 8 --retry-delay 1 --retry-connrefused \
    --cacert "$ASL_TLS_CERT_FILE" "$url/healthz" >/dev/null
  python3 deploy/check_https.py "$url" "$ASL_TLS_CERT_FILE" "$@"
}

mkdir -m 700 "$ASL_DATA_DIR" "$asl_smoke_root/backups"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=localhost' \
  -addext 'subjectAltName=DNS:localhost' -keyout "$ASL_TLS_KEY_FILE" -out "$ASL_TLS_CERT_FILE" 2>/dev/null
docker compose config --quiet
docker compose up -d --build --wait --wait-timeout 120
asl_web_id=$(docker compose ps -q web)
test "$(docker inspect -f '{{len .HostConfig.PortBindings}}' "$asl_web_id")" = '0'
test "$(docker inspect -f '{{.HostConfig.ReadonlyRootfs}}' "$asl_web_id")" = 'true'
test "$(docker network inspect -f '{{.Internal}}' "${COMPOSE_PROJECT_NAME}_storage")" = 'true'
test "$(docker compose exec -T proxy id -u)" != '0'

docker compose exec -T web python - <<'PY'
from asl.web_auth import AuthStore
import os

assert os.getuid() != 0
store = AuthStore("/var/lib/asl/accounts.sqlite")
for user in ("ci-analyst", "ci-reviewer", "ci-approver"):
    store.set_account(user, "ASL synthetic deployment test only", may_create=user == "ci-analyst")
PY
check_https

asl_run_id=$(docker compose exec -T web python - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
import yaml
from asl.imports import import_bundle
from asl.projects import ProjectStore

with TemporaryDirectory() as temporary:
    directory = Path(temporary)
    registry = directory / "registry.yaml"
    data = yaml.safe_load(Path("/etc/asl/capabilities.demo.yaml").read_text())
    data["capabilities"][0].update(method_status="METHOD_CONFIRMED", method_record_reference="CI-SYNTHETIC",
        method_authorizer="ci", scope_status="DECLARED_IN_SCOPE", scope_reference="CI-SYNTHETIC", scope_reviewer="ci")
    registry.write_text(yaml.safe_dump(data))
    contract = {"project": "CI-EVIDENCE", "sample": "合成样品", "sample_version": "1", "authorization": "CI-SYNTHETIC"}
    capability = "ASL-DEMO-RAG-001"
    store = ProjectStore("/var/lib/asl/projects.sqlite")
    store.create(registry, **contract, client="合成委托方", requested=[capability], analyst="ci-analyst",
                 reviewer="ci-reviewer", approver="ci-approver")
    store.review_contract("CI-EVIDENCE", "ci-reviewer", "合成合同")
    store.freeze_plan("CI-EVIDENCE", "ci-analyst", [{"id": "Q1", "capability_id": capability, "procedure": "合成用例"}])
    raw = directory / "scanner.json"
    raw.write_bytes(b'{"results":{"results":[{"success":false}]}}')
    run = import_bundle(raw, directory / "runs", engine="promptfoo", tool_version="synthetic",
                        operator="synthetic", **contract)
    store.attach_run("CI-EVIDENCE", "ci-analyst", [("Q1", "PF-0001")], source=run)
    print(run.name)
PY
)

docker compose stop proxy web
asl_backup_sha=$(docker compose run --rm --no-deps -T -v "$asl_smoke_root/backups:/backups" web \
  python -m asl.deployment backup /var/lib/asl /backups/deployment.zip)
docker compose run --rm --no-deps -T -v "$asl_smoke_root/backups:/backups" web \
  python -m asl.deployment receipt --sha256 "$asl_backup_sha" --out /backups/deployment.receipt
openssl genpkey -algorithm ED25519 -out "$asl_smoke_root/archive-signing-private.pem"
openssl pkey -in "$asl_smoke_root/archive-signing-private.pem" -pubout -out "$asl_smoke_root/backups/archive-trust.pem"
openssl pkeyutl -sign -rawin -inkey "$asl_smoke_root/archive-signing-private.pem" \
  -in "$asl_smoke_root/backups/deployment.receipt" -out "$asl_smoke_root/backups/deployment.sig"
python3 - "$asl_smoke_root/backups" <<'PY_SIG'
from pathlib import Path
import sys
directory = Path(sys.argv[1])
signature = (directory / "deployment.sig").read_bytes()
(directory / "tampered.sig").write_bytes(signature[:-1] + bytes([signature[-1] ^ 1]))
PY_SIG
if docker compose run --rm --no-deps -T -v "$asl_smoke_root/backups:/backups" web \
  python -m asl.deployment restore /backups/deployment.zip /backups/rejected --sha256 "$asl_backup_sha" \
  --signature /backups/tampered.sig --public-key /backups/archive-trust.pem; then
  printf '%s\n' '替换签名后恢复应失败' >&2
  exit 1
fi
test ! -e "$asl_smoke_root/backups/rejected"
docker compose run --rm --no-deps -T -v "$asl_smoke_root/backups:/backups" web \
  python -m asl.deployment restore /backups/deployment.zip /backups/restored --sha256 "$asl_backup_sha" \
  --signature /backups/deployment.sig --public-key /backups/archive-trust.pem
test "$(sha256sum "$asl_smoke_root/backups/deployment.zip" | cut -d ' ' -f 1)" = "$asl_backup_sha"

export ASL_DATA_DIR="$asl_smoke_root/backups/restored"
docker compose up -d --force-recreate --no-build --wait --wait-timeout 120
check_https --existing --synthetic-run-id "$asl_run_id"

if [ -n "${ASL_SUPPLY_AUDIT_DIR:-}" ]; then
  asl_restored_web=$(docker compose ps -q web)
  asl_restored_proxy=$(docker compose ps -q proxy)
  bash deploy/audit-images.sh "$ASL_SUPPLY_AUDIT_DIR" \
    "$(docker inspect --format '{{.Image}}' "$asl_restored_web")" \
    "$(docker inspect --format '{{.Image}}' "$asl_restored_proxy")"
fi
