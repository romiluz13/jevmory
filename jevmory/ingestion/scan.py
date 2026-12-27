"""Transcript discovery: find session logs for a project without reading them fully.

PLAN #2: `--scan` walks the agent transcript roots on disk and finds
transcripts whose recorded working directory (cwd) belongs to the project.
It never parses whole files; each candidate is sampled at the head
(first _HEAD_BYTES bytes) for the folders it records, which keeps
discovery cheap and side-effect free.

Which project a session belongs to is decided by ``belongs_to_project``,
from the folder the session started in, never from what it says.

Scan is a read-only operation. Nothing is written, graded, or uploaded.

Roots (home resolves via JEVMORY_HOME when set, for tests/sandboxes):

* claude: <home>/.claude/projects/**/*.jsonl
* codex:  <home>/.codex/sessions/**/*.jsonl
* droid:  <home>/.factory/sessions/**/*.jsonl
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .eventlog import default_home

_HEAD_BYTES = 64 * 1024  # enough to cover session_start + first turns


# A recorded folder, as JSON. Inside a message its quotes are escaped, so a
# session that prints another session's log does not match.
_CWD_RE = re.compile(r'"cwd"\s*:\s*("(?:[^"\\]|\\.)*")')


@dataclass(frozen=True)
class DiscoveredTranscript:
    """One transcript on disk that records a folder inside the project."""

    path: str
    source: str  # "claude" | "codex" | "droid"
    mtime: float  # st_mtime, most recent first


def _roots(home: Path) -> list[tuple[Path, str]]:
    return [
        (home / ".claude" / "projects", "claude"),
        (home / ".codex" / "sessions", "codex"),
        (home / ".factory" / "sessions", "droid"),
    ]


def _head_text(path: Path) -> str:
    try:
        with open(path, "rb") as fh:
            return fh.read(_HEAD_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _same_folder(a: Path, b: Path) -> bool:
    """One folder, whatever the spelling: on a disk that ignores case,
    ``App`` and ``app`` are the same, and only the disk knows."""
    try:
        return a == b or os.path.samefile(a, b)
    except OSError:  # one of them is gone
        return False


def _inside(folder: Path, project: Path) -> bool:
    return any(_same_folder(f, project) for f in (folder, *folder.parents))


def _repository(folder: Path) -> Path | None:
    return next(
        (f for f in (folder, *folder.parents) if (f / ".git").exists()), None
    )


def belongs_to_project(
    cwd: str | None, project_dir: str | os.PathLike[str]
) -> bool:
    """Whether a session that started in ``cwd`` is one of the project's.

    It is when ``cwd`` is the project folder, or a folder below it in the
    same git repository. Below a folder that is no repository, and in a
    repository or worktree nested in the project, nothing says the two are
    one project, so the session stays out: ``~/dev`` must not collect every
    client under it. Symlinks are resolved; case counts if the disk says so.
    """
    if not cwd or not os.path.isabs(cwd):
        return False
    folder = Path(os.path.realpath(cwd))
    project = Path(os.path.realpath(os.path.expanduser(project_dir)))
    if _same_folder(folder, project):
        return True
    if not _inside(folder, project):
        return False
    repository = _repository(project)
    return repository is not None and _repository(folder) == repository


def _recorded_folders(head: str) -> set[str]:
    folders = set()
    for match in _CWD_RE.finditer(head):
        try:
            folders.add(json.loads(match.group(1)))
        except ValueError:
            continue
    return folders


def discover_transcripts(
    project_dir: str | os.PathLike[str], *, home: Path | None = None
) -> list[DiscoveredTranscript]:
    """Transcripts that record a folder inside project_dir, newest first.

    Agent logs keep it in session metadata (claude "cwd" / codex
    "payload.cwd" / droid session_start "cwd"). This is a cheap pre-filter:
    a session that started elsewhere and moved in also matches, so the
    caller must ask ``belongs_to_project`` about the parsed session.
    """

    project = Path(os.path.realpath(os.path.expanduser(project_dir)))

    @lru_cache(maxsize=None)
    def inside(cwd: str) -> bool:
        return os.path.isabs(cwd) and _inside(
            Path(os.path.realpath(cwd)), project
        )

    base = home if home is not None else default_home()
    found: list[DiscoveredTranscript] = []
    for root, source in _roots(base):
        if not root.is_dir():
            continue
        for path in root.rglob("*.jsonl"):
            if not path.is_file():
                continue
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if any(map(inside, _recorded_folders(_head_text(path)))):
                found.append(DiscoveredTranscript(str(path), source, mtime))
    found.sort(key=lambda item: item.mtime, reverse=True)
    return found


def detect_source(path: str | os.PathLike[str]) -> str:
    """Guess whether a transcript came from claude, codex, or droid.

    Location hints win (a file under .claude/ is claude's), otherwise the
    first line is sniffed: codex sessions open with a session_meta record
    whose payload has an "id"; droid sessions open with a session_start
    record; claude sessions open with records carrying "sessionId".
    Raises ValueError when neither heuristic applies.
    """

    text = os.fspath(path)
    if "/.claude/" in text:
        return "claude"
    if "/.codex/" in text:
        return "codex"
    if "/.factory/" in text:
        return "droid"
    with open(text, "r", encoding="utf-8") as fh:
        first = fh.readline()
    if '"session_meta"' in first and '"payload"' in first:
        return "codex"
    if '"session_start"' in first:
        return "droid"
    if '"sessionId"' in first or '"type":"mode"' in first.replace(" ", ""):
        return "claude"
    raise ValueError(f"cannot tell claude vs codex vs droid for {path!r}; use --agent")
