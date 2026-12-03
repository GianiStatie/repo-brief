# Design

A repository holds two kinds of knowledge: what is there, and why. The map
answers the first. Decisions and open work carry the second. An agent needs
both before it edits anything, ranked for the task at hand, with a way to tell
when either has gone stale.

This file is the reasoning behind the shape. [SPEC.md](SPEC.md) is what it
must do, and [README](README.md) is how to use it.

## One entry point, three layers

| Layer | Question | Command |
|---|---|---|
| Map | What exists? | `index` |
| Context | What matters for this task? | `context` |
| Check | Is the derived layer still true? | `preflight` |

`graph` is a view over the same units, not a fourth artifact. `archive` is a
storage rule shared by all of them. By default there is no daemon, no database,
and no state beyond `.repo-brief/`. The index and the interaction log are
databases you turn on, and the MCP server is a process a client starts
([SPEC.md](SPEC.md#optional-stores)).

## Derived, committed, verified

The invariant is **derived, committed, verified**. Derived so the map never
competes with the source. Committed so a fresh clone has it. Verified so it
cannot quietly go out of date. Drop any one and it becomes a second source of
truth.

The map and the profile are committed. The context pack is computed per query,
and the graph is never committed. `preflight` verifies the map and the profile;
it does not verify a graph, because there is nothing to verify.

The parse cache is not committed, and neither are the optional index and the
other local files `.repo-brief/.gitignore` names. The parse cache
memoises a pure function: an entry is keyed by a hash of the file's text, and
the cache as a whole by a hash of the parsing code and the Python version, so a
changed file or a changed parser can never be answered from it. Readers see one
file's text and nothing else; whatever depends on other files existing --
Python imports, relative markdown links -- is resolved again on every pass.
That split is what keeps the cache from becoming the stale fact `detect()`
refuses to keep. A `.gitignore` beside it, which names itself, keeps it out of
commits without touching the repository's own ignore rules.

The map embeds each file's `##` docstring, so a comment edit would otherwise
make the committed map stale. Instead the map carries a `structure:`
fingerprint, computed by rendering it once with the description column blanked
and the decision and open-work line numbers dropped. `index --check` compares
the fingerprint, not the bytes: a changed docstring, or a paragraph that pushes
a decision down its log, passes and refreshes on the next `index`; a new,
renamed or deleted file or decision fails. A line number says where a record
sits, not what the repository decided.

A row names a file, not its path: the directory is the `###` heading above it.
Repeating the directory on every row would make a deep tree's map much
larger to save an agent a lookup the brief already does in one call. So "where
does this live" goes to `context`, and the map answers what a file declares and
what a directory holds.

## Kernel and adapters

Adapters declare structure. The kernel scores, ranks and renders. An adapter
never decides what matters.

The contract is deliberately small: units, decisions, open work, sources,
canonical and dated docs, exclusions, edges, areas, archive directories, usage
roots and the generated trees to skip. Every one is a fact about the
repository, not a judgement about relevance. The skip list matters for a tree
that carries generated output of many gigabytes: it prunes the walk instead of
filtering it afterwards.

Parsers ship. Reading `.gd`, `.tscn`, `.md`, `.py` or `.java` is the same work
in every repository, so it lives in `parsers.py` once. Parsers stay standard
library: Java is read with regular expressions over a copy of the source whose
comments and literals are blanked, not with a grammar. Adapters do not ship: where a
repository keeps its decisions, what counts as a live loop, which directories
are the front door -- that is a judgement, and it stays in that repository.

`scaffold` writes a repo-local adapter and a profile, leaving two `TODO`s that
`preflight` counts. The generated adapter subclasses the generic one, so an
unseen repository still works with no configuration.

The split is the main bet. Without it, each repository grows its own matcher,
ranker and renderer, and a ranking fix reaches only the repository where it was
made.

## Detection and the profile

`detect()` reads the tree: extension census, manifests, decision log, open work,
status and changelog, test directories, CI workflows, Godot autoloads, archive
directories, and a `source_root` that keeps usage hits inside product code.
Vendored directories never become the product root. A Maven or Gradle build
keeps each module's code in its own `src/main/java`, so `source_roots` lists
every one of them, and each `src/test/java` is a test directory.

In a git checkout the walk covers what git would check out: tracked files, and
untracked ones it does not ignore. The map is committed, so it has to be
rebuildable from a fresh clone, and a file only one machine has -- a `.env`, a
`.DS_Store`, a gitignored data directory -- would make it one machine's map.
Git's answer is only as good as the repository's ignore file, and few list
`.DS_Store`, so OS metadata -- `.DS_Store`, AppleDouble `._*` files,
`Thumbs.db`, `desktop.ini` -- is skipped by name, tracked or not: it never says
anything about the repository. Every fact is read from the walked files, never
from the disk, so an ignored `TODO.md` is not open work either. The skipped
trees go to git as exclusions: `--others` would otherwise list every file of an
untracked `runs/` the walk is about to prune, and a gitignored directory is
never entered at all. A submodule is another repository, and its files are not
part of this one's map. Outside a checkout, or without git, every file counts.

`profile.json` is a snapshot, not a cache. Every fact is recomputed on every
run; the profile records what was true when it was written, so `preflight` can
notice when it has aged out. `repo-brief profile` refreshes the facts and
leaves the judgements alone. File counts are excluded from the comparison: a
profile that goes stale because someone added a file would cry wolf on every
commit.

## The map

One row per file, grouped by directory: kind, what it declares, and which tests
cover it. A class file shows `class -> parent`, followed by the interfaces it
implements; anything else shows its first docstring line. Decisions and open work are summarised below, and archived
material gets its own section.

The map is an index, not evidence. It says where to look; it does not prove
what the code does.

## The context pack

Queries are tokenised with stopwords removed, plus literal phrases for
underscored identifiers and the whole query. Each token is weighted by inverse
document frequency over the units it will rank, using BM25's IDF (see
References): a word in every file weighs 1, a word in one file is several times
heavier (capped at 8). That is the signal the field weights were missing; a
common word such as `bizarre` no longer counts like `requiem`. The strength is
deliberately half of plain BM25 because the field weights are already
hand-tuned. Matches are weighted by field: class names and titles first,
descriptions next, tags and structural fields last. Symbol names count as
evidence too, with a cap so a getter-heavy DTO cannot run away.

A multi-word query must match more than one word, unless the one match is a
rare token or the words form a contiguous name phrase. A phrase run gets a
bonus: `killer queen` finds `KillerQueen` before `QueenKiller`, and
a plural query word matches in either form. That is what keeps a single generic
term from dragging in unrelated records without losing a precise class name
that happens to share one word.

Names are half the evidence. A question's words are often in the code rather
than in any file name, so code bodies are ranked too, with Okapi BM25 and its
textbook constants (k1 = 1.2, b = 0.75): repeating a word helps with diminishing
returns, a long file is discounted, and a rare word counts for more. Only code is
read this way, meaning the kinds and the `usage_roots` the usage scan reads;
prose has its own section. Code includes the files no parser reads, such as
TypeScript, XML or a properties file: the map lists them by path, but their
words count. A word is split the way a name is, at CamelCase, snake_case and
digits (`stand2user` is also `stand` and `user`), and each word's singular is
counted beside it by a light English rule (`Endpoints` is also `endpoint`). A
query word is looked up by its singular, so every form counts once. The two
rankings are merged by reciprocal rank fusion over their top 20: each adds
1 / (60 + rank), so a file both place fairly high beats one that only one of
them puts first, and the name scores never need calibrating against BM25. The
word counts come from the index when it is on, and
from the text `context` has already read when it is off, so the ranking is the
same either way. `--json` reports the fused `score` with the `name_score` and
`body_score` behind it.

Names and bodies both fail a question whose words the code never uses: the
rule that only a Stand user sees a Stand can sit in a guard that says neither
"see" nor "Stand user". Only a text written for the question's words can close
that, so a repository can carry **pages** that say how it works, written by the
user's agent, each statement naming its lines in a source comment. The files
the best matching statements rest on join the fusion as a third ranking, and
the brief quotes those statements with their lines. Two choices keep this from
becoming a wiki that competes with the code. A page is never a read: the
statement is how the question found the file, and the file is the answer, so
generated prose cannot outrank the code it describes. And a statement ranks
only while its lines hash as recorded or have been followed, so a page that has
gone out of date goes quiet instead of pointing with confidence. With no pages
there is no third ranking.

The five pages every repository gets cover what no question log can say a
newcomer will need: what the application is and who uses it, how to build and
run it, where things live, how a request is served, and its settings and
switches. Everything past them comes from questions. Where the pages come from
matters as much as how they rank. On a large repository, 12 pages written
from the areas of the code moved no question of a 23-question retrieval set:
the pages were true, but about other subjects than the ones the questions
asked about. So
`pages --prompt` seeds the writer with the questions the log holds whose read
plan missed the files the session then used: a subject someone asked about,
and the files where the answer was found. The same run showed the matching
rule needs the words the pages know rather than a share of the question, or a
whole pasted requirement can never match a sentence.

The pack ranks units, decision records, open loops, tests and usage sites. Usage
hits are restricted to `usage_roots`, so the tooling does not answer its own
query. Coverage is graded only over the files the brief actually shows. Archive
is hidden unless the query asks for it.

The brief is capped at roughly a dozen lines. Full mode keeps the same order
and adds excerpts and links.

A ranked path is still a reading list, so the brief also carries a **read plan**:
the smallest useful slice, its line range, its byte cost, and the heading or
symbol that anchored it. Small files are named whole; a large doc gets a heading
section; code gets the enclosing function and its doc comment. The range is
capped by bytes, around its anchor, so "read this section" cannot quietly mean
"read the whole decision log". The whole plan has a byte budget too: a file
that does not fit, or a single table row longer than a slice, moves to the path
list after the plan instead of crowding out the ones that do. `--json` exposes
the same plan for a harness that wants to drive reads itself.

Beyond the plan, the brief names the next ranked files as bare paths ("Also
matched"), so a file that settles the question is a line away rather than a
second run. A brief that matches nothing lists the words it searched, split the
way the index splits a name.

The plan is a starting point, not a fence. It is chosen from the same tokens as
the ranking, so it can point at the wrong function in a file whose name matches
the query. The `retrieve` skill tells the agent to widen once, then state what
is missing — and to record the miss rather than silently work around it.

## Search

`search` is the body ranking on its own: the same BM25 and word counts, with no
name ranking and no fusion. Fusion serves a question in plain words, where a
file's name and its body each catch what the other misses. Words the code itself
uses, such as a class, a method or a message key, are better served by the
bodies alone: fused with the names, a common piece of the query pulls in every
file whose name shares it. Each file comes with its size and the few lines that
name the most query words, enough for an agent to choose what to open; the read
plan stays `context`'s.

It reads wider than the body ranking: every file with words in the modules that
hold the product code, not only the code roots. A code word also lives in the
module's views, resources, message files and tests, and those are answers too.
The module is the folder above the code root's `src`, so a Maven module's
webapp and resources come in and the repo's other trees stay out. Reading the
whole repo instead brought in copies of the code (patches), vendored libraries
and design mockups, which pushed the code itself down. A repo whose code sits
at its top, or that has no code, such as a folder of notes, is read whole.

## The graph

Edges are inferred from source: `extends` (a class inherits another), `loads`
(a file references another by path, including Python imports resolved through
the repo's own packages), `uses` (a file names a class declared elsewhere),
`references` (a scene points at a script) and `doc` (prose links to a doc).
Prose edges follow wikilinks and relative markdown links alike, so a repo does
not have to be an Obsidian vault to get a doc graph. An adapter may declare
edges when its repository has a kind generic inference cannot see, but the
default covers the common cases.

Class names resolve by name for GDScript and Python, where a name is global. A
name two files declare resolves nowhere, and live code keeps a name an
archived copy also declares: a guessed edge is worse than a missing one. Java
names are scoped by package, so a Java reference resolves through the file's
imports, its own package, then its wildcard imports, and a nested type through
its outer class's file. `implements` is an `extends` edge.

Areas are the first directory under `source_root`. Java areas come from the
package instead: the segment under the base package, found by walking down
while one sub-package holds at least 80% of the classes below. The graph
offers area rollups, a task subgraph, hub ranking and a whole-repo view,
rendered as Mermaid. Every view is recomputed on demand.

`graph --changed` turns the same links round for a change in progress: the
files git says differ from a commit, the files that link to each, and the tests
that name them. It stops at one step. The second step along the links is most
of a repository and names nothing to look at, and the tests are split the same
way, those that name a changed file first and those that name its users after,
so a reader can stop at the first list. Like every view it is computed when
asked and never kept: git already holds what changed.

The graph does not rank the brief. It was tried: the name and body hits ran one
step along the edges, and back along them at half strength, and that order
joined the fusion as a third list. Replayed over the logs of two repositories,
it reordered most plans and improved neither the rank of the first edited file
nor the share of edited files found, and each repository lost plan hits. So a
file earns its place by what it says or what it is called, and the graph stays
a view.

## History

repo-brief has no tool for what was changed before, how and why. One was tried:
the commits ranked by the words of their messages, with the BM25 `search` uses,
so a question in plain words would bring back the changes that dealt with the
same thing. Replayed over the logs of two repositories, it rarely named the
commits the sessions went on to open.

The logs showed why. Agents did look into history, in a good share of the
sessions, but almost never by searching messages. They asked for the history of
a file, for the commits that touched a string or a function, and for a commit
or a file as it was at a sha. Git answers each of those in one command, and an
agent with a shell ran them unprompted. A ranking by message words also depends
on what the messages say, and a log of two- and three-word subjects has nothing
to rank.

So history stays with git, and the reason for a change stays with the
`document` skill: a reason can be retrieved later only if it was written down
when the change landed. A lookup by path is in [BACKLOG.md](BACKLOG.md), for a
client that has no shell.

## Archive

Finished material is still real; it just should not be an answer. Units under
an archive directory carry `kind="archive"`. `context` and `graph` hide them by
default, bring them back with `--archived`, and label the output so the reader
knows history is included.

`repo-brief archive` reviews candidates by structure, not by taste: orphaned
docs, docs linked only from the archive, duplicate titles, and root scratch
files. Review is advice. `--apply` moves explicit paths, refuses canonical
docs, duplicate destinations and missing files, rewrites inbound wikilinks in
the vault's own convention, and creates the archive directory with a README on
first use. There is no `--all`. An unlinked document can still be the only
record of why something is the way it is.

## Writing

The documentation loop is the one place the tool deliberately stops short of
doing the work. A tool can tell you a doc is unlinked; it cannot tell you what
the owner meant.

So the split is explicit. `writing` writes `docs/meta/writing.md` from what the
adapter reads and detection finds — decision log, open work, front doors,
capture directory. An adapter that reads decisions from a planning doc is the
authority on where they live; `writing` and `preflight` ask it, not detection. `skill` copies a
generic `document` skill into `.claude/skills/`, and `preflight` compares it to
the shipped file, so a hand-edited copy fails loudly instead of drifting. That
folder is the only one Claude Code and the Agent SDK read, and OpenCode reads it
too. A copy in the old `.opencode/skills/` is removed rather than kept beside
it: OpenCode prefers that folder, so the stale copy would win.

The skill's job is to keep two layers apart. The **capture** tier
(`docs/meta/capture/YYYY-MM-DD.md`) holds the owner's words verbatim, append-only,
tagged `C-YYYY-MM-DD-NN`. The **summary** holds what those words mean for the
work, in the decision log, backlog, or status, linked back to the tag. If the
two disagree, the quote wins.

The capture tier is excluded from units and sources, so it never competes in
`context` and never appears in the graph. Evidence is quoted, not ranked.

The reading loop gets the same treatment. `retrieve` is a second shipped skill:
it starts with `context --brief`, reads the plan's slices, budgets screenshots
and test runs, and stops when the next action is decidable. It cannot enforce
anything; the harness owns tool calls. Its value is that the procedure travels
with the tool and is checked for drift instead of being re-invented in every
`AGENTS.md`.

A skill cannot record a limitation, though. The local intake is
`docs/meta/repo-brief-notes.md`, written by `writing` and excluded from ranking
like the capture tier. The curated copy is `LIMITATIONS.md`: deliberate
non-goals, encountered limits with their workarounds, and the lessons
they taught. An unwritten workaround is rediscovered next session;
a written one can become a kernel fix.

## Checks

`preflight` verifies the map's structure, compares the profile against fresh
detection, confirms canonical docs exist, checks that dated docs carry a date,
resolves `res://` references, compares the installed skill to the shipped copy,
and counts unfinished adapter `TODO`s. It warns about archivable docs; it does
not move them.

The overview's written half and the pages are the texts that are not derived,
so the fingerprint cannot cover them. Instead a statement can name the lines it rests
on, and `update` records a hash of them beside the range. The check after that
is plain reading: the lines hash the same, or the same lines sit elsewhere in
the file and the range follows them, or they changed and `preflight` names the
statement. Following the lines matters as much as hashing them: a range goes
out of place with every edit above it, and a check that fired each time would
be ignored. It is a warning, never a failure, because a hash can say the lines
changed and cannot say the statement stopped being true; it also cannot say
the statement was true when it was written.

Whether a statement holds takes reading, and repo-brief has no model to read
with. So the recheck is a seam with two fillings. `overview --confirm` takes
the word of whoever rechecked. `overview --check` hands each statement and its
lines to a command the user names, in practice their agent's CLI, and records
again only what it calls supported. repo-brief ships no model, no provider and
no key for this: it runs one command and reads one line back. The command is
kept on the machine, like trust, because a repository that could name it would
have `update` run whatever it chose. Running it from `update` is off until
asked for, so a refresh costs nothing unless the user decided it may.

A running server is a derived layer too, and the one nothing verified: its
adapter keeps the file list it started with, and without the index the text it
read. So each answer is checked against the tree as it is, by the walk
detection uses, and starts with one line when files were added, removed or
edited since. The line names files rather than saying "stale", because the
question an agent has is whether the answer in front of it missed the file it
just wrote. It says so and reads nothing again: a server that reloaded itself
mid-session would answer the same question two ways, and the reload is in
[BACKLOG.md](BACKLOG.md) for when that is worth designing.

`update` after a pull is the one refresh nobody remembers, so `repo-brief hook`
gives it to git: `post-merge` and `post-rewrite` run it in the background. The
hooks are a fact of the machine, like trust, and for the same reason: the
command names a path on this machine, and a repository that could install a
hook would run what it chose on every pull. So hooks a repository commits
through `core.hooksPath` are never written to.

`doctor` prints what detection and the adapter see -- parsers, manifests,
decisions, open work, tests, autoloads, archive, unit and edge counts -- for
when a result looks wrong.

## Non-goals

- It does not judge prose. Structure can be checked; meaning cannot.
- It is not a linter, type checker or test runner.
- It does not commit a dependency graph. A graph is a lens, not a record.
- It has no plugin discovery and no interactive prompts. `scaffold` and `init`
  must be runnable by an agent.
- It runs no model. The client's agent searches, reads and answers with
  repo-brief's tools; a second agent in between would redo that reading at a
  second model's cost. Up to 0.3.0 repo-brief ran one (`ask`), and 0.4.0
  removed it. The overview's written half and the pages are the parts a model
  writes, and the user's agent writes them from `overview --prompt` and
  `pages --prompt`. The one exception is
  asked for by name: `overview --check` runs a command the user set, to recheck
  a written statement against its lines.
- The core has no third-party dependencies and supports Python 3.9+. The MCP
  server (`repo-brief[mcp]`) is an optional extra; without it the map, brief,
  search, overview and checks still work.
- The core has no daemon, and keeps no state beyond the repository unless
  asked. The index is opt-in and git-ignored, the trust list and the opt-in log
  live in the user's config and data directories, and the server is a process
  a client starts. The index must never change what the map says, so turning it
  on or off is safe at any time.
- The workarounds for these non-goals are recorded in
  [LIMITATIONS.md](LIMITATIONS.md), not re-litigated here.

## Where to change what

| Change | File |
|---|---|
| Scoring, thresholds, ranking | `repobrief/kernel.py` |
| A new file type or syntax | `repobrief/parsers.py` |
| Repository shape | the consuming repo's `tools/brief_adapter.py` |
| Detection, profile facts | `repobrief/detect.py` |
| Parse cache | `repobrief/cache.py` |
| Word index, incremental refresh | `repobrief/index.py` |
| Project overview | `repobrief/overview.py` |
| Pages: the prompt, their statements for the ranking | `repobrief/pages.py` |
| Source comments in the overview's written half and the pages | `repobrief/sources.py` |
| The command that rechecks a statement, and its settings | `repobrief/checker.py` |
| Tool catalog, groups, who may run what | `repobrief/catalog.py` |
| Trust list | `repobrief/trust.py` |
| Facts: the cache, the search, the two tools' text | `repobrief/facts.py` |
| Facts read without an adapter: routes, settings, tables, jobs, client calls | `repobrief/extract.py` |
| Interaction log | `repobrief/log.py` |
| Importing Claude Code and OpenCode sessions | `repobrief/history.py` |
| The tools `serve` offers | `repobrief/serve/tools.py` |
| MCP server | `repobrief/serve/server.py` |
| `serve.json` settings | `repobrief/serve/settings.py` |
| Map, brief and search rendering | `repobrief/render.py` |
| Edge inference and graph views | `repobrief/graph.py` |
| Which files a change touches | `repobrief/changes.py` |
| What a server says about a tree that moved | `repobrief/serve/watch.py` |
| The git hook that runs `update` | `repobrief/hooks.py` |
| The Claude Code plugin | `.claude-plugin/plugin.json`, `bin/repo-brief` |
| Archive rules | `repobrief/archive.py` |
| Commands and checks | `repobrief/cli.py` |

## References

- S. Robertson and H. Zaragoza, "The Probabilistic Relevance Framework: BM25
  and Beyond", *Foundations and Trends in Information Retrieval* 3(4), 2009.
  The context pack's IDF and its body ranking. The IDF form
  `log(1 + (N - n + 0.5) / (n + 0.5))` is the one Apache Lucene's
  `BM25Similarity` uses; it never goes negative.
- G. V. Cormack, C. L. A. Clarke and S. Büttcher, "Reciprocal Rank Fusion
  outperforms Condorcet and individual Rank Learning Methods", *SIGIR* 2009.
  How the name and body rankings are merged, with the paper's constant, 60.
