# Changelog

## Unreleased

### Fixed

- **A wcat session no longer copies the whole store into memory.** The jail showed wcat's WireCat folder through a
  throwaway overlay, and wcat's search opens the database read-write once even for a read, so the kernel copied the
  whole database (and its -wal) into the overlay's tmpfs on every command. With a 10 GB store that filled swap.
  Store folders now go through `Jail.read_only_stores`: the folder is still an overlay for the small files written
  beside a database (its -shm, locks), but each database and its -wal are ro-bound on top. SQLite falls back to a
  read-only open. On a 213 MB synthetic store, one `wcat search` put 208 MB in the tmpfs before and 128 KB after
  (wcat 3.15.11, cli-core 3.22.13), and the page did not change. A build that must migrate the store, or a write in a
  session, now fails with "attempt to write a readonly database" instead of changing a copy in memory: migrate such a
  store once before its sessions. qmd and the rival stores keep their overlays (qmd writes its llm_cache).

- **A round-3 session with no valid answer no longer counts as wrong.** A gateway that never started, an empty reply,
  a leak or a created file makes the session invalid. `round.py stage` now lists it under `invalid` in
  `tables.json`, does not judge it, and leaves it out of `scored`, the splits, the stage table and every denominator;
  the interval of a row counts only the questions it has a score for, and a pair only the questions both have. The
  stage prints the list so the sessions can be rerun. Before, `scored` was built without checking `valid`, so the
  grep reference's 3 gateway failures in round 3 read as 3 wrong answers.

### Added

- **`reload_source.py` reloads one source in a copy of a wcat store in about 5 minutes instead of a 50-minute
  rebuild.** It copies the store, runs `account remove --delete-data` and the import again for each account of the
  kind, embeds until no message is left, and writes `steps.csv` and `reload.json` with timings and per-kind counts
  before and after, inside and outside the source. With `--corpus` and `--wrong` it also checks Slack senders. On
  the r3 store with cli-core 3.15.3 the Slack reload took 310 s, and 2917 of 2917 senders were right after it.

- **A final held-out check of wcat against Mem0, with its test fixed in advance.** A third held-out set at 10x (13
  questions) is drawn past every earlier set, and a question whose answer record is the top keyword hit for its own
  words is dropped. `final_v2.py` judges both rows on one sheet per question and applies the exact McNemar test that
  was written down before the runs. Key k20 now accepts the 700 ₽ answer the archive holds.

- **Zep reads memory the way Zep tells agents to.** The zep-b row gives the agent `zep`, a small read-only CLI with
  the read tools of Zep's Context MCP Server (`search_graph`, `get_user_summary`, `get_node_neighbors`,
  `get_subgraph`, `list_episodes`) and Zep's own zep-context skill. The server itself needs a sign-in through an
  identity provider, so the CLI calls the same API with the zep-cloud SDK. zep-a gave the agent zepctl, Zep's admin
  CLI, and measured how fast it learned that CLI instead of Zep's memory.

- **Setup gates: a contestant whose setup is broken is never scored.** Before any session, each row's store is read
  as it is stored (not what the build sent) and must hold at least 90% of the answerable keys' values and a sane
  amount of text against the corpus. A full stage also needs a pilot whose automatic checks passed (not every answer
  "not found", one answer right, few refusals and repeated errors, memory calls that carry the session and print
  something) and a `PILOT-REVIEW.md` with a named reviewer, the pilot's run id and GO per row. Thresholds, volume
  ranges and reasoned waivers live in `configs/rounds/memory-r2-setup-gates.json`. A held-out set writes totals only.
  `stage.py coverage` runs the store gate alone. In memory-r2, Memory Bank's store held 0 of 31 answer values and
  still ran 93 sessions.

- **A store for wcat (`@wirecat/wirecat`).** Chats go in through `tg <profile> store import` and `conversations
  embed`, mail through `mail <profile> messages import` (run again until it says nothing is left: one run saves 200)
  and `wcat sync`, notes and meetings as Markdown folders through `files`, memories through `wcat memories add`. The
  memories are written as the owner under a pseudo terminal, since wcat files a memory from no terminal as proposed.
  A memory record can supersede an older one or invalidate it. Exported ids are opaque. memo is deprecated, so this
  replaces it for new rounds.
- **A realistic Russian archive generator for the memory-r2 round.** Claude writes the plan (world, storylines,
  40 key slots with evidence and traps), Codex writes every record from thread specs, both on subscriptions and
  isolated from the owner's settings. `scripts/memory-r2/check_data.py` runs the data checks, PII among them.
- **Danil Pismenny's Memory Bank as a variant.** dapi/memory-bank at the pinned commit e1b428d, installed as its
  README says, in experiment 1 (his design, a whole-files control and the unrestricted row) and experiment 2 (the
  agent keeps the bank across sessions). The install refuses a clone at another commit.
- **The rules-trial round.** A reproduction of the design of Danil Pismenny's agent memory trials on our own
  synthetic data: 36 Russian sources, 3 coding tasks with hidden checks (13 known and 5 unknown each), and the
  `staged` scorer, which counts stored, retrieved, old version inactive, applied and unknown apart, one row per
  check. `wcatbench trial run | contexts | probe | report | summary` runs Hermes sessions and scores them.
- **Hermes agent sessions in bubblewrap.** Each session sees its workspace, its frozen retrieval and the throwaway
  Hermes folder, nothing else. `wcatbench trial probe` proves it with no model. A session whose transcript names
  the answer key or the hidden checks counts as wrong.
- **Stores for memo, AgentMemory 0.9.30, Mem0 OSS 2.2.1, Hindsight slim 1.0.0 and OpenViking 0.4.17.1.** Each one
  runs on this machine with its own folders. Mem0 OSS and OpenViking run from their own virtualenvs.
- **`bin/hermes-codex-signin`.** Signs the owner's ChatGPT account into the throwaway Hermes folder by device code.
- **Experiment 2, rules learned from a conversation.** `wcatbench trial dialogue` runs chains of sessions A, B and
  C for two scenarios, with the rules carried only by the variant's memory: none, the agent's own notes file, memo
  written by the agent, memo fed the transcript, and OpenViking with Agent Evolution off and on.
- **Experiment 3, the corrections gate.** `wcatbench trial corrections` writes 11 rules in three versions into
  every store and checks, with no agent, that the current version is stored and found and the old ones are gone.
- **Ours, unrestricted.** `wcatbench trial unrestricted` lets the agent search memory itself with one frozen
  strategy prompt, the same for every engine, tuned only on the new `rules-trial-dev` dataset (seed 20261127).
  Tool calls, agent tokens and each search are recorded per session.
- **Two source stages.** Retrieved and old version inactive are also counted by source id, for stores that rewrite
  the text.

- **The first skeleton of wcatbench.** The adapter contracts for stores, agents, bindings and datasets, a run ledger
  that resumes, redacted JSON logs, a local SQLite full-text store, the oracle and no-op agents, and the
  deterministic answer scorer.
- **The synthetic dataset.** `wcatbench dataset build synthetic -p records=10000` writes the corpus, the questions,
  the answer key and the Mem0 subset. The corpus and subset digests equal the ones the cli-testing rounds published,
  and a test keeps them equal.

- **A test that rescores the published 2K round.** The saved answers of all seven setups in the cli-testing results
  table score exactly the published numbers, strict counts included.

- **Store builds and search scores.** `wcatbench store build | status | search` loads a dataset into a store in
  batches, resumes from what the store holds, waits until it is ready to answer, and scores recall@1, 5 and 10 of
  its own search. The recall scorer gives the published Supermemory and Mem0 numbers on their saved searches.

- **Supermemory and Mem0 stores.** One build is one Supermemory container tag or one Mem0 user. A build made by
  the earlier cli-testing scripts can be adopted with `store status --import-ledger` or `--all-sent`.

### Fixed

- **memory-r2: a session killed by a stop runs again.** A session whose agent ended by a signal from outside (a stage
  stopped mid-session, as the retest watcher pauses Hindsight, or the OOM killer) was kept as a finished error. It is
  now moved aside as `<question>.aborted-<time>` and run again, like an unfinished one.
- **memo runs on its documented default model.** The rules-trial memo store and the experiment 2 memo template
  use EmbeddingGemma, the default of @wirecat/cli-memo 0.154.0, not e5-small. `WCATBENCH_MEMO_MODEL=e5-small`
  reruns the first rows, and `WCATBENCH_MEMO_TEMPLATE` moves the template.
- **Hermes sessions with the run folder on another disk.** The session's files leave the shared Hermes folder
  file by file and the dead gateway sockets are dropped, so the next session starts.
- **A resume never sends a record the service already accepted.** While Mem0 processes, its event feed can move an
  event to a page already read, and one walk then misses it: on 2026-11-05 one walk of 6,500 adds listed 2 as
  absent. Mem0 is now read twice and merged, and a record the ledger shows as accepted is reported, not sent again.

### Changed

- **A record's time field is now `timestamp`.** It matches the corpus file, so the published digests hold.
- **Stores key records by their place in the corpus** (`r0001` …), as the earlier scripts did, so their hosted
  builds can be checked and resumed from wcatbench. `Hit.record_ids` is now `Hit.keys`, and `Store.open` takes
  the build's start time.
