#!/usr/bin/env bash
#
# E2E-Test für install.sh: läuft in debian:bookworm mit Host-Netz und
# eingebundenem Docker-Socket. Der Stack bekommt ein eigenes Compose-Projekt
# und einen eigenen Port, damit eine echte Installation nicht gestört wird.
#
#   bash tests/e2e/run.sh            (Linux, macOS, Git Bash unter Windows)
#
set -euo pipefail

# Git Bash unter Windows: Unix-Pfade wie /var/run/docker.sock nicht umschreiben.
export MSYS_NO_PATHCONV=1

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)
# Unter Git Bash braucht docker den Windows-Pfad (C:/…).
if WIN_ROOT=$(cd "$ROOT" && pwd -W 2>/dev/null); then
  ROOT=$WIN_ROOT
fi

PROJECT=${E2E_PROJECT:-wolweb-e2e}
PORT=${E2E_APP_PORT:-18090}

cleanup() {
  local ids
  ids=$(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT" 2>/dev/null || true)
  if [[ -n $ids ]]; then
    # shellcheck disable=SC2086  # IDs sollen einzeln übergeben werden
    docker rm -f $ids >/dev/null 2>&1 || true
  fi
  docker network rm "${PROJECT}_default" >/dev/null 2>&1 || true
}
trap cleanup EXIT
cleanup

docker run --rm --network host \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v "$ROOT:/src:ro" \
  -e COMPOSE_PROJECT_NAME="$PROJECT" \
  -e E2E_APP_PORT="$PORT" \
  debian:bookworm bash /src/tests/e2e/inside.sh
