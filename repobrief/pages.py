"""Pages: how the code works, in the words a question is asked in.

The map names every file and the ranking matches a question's words against
names and bodies. Neither reaches a file whose code shares no word with the
question: the rule that only a Stand user sees a Stand sits in a guard that
never says "see". A page says it in those words, and each statement names the
lines it rests on, the way the overview's written half does (`sources`).

Like that half, a page is written by the user's agent, from the instructions
`pages --prompt` prints; repo-brief runs no model. What it does with a page is
plain reading:

- `update` records each statement's lines and follows them when they move, and
  `preflight` names the statements whose lines changed.
- `context` ranks the statements beside names and bodies, and a statement that
  matches sends the reader to its lines. A page is never a read itself: the
  code is the answer, and the page is how the question found it.

Pages live in `.repo-brief/pages/`, which detection does not walk, so they are
not units and never compete with the code they describe.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import checker, sources

DIR = ".repo-brief/pages"
# Advice the prompt gives, not limits anything enforces: a page is one subject,
# and a dozen of them is what an agent writes in one sitting and can keep true.
PAGE_LIMIT = 6000
MAX_PAGES = 12
# Every repository gets these, because no question log knows a newcomer will
# need them: what it is, how to run it, where things are, how a request is
# served, and what switches it has. A repository with nothing for one says so
# and skips it.
BASE_PAGES = (
    ("what it is and who uses it",
     "the surface a customer or a member of staff meets: the entry URLs, commands or "
     "screens, and what each is for"),
    ("build, run and test",
     "the commands and manifests that build, start and test it, and what someone runs first"),
    ("where things live",
     "the top-level folders and modules and what each is for, so a name in a question can "
     "be placed"),
    ("how a request is served",
     "the path from an entry point to the data: handler or controller, service, storage, "
     "and where the rules sit"),
    ("configuration and switches",
     "settings, environment and feature flags: where each is declared, what it changes, "
     "and who may change it"),
)
TITLE_RE = re.compile(r"^#\s+(.+?)\s*$", re.M)
PROMPT = (
    "Write pages that say how this repository works, as Markdown files in %(dir)s/, "
    "one subject to a page: a flow that crosses files, a rule the code enforces, how an "
    "area is put together. Two parts: five pages every repository gets, then pages for "
    "the questions listed at the end, which are the ones the tools failed to answer. An agent answering a question about the repository is sent to "
    "the lines a statement rests on when the question's words match the statement's, so "
    "the pages exist for the questions the code's own names do not answer. Write each "
    "statement in the words someone who has not read the code would ask in, the words of "
    "the users, the UI, the docs or the business, and put the code's name for the thing "
    "beside them. Do not restate what a file's name and signatures already say.\n\n"
    "Each page is `<subject>.md`, lower case with hyphens. It starts with `# ` and its "
    "title, then one sentence saying what the page covers, then its sections. Keep a page "
    "under %(limit)d characters of text, not counting the source comments. Write every "
    "paragraph and list item on one line, with no line numbers in the text.\n\n"
    "Start with a page for each of these, in this order, unless the repository has nothing "
    "for one (a repository of documents has no request path): %(base)s. Keep each short "
    "when the front door document already says it, and cite its lines rather than repeat "
    "it.\n\n"
    "State only what the files show. After each statement, name the lines it rests on in "
    "a comment of its own, <!-- source: path/to/file#L10-L24 -->, with the narrowest range "
    "that settles it. Put each statement on a line of its own, with its comment at the end "
    "of that line; where a line holds more than one, the comment goes after its own "
    "statement, before the next one, because a comment is about the text since the comment "
    "before it, and a statement that rests on several places takes several comments in a "
    "row. A class or method declaration is a narrow range only when the statement is about "
    "that declaration; a statement about what the code does names the lines that do it. "
    "A statement with no comment "
    "is never checked and sends no one anywhere, so leave out what no lines settle. "
    "`repo-brief update` records what the lines say and follows them when they move, and "
    "`repo-brief preflight` names the statements whose lines changed; recheck those, "
    "rewrite what no longer holds, and run `repo-brief pages --confirm`."
)


def prompt(areas=(), asked=()) -> str:
    """The instructions for the user's agent.

    `areas` is where the code is, largest first, and `asked` the questions the
    read plan missed, as `evaluate.missed` returns them.
    """
    base = "; ".join(
        "**%s** (%s)" % (subject, purpose) for subject, purpose in BASE_PAGES
    )
    text = PROMPT % {"dir": DIR, "limit": PAGE_LIMIT, "pages": MAX_PAGES, "base": base}
    if areas:
        text += (
            "\n\nThe areas of this repository, largest first, as places to start; a page "
            "can cover one, part of one, or a flow across several: %s."
            % ", ".join("`%s`" % area for area in areas)
        )
    if asked:
        text += (
            "\n\nThen write at most %d further pages, for these questions; fewer, each "
            "true, are worth more. A question that repeats one already answered needs no "
            "page.\n\nThese questions were asked about this repository, and the read plan "
            "the tools give an agent did not point at the files that answered them. Write the "
            % MAX_PAGES
            + "pages for the ones that recur or that plain words reach badly, more than one "
            "question to a page when they are one subject. The files after each question "
            "are where the answer was found, not the whole subject:\n"
            + "\n".join(
                "- %s (%s)" % (item["question"], ", ".join(item["files"]))
                for item in asked
            )
        )
    else:
        text += (
            "\n\nStop at those five: no question from the log says which other subject "
            "someone asks about, and a page nobody's words reach is a page to keep true "
            "for nothing."
        )
    return text


def paths(root: Path) -> list[Path]:
    return sorted((Path(root) / DIR).glob("*.md"))


def title(text: str, fallback: str = "") -> str:
    found = TITLE_RE.search(text)
    return found.group(1) if found else fallback


def _where(path: Path) -> str:
    return "pages/%s" % path.name


def _refresh(
    root: Path, decide=None, every: bool = False, keep: bool = True
) -> list[tuple[Path, str, list[dict]]]:
    """Every page run through `sources.refresh`: its path, its text after, each comment's result.

    With `keep`, a page whose comments were recorded, followed or confirmed is
    written back.
    """
    out = []
    for path in paths(root):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        kept, results = sources.refresh(root, text, decide, every)
        if keep and kept != text:
            path.write_text(kept, encoding="utf-8")
        out.append((path, kept, results))
    return out


def _problems(pages) -> list[str]:
    messages = []
    for path, text, results in pages:
        unread = sources.unreadable(text)
        if unread:
            messages.append(
                "%s: %d source comment(s) could not be read; each must be "
                "<!-- source: path#L10-L24 -->" % (_where(path), unread)
            )
        messages.extend(sources.problems(results, _where(path), "pages"))
    return messages


def update(root: Path) -> tuple[list[dict], list[str]]:
    """Record and follow every page's source comments, for `update`.

    Returns every comment's result and what is left to warn about, read after
    the recording so a comment just recorded is not named as one to record.
    """
    pages = _refresh(root)
    return [item for _path, _text, results in pages for item in results], stale(root)


def stale(root: Path) -> list[str]:
    """What `preflight` says about the pages' source comments. Writes nothing."""
    return _problems(_refresh(root, keep=False))


def confirm(root: Path, refs=()) -> tuple[list[dict], list[str]]:
    """Record changed lines again, on the word of whoever rechecked the statements."""
    pages = _refresh(root, sources.accepting(refs))
    return [item for _path, _text, results in pages for item in results], _problems(pages)


def check(root: Path, every: bool = False, ask=None) -> tuple[list[dict], list[str]]:
    """Ask the check command about the statements whose lines changed, or about every one."""
    pages = _refresh(root, checker.decider(root, ask), every)
    return [item for _path, _text, results in pages for item in results], _problems(pages)


def listing(root: Path) -> list[dict]:
    """Each page's name, title, size as read, and how many of its statements need a recheck."""
    rows = []
    for path, text, results in _refresh(root, keep=False):
        rows.append({
            "name": path.stem,
            "title": title(text, path.stem),
            "chars": len(sources.strip(text)),
            "statements": len(results),
            "flagged": sum(
                1 for item in results if item["status"] in (sources.CHANGED, sources.MISSING)
            ),
        })
    return rows


def statements(root: Path) -> list[dict]:
    """The statements `context` may rank: each with the lines it rests on, where they are now.

    One whose lines changed or do not resolve is left out until someone
    rechecks it: it would send a reader to lines that may no longer say it.
    """
    out = []
    for path, _text, results in _refresh(root, keep=False):
        for item in results:
            if item["status"] in (sources.CHANGED, sources.MISSING) or not item["text"]:
                continue
            out.append({
                "page": path.stem, "text": item["text"], "path": item["path"],
                "start": item["start"], "end": item["end"],
            })
    return out


def read(root: Path, name: str) -> str:
    """One page as a reader should get it: each comment as the place to read, `[path:10-24]`.

    "" when there is no such page.
    """
    if not re.fullmatch(r"[\w.-]+", name):
        return ""
    try:
        text = (Path(root) / DIR / ("%s.md" % name)).read_text(encoding="utf-8")
    except OSError:
        return ""
    # Followed first, so a range that moved since the last `update` is cited where it is.
    return sources.cite(sources.refresh(root, text)[0])
