# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

## [0.4.1] - 2026-12-27

Upgrading: run `jevmory status` in each project. If you ever ran
`jevmory distill --offline`, it withdraws the made-up facts that left behind.
If you installed the Codex integration, run
`jevmory install --agent codex --yes` again and remove the old `notify` line
it points to.

### Changed

- `--offline` is a preview. `distill` and `audit` work on a copy of the store in memory, label their output `SIMULATED` and save nothing: no facts, no receipts, no `jevmory.md`. Commands no longer suggest it as the way to stay local; that is `--backend kev`.
- `jevmory install --agent codex` installs a `Stop` hook in `~/.codex/hooks.json` (or `$CODEX_HOME`). Codex runs it only after you trust it with `/hooks`.
- `ingest --scan` takes only sessions that started in the project's folder, or in a subfolder of the same git repository, and names the ones it skips.
- An audit judges at most the first 2,000 characters of a memory line, and says so, and quotes at most 600 characters of any stored statement.

### Fixed

- The MCP server announces its `tools` capability. Clients that follow the protocol saw a server without tools.
- Codex sessions are captured. The `notify` command used before never receives a transcript path, so every session was skipped.
- The installers keep your configuration: `config.toml` is never edited (`--yes` used to replace your own `notify`, or break a multi-line one), hook files are backed up before a write, and a file jevmory does not understand is left alone.
- Installed hooks name the Python that jevmory runs on. `python3` on PATH cannot import a pipx or uv install.
- `ingest --scan` no longer files another project's sessions under this one when their folder names look alike. A store that already mixed projects cannot be sorted out, because statements do not record their folder: delete the store and scan again.
- One very long line or statement no longer stops an audit.
- Facts that `distill --offline` saved as real ones are retired, support it added to other facts is taken back, and the statements wait for real grading again. This happens the first time the store is opened for writing; nothing is deleted.
- The README labels its sample report as the scripted demo, claims no live result, and documents an install that works from GitHub (#3).

### Security

- Redaction covers the credentials that configuration files hold: more vendor keys, `Authorization` headers, passwords in addresses and command lines, prefixed names such as `DB_PASSWORD`, and private keys cut off before their end.
- Everything sent to a model is redacted on the way out, including the memory file being audited and text stored before this version, as is everything recall, the MCP tools and `jevmory.md` show. `SECURITY.md` and `docs/PRIVACY.md` list exactly what is sent. Text already stored stays as it is on disk; if it holds a secret, delete the store and ingest again.

## [0.4.0] - 2026-12-27

### Added

- `jevmory backfill [--dry-run]` dates existing facts from their source events. It writes only `said_at`: it fills empty ones and, where an older install sharing the store added newer support, moves the date forward, never back. `jevmory status` says when there is something to backfill.

### Changed

- Restrict automatic deduplication and audit anchors to normalized whole-claim equality. Negations and changed conditions require semantic comparison.
- Rename the deterministic audit keyword from `VERIFIED` to `MATCHED`; matching stored memory no longer refreshes `verified_at`. Old timestamps display as legacy audit marks, and recalled confidence is labeled durability confidence.
- Open MCP and SessionStart recall connections read-only. Incompatible schemas require an explicit compatible CLI migration; recall never upgrades them. Normal WAL reads still see committed changes.

### Fixed

- `said` is now the date the statement was said in the transcript, not the date it was graded (#1). The store gains one nullable column, `facts.said_at`; the schema version stays 3, so older installs keep working. A fact whose date is unknown reads `recorded <date>`. `jevmory.md` adds the year for other years, and `distill` now shows the stale badge.
- Validate returned Choice options and Score levels against the caller's criteria in both the real and fake judgment clients.
- The upgrade command named by the README and by the store errors is now `jevmory status`, which does upgrade an older store. The commands named before (`jevmory init`, and `jevmory ingest` in the backfill dry run) could leave it untouched.

## [0.3.0] - 2026-09-21

Plug-and-play packaging: a self-contained Claude Code plugin, an
agent-agnostic MCP server, and session-start recall injection. Same
mission invariants — stdlib only, zero LLM generation, local by
architecture.

### Added

- **Claude Code plugin** (`.claude-plugin/`, `hooks/`, `.mcp.json`,
  `commands/`, `bin/`): the repo is both the marketplace and the
  plugin — `/plugin marketplace add romiluz13/jevmory` then
  `/plugin install jevmory@jevmory`. No pip install: hooks run the
  vendored package via `${CLAUDE_PLUGIN_ROOT}` on PYTHONPATH, the MCP
  server starts from the same copy, and `bin/jevmory` puts the CLI on
  the Bash tool PATH. Both manifests pass `claude plugin validate
  --strict`.
- **Agent-agnostic MCP server** (`jevmory mcp` / `python3 -m
  jevmory.mcp`): hand-rolled line-delimited JSON-RPC 2.0 over stdio —
  no SDK, stdlib only. Three read-only, fully local tools: `status`
  (store stats), `recall` (FTS search with vintage receipts), `fact`
  (one fact in full, with contradiction partners). Project resolution:
  tool argument > `$JEVMORY_PROJECT` > server cwd. The server never
  grades and never egresses; tool errors return `isError` results, the
  protocol survives crashing tools (`-32603`).
- **SessionStart recall** (`python3 -m jevmory.recall`, wired as a
  plugin hook and `jevmory recall`): prints the project's top active
  facts as plain context at every session start — fresh, resumed, and
  post-compaction. Confidence-ordered, capped at 12 lines, verbatim
  quotes with vintage receipts; silent on a store with nothing to say;
  same never-die contract as the ingest hook (always exits 0).
- `python3 -m jevmory` module entry; `recall` and `mcp` CLI
  subcommands; plugin gates in `tests/test_packaging.py` (manifest
  versions agree with the package, hooks reference real modules,
  `bin/jevmory` is executable).

## [0.2.0] - 2026-09-21

Two-stage audit with deterministic verification, vintage receipts, a
local grading backend, and a planted-truth fidelity benchmark.

### Added

- **Two-stage audit**: stage 1 is a deterministic anchor check — a
  memory line that matches an active stored fact verbatim
  (normalized equality or containment above a trivial-substring
  floor, oldest-fact-wins determinism) is `VERIFIED` with zero API
  spend and no judgment receipts; only the unanchored remainder goes
  to the model pipeline. Stage 2 runs the existing Phase C Jev
  grading unchanged.
- **Vintage receipts (schema v3)**: anchored facts get a
  `verified_at` stamp written back, and `jevmory.md` receipts now
  read "said {date} · verified {date}" or "· unverified" — the
  memory shows when each quote was captured and last confirmed,
  never silently.
- **kev backend**: `--backend kev` (or `$JEVMORY_BACKEND`) points
  grading at a local wire-compatible Jev server
  ([jaredpalmer/kev](https://github.com/jaredpalmer/kev),
  `$JEVMORY_KEV_ENDPOINT`, default `127.0.0.1:8009`) — no key, no
  external egress, opt-in marker still required. Receipts are
  experimental: a general model grading durability runs hotter than
  the tuned Jev.
- **Fidelity benchmark** (`scripts/bench_fidelity.py`): a
  planted-truth fixture measuring stage-1 anchor precision/recall
  offline (the guaranteed floor), a full-pipeline harness self-check
  against an ideal scripted model (must be perfectly diagonal), and
  `--live` for the real model's end-to-end confusion matrix.

### Changed

- **`dream` → `distill`** throughout: module, CLI command, docs —
  the name now says what it does.
- **`AUDIT_DISPOSITION_GATE` 0.6 → 0.8**: the review band tightens
  to match the citation_check cookbook's AUTO_ACCEPT stance — only
  decisive answers become verdict keywords.
- 553 offline tests, up from 508.

### Schema

- `facts.verified_at TEXT` (v3); v2 stores migrate forward
  idempotently via `ALTER TABLE`, existing rows keep `NULL`.

## [0.1.0] - 2026-09-19

First public release. Local, zero-dependency memory for coding agents,
where every fact is a verbatim quote graded by calibrated confidence.

### Added

- **Ingestion**: parsers for Claude Code and Codex CLI session
  transcripts; transcript discovery/scan; sentence-boundary candidate
  extraction; deterministic redaction at rest — secrets are scrubbed
  before anything is written to the store.
- **Judgment**: typed client for the TypeSafe Jev API — strict answer
  parsing, retries with backoff, batched requests, token/usage
  accounting — plus an offline `FakeJev` for tests and demos.
- **Memory**: per-project SQLite store (WAL), fact lifecycle
  (keep/supersede/retire/ask), hash + Jaccard dedupe, FTS retrieval
  with re-rank, and receipts for every judgment and run (any number in
  a report is reproducible from the store).
- **Dream engine**: Phase A candidate grading and Phase B
  contradiction pairing composed into runs, ask expiry with human
  `resolve`, and the `jevmory.md` writer with a versioned sentinel guard.
- **Audit**: any memory file graded line-by-line against stored
  evidence — screenshot-shaped terminal report plus `--md`/`--json`
  renderers, verdicts `KEEP / STALE / WRONG / UNSUPPORTED` with
  confidence, support, contradiction, and run receipts.
- **Hooks and CLI**: SessionEnd (Claude Code) and notify (Codex CLI)
  hooks that always exit 0 and never break a session; commands `init`,
  `ingest`, `dream`, `audit`, `resolve`, `status`, `install`.
- **Privacy**: grading is opt-in per project (`init --enable-grading`)
  and sends only redacted quotes with verbatim context; transcripts,
  metadata, and secrets never leave the machine.
- **Tooling**: offline planted-error demo (`demo/run_demo.py`),
  budget-capped live smoke (`scripts/live_smoke.py`), 508 offline
  tests.

### Engineering

- Zero runtime dependencies; Python 3.10+ standard library only —
  enforced by a packaging test that AST-scans the package.
- No LLM generation anywhere: Jev judges; code selects and composes.

[0.4.1]: https://github.com/romiluz13/jevmory/releases/tag/v0.4.1
[0.4.0]: https://github.com/romiluz13/jevmory/releases/tag/v0.4.0
[0.3.0]: https://github.com/romiluz13/jevmory/releases/tag/v0.3.0
[0.2.0]: https://github.com/romiluz13/jevmory/releases/tag/v0.2.0
[0.1.0]: https://github.com/romiluz13/jevmory/releases/tag/v0.1.0
