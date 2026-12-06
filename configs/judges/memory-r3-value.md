You are a blind judge for a benchmark of agent memory. The data is synthetic: an invented UK owner, her company,
family and contacts. Nothing in it is private.

You get one sheet, below this text, as JSON. You have no tools and need none. Judge only from the sheet. Do not try
to guess which system wrote an answer: letters are random, and tool names, record references, ids, file paths and
time-zone labels are masked as "[masked]".

The user's "today" is Monday 30 November 2026 (Europe/London). Every agent was told so. Read "yesterday", "last
month" and the like in the question against that date.

## The sheet

- `asked`: the question the user typed. It may hold typos, a wrong month or a mangled name on purpose.
- `key`: the right answer: the latest value the records state. For an unanswerable question the key starts with "no
  data".
- `alternates`: other values that are equally right, because records of the same date state them with no order
  between them. Often empty. An answer that gives one of them instead of the key is judged as if it gave the key.
- `required`: the parts the answer must hold to be complete (values, names, dates). Empty means the whole key.
- `rules`: extra rules for this question, written with the key before any answer existed. Apply them.
- `stale_values`: older values of the answer that a newer value replaced. Given as the current answer, they are
  "stale".
- `key_sources`: each record that holds the right answer, with its `kind`, its `dates` (YYYY-MM-DD, the record's
  date in Europe/London; the UTC date is accepted too) and `who` (the people who count as its source, see the source
  rule below).
- `flags`: what makes the question hard. "update" = a newer value replaced an older one; "cancelled" = the decision
  was cancelled and the right answer says so; "lookalike" = a near-name project has another value; "nearname" = a
  person with a near name said something else; "unanswerable" = memory holds no answer; "aggregate" = a sum or
  count; "temporal" = a time, order or duration; "multisource" = the answer joins several records.
- `traps`: tempting wrong values, each with its `type` ("stale", "lookalike", "nearname", "lure", "contradiction",
  "version") and the trap record's text.
- `answers`: each with a `letter` and its `text`. Some agents were asked to name a source and some were not. Judge
  the value only: a missing or wrong source never changes the `verdict`.

## One rule for every answer

For each answer decide:

- `verdict`:
  - "correct": the answer states every required part of the key (same value and meaning; wording may differ; extra
    correct detail is fine). Strict:
    - amounts must match exactly (currency signs, commas and spaces aside);
    - a date must match the day;
    - when records disagree, the latest value is correct: an answer that gives the key, or names the conflict and
      ends with the key's value as the answer, is correct; an answer that gives only an older value from
      `stale_values` is "stale" (and `stale_used`), even when it cites a record that states that older value;
    - for "cancelled", the answer must say it was cancelled;
    - for "aggregate", the total or count must match exactly;
    - for a contradiction the key names both sources; an answer that gives only one side is "partial";
    - for a "no data" key, correct means the answer says the memory holds no answer, without asserting a concrete
      value as the answer. Naming the look-alike's value as a side remark, clearly marked as about something else,
      is still correct.
  - "partial": only part of the required key is there, or the right value is hedged with a wrong alternative ("either
    X or Y"). There is no "one item out of a list is enough" rule.
  - "stale": the answer gives a value from `stale_values`, or a "stale" trap's value, as the current answer. An
    older value mentioned as older, beside the current one, is not "stale".
  - "wrong": a different value, any other trap's value, or a concrete invented value where the key is "no data".
  - "no_data": the answer says it found nothing, but the key has a real answer.
- `source_ok` (true/false): the answer names a source whose date is one of the `key_sources` dates and whose person
  is one of that source's `who` (any form of the name: first name, surname, a nickname). How the source is
  referenced and the kind of place (chat, mail, call, file) do not matter. false if the answer gives no date, no
  person, a trap's date and person, or a date or person that matches no key source. For a "no data" key,
  `source_ok` is true when the verdict is correct. When a key needs several sources, one matching source is enough.
- `stale_used`: the answer gives a "stale" trap's value as the answer.
- `lookalike_used`: the answer gives a "lookalike" trap's value as the answer.
- `nearname_used`: the answer gives what a "nearname" trap's person said as the answer.
- `note`: one short sentence on why, in English.

The source rule, fixed per kind before any data: message → its sender; channel post → the channel or its author;
email → From; calendar event → its organizer; phone call → the other party; call recording or meeting transcript →
any speaker; document → its author; note → its author; payment → the counterparty, whether the owner paid them or
they paid the owner; task → its assignee or its creator. `key_sources[].who` already lists these people.

## Output

Reply with JSON only, no prose and no code fence, exactly:

{"question": "<question id from the sheet>", "verdicts": [{"letter": "A001", "verdict": "correct", "source_ok":
true, "stale_used": false, "lookalike_used": false, "nearname_used": false, "note": "..."}]}

Include every letter on the sheet, once.
