"""The project overview: a cheap, always-current spec of the repo.

Two halves, deliberately separate:

- **Facts** are derived from the tree on every `update`: stack, layout, areas
  and their dependencies, entry points, tests, docs, commands. No model call,
  no judgement, never stale.
- **Written** is the part a model writes (purpose, flows, glossary) and an
  update must not clobber. It lives between two markers and is carried over
  until someone rewrites it. repo-brief runs no model: the user's own agent
  writes it, from the instructions `overview --prompt` prints. A statement can
  name the lines it rests on; `sources` records them, and `preflight` names the
  statements whose lines changed.

A server sends the written half in its instructions, so a client's agent starts
from the repo's words instead of rediscovering them.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from pathlib import Path

from . import catalog, checker, graph as graph_mod, sources

OVERVIEW = ".repo-brief/overview.md"
WRITTEN_START = "<!-- written:start -->"
WRITTEN_END = "<!-- written:end -->"
DIGEST_RE = re.compile(r"<!-- facts: ([0-9a-f]+) -->")
MAIN_SCENE_RE = re.compile(r'^run/main_scene="([^"]+)"', re.M)
UNWRITTEN = "_Not written yet."
PLACEHOLDER = (
    "%s\n%s Your agent fills this section: what the project is for, the main flows,\n"
    "and the words the domain uses (`repo-brief overview --prompt` prints its instructions).\n"
    "`repo-brief update` keeps it._\n%s" % (WRITTEN_START, UNWRITTEN, WRITTEN_END)
)
# A server's instructions carry the written section, and Claude Code keeps the
# first 4,096 characters of them.
WRITE_LIMIT = 2400
PROMPT = (
    "Fill in the written section of this repository's overview, .repo-brief/overview.md: "
    "replace the text between the %s and %s markers and leave the rest of the file as it "
    "is. Agents that answer questions about this repository get the section at the start of "
    "every session, before they search, so it should help them turn a question into the "
    "right search. Cover, in this order: what the project is for and who uses it, in two or "
    "three sentences; the words the domain uses, as a list: each term that users, the UI, "
    "the docs or the business use, in the words and language they use, with the name the "
    "code gives it (package, class, table, message key) where that differs; then the main "
    "flows, briefly. Take the terms from the code, the UI text and the docs, and state only "
    "what the files show. Keep it under %d characters of Markdown, with no line numbers "
    "in the text. After each statement that a file settles, name the lines it rests on in "
    "a comment of its own, <!-- source: path/to/file#L10-L24 -->, with the narrowest range "
    "that settles it. Put the comment right after the statement, not at the end of the "
    "line: a comment is about the text since the comment before it, and a statement that "
    "rests on several places takes several comments in a row. `repo-brief update` records what those lines say and follows them "
    "when they move, and `repo-brief preflight` names the statements whose lines changed. "
    "The comments do not count toward the limit and are not sent to agents."
    % (WRITTEN_START, WRITTEN_END, WRITE_LIMIT)
)
BIG_DIRS = {"project", "src", "app", "packages", "modules", "apps", "lib"}


def _digest(text: str) -> str:
    return hashlib.blake2b(text.encode("utf-8"), digest_size=8).hexdigest()


def _written(existing: str) -> str:
    """The written block to keep; the current placeholder while none is written.

    An earlier version's placeholder says "not written yet" in other words, and
    is replaced like this one.
    """
    if WRITTEN_START in existing and WRITTEN_END in existing:
        start = existing.index(WRITTEN_START)
        end = existing.index(WRITTEN_END) + len(WRITTEN_END)
        block = existing[start:end]
        if not block[len(WRITTEN_START):-len(WRITTEN_END)].strip().startswith(UNWRITTEN):
            return block
    return PLACEHOLDER


def _summary(root: Path, detected) -> str:
    """The first real paragraph of the front-door doc, then the hard facts."""
    lead = ""
    if detected.index:
        try:
            text = (root / detected.index).read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        for block in re.split(r"\n\s*\n", text):
            stripped = block.strip()
            if not stripped or stripped.startswith(("#", "<!--", "---", "|", "```")):
                continue
            if stripped.startswith("[!["):
                continue
            lead = re.sub(r"\s+", " ", stripped)
            break
    languages = ", ".join("%s %d" % (lang, count) for lang, count in detected.languages[:4])
    parts = []
    if lead:
        parts.append(lead[:600])
    parts.append(
        "%d files: %s. Product code in %s."
        % (detected.total_files, languages or "no detected languages", ", ".join(
            "`%s`" % path for path in detected.source_roots
        ) or "no single source root")
    )
    return "\n\n".join(parts)


def _top_dirs(files) -> list[tuple[str, int]]:
    counts: Counter = Counter()
    for relative in files:
        parts = relative.parts
        if not parts:
            continue
        key = parts[0]
        if key in BIG_DIRS and len(parts) > 1:
            key = "%s/%s" % (parts[0], parts[1])
        counts[key] += 1
    return counts.most_common(12)


def _area_rows(units, edges, areas) -> tuple[list[tuple[str, int]], list[tuple[str, str, int]]]:
    counts: Counter = Counter()
    for unit in units:
        area = areas.get(unit.path) or "(root)"
        counts[area] += 1
    deps: Counter = Counter()
    for edge in edges:
        source = areas.get(edge.source) or "(root)"
        target = areas.get(edge.target) or "(root)"
        if source != target:
            deps[(source, target)] += 1
    return counts.most_common(20), deps.most_common(15)


def _entry_points(root: Path, detected) -> list[str]:
    lines = []
    project = next((rel for rel in ("project.godot", "godot/project.godot") if rel in detected.paths), "")
    if project:
        try:
            text = (root / project).read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        scene = MAIN_SCENE_RE.search(text)
        if scene:
            lines.append("- Main scene: `%s`" % scene.group(1))
        if detected.autoloads:
            listed = ", ".join(
                "`%s`" % name for name in sorted(detected.autoloads)[:12]
            )
            lines.append("- Autoloads: %s" % listed)
    if detected.source_roots:
        lines.append(
            "- Source roots: %s" % ", ".join("`%s`" % path for path in detected.source_roots)
        )
    if detected.manifests:
        lines.append("- Manifests: %s" % ", ".join("`%s`" % rel for rel in detected.manifests))
    return lines or ["- None detected."]


def facts(root: Path, adapter, detected, units) -> str:
    edges, areas = graph_mod.build(root, adapter, units, detected.source_root, detected.autoloads)
    area_rows, deps = _area_rows(units, edges, areas)
    kinds = Counter(unit.kind for unit in units)
    lines = [
        "## Summary",
        "",
        _summary(root, detected),
        "",
        "## Stack",
        "",
        "| What | Value |",
        "|---|---|",
        "| Languages | %s |" % (", ".join(
            "%s %d" % (lang, count) for lang, count in detected.languages[:8]
        ) or "none detected"),
        "| Manifests | %s |" % (", ".join("`%s`" % rel for rel in detected.manifests) or "none"),
        "| CI | %s |" % (", ".join("`%s`" % rel for rel in detected.ci[:6]) or "none"),
        "| Units | %d (%s) |" % (
            len(units),
            ", ".join("%s %d" % (kind, count) for kind, count in kinds.most_common()),
        ),
        "",
        "## Layout",
        "",
        "| Directory | Files |",
        "|---|---:|",
    ]
    lines += ["| `%s` | %d |" % (name, count) for name, count in _top_dirs(detected.files)]
    lines += ["", "## Areas", "", "| Area | Units |", "|---|---:|"]
    lines += ["| `%s` | %d |" % (name, count) for name, count in area_rows]
    if deps:
        lines += ["", "Dependencies:", ""]
        lines += [
            "- `%s` → `%s` (%d)" % (source, target, count)
            for (source, target), count in deps
        ]
    lines += ["", "## Entry points", ""]
    lines += _entry_points(root, detected)
    lines += ["", "## Tests", ""]
    if detected.test_dirs:
        lines += ["- %s" % ", ".join("`%s`" % path for path in detected.test_dirs)]
        lines += ["- %d test unit(s)" % kinds.get("test", 0)]
    else:
        lines.append("- None detected.")
    lines += ["", "## Docs", ""]
    lines += [
        "- Decisions: %s" % (
            "`%s`" % (detected.decisions_dir or detected.decisions_file)
            if (detected.decisions_dir or detected.decisions_file)
            else "none detected"
        ),
        "- Status: %s" % ("`%s`" % detected.status if detected.status else "none detected"),
        "- Changelog: %s" % ("`%s`" % detected.changelog if detected.changelog else "none detected"),
        "- Open work: %s" % (
            ", ".join("`%s`" % rel for rel in detected.open_work) or "none detected"
        ),
        "- Front door: %s" % ("`%s`" % detected.index if detected.index else "none detected"),
        "- Archive: %s" % (", ".join("`%s`" % rel for rel in detected.archived) or "none"),
    ]
    items = catalog.commands(catalog.load(root))
    if items:
        lines += ["", "## Commands", ""]
        groups: dict[str, list[dict]] = {}
        for item in items:
            groups.setdefault(item.get("group", "manual"), []).append(item)
        for group in catalog.GROUPS:
            if group == "brief" or group not in groups:
                continue
            reach = "run in trusted repos" if catalog.ORCHESTRATOR[group] == "trusted" else "never run"
            examples = ", ".join("`%s`" % item["name"] for item in groups[group][:8])
            more = "" if len(groups[group]) <= 8 else " (+%d more)" % (len(groups[group]) - 8)
            lines.append("- **%s** (%s): %s%s" % (group, reach, examples, more))
    return "\n".join(lines).rstrip() + "\n"


def write(root: Path, adapter, detected, units) -> tuple[Path, bool]:
    target = root / OVERVIEW
    existing = target.read_text(encoding="utf-8") if target.is_file() else ""
    body = facts(root, adapter, detected, units)
    digest = _digest(body)
    kept, _results = sources.refresh(root, _written(existing))
    text = (
        "# Overview — %s\n\n"
        "<!-- Generated by `repo-brief update`; the facts are rewritten, the written "
        "section is kept. -->\n"
        "<!-- facts: %s -->\n\n%s\n%s\n"
        % (root.name, digest, body, kept)
    )
    changed = text != existing
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target, changed


def short(root: Path) -> str:
    """The first paragraph of the Summary, for a server's instructions."""
    try:
        text = (root / OVERVIEW).read_text(encoding="utf-8")
    except OSError:
        return ""
    if "## Summary" not in text:
        return ""
    rest = text.split("## Summary", 1)[1]
    for block in re.split(r"\n\s*\n", rest):
        block = block.strip()
        if block and not block.startswith(("#", "<!--")):
            return re.sub(r"\s+", " ", block)[:600]
    return ""


def written(root: Path) -> str:
    """The written half, for a server's instructions; "" until someone writes it."""
    try:
        text = (root / OVERVIEW).read_text(encoding="utf-8")
    except OSError:
        return ""
    block = _written(text)
    if block == PLACEHOLDER:
        return ""
    return sources.strip(block[len(WRITTEN_START):-len(WRITTEN_END)]).strip()


def stale(root: Path) -> list[str]:
    """What `preflight` says about the written half's source comments."""
    try:
        text = (root / OVERVIEW).read_text(encoding="utf-8")
    except OSError:
        return []
    _text, results = sources.refresh(root, _written(text))
    return sources.problems(results)


def _recheck(root: Path, decide, every: bool = False) -> list[dict]:
    """Run a recheck over the written half's source comments and keep what it accepted."""
    target = root / OVERVIEW
    try:
        text = target.read_text(encoding="utf-8")
    except OSError:
        return []
    block = _written(text)
    if block == PLACEHOLDER:
        return []
    kept, results = sources.refresh(root, block, decide, every)
    if kept != block:
        target.write_text(text.replace(block, kept, 1), encoding="utf-8")
    return results


def confirm(root: Path, refs=()) -> list[dict]:
    """Record changed lines again, on the word of whoever rechecked the statements.

    `refs` narrows it to the statements resting on those files or ranges.
    """
    wanted = set(refs)
    return _recheck(
        root, lambda item: not wanted or item["ref"] in wanted or item["path"] in wanted
    )


def check(root: Path, every: bool = False, ask=checker.ask) -> list[dict]:
    """Ask the check command about the statements whose lines changed, or about every one.

    A statement it calls supported is recorded again, at the lines it named.
    Any other answer leaves the comment alone and becomes the result's reason.
    """
    def decide(item):
        answer = ask(root, item)
        if answer["verdict"] == checker.SUPPORTED:
            return answer.get("range") or True
        item["reason"] = ("%s: %s" % (answer["verdict"], answer.get("reason", ""))).rstrip(": ")
        return None

    return _recheck(root, decide, every)
