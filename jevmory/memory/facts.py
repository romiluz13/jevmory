"""Fact store operations (PLAN v2 M3): lifecycle, dedupe, FTS retrieval.

Everything here works on one project's store connection (``connect`` +
``migrate`` from ``jevmory.memory.schema``); DDL itself stays in
schema.py (review R7). The operations are the storage primitives the
distill engine (M5) composes into verdicts:

- **add** an active fact (confidence = the one formula, receipts land
  in ``judgments`` via ``record_judgment``);
- **code-level dedupe** (zero Jev spend): normalized whole-claim equality
  against an existing ACTIVE fact;
- **retrieve** similar facts: FTS5 fetch ``FTS_RETRIEVE_K`` = 10, then
  re-rank by token overlap and keep ``FTS_KEEP_TOP`` = 5 — these become
  the Phase B pair partners;
- **lifecycle**: duplicate → ``bump_support``; destructive verdicts →
  ``supersede`` / ``retire`` (row KEPT for provenance, removed from
  FTS); low-confidence conflict → ``mark_ask`` (+ ``bump_ask`` counting
  consecutive unresolved distills; expiry disposition is M5's call);
  old audit vintage markers remain readable for compatibility.

FTS maintenance rule (PLAN "FTS maintenance"): only ACTIVE facts are
ever indexed in ``facts_fts`` — retire/supersede delete the FTS row via
the external-content 'delete' command (which must carry the EXACT
indexed claim) while the facts row survives for provenance.

Cost note: ``find_code_duplicate`` scans all active facts in Python —
O(facts) per candidate. Deliberate: exact normalized-hash equality must
hold even for claims with no FTS-indexable tokens, and the local store
(hundreds of facts) makes the scan trivial; revisit only if real
corpora prove it slow.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Sequence

from jevmory.ingestion.redact import redact
from jevmory.memory.schema import column_exists
from jevmory.thresholds import (
    FTS_KEEP_TOP,
    FTS_RETRIEVE_K,
    fact_confidence,
)

# Fact statuses (PLAN "Verdict": keep / supersede / retire / ask).
STATUS_ACTIVE = "active"
STATUS_SUPERSEDED = "superseded"
STATUS_RETIRED = "retired"
STATUS_ASK = "ask"

_FACT_COLUMNS = (
    "id, project, claim, context, category, significance, confidence, "
    "status, source_event_ids, support_count, ask_seen_count, "
    "created_at, updated_at, last_supported_at, verified_at"
)


def _fact_columns(conn: sqlite3.Connection) -> str:
    """The SELECT list. Read-only callers never migrate, so a store from
    before ``said_at`` must still read."""
    present = column_exists(conn, "facts", "said_at")
    return f"{_FACT_COLUMNS}, {'said_at' if present else 'NULL AS said_at'}"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_stamp(ts: str | None) -> str | None:
    """A transcript timestamp in the store's UTC format; None if unreadable."""
    if not ts:
        return None
    try:
        # Python 3.10's fromisoformat does not accept a trailing Z.
        parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        parsed = parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")


def _latest_said(
    conn: sqlite3.Connection, event_ids: Sequence[str]
) -> str | None:
    """When the newest of these source events was said, or None if unknown."""
    stamps = []
    for event_id in event_ids:
        row = conn.execute(
            "SELECT ts FROM events WHERE id = ?", (event_id,)
        ).fetchone()
        stamp = _utc_stamp(row[0]) if row else None
        if stamp:
            stamps.append(stamp)
    return max(stamps, default=None)


@dataclass(frozen=True)
class Fact:
    """One row of the facts table (source_event_ids decoded to a tuple)."""

    id: int
    project: str
    claim: str
    context: str | None
    category: str
    significance: float
    confidence: float
    status: str
    source_event_ids: tuple[str, ...]
    support_count: int
    ask_seen_count: int
    created_at: str
    updated_at: str
    last_supported_at: str | None
    verified_at: str | None = None  # v3 vintage marker; None = never audited
    said_at: str | None = None  # newest source event time; None = unknown

    def dated(self) -> tuple[str, str]:
        """The date to show and what it is: never call an import time "said"."""
        if self.said_at:
            return "said", self.said_at
        return "recorded", self.last_supported_at or self.created_at


# Dedupe reads every active fact once per candidate.
_redact = lru_cache(maxsize=4096)(redact)


def _row_to_fact(row: sqlite3.Row | tuple) -> Fact:
    return Fact(
        id=row[0],
        project=row[1],
        # redacted again: the row may predate today's patterns
        claim=_redact(row[2]),
        context=row[3] and _redact(row[3]),
        category=row[4],
        significance=row[5],
        confidence=row[6],
        status=row[7],
        source_event_ids=tuple(json.loads(row[8])),
        support_count=row[9],
        ask_seen_count=row[10],
        created_at=row[11],
        updated_at=row[12],
        last_supported_at=row[13],
        verified_at=row[14],
        said_at=row[15],
    )


# --- reads --------------------------------------------------------------------


def get_fact(conn: sqlite3.Connection, fact_id: int) -> Fact | None:
    row = conn.execute(
        f"SELECT {_fact_columns(conn)} FROM facts WHERE id = ?", (fact_id,)
    ).fetchone()
    return _row_to_fact(row) if row else None


def active_facts(conn: sqlite3.Connection, project: str) -> list[Fact]:
    """Active facts of a project, insertion order (Phase B state / jevmory.md)."""
    rows = conn.execute(
        f"SELECT {_fact_columns(conn)} FROM facts "
        "WHERE project = ? AND status = ? ORDER BY id",
        (project, STATUS_ACTIVE),
    ).fetchall()
    return [_row_to_fact(row) for row in rows]


def ask_facts(conn: sqlite3.Connection, project: str) -> list[Fact]:
    """Ask-status facts of a project, id order (expiry pass / rendering)."""
    rows = conn.execute(
        f"SELECT {_fact_columns(conn)} FROM facts "
        "WHERE project = ? AND status = ? ORDER BY id",
        (project, STATUS_ASK),
    ).fetchall()
    return [_row_to_fact(row) for row in rows]


def contradicts_partners(
    conn: sqlite3.Connection, fact_id: int
) -> list[Fact]:
    """All facts this one contradicts (``contradicts`` links, oldest first).

    A fact can carry several such links: the distill engine keeps the
    contradicts edge for every over-gate pair (review S2), not just the
    pair whose action won. ``resolve`` acts on ALL of them.
    """
    rows = conn.execute(
        "SELECT related_id FROM fact_links "
        "WHERE fact_id = ? AND relation = 'contradicts' "
        "ORDER BY rowid",
        (fact_id,),
    ).fetchall()
    return [get_fact(conn, row[0]) for row in rows]


def contradicts_partner(conn: sqlite3.Connection, fact_id: int) -> Fact | None:
    """The oldest ``contradicts`` partner, or None (display helper).

    The writer's "new vs old" question line shows this one; resolution
    semantics use ``contradicts_partners`` (all of them).
    """
    partners = contradicts_partners(conn, fact_id)
    return partners[0] if partners else None


# --- receipts (judgments + runs) ----------------------------------------------


def record_judgment(
    conn: sqlite3.Connection,
    *,
    run_id: int,
    subject_kind: str,
    subject_id: str,
    question_id: str,
    type: str,
    answer: Any,
    now: str | None = None,
) -> int:
    """Store one verbatim answer (F7.1: every number reproducible from here)."""
    answer_json = answer if isinstance(answer, str) else json.dumps(answer)
    with conn:
        cursor = conn.execute(
            "INSERT INTO judgments (run_id, subject_kind, subject_id, "
            "question_id, type, answer_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                subject_kind,
                subject_id,
                question_id,
                type,
                answer_json,
                now or _utc_now(),
            ),
        )
    return cursor.lastrowid


def start_run(
    conn: sqlite3.Connection, *, project: str, kind: str, now: str | None = None
) -> int:
    """Open a run row (kind: distill | audit); returns its id."""
    with conn:
        cursor = conn.execute(
            "INSERT INTO runs (project, kind, started_at) VALUES (?, ?, ?)",
            (project, kind, now or _utc_now()),
        )
    return cursor.lastrowid


def finish_run(
    conn: sqlite3.Connection,
    run_id: int,
    *,
    stats: dict[str, Any] | None = None,
    error: str | None = None,
    now: str | None = None,
) -> None:
    """Close a run row: stats JSON (api_calls, usage, dropped_low_durable…)."""
    with conn:
        conn.execute(
            "UPDATE runs SET finished_at = ?, stats = ?, error = ? WHERE id = ?",
            (
                now or _utc_now(),
                json.dumps(stats) if stats is not None else None,
                error,
                run_id,
            ),
        )


# --- fact lifecycle -----------------------------------------------------------


def add_fact(
    conn: sqlite3.Connection,
    *,
    project: str,
    claim: str,
    category: str,
    significance: float,
    durable_noul: float,
    context: str | None = None,
    source_event_ids: Sequence[str] = (),
    now: str | None = None,
) -> Fact:
    """Insert an ACTIVE fact and index it in FTS (confidence = the one formula).

    ``durable_noul`` is the verbatim Phase A answer; the derived
    confidence is stored, the raw answer goes to ``judgments`` via
    ``record_judgment`` (the receipt), by the engine.
    """
    timestamp = now or _utc_now()
    confidence = fact_confidence(durable_noul)
    with conn:
        cursor = conn.execute(
            "INSERT INTO facts (project, claim, context, category, "
            "significance, confidence, status, source_event_ids, "
            "support_count, ask_seen_count, created_at, updated_at, "
            "last_supported_at, said_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?, ?, ?)",
            (
                project,
                claim,
                context,
                category,
                significance,
                confidence,
                STATUS_ACTIVE,
                json.dumps(list(source_event_ids)),
                timestamp,
                timestamp,
                timestamp,  # first sighting counts as "last seen"
                _latest_said(conn, source_event_ids),
            ),
        )
        fact_id = cursor.lastrowid
        # external-content FTS5: index by explicit rowid insert
        conn.execute(
            "INSERT INTO facts_fts (rowid, claim) VALUES (?, ?)",
            (fact_id, claim),
        )
    fact = get_fact(conn, fact_id)
    assert fact is not None  # inserted in the transaction above
    return fact


def bump_support(
    conn: sqlite3.Connection,
    fact_id: int,
    *,
    source_event_id: str,
    now: str | None = None,
) -> Fact:
    """Duplicate handling (PLAN): bump support_count, add source event id.

    Idempotent per event id: re-grading the same event must not
    double-count support (mirrors the events-level "one support source
    per session" stance).
    """
    fact = get_fact(conn, fact_id)
    if fact is None:
        raise ValueError(f"no fact {fact_id}")
    timestamp = now or _utc_now()
    if source_event_id in fact.source_event_ids:
        return fact  # already supported by this event — no double count
    event_ids = [*fact.source_event_ids, source_event_id]
    with conn:
        conn.execute(
            "UPDATE facts SET support_count = ?, source_event_ids = ?, "
            "last_supported_at = ?, updated_at = ?, "
            "said_at = COALESCE(?, said_at) WHERE id = ?",
            (
                fact.support_count + 1,
                json.dumps(event_ids),
                timestamp,
                timestamp,
                _latest_said(conn, event_ids),
                fact_id,
            ),
        )
    updated = get_fact(conn, fact_id)
    assert updated is not None
    return updated


def add_link(
    conn: sqlite3.Connection, fact_id: int, related_id: int, relation: str
) -> None:
    """Record a fact_links edge (duplicate_of | supersedes | contradicts)."""
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO fact_links (fact_id, related_id, relation) "
            "VALUES (?, ?, ?)",
            (fact_id, related_id, relation),
        )


def mark_verified(
    conn: sqlite3.Connection, fact_id: int, *, now: str | None = None
) -> Fact:
    """Legacy audit-mark setter retained for Python API compatibility.

    This timestamp is not factual verification. Current audits never call
    this helper; they record MATCHED provenance without refreshing facts.
    """
    fact = get_fact(conn, fact_id)
    if fact is None:
        raise ValueError(f"no fact {fact_id}")
    timestamp = now or _utc_now()
    with conn:
        conn.execute(
            "UPDATE facts SET verified_at = ?, updated_at = ? WHERE id = ?",
            (timestamp, timestamp, fact_id),
        )
    updated = get_fact(conn, fact_id)
    assert updated is not None
    return updated


def _remove_from_fts(conn: sqlite3.Connection, fact: Fact) -> None:
    """External-content FTS5 delete — must carry the EXACT indexed claim,
    so it is taken from the row: ``fact.claim`` is redacted on read."""
    conn.execute(
        "INSERT INTO facts_fts (facts_fts, rowid, claim) "
        "SELECT 'delete', id, claim FROM facts WHERE id = ?",
        (fact.id,),
    )


def _set_status(
    conn: sqlite3.Connection, fact: Fact, status: str, now: str | None = None
) -> Fact:
    timestamp = now or _utc_now()
    with conn:
        conn.execute(
            "UPDATE facts SET status = ?, updated_at = ? WHERE id = ?",
            (status, timestamp, fact.id),
        )
        if status != STATUS_ACTIVE and fact.status in (STATUS_ACTIVE, STATUS_ASK):
            # FTS maintenance: non-active facts leave the similarity index
            # (row kept for provenance; PLAN "FTS maintenance"). One that
            # already left must not be deleted twice: that corrupts it.
            _remove_from_fts(conn, fact)
    updated = get_fact(conn, fact.id)
    assert updated is not None
    return updated


def supersede(
    conn: sqlite3.Connection,
    fact_id: int,
    *,
    by_fact_id: int,
    now: str | None = None,
) -> Fact:
    """Destructive verdict: old fact status superseded, out of FTS, linked."""
    fact = get_fact(conn, fact_id)
    if fact is None:
        raise ValueError(f"no fact {fact_id}")
    add_link(conn, by_fact_id, fact_id, "supersedes")
    return _set_status(conn, fact, STATUS_SUPERSEDED, now)


def retire(
    conn: sqlite3.Connection, fact_id: int, now: str | None = None
) -> Fact:
    """Destructive verdict: status retired, out of FTS, row kept."""
    fact = get_fact(conn, fact_id)
    if fact is None:
        raise ValueError(f"no fact {fact_id}")
    return _set_status(conn, fact, STATUS_RETIRED, now)


def mark_ask(
    conn: sqlite3.Connection, fact_id: int, now: str | None = None
) -> Fact:
    """Low-confidence conflict verdict: fact enters the ask state (fresh count).

    The FTS row is deliberately left in place: ``mark_ask`` never
    touches the index (M3 stance, pinned by tests) — retrieval and
    code dedupe both filter on ``status = 'active'`` anyway, and
    ``reactivate`` re-checks index presence rather than assuming.
    """
    fact = get_fact(conn, fact_id)
    if fact is None:
        raise ValueError(f"no fact {fact_id}")
    timestamp = now or _utc_now()
    with conn:
        conn.execute(
            "UPDATE facts SET status = ?, ask_seen_count = 0, updated_at = ? "
            "WHERE id = ?",
            (STATUS_ASK, timestamp, fact_id),
        )
    updated = get_fact(conn, fact_id)
    assert updated is not None
    return updated


def reactivate(
    conn: sqlite3.Connection, fact_id: int, now: str | None = None
) -> Fact:
    """Set a fact back to ACTIVE and make sure its FTS row exists.

    The ``keep-new`` resolution of an ask: the challenger becomes the
    active truth. Index presence is checked, not assumed — ``mark_ask``
    leaves the FTS row in place, so a fact that went ask->reactivate
    may still be indexed (insert would collide) or not (if it passed
    through retire on another path).
    """
    fact = get_fact(conn, fact_id)
    if fact is None:
        raise ValueError(f"no fact {fact_id}")
    timestamp = now or _utc_now()
    with conn:
        conn.execute(
            "UPDATE facts SET status = ?, ask_seen_count = 0, updated_at = ? "
            "WHERE id = ?",
            (STATUS_ACTIVE, timestamp, fact_id),
        )
        indexed = conn.execute(
            "SELECT 1 FROM facts_fts WHERE rowid = ?", (fact_id,)
        ).fetchone()
        if not indexed:
            conn.execute(
                "INSERT INTO facts_fts (rowid, claim) "
                "SELECT id, claim FROM facts WHERE id = ?",
                (fact_id,),
            )
    updated = get_fact(conn, fact_id)
    assert updated is not None
    return updated


def bump_ask(
    conn: sqlite3.Connection, fact_id: int, now: str | None = None
) -> int:
    """One more distill seen with this ask unresolved; returns the new count.

    Only ask-status facts accumulate; other statuses are a no-op
    (returns their current count). Expiry disposition is the engine's
    (M5) — this only counts.
    """
    fact = get_fact(conn, fact_id)
    if fact is None:
        raise ValueError(f"no fact {fact_id}")
    if fact.status != STATUS_ASK:
        return fact.ask_seen_count
    timestamp = now or _utc_now()
    with conn:
        conn.execute(
            "UPDATE facts SET ask_seen_count = ?, updated_at = ? WHERE id = ?",
            (fact.ask_seen_count + 1, timestamp, fact_id),
        )
    return fact.ask_seen_count + 1


def backfill_said_at(
    conn: sqlite3.Connection, *, project: str, dry_run: bool = False
) -> list[tuple[Fact, str]]:
    """Set ``said_at`` from each fact's source events: fill it where it is
    NULL, and move it forward where an older install added newer support
    without knowing the column. It never moves a date back.

    Returns (fact, new date). Writes only ``said_at``; a dry run writes
    nothing and works on a read-only store.
    """
    with conn:
        if not dry_run:
            # read and write under one write lock: hooks keep running
            conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            f"SELECT {_fact_columns(conn)} FROM facts "
            "WHERE project = ? ORDER BY id",
            (project,),
        ).fetchall()
        changes = []
        for fact in map(_row_to_fact, rows):
            stamp = _latest_said(conn, fact.source_event_ids)
            # one UTC format, so string order is time order
            if stamp and (fact.said_at is None or stamp > fact.said_at):
                changes.append((fact, stamp))
        if not dry_run:
            conn.executemany(
                "UPDATE facts SET said_at = ? WHERE id = ?",
                [(stamp, fact.id) for fact, stamp in changes],
            )
    return changes


# --- code-level dedupe (zero Jev spend) ---------------------------------------


def normalize_claim(claim: str) -> str:
    """Dedup normalization: lowercase + collapse whitespace runs."""
    return " ".join(claim.lower().split())


def claim_hash(claim: str) -> str:
    """sha256 of the normalized claim (PLAN 'normalized-text hash')."""
    return hashlib.sha256(normalize_claim(claim).encode("utf-8")).hexdigest()


_TOKEN_RE = re.compile(r"[a-z0-9]+")


def claim_tokens(claim: str) -> list[str]:
    """Lowercased alphanumeric tokens (len >= 2: 'a', 'I' are noise)."""
    return [token for token in _TOKEN_RE.findall(claim.lower()) if len(token) >= 2]


def jaccard(tokens_a: Sequence[str], tokens_b: Sequence[str]) -> float:
    """Token-set Jaccard overlap; empty sets never match (0.0)."""
    if not tokens_a or not tokens_b:
        return 0.0
    set_a, set_b = set(tokens_a), set(tokens_b)
    union = set_a | set_b
    if not union:
        return 0.0
    return len(set_a & set_b) / len(union)


def find_code_duplicate(
    conn: sqlite3.Connection,
    claim: str,
) -> tuple[Fact, float] | None:
    """Code-level duplicate of ``claim`` among ACTIVE facts, or None.

    Only normalized whole-claim equality proves a duplicate without a
    judgment. Lexical overlap belongs in retrieval: negated claims can
    share nearly every token. Only active facts participate.
    """
    normalized = normalize_claim(claim)
    for row in conn.execute(
        f"SELECT {_fact_columns(conn)} FROM facts WHERE status = ? ORDER BY id",
        (STATUS_ACTIVE,),
    ):
        fact = _row_to_fact(row)
        if normalize_claim(fact.claim) == normalized:
            return fact, 1.0
    return None


# --- FTS retrieval ------------------------------------------------------------


def _plural_variants(token: str) -> list[str]:
    """The token plus its simple English plural or singular form.

    FTS5 matches whole tokens, so a query for "tests" misses a claim that
    only says "test". Adding the other form lets recall find it; the
    Jaccard re-rank still uses the original tokens.
    """
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return [token, token[:-1]]
    if len(token) >= 3 and not token.endswith("s"):
        return [token, token + "s"]
    return [token]


def retrieve_similar(
    conn: sqlite3.Connection,
    claim: str,
    *,
    k: int = FTS_RETRIEVE_K,
    keep: int = FTS_KEEP_TOP,
) -> list[Fact]:
    """Similar ACTIVE facts for a candidate claim (Phase B partners).

    FTS5 fetches the top ``k`` by bm25 rank, then re-rank by token
    overlap (Jaccard) and keep ``keep`` — order: overlap desc, then
    oldest first. Deterministic.
    """
    tokens = claim_tokens(claim)
    if not tokens or k <= 0 or keep <= 0:
        return []
    match_terms: list[str] = []
    for token in tokens:
        for variant in _plural_variants(token):
            if variant not in match_terms:
                match_terms.append(variant)
    match = " OR ".join(f'"{term}"' for term in match_terms)
    rows = conn.execute(
        "SELECT rowid FROM facts_fts WHERE facts_fts MATCH ? "
        "ORDER BY rank LIMIT ?",
        (match, k),
    ).fetchall()
    if not rows:
        return []
    ids = [row[0] for row in rows]
    placeholders = ",".join("?" * len(ids))
    fact_rows = conn.execute(
        f"SELECT {_fact_columns(conn)} FROM facts "
        f"WHERE id IN ({placeholders}) AND status = ?",
        (*ids, STATUS_ACTIVE),
    ).fetchall()
    facts = [_row_to_fact(row) for row in fact_rows]
    scored = sorted(
        ((jaccard(tokens, claim_tokens(fact.claim)), fact) for fact in facts),
        key=lambda pair: (-pair[0], pair[1].id),
    )
    return [fact for _, fact in scored[:keep]]
