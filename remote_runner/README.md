# Remote High-Concurrency LLM Batch Runner (Scheme A)

Decouples **local data/Docker work** from **remote intranet high-concurrency LLM API execution** via the `eviweave` GitHub branch.

## Remote Intranet Server Quickstart

Requires only Python 3.10+ and `httpx` (`pip install httpx`). No Docker images, no tree-sitter, no benchmark snapshots needed.

```bash
git clone -b eviweave https://github.com/feixiangdejiahao/TraMask.git
cd TraMask

export EVIWEAVE_REMOTE_BASE_URL="http://<intranet-api>/v1"
export EVIWEAVE_REMOTE_API_KEY="<your-api-key>"
export EVIWEAVE_REMOTE_MODEL="deepseek-v4.1-flash"

# Pull -> run high-concurrency batch -> push responses.jsonl.gz back to eviweave
bash remote_runner/run.sh <run_id> 64
```

If any requests transiently fail, re-run only failed/missing `job_id`s explicitly:

```bash
bash remote_runner/run.sh <run_id> 64 --resume
```

## Local Machine Workflow (Docker + Snapshots)

1. **External Unseen-Repo Planning (`ext30` / `ext110`)**:
   - Pack: `PYTHONPATH=.:src NODE_PATH=/home/jhx/deepseek-harness/node_modules .venv/bin/python remote_runner/pack_ablation.py pack-ext <run_dir> --cohort ext110`
   - Push `<run_dir>` on branch `eviweave` -> run remotely -> pull `responses.jsonl.gz`
   - Unpack + report: `PYTHONPATH=.:src .venv/bin/python remote_runner/pack_ablation.py unpack-ext <run_dir> results/behavioral_masking/<out_id>`

2. **Dev End-to-End Docker + D/R Replay (`dev8` / `dev16` / `dev35`)**:
   - Pack plan: `pack-dev-plan <plan_run_dir> --cohort dev35` -> push -> remote run -> pull
   - Pack writer Turn-1: `pack-dev-write <plan_run_dir> <write_run_dir>` -> push -> remote run -> pull
   - Local Docker D0 + D/R replay: `replay-dev <plan_run_dir> <write_run_dir> results/behavioral_masking/<out_id>`
