# Backlog

Improvements that evaluation pointed to and that are not built yet. Each names
what went wrong, the change, and how to tell whether it worked. What repo-brief
deliberately does not do, and the limits met in practice, are in
[LIMITATIONS.md](LIMITATIONS.md). Like every file here, this one is public: see
`AGENTS.md`.

## Wrong facts from look-alike names

The kernel ranks by words, not meaning. When the code has a look-alike, a name
whose words match the question but that means something else, the read plan
puts it first, and an agent that reads less because of the plan can take it as
the answer. In evaluation sessions, an agent with the tools built its answer on
such a field where the same agent without them searched more widely and found
the right one; another said something did not exist without searching for it.
The tools state no facts, but they choose what the agent reads first.

- [ ] **Warn about look-alikes.** One line in the server's instructions and the
  `retrieve` skill: a read plan matches words, not meaning, so check that a name
  means what the question means before relying on it, and search before saying
  something does not exist. Check: wrong facts in a sessions run, with and
  without the line.
- [ ] **Name look-alikes in the overview's glossary.** `overview --prompt` asks
  for each domain word with the code's name for it and, where one exists, the
  name it is not: "who controls a Stand → `standUser`, not `StandController`".
  The server sends the overview at the start of every session, so the agent
  starts from the right name. Check: the same comparison.
- [ ] **Rank what the code is for, not only what it is called.** Have the
  user's agent write a line per area in the overview's written half, each with
  its source comment, and rank those lines as a field of the area's files. A
  question that shares no word with a file's names or body could then reach it
  by what it does, and the source comments already say when a line has gone
  out of date. It costs the user's agent one reading of each area. Check:
  `log eval --compare` on the typed questions, with and without the lines.

## Ranking and the replay

`log eval` reports MRR and recall@1, @3 and @5 beside the hit rates, so a
change that moves the right file up, or finds more of the edited files, shows
itself. The graph was tried as a third list in the fusion and did not clear
the bar; [DESIGN.md](DESIGN.md#the-graph) records the result.

- [ ] **Decide whether files that changed together rank by default.** Behind
  `REPO_BRIEF_COCHANGE=1`, the files most often committed with the name and
  body hits join the fusion as a third list, read from `git log` with no state
  and no model. The replay reads the log up to each question's commit. On one
  long log it named an edited file for clearly more typed questions than it
  lost, with rank and coverage up, and left the brief's own calls about even.
  On three shorter logs it gained and lost about as many, so the gain has not
  repeated yet. Ordering the hits by how recently they changed was tried beside
  it and added nothing. Check: `log eval --compare` with and without the flag
  on a repository with a long history and enough graded questions. Make it the
  default if the gain repeats; otherwise remove it.

## Search and the index

- [ ] **Settle the search's scope.** Since 0.4.1, `search` reads views, config
  and tests beside the code, and agents opened more of them. One more sessions
  run of the code-only search and of the wider one tells whether that costs
  more; if it does, read the code by default, with an option to widen.
- [ ] **A smaller index.** Count the words of files no parser reads only inside
  the folders `search` reads.
- [ ] **Fold accents**, so a query typed without them finds `Kakyōin`. No
  language setting is needed for that.
- [ ] **A language setting**, English by default, only if a stemmer for another
  language is ever wanted: the plural rule is the only English part.

## Parsers

- [ ] **Read more languages for their symbols and imports.** A file no parser
  reads ranks by its path and its words only: no symbol anchors its read slice,
  and it has no links, so `graph`, `--dependents` and `--changed` pass it by.
  TypeScript and JavaScript first, since `extract` already reads their client
  calls. Either with regular expressions, as Java is read, or with a grammar
  behind an optional extra like `[mcp]`, which would cover more languages at
  once and add the core's first third-party parser. Check: on a repository in
  that language, `log eval --compare` before and after, and `--dependents` on
  a few classes against Grep.

## History

- [ ] **A history lookup by path, only for a client without a shell.** Given a
  file or a name, return the commits that touched it with their subjects, and
  the file as it was at one of them. An agent with a shell already runs
  `git log -- <path>`, `git log -S` and `git show` for this, so the tool would
  save it calls and tell it nothing new; [DESIGN.md](DESIGN.md#history) records
  what was tried. Build it when a client that cannot run git asks for history.
  Check: a sessions run of that client, with and without the tool.

## Server

- [ ] **Reload after `update`.** A running server keeps the file list it started
  with, so a new file reaches it only after a restart. Since 0.6.0 each answer
  says which files it has not seen, which tells the agent and fixes nothing. The replay gives each
  commit an adapter of its own; a server could start a new one when the map
  changes.
