"""The lines a written statement rests on, and whether they still say the same.

The overview's written half and the pages are the texts a model writes.
Nothing in them is derived, so nothing could tell when they went out of date.
A statement can name the lines it rests on in a comment:

    <!-- source: godot/src/za_warudo.gd#L10-L24 -->

`update` records a hash of those lines beside the range. From then on the
check is plain reading, with no model: the lines hash the same, or the same
lines sit elsewhere in the file and the range follows them, or they changed
and the statement is named for a recheck. A hash says the lines moved or
changed; it never says the statement was true.

Someone has to do the recheck. `refresh` takes a `decide` function for that:
`overview --confirm` passes one that says yes, and `checker` one that asks a
command the user named.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

# A path may hold spaces ("project/My Account Selenium"), so it ends where the
# range, the hash or the comment does, not at the first space.
SOURCE_RE = re.compile(
    r"<!-- source: (?P<path>.+?)(?:#L(?P<start>\d+)(?:-L?(?P<end>\d+))?)?"
    r"(?: (?P<hash>[0-9a-f]{12}))? -->"
)
SOURCE_START = "<!-- source:"
LEADING_SPACE_RE = re.compile(r"[ \t]*" + SOURCE_RE.pattern)
# What one comment turned out to be.
CURRENT = "current"  # the lines hash as recorded
MOVED = "moved"      # the same lines, at another place in the file
NEW = "new"          # no hash recorded yet
CHANGED = "changed"  # the lines no longer say what they said
MISSING = "missing"  # no such file, or no such lines to record
CONFIRMED = "confirmed"  # changed lines that a recheck accepted, recorded again
STATEMENT_WIDTH = 80


def unreadable(text: str) -> int:
    """Source comments that did not parse, and so stay in the text an agent is sent.

    The usual cause is a misspelt marker; before paths could hold spaces, it
    was a path with one. Nothing else can tell: an unparsed comment is plain
    Markdown.
    """
    return text.count(SOURCE_START) - len(SOURCE_RE.findall(text))


def strip(text: str) -> str:
    """The text without its source comments, as an agent should be sent it."""
    lines = []
    for line in text.split("\n"):
        bare = LEADING_SPACE_RE.sub("", line)
        if bare != line:
            bare = bare.rstrip()
            if not line[:1].isspace():
                bare = bare.lstrip()
            if not bare.strip():
                continue
        lines.append(bare)
    return "\n".join(lines)


def _cited(match) -> str:
    path, start = match.group("path"), match.group("start")
    if not start:
        return " [%s]" % path
    return " [%s:%s-%s]" % (path, start, match.group("end") or start)


def cite(text: str) -> str:
    """The text with each source comment as a place to read: `[path:10-24]`.

    The form a read plan names a slice in, without the hash, for a reader who
    should be able to go from a statement to its lines.
    """
    return "\n".join(LEADING_SPACE_RE.sub(_cited, line) for line in text.split("\n"))


def _normal(lines: list[str]) -> list[str]:
    """Lines with their whitespace collapsed, so a reindent is not a change."""
    return [" ".join(line.split()) for line in lines]


def _hash(lines: list[str]) -> str:
    return hashlib.blake2b("\n".join(lines).encode("utf-8"), digest_size=6).hexdigest()


def _read(root: Path, relative: str):
    """The file's normalised lines; None when it is missing or outside the repo."""
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts:
        return None
    try:
        return _normal((root / path).read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError:
        return None


def _find(lines: list[str], count: int, wanted: str, near: int) -> int:
    """The 1-based start of the run of `count` lines that hashes to `wanted`.

    Several runs can hash the same; any of them says what the statement rests
    on, so the one nearest the old place wins. 0 when none does.
    """
    best = 0
    for start in range(1, len(lines) - count + 2):
        if _hash(lines[start - 1:start - 1 + count]) != wanted:
            continue
        if not best or abs(start - near) < abs(best - near):
            best = start
    return best


def _ref(path: str, start: int, end: int) -> str:
    return "%s#L%d-L%d" % (path, start, end) if start else path


def _record(root: Path, path: str, start: int, end: int) -> str:
    """The comment for these lines as they read now; "" when there are none."""
    lines = _read(root, path)
    if lines is None:
        return ""
    if not start:
        return "<!-- source: %s %s -->" % (path, _hash(lines))
    if not 1 <= start <= end <= len(lines):
        return ""
    return "<!-- source: %s %s -->" % (_ref(path, start, end), _hash(lines[start - 1:end]))


def _resolve(root: Path, match) -> tuple[str, str, str]:
    """One comment's status, the reference to show, and the comment to keep."""
    path, recorded = match.group("path").strip(), match.group("hash")
    start = int(match.group("start") or 0)
    end = int(match.group("end") or start)
    ref = _ref(path, start, end)
    lines = _read(root, path)
    if lines is None or (start and not 1 <= start <= end):
        return MISSING, ref, match.group(0)
    if not start:
        found = _hash(lines)
        if recorded in (None, found):
            status = CURRENT if recorded else NEW
            return status, ref, "<!-- source: %s %s -->" % (path, found)
        return CHANGED, ref, match.group(0)
    count = end - start + 1
    if end <= len(lines):
        found = _hash(lines[start - 1:end])
        if recorded in (None, found):
            status = CURRENT if recorded else NEW
            return status, ref, "<!-- source: %s %s -->" % (ref, found)
    if recorded is None:
        return MISSING, ref, match.group(0)
    moved = _find(lines, count, recorded, start)
    if moved:
        ref = _ref(path, moved, moved + count - 1)
        return MOVED, ref, "<!-- source: %s %s -->" % (ref, recorded)
    return CHANGED, ref, match.group(0)


def _text(line: str) -> str:
    return " ".join(SOURCE_RE.sub("", line).split()).lstrip("-*# ")


def _statements(line: str) -> list[str]:
    """What each comment on the line is about: the text since the comment before it.

    A line often holds several statements, each with its own lines behind it,
    and a recheck asked about the whole line cannot be answered from the lines
    that settle one part. Comments with nothing between them share a statement,
    so one can rest on several places. A comment with no text before it is
    about the whole line.
    """
    out: list[str] = []
    end = 0
    for match in SOURCE_RE.finditer(line):
        said = _text(line[end:match.start()])
        out.append(said or (out[-1] if out else _text(line)))
        end = match.end()
    return out


def _short(text: str) -> str:
    return text if len(text) <= STATEMENT_WIDTH else text[:STATEMENT_WIDTH - 1].rstrip() + "…"


def _range(ref: str) -> tuple[str, int, int]:
    path, _, lines = ref.partition("#L")
    if not lines:
        return path, 0, 0
    start, _, end = lines.partition("-L")
    return path, int(start), int(end)


def refresh(root: Path, text: str, decide=None, every: bool = False) -> tuple[str, list[dict]]:
    """The text with new hashes recorded and moved ranges followed, plus every comment's result.

    A comment whose lines changed or are missing is left as it is, so it is
    named again on every pass until someone rechecks the statement.

    `decide` is that recheck. It is handed each result whose lines changed, or
    each one that resolves with `every`, and returns None to leave it, True to
    record the lines at its range as they read now, or a `(start, end)` to
    record those lines instead. It may set `reason` on the result to say why.
    """
    results: list[dict] = []
    out = []
    for line in text.split("\n"):
        said = iter(_statements(line))

        def replace(match, said=said):
            status, ref, comment = _resolve(root, match)
            path, start, end = _range(ref)
            text = next(said)
            item = {
                "status": status, "ref": ref, "path": path, "start": start, "end": end,
                "text": text, "statement": _short(text),
            }
            results.append(item)
            if decide is None or status == MISSING or (status != CHANGED and not every):
                return comment
            answer = decide(item)
            if not answer:
                return comment
            if answer is not True:
                start, end = answer
            recorded = _record(root, path, start, end)
            if not recorded:
                item.setdefault("reason", "the lines named in the answer do not resolve")
                return comment
            if status == CHANGED or (start, end) != (item["start"], item["end"]):
                item.update(status=CONFIRMED, ref=_ref(path, start, end), start=start, end=end)
            return recorded
        out.append(SOURCE_RE.sub(replace, line))
    return "\n".join(out), results


def problems(results: list[dict], where: str = "overview", command: str = "overview") -> list[str]:
    """One line per comment that needs a person or an `update`, for `preflight`.

    `where` names the text the comments are in, and `command` the subcommand
    whose `--confirm` records them again.
    """
    lines = []
    for item in results:
        said = ' ("%s")' % item["statement"] if item["statement"] else ""
        if item["status"] == CHANGED and item.get("reason"):
            lines.append(
                "%s: the lines behind a statement changed and the recheck did not "
                "accept it: %s%s: %s" % (where, item["ref"], said, item["reason"])
            )
        elif item["status"] == CHANGED:
            lines.append(
                "%s: the lines behind a statement changed: %s%s; recheck it, then "
                "run `repo-brief %s --confirm`" % (where, item["ref"], said, command)
            )
        elif item.get("reason"):
            lines.append(
                "%s: the recheck did not accept a statement: %s%s: %s"
                % (where, item["ref"], said, item["reason"])
            )
        elif item["status"] == MISSING:
            lines.append(
                "%s: a statement's source does not resolve: %s%s" % (where, item["ref"], said)
            )
    pending = sum(1 for item in results if item["status"] in (NEW, MOVED))
    if pending:
        lines.append(
            "%s: %d source comment(s) to record or follow; run `repo-brief update`"
            % (where, pending)
        )
    return lines


def accepting(refs=()):
    """A `decide` that takes the word of whoever rechecked.

    `refs` narrows it to the statements resting on those files or ranges.
    """
    wanted = set(refs)
    return lambda item: not wanted or item["ref"] in wanted or item["path"] in wanted
