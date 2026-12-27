"""CLI integration tests (M6): every verb, offline, against tmp stores.

`main(argv, stdin_text)` is driven in-process with JEVMORY_HOME
redirected to a temp dir, so nothing touches the real home and no
test ever needs the network: live paths are exercised only up to
their gates (marker, key), which fail before any request is made.

The one part of the CLI that writes OUTSIDE jevmory state —
`install --yes` patching ~/.claude/settings.json or ~/.codex/config.toml
— is tested at the function level with the target paths patched to
temp files; the real agent configs are never touched.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jevmory.cli import (
    _patch_claude_settings,
    main,
)
from jevmory.distill.writer import SENTINEL_CORE
from jevmory.ingestion.eventlog import project_slug, store_path
from jevmory.memory.facts import add_fact, add_link, mark_ask
from jevmory.memory.schema import connect, migrate

CLAUDE_SID = "00000000-0000-4000-8000-0000000000c1"
CODEX_SID = "11111111-0000-4000-8000-0000000000d1"
DROID_SID = "22222222-0000-4000-8000-0000000000e1"


def write_claude_transcript(path: Path, cwd: str | None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"type": "mode", "mode": "normal", "sessionId": CLAUDE_SID})
        + "\n"
        + json.dumps(
            {
                "type": "user",
                "sessionId": CLAUDE_SID,
                "cwd": cwd,
                "timestamp": "2026-09-01T19:41:02.101Z",
                "promptSource": "typed",
                "origin": {"kind": "human"},
                "message": {
                    "role": "user",
                    "content": (
                        "Always run the full test suite before pushing "
                        "in this repo."
                    ),
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def write_droid_transcript(path: Path, cwd: str | None) -> Path:
    # Minimal real-shape droid session: flat session_start + one user
    # text message (hooks/machine injections tested in the parser suite).
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "type": "session_start",
                "id": DROID_SID,
                "title": "session",
                "owner": "dev",
                "version": 2,
                "cwd": cwd,
                "hostId": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "message",
                "id": "33333333-0000-4000-8000-000000000001",
                "timestamp": "2026-09-20T10:00:01.000Z",
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "Never push directly to main in this repo.",
                        }
                    ],
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return path


class CliTest(unittest.TestCase):
    """End-to-end verb tests: in-process main(), tmp home, offline."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.project = self.home / "proj"
        self.project.mkdir()
        self.slug = project_slug(str(self.project))
        self.store = store_path(self.project, home=self.home)
        self.transcript = write_claude_transcript(
            self.home / "t" / "session.jsonl", str(self.project)
        )
        # Redirect every jevmory state path into the tmp home, and keep
        # the live API gate deterministically closed unless a test opens it.
        self._env = {
            name: os.environ.get(name)
            for name in ("JEVMORY_HOME", "TYPESAFE_API_KEY")
        }
        os.environ["JEVMORY_HOME"] = str(self.home)
        os.environ.pop("TYPESAFE_API_KEY", None)

    def tearDown(self):
        for name, value in self._env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self._tmp.cleanup()

    def run_cli(self, argv: list[str], stdin_text: str | None = None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main(argv, stdin_text=stdin_text)
        return rc, out.getvalue(), err.getvalue()

    def store_conn(self):
        conn = connect(self.store)
        migrate(conn)
        return conn

    def events_count(self) -> int:
        conn = self.store_conn()
        try:
            return conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        finally:
            conn.close()

    def facts_with_status(self, status: str) -> list[int]:
        conn = self.store_conn()
        try:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT id FROM facts WHERE status = ? ORDER BY id",
                    (status,),
                )
            ]
        finally:
            conn.close()

    # --- init ------------------------------------------------------------------

    def test_init_prints_paths_and_writes_nothing(self):
        rc, out, err = self.run_cli(["init", "--project", str(self.project)])
        self.assertEqual(rc, 0)
        self.assertIn(str(self.store), out)
        self.assertIn("grading:  off", out)
        self.assertIn("jevmory init --enable-grading", out)
        self.assertFalse(self.store.exists())  # prints only

    def test_init_enable_grading_creates_the_marker(self):
        rc, out, err = self.run_cli(
            ["init", "--enable-grading", "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        self.assertIn("marker:   ", out)
        self.assertIn("(created)", out)
        marker = self.home / ".jevmory" / "projects" / f"{self.slug}.optin"
        self.assertTrue(marker.exists())
        # a second init now reports the marker it finds
        rc, out, err = self.run_cli(["init", "--project", str(self.project)])
        self.assertEqual(rc, 0)
        self.assertIn("grading:  ENABLED (marker present)", out)

    # --- ingest ----------------------------------------------------------------

    def test_ingest_transcript_with_project_flag(self):
        rc, out, err = self.run_cli(
            ["ingest", "--transcript", str(self.transcript),
             "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        self.assertIn("source:      claude", out)
        self.assertIn("inserted:    1", out)
        self.assertEqual(self.events_count(), 1)

    def test_ingest_transcript_attributes_from_its_own_cwd(self):
        # No --project: attribution follows the session's own cwd (the
        # same store either way, but by attribution, not by accident).
        rc, out, err = self.run_cli(
            ["ingest", "--transcript", str(self.transcript)]
        )
        self.assertEqual(rc, 0)
        self.assertEqual(self.events_count(), 1)
        self.assertIn(f"project:     {self.project}", out)

    def test_ingest_is_idempotent(self):
        argv = ["ingest", "--transcript", str(self.transcript),
                "--project", str(self.project)]
        self.run_cli(argv)
        rc, out, err = self.run_cli(argv)
        self.assertEqual(rc, 0)
        self.assertIn("inserted:    0", out)
        self.assertIn("duplicates skipped: 1", out)
        self.assertEqual(self.events_count(), 1)

    def test_ingest_missing_transcript_fails_cleanly(self):
        rc, out, err = self.run_cli(
            ["ingest", "--transcript", str(self.home / "gone.jsonl"),
             "--project", str(self.project)]
        )
        self.assertEqual(rc, 1)
        self.assertIn("transcript not found", err)

    def test_ingest_without_a_target_fails_cleanly(self):
        rc, out, err = self.run_cli(["ingest", "--project", str(self.project)])
        self.assertEqual(rc, 1)
        self.assertIn("nothing to ingest", err)

    def test_ingest_cwdless_transcript_needs_project(self):
        cwdless = write_claude_transcript(self.home / "t" / "no-cwd.jsonl", None)
        rc, out, err = self.run_cli(["ingest", "--transcript", str(cwdless)])
        self.assertEqual(rc, 1)
        self.assertIn("pass --project DIR", err)

    def test_ingest_scan_discovers_and_ingests(self):
        # The transcript embeds the RESOLVED project path (scan matches
        # the realpath spelling; /var vs /private/var on macOS).
        scanned = write_claude_transcript(
            self.home / ".claude" / "projects" / "p" / f"{CLAUDE_SID}.jsonl",
            str(self.project.resolve()),
        )
        rc, out, err = self.run_cli(
            ["ingest", "--scan", "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        self.assertIn(str(scanned), out)
        self.assertIn("transcripts: 1", out)
        self.assertIn("inserted: 1", out)
        self.assertEqual(self.events_count(), 1)

    def _scan_after_session_in(self, cwd, *, project=None, name="other"):
        write_claude_transcript(
            self.home / ".claude" / "projects" / "p" / f"{name}.jsonl",
            str(cwd),
        )
        rc, out, err = self.run_cli(
            ["ingest", "--scan", "--project", str(project or self.project)]
        )
        self.assertEqual(rc, 0)
        return out

    def test_ingest_scan_leaves_a_folder_with_a_longer_name_alone(self):
        other = self.home / "proj-secret-client"
        other.mkdir()
        self._scan_after_session_in(other.resolve())
        self.assertEqual(self.events_count(), 0)

    def test_ingest_scan_leaves_a_session_that_mentions_the_project(self):
        path = write_claude_transcript(
            self.home / ".claude" / "projects" / "p" / "mention.jsonl",
            str(self.home / "elsewhere"),
        )
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "type": "assistant", "sessionId": CLAUDE_SID,
                "cwd": str(self.project.resolve()),
                "message": {"role": "assistant", "content": [
                    {"type": "text", "text": "Now looking at the project."}]},
            }) + "\n")
        rc, out, err = self.run_cli(
            ["ingest", "--scan", "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        self.assertEqual(self.events_count(), 0)
        self.assertIn("skip", out)

    def test_ingest_scan_includes_subfolders_of_the_same_repository(self):
        (self.project / ".git").mkdir()
        inner = self.project / "packages" / "api"
        inner.mkdir(parents=True)
        self._scan_after_session_in(inner.resolve())
        self.assertEqual(self.events_count(), 1)

    def test_ingest_scan_skips_another_repository_inside_the_folder(self):
        # ~/dev is itself a repository here, and holds a client's.
        (self.project / ".git").mkdir()
        client = self.project / "client"
        (client / ".git").mkdir(parents=True)
        self._scan_after_session_in((client).resolve())
        self.assertEqual(self.events_count(), 0)

    def test_ingest_scan_of_a_plain_folder_takes_only_that_folder(self):
        # No repository says that ~/dev/client belongs to ~/dev.
        client = self.project / "client"
        client.mkdir()
        out = self._scan_after_session_in(client.resolve())
        self.assertEqual(self.events_count(), 0)
        self.assertIn(str(client.resolve()), out)  # skipped, and said so

    def test_ingest_scan_follows_symlinks(self):
        link = self.home / "link"
        link.symlink_to(self.project, target_is_directory=True)
        self._scan_after_session_in(link)
        self.assertEqual(self.events_count(), 1)

    def test_ingest_scan_treats_case_as_the_disk_does(self):
        other_case = self.home / "PROJ"
        same_folder = other_case.exists()  # true on a default Mac disk
        self._scan_after_session_in(self.home.resolve() / "PROJ")
        self.assertEqual(self.events_count(), 1 if same_folder else 0)

    def test_ingest_droid_transcript_with_agent_flag(self):
        # --agent droid skips source detection; the sniff (session_start
        # first line) would also find it, but the flag is the guarantee.
        droid = write_droid_transcript(
            self.home / "t" / "droid-session.jsonl", str(self.project)
        )
        rc, out, err = self.run_cli(
            ["ingest", "--transcript", str(droid),
             "--agent", "droid", "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        self.assertIn("source:      droid", out)
        self.assertIn("inserted:    1", out)
        self.assertEqual(self.events_count(), 1)

    def test_ingest_scan_discovers_droid_transcript(self):
        # Third root: ~/.factory/sessions/<dir-slug>/<uuid>.jsonl.
        write_droid_transcript(
            self.home / ".factory" / "sessions" / "-home-dev-proj" / f"{DROID_SID}.jsonl",
            str(self.project.resolve()),
        )
        rc, out, err = self.run_cli(
            ["ingest", "--scan", "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        self.assertIn("droid ", out)
        self.assertIn("transcripts: 1", out)
        self.assertIn("inserted: 1", out)
        self.assertEqual(self.events_count(), 1)

    def test_ingest_scan_is_idempotent(self):
        write_claude_transcript(
            self.home / ".claude" / "projects" / "p" / f"{CLAUDE_SID}.jsonl",
            str(self.project.resolve()),
        )
        argv = ["ingest", "--scan", "--project", str(self.project)]
        self.run_cli(argv)
        rc, out, err = self.run_cli(argv)
        self.assertEqual(rc, 0)
        self.assertIn("inserted: 0", out)
        self.assertIn("duplicates: 1", out)
        self.assertEqual(self.events_count(), 1)

    def test_ingest_scan_empty_project_is_zero_not_error(self):
        rc, out, err = self.run_cli(
            ["ingest", "--scan", "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        self.assertIn("no transcripts found", out)

    # --- ingest --test (writes nothing) ---------------------------------------

    def test_ingest_test_verifies_payload_and_writes_nothing(self):
        payload = json.dumps(
            {"transcript_path": str(self.transcript), "cwd": str(self.project)}
        )
        rc, out, err = self.run_cli(["ingest", "--test"], stdin_text=payload)
        self.assertEqual(rc, 0)
        self.assertIn("payload: OK (JSON object)", out)
        self.assertIn("transcript: OK (claude)", out)
        self.assertIn("writes:      none", out)
        self.assertIsNone(next(self.home.rglob(".jevmory"), None))

    def test_ingest_test_rejects_non_json_stdin(self):
        rc, out, err = self.run_cli(["ingest", "--test"], stdin_text="junk")
        self.assertEqual(rc, 1)
        self.assertIn("not a JSON object", err)

    def test_ingest_test_flags_missing_transcript_file(self):
        payload = json.dumps(
            {"transcript_path": str(self.home / "gone.jsonl"),
             "cwd": str(self.project)}
        )
        rc, out, err = self.run_cli(["ingest", "--test"], stdin_text=payload)
        self.assertEqual(rc, 1)
        self.assertIn("does not exist", err)

    def test_ingest_test_with_transcript_flag(self):
        rc, out, err = self.run_cli(
            ["ingest", "--test", "--transcript", str(self.transcript)]
        )
        self.assertEqual(rc, 0)
        self.assertIn("transcript: OK (claude)", out)
        self.assertIsNone(next(self.home.rglob(".jevmory"), None))

    # --- distill -----------------------------------------------------------------

    def _ingested(self):
        self.run_cli(
            ["ingest", "--transcript", str(self.transcript),
             "--project", str(self.project)]
        )

    def test_distill_missing_project_fails_before_opening_store(self):
        missing = self.home / "missing"
        for flags in (["--offline"], []):
            with self.subTest(flags=flags):
                rc, out, err = self.run_cli(
                    ["distill", *flags, "--project", str(missing)]
                )
                self.assertEqual(rc, 1)
                self.assertIn(f"project dir {missing.resolve()} does not exist", err)
                self.assertFalse(missing.exists())
                self.assertFalse(store_path(missing).exists())

    def test_distill_offline_runs_the_whole_pipeline(self):
        self._ingested()
        rc, out, err = self.run_cli(
            ["distill", "--offline", "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        self.assertIn("offline: simulated grading", out)
        self.assertIn("events:       1 graded", out)
        self.assertIn("candidates:   1 groups", out)
        self.assertIn("facts:        1 added", out)
        self.assertEqual(self.facts_with_status("active"), [1])
        artifact = self.project / "jevmory.md"
        self.assertTrue(artifact.exists())
        self.assertIn(SENTINEL_CORE, artifact.read_text(encoding="utf-8"))

    def test_distill_offline_is_idempotent_and_reports_empty_queue(self):
        self._ingested()
        self.run_cli(["distill", "--offline", "--project", str(self.project)])
        rc, out, err = self.run_cli(
            ["distill", "--offline", "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        self.assertIn("nothing to grade", out)
        self.assertEqual(self.facts_with_status("active"), [1])  # no duplicates

    def test_distill_live_without_marker_fails_with_the_hint(self):
        # The privacy gate fires BEFORE anything is sent: no marker, no
        # egress, no matter that a key exists.
        os.environ["TYPESAFE_API_KEY"] = "test-key-not-a-real-secret"
        self._ingested()
        rc, out, err = self.run_cli(["distill", "--project", str(self.project)])
        self.assertEqual(rc, 1)
        self.assertIn("grading is off for this project", err)
        self.assertIn("jevmory init --enable-grading", err)
        self.assertEqual(self.facts_with_status("active"), [])

    def test_distill_live_with_marker_but_no_key_fails_with_the_hint(self):
        self.run_cli(["init", "--enable-grading", "--project", str(self.project)])
        self._ingested()
        rc, out, err = self.run_cli(["distill", "--project", str(self.project)])
        self.assertEqual(rc, 1)
        self.assertIn("$TYPESAFE_API_KEY is not set", err)
        self.assertEqual(self.facts_with_status("active"), [])

    def test_distill_refuses_a_foreign_jevmory_without_force(self):
        self._ingested()
        artifact = self.project / "jevmory.md"
        artifact.write_text("# my personal notes, not jevmory's\n", encoding="utf-8")
        rc, out, err = self.run_cli(
            ["distill", "--offline", "--project", str(self.project)]
        )
        self.assertEqual(rc, 1)
        self.assertIn("sentinel", err)
        self.assertIn("pass --force", err)
        self.assertIn("# my personal notes", artifact.read_text(encoding="utf-8"))
        # --force is the explicit overwrite
        rc, out, err = self.run_cli(
            ["distill", "--offline", "--force", "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        self.assertIn(SENTINEL_CORE, artifact.read_text(encoding="utf-8"))

    # --- resolve ---------------------------------------------------------------

    def _make_ask(self) -> int:
        """Seed a real ask (challenger + incumbent + contradicts edge)."""
        conn = self.store_conn()
        try:
            incumbent = add_fact(
                conn, project=self.slug, claim="always deploy on fridays",
                category="convention", significance=2.0, durable_noul=0.9,
            )
            challenger = add_fact(
                conn, project=self.slug, claim="we never deploy on fridays anymore",
                category="convention", significance=2.0, durable_noul=0.85,
            )
            mark_ask(conn, challenger.id)
            add_link(conn, challenger.id, incumbent.id, "contradicts")
            return challenger.id
        finally:
            conn.close()

    def test_resolve_keep_new_via_cli(self):
        ask_id = self._make_ask()
        rc, out, err = self.run_cli(
            ["resolve", str(ask_id), "--keep-new", "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        self.assertIn(f"ask {ask_id}: kept", out)
        self.assertEqual(self.facts_with_status("active"), [ask_id])
        self.assertEqual(self.facts_with_status("superseded"), [1])

    def test_resolve_keep_old_via_cli(self):
        ask_id = self._make_ask()
        rc, out, err = self.run_cli(
            ["resolve", str(ask_id), "--keep-old", "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        self.assertIn(f"ask {ask_id}: resolved keep-old", out)
        self.assertEqual(self.facts_with_status("retired"), [ask_id])
        self.assertEqual(self.facts_with_status("active"), [1])

    def test_resolve_needs_exactly_one_choice(self):
        ask_id = self._make_ask()
        rc, out, err = self.run_cli(
            ["resolve", str(ask_id), "--project", str(self.project)]
        )
        self.assertEqual(rc, 1)
        self.assertIn("pick exactly one", err)
        # both flags: argparse's mutually-exclusive group exits 2
        with self.assertRaises(SystemExit) as ctx:
            self.run_cli(
                ["resolve", str(ask_id), "--keep-new", "--keep-old",
                 "--project", str(self.project)]
            )
        self.assertEqual(ctx.exception.code, 2)

    def test_resolve_unknown_fact_fails_cleanly(self):
        rc, out, err = self.run_cli(
            ["resolve", "999", "--keep-new", "--project", str(self.project)]
        )
        self.assertEqual(rc, 1)
        self.assertTrue(err.strip())

    # --- status ----------------------------------------------------------------

    def test_status_before_any_store(self):
        rc, out, err = self.run_cli(["status", "--project", str(self.project)])
        self.assertEqual(rc, 0)
        self.assertIn("events:       none yet (no store)", out)
        self.assertIn("first step:   jevmory ingest --scan", out)
        self.assertIn("grading is off for this project", out)

    def test_status_reports_store_runs_and_asks(self):
        self._ingested()
        self.run_cli(["distill", "--offline", "--project", str(self.project)])
        ask_id = self._make_ask()
        rc, out, err = self.run_cli(["status", "--project", str(self.project)])
        self.assertEqual(rc, 0)
        self.assertIn("events:       1 total, 0 pending grading", out)
        self.assertIn("facts:", out)
        self.assertIn("last run:     distill", out)
        self.assertIn(f"open ask:     #{ask_id}", out)
        self.assertIn("jevmory.md:     ", out)
        self.assertIn("grading:      off", out)
        self.assertIn("privacy:", out)

    def test_status_surfaces_hook_ingest_and_errors(self):
        # The hidden `hook` verb ingests; status then shows the last
        # ingest line from the hook log (the agent-visible diagnostics).
        payload = json.dumps(
            {"transcript_path": str(self.transcript), "cwd": str(self.project)}
        )
        rc, out, err = self.run_cli(["hook"], stdin_text=payload)
        self.assertEqual(rc, 0)
        self.assertEqual(self.events_count(), 1)
        rc, out, err = self.run_cli(["status", "--project", str(self.project)])
        self.assertEqual(rc, 0)
        self.assertIn("last ingest:  ", out)
        self.assertIn(f"1 events from claude session {CLAUDE_SID}", out)

    def test_hook_verb_never_exits_nonzero(self):
        rc, out, err = self.run_cli(["hook"], stdin_text="garbage not json")
        self.assertEqual(rc, 0)
        self.assertEqual(self.events_count(), 0)

    def test_hook_verb_reads_real_stdin_when_not_captured(self):
        # T3: the alias must keep the module entry's contract — a payload
        # piped to real stdin is ingested even when main() gets no
        # captured stdin_text (it used to pass None through and skip).
        payload = json.dumps(
            {"transcript_path": str(self.transcript), "cwd": str(self.project)}
        )
        with mock.patch("sys.stdin", io.StringIO(payload)):
            rc, out, err = self.run_cli(["hook"])  # stdin_text=None
        self.assertEqual(rc, 0)
        self.assertEqual(self.events_count(), 1)

    # --- audit -----------------------------------------------------------------

    def _memory_file(self) -> Path:
        memory = self.project / "MEMORY.md"
        memory.write_text(
            "# Project memory\n"
            "\n"
            "- Always run the full test suite before pushing in this repo.\n"
            "- Deploys happen only during the full moon.\n",
            encoding="utf-8",
        )
        return memory

    def test_audit_json_and_md_are_mutually_exclusive(self):
        # T7: both flags used to be accepted, --json silently winning;
        # argparse now rejects the combination (exit 2) before any run
        memory = self._memory_file()
        with self.assertRaises(SystemExit) as caught:
            self.run_cli(["audit", str(memory), "--json", "--md"])
        self.assertEqual(caught.exception.code, 2)

    def test_audit_offline_prints_the_terminal_report(self):
        self._ingested()
        self.run_cli(["distill", "--offline", "--project", str(self.project)])
        memory = self._memory_file()
        rc, out, err = self.run_cli(
            ["audit", str(memory), "--offline", "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        self.assertIn("jevmory audit — ", out)
        self.assertIn("receipts:", out)

    def test_audit_offline_json_is_machine_readable(self):
        self._ingested()
        self.run_cli(["distill", "--offline", "--project", str(self.project)])
        memory = self._memory_file()
        rc, out, err = self.run_cli(
            ["audit", str(memory), "--offline", "--json",
             "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        # the offline banner precedes the JSON document
        payload = json.loads(out[out.index("{"):])
        self.assertIn("summary", payload)
        self.assertIn("counts", payload)
        self.assertEqual(len(payload["lines"]), 2)  # one row per memory line
        self.assertIn("disposition", payload["lines"][0])

    def test_audit_offline_md_renders_a_table(self):
        self._ingested()
        self.run_cli(["distill", "--offline", "--project", str(self.project)])
        memory = self._memory_file()
        rc, out, err = self.run_cli(
            ["audit", str(memory), "--offline", "--md",
             "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        self.assertIn("# jevmory audit —", out)
        self.assertIn("| line |", out)

    def test_audit_says_when_only_part_of_a_line_was_judged(self):
        memory = self.project / "MEMORY.md"
        memory.write_text("- short\n- " + "word " * 1_000, encoding="utf-8")
        rc, out, err = self.run_cli(
            ["audit", str(memory), "--offline", "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        self.assertIn("note: line 2 is longer than 2000 characters", err)
        self.assertNotIn("line 1 ", err)

    def test_audit_missing_memory_file_fails_cleanly(self):
        rc, out, err = self.run_cli(
            ["audit", str(self.project / "MEMORY.md"), "--offline",
             "--project", str(self.project)]
        )
        self.assertEqual(rc, 1)
        self.assertIn("memory file not found", err)

    def test_audit_live_requires_the_marker_first(self):
        # The opt-in gate is checked before the key: privacy ordering.
        os.environ["TYPESAFE_API_KEY"] = "test-key-not-a-real-secret"
        memory = self._memory_file()
        rc, out, err = self.run_cli(
            ["audit", str(memory), "--project", str(self.project)]
        )
        self.assertEqual(rc, 1)
        self.assertIn("grading is off for this project", err)

    # --- kev backend (v0.2): local wire-compatible grading, no key ------

    def test_kev_backend_still_requires_the_marker(self):
        # grading is grading wherever the model runs — the opt-in gate
        # is not a key check, it's a project-owner check
        memory = self._memory_file()
        rc, out, err = self.run_cli(
            ["audit", str(memory), "--backend", "kev",
             "--project", str(self.project)]
        )
        self.assertEqual(rc, 1)
        self.assertIn("grading is off for this project", err)

    def test_kev_backend_needs_no_typesafe_key(self):
        # with the marker present, kev builds a client with NO
        # $TYPESAFE_API_KEY set — the key hint never fires; an empty
        # store means zero questions, so nothing hits the wire either
        self.run_cli(["init", "--enable-grading", "--project", str(self.project)])
        rc, out, err = self.run_cli(
            ["distill", "--backend", "kev", "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        self.assertNotIn("$TYPESAFE_API_KEY is not set", err)
        self.assertIn("backend: kev", out)
        self.assertIn("nothing to grade", out)

    def test_kev_backend_honors_the_endpoint_env_var(self):
        # $JEVMORY_KEV_ENDPOINT redirects the client; a port nothing
        # listens on fails fast as a transport error, never a crash
        os.environ["JEVMORY_KEV_ENDPOINT"] = "http://127.0.0.1:1/v1/systemone"
        self.addCleanup(os.environ.pop, "JEVMORY_KEV_ENDPOINT", None)
        self.run_cli(["init", "--enable-grading", "--project", str(self.project)])
        memory = self._memory_file()
        rc, out, err = self.run_cli(
            ["audit", str(memory), "--backend", "kev",
             "--project", str(self.project)]
        )
        self.assertEqual(rc, 1)
        self.assertIn("backend: kev", out)
        self.assertIn("audit failed", err)

    def test_unknown_backend_from_env_fails_cleanly(self):
        # marker present (the opt-in gate fires first, by design); the
        # bogus $JEVMORY_BACKEND then fails cleanly, never a crash
        os.environ["JEVMORY_BACKEND"] = "bogus"
        self.addCleanup(os.environ.pop, "JEVMORY_BACKEND", None)
        self.run_cli(["init", "--enable-grading", "--project", str(self.project)])
        memory = self._memory_file()
        rc, out, err = self.run_cli(
            ["audit", str(memory), "--project", str(self.project)]
        )
        self.assertEqual(rc, 1)
        self.assertIn("unknown backend", err)

    # --- install (print-only; patches are function-tested against tmp files) ---

    def test_install_claude_print_only(self):
        rc, out, err = self.run_cli(
            ["install", "--agent", "claude", "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        self.assertIn("SessionEnd", out)
        self.assertIn("settings.json", out)
        self.assertIn("(print-only", out)  # never patches without --yes

    def test_install_codex_print_only(self):
        rc, out, err = self.run_cli(
            ["install", "--agent", "codex", "--project", str(self.project)]
        )
        self.assertEqual(rc, 0)
        self.assertNotIn("notify", out)
        self.assertIn("(print-only", out)


class InstallPatchTest(unittest.TestCase):
    """The --yes patchers, against temp targets (never the real home)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def patched(self, name: str, target: Path):
        return mock.patch(f"jevmory.cli.{name}", return_value=target)

    # --- claude ---------------------------------------------------------------

    def test_patch_claude_settings_from_scratch(self):
        target = self.base / "settings.json"
        with self.patched("_claude_settings_path", target):
            rc = _patch_claude_settings()
        self.assertEqual(rc, 0)
        data = json.loads(target.read_text(encoding="utf-8"))
        command = data["hooks"]["SessionEnd"][0]["hooks"][0]["command"]
        # the interpreter jevmory runs on: in a pipx or uv install, the
        # python3 on PATH cannot import it
        self.assertIn(sys.executable, command)
        done = subprocess.run(
            command, shell=True, cwd="/", input="{}", capture_output=True,
            text=True, env={"HOME": str(self.base), "PATH": "/usr/bin:/bin"},
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_patch_claude_settings_merges_with_existing_hooks(self):
        target = self.base / "settings.json"
        target.write_text(
            json.dumps({"hooks": {"PreToolUse": [{"hooks": []}]}, "model": "x"}),
            encoding="utf-8",
        )
        with self.patched("_claude_settings_path", target):
            rc = _patch_claude_settings()
        self.assertEqual(rc, 0)
        data = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(len(list(self.base.glob("settings.json.*.bak"))), 1)
        self.assertIn("PreToolUse", data["hooks"])  # untouched
        self.assertIn("SessionEnd", data["hooks"])  # added
        self.assertEqual(data["model"], "x")

    def test_patch_claude_settings_is_idempotent(self):
        target = self.base / "settings.json"
        with self.patched("_claude_settings_path", target):
            self.assertEqual(_patch_claude_settings(), 0)
            self.assertEqual(_patch_claude_settings(), 0)  # already installed
        entries = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(len(entries["hooks"]["SessionEnd"]), 1)

    def test_patch_claude_settings_refuses_a_non_object_file(self):
        target = self.base / "settings.json"
        target.write_text("[1, 2]", encoding="utf-8")
        with self.patched("_claude_settings_path", target):
            rc = _patch_claude_settings()
        self.assertEqual(rc, 1)

    def test_patch_claude_settings_refuses_a_non_list_session_end(self):
        target = self.base / "settings.json"
        target.write_text(
            json.dumps({"hooks": {"SessionEnd": "borked"}}), encoding="utf-8"
        )
        with self.patched("_claude_settings_path", target):
            rc = _patch_claude_settings()
        self.assertEqual(rc, 1)


class InstallCodexTest(unittest.TestCase):
    """`install --agent codex`, in a temporary home folder."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name).resolve()
        self.codex = self.home / ".codex"
        self.codex.mkdir()
        self.config = self.codex / "config.toml"
        env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CODEX_HOME", None)

    def install(self, *flags):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main(["install", "--agent", "codex", *flags])
        return rc, out.getvalue(), err.getvalue()

    def test_config_toml_is_never_changed(self):
        for text in (
            'notify = ["my-notifier", "--loud"]\n\n[features]\nx = true\n',
            'notify = [\n  "my-notifier",\n  "--loud",\n]\n',
            'model = "m"\n\n[tui]\nnotify = ["slack"]\n',
            "this is not TOML [\n",
        ):
            with self.subTest(text):
                self.config.write_text(text, encoding="utf-8")
                self.install("--yes")
                self.assertEqual(self.config.read_text(encoding="utf-8"), text)

    def test_no_config_toml_is_created(self):
        self.install("--yes")
        self.assertFalse(self.config.exists())

    # --- hooks.json ---

    def hooks_file(self):
        return self.codex / "hooks.json"

    def stop_commands(self):
        data = json.loads(self.hooks_file().read_text(encoding="utf-8"))
        return [
            hook["command"]
            for group in data["hooks"]["Stop"] for hook in group["hooks"]
        ]

    def test_print_only_by_default(self):
        rc, out, err = self.install()
        self.assertEqual(rc, 0)
        self.assertIn('"Stop"', out)
        self.assertIn("(print-only", out)
        self.assertEqual(list(self.codex.iterdir()), [])

    def test_the_installed_hook_stores_a_codex_session(self):
        # The payload is the documented Stop input; the transcript is the
        # rollout fixture. Codex runs the command in a shell.
        self.assertEqual(self.install("--yes")[0], 0)
        project = self.home / "proj"
        project.mkdir()
        rollout = self.codex / "sessions" / "2026" / "rollout-x.jsonl"
        rollout.parent.mkdir(parents=True)
        rollout.write_bytes(
            (Path(__file__).parent / "fixtures" / "codex_session.jsonl")
            .read_bytes()
        )
        payload = {
            "session_id": CODEX_SID, "transcript_path": str(rollout),
            "cwd": str(project), "hook_event_name": "Stop", "model": "m",
            "permission_mode": "default", "turn_id": "t1",
            "stop_hook_active": False, "last_assistant_message": "Done.",
        }
        [command] = self.stop_commands()
        done = subprocess.run(
            command, shell=True, cwd=project, input=json.dumps(payload),
            env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"},
            capture_output=True, text=True,
        )
        # Codex reads the output of a Stop hook: nothing means carry on
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        conn = connect(store_path(project, home=self.home))
        self.addCleanup(conn.close)
        sources = conn.execute("SELECT DISTINCT source FROM events").fetchall()
        self.assertEqual(sources, [("codex",)])

    def test_existing_hooks_are_kept_and_backed_up(self):
        before = json.dumps({"hooks": {
            "Stop": [{"hooks": [{"type": "command", "command": "mine"}]}],
            "PreToolUse": [{"matcher": "Bash", "hooks": []}],
        }})
        self.hooks_file().write_text(before, encoding="utf-8")
        self.assertEqual(self.install("--yes")[0], 0)
        self.assertEqual(self.stop_commands()[0], "mine")
        self.assertEqual(len(self.stop_commands()), 2)
        self.assertIn("PreToolUse", self.hooks_file().read_text())
        [backup] = self.codex.glob("hooks.json.*.bak")
        self.assertEqual(backup.read_text(encoding="utf-8"), before)

    def test_installing_twice_changes_nothing(self):
        self.install("--yes")
        before = self.hooks_file().read_bytes()
        rc, out, err = self.install("--yes")
        self.assertEqual(rc, 0)
        self.assertIn("already installed", out)
        self.assertEqual(self.hooks_file().read_bytes(), before)
        self.assertEqual(list(self.codex.glob("*.bak")), [])

    def test_a_file_it_does_not_understand_is_refused_untouched(self):
        for text in ("{not json", "[]", '{"hooks": []}',
                     '{"hooks": {"Stop": "x"}}'):
            with self.subTest(text):
                self.hooks_file().write_text(text, encoding="utf-8")
                rc, out, err = self.install("--yes")
                self.assertEqual(rc, 1)
                self.assertIn("by hand", err)
                self.assertEqual(self.hooks_file().read_text(), text)
        self.assertEqual(list(self.codex.glob("*.bak")), [])

    def test_codex_home_is_where_codex_looks(self):
        other = self.home / "other"
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(other)}):
            self.assertEqual(self.install("--yes")[0], 0)
        self.assertTrue((other / "hooks.json").exists())
        self.assertFalse(self.hooks_file().exists())

    def test_what_the_user_still_has_to_do_is_said(self):
        self.config.write_text(
            'notify = ["python3", "-m", "jevmory.hook", "turn-ended"]\n',
            encoding="utf-8",
        )
        rc, out, err = self.install("--yes")
        self.assertIn("/hooks", out)  # Codex runs a hook only once trusted
        self.assertIn(f"remove the old notify line from {self.config}", out)


if __name__ == "__main__":
    unittest.main()
