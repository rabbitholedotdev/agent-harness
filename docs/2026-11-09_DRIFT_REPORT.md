## agent-harness-design.md

- [Rust input validation](../rust/src/input.rs) implements the schema subset manually instead of the planned Rust JSON-schema dependency; Rust and SQLite require signed 64-bit numeric values.
- [Python runtime](../python/agent_harness/runtime.py) and [Rust runtime](../rust/src/runtime.rs) execute FTS retrieval before checking remaining step and time budgets, and cannot interrupt a blocked FTS query at the deadline. Late results are discarded.
- [Python store](../python/agent_harness/store.py) and [Rust store](../rust/src/store.rs) renew leases at action boundaries, not on the specified periodic ten-second interval. A sufficiently long action can outlive its lease.
- Both runtimes snapshot remaining time before cache lookup but do not reject a cached result when lookup itself consumes the remaining deadline; the recorded elapsed charge is capped.
- [Benchmark runner](../scripts/benchmark.py) uses one CLI process per operation and includes startup, an implementation detail not explicit in the design. The macOS RSS collector uses `ps`; sandbox sampling may be unavailable.
- Internal phase records report incomplete interleaving and malformed-input coverage, unavailable `cargo fmt`, and a static Rust network-source check. Phase 4 did not execute the workflow or gitleaks locally. These are verification limitations against the design's required checks.
- The Python cancellation test originally depended on a fixed-duration call and failed once under load (`INVALID_STATE`: the call finished before the cancel arrived). It now uses event-based synchronization; a separate end-to-end CLI cancel test uses the largest allowed call delay. Neither proves every cancellation timing case.
