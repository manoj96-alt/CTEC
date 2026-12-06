#!/usr/bin/env bash
# stop-all.sh -- stop Noetva Dev, then Demo (frontend, backend, PostgreSQL), independently.
#   --check          read-only status
#   --guard          re-stop PostgreSQL after an Azure automatic restart; reports when unsure
#   --init-identity  one-time: record the Noetva NonProd subscription and tenant (SHA-256 only)
# NonProd Operating Model (CDD-097 Amendment E97-5). Never deletes anything.
set -euo pipefail
set +x
NPOM_SCRIPT="stop-all.sh"
# shellcheck source=infra/azure/nonprod/nonprod_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/nonprod_lib.sh"
npom_stop_main "$@"
