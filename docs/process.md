# Process

The design followed the [Elephant-Goldfish Model](https://github.com/google/elephant-goldfish-model): a full-context author drafts the spec, fresh-context AI reviewers critique it, the author revises, and a human approves before implementation. João Pedro approved the revised specification as the implementation base on 2026-11-09.

The AI design reviews did not have verifiable context isolation, so treat them as self-review rather than independent review. Their findings were still used, subject to human judgment.

Implementation used an AI coding agent in a sandboxed workspace, phase by phase (schemas and fixtures, Python baseline, Rust runtime, evaluation and benchmark, docs), with offline dependencies and synthetic fixtures only. Each phase was verified by running the test suites before it was committed. Design approval is not production validation or approval of future integrations.
