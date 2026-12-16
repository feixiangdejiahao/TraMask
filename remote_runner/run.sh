#!/usr/bin/env bash
# One-command remote intranet batch runner + GitHub eviweave branch sync.
#
# Required env vars on the remote server:
#   export EVIWEAVE_REMOTE_BASE_URL="http://<intranet-endpoint>/v1"
#   export EVIWEAVE_REMOTE_API_KEY="<key>"
#   export EVIWEAVE_REMOTE_MODEL="deepseek-v4.1-flash"   # optional override
#
# Usage:
#   bash remote_runner/run.sh <run_id> [concurrency] [--resume]
set -euo pipefail

if [[ $# -lt 1 ]]; then
    echo "Usage: bash remote_runner/run.sh <run_id> [concurrency] [--resume]" >&2
    exit 1
fi

RUN_ID="$1"
CONCURRENCY="${2:-64}"
EXTRA_ARGS=("${@:3}")
RUN_DIR="remote_runs/${RUN_ID}"

git pull --rebase origin eviweave

set +e
python3 remote_runner/run_batch.py "$RUN_DIR" --concurrency "$CONCURRENCY" "${EXTRA_ARGS[@]}"
RC=$?
set -e

git add "${RUN_DIR}/responses.jsonl.gz" "${RUN_DIR}/run_summary.json"
git commit -m "remote results: ${RUN_ID} (rc=${RC})"
git push origin eviweave

exit "$RC"
