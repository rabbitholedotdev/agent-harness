# ADR-003: Fixed-count repeated benchmark

**Status:** Author-selected reversible MVP default; final design approval pending.

Run equal fixed operation counts, one discarded warmup and five measured trials by default, with separately labeled cold and warm cache suites. Capture raw samples, percentile latency, sampled peak RSS, throughput, cancellation/recovery rates, failures and environment. Gate quality comparison on normalized trajectory parity; retain runtime measurements with a divergence notice. See [benchmark protocol](../designs/agent-harness-design.md#benchmark-protocol).

Timed trials are useful for sustained throughput but do not guarantee equal completed work. Fixed-count trials do not isolate language causality; scheduling, dependencies, algorithms and RSS sampling confound comparisons. Remote trials are future work and separate from offline CI.

## Implementation note

The revised design was approved as the implementation base on 2026-11-09. See [deviations](../deviations.md) for implementation differences and limits.
