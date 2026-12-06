# Memory round 3 data: corpus v3-rw with every question set and answer key

This archive is the data of the WireCat memory benchmark, round 3. It holds the archive of one person over two
years: chats, mail, calendars, bank statements, call and meeting transcripts, documents, notes and tasks. The person
and everyone around them are made up. Every record was written from scratch for this benchmark, so the whole archive
can be published and anyone can rerun the benchmark on their own memory tool.

The results and the method are on the round's page in cli-testing:
[performance/agents/memory-r3](https://github.com/WireCatLabs/cli-testing/tree/main/performance/agents/memory-r3).
The harness is [wcatbench](https://github.com/WireCatLabs/wcatbench).

## What is inside

| Path | What it is |
|---|---|
| `corpus/1x/corpus.jsonl` | 9,778 records, one JSON object per line. md5 `af6b1330a6251a11018197bfcd1110e4` |
| `native/1x/` | The same records as the files a person would export: mail as `.mbox`, chats as CSV and JSON exports, Zoom `.vtt` transcripts, calendars as `.ics`, bank statements as CSV, documents as `.docx`, `.xlsx`, `.pptx`, `.pdf` and Markdown. File-based rows import these with each tool's own documented steps. `imports.json` maps each file to its records |
| `world/roster.json` | The archive's owner and the people around them (names, relations). The Memory Bank row reads the owner's name from it |
| `questions/dev/` | The development set: the questions that tools and prompts were tuned on |
| `sealed/heldout-1/`, `sealed/heldout-2/`, `sealed/heldout-3/` | The three held-out sets the results are measured on. "Sealed" means no tool under test was tuned on them |
| `sealed/unans-1/` | 20 questions whose answer is in no record. The right answer is "not found" |
| `READY.json` | The record counts per kind and the frozen corpus md5. The harness checks the corpus against it |
| `MD5SUMS` | The md5 of every file in the archive |

Records per kind: message 5,681, mail 1,702, calendar 505, payment 450, document 448, task 326, call 300,
transcript 243, note 123.

## Formats

**A corpus record** has `id`, `kind` (and `sub`), `account`, `timestamp` (ISO 8601, UTC), `text`, `author`,
`author_id`, `source` (the chat, mailbox folder or calendar), `thread`, `reply_to` and `metadata` (subject, to and
cc for mail; the native ids each exporter needs).

**Each question set** is a folder of JSON files:

- `questions.json`: the questions as the agent sees them (`id`, `text`, `category`).
- `key.json`: what the judge reads. Per question: `answers` (the accepted values), `sources` (the record ids that
  state them), `stale_answers` (older values that count as stale, not right) and the evidence's BM25 rank.
- `keys.json`: the full key. Per question: the evidence record ids, the traps, the accepted forms of the value
  (`value_forms`), the stale forms, `required` (what a full answer must contain) and the judge's rules.
- `variants.json`: reworded variants of a question (dev only; empty elsewhere).

### Two key lines for the held-out sets

When two records disagree, the latest record that states a value is the answer (rule KEYS-LATEST).

- **Official line**: `key-latest.json` and `keys-latest.json`. The main results table on the round's page uses
  these. `key.json` and `keys.json` beside them are the keys before KEYS-LATEST, kept for the record. heldout-1
  `q830b3f0b` has no key in this line (its wording admits another record's value), so heldout-1 asks 42 questions.
- **Reviewed line**: `key-reviewed.json` and `keys-reviewed.json`. Before the round closed, the keys of the hardest
  questions were read again by fresh readers who saw only the question, its key and the corpus. The page reports
  this line separately. It differs from the official line in these questions:
  - changed (10): heldout-1 `q83d02e42`, `q9fd51321`, `qaa4bbd2e`, `qed500b78`; heldout-2 `q0d477f53`,
    `qb66cf1cf`; heldout-3 `q91116d28`, `qa33b30f6`, `qc03d7ce2`, `qc83e8261`;
  - dropped, no defensible answer (2): heldout-1 `q263565e7`, heldout-3 `q2d3542f9`.

  Each changed entry carries a `key_review` field (batch, verdict, date). The dropped questions are absent from the
  reviewed files but still in `questions.json`, because the official line asks them. A stage with
  `--keys reviewed` skips every question that has no key in the line and prints its id, so on the reviewed line the
  held-out sets count 88 answerable questions, not 90.

dev and unans-1 have one key line: `key.json` and `keys.json`.

## How to rerun the benchmark

You need [uv](https://docs.astral.sh/uv/), [Task](https://taskfile.dev), the agent (Hermes) and model access for the
agent and the judges. The steps:

1. Check the download against its `.sha256` file, then unpack it:
   `sha256sum -c memory-r3-data-v1.tar.gz.sha256 && tar xzf memory-r3-data-v1.tar.gz`.
2. Check the files: `cd memory-r3-data-v1 && md5sum -c MD5SUMS`.
3. Clone wcatbench and run `task install`.
4. Point the harness at the unpacked folder:
   `export WCATBENCH_R3_DATA=/path/to/memory-r3-data-v1 WCATBENCH_R3_FINAL_DATA=/path/to/memory-r3-data-v1`.
5. Build the stores and run one stage per row and set. For example, Basic Memory on heldout-1 with the official keys:

   ```sh
   uv run python scripts/memory-r3/round.py stage --size 1x --set heldout-1 --rows basic-memory-md \
     --name batch-1-b-basic-memory-md --prompt b --keys latest --judge-mode value
   ```

   Use `--keys reviewed` for the reviewed line. The store build, store check and pilot commands are listed at the
   top of `scripts/memory-r3/round.py`. To add your own tool, add a row (`ROWS` and the tool line in
   `src/wcatbench/pipeline/memory_r3.py`, plus its store build and sandbox setup; the `qmd-md` row is a worked
   example).

## How the data was checked before publication

- Every file, including the text inside Office files and PDFs, was scanned locally with
  `scripts/memory-r3/pack_data.py`, which reuses the round's PII checks (`scripts/memory-r3/checks/pii.py`):
  emails and links only on reserved domains (`.example`, `.test`, `.invalid`), phone numbers only from the ranges
  set aside for fiction, no card numbers or IBANs that pass their checksum, no name or identifier of the person who
  built the benchmark, no local paths, no Cyrillic, and gitleaks for secrets. Two link hosts outside the reserved
  domains remain and were judged harmless: `www.apple.com` in the default printer settings that every `.pptx` file
  carries from its template, and `intranet.kestrel.works`, the made-up intranet of the persona's employer, in one
  chat message.
- Before the questions were written, the round's data checks found no famous person's name and no real brand or
  public body in the records (checks PII-1 and PII-3).

## Licence

The data is licensed under [Creative Commons Attribution 4.0 International (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/):
use, share and adapt it for any purpose, with credit to "WireCat memory benchmark, round 3". The wcatbench code is
under its own Apache 2.0 licence.
