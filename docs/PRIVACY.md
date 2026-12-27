# Privacy — what leaves, what never does

jevmory is local by architecture. This page is the full detail behind
the three-line summary in the README.

## What leaves

Nothing, until you run `distill` or `audit` with `$TYPESAFE_API_KEY` set
**and** the project opted in (`jevmory init --enable-grading`). Then
redacted text goes to `api.typesafe.ai`:

| Command | What it sends |
|---|---|
| `distill` | statements to grade (≤600 characters each) with role and ≤800 characters of preceding conversation; the remembered facts they are compared with (≤600 characters each) |
| `audit` | the memory file's lines that match no stored fact (first 2,000 characters each) with line number and section heading; as evidence, ≤30 recent facts and ≤40 recent statements, each cut to 600 characters, the statements with role and time |

Both also send the project folder's name, fact row numbers, statement ids
(hashes) and jevmory's fixed questions.

With `--backend kev` the same request goes to a wire-compatible server
at `$JEVMORY_KEV_ENDPOINT`, by default `127.0.0.1:8009`, so nothing
leaves the machine unless you point it elsewhere. The opt-in marker is
still required — grading is grading, wherever the model runs.

Session-start recall and the MCP tools make no network calls. Their
answers do enter your coding agent's context, and so reach the model
provider that agent uses.

## Never

- Whole transcripts, or the project's path (only its folder name).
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

Redaction runs when text is stored, and again when it is read or sent. A
store written before 0.4.1 can still hold, on your disk, secrets the older
patterns missed; to clean it, delete the file `jevmory status` names and
run `jevmory ingest --scan`. That also deletes graded facts, and statements
whose transcripts are gone.

## Honest caveat

Quotes are verbatim conversation text. Anything non-secret you typed in
chat — a file path like `/Users/you/proj/main.py`, an internal hostname,
a person's name — stays inside the quote that leaves. The redactor
scrubs secrets, not paths. It also cannot recognize a secret with no
shape of its own, such as one told in the middle of a sentence. If that
matters for your project, stay in local mode.

## Fully local mode

Do not opt in. Statements are stored and wait; `jevmory status` counts
them. Nothing is graded, so there are no facts yet: recall, the MCP tools
and `jevmory.md` stay empty. To have facts without sending anything out,
opt in and grade on your own machine with `--backend kev`.

`--offline` is not a way to grade. It previews `distill` or `audit` with
made-up grades on a copy of the store in memory, marks its output
`SIMULATED`, and saves nothing.

Up to 0.4.0, `distill --offline` saved its made-up facts as real ones.
0.4.1 recognizes those runs the first time it opens the store for writing
(`jevmory status`, or a session hook): it retires their facts, takes back
the support they added to other facts, and queues the statements for real
grading. Nothing is deleted. A `jevmory.md` written from them stays as it
is until the next `jevmory distill`; delete it if you do not plan one.

The recall hook and the MCP server are read-only: they cannot grade, and
they make no network calls.
