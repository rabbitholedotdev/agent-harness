# ADR-002: Interrupted tool effects require resolution

**Status:** Author-selected reversible MVP default; final design approval pending.

A committed dispatch without a durable observation becomes `UNKNOWN_EXTERNAL_EFFECT`, with step `unknown` and run `needs_resolution`. The operator records an observation or aborts; MVP does not automatically retry. Allowlist metadata can identify pure idempotent fixtures, but a later retry mechanism must record explicit intent and define its policy. Transactions reserve budgets and record transitions as specified in [state and recovery](../designs/agent-harness-design.md#state-ownership-and-recovery).

Automatic retries improve availability but can duplicate effects. This choice favors auditability and does not claim exactly-once execution; operator resolution may delay progress.

## Implementation note

The revised design was approved as the implementation base on 2026-11-09. See [deviations](../deviations.md) for implementation differences and limits.
