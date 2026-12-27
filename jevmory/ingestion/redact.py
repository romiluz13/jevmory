"""Deterministic redaction at ingest (DOMAIN invariant #6: redaction at rest).

Applied to every statement BEFORE it is stored (``EventLog.append``) and
to captured context (context is built from already-redacted events;
``redact`` is idempotent, so double application is safe). Applied again
wherever text goes on to a model, because a store may have been written
under older, narrower patterns: ``JevClient.ask`` redacts the whole request
state, the audit redacts the memory file it reads, and every ``Fact`` is
redacted as it is read, before recall, MCP or ``jevmory.md`` show it.

Patterns, applied in order, most specific first:

- private key blocks, also when the end is cut off -> ``private-key``
- ``Bearer`` tokens -> ``bearer``; other ``Authorization:`` headers ->
  ``authorization``
- vendor keys with a known prefix: ``sk-``, Stripe, GitHub, GitLab, npm,
  Hugging Face -> ``secret-key`` / ``github-token``; AWS key ids ->
  ``aws-key``; Slack -> ``slack-token``; Google -> ``google-key``;
  JWTs -> ``jwt``
- user name and password inside an address (``mongodb+srv://u:p@host``)
  -> ``credential``
- assignments whose NAME says credential, whatever comes before it
  (``DB_PASSWORD=``, ``client_secret:``, ``"accessToken": "..."``),
  upper-case ``*_KEY=`` settings, and ``--password VALUE`` flags; the
  name stays, the value becomes ``credential``
- hex runs >= 20 and base64-ish runs >= 20 with a digit -> ``token``

Every replacement reads ``[redacted:<kind>]``.

Stances, deliberate and corpus-test-pinned:

- Over-redaction is the safe side and accepted: bare 40-hex commit
  hashes are redacted too. Deterministic beats clever at rest.
- The base64-ish rule requires a digit: pure-alpha 20+ runs are English
  words or identifiers, not secrets.
- An assigned value must be 8+ characters; a password needs only 6 when
  it holds a digit, because people do choose short passwords.
- In a sentence, only "password is <value with a digit>" is recognized. A
  secret told any other way has no shape to match and is NOT redacted;
  SECURITY.md says so.
- Unknown shapes are NOT redacted — no false confidence; the redaction
  corpus test (``tests/test_redact.py``) pins every behavior above.
- ``redact(redact(x)) == redact(x)`` (idempotent): replacements never
  re-match any rule.
"""

from __future__ import annotations

import re

REDACTED_PREFIX = "[redacted:"

# --- rules, most specific first ---------------------------------------------

_PEM_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?"
    r"(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|\Z)"
)

_BEARER_RE = re.compile(r"\b(?:[Bb]earer|BEARER)\s+[A-Za-z0-9._~+/-]+=*")

_AUTHORIZATION_RE = re.compile(
    r"(?i)(\bauthorization[\"'\\]{0,3}\s*[:=]\s*[\"'\\]{0,3})"
    r"(?:basic|digest|token|apikey)\s+[^\s\"'\\]+"
)

_SERVICE_KEY_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")

_AWS_KEY_RE = re.compile(r"\bA(?:KIA|SIA)[0-9A-Z]{16}\b")

_GITHUB_TOKEN_RE = re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}")

_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")

_VENDOR_KEY_RE = re.compile(
    r"\b(?:[sr]k_(?:live|test)_[A-Za-z0-9]{10,}|whsec_[A-Za-z0-9+/=]{16,}"
    r"|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{16,}"
    r"|npm_[A-Za-z0-9]{30,}|hf_[A-Za-z0-9]{30,})"
)

_SLACK_RE = re.compile(
    r"\bxox[a-z](?:\.xox[a-z])?-[A-Za-z0-9-]{10,}|\bxapp-[A-Za-z0-9-]{10,}"
    r"|(?<=hooks\.slack\.com/)[A-Za-z]+/[A-Za-z0-9/_-]+"
)

_GOOGLE_RE = re.compile(
    r"\bAIza[A-Za-z0-9_-]{30,}|\bGOCSPX-[A-Za-z0-9_-]{16,}"
    r"|\bya29\.[A-Za-z0-9_.-]{16,}"
)

# user:password@ in an address, or a long bare token@. A port followed by a
# path (localhost:3000/@vite) is not a password. The lengths are bounded so
# that a long text without any "@" stays linear.
_ADDRESS_CREDENTIAL_RE = re.compile(
    r"://(?!\[redacted:)(?:[^\s/:@\"'<>]{0,256}:(?!\d+(?:/|\s|$))[^\s\"'<>]{1,256}"
    r"|[^\s/:@\"'<>]{16,256})@"
)

_PASSWORD_NAME = r"password|passwd|passphrase|pwd|(?<=_)pass"
# No left boundary: whatever precedes the name stays in the text, so
# DB_PASSWORD and dbPassword need no pattern of their own.
_CREDENTIAL_NAME = (
    _PASSWORD_NAME + r"|secret|token|(?:api|access|private|secret)[ _-]?key"
    r"|(?<![A-Za-z0-9])auth"
)
_ASSIGN = r"[\"'\\`*]{0,3}\s*(?:=>|:=|={1,3}|:(?!:))\s*"


def _value(minimum: int) -> str:
    """A quoted (closed or not, JSON-escaped or not) or bare value."""
    size = f"{{{minimum},}}"
    return (
        r"(?!\\?[\"']?\[redacted:)"
        r"(?:\\\"(?:(?!\\\").)" + size + r"(?:\\\")?"
        r"|\"(?:\\.|[^\"\\\n])" + size + r"\"?"
        r"|'(?:\\.|[^'\\\n])" + size + r"'?"
        # an & starts the next field only in a query string
        r"|(?:[^\s\"'&]|&(?![\w.%-]+=))" + size + r")"
    )


_HOLDS_DIGIT = r"(?=[\"'\\]*[^\s\"'&]*\d)"

_CREDENTIAL_ASSIGNMENT_RES = (
    re.compile(rf"(?i)({_CREDENTIAL_NAME}){_ASSIGN}{_value(8)}"),
    re.compile(
        rf"(?i)({_PASSWORD_NAME})(?:{_ASSIGN}|\s+is\s+)"
        rf"{_HOLDS_DIGIT}{_value(6)}"
    ),
    re.compile(
        r"(?<![A-Za-z0-9_])([A-Z0-9_]{0,60}"
        r"(?:PASSWORD|PASSWD|SECRET|TOKEN|CREDENTIAL|_KEY)[A-Z0-9_]{0,60})"
        + _ASSIGN + _value(8)
    ),
)

_CREDENTIAL_FLAG_RE = re.compile(
    r"(?i)(--[\w-]{0,40}(?:password|passwd|token|secret|api-?key)\s+)"
    + _HOLDS_DIGIT + _value(6)
)

# 20+ hex chars in a row are never innocent prose (also covers sha1/sha256).
_HEX_RUN_RE = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{20,}(?![0-9A-Fa-f])")

# 20+ base64-ish chars containing at least one digit (pure-alpha runs are words).
_BASE64ISH_RUN_RE = re.compile(
    r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{20,}={0,2}(?![A-Za-z0-9+/=])"
)


def _credential_assignment_repl(match: re.Match[str]) -> str:
    # Keep the credential's name, redact only its value.
    return f"{match.group(1)}=[redacted:credential]"


def _base64ish_repl(match: re.Match[str]) -> str:
    text = match.group(0)
    if re.search(r"\d", text):  # digit guard: pure-alpha runs are words
        return "[redacted:token]"
    return text


_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (_PEM_KEY_RE, "[redacted:private-key]"),
    (_BEARER_RE, "[redacted:bearer]"),
    (_AUTHORIZATION_RE, r"\1[redacted:authorization]"),
    (_SERVICE_KEY_RE, "[redacted:secret-key]"),
    (_VENDOR_KEY_RE, "[redacted:secret-key]"),
    (_AWS_KEY_RE, "[redacted:aws-key]"),
    (_GITHUB_TOKEN_RE, "[redacted:github-token]"),
    (_SLACK_RE, "[redacted:slack-token]"),
    (_GOOGLE_RE, "[redacted:google-key]"),
    (_JWT_RE, "[redacted:jwt]"),
    (_ADDRESS_CREDENTIAL_RE, "://[redacted:credential]@"),
    (_CREDENTIAL_FLAG_RE, r"\1[redacted:credential]"),
)


def _apply(text: str, *, keep_lines: bool = False) -> tuple[str, int]:
    """Sequentially apply every rule; returns (redacted text, replacements done).

    Rules run in order on the evolving text (a JWT consumed by the
    bearer rule is not counted again by the JWT rule). ``keep_lines`` puts
    back the line breaks a replacement swallowed.
    """

    def substitute(pattern, replacement, text):
        def one(match: re.Match[str]) -> str:
            out = (
                match.expand(replacement)
                if isinstance(replacement, str)
                else replacement(match)
            )
            if keep_lines:
                swallowed = match.group(0).count("\n") - out.count("\n")
                out += "\n" * swallowed
            return out

        return pattern.subn(one, text)

    count = 0
    for pattern, replacement in _RULES:
        text, n = substitute(pattern, replacement, text)
        count += n
    for pattern in _CREDENTIAL_ASSIGNMENT_RES:
        text, n = substitute(pattern, _credential_assignment_repl, text)
        count += n
    text, n = _HEX_RUN_RE.subn("[redacted:token]", text)
    count += n
    # Count only real base64-ish replacements (pure-alpha matches pass through).
    hits = [m for m in _BASE64ISH_RUN_RE.finditer(text) if re.search(r"\d", m.group(0))]
    if hits:
        text = _BASE64ISH_RUN_RE.sub(_base64ish_repl, text)
    count += len(hits)
    return text, count


def redact(text: str) -> str:
    """Deterministically scrub secrets from ``text`` (never raises)."""
    if not text:
        return text
    return _apply(text)[0]


def redact_document(text: str) -> str:
    """``redact`` for a whole file: every line keeps its line number."""
    return _apply(text, keep_lines=True)[0]


def redactions_in(text: str) -> int:
    """How many replacements ``redact`` would apply to ``text`` (reporting aid)."""
    if not text:
        return 0
    return _apply(text)[1]
