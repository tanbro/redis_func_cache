# Architecture Decision Records (ADR)

Architecture decisions for `redis_func_cache`, recorded as numbered,
immutable documents. When a decision is revised, a new ADR is written that
supersedes the old one — existing ADRs are never edited in place.

| #   | Decision                                                    | Status                                | Date       |
| --- | ----------------------------------------------------------- | ------------------------------------- | ---------- |
| 1   | [Eviction Policy Roadmap Beyond LRU/LRU-T/LFU][adr-0001]    | Accepted                              | 2026-09-29 |
| 2   | [Hyperbolic (LFU-with-aging) Eviction Policy][adr-0002]     | Accepted                              | 2026-09-29 |
| 3   | [GDSF Eviction Policy][adr-0003]                            | Accepted                              | 2026-09-29 |
| 4   | [Random Admission Policy][adr-0004]                         | Accepted                              | 2026-09-29 |
| 5   | [Handler System][adr-0005]                                  | Partially superseded by [8][adr-0008] | 2026-09-22 |
| 6   | [Purging Cache Structures Without Blocking Redis][adr-0006] | Accepted                              | 2026-09-20 |
| 7   | [Vacuuming Expired Per-Field Cache Entries][adr-0007]       | Accepted                              | 2026-09-20 |
| 8   | [Split the Handler Protocols by Execution Path][adr-0008]   | Accepted                              | 2026-12-22 |
| 9   | [Immutable Mode and a Single Write Path][adr-0009]          | Accepted                              | 2026-12-23 |

[adr-0001]: 0001-eviction-policy-roadmap.md
[adr-0002]: 0002-hyperbolic-eviction-policy.md
[adr-0003]: 0003-gdsf-eviction-policy.md
[adr-0004]: 0004-random-admission-policy.md
[adr-0005]: 0005-handler-system.md
[adr-0006]: 0006-purge-scan-unlink.md
[adr-0007]: 0007-field-ttl-vacuum.md
[adr-0008]: 0008-split-handler-protocols-by-path.md
[adr-0009]: 0009-immutable-mode-and-single-write-path.md
