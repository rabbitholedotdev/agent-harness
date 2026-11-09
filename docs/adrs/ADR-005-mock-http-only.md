# ADR-005: In-process mock HTTP only

**Status:** Author-selected reversible MVP default; final design approval pending.

The only MVP tool dispatches `mock_http.request` to an in-process fixture router; it does not use DNS, external sockets or shell commands. Validate logical paths and prevent traversal and symlink escape for fixture files. Mock responses are synthetic and bounded by time, steps and bytes. Real HTTP could demonstrate external integration but needs a distinct design for network isolation, host allowlists, redirects and SSRF; it is excluded. See [tool and policy](../designs/agent-harness-design.md#tool-and-policy).

## Implementation note

The revised design was approved as the implementation base on 2026-11-09. See [deviations](../deviations.md) for implementation differences and limits.
