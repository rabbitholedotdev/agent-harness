# Architecture

```mermaid
flowchart LR
    F[Workloads, labels, memory and mock fixtures] --> R[Python or Rust CLI]
    R --> P[Policy and budgets]
    P --> M[In-process mock router or FTS retrieval]
    R <--> S[(SQLite: runs, leases, steps, events, checkpoints, FTS and cache)]
    R --> T[Trajectory and normalized projection]
    T --> E[Parity and deterministic evaluation]
    E --> B[Offline benchmark report]
```

Each runtime validates the same input, creates a run and loads its synthetic memory. The tool router uses fixture method/path/body and does not make HTTP requests. The runtime checks allowlisting, paths and budgets and emits policy decisions. SQLite events are authoritative; exported JSONL contains events and a separate normalized projection. The judge compares ordered policy codes and expected labels. Evaluation compares projections first and suppresses quality comparisons on divergence.

A run starts `running`, becomes `completed`, `failed`, or `cancelling` then `cancelled`. An interrupted dispatched step becomes `unknown` and the run `needs_resolution` on resume; the owner records an observation to continue, or aborts to cancel. A pending cancellation ends the run after resolution. Terminal runs cannot resume. Owner-only commands require a valid lease; a live lease blocks resume, and an expired lease can be replaced atomically with a theft event. Lease expiry uses the host clock and renewal occurs at action boundaries, not on a periodic timer.

Transitions use `BEGIN IMMEDIATE`: ownership checks, step and run changes, events, budget accounting and checkpoints commit together. Dispatch intent and the step/byte reservation commit before the handler; observation reconciles reserved bytes and charges elapsed time. Recovery conservatively charges the in-flight timeout and does not retry an unknown effect. Busy writes use a bounded SQLite timeout. Cancellation and observation transactions serialize; the next boundary observes cancellation.

The injected fault points are before dispatch commit, after dispatch commit, after handler starts, after handler returns, inside observation transaction, and after observation commit. These exercise rollback, uncertain effects and already-committed observations. See [deviations](deviations.md) for coverage and deadline limitations.

Cache keys hash canonical sorted UTF-8 JSON containing schema and runtime IDs, case and fixture hashes, engine, configuration, optional prompt hash and action hash. Only successful idempotent fixture observations are cached; malformed or mismatched entries miss. A hit still emits a step and observation. Explicit FTS5 retrieval is scoped by run and session and ordered by rank and document ID. A checkpoint, not memory or cache, is the resume authority.

Parity includes case, action and observation hashes, outcome, step and byte charges and policy results; it excludes run and lease identities, wall time, elapsed charges and cache hit/miss events. Timing-induced outcome differences still differ. See [ADR-006](adrs/ADR-006-parity-excludes-wallclock.md).
