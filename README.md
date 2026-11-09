# Agent harness

A local, offline agent-harness runtime in Rust and a Python baseline share contracts and synthetic fixtures. It demonstrates an allowlisted mock tool loop, budgets, SQLite state with leases, cancellation, resume and resolution of `UNKNOWN_EXTERNAL_EFFECT`, a canonical-key cache, FTS5 session memory, auditable trajectories, deterministic policy judging, parity evaluation and benchmarking.

## Quickstart

Install Python and Rust tooling. Dependency installation may need network access; after the locked dependencies are cached, use the offline flags shown below. Run from the repository root.

```sh
uv sync --frozen
cargo build --locked
scripts/demo.sh
```

For a fully offline environment use `uv sync --offline --frozen` and `cargo build --offline --locked`. The demo builds, runs both implementations, compares parity and exercises a crash and resolution. It removes its temporary databases on exit.

```sh
export PYTHONPATH=python
export UV_CACHE_DIR="$PWD/.uv-cache"
uv run --offline --frozen python -m agent_harness.cli run --cases fixtures/workloads.jsonl --fixtures fixtures/http.json --db /tmp/harness.db --output /tmp/trajectory.jsonl
# Use a run ID and its current lease from local CLI output, while the run is active:
uv run --offline --frozen python -m agent_harness.cli cancel --db /tmp/harness.db --run-id "$RUN_ID" --lease-id "$LEASE_ID"
# After the owner lease expires, resume prints a new lease, including on UNKNOWN_EXTERNAL_EFFECT:
uv run --offline --frozen python -m agent_harness.cli resume --db /tmp/harness.db --run-id "$RUN_ID"
# Resolve an unknown step with a locally prepared JSON observation, or choose abort:
uv run --offline --frozen python -m agent_harness.cli resolve --db /tmp/harness.db --run-id "$RUN_ID" --lease-id "$NEW_LEASE_ID" --step "$STEP" --decision record-observation --observation /tmp/observation.json
```

The observation has `status` and `response_body`. `resolve --decision abort` needs no observation. Cancellation and resolution require the current unexpired lease. Completed runs cannot be resumed. The Rust CLI `target/debug/agent-harness` accepts the same commands and options. Lease IDs are authority tokens; do not publish them. Delete your own database, its SQLite WAL and shared-memory files, and trajectory outputs when finished.

```sh
cargo build --release --offline --locked
uv run --offline --frozen python scripts/eval.py --cases fixtures/workloads.jsonl --fixtures fixtures/http.json --python-command 'env PYTHONPATH=python .venv/bin/python -m agent_harness.cli' --rust-command target/release/agent-harness
uv run --offline --frozen python scripts/benchmark.py --out benchmark/out/benchmark
scripts/verify.sh
```

## Benchmark

The two committed reports contain the following aggregate nearest-rank latencies and throughput. The data is local and offline on one machine. Each operation starts a process, so startup dominates; RSS polling adds observer overhead, and results vary substantially between runs. Sampled RSS is a lower bound and is unavailable in the sandboxed run. See [protocol and artifacts](docs/benchmark.md).

| Run | Suite | Runtime | p50 ms | p95 ms | attempts/s |
|---|---|---|---:|---:|---:|
| RSS poll | offline_cold | python | 227.5 | 628.4 | 2.9 |
| RSS poll | offline_cold | rust | 29.9 | 131.8 | 10.9 |
| RSS poll | offline_warm | python | 206.2 | 595.4 | 3.2 |
| RSS poll | offline_warm | rust | 20.2 | 111.5 | 19.2 |
| sandbox, no RSS | offline_cold | python | 115.6 | 136.1 | 8.1 |
| sandbox, no RSS | offline_cold | rust | 11.9 | 23.8 | 48.9 |
| sandbox, no RSS | offline_warm | python | 61.4 | 82.2 | 14.8 |
| sandbox, no RSS | offline_warm | rust | 6.1 | 18.6 | 96.2 |

## Honest claims

This is a portfolio project, not a production system. The measurements above do not show that Rust is a better harness language than Python: they mostly measure process startup on short, offline workloads. There is no production validation. LLM-as-a-judge, Langfuse, MCP adapter, real HTTP and remote benchmarks are future work. Human judge calibration is pending and has not been performed.

See [architecture](docs/architecture.md), [deviations](docs/deviations.md), [process](docs/process.md), [design](docs/designs/agent-harness-design.md) and [drift report](docs/2026-11-09_DRIFT_REPORT.md).
