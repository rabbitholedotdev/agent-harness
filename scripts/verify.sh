#!/bin/sh
set -eu
export UV_CACHE_DIR="$PWD/.uv-cache"
cargo build --release --offline --locked
uv run --offline --frozen pytest -q
cargo test --offline --locked
uv run --offline --frozen python scripts/eval.py --help
uv run --offline --frozen python scripts/eval.py --cases fixtures/workloads.jsonl --fixtures fixtures/http.json --python-command 'env PYTHONPATH=python .venv/bin/python -m agent_harness.cli' --rust-command 'target/release/agent-harness'
uv run --offline --frozen python scripts/benchmark.py --out benchmark/out/verification
