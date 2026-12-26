[Русский](../README.md) | **English**

# Antigravity Operator Documentation

- [Modes & Audio Compression](modes-and-audio.md) — `link`, `remux`, `compress`, `full`, Opus/AAC options, bitrates, channels, and `apply` overrides.
- [Persistent Sandbox, GPU Queue & Undo](watch-and-undo.md) — `.env` configuration, `--mount-root`, `bin/operate watch`, `sample_seconds`, `journal.json`, and `bin/operate undo`.
- [Troubleshooting](troubleshooting.md) — changing `MEDIA_ROOT`, `--recreate`, `--no-shared-auth`, GPU checks, and safety notes.

## CLI Reference

```bash
./bin/operate doctor                                      # Check environment and .env
./bin/operate plan <source> [--mode link]                 # Generate plan in ./out only
./bin/operate run <source> [--mode compress] [-y]         # Plan + confirmation + apply
./bin/operate apply ./out/plan.json [--dry-run]           # Execute an existing plan on the host
./bin/operate watch --workspace ./workspace               # GPU job queue (jobs/pending -> done)
./bin/operate undo ./out/journal.json [--dry-run]         # Revert changes from journal.json
```
