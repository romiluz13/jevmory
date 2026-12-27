# Privacy — what leaves, what never does

jevmory is local by architecture. This page is the full detail behind
the three-line summary in the README.

## What leaves

Redacted candidate quotes (≤600 chars) + verbatim context (≤800 chars) +
minimal project context — only during `distill`/`audit` with
`$TYPESAFE_API_KEY` set **and** the project opted in
(`jevmory init --enable-grading`).

With `--backend kev` nothing leaves the machine at all: grading goes to
a local wire-compatible server (`$JEVMORY_KEV_ENDPOINT`, default
`127.0.0.1:8009`). The opt-in marker is still required — grading is
grading, wherever the model runs.

## Never

- Whole transcripts, or transcript metadata (the project context is
  just the project name — no file paths).
- Secrets with a recognizable shape, redacted before any storage and
  replaced by `[redacted:<kind>]`:
  - private key blocks, JWTs, `Bearer` and `Authorization` headers;
  - keys with a known prefix: `sk-`, AWS, GitHub, GitLab, Slack, Google,
    Stripe, npm, Hugging Face;
  - user name and password inside an address, such as
    `mongodb+srv://user:password@host`;
  - values assigned to a credential name, with anything before it:
    `DB_PASSWORD=`, `OPENAI_API_KEY=`, `client_secret:`, `--password`;
  - "password is ..." followed by a value with a digit;
  - long hex and base64-like strings, commit hashes included.

## Honest caveat

Quotes are verbatim conversation text. Anything non-secret you typed in
chat — a file path like `/Users/you/proj/main.py`, an internal hostname,
a person's name — stays inside the quote that leaves. The redactor
scrubs secrets, not paths; if that matters for your project, stay in
local mode.

## Fully local mode

`--offline` / no key / no opt-in — events queue, nothing leaves. No
marker → candidates queue; `jevmory status` says so. The recall hook and
the MCP server are read-only and local by construction: they cannot
grade or egress anything.
