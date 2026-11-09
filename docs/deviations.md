# Deviations and limits

The approved historical [design](designs/agent-harness-design.md) is preserved verbatim. The [drift report](2026-11-09_DRIFT_REPORT.md) links code-level differences to their causes. These are not claims of exhaustive concurrency or malformed-input coverage.

- Rust validates the supported schema keywords manually using the shared schemas rather than a Rust JSON-schema dependency. Numeric inputs used by Rust/SQLite are limited to signed 64-bit integers; Python can initially parse larger integers.
- FTS retrieval is synchronous and cannot be interrupted at its deadline; a late result is discarded. Both runtimes perform the query before checking remaining step and time budgets.
- Leases renew at action boundaries, not every ten seconds during a long operation. Cache hits use remaining time snapshotted before lookup but do not reject a hit when lookup itself exhausts the deadline; elapsed charge is capped.
- In-flight mock calls use worker threads; the caller discards late results. Cancellation and recovery tests cover important scenarios but not every fault, cancellation and lease-expiry interleaving. The Python busy test does not wait for the full configured timeout or exercise CLI `DB_BUSY` translation.
- The benchmark runs one process per case operation, includes startup, and samples RSS. RSS was unavailable in sandbox runs; macOS polling adds observer overhead. The smoke/full local results do not establish production performance.
- Rust network protection is a static router-source test, not a system-wide network guard.
- No LLM judge, human calibration, Langfuse, MCP, real HTTP, remote benchmark or production validation is implemented. These are explicitly deferred scope, not accidental omissions.
- The in-process Python cancellation test is synchronized with events; the end-to-end CLI cancel test still depends on a 900 ms mock call being in flight when the cancel arrives.
