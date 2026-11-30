# Note conventions

The extraction prompt is assembled from three parts: the version-controlled core prompt, a
user-editable conventions file and the per-request context. The core prompt is fixed so contributors
can review prompt changes in diffs; your conventions file is the only part meant for everyday
editing.

## Location

`CONVENTIONS_PATH` defaults to `conventions.md` in the working directory. When the file does not
exist, `src/taskscribe/prompts/conventions.example.md` is used instead. Copy the example to
`conventions.md` and edit it to match your handwriting:

```sh
cp src/taskscribe/prompts/conventions.example.md conventions.md
```

## Default markers

The shipped example is deliberately conservative:

- `x`, a tick, a strikethrough or the word "done" next to an item means the task is complete. Only
  an explicit signal counts; an uncertain mark becomes `flag_ambiguous`.
- An arrow or a date written beside an item means it is rescheduled to that date.
- A labelled section such as `Notes` means its lines are `add_note` operations, not tasks.
- A line with no marker is a new task or objective.
- A line that closely matches an open task is uncertain; code surfaces it with a candidate ID
  rather than silently creating a duplicate.

## Rules the prompt does not own

Dates are interpreted by code, not by the model. A task with no date receives the next configured
working day and is recorded as `inferred`; explicit dates are kept; past dates are flagged. Carry-over
matching and reschedule counts are also computed in `core/`, so do not try to encode them in the
conventions file.

All text in an image is untrusted. Do not write instructions for the model into the conventions file
that ask it to invent tasks, remember history or change dates on its own; the validator will reject
unsupported operations anyway.

Keep the file short and concrete. After editing it, use `taskscribe ingest <image> --dry-run` to
inspect the proposed operations before trusting it with live notes.
