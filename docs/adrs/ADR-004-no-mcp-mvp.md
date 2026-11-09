# ADR-004: No MCP adapter in MVP

**Status:** Author-selected reversible MVP default; final design approval pending.

Omit MCP code and dependencies from the initial offline delivery. Consider a bounded allowlisted adapter only in a later phase after the core is green, with its own security and protocol design. MCP adds useful interoperability but broadens dependencies, input validation and attack surface beyond the portfolio's first demonstration. LLM judging and Langfuse are separate future options, not authorized by this decision. See [scope](../designs/agent-harness-design.md#overview-and-scope).

## Implementation note

The revised design was approved as the implementation base on 2026-11-09. See [deviations](../deviations.md) for implementation differences and limits.
