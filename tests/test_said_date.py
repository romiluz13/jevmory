"""Issue #1: "said" is when the statement was said, not when it was imported.

Driven through the public surfaces (CLI verbs and MCP tools) over the
demo transcript, whose statements are stamped 2026-09-18.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from jevmory.cli import main
from jevmory.ingestion.eventlog import store_path
from jevmory.judgment.client import Usage
from jevmory.judgment.fake import FakeJev
from jevmory.mcp import tool_fact, tool_recall
from jevmory.memory import facts
from jevmory.memory.facts import bump_support
from jevmory.memory.schema import column_exists, connect, migrate

DEMO = Path(__file__).resolve().parent.parent / "demo" / "transcript.jsonl"
SAID = "2026-09-18"


class Today(datetime):
    """A fixed clock: the stale badge and the year depend on today."""

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 1, tzinfo=timezone.utc)


class SaidDateTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        previous = os.environ.get("JEVMORY_HOME")
        os.environ["JEVMORY_HOME"] = tmp.name
        self.addCleanup(self._restore_home, previous)
        self.project = Path(tmp.name) / "proj"
        self.project.mkdir()

    def _restore_home(self, previous):
        if previous is None:
            os.environ.pop("JEVMORY_HOME", None)
        else:
            os.environ["JEVMORY_HOME"] = previous

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main([*argv, "--project", str(self.project)])
        self.assertEqual(code, 0, out.getvalue())
        return out.getvalue()

    def grade(self):
        """`jevmory distill` with a stand-in for the live client. Its bill
        differs from FakeJev's own, which marks a simulated run."""
        client = FakeJev(usage=Usage(input_tokens=701, output_tokens=53))
        self.run_cli("init", "--enable-grading")
        with mock.patch("jevmory.cli._live_client", return_value=(client, "")):
            self.run_cli("distill")

    def import_demo(self):
        self.run_cli("ingest", "--transcript", str(DEMO))
        self.grade()

    def memory_file(self):
        return (self.project / "jevmory.md").read_text(encoding="utf-8")

    def db(self):
        conn = connect(store_path(str(self.project)))
        self.addCleanup(conn.close)
        return conn

    def make_store_old(self):
        """The store as the previous jevmory left it: no said_at column."""
        with contextlib.closing(connect(store_path(str(self.project)))) as conn:
            conn.execute("ALTER TABLE facts DROP COLUMN said_at")
            conn.commit()

    def said_dates(self, text):
        return set(re.findall(r"said (\d{4}-\d{2}-\d{2})", text))


class ImportedTranscriptTest(SaidDateTestCase):
    def test_recall_shows_the_transcript_date(self):
        self.import_demo()
        self.assertEqual(self.said_dates(self.run_cli("recall")), {SAID})

    def test_mcp_recall_and_fact_show_the_transcript_date(self):
        self.import_demo()
        args = {"project": str(self.project)}
        recalled = tool_recall({**args, "query": "npm"})
        self.assertEqual(self.said_dates(recalled), {SAID})
        self.assertEqual(self.said_dates(tool_fact({**args, "id": 1})), {SAID})

    def test_memory_file_shows_the_date_and_the_stale_badge(self):
        with mock.patch("jevmory.cli.datetime", Today):
            self.import_demo()
        md = self.memory_file()
        self.assertIn("said Sep 18 · stale", md)

    def test_later_support_moves_the_said_date_forward(self):
        self.import_demo()
        conn = self.db()
        conn.execute(
            "INSERT INTO events (id, project, source, ts, text, created_at) "
            "VALUES ('later', 'p', 'claude', "
            "'2026-10-02T23:30:00.000-02:00', 'again', '2026-12-01T00:00:00Z')"
        )
        fact = bump_support(conn, 1, source_event_id="later")
        self.assertEqual(fact.said_at, "2026-10-03T01:30:00Z")


class OlderStoreTest(SaidDateTestCase):
    def test_recall_reads_an_old_store_without_changing_it(self):
        self.import_demo()
        self.make_store_old()
        recalled = self.run_cli("recall")
        self.assertIn("recorded ", recalled)
        self.assertEqual(self.said_dates(recalled), set())
        tool_recall({"project": str(self.project), "query": "npm"})
        self.assertFalse(column_exists(self.db(), "facts", "said_at"))

    def test_upgrade_keeps_the_version_older_installs_accept(self):
        self.import_demo()
        self.make_store_old()
        self.assertEqual(migrate(self.db()), 3)

    def test_processes_upgrading_together_all_succeed(self):
        self.import_demo()
        path = store_path(str(self.project))
        errors = []

        def upgrade(barrier):
            conn = connect(path)
            try:
                barrier.wait()
                migrate(conn)
            except Exception as exc:  # noqa: BLE001 - collected for assert
                errors.append(exc)
            finally:
                conn.close()

        for _ in range(40):
            self.make_store_old()
            barrier = threading.Barrier(6)
            threads = [
                threading.Thread(target=upgrade, args=(barrier,))
                for _ in range(6)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(errors, [])


class BackfillTest(SaidDateTestCase):
    def setUp(self):
        super().setUp()
        self.import_demo()
        self.make_store_old()

    def rows(self):
        """Every column that existed before this change, for every fact."""
        return self.db().execute(
            "SELECT id, project, claim, context, category, significance, "
            "confidence, status, source_event_ids, support_count, "
            "ask_seen_count, created_at, updated_at, last_supported_at, "
            "verified_at FROM facts ORDER BY id"
        ).fetchall()

    def test_dry_run_lists_the_dates_and_writes_nothing(self):
        before = self.rows()
        out = self.run_cli("backfill", "--dry-run")
        self.assertEqual(self.said_dates(out), {SAID})
        self.assertIn("6 facts would get a said date; nothing written", out)
        self.assertEqual(self.rows(), before)
        self.assertFalse(column_exists(self.db(), "facts", "said_at"))

    def test_backfill_adds_said_dates_and_changes_nothing_else(self):
        before = self.rows()
        out = self.run_cli("backfill")
        self.assertIn("6 facts got a said date", out)
        self.assertEqual(self.rows(), before)
        self.assertEqual(self.said_dates(self.run_cli("recall")), {SAID})
        self.assertIn("0 facts got a said date", self.run_cli("backfill"))

    def said_at(self, fact_id=1):
        row = self.db().execute(
            "SELECT said_at FROM facts WHERE id = ?", (fact_id,)
        ).fetchone()
        return row[0]

    def support_from_an_older_install(self, ts):
        """What the previous release writes: a new source event, no said_at."""
        conn = self.db()
        with conn:
            conn.execute(
                "INSERT INTO events (id, project, source, ts, text, created_at) "
                "VALUES ('old', 'p', 'claude', ?, 'again', ?)",
                (ts, ts),
            )
            conn.execute(
                "UPDATE facts SET source_event_ids = "
                "json_insert(source_event_ids, '$[#]', 'old') WHERE id = 1"
            )

    def test_backfill_catches_up_after_an_older_install_added_support(self):
        self.run_cli("backfill")
        self.support_from_an_older_install("2026-11-20T08:00:00Z")
        self.assertIn("jevmory backfill --dry-run", self.run_cli("status"))
        out = self.run_cli("backfill", "--dry-run")
        self.assertIn("fact 1: said 2026-11-20 (now shows said 2026-09-18)", out)
        self.assertEqual(self.said_at(), "2026-09-18T10:00:01Z")
        self.run_cli("backfill")
        self.assertEqual(self.said_at(), "2026-11-20T08:00:00Z")

    def test_backfill_never_moves_a_date_back(self):
        self.run_cli("backfill")
        conn = self.db()
        with conn:
            conn.execute(
                "UPDATE facts SET said_at = '2026-11-20T08:00:00Z' WHERE id = 1"
            )
        self.run_cli("backfill")
        self.assertEqual(self.said_at(), "2026-11-20T08:00:00Z")

    def test_dry_run_shows_the_date_recall_shows_today(self):
        conn = self.db()
        with conn:
            conn.execute(
                "UPDATE facts SET last_supported_at = '2026-11-20T08:00:00Z' "
                "WHERE id = 1"
            )
        out = self.run_cli("backfill", "--dry-run")
        self.assertIn("(now shows recorded 2026-11-20)", out)
        # once written, that date is no longer what recall shows
        self.assertIn("(was recorded 2026-11-20)", self.run_cli("backfill"))

    def test_nothing_can_write_between_backfill_reading_and_writing(self):
        other = sqlite3.connect(store_path(str(self.project)), timeout=0)
        self.addCleanup(other.close)
        seen = set()
        latest_said = facts._latest_said

        def probe(conn, event_ids):
            try:
                other.execute("BEGIN IMMEDIATE")
                other.rollback()
                seen.add("writable")
            except sqlite3.OperationalError:
                seen.add("locked")
            return latest_said(conn, event_ids)

        with mock.patch.object(facts, "_latest_said", probe):
            self.run_cli("backfill")
        self.assertEqual(seen, {"locked"})

    def test_status_reports_something_to_backfill_without_writing_it(self):
        self.assertIn("jevmory backfill --dry-run", self.run_cli("status"))
        self.assertIsNone(self.said_at())
        self.run_cli("backfill")
        self.assertNotIn("backfill", self.run_cli("status"))


class BackfillWithoutStoreTest(SaidDateTestCase):
    def test_no_store_means_nothing_to_do_and_nothing_created(self):
        out = self.run_cli("backfill", "--dry-run")
        self.assertIn("nothing to backfill", out)
        self.assertFalse(store_path(str(self.project)).exists())


if __name__ == "__main__":
    unittest.main()
