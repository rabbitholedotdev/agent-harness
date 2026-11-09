# ADR-006: Exclude measured time from behavioral parity

**Status:** Proposed reversible MVP design correction; final human approval pending.

Normalized trajectory equality excludes wall-clock timestamps, measured durations and elapsed budget charges. It retains deterministic step and byte charges, action, outcome, observation and policy results. Separately enforce real monotonic deadlines and test timeout and recovery; timing-induced outcome differences still count as behavioral divergence. Compare performance with recorded latency distributions, not exact equality.

Exact time equality is not reproducible across executions or runtimes. Excluding duration from parity does not waive deadline tests or prove performance equivalence; scheduling and machine noise remain limitations. See [shared data and CLI](../designs/agent-harness-design.md#shared-data-and-cli) and [deadline and fault points](../designs/agent-harness-design.md#deadline-reservation-and-fault-points).

## Implementation note

The revised design was approved as the implementation base on 2026-11-09. See [deviations](../deviations.md) for implementation differences and limits.
