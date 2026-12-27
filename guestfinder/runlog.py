"""
The log of a run: every search, page, name and decision, so the search can be improved later.

Each line is written at once to a file on this computer (guestfinder-logs/). The lines are also
sent to the Run log tab of the Guest finder Sheet, after each topic and when the run ends or
fails. If a run dies before that, its lines are sent when the next run starts.

Keys never get in: anything that looks like one is blanked out.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
from datetime import datetime
from pathlib import Path

LOG_FOLDER = "guestfinder-logs"
MOST = 4000  # characters in one cell
SENT = "sent"  # a line with only this key marks that everything above it is in the Sheet
_SECRETS = re.compile(r"sk-ant-[\w-]+|ya29\.[\w.-]+|AIza[\w-]{20,}|\bBSA[\w-]{20,}|"
                      r"(?<=[?&]key=)[^&\s]+|(?<=Bearer )\S+")


class RunLog:
    """Collects lines. Safe to use from several threads. Without a folder, nothing is written."""

    def __init__(self, run: str = "", folder: Path | None = None):
        """``run`` names the run, as in the Search record tab."""
        self.run = run
        self.cost = lambda: 0.0  # rupees so far; set once the run has a Claude connection
        self.lines: list[dict] = []  # not in the Sheet yet
        self.path = folder and folder / f"{datetime.now():%Y-%m-%d %H%M%S}.jsonl"
        self._lock = threading.Lock()

    def add(self, step: str, subject: object = "", result: object = "", detail: object = "") -> None:
        """Add one line. A list in ``detail`` becomes one item per line."""
        if isinstance(detail, (list, tuple)):
            detail = "\n".join(map(str, detail))
        line = {"run": self.run, "time": f"{datetime.now():%H:%M:%S}", "step": step,
                "subject": _clean(subject), "result": _clean(result), "detail": _clean(detail),
                "cost": f"{self.cost():.1f}"}
        with self._lock:
            self.lines.append(line)
            self._write(line)

    def send(self, sheet) -> None:
        """Move the lines to the Sheet. If that fails they stay here and in the file."""
        with self._lock:
            lines, self.lines = self.lines, []
        try:
            sheet.add_log(lines)
        except Exception as exc:  # the log must never be the reason a run fails
            with self._lock:
                self.lines = lines + self.lines
            print(f"  The log could not be sent to the Sheet yet ({type(exc).__name__}). "
                  f"It is kept in {self.path}")
        else:
            with self._lock:
                if not self.lines:  # otherwise a line that wasn't sent would be marked as sent
                    self._write({SENT: True})

    def _write(self, line: dict) -> None:
        if self.path:
            self.path.parent.mkdir(exist_ok=True)
            with self.path.open("a", encoding="utf-8") as file:
                # Starting on a new line keeps this one whole if the last one was cut off.
                file.write("\n" * (SENT in line) + json.dumps(line, ensure_ascii=False) + "\n")


def send_leftovers(folder: Path, sheet) -> None:
    """Send lines from earlier runs that died before they could."""
    for path in sorted(folder.glob("*.jsonl")):
        lines = []
        for text in path.read_text(encoding="utf-8").splitlines():
            try:
                line = json.loads(text)
            except json.JSONDecodeError:
                continue  # cut off in the middle when the run died
            lines = [] if SENT in line else [*lines, line]
        if lines:
            earlier = RunLog(lines[0]["run"])
            earlier.path, earlier.lines = path, lines
            earlier.send(sheet)


def version() -> str:
    """Which version of the code this is, from git."""
    def git(*command: str) -> str:
        return subprocess.run(["git", "-C", str(Path(__file__).parent), *command], capture_output=True,
                              text=True, timeout=10, check=True).stdout.strip()
    try:
        return git("log", "-1", "--format=%h, %cd, %s", "--date=format:%d %b %Y %H:%M") + (
            " (with local changes)" if git("status", "--porcelain", "--untracked-files=no") else "")
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _clean(value: object) -> str:
    text = _SECRETS.sub("[hidden]", str(value))
    return text if len(text) <= MOST else text[:MOST] + " [...]"
