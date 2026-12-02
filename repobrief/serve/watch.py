"""What changed in the tree since a server read it.

A server's adapter keeps the file list it started with, and without the index
the files it read too, so an answer can be about a tree that has moved on. This
says so at the top of the answer: which files appeared, went or were edited
since. It reads nothing again; a new session does that.
"""
from __future__ import annotations

import time
from pathlib import Path

from .. import index as index_mod
from ..detect import walked

# The tree is walked again at most this often: a burst of calls shares one look.
INTERVAL_SECONDS = 5.0
# How many paths a note names per kind of change; the rest are a count.
NAMED = 4


def _named(paths: list) -> str:
    more = len(paths) - NAMED
    return ", ".join(paths[:NAMED]) + (" and %d more" % more if more > 0 else "")


class Watch:
    """The tree as one server first saw it, compared with the tree now."""

    def __init__(self, root: Path, adapter, clock=time.monotonic):
        self.root = Path(root)
        self.adapter = adapter
        self.clock = clock
        self.seen: dict | None = None
        self.checked = None
        self.last = ""

    def _tree(self) -> dict:
        """Each walked file with its modification time."""
        found = {}
        for path in walked(self.root, self.adapter.skip_dirs):
            try:
                found[path.relative_to(self.root).as_posix()] = path.stat().st_mtime_ns
            except OSError:
                continue
        return found

    def changes(self) -> dict:
        """Paths added, removed and edited since the first look, each sorted.

        With the index on, the server reads an edited file again by itself, so
        only a file list that moved is news.
        """
        now = self._tree()
        if self.seen is None:
            self.seen = now
        # The adapter's own list is what it answers from; the first look only
        # dates the files on it.
        known = self.adapter.detected(self.root).paths
        edited = [] if index_mod.enabled(self.root) else [
            path for path, stamp in now.items()
            if path in known and stamp != self.seen.get(path, stamp)
        ]
        return {
            "added": sorted(set(now) - known),
            "removed": sorted(known - set(now)),
            "edited": sorted(edited),
        }

    def note(self) -> str:
        """One line for the top of an answer, or nothing when the tree stood still.

        An adapter without a walk of its own to repeat gets no note, and a
        check that fails says nothing: the answer matters more than the caveat.
        """
        if not hasattr(self.adapter, "skip_dirs") or not hasattr(self.adapter, "detected"):
            return ""
        now = self.clock()
        if self.checked is not None and now - self.checked < INTERVAL_SECONDS:
            return self.last
        self.checked = now
        try:
            found = self.changes()
        except Exception:  # noqa: BLE001 - a caveat must never cost the answer
            return self.last
        parts = [
            "%d %s (%s)" % (len(found[kind]), kind, _named(found[kind]))
            for kind in ("added", "removed", "edited")
            if found[kind]
        ]
        self.last = (
            "Note: the tree changed since this server read it: %s. It does not see that "
            "until a new session starts; Grep for those files meanwhile." % ", ".join(parts)
            if parts else ""
        )
        return self.last

    def lead(self, text: str) -> str:
        """`text` with the note above it, when there is one."""
        note = self.note()
        return "%s\n\n%s" % (note, text) if note else text
