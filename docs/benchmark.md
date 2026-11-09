# Benchmark

Run from the repository root after installing locked dependencies:

```sh
export UV_CACHE_DIR="$PWD/.uv-cache"
cargo build --release --offline --locked
uv run --offline --frozen python scripts/benchmark.py --out benchmark/out/benchmark
```

The fixed-count offline replay uses the same fixtures and per-case limits for each runtime. Each operation launches a CLI process and uses a single case. Cases cycle in file order; concurrency is configurable. Each suite and runtime has a discarded warmup followed by measured trials. Cold trials start with empty cache; warm trials prime cases, reset run state and retain cache. Runtime order alternates after seeded initial ordering. Separate barrier-based cancellation and recovery injections are excluded from timings. Evaluation compares normalized projections and suppresses quality comparison if parity diverges.

`report.json` has a versioned top-level `reports` array. Each entry records suite, runtime, environment and commands, configuration, fixture and lock hashes, warmup status, per-trial operations, wall time, nearest-rank percentiles, throughput, RSS peak/sample count, failures, aggregate metrics, injections, parity and quality. `operations.jsonl` duplicates operation-level records. Attempted operations, including terminal denials and errors, count in throughput. Linux uses `/proc` and macOS polls `ps`; sampled RSS is a lower bound and may be null. Temporary trial databases are removed; reports remain in the chosen output directory.

## Committed runs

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

Sources: [RSS polling report](../benchmark/results/local-2026-11-09-with-rss-poll/report.json) and [sandbox report](../benchmark/results/local-2026-11-09-sandboxed-no-rss/report.json). Both are local, offline, single-machine measurements. Process startup dominates these short workloads. The RSS poll collector adds overhead; the sandbox could not collect RSS. The runs vary substantially and the machine was running other workloads. These do not isolate language causation or predict LLM workloads. The earlier sandbox run in the implementation notes has no retained raw artifact and is excluded here.
