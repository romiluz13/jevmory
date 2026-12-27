"""Withdraw the made-up facts that `distill --offline` stored up to 0.4.0.

Those versions wrote FakeJev's fixed answers into the project's own store:
facts at confidence 0.80 that no model had graded, and statements marked as
graded so that no model ever would. Such a run is recognizable by its
receipts: exactly 360 tokens for every call, and 0.9 for every durability
answer. A real model does not produce both.

Withdrawing deletes nothing. The facts retire, out of recall, MCP, audits and
the next jevmory.md; support the run added to other facts is taken back; and
the statements wait again for real grading.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from jevmory.memory.facts import (
    STATUS_ACTIVE,
    STATUS_ASK,
    STATUS_RETIRED,
    _latest_said,
    _utc_now,
)

_TOKENS_PER_CALL = 360
_DURABLE = 0.9
_WITHDRAWN = "simulated_facts_withdrawn"  # key in the run's stats


def _simulated_runs(conn: sqlite3.Connection) -> list[tuple[int, str, dict]]:
    runs = []
    for run_id, started_at, stats_json in conn.execute(
        "SELECT id, started_at, stats FROM runs "
        "WHERE kind = 'distill' AND stats IS NOT NULL"
    ).fetchall():
        stats: dict[str, Any] = json.loads(stats_json)
        calls = stats.get("api_calls")
        if (
            not calls
            or stats.get("usage") != calls * _TOKENS_PER_CALL
            or _WITHDRAWN in stats
        ):
            continue
        durable = [
            json.loads(row[0]).get("noul")
            for row in conn.execute(
                "SELECT answer_json FROM judgments "
                "WHERE run_id = ? AND question_id = 'durable'",
                (run_id,),
            )
        ]
        if durable and all(value == _DURABLE for value in durable):
            runs.append((run_id, started_at, stats))
    return runs


def withdraw_simulated(conn: sqlite3.Connection) -> None:
    """Undo every simulated distill in a store open for writing, once."""
    if not _simulated_runs(conn):
        return
    now = _utc_now()
    with conn:
        # hooks open stores concurrently: take the write lock, look again
        conn.execute("BEGIN IMMEDIATE")
        for run_id, started_at, stats in _simulated_runs(conn):
            # a run stamps its own start on all it writes
            graded = {
                row[0]
                for row in conn.execute(
                    "SELECT id FROM events WHERE graded_at = ?", (started_at,)
                )
            }
            requeue = set(graded)
            withdrawn = 0
            for fact_id, created_at, status, sources_json in conn.execute(
                "SELECT id, created_at, status, source_event_ids FROM facts"
            ).fetchall():
                sources = json.loads(sources_json)
                if created_at == started_at:
                    if status not in (STATUS_ACTIVE, STATUS_ASK):
                        continue
                    requeue.update(sources)
                    withdrawn += 1
                    conn.execute(
                        "INSERT INTO facts_fts (facts_fts, rowid, claim) "
                        "SELECT 'delete', id, claim FROM facts WHERE id = ?",
                        (fact_id,),
                    )
                    conn.execute(
                        "UPDATE facts SET status = ?, updated_at = ? "
                        "WHERE id = ?",
                        (STATUS_RETIRED, now, fact_id),
                    )
                    continue
                kept = [event for event in sources if event not in graded]
                if kept and kept != sources:
                    conn.execute(
                        "UPDATE facts SET source_event_ids = ?, "
                        "support_count = ?, said_at = ?, updated_at = ? "
                        "WHERE id = ?",
                        (json.dumps(kept), len(kept), _latest_said(conn, kept),
                         now, fact_id),
                    )
            conn.executemany(
                "UPDATE events SET graded_at = NULL WHERE id = ?",
                [(event,) for event in requeue],
            )
            conn.execute(
                "UPDATE runs SET stats = ? WHERE id = ?",
                (json.dumps({**stats, _WITHDRAWN: withdrawn}), run_id),
            )


def withdrawn_count(conn: sqlite3.Connection, project: str) -> int:
    """How many simulated facts were withdrawn from this project."""
    return sum(
        json.loads(row[0]).get(_WITHDRAWN, 0)
        for row in conn.execute(
            "SELECT stats FROM runs WHERE project = ? AND stats IS NOT NULL",
            (project,),
        )
    )
