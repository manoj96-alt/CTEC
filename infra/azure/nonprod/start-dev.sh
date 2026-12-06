#!/usr/bin/env bash
# start-dev.sh -- start the Noetva Dev environment: PostgreSQL, backend, frontend, then the
# health, frontend and authentication checks. NonProd Operating Model (CDD-097 Amendment E97-5).
# Never runs migrations, restores, deployments or SQL. On failure it stops only what it started.
set -euo pipefail
set +x
NPOM_SCRIPT="start-dev.sh"
# shellcheck source=infra/azure/nonprod/nonprod_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/nonprod_lib.sh"
npom_start_main dev "$@"
