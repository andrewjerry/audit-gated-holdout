# audit-gated-holdout

Capability-token holdout isolation, fsync audit logs, non-bypassable promotion gates, and kill switch for autonomous agents.

**Target format:** Python / PyPI library

## Planned Capabilities

- Unforgeable capability tokens backed by a private module sentinel
- `os.fsync`-flushed append-only JSONL access logging written before returning protected data
- Non-bypassable promotion gates recorded in an append-only SQLite ledger
- File-backed cross-process kill switch for autonomous loops

## Status

Repository scaffolded. Code extraction, test suites, and initial `v0.1.0` release are in progress.

## License

Licensed under the [Apache License 2.0](LICENSE). Copyright 2026 Andrew Jerry.
