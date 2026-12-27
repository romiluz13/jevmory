"""What leaves the store: the request body the client really sends, and
the memory text handed to an agent (recall, MCP). Every sample secret is
assembled at runtime and planted RAW in the store, the way a version with
narrower redaction patterns would have left it there.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jevmory.audit.engine import run_audit
from jevmory.distill.engine import run_distill
from jevmory.distill.writer import render_jevmory
from jevmory.ingestion.eventlog import event_id, project_slug, store_path
from jevmory.judgment.client import JevClient
from jevmory.judgment.fake import FakeJev
from jevmory.judgment.questions import Question
from jevmory.mcp import dispatch
from jevmory.memory.facts import active_facts, retire, retrieve_similar
from jevmory.memory.schema import connect, migrate
from jevmory.recall import render_recall
from jevmory.thresholds import CHUNK_MAX_CHARS

NOW = "2026-09-19T02:00:00Z"
SECRET = "Zq9" + "exampleValue7"
ASSIGNMENT = "DB_PASSWORD=" + SECRET


class RecordingTransport:
    """Keeps each request body; answers through FakeJev's valid shapes."""

    def __init__(self):
        self.bodies: list[dict] = []

    def __call__(self, url, headers, body, timeout):
        payload = json.loads(body)
        self.bodies.append(payload)
        fake = FakeJev()
        answers = {}
        for qid, wire in payload["questions"].items():
            question = Question(id=qid, **wire)
            answers[qid] = (
                fake._normal(qid, question)
            )
        return json.dumps({
            "answers": answers, "model": "jev-latest",
            "usage": {"input_tokens": 10, "output_tokens": 1},
        }).encode()


class EgressTestCase(unittest.TestCase):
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
        self.conn = connect(store_path(self.project))
        self.addCleanup(self.conn.close)
        migrate(self.conn)
        self.transport = RecordingTransport()
        self.client = JevClient("test-key", transport=self.transport)

    def add_event(self, text, n=0):
        with self.conn:
            self.conn.execute(
                "INSERT INTO events (id, project, source, session_id, ts, "
                "role, text, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (event_id(text, f"s{n}"), self.slug, "claude", f"s{n}",
                 "2026-09-01T00:00:00Z", "user", text, NOW),
            )

    def add_raw_fact(self, claim, context=None):
        with self.conn:
            fact_id = self.conn.execute(
                "INSERT INTO facts (project, claim, context, category, "
                "significance, confidence, source_event_ids, created_at, "
                "updated_at) VALUES (?,?,?,'convention',2.0,0.8,'[]',?,?)",
                (self.slug, claim, context, NOW, NOW),
            ).lastrowid
            self.conn.execute(
                "INSERT INTO facts_fts (rowid, claim) VALUES (?, ?)",
                (fact_id, claim),
            )
        return fact_id

    def audit(self, text):
        return run_audit(
            text, self.conn, project=self.slug, client=self.client, now=NOW,
            project_context={"name": "proj"},
        )

    def sent(self):
        self.assertTrue(self.transport.bodies, "nothing was sent")
        return json.dumps(self.transport.bodies)


class ModelRequestTest(EgressTestCase):
    def test_audit_redacts_the_memory_file(self):
        self.audit(
            f"# Notes {ASSIGNMENT}\n\n"
            f"- start it with {ASSIGNMENT}\n"
            f"- **password**: {SECRET}\n"
            f"- connect to mongodb+srv://app:{SECRET}@c.example.net/x\n"
        )
        self.assertNotIn(SECRET, self.sent())
        self.assertIn("[redacted:credential]", self.sent())

    def test_audit_redacts_a_key_block_spread_over_lines(self):
        key = ("-----BEGIN " + "PRIVATE KEY-----\nMIIFakeBody\nshortTail\n"
               "-----END " + "PRIVATE KEY-----")
        report = self.audit(f"- first claim\n\n{key}\n\n- last claim\n")
        self.assertNotIn("MIIFakeBody", self.sent())
        self.assertNotIn("shortTail", self.sent())
        # receipts still point at the lines of the real file
        self.assertEqual([v.line.number for v in report.lines], [1, 3, 8])

    def test_audit_redacts_evidence_stored_by_an_older_version(self):
        self.add_event(f"Export {ASSIGNMENT} before the tests.")
        self.add_raw_fact(f"The worker needs {ASSIGNMENT} to start.")
        self.audit("- the worker needs a password\n")
        self.assertNotIn(SECRET, self.sent())

    def test_audit_sends_short_quotes_not_whole_statements(self):
        self.add_event("The deploy story goes on. " * 200)
        self.audit("- deploys are told as stories\n")
        evidence = self.transport.bodies[0]["state"]["evidence"]
        self.assertEqual(len(evidence["statements"]), 1)
        for quote in evidence["statements"]:
            self.assertLessEqual(len(quote["text"]), CHUNK_MAX_CHARS)

    def test_distill_redacts_candidates_context_and_remembered_facts(self):
        self.add_event(f"Before anything else, export {ASSIGNMENT} here.")
        self.add_event("Always start the worker before the API in this repo.")
        self.add_raw_fact(f"Start the worker with {ASSIGNMENT} in this repo.")
        with mock.patch("jevmory.distill.engine.PAIR_SIGNIFICANCE_GATE", 0):
            run_distill(
                self.conn, project=self.slug, client=self.client,
                project_dir=str(self.project), enforce_optin=False, now=NOW,
            )
        self.assertEqual(len(self.transport.bodies), 2)  # grade, then pair
        self.assertNotIn(SECRET, self.sent())

    def test_client_is_the_last_gate_whoever_calls_it(self):
        self.client.ask(
            {"id": "a" * 64, "nested": [{"text": ASSIGNMENT}], ASSIGNMENT: 1},
            {"q": Question(
                id="q", type="noul", instructions="Is it?",
                criteria={"true": "yes", "false": "no"},
            )},
        )
        self.assertNotIn(SECRET, self.sent())
        # ids are hashes jevmory made, not text: they stay usable
        self.assertEqual(self.transport.bodies[0]["state"]["id"], "a" * 64)


class AgentContextTest(EgressTestCase):
    """Recall and MCP feed the agent's own model: the same rule applies."""

    def setUp(self):
        super().setUp()
        self.fact_id = self.add_raw_fact(
            f"The worker needs {ASSIGNMENT} to start.",
            context=f"[user] try {ASSIGNMENT}",
        )

    def test_session_start_recall(self):
        self.assertNotIn(SECRET, render_recall(str(self.project)))

    def test_mcp_tools(self):
        for name, arguments in (
            ("recall", {"query": "worker"}), ("fact", {"id": self.fact_id}),
        ):
            with self.subTest(name):
                result = dispatch("tools/call", {
                    "name": name,
                    "arguments": {**arguments, "project": str(self.project)},
                })
                text = result["content"][0]["text"]
                self.assertIn("The worker needs", text)
                self.assertNotIn(SECRET, text)

    def test_memory_file(self):
        text = render_jevmory(active_facts(self.conn, self.slug))
        self.assertIn("The worker needs", text)
        self.assertNotIn(SECRET, text)

    def test_retiring_such_a_fact_keeps_the_search_index_sound(self):
        # The index holds the claim as stored; removing it with the
        # redacted text would corrupt it.
        retire(self.conn, self.fact_id)
        self.assertEqual(retrieve_similar(self.conn, "worker"), [])
        self.conn.execute(
            "INSERT INTO facts_fts (facts_fts) VALUES ('integrity-check')"
        )
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM facts_fts WHERE facts_fts MATCH 'exampleValue7'"
            " OR facts_fts MATCH 'password'"
        ).fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
