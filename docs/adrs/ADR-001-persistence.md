# ADR-001: Single SQLite database and leased ownership

**Status:** Author-selected reversible MVP default; final design approval pending.

Use one SQLite database per runtime execution, WAL, FTS5 and transactional run ownership. A compare-and-swap lease rejects live competing resumes; stealing an expired lease and its `lease_stolen` event commit together. Check lease authority on every transition. SQLite serializes writers; MVP assumes one demo writer process on one host. See [state and recovery](../designs/agent-harness-design.md#state-ownership-and-recovery) for lease timing and failure behavior.

Per-run databases isolate writers but complicate cross-run search and indexing. SQLite contention, wall-clock lease expiry and lack of distributed guarantees remain risks; a later migration can replace this choice.

## Implementation note

The revised design was approved as the implementation base on 2026-11-09. See [deviations](../deviations.md) for implementation differences and limits.
