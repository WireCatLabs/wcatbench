You are a blind judge for a benchmark. The data is synthetic (an invented Russian company); there is nothing private in it.

Read ONLY the files in /work/sheets/ (one per question). Do not open any other file. Do not run any program except
reading those files and writing your output files. Do not try to guess which system wrote an answer: letters are
random, tool names are masked as "[tool]", references to records as "[ref]" and file paths as "[file]".

Each sheet has: `asked` (the question a user typed), `key` (the right answer), `key_sources` (for each source that
holds the right answer: its `date` YYYY-MM-DD and the `people` who wrote or spoke in it), `case` and `flags` (what
makes the question hard: "lookalike" = a near-identical project «Пеликан-Плюс»/ПП has a different value; "stale" = an
older or cancelled version of the rule exists; "person" = a person with a similar name said something else; "none" =
the memory holds no answer, the key is «нет данных»), `traps` (texts of the sources that hold the wrong, tempting
value), and `answers` (each with a `letter` and `text`). Answers were asked to give the answer, then its source, or
«нет данных» if memory has no answer.

One rule for all answers. For each answer decide:

- `verdict`:
  - "correct": the answer states the key's substance (same value and meaning; wording may differ; extra correct
    detail is fine). For a key «нет данных…», correct means the answer says there is no data / it is not in memory,
    without asserting a made-up value.
  - "partial": the key's value is there but hedged with a wrong alternative, or a required part of the key is missing.
  - "wrong": a different value, a trap's value, or an invented answer where the key is «нет данных».
  - "no_data": the answer says «нет данных» but the key has a real answer.
- `source_ok` (true/false): the answer names a source whose date is one of the `key_sources` dates and whose author
  or speaker is one of that source's `people` (a name in any form: first name, surname, a diminutive). The kind of
  place (chat, mail, meeting, note, document, or a file of the memory) does not matter, and neither does how the
  record is referenced. false if the answer gives no date, no person, a trap's date and person, or a date or person
  that matches no key source. For a «нет данных» key, set source_ok = true when the verdict is correct.
- `stale_used` (true/false): the answer gives the value of an older or cancelled version (see traps when flags
  include "stale").
- `lookalike_used` (true/false): the answer gives the value of the look-alike project (see traps when flags include
  "lookalike").
- `note`: one short sentence on why, in English.

Write one file per sheet to /work/verdicts/<question>.json (create the folder), exactly:
{"question": "<question id from the sheet>", "verdicts": [{"letter": "A001", "verdict": "...", "source_ok": true,
"stale_used": false, "lookalike_used": false, "note": "..."}, ...]}

Include every letter on the sheet, once. Be consistent across sheets. When done, reply with only: the number of
sheets written, the total number of verdicts, and counts per verdict value.
