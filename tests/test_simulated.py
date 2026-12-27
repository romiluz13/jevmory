"""Simulated grades (`--offline`) are made up. They must never reach the
project's memory, and stores where older versions put them must recover."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jevmory.cli import main
from jevmory.distill.engine import run_distill
from jevmory.distill.resolve import KEEP_NEW, resolve
from jevmory.ingestion.eventlog import (
    EventLog,
    event_id,
    project_slug,
    store_path,
)
from jevmory.ingestion.models import ParsedTranscript, Statement
from jevmory.judgment.client import Usage
from jevmory.judgment.fake import FakeJev
from jevmory.memory.facts import active_facts, add_fact, add_link, get_fact, mark_ask
from jevmory.memory.schema import connect, migrate
from jevmory.recall import render_recall

SIMULATED = "2026-10-01T00:00:00Z"
REAL = "2026-10-02T00:00:00Z"
FIRST = "Always run the whole test suite before a push."
SECOND = "The gateway listens on port eight thousand here."


def real_model():
    """Any grader whose bill is not FakeJev's fixed one."""
    return FakeJev(usage=Usage(input_tokens=701, output_tokens=53))


class SimulatedTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        env = mock.patch.dict(os.environ, {"JEVMORY_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        self.project = self.home / "proj"
        self.project.mkdir()
        self.slug = project_slug(self.project)
        self.store = store_path(self.project)

    def ingest(self, *texts, session="s1"):
        with contextlib.closing(EventLog.for_project(self.project)) as log:
            log.append(ParsedTranscript(
                path="t", source="claude", session_id=session, cwd=None,
                statements=tuple(
                    Statement(n, 0, "2026-09-01T00:00:00Z", "user", text, session)
                    for n, text in enumerate(texts)
                ),
            ))

    def db(self):
        conn = connect(self.store)
        self.addCleanup(conn.close)
        migrate(conn)
        return conn

    def distill(self, client, now):
        """As every version distills: into the project's own store."""
        with contextlib.closing(connect(self.store)) as conn:
            migrate(conn)
            return run_distill(
                conn, project=self.slug, client=client, now=now,
                project_dir=str(self.project), enforce_optin=False,
            )

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main([*argv, "--project", str(self.project)])
        self.assertEqual(rc, 0, err.getvalue())
        return out.getvalue()

    def check_index(self, conn):
        with conn:  # raises when the index does not match the facts
            conn.execute(
                "INSERT INTO facts_fts (facts_fts) VALUES ('integrity-check')"
            )

    def pending(self):
        return self.db().execute(
            "SELECT COUNT(*) FROM events WHERE graded_at IS NULL"
        ).fetchone()[0]


class OfflineLeavesNoTraceTest(SimulatedTestCase):
    def dump(self):
        return tuple(self.db().iterdump())

    def test_distill(self):
        self.ingest(FIRST)
        before = self.dump()
        out = self.run_cli("distill", "--offline")
        self.assertIn("SIMULATED", out)
        self.assertIn("1 added", out)  # the pipeline did run
        self.assertIn("nothing was saved", out)
        self.assertEqual(self.dump(), before)
        self.assertFalse((self.project / "jevmory.md").exists())
        self.assertIsNone(render_recall(str(self.project)))

    def test_audit(self):
        self.ingest(FIRST)
        memory = self.project / "MEMORY.md"
        memory.write_text("- The suite runs before a push.\n", encoding="utf-8")
        before = self.dump()
        for flags in ((), ("--md",), ("--json",)):
            with self.subTest(flags):
                out = self.run_cli("audit", str(memory), "--offline", *flags)
                report = out.partition("\n")[2]  # without the banner
                self.assertIn("SIMULATED", report)
                self.assertNotIn("reproducible", report)
        self.assertEqual(self.dump(), before)

    def test_no_store_is_created(self):
        self.run_cli("distill", "--offline")
        self.assertFalse(self.store.exists())

    def test_it_is_not_recommended_as_a_way_to_stay_local(self):
        out = self.run_cli("init")
        self.assertNotIn("stay local (no API ever):  jevmory distill", out)


class StoreWithSimulatedFactsTest(SimulatedTestCase):
    """What `distill --offline` left in the store up to 0.4.0."""

    def test_facts_are_withdrawn_and_statements_wait_for_real_grading(self):
        self.ingest(FIRST, SECOND)
        self.distill(FakeJev(), SIMULATED)
        self.assertIn(FIRST, render_recall(str(self.project)))

        status = self.run_cli("status")

        self.assertIn("2 facts graded by `distill --offline`", status)
        self.assertIsNone(render_recall(str(self.project)))
        self.assertEqual(self.pending(), 2)
        conn = self.db()
        self.assertEqual(get_fact(conn, 1).status, "retired")  # kept, not deleted
        self.check_index(conn)

        report = self.distill(real_model(), REAL)
        self.assertEqual([f.claim for f in report.facts], [FIRST, SECOND])

    def test_the_session_hook_is_enough(self):
        self.ingest(FIRST)
        self.distill(FakeJev(), SIMULATED)
        self.ingest(SECOND, session="s2")  # what the hook does
        self.assertIsNone(render_recall(str(self.project)))
        self.assertEqual(self.pending(), 2)

    def test_real_facts_stay_and_lose_only_simulated_support(self):
        self.ingest(FIRST)
        self.distill(real_model(), REAL)
        self.ingest(FIRST, session="s2")
        self.distill(FakeJev(), SIMULATED)
        self.assertEqual(active_facts(self.db(), self.slug)[0].support_count, 2)
        self.run_cli("status")
        [fact] = active_facts(self.db(), self.slug)
        self.assertEqual(fact.support_count, 1)
        self.assertEqual(self.pending(), 1)

    def test_real_support_for_a_simulated_fact_is_queued_too(self):
        self.ingest(FIRST)
        self.distill(FakeJev(), SIMULATED)
        # an older version could still add to the same store
        with contextlib.closing(connect(self.store)) as conn, conn:
            conn.execute(
                "INSERT INTO events (id, project, source, session_id, role, "
                "text, created_at) VALUES (?, ?, 'claude', 's2', "
                "'user', ?, ?)",
                (event_id(FIRST, "s2"), self.slug, FIRST, REAL),
            )
        self.distill(real_model(), REAL)
        self.run_cli("status")
        self.assertEqual(self.pending(), 2)

    def test_it_happens_once(self):
        self.ingest(FIRST)
        self.distill(FakeJev(), SIMULATED)
        self.run_cli("status")
        self.distill(real_model(), REAL)
        before = tuple(self.db().iterdump())
        self.run_cli("status")
        self.assertEqual(tuple(self.db().iterdump()), before)

    def test_a_question_against_a_withdrawn_fact_can_still_be_resolved(self):
        self.ingest(FIRST)
        self.distill(FakeJev(), SIMULATED)
        conn = self.db()
        challenger = add_fact(
            conn, project=self.slug, claim="Never run the suite before a push.",
            category="convention", significance=2.0, durable_noul=0.9, now=REAL,
        )
        mark_ask(conn, challenger.id)
        add_link(conn, challenger.id, 1, "contradicts")
        self.run_cli("status")
        resolve(conn, challenger.id, KEEP_NEW)
        self.check_index(conn)
        self.assertEqual(
            [f.id for f in active_facts(conn, self.slug)], [challenger.id]
        )


if __name__ == "__main__":
    unittest.main()
