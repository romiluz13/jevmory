# Security Policy

## Reporting a vulnerability

Please do not open public issues for security problems. Use GitHub's
private security advisory:

1. Open <https://github.com/romiluz13/jevmory/security/advisories/new>
2. Submit a description, reproduction steps, and impact.

Expect a response within a few days. If the advisory system is
unreachable, contact the maintainer via their GitHub profile
(@romiluz13).

## Privacy model (read before reporting data-leak bugs)

- Hooks ingest session transcripts locally into a per-project SQLite
  store under `~/.jevmory/`. A whole transcript is never sent anywhere;
  short quotes from it are, but only by grading.
- Grading (`distill`, `audit`) sends requests to `api.typesafe.ai`, and
  only when the project opted in (`jevmory init --enable-grading`) and
  `$TYPESAFE_API_KEY` is set. Every text in a request is redacted first.
  A request carries jevmory's fixed questions, the API key as its
  authorization, the project folder's name (not its path), and:
  - `distill`: statements to grade (≤600 characters each) with their role
    and up to 800 characters of the conversation before them; and the
    remembered facts they are compared with (≤600 characters each);
  - `audit`: the lines of the memory file you name that match no stored
    fact (the first 2,000 characters of each), with line number and
    section heading (≤200 characters); and as evidence up to 30 recent
    facts and 40 recent statements, each cut to 600 characters, the
    statements with role and time.
  - Facts carry their row number and statements an id, a SHA-256 hash of
    the session id and the text.
- With `--backend kev` the same request goes to `$JEVMORY_KEV_ENDPOINT`,
  by default a server on your own machine.
- Session-start recall and the MCP tools send nothing themselves, but
  what they return enters your coding agent's context, so it reaches the
  model provider that agent uses.
- Redaction is deterministic and pattern-based; [docs/PRIVACY.md](docs/PRIVACY.md)
  lists what it recognizes. It is best-effort, not a guarantee. It does
  not catch a secret with no recognizable shape, such as one told in the
  middle of a sentence, and it does not try to hide what is merely
  sensitive: file paths, host names, people's names. A pattern that
  misses a real class of secrets is a vulnerability — report it.
- Text is redacted when it is stored, and again when it is read or sent.
  A store written before 0.4.1 can still hold, on your disk, secrets the
  older patterns missed.

## Scope

In scope: everything under `jevmory/`, the hook entry points, and this
repository's scripts. The Jev API service itself is out of scope here;
report service issues to TypeSafe.
