"""Command line: init, update, index, context, search, graph, archive, preflight,
doctor, scaffold, profile, writing, skill, trust, overview, pages, facts, tools, serve, log,
connect, hook."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import types
from collections import Counter
from pathlib import Path

from repobrief import archive as archive_mod
from repobrief import catalog as catalog_mod
from repobrief import facts as facts_mod
from repobrief import graph as graph_mod
from repobrief import hooks as hooks_mod
from repobrief import index as index_mod
from repobrief import changes as changes_mod
from repobrief import checker, kernel, log as log_mod, overview as overview_mod, render, trust
from repobrief import pages as pages_mod
from repobrief import sources as sources_mod
from repobrief.adapters.generic import GenericAdapter
from repobrief.cache import ignore_local_files
from repobrief.serve import settings as serve_settings
from repobrief.contract import Adapter
from repobrief.detect import (
    CAPTURE_DIR,
    DEFAULT_ARCHIVE,
    LOCAL_FILE,
    NOTES_DOC,
    SKILL_NAMES,
    SKILL_TARGET_DIR,
    STATE_DIR,
    WRITING_DOC,
    detect,
    profile_drift,
)
from repobrief.templates import (
    ADAPTER_TEMPLATE,
    LOCAL_ADAPTER_TEMPLATE,
    NOTES_TEMPLATE,
    PROFILE_TEMPLATE,
    WRITING_TEMPLATE,
)

DEFAULT_ADAPTER = "tools/brief_adapter.py"
# A local-only repo keeps its adapter and profile in the state directory,
# which `init --local` excludes from git.
LOCAL_ADAPTER = ".repo-brief/adapter.py"
# Skills are versioned with the tool and checked for drift. `document` owns the
# writing loop; `retrieve` owns the reading loop. SKILL_NAMES and
# SKILL_TARGET_DIR (`.claude/skills`, which Claude Code, the Agent SDK and
# OpenCode all read) come from detect, which hides them in a local setup.
SKILLS_DIR = Path(__file__).resolve().parent / "skills"
# Where earlier versions installed them. OpenCode prefers this folder to
# `.claude/skills/`, so a copy left behind would hide every later update.
OLD_SKILL_TARGET_DIR = ".opencode/skills"


def skill_path(name: str) -> str:
    return "%s/%s/SKILL.md" % (SKILL_TARGET_DIR, name)


def old_skill_path(name: str) -> str:
    return "%s/%s/SKILL.md" % (OLD_SKILL_TARGET_DIR, name)


def skill_source(name: str) -> Path:
    return SKILLS_DIR / name / "SKILL.md"


def _skill_files(root: Path):
    for name in SKILL_NAMES:
        yield name, root / skill_path(name), skill_source(name)


def _old_skill_copies(root: Path) -> list[str]:
    """Copies an earlier `repo-brief skill` left in `.opencode/skills/`.

    Only real files count. A path through a symlink -- `.opencode/skills`
    linked to `.claude/skills` so two tools share one copy -- is someone's
    deliberate setup, and deleting through it could delete the current skill.
    """
    top = root.resolve()
    found = []
    for name in SKILL_NAMES:
        path = top / old_skill_path(name)
        current = (top / skill_path(name)).resolve()
        if path.is_file() and path.resolve() == path and path != current:
            found.append(old_skill_path(name))
    return found


def _remove_old_skill(root: Path, rel: str) -> None:
    """Delete an old copy, then each directory that leaves empty, up to the root."""
    top = root.resolve()
    path = top / rel
    path.unlink()
    for parent in path.parents:
        if parent == top:
            break
        try:
            parent.rmdir()
        except OSError:
            break


def _install_skills(root: Path, overwrite: bool = True) -> list[str]:
    """Write the shipped skills, then remove old copies OpenCode would prefer."""
    changed = []
    for name, target, source in _skill_files(root):
        if overwrite or not target.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
            changed.append("wrote %s" % skill_path(name))
    for rel in _old_skill_copies(root):
        _remove_old_skill(root, rel)
        changed.append("removed %s (old location; OpenCode would prefer it to %s/)" % (rel, SKILL_TARGET_DIR))
    return changed


TODO_RE = re.compile(r"#\s*TODO", re.M)
# Any ISO date near the top counts. Repos spell this differently -- `**Updated:**`,
# `Updated:`, frontmatter `date:` -- and the question is only whether the doc
# still carries evidence of when it was last true.
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
DATE_HEAD_LINES = 15
# A query that names the past is asking for the archive. These are explicit
# enough not to fire by accident; `old` and `past` are not on the list.
ARCHIVE_WORDS = {"archive", "archived", "archiving", "history", "historical", "superseded", "legacy"}


def adapter_paths(root: Path) -> list[Path]:
    """Where an adapter may live, most specific first."""
    return [root / LOCAL_ADAPTER, root / DEFAULT_ADAPTER]


def load_adapter(root: Path, explicit: str | None = None) -> Adapter:
    """The repo's adapter, or the generic one.

    Trust is not consulted: the adapter is how repo-brief reads the repo, and
    trust only covers running the repo's scripts (SPEC.md, "Trust"). The
    adapter is Python, so reading an unfamiliar repo runs it.
    """
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    candidates.extend(adapter_paths(root))
    for path in candidates:
        if not path.is_file():
            continue
        # Compile the source directly. Python's `.pyc` key is size plus mtime
        # in whole seconds, so an adapter edited twice within a second can be
        # read stale; the facts cache hashes the source, and must hash what
        # actually runs.
        try:
            code = compile(path.read_bytes(), str(path), "exec")
        except OSError:
            continue
        module = types.ModuleType("repo_brief_local_adapter")
        module.__file__ = str(path)
        exec(code, module.__dict__)
        local = getattr(module, "Adapter", None)
        if isinstance(local, type) and issubclass(local, Adapter):
            return local()
    return GenericAdapter()


def _archivable(root: Path, adapter, detected, units, state) -> int:
    """How many docs `repo-brief archive` would list.

    The rules need each file's text to see which docs it mentions. With the
    index on, units arrive without text, and only a file that uses the word
    `md` can mention a doc, so only those are read.
    """
    if state is not None:
        mentions = state.paths_with_word("md")
        for unit in units:
            if not unit.text and unit.path in mentions:
                unit.text = state.text(unit.path)
    edges, _areas = graph_mod.build(root, adapter, units, detected.source_root, detected.autoloads)
    return len(archive_mod.candidates(root, adapter, units, edges, adapter.canonical(root)))


def _report_archivable(root: Path, adapter, detected, units, state) -> None:
    count = _archivable(root, adapter, detected, units, state)
    if count:
        print("%d doc(s) look archivable; run `repo-brief archive`" % count, file=sys.stderr)


def _map_markdown(root: Path, adapter, detected, units) -> tuple[str, str]:
    edges, _areas = graph_mod.build(root, adapter, units, detected.source_root, detected.autoloads)
    options = {"edges": edges, "coverage": _coverage_by_source(units)}
    structure = render.render_map(
        detected,
        units,
        adapter.decisions(root),
        adapter.open_work(root),
        adapter.name,
        descriptions=False,
        **options,
    )
    digest = render.structure_digest(structure)
    markdown = render.stamp(
        render.render_map(
            detected,
            units,
            adapter.decisions(root),
            adapter.open_work(root),
            adapter.name,
            **options,
        ),
        digest,
    )
    return markdown, digest


def _use_index(root: Path, adapter, force: bool = False, build: bool = False):
    """Units for the map and context, plus the live index when one applies.

    The index is opt-in: it is used when its file exists, and only `build`
    (the `--index` flag) creates it. `REPO_BRIEF_NO_INDEX` skips it for one run,
    to compare against the full scan.
    """
    if os.environ.get("REPO_BRIEF_NO_INDEX"):
        return adapter.units(root), None, {}
    units, state, stats = index_mod.ensure(root, adapter, force=force, build=build)
    if state is not None:
        # Tests are the one kind whose text the coverage map still needs.
        for unit in units:
            if unit.kind == "test" and not unit.text:
                unit.text = state.text(unit.path)
    return units, state, stats


def cmd_index(args) -> int:
    root = Path(args.root).resolve()
    adapter = load_adapter(root, args.adapter)
    detected = adapter.detected(root) if isinstance(adapter, GenericAdapter) else detect(root)
    units, state, stats = _use_index(root, adapter, force=getattr(args, "rebuild", False))
    try:
        markdown, digest = _map_markdown(root, adapter, detected, units)
        target = root / STATE_DIR / "map.md"

        if args.check:
            if not target.is_file():
                print("stale: %s/%s is missing" % (STATE_DIR, "map.md"), file=sys.stderr)
                return 1
            stored = target.read_text(encoding="utf-8")
            found = render.STRUCTURE_RE.search(stored)
            if found is None or found.group(1) != digest:
                print("stale: run `repo-brief index`", file=sys.stderr)
                return 1
            note = "ok: map structure is current (%d units)" % len(units)
            if stored != markdown:
                note += "; descriptions and line numbers refresh on the next index"
            print(note)
            return 0

        target.parent.mkdir(parents=True, exist_ok=True)
        ignore_local_files(target.parent)
        target.write_text(markdown, encoding="utf-8")
        (target.parent / "cache.json").write_text(
            json.dumps(
                {"adapter": adapter.name, "detected": detected.to_dict(), "units": [u.path for u in units]},
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        print("indexed %d units, %d decisions, %d open items -> %s/map.md"
              % (len(units), len(adapter.decisions(root)), len(adapter.open_work(root)), STATE_DIR))
        if stats.get("files"):
            print(_index_line(stats))
        _report_archivable(root, adapter, detected, units, state)
        return 0
    finally:
        if state is not None:
            state.close()


def _index_line(stats: dict) -> str:
    if not stats.get("files") and not stats.get("parsed"):
        return "index: off (turn it on with `repo-brief update --index`)"
    return "index: %d files (%d kept, %d parsed in %ss)" % (
        stats.get("files", 0),
        stats.get("kept", 0),
        stats.get("parsed", 0),
        stats.get("seconds", 0),
    )


def _coverage_by_source(units) -> dict:
    """Invert test->sources into source->tests for the map."""
    reverse: dict[str, list] = {}
    for test, sources in kernel.tests_for(units).items():
        for source in sources:
            reverse.setdefault(source, []).append(test)
    for tests in reverse.values():
        tests.sort()
    return reverse


def cmd_context(args) -> int:
    root = Path(args.root).resolve()
    adapter = load_adapter(root, args.adapter)
    query = " ".join(args.query)
    archived = args.archived or bool(set(kernel.tokenize(query)) & ARCHIVE_WORDS)
    units, state, _stats = _use_index(root, adapter)
    try:
        context = kernel.build_context(
            root, adapter, query, args.limit, archived=archived, units=units, usage_index=state
        )
    finally:
        if state is not None:
            state.close()
    pointer = facts_mod.hint(root, adapter, query, tool="repo-brief facts")
    if pointer:
        context["facts"] = pointer
    if args.json:
        print(json.dumps({k: v for k, v in context.items() if k != "top_paths"}, indent=2))
    elif args.brief:
        print(render.render_brief(context))
    else:
        print(render.render_full(context))
    return 0


def cmd_search(args) -> int:
    root = Path(args.root).resolve()
    adapter = load_adapter(root, args.adapter)
    query = " ".join(args.query)
    units, state, _stats = _use_index(root, adapter)
    try:
        found = kernel.search(root, adapter, query, args.limit, units=units, usage_index=state)
    finally:
        if state is not None:
            state.close()
    if args.json:
        print(json.dumps(found, indent=2))
    else:
        print(render.render_search(found))
    return 0


def _unresolved_references(root: Path, units) -> list[tuple[str, str]]:
    """`res://` paths a file names that are not on disk.

    The old indexer had this as `--check-refs`; it is the one integrity check
    a derived map cannot do for you, because it compares the source to itself.
    """
    from repobrief.parsers import ref_to_repo

    broken = []
    for unit in units:
        refs = list(unit.fields.get("loads") or []) + list(unit.fields.get("scripts") or [])
        for ref in refs:
            target = ref_to_repo(ref) if ref.startswith("res://") else ref
            if not target or any(token in target for token in "%{}*$"):
                # A formatted path is built at runtime; it cannot be checked statically.
                continue
            if not (root / target).is_file():
                broken.append((unit.path, target))
    return sorted(set(broken))


def cmd_graph(args) -> int:
    root = Path(args.root).resolve()
    adapter = load_adapter(root, args.adapter)
    detected = adapter.detected(root) if isinstance(adapter, GenericAdapter) else detect(root)
    units, state, _stats = _use_index(root, adapter)
    try:
        if not args.archived:
            units = [unit for unit in units if unit.kind != "archive"]
        edges, areas = graph_mod.build(root, adapter, units, detected.source_root, detected.autoloads)

        modes = sum(
            bool(value) for value in (args.area, args.task, args.hubs, args.dependents, args.changed)
        )
        if modes > 1:
            print("use only one of an area, --task, --hubs, --dependents or --changed", file=sys.stderr)
            return 2

        if args.kinds:
            kinds = tuple(part.strip() for part in args.kinds.split(",") if part.strip())
        else:
            kinds = graph_mod.ALL_KINDS if args.all else graph_mod.DEFAULT_KINDS

        if args.dependents:
            found = graph_mod.dependents(units, edges, args.dependents, kinds)
            print(json.dumps(found, indent=2) if args.json else graph_mod.render_dependents(found))
            return 0 if found["targets"] else 1
        if args.changed:
            paths, problem = changes_mod.changed_files(root, args.changed)
            if problem:
                print(problem, file=sys.stderr)
                return 2
            found = graph_mod.reach(units, edges, paths, kernel.tests_for(units), kinds)
            print(json.dumps(found, indent=2) if args.json else graph_mod.render_reach(found, args.changed))
            return 0
        if args.task:
            context = kernel.build_context(
                root, adapter, args.task, args.limit, units=units, usage_index=state
            )
            found = graph_mod.task_graph(context, edges, kinds)
        elif args.hubs:
            found = graph_mod.hub_graph(units, edges, areas, detected.autoloads)
        elif args.area:
            found = graph_mod.area_graph(units, edges, areas, args.area, kinds)
        else:
            found = graph_mod.package_graph(units, edges, areas, kinds)
    finally:
        if state is not None:
            state.close()

    if args.json:
        print(json.dumps(
            {"title": found["title"], "kinds": found["kinds"], "nodes": found["nodes"], "edges": found["edges"]},
            indent=2,
        ))
    else:
        print(graph_mod.mermaid(found))
    return 0


def cmd_archive(args) -> int:
    root = Path(args.root).resolve()
    adapter = load_adapter(root, args.adapter)

    if args.apply:
        if not args.paths:
            print("usage: repo-brief archive --apply <path> [<path> ...]", file=sys.stderr)
            return 2
        return archive_mod.apply(root, adapter, args.paths, dry_run=args.dry_run)

    if args.paths:
        print("paths need --apply: repo-brief archive --apply <path> ...", file=sys.stderr)
        return 2

    detected = adapter.detected(root) if isinstance(adapter, GenericAdapter) else detect(root)
    units = adapter.units(root)
    edges, _areas = graph_mod.build(root, adapter, units, detected.source_root, detected.autoloads)
    found = archive_mod.candidates(root, adapter, units, edges, adapter.canonical(root))

    if not found:
        print("nothing looks archivable")
        return 0

    print("%d candidate(s)" % len(found))
    print()
    for item in found:
        print("  %-46s %-18s %s" % (item.path, item.reason, item.detail))
    print()
    print("Move with `repo-brief archive --apply <path> ...` (add --dry-run to preview).")
    return 0


def cmd_preflight(args) -> int:
    root = Path(args.root).resolve()
    adapter = load_adapter(root, args.adapter)
    detected = adapter.detected(root) if isinstance(adapter, GenericAdapter) else detect(root)
    state = root / STATE_DIR
    failures, warnings = [], []

    if not (state / "map.md").is_file():
        failures.append("no map; run `repo-brief index`")
    else:
        print("ok: map present")

    for rel in adapter.canonical(root):
        path = root / rel
        if not path.is_file():
            failures.append("canonical doc missing: %s" % rel)
        else:
            print("ok: %s exists" % rel)

    for rel in adapter.dated(root):
        path = root / rel
        if not path.is_file():
            failures.append("dated doc missing: %s" % rel)
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        head = "\n".join(text.splitlines()[:DATE_HEAD_LINES])
        if DATE_RE.search(head):
            print("ok: %s is dated" % rel)
        else:
            warnings.append("%s has no date in its first %d lines" % (rel, DATE_HEAD_LINES))

    adapter_path = next((path for path in adapter_paths(root) if path.is_file()), None)
    if adapter_path is not None:
        todos = len(TODO_RE.findall(adapter_path.read_text(encoding="utf-8")))
        rel = adapter_path.relative_to(root).as_posix()
        if todos:
            warnings.append("adapter %s has %d unfinished TODO(s)" % (rel, todos))
        else:
            print("ok: adapter %s has no TODOs" % rel)
    else:
        warnings.append("no adapter yet; using the generic one (`repo-brief init` or `scaffold`)")

    old_copies = _old_skill_copies(root)
    for name, target, source in _skill_files(root):
        installed = [skill_path(name)] if target.is_file() else []
        if old_skill_path(name) in old_copies:
            # OpenCode loads this copy first, so it is held to the same standard.
            installed.append(old_skill_path(name))
            warnings.append(
                "skill in the old location: %s (run `repo-brief skill` to move it to %s/)"
                % (old_skill_path(name), SKILL_TARGET_DIR)
            )
        shipped = source.read_text(encoding="utf-8")
        drifted = [rel for rel in installed if (root / rel).read_text(encoding="utf-8") != shipped]
        for rel in drifted:
            failures.append("skill drifted from the shipped copy: %s (run `repo-brief skill`)" % rel)
        if not installed:
            warnings.append("no %s skill; run `repo-brief skill`" % name)
        elif not drifted:
            print("ok: %s skill matches the shipped copy" % name)
            if name == "document" and not (root / WRITING_DOC).is_file():
                failures.append(
                    "skill installed but %s is missing; run `repo-brief writing`" % WRITING_DOC
                )
            if name == "retrieve" and not (root / NOTES_DOC).is_file():
                warnings.append(
                    "retrieve skill installed but %s is missing; run `repo-brief writing --force`"
                    % NOTES_DOC
                )

    if not _decision_paths(adapter, root, detected):
        warnings.append("no decision log detected")

    profile_path = state / "profile.json"
    if not profile_path.is_file():
        warnings.append("no profile; run `repo-brief scaffold`")
    else:
        try:
            stored = json.loads(profile_path.read_text(encoding="utf-8")).get("detected", {})
        except (OSError, ValueError):
            stored = {}
        drift = profile_drift(stored, detected.to_dict())
        if drift:
            warnings.append(
                "profile is stale (%s); run `repo-brief profile`" % ", ".join(drift)
            )
        else:
            print("ok: profile matches detection")

    units = adapter.units(root)
    broken = _unresolved_references(root, units)
    if broken:
        for unit_path, target in broken[:5]:
            print("FAIL: %s points at missing `%s`" % (unit_path, target))
        if len(broken) > 5:
            print("FAIL: ... and %d more" % (len(broken) - 5))
        failures.append("%d unresolved res:// reference(s)" % len(broken))
    else:
        print("ok: all res:// references resolve")

    warnings.extend(overview_mod.stale(root))
    warnings.extend(pages_mod.stale(root))

    edges, _areas = graph_mod.build(root, adapter, units, detected.source_root, detected.autoloads)
    stale_docs = len(archive_mod.candidates(root, adapter, units, edges, adapter.canonical(root)))
    if stale_docs:
        warnings.append("%d doc(s) look archivable; run `repo-brief archive`" % stale_docs)

    for message in failures:
        print("FAIL: %s" % message)
    for message in warnings:
        print("warn: %s" % message)
    return 1 if failures else 0


def cmd_doctor(args) -> int:
    root = Path(args.root).resolve()
    adapter = load_adapter(root, args.adapter)
    detected = adapter.detected(root) if isinstance(adapter, GenericAdapter) else detect(root)

    print("root:      %s" % root)
    print("adapter:   %s" % adapter.name)
    print("files:     %d" % detected.total_files)
    print("parsers:   %s" % ", ".join(detected.parsers) or "none")
    print("manifests: %s" % (", ".join(detected.manifests) or "none"))
    print("source:    %s" % (", ".join(detected.source_roots) or "none"))
    print("decisions: %s" % (detected.decisions_dir or detected.decisions_file or "none"))
    print("status:    %s" % (detected.status or "none"))
    print("open work: %s" % (", ".join(detected.open_work) or "none"))
    print("tests:     %s" % (", ".join(detected.test_dirs) or "none"))
    print("ci:        %d workflow(s)" % len(detected.ci))
    print("autoloads: %s" % (", ".join(sorted(detected.autoloads)) or "none"))
    print("archive:   %s" % (", ".join(detected.archived) or "none"))
    print()
    units = adapter.units(root)
    edges, areas = graph_mod.build(root, adapter, units, detected.source_root, detected.autoloads)
    empty = [unit.path for unit in units if not unit.fields]
    print("units:     %d (%d with no declared fields)" % (len(units), len(empty)))
    print("edges:     %d across %d area(s)" % (len(edges), len({a for a in areas.values() if a})))
    print("decisions: %d parsed" % len(adapter.decisions(root)))
    print("open work: %d parsed" % len(adapter.open_work(root)))
    if index_mod.enabled(root):
        state = index_mod.Index(root).connect()
        try:
            counts = state.counts()
        finally:
            state.close()
        size = index_mod.index_path(root).stat().st_size
        print("index:     %d files, %d words, %.1f MB, built %s"
              % (counts.get("files", 0), counts.get("words", 0), size / 1e6, counts.get("built_at", "?")))
    else:
        print("index:     off (turn it on with `repo-brief update --index`)")
    print("log:       %s" % ("on, %s" % log_mod.path_for(root) if log_mod.enabled(root)
                             else "off (turn it on with `repo-brief log --enable`)"))
    return 0


def scaffold_repo(root: Path, detected, adapter_path: Path, force: bool = False, local: bool = False) -> dict:
    """Write the adapter, profile, writing doc and notes. Shared by `init` and `scaffold`."""
    state = root / STATE_DIR
    state.mkdir(parents=True, exist_ok=True)
    adapter_path.parent.mkdir(parents=True, exist_ok=True)
    name = root.name
    canonical = [
        rel
        for rel in (detected.index, detected.status, detected.changelog, *detected.open_work[:1])
        if rel
    ]
    if local:
        # A local repo never edits this file: it exists so the adapter has a
        # stable name and the repo keeps the same shape as a scaffolded one.
        adapter_path.write_text(LOCAL_ADAPTER_TEMPLATE.format(name=name), encoding="utf-8")
    else:
        adapter_path.write_text(
            ADAPTER_TEMPLATE.format(
                name=name,
                decisions=detected.decisions_dir or detected.decisions_file or "none",
                open_work=", ".join(detected.open_work) or "none",
                canonical=json.dumps(canonical),
            ),
            encoding="utf-8",
        )

    profile_path = state / "profile.json"
    if not profile_path.is_file() or force:
        write_profile(root, detected)

    writing_path = root / WRITING_DOC
    if not writing_path.is_file() or force:
        writing_path.parent.mkdir(parents=True, exist_ok=True)
        writing_path.write_text(_writing_text(detected, canonical), encoding="utf-8")

    notes_path = root / NOTES_DOC
    if not notes_path.is_file():
        notes_path.parent.mkdir(parents=True, exist_ok=True)
        notes_path.write_text(NOTES_TEMPLATE, encoding="utf-8")

    return {"adapter": adapter_path, "profile": profile_path, "canonical": canonical}


def cmd_scaffold(args) -> int:
    root = Path(args.root).resolve()
    detected = detect(root)
    adapter_path = root / DEFAULT_ADAPTER

    if adapter_path.is_file() and not args.force:
        print("adapter already exists: %s (use --force to overwrite)" % adapter_path, file=sys.stderr)
        return 1

    info = scaffold_repo(root, detected, adapter_path, force=args.force)
    skill_changes = _install_skills(root, overwrite=args.force)

    print("wrote %s" % info["adapter"].relative_to(root))
    print("wrote %s" % info["profile"].relative_to(root))
    print("wrote %s" % WRITING_DOC)
    print("wrote %s" % NOTES_DOC)
    for line in skill_changes:
        print(line)
    print()
    if detected.archived:
        print("archive:   %s" % ", ".join(detected.archived))
    else:
        print("archive:   none; `repo-brief archive --apply` will create %s" % DEFAULT_ARCHIVE)
    print("Next: open the adapter and answer the two TODOs.")
    print("Then: `repo-brief context --brief \"<something you'd actually ask>\"`")
    return 0


def write_profile(root: Path, detected) -> Path:
    state = root / STATE_DIR
    state.mkdir(parents=True, exist_ok=True)
    path = state / "profile.json"
    facts = detected.to_dict()
    # The profile is committed, so it must not carry the machine it was made
    # on: an absolute root would go stale in every other checkout.
    facts.pop("root", None)
    path.write_text(
        PROFILE_TEMPLATE.format(
            detected=json.dumps(facts, indent=4, sort_keys=True),
        ),
        encoding="utf-8",
    )
    return path


def cmd_profile(args) -> int:
    """Refresh the recorded facts without touching the adapter.

    `scaffold` writes the profile once. A repo grows a test directory, renames
    its backlog, or swaps a manifest, and the snapshot ages out; this rewrites
    just the facts and leaves the adapter's judgements alone.
    """
    root = Path(args.root).resolve()
    adapter = load_adapter(root, args.adapter)
    detected = adapter.detected(root) if isinstance(adapter, GenericAdapter) else detect(root)
    path = write_profile(root, detected)
    print("wrote %s" % path.relative_to(root))
    return 0


def _open_work_paths(adapter, root: Path, detected) -> list[str]:
    """Files that actually carry open loops, not just the ones detection guessed.

    An adapter may find loops in headings or numbered lists (`known-issues.md`,
    `now.md`); naming those in `writing.md` is the difference between the skill
    knowing where to write and re-discovering the layout every session.
    """
    try:
        found = {item.path for item in adapter.open_work(root)}
    except Exception:
        found = set()
    return sorted(found) or list(detected.open_work)


def _decision_paths(adapter, root: Path, detected) -> str:
    """Where decisions live, by the adapter's records rather than detection's guess.

    An adapter may read decisions out of a table in a planning doc that no
    detection rule would name. Records that all sit in the detected directory
    are cited as that directory, not file by file.
    """
    try:
        found = sorted({item.path for item in adapter.decisions(root)})
    except Exception:
        found = []
    folder = detected.decisions_dir
    if found and not (folder and all(path.startswith(folder + "/") for path in found)):
        return ", ".join(found)
    return folder or detected.decisions_file


def _writing_text(detected, canonical, open_work=(), decisions="") -> str:
    """The conventions doc. Decisions and open work fall back to detection's guess.

    `scaffold_repo` writes it without asking the adapter, and `init` keeps the
    file it finds, so for a new repo the fallback is the whole answer.
    """
    return WRITING_TEMPLATE.format(
        decisions=decisions or detected.decisions_dir or detected.decisions_file or "none yet; add one",
        open_work=", ".join(open_work or detected.open_work) or "none detected",
        canonical=", ".join(canonical) or "none",
        capture=CAPTURE_DIR,
        notes=NOTES_DOC,
        archive=", ".join(detected.archived) or "%s (created on first `archive --apply`)" % DEFAULT_ARCHIVE,
    )


def cmd_writing(args) -> int:
    """Write the conventions the `document` skill reads before it writes anything.

    The shape of a repo's docs is not something a tool can infer reliably, so the
    detected facts are filled in and the judgment is stated once, in one file,
    instead of being re-invented every session.
    """
    root = Path(args.root).resolve()
    path = root / WRITING_DOC
    if path.is_file() and not args.force:
        print("%s exists (use --force to rewrite)" % WRITING_DOC, file=sys.stderr)
        return 1
    adapter = load_adapter(root, args.adapter)
    detected = adapter.detected(root) if isinstance(adapter, GenericAdapter) else detect(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        _writing_text(
            detected,
            adapter.canonical(root),
            _open_work_paths(adapter, root, detected),
            _decision_paths(adapter, root, detected),
        ),
        encoding="utf-8",
    )
    print("wrote %s" % WRITING_DOC)
    notes_path = root / NOTES_DOC
    if not notes_path.is_file():
        # Notes are append-only intake. `--force` refreshes generated docs; it
        # must not erase the limitations an agent already recorded.
        notes_path.parent.mkdir(parents=True, exist_ok=True)
        notes_path.write_text(NOTES_TEMPLATE, encoding="utf-8")
        print("wrote %s" % NOTES_DOC)
    return 0


def cmd_skill(args) -> int:
    """Install the shipped skills, or verify the installed copies.

    The skills travel with the repo so the workflows work on any machine, but
    they are not hand-maintained: `preflight` compares them to the shipped
    files, so an edited copy fails loudly instead of drifting. The repo-specific
    half lives in `docs/meta/writing.md`, which the skills read.

    They go in `.claude/skills/`, the one folder Claude Code, the Agent SDK and
    OpenCode all read. A copy an earlier version left in `.opencode/skills/`
    is removed: OpenCode prefers that folder and would keep loading it.
    """
    root = Path(args.root).resolve()

    if args.check:
        failed = False
        for name, target, source in _skill_files(root):
            if not target.is_file():
                print("missing: %s (run `repo-brief skill`)" % skill_path(name), file=sys.stderr)
                failed = True
            elif target.read_text(encoding="utf-8") != source.read_text(encoding="utf-8"):
                print("drifted: %s (run `repo-brief skill`)" % skill_path(name), file=sys.stderr)
                failed = True
            else:
                print("ok: %s matches the shipped skill" % skill_path(name))
        for rel in _old_skill_copies(root):
            print(
                "old location: %s (run `repo-brief skill` to move it to %s/)" % (rel, SKILL_TARGET_DIR),
                file=sys.stderr,
            )
            failed = True
        return 1 if failed else 0

    for line in _install_skills(root):
        print(line)
    return 0


def _exclude_local(root: Path) -> None:
    """Keep a local-only setup out of git: the state dir, the meta docs and the skills."""
    state = root / STATE_DIR
    state.mkdir(parents=True, exist_ok=True)
    (state / LOCAL_FILE).write_text(
        json.dumps({"include": ["docs/meta"]}, indent=2) + "\n", encoding="utf-8"
    )
    git = ["git", "-C", str(root)]
    found = subprocess.run(
        [*git, "rev-parse", "--git-path", "info/exclude"], capture_output=True, text=True
    )
    if found.returncode != 0:
        print("not a git checkout: nothing to exclude")
        return
    # The skills too: a local setup leaves nothing in `git status`.
    wanted = [STATE_DIR + "/", "docs/meta/"] + [
        "%s/%s/" % (SKILL_TARGET_DIR, name) for name in SKILL_NAMES
    ]
    missing = [
        rel for rel in wanted
        if subprocess.run([*git, "check-ignore", "-q", rel]).returncode
    ]
    if not missing:
        return
    target = root / found.stdout.strip()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(
            "\n# Added by `repo-brief init --local`: local only, kept out of git and the map.\n"
            + "\n".join("/" + rel for rel in missing)
            + "\n"
        )
    print("excluded %s" % ", ".join("/" + rel for rel in missing))


def cmd_init(args) -> int:
    """One command for a repo: adapter, skills, index, map, overview, tools, trust."""
    root = Path(args.root).resolve()
    print("init %s%s" % (root, " (local)" if args.local else ""))
    if args.local:
        _exclude_local(root)

    existing = next((path for path in adapter_paths(root) if path.is_file()), None)
    if existing is None or (args.local and args.force):
        adapter_path = root / (LOCAL_ADAPTER if args.local else DEFAULT_ADAPTER)
        info = scaffold_repo(root, detect(root), adapter_path, force=args.force, local=args.local)
        print("wrote %s" % info["adapter"].relative_to(root))
    else:
        print("adapter: %s" % existing.relative_to(root))

    for line in _install_skills(root, overwrite=True):
        print(line)

    adapter = load_adapter(root, args.adapter)
    detected = adapter.detected(root) if isinstance(adapter, GenericAdapter) else detect(root)

    if not (root / WRITING_DOC).is_file() or args.force:
        path = root / WRITING_DOC
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            _writing_text(
                detected,
                adapter.canonical(root),
                _open_work_paths(adapter, root, detected),
                _decision_paths(adapter, root, detected),
            ),
            encoding="utf-8",
        )
        print("wrote %s" % WRITING_DOC)
    if not (root / NOTES_DOC).is_file():
        path = root / NOTES_DOC
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(NOTES_TEMPLATE, encoding="utf-8")
        print("wrote %s" % NOTES_DOC)

    units, state, stats = _use_index(root, adapter, force=args.rebuild, build=args.index)
    try:
        markdown, _digest = _map_markdown(root, adapter, detected, units)
        state_dir = root / STATE_DIR
        state_dir.mkdir(parents=True, exist_ok=True)
        ignore_local_files(state_dir)
        (state_dir / "map.md").write_text(markdown, encoding="utf-8")
        print("wrote %s/map.md (%d units)" % (STATE_DIR, len(units)))
        write_profile(root, detected)
        tools_path, data, added = catalog_mod.write(root, detected)
        overview_path, _changed = overview_mod.write(root, adapter, detected, units)
        print("wrote %s" % overview_path.relative_to(root))
        print("wrote %s (%d scripts)" % (tools_path.relative_to(root), len(data["detected"])))
        _print_new_scripts(added)
        settings_path = serve_settings.write_defaults(root)
        if settings_path is not None:
            print("wrote %s (settings for serve)" % settings_path.relative_to(root))
    finally:
        if state is not None:
            state.close()

    if args.trust:
        trust.trust(root)
        print("trusted: repo-brief may run this repo's scripts from now on")
    print(_index_line(stats))
    print()
    print("Next: `repo-brief update` when the tree moves, `repo-brief context --brief \"...\"` to ask.")
    if not trust.is_trusted(root):
        print("This repo's scripts stay off until `repo-brief trust`; everything else works without it.")
    return 0


def cmd_update(args) -> int:
    """Refresh everything derived: index, map, profile, overview, tool catalog."""
    root = Path(args.root).resolve()
    adapter = load_adapter(root, args.adapter)
    detected = adapter.detected(root) if isinstance(adapter, GenericAdapter) else detect(root)
    facts_line = ""
    units, state, stats = _use_index(root, adapter, force=args.rebuild, build=args.index)
    # (the facts cache is refreshed below only when it already exists; a tool
    # call or `facts` creates it, like the parse cache)
    try:
        markdown, _digest = _map_markdown(root, adapter, detected, units)
        state_dir = root / STATE_DIR
        state_dir.mkdir(parents=True, exist_ok=True)
        ignore_local_files(state_dir)
        target = state_dir / "map.md"
        previous = target.read_text(encoding="utf-8") if target.is_file() else ""
        target.write_text(markdown, encoding="utf-8")
        (state_dir / "cache.json").write_text(
            json.dumps(
                {"adapter": adapter.name, "detected": detected.to_dict(), "units": [u.path for u in units]},
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        write_profile(root, detected)
        tools_path, data, added = catalog_mod.write(root, detected)
        overview_path, overview_changed = overview_mod.write(root, adapter, detected, units)
        _report_archivable(root, adapter, detected, units, state)
        facts_line = ""
        if facts_mod.enabled(root):
            facts_data, facts_loaded = facts_mod.load(root, adapter, rebuild=args.rebuild)
            facts_line = "facts: %d (%s)" % (len(facts_data["facts"]), facts_loaded)
    finally:
        if state is not None:
            state.close()

    print(_index_line(stats))
    print("map: %s" % ("changed" if markdown != previous else "unchanged"))
    print("overview: %s" % ("changed" if overview_changed else "unchanged"))
    for message in _overview_warnings(root):
        print("warn: %s" % message, file=sys.stderr)
    page_results, page_warnings = _pages_update(root)
    if page_results:
        print("pages: %d source comment(s) in %d page(s)" % (len(page_results), len(pages_mod.paths(root))))
    for message in page_warnings:
        print("warn: %s" % message, file=sys.stderr)
    print("tools: %d scripts, %d new" % (len(data["detected"]), len(added)))
    _print_new_scripts(added)
    if facts_line:
        print(facts_line)
    print("profile: refreshed")
    return 0


def _print_new_scripts(added: list) -> None:
    """Name each new script and where it landed, so a wrong guess is seen once."""
    for item in added:
        print(
            "  new: %-40s -> %-7s (%s)"
            % (item["id"], item["group"], "; ".join(item.get("evidence") or []) or "no evidence")
        )
    if added:
        print("  A wrong group? `repo-brief tools --set <id> <group>` keeps your choice.")


def cmd_trust(args) -> int:
    root = Path(args.root).resolve()
    if args.revoke:
        path = trust.untrust(root)
        print("revoked %s in %s" % (root, path))
    else:
        path = trust.trust(root)
        print("trusted %s in %s" % (root, path))
    return 0


def _confirmed_line(results: list, where: str = "overview") -> str:
    count = sum(1 for item in results if item["status"] == sources_mod.CONFIRMED)
    return "%s: %d statement(s) confirmed" % (where, count)


def _overview_warnings(root: Path) -> list:
    """What `update` says about the written half's sources.

    With a check command set and told to run by itself, the statements whose
    lines changed are rechecked here, and only the ones it did not accept are
    left to warn about.
    """
    if not (checker.auto() and checker.command()):
        return overview_mod.stale(root)
    results = overview_mod.check(root)
    if any(item["status"] == sources_mod.CONFIRMED for item in results):
        print(_confirmed_line(results))
    return sources_mod.problems(results)


def _cmd_overview_sources(args, root: Path) -> int:
    """The flags that recheck source comments or set how they are rechecked."""
    if args.checker is not None:
        target = checker.set_command(args.checker)
        print("check command %s in %s" % ("set" if args.checker.strip() else "removed", target))
    if args.auto_confirm:
        target = checker.set_auto(args.auto_confirm == "on")
        print("auto-confirm %s in %s" % (args.auto_confirm, target))
        if args.auto_confirm == "on" and not checker.command():
            print("it does nothing until a check command is set: `repo-brief overview --checker \"...\"`")
    if args.confirm is None and not args.check:
        return 0
    if args.check:
        if not checker.command():
            print("no check command; set one with `repo-brief overview --checker \"...\"`", file=sys.stderr)
            return 1
        results = overview_mod.check(root, every=args.all)
    else:
        results = overview_mod.confirm(root, args.confirm)
    print(_confirmed_line(results))
    messages = sources_mod.problems(results)
    for message in messages:
        print("warn: %s" % message)
    return 1 if args.check and any(item.get("reason") for item in results) else 0


def _pages_update(root: Path) -> tuple:
    """What `update` does with the pages: the overview's rule, for their comments."""
    if not (checker.auto() and checker.command()):
        return pages_mod.update(root)
    results, messages = pages_mod.check(root)
    if any(item["status"] == sources_mod.CONFIRMED for item in results):
        print(_confirmed_line(results, "pages"))
    return results, messages


def _page_areas(root: Path, adapter) -> list:
    """Where the code is, largest first, each with a folder to start from.

    An area's bare name (`web`, `src`) said too little to choose a page by; a
    count and one of its folders say where to look.
    """
    detected = adapter.detected(root) if isinstance(adapter, GenericAdapter) else detect(root)
    units, state, _stats = _use_index(root, adapter)
    try:
        _edges, areas = graph_mod.build(root, adapter, units, detected.source_root, detected.autoloads)
    finally:
        if state is not None:
            state.close()
    counts: Counter = Counter()
    folders: dict = {}
    for unit in units:
        area = areas.get(unit.path)
        if not area:
            continue
        counts[area] += 1
        folders.setdefault(area, Counter())[str(Path(unit.path).parent)] += 1
    return [
        "%s (%d file(s), e.g. %s)" % (area, count, folders[area].most_common(1)[0][0])
        for area, count in counts.most_common(pages_mod.MAX_PAGES)
    ]


def cmd_pages(args) -> int:
    root = Path(args.root).resolve()
    if args.prompt:
        from repobrief import evaluate

        adapter = load_adapter(root, args.adapter)
        asked = []
        if args.asked and log_mod.imported_asks(root):
            print(
                "reading up to %d question(s) from the log; a miss takes a few seconds each"
                % args.asked, file=sys.stderr,
            )
            asked = evaluate.missed(root, adapter, asked=args.asked)
        print(pages_mod.prompt(_page_areas(root, adapter), asked))
        return 0
    if args.check or args.confirm is not None:
        if args.check:
            if not checker.command():
                print("no check command; set one with `repo-brief overview --checker \"...\"`", file=sys.stderr)
                return 1
            results, messages = pages_mod.check(root, every=args.all)
        else:
            results, messages = pages_mod.confirm(root, args.confirm)
        print(_confirmed_line(results, "pages"))
        for message in messages:
            print("warn: %s" % message)
        return 1 if args.check and any(item.get("reason") for item in results) else 0
    if args.name:
        text = pages_mod.read(root, args.name)
        if not text:
            print("no page %r in %s" % (args.name, pages_mod.DIR), file=sys.stderr)
            return 1
        print(text)
        return 0
    rows = pages_mod.listing(root)
    if not rows:
        print("no pages in %s; `repo-brief pages --prompt` prints the instructions for your agent" % pages_mod.DIR)
        return 0
    for row in rows:
        flagged = ", %d to recheck" % row["flagged"] if row["flagged"] else ""
        print("%-28s %s (%d characters, %d source comment(s)%s)" % (
            row["name"], row["title"], row["chars"], row["statements"], flagged))
    return 0


def cmd_overview(args) -> int:
    root = Path(args.root).resolve()
    if args.confirm is not None or args.check or args.checker is not None or args.auto_confirm:
        return _cmd_overview_sources(args, root)
    adapter = load_adapter(root, args.adapter)
    detected = adapter.detected(root) if isinstance(adapter, GenericAdapter) else detect(root)
    units, state, _stats = _use_index(root, adapter)
    try:
        path, changed = overview_mod.write(root, adapter, detected, units)
    finally:
        if state is not None:
            state.close()
    if args.prompt:
        print(overview_mod.PROMPT)
    elif args.print:
        print(path.read_text(encoding="utf-8"))
    else:
        print("wrote %s (%s)" % (path.relative_to(root), "changed" if changed else "unchanged"))
    return 0


def cmd_describe(args) -> int:
    root = Path(args.root).resolve()
    if args.set is not None:
        try:
            line = serve_settings.set_description(root, args.set)
        except ValueError as exc:
            print("describe: %s" % exc, file=sys.stderr)
            return 2
        target = serve_settings.path_for(root).relative_to(root)
        print("wrote %s (%s)" % (target, "description set" if line else "description removed"))
        return 0
    line = serve_settings.description(root)
    if line:
        print(line)
        return 0
    print("no description yet; `repo-brief describe --set \"...\"` sets the line `serve` leads with",
          file=sys.stderr)
    return 1


def cmd_facts(args) -> int:
    root = Path(args.root).resolve()
    adapter = load_adapter(root, args.adapter)
    if not facts_mod.available(adapter):
        print(
            "no facts: this repository's adapter has no `facts()` hook. Add one to "
            "`tools/brief_adapter.py` (or `.repo-brief/adapter.py` in a local setup) "
            "(SPEC.md, \"Facts\")"
        )
        return 0
    data, loaded = facts_mod.load(root, adapter, rebuild=args.rebuild)
    if args.id:
        fact = facts_mod.find(data.get("facts") or [], args.id)
        if fact is None:
            print("no fact %r; run `repo-brief facts` for the ids" % args.id, file=sys.stderr)
            return 1
        print(json.dumps(fact, indent=2) if args.json else facts_mod.render_fact(fact))
        return 0
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    print(
        facts_mod.render_search(
            data, " ".join(args.query), args.kind or "", args.limit, loaded,
            fact_tool="repo-brief facts --id",
        )
    )
    return 0


def cmd_tools(args) -> int:
    root = Path(args.root).resolve()
    detected = detect(root)
    path, data, added = catalog_mod.write(root, detected)
    if args.set:
        command_id, group = args.set
        try:
            data = catalog_mod.set_group(root, command_id, group)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print("set %s -> %s" % (command_id, group))
    trusted = trust.is_trusted(root)
    items = catalog_mod.commands(data)
    print("trust: %s" % ("yes, scripts in exposed groups may run" if trusted
                         else "no; scripts run only after `repo-brief trust`"))
    print("folders: %s" % ", ".join(catalog_mod.script_folders(root, data)))
    print()
    print("brief    repo-brief's own tools (always)")
    for group in catalog_mod.GROUPS[1:]:
        in_group = [item for item in items if item.get("group") == group]
        reach = "trusted repos" if catalog_mod.ORCHESTRATOR[group] == "trusted" else "never run"
        print("%-8s %3d  %s" % (group, len(in_group), reach))
        for item in in_group[: args.limit]:
            chosen = " (your choice)" if item["id"] in data.get("choices", {}) else ""
            print("           %-44s %s%s" % (item["id"], "; ".join(item.get("evidence") or []), chosen))
        if len(in_group) > args.limit:
            print("           ... %d more" % (len(in_group) - args.limit))
    print()
    print("wrote %s (%d scripts, %d new)" % (path.relative_to(root), len(items), len(added)))
    print("Change a group: `repo-brief tools --set <id> <group>`; a scan keeps your choice.")
    return 0


def _groups(value: str | None):
    """`--groups brief,inspect` as a set; None when the flag is absent."""
    if not value:
        return None
    found = {part.strip() for part in value.split(",") if part.strip()}
    unknown = found - set(catalog_mod.GROUPS)
    if unknown:
        raise SystemExit("unknown group(s): %s (use %s)" % (", ".join(sorted(unknown)), ", ".join(catalog_mod.GROUPS)))
    return found


def cmd_serve(args) -> int:
    root = Path(args.root).resolve()
    adapter = load_adapter(root, args.adapter)
    groups = _groups(args.groups)
    try:
        from repobrief.serve import server as server_mod
    except ImportError as exc:
        print("`repo-brief serve` needs the MCP extra: install `repo-brief[mcp]` (%s)" % exc, file=sys.stderr)
        return 2
    try:
        server_mod.run(
            root,
            adapter,
            transport="http" if args.http else "stdio",
            host=args.host,
            port=args.port,
            groups=groups,
            allowed_hosts=args.allowed_host,
        )
    except server_mod.HttpRefused as exc:
        print("not serving: %s" % exc, file=sys.stderr)
        return 2
    return 0


def _binary() -> list:
    """repo-brief by absolute path, for a caller that runs it with its own PATH.

    A client or a git hook often lacks `~/.local/bin`, so a bare `repo-brief`
    would not be found.
    """
    found = shutil.which("repo-brief")
    return [os.path.abspath(found)] if found else [sys.executable, "-m", "repobrief.cli"]


def _server_command(root: Path) -> list:
    """How a client starts this repo's server."""
    return _binary() + ["serve", "--root", str(root)]


def _server_name(name: str) -> str:
    # Both clients accept letters, digits, `-` and `_` in a server name.
    return re.sub(r"[^A-Za-z0-9_-]+", "-", name).strip("-") or "repo"


def cmd_connect(args) -> int:
    """Register this repo's server in one orchestrator project, never globally.

    Claude Code gets it in local scope (private to you, tied to that project's
    path); OpenCode in that project's own config.
    """
    import shlex

    root = Path(args.root).resolve()
    name = _server_name(args.name or root.name)
    server = _server_command(root)
    commands = {
        "claude": ["claude", "mcp", "add", "--scope", "local", name, "--", *server],
        "opencode": ["opencode", "mcp", "add", name, "--", *server],
    }
    wanted = ["claude", "opencode"] if args.client == "both" else [args.client]
    target = Path(args.into).expanduser().resolve() if args.into else None
    if args.apply and target is None:
        print(
            "--apply needs --into DIR: servers are registered in one orchestrator project, "
            "never globally",
            file=sys.stderr,
        )
        return 2
    if args.apply and not target.is_dir():
        print("no such directory: %s; create the orchestrator project first" % target, file=sys.stderr)
        return 2

    if target is None:
        print("Run these in the orchestrator project, or pass --into DIR:")
    else:
        print("In %s:" % target)
    for client in wanted:
        line = shlex.join(commands[client])
        print("  %s" % (line if target is None else "cd %s && %s" % (shlex.quote(str(target)), line)))
        if not args.apply:
            continue
        try:
            subprocess.run(commands[client], cwd=target, check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            print("could not register it with %s: %s" % (client, exc), file=sys.stderr)
            return 1
        print("  registered %s with %s" % (name, client))
    print()
    if target is not None and not args.apply:
        print("--apply runs them. ", end="")
    print("The server starts when the client connects; there is no separate `run` step.")
    return 0


def cmd_hook(args) -> int:
    """Install, or remove, the git hook that runs `update` after a pull."""
    root = Path(args.root).resolve()
    try:
        if args.remove:
            done = hooks_mod.remove(root)
        else:
            # A hook runs at the top of the work tree, so the repository is
            # named from there: the hook still works once the checkout moves.
            prefix = subprocess.run(
                ["git", "rev-parse", "--show-prefix"], cwd=root, capture_output=True, text=True
            ).stdout.strip()
            done = hooks_mod.install(root, _binary() + ["update", "--root", prefix or "."])
    except hooks_mod.NoHooks as exc:
        print("no hook: %s" % exc, file=sys.stderr)
        return 1
    for name, state in done:
        print("%s: %s" % (name, state))
    if args.remove:
        if not done:
            print("no repo-brief hook here")
        return 0
    print("`repo-brief update` now runs in the background after a pull, on this machine only.")
    print("It reads the repository with the adapter the pull brought; `repo-brief hook --remove` undoes this.")
    return 0


def cmd_log(args) -> int:
    root = Path(args.root).resolve()
    if args.enable:
        if log_mod.enabled(root):
            print("the log is already on: %s" % log_mod.path_for(root))
        else:
            print("log on: the tools clients call in this repo are recorded in %s" % log_mod.enable(root))
            print("Delete that file to turn it off again.")
        return 0
    if args.action == "import":
        return _log_import(root, args)
    if args.action == "eval":
        return _log_eval(root, args)
    if not log_mod.enabled(root):
        print("the log is off; `repo-brief log --enable` turns it on for this repo")
        return 0
    summary = log_mod.summary(root)
    if not summary.get("asks"):
        print("no questions recorded yet; `repo-brief log import` reads them from Claude Code and OpenCode")
    else:
        _print_questions(root, args, summary)
    if args.calls:
        client_calls = log_mod.recent_calls(root, args.limit)
        if client_calls:
            print()
            print("Client calls:")
            for call in client_calls:
                who = "/".join(part for part in (call["client"], call["client_session"]) if part)
                print(
                    "  %s  %s%s %s%s"
                    % (
                        call["at"],
                        call["tool"],
                        " (error)" if call["is_error"] else "",
                        (call["input"] or "")[:100],
                        "  <- %s" % who if who else "",
                    )
                )
    return 0


def _print_questions(root: Path, args, summary: dict) -> None:
    print(
        "%(asks)d question(s)%(imported)s, %(calls)d tool call(s), %(seconds)ss, $%(cost_usd).4f -> %(path)s"
        % {
            **summary,
            "imported": " (%d imported)" % summary["imported"] if summary.get("imported") else "",
            "path": log_mod.path_for(root),
        }
    )
    for entry in log_mod.recent(root, args.limit):
        from_elsewhere = entry.get("source") not in (None, "", "ask")
        print(
            "  %s  %-10s %3s turns %6.1fs $%.4f  %s%s"
            % (
                entry["at"],
                entry["status"],
                entry["turns"] if entry["turns"] is not None else "-",
                (entry["duration_ms"] or 0) / 1000,
                entry["cost_usd"] or 0,
                "[%s] " % entry["source"] if from_elsewhere else "",
                entry["question"].replace("\n", " ")[:90],
            )
        )
        if args.calls:
            for call in log_mod.calls_for(root, entry["id"]):
                print(
                    "      %s%s %s"
                    % (call["tool"], " (error)" if call["is_error"] else "", (call["input"] or "")[:110])
                )


def _log_eval(root: Path, args) -> int:
    from repobrief import evaluate

    if not log_mod.enabled(root):
        print("the log is off; `repo-brief log import` reads this repo's sessions and turns it on")
        return 0
    adapter = load_adapter(root, args.adapter)
    result = evaluate.run(
        root,
        adapter,
        limit=args.files,
        split=args.split,
        at_head=args.at_head,
        max_questions=args.max_questions,
    )
    print(evaluate.render_summary(result))
    if args.save:
        Path(args.save).write_text(
            json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        print("saved %d row(s) -> %s" % (len(result["rows"]), args.save))
    if args.compare:
        try:
            old = evaluate.load(Path(args.compare))
        except (OSError, ValueError) as exc:
            print("could not read %s: %s" % (args.compare, exc), file=sys.stderr)
            return 1
        print(evaluate.compare(old, result))
    return 0


def _log_import(root: Path, args) -> int:
    from repobrief import history

    if not log_mod.enabled(root):
        print("log on: imported sessions are kept in %s" % log_mod.enable(root))
    try:
        counts = history.import_sessions(root, source=args.source)
    except history.HistoryError as exc:
        print("could not import: %s" % exc, file=sys.stderr)
        return 1
    total = {"questions": 0, "calls": 0}
    for source, found in counts["sources"].items():
        print(
            "  %-12s %d question(s), %d tool call(s)"
            % (source, found["questions"], found["calls"])
        )
        total["questions"] += found["questions"]
        total["calls"] += found["calls"]
    if not counts["sources"]:
        print("nothing was imported")
    else:
        refreshed = "; %d refreshed" % counts["updated"] if counts["updated"] else ""
        print(
            "imported %d question(s) and %d tool call(s)%s"
            % (total["questions"], total["calls"], refreshed)
        )
    for note in counts["notes"]:
        print("  note: %s" % note)
    print("File contents a write or an edit carried are not stored; see SPEC.md, \"Optional stores\".")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="repo-brief", description=__doc__)
    parser.add_argument("--root", default=".", help="repository to inspect (default: cwd)")
    parser.add_argument("--adapter", help="path to an adapter module (default: tools/brief_adapter.py)")
    sub = parser.add_subparsers(dest="command", required=True)

    # The global flags are accepted after the command too: an MCP client
    # config reads `repo-brief serve --root <path>`, not the other way round.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", default=argparse.SUPPRESS)
    common.add_argument("--adapter", default=argparse.SUPPRESS)

    index = sub.add_parser("index", parents=[common], help="write or verify the repo map")
    index.add_argument("--check", action="store_true", help="fail if the map is stale")
    index.add_argument("--rebuild", action="store_true", help="with the index on, re-read every file")
    index.set_defaults(func=cmd_index)

    context = sub.add_parser("context", parents=[common], help="rank what matters for a query")
    context.add_argument("query", nargs="+")
    context.add_argument("--brief", action="store_true", help="one screen")
    context.add_argument("--json", action="store_true")
    context.add_argument("--archived", action="store_true", help="include archived material")
    context.add_argument("--limit", type=int, default=6)
    context.set_defaults(func=cmd_context)

    search = sub.add_parser("search", parents=[common], help="rank the files by the words they contain (BM25)")
    search.add_argument("query", nargs="+")
    search.add_argument("--json", action="store_true")
    search.add_argument("--limit", type=int, default=10)
    search.set_defaults(func=cmd_search)

    preflight = sub.add_parser("preflight", parents=[common], help="check the derived layer is still true")
    preflight.set_defaults(func=cmd_preflight)

    graph = sub.add_parser("graph", parents=[common], help="dependency view over the units")
    graph.add_argument("area", nargs="?", help="expand one area")
    graph.add_argument("--task", help="only the files a query surfaces")
    graph.add_argument("--hubs", action="store_true", help="singletons and the areas that reach them")
    graph.add_argument("--dependents", metavar="NAME", help="the files that use a class or file")
    graph.add_argument(
        "--changed", nargs="?", const=changes_mod.DEFAULT_BASE, metavar="BASE",
        help="the files that differ from a commit (default: HEAD), what uses them and the tests to run",
    )
    graph.add_argument("--limit", type=int, default=8)
    graph.add_argument("--kinds", help="comma-separated edge kinds (default: %s)" % ",".join(graph_mod.DEFAULT_KINDS))
    graph.add_argument("--all", action="store_true", help="include scene and doc edges")
    graph.add_argument("--archived", action="store_true", help="include archived material")
    graph.add_argument("--json", action="store_true")
    graph.set_defaults(func=cmd_graph)

    archive = sub.add_parser("archive", parents=[common], help="review or move superseded docs")
    archive.add_argument("paths", nargs="*")
    archive.add_argument("--apply", action="store_true", help="move the listed paths")
    archive.add_argument("--dry-run", action="store_true")
    archive.set_defaults(func=cmd_archive)

    doctor = sub.add_parser("doctor", parents=[common], help="show what was detected and parsed")
    doctor.set_defaults(func=cmd_doctor)

    scaffold = sub.add_parser("scaffold", parents=[common], help="generate an adapter and profile")
    scaffold.add_argument("--force", action="store_true")
    scaffold.set_defaults(func=cmd_scaffold)

    profile = sub.add_parser("profile", parents=[common], help="refresh the recorded facts only")
    profile.set_defaults(func=cmd_profile)

    writing = sub.add_parser("writing", parents=[common], help="write the doc conventions the skill reads")
    writing.add_argument("--force", action="store_true")
    writing.set_defaults(func=cmd_writing)

    skill = sub.add_parser("skill", parents=[common], help="install or verify the shipped skills")
    skill.add_argument("--check", action="store_true", help="fail if the installed copy drifted")
    skill.set_defaults(func=cmd_skill)

    init = sub.add_parser("init", parents=[common], help="set a repo up: adapter, skills, map, overview, tools")
    init.add_argument("--local", action="store_true", help="keep everything out of git")
    init.add_argument("--trust", action="store_true", help="allow this repo's scripts to run")
    init.add_argument("--index", action="store_true", help="turn on the optional index (a local SQLite file)")
    init.add_argument("--force", action="store_true", help="rewrite generated files")
    init.add_argument("--rebuild", action="store_true", help="with the index on, re-read every file")
    init.set_defaults(func=cmd_init)

    update = sub.add_parser("update", parents=[common], help="refresh the map, profile, overview, tool catalog and index")
    update.add_argument("--index", action="store_true", help="turn on the optional index (a local SQLite file)")
    update.add_argument("--rebuild", action="store_true", help="with the index on, re-read every file")
    update.set_defaults(func=cmd_update)

    trust_parser = sub.add_parser("trust", parents=[common], help="allow repo-brief to run this repo's scripts")
    trust_parser.add_argument("--revoke", action="store_true", help="remove the trust record")
    trust_parser.set_defaults(func=cmd_trust)

    overview = sub.add_parser("overview", parents=[common], help="write the project overview from detected facts")
    overview.add_argument("--print", action="store_true", help="print it instead of reporting the file")
    overview.add_argument(
        "--prompt", action="store_true",
        help="print the instructions for your agent to write the written section (update keeps it)",
    )
    overview.add_argument(
        "--confirm", nargs="*", metavar="REF",
        help="you rechecked the statements whose source lines changed: record the lines "
        "again (all of them, or those resting on these files or path#L1-L2 ranges)",
    )
    overview.add_argument(
        "--check", action="store_true",
        help="ask the check command about the statements whose source lines changed, and "
        "confirm the ones it calls supported",
    )
    overview.add_argument("--all", action="store_true", help="with --check: ask about every statement")
    overview.add_argument(
        "--checker", metavar="COMMAND",
        help="set the command --check asks, for this machine; it gets a statement and its "
        "file's lines on stdin (an empty string removes it)",
    )
    overview.add_argument(
        "--auto-confirm", choices=("on", "off"),
        help="whether `update` runs --check by itself when lines changed, for this machine",
    )
    overview.set_defaults(func=cmd_overview)

    pages = sub.add_parser(
        "pages", parents=[common],
        help="list the pages that say how the code works, or print one",
    )
    pages.add_argument("name", nargs="?", help="print this page, each statement with the lines it rests on")
    pages.add_argument(
        "--prompt", action="store_true",
        help="print the instructions for your agent to write the pages (update keeps them)",
    )
    pages.add_argument(
        "--confirm", nargs="*", metavar="REF",
        help="you rechecked the statements whose source lines changed: record the lines "
        "again (all of them, or those resting on these files or path#L1-L2 ranges)",
    )
    pages.add_argument(
        "--check", action="store_true",
        help="ask the check command (`overview --checker`) about the statements whose "
        "source lines changed, and confirm the ones it calls supported",
    )
    pages.add_argument("--all", action="store_true", help="with --check: ask about every statement")
    pages.add_argument(
        "--asked", type=int, default=40, metavar="N",
        help="with --prompt: replay the N newest questions in the log and list the ones the "
        "read plan missed, as subjects to write (0 reads no log)",
    )
    pages.set_defaults(func=cmd_pages)

    describe = sub.add_parser(
        "describe", parents=[common],
        help="read or set the one-line description `serve` leads its instructions and tools with",
    )
    describe.add_argument("--set", metavar="TEXT", help="the line to store; an empty string removes it")
    describe.set_defaults(func=cmd_describe)

    facts_parser = sub.add_parser("facts", parents=[common], help="the named things the adapter extracts")
    facts_parser.add_argument("query", nargs="*", help="words from a name, summary, ticket or tag")
    facts_parser.add_argument("--kind", help="only facts of this kind, e.g. flag")
    facts_parser.add_argument("--id", help="one fact in full")
    facts_parser.add_argument("--limit", type=int, default=20)
    facts_parser.add_argument("--rebuild", action="store_true", help="read the files again")
    facts_parser.add_argument("--json", action="store_true")
    facts_parser.set_defaults(func=cmd_facts)

    tools_parser = sub.add_parser("tools", parents=[common], help="list the repo's scripts and their groups")
    tools_parser.add_argument("--set", nargs=2, metavar=("ID", "GROUP"), help="move one script to a group")
    tools_parser.add_argument("--limit", type=int, default=12, help="scripts listed per group")
    tools_parser.set_defaults(func=cmd_tools)

    serve_parser = sub.add_parser("serve", parents=[common], help="MCP server: brief tools and script groups")
    serve_parser.add_argument("--http", action="store_true", help="streamable HTTP instead of stdio")
    serve_parser.add_argument("--host", default="127.0.0.1", help="address to bind; off loopback needs REPO_BRIEF_HTTP_TOKEN")
    serve_parser.add_argument("--port", type=int, default=8765)
    serve_parser.add_argument(
        "--allowed-host", action="append", default=[], metavar="HOST",
        help="also accept this Host header, e.g. a deploy hostname; repeatable",
    )
    serve_parser.add_argument("--groups", help="only these groups, e.g. brief,inspect (default: all this repo allows)")
    serve_parser.set_defaults(func=cmd_serve)

    log_parser = sub.add_parser("log", parents=[common], help="the optional record of what was asked here")
    log_parser.add_argument(
        "action", nargs="?", choices=("import", "eval"),
        help="import: read Claude Code and OpenCode sessions; eval: replay them",
    )
    log_parser.add_argument("--enable", action="store_true", help="start recording the tools clients call here")
    log_parser.add_argument("--calls", action="store_true", help="show the tool calls too")
    log_parser.add_argument(
        "--from", dest="source", default="all", choices=("all", "claude", "opencode"),
        help=(
            "with import: which session store to read (default: both; reading "
            "one at a time can import a harness conversation twice)"
        ),
    )
    log_parser.add_argument("--limit", type=int, default=10)
    log_parser.add_argument(
        "--files", type=int, default=6, help="with eval: files the replayed brief may plan for"
    )
    log_parser.add_argument(
        "--split", choices=("all", "tune", "holdout"), default="all",
        help="with eval: the newest third of the questions is held out from tuning",
    )
    log_parser.add_argument(
        "--at-head", action="store_true",
        help="with eval: replay at HEAD instead of the commit of the moment",
    )
    log_parser.add_argument(
        "--max", dest="max_questions", type=int, default=200,
        help="with eval: replay at most this many of the newest questions (0 = all)",
    )
    log_parser.add_argument("--save", metavar="PATH", help="with eval: write the rows as JSON")
    log_parser.add_argument(
        "--compare", metavar="PATH", help="with eval: compare against a saved run"
    )
    log_parser.set_defaults(func=cmd_log)

    connect_parser = sub.add_parser("connect", parents=[common], help="register this repo's MCP server with a client")
    connect_parser.add_argument("--client", default="both", choices=("claude", "opencode", "both"))
    connect_parser.add_argument("--into", metavar="DIR", help="the orchestrator project to register the server in")
    connect_parser.add_argument("--name", help="the server's name in the client (default: the repo's folder name)")
    connect_parser.add_argument("--apply", action="store_true", help="run the commands in --into DIR, not just print them")
    connect_parser.set_defaults(func=cmd_connect)

    hook_parser = sub.add_parser(
        "hook", parents=[common], help="run `update` after a pull, from a git hook on this machine"
    )
    hook_parser.add_argument("--remove", action="store_true", help="take the hook out again")
    hook_parser.set_defaults(func=cmd_hook)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
