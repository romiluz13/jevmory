# jevmory — your coding agent's memory, with receipts

[![CI](https://github.com/romiluz13/jevmory/actions/workflows/ci.yml/badge.svg)](https://github.com/romiluz13/jevmory/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue)](pyproject.toml)
[![Status](https://img.shields.io/badge/status-active-brightgreen)](#status)
[![License: MIT](https://img.shields.io/badge/License-MIT-informational)](LICENSE)

[![jevmory MCP server](https://glama.ai/mcp/servers/romiluz13/jevmory/badges/score.svg)](https://glama.ai/mcp/servers/romiluz13/jevmory)

Local, zero-dependency memory layer for coding agents. Every remembered
fact is a **verbatim quote** graded by [TypeSafe Jev](https://typesafe.ai)'s
calibrated confidence — and every number has a receipt.

```sh
python3 demo/run_demo.py
```

```
your memory has 1 stale line, 1 wrong line, 1 unsupported line; 2 keep

LINE  VERDICT      CONF  SUPP  CONTRA  CLAIM
   5  STALE        0.82  0.34    0.71  The build runs on Bun; bun run build is the…
   6  WRONG        0.93  0.07    0.93  The test suite runs with pytest.
   7  UNSUPPORTED  0.85  0.06    0.05  Failed API requests retry up to five times…

receipts: run 1 · 1 api calls · 838 tokens · evidence: 0 facts, 6 statements
```

This is the scripted demo: its grades and token count are fixed in
`demo/run_demo.py`, not measured. `jevmory audit MEMORY.md` prints the same
kind of report about your own memory file. No accuracy result for a live
model is published yet.

## The problem

Your coding agent forgets everything at session end. The usual fix — a
hand-maintained `MEMORY.md` — rots silently: stale lines, lines nobody
ever said, lines the project outgrew, and no way to tell which is which.
jevmory closes both ends: it remembers what was actually said (hooks
ingest every session locally), and it audits the memory file against
that evidence, verdict by verdict.

## What it does — four pillars

- 🎯 **Verbatim facts, zero generation** — no LLM generation anywhere.
  [Jev](https://typesafe.ai) judges; code selects and composes. Facts
  are quotes with verbatim context. A faithfully stored quote can still
  be wrong or outdated; provenance does not establish truth.
- 🔌 **Agent-agnostic** — a one-command Claude Code plugin, an MCP
  server (`status` / `recall` / `fact`) for Codex CLI, Cursor, and any
  MCP client, and a Codex `Stop` hook. Same store, same receipts.
- 🛡️ **Local by architecture** — Python 3 stdlib only, per-project
  SQLite, secrets redacted at rest before storage, and grading gated
  behind an explicit per-project opt-in. No opt-in → nothing leaves.
- 📄 **Receipts for everything** — raw judgments and usage are stored
  (`runs`/`judgments` tables), so any number in any report traces to
  the API call that produced it.

## Quickstart

Requires Python ≥3.10. jevmory itself needs no other package, but the
`jevmory` command has to be installed: by the Claude Code plugin, or by you.

**Claude Code plugin** (self-contained; the repo is both marketplace and
plugin):

```sh
/plugin marketplace add romiluz13/jevmory
/plugin install jevmory@jevmory
```

That one install gives you: a SessionEnd hook that ingests every session
locally, a SessionStart hook that injects this project's top remembered
facts into context (fresh sessions, resumes, and post-compaction restarts
alike), the three read-only MCP memory tools, the `/jevmory:memory`
command, and a `jevmory` CLI on the Bash tool PATH — all vendored from
the plugin's own copy of the package. Recall and the MCP tools have nothing
to show until you enable grading (below). Remove the plugin with
`/plugin uninstall jevmory`.

**The command, for any other agent.** jevmory is not on PyPI; install it from
GitHub with either tool:

```sh
uv tool install git+https://github.com/romiluz13/jevmory
pipx install git+https://github.com/romiluz13/jevmory
```

From a clone, run `uv tool install .` or `pipx install .` in it instead. To try
it without installing, run `python3 -m jevmory` inside the clone.

**Codex CLI**:

```sh
codex mcp add jevmory -- jevmory mcp      # the memory tools
jevmory install --agent codex --yes       # the Stop hook, in ~/.codex/hooks.json
```

Then run `/hooks` in Codex and trust the hook; Codex skips it until you do. The
hook follows [Codex's documented input](https://learn.chatgpt.com/docs/hooks) and
is tested with it, not yet inside a real Codex session. If `jevmory status`
shows no ingest, use `jevmory ingest --scan`.

**Any other MCP agent** (Cursor, …) — add a stdio server with
`command: jevmory`, `args: ["mcp"]`. Three read-only, fully local tools; no
API key, no egress — grading stays in the CLI where the opt-in gate lives.

**Then, in your project:**

```sh
jevmory init                     # setup; the store appears on first ingest
jevmory install --agent claude   # prints the SessionEnd hook; --yes adds it (not needed with the plugin)
jevmory install --agent codex    # prints the Stop hook; --yes adds it to ~/.codex/hooks.json

# local, always:
jevmory ingest --scan            # finds this project's transcripts and stores them
jevmory status                   # queued statements, last ingest, errors
jevmory distill --offline        # preview with made-up grades; saves nothing

# statements become facts only by grading: opt in (needs $TYPESAFE_API_KEY)
jevmory init --enable-grading    # per-project opt-in marker
jevmory distill                  # grade queued statements, write jevmory.md
jevmory recall                   # the top facts, as the hook injects them
jevmory audit MEMORY.md          # receipts for every memory line
jevmory resolve <id>             # answer a contradiction question
jevmory backfill --dry-run       # upgrading? preview said dates for older facts

# closed network? opt in, then grade against a local server (no key):
jevmory audit MEMORY.md --backend kev   # jaredpalmer/kev on localhost
```

Add `jevmory.md` to your project's `.gitignore` if you don't want agent
memory in version control — it's yours, not the repo's.

**Try the demo first** — offline, deterministic, zero cost:

```sh
python3 demo/run_demo.py
```

A planted-error fixture: `demo/MEMORY.md` has 5 memory lines — 3 with
planted errors contradicted by the evidence in `demo/transcript.jsonl`.
Judgments are scripted, so the errors are always found and the demo costs
nothing. It prints the report at the top of this page; it shows what a report
looks like, not how well a real model does.

## How it works

```mermaid
flowchart LR
    CC["Claude Code<br/>(SessionEnd hook)"] -->|redacted at rest| DB[("per-project SQLite<br/>+ FTS")]
    CX["Codex CLI<br/>(Stop hook)"] -->|redacted at rest| DB
    DB -->|"distill: opt-in Jev grading"| J["raw judgments<br/>(receipts)"]
    J --> F["facts:<br/>verbatim quotes"]
    F --> MD["jevmory.md<br/>(project root)"]
    MD -->|audit| R["STALE / WRONG /<br/>UNSUPPORTED / KEEP"]
    DB -->|"SessionStart recall"| CTX["agent context"]
    DB -->|"MCP: status · recall · fact"| MCP["any MCP client"]
```

Hooks ingest locally and return 0 on handled failures; host timeouts still apply.
`distill` extracts and dedupes sentence candidates, then (only with your
opt-in) grades them: durability, category, significance, support,
contradiction. Only normalized whole-claim equality bypasses semantic
comparison; similar wording can change or negate a policy. `audit` labels
whole lines matching an active stored statement as `MATCHED` (zero API spend)
and grades the rest against the store's evidence. Matching does not check
current code or refresh a verification date. Stored confidence measures
durability. `jevmory.md` lands at the project root — grouped by category,
ordered by significance and durability confidence, sentinel-guarded against
silent overwrites.

`ingest --scan` takes only sessions that started in the project's folder, or
in a subfolder of the same git repository. A nested repository is another
project, and so is every folder below one that is not a repository. To file
a session elsewhere, name it: `jevmory ingest --transcript PATH --project DIR`.

MCP and SessionStart recall open the database read-only and never migrate
its schema. Upgrade an older store explicitly with `jevmory status --project
/path/to/project` using a compatible CLI. SQLite may manage WAL sidecars;
read-only refers to database data and schema. An unavailable or incompatible
store produces no SessionStart facts; MCP returns migration guidance.

Design laws and domain model: [docs/DOMAIN.md](docs/DOMAIN.md).

## Configuration & privacy

- **Fully local mode** — just never run `init --enable-grading`.
  Everything else (ingest, status, scan, recall, MCP) is local by
  architecture. Statements then wait ungraded, so there are no facts to
  recall yet; `jevmory status` says so.
- **What leaves, and what never does** — the exact egress surface, the
  redaction list, and the honest caveat about verbatim quotes:
  [docs/PRIVACY.md](docs/PRIVACY.md).
- **Closed networks** — `--backend kev` grades against a local
  wire-compatible server (`$JEVMORY_KEV_ENDPOINT`, default
  `127.0.0.1:8009`); no key, no egress, opt-in still required.
- **Benchmarks** — the planted-truth benchmark covers only the offline part
  so far; the live result is pending:
  [docs/benchmarks/fidelity.md](docs/benchmarks/fidelity.md). How to run it:
  [docs/benchmarks/live-smoke.md](docs/benchmarks/live-smoke.md).

## Status

**Active.** 687 offline tests (the same `python -m unittest discover`
CI runs on 3.10–3.13) — no network, no API key, FakeJev including
adversarial mode. Modules M0–M7 complete. v0.2: two-stage audit
with deterministic memory matching, vintage receipts, and the `kev`
local grading backend. v0.3: plug-and-play — a self-contained Claude Code
plugin (marketplace + hooks + MCP tools + command), an agent-agnostic MCP
server for Codex/Cursor, and SessionStart recall injection; both plugin
manifests pass `claude plugin validate --strict`. v0.4: "said" is the date a
statement was made, not graded (`jevmory backfill` dates older facts), and
MCP and SessionStart recall are read-only. v0.4.1: fixes to the MCP
handshake, Codex capture, redaction, project separation and `--offline`.

See [CONTRIBUTING.md](CONTRIBUTING.md) to get involved, and
[CHANGELOG.md](CHANGELOG.md) for history.

## Also by me

- [Memongo](https://github.com/romiluz13/Memongo): long-term memory for AI agents in one MongoDB.
- [did-it-lie](https://github.com/romiluz13/did-it-lie): checks your agent's "tests pass" against the commands that really ran.
- [cc10x](https://github.com/romiluz13/cc10x): build, debug, review and plan workflows for Claude Code that keep their evidence in files.

## License

MIT — see [LICENSE](LICENSE).
