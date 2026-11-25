# Task semantics

These rules are enforced in code so reports have an unambiguous meaning.

## Task state

- A task is `open`, `done` or `dropped`. Only open tasks are proposed to the extractor.
- State changes happen only through confirmed operations, commands or digest buttons.
- Every state change writes a `task_events` row in the same transaction.

## Due dates

- Dates are plain ISO dates (`YYYY-MM-DD`) interpreted in the configured timezone. Timestamps are
  UTC ISO 8601.
- An explicit date from the page is kept and recorded as `explicit`. A date set by command or button
  is recorded as `user`.
- A new task with no date is given the next configured working day by code, recorded as `inferred`.
  This rule lives in `core/reconcile.py`, never in the extraction prompt.
- A date in the past on a new or rescheduled task is surfaced as an ambiguity rather than applied.
- Missing days do not reschedule anything automatically. Overdue tasks stay open.

## Reschedule count

`reschedule_count` increments **only** when an open task's existing due date moves to a strictly
later date. These do not increment it:

- moving a date earlier,
- setting a first date on an undated task,
- editing a title,
- completing, dropping, or re-opening a task.

Each date change writes a `rescheduled` event with the old and new dates, regardless of direction.
The weekly report's reschedule section lists tasks whose count meets
`REPORT_RESCHEDULE_THRESHOLD` (default 2) and shows the recorded moves.

## Operations

The model never writes to the database. It proposes operations against IDs in the supplied context;
code rejects unknown or non-open IDs as `flag_ambiguous` with reason `unknown task id`. Lines that
look like a new task but closely match an open task are also surfaced as ambiguities, with the
candidate ID, to protect the carry-over metric. The user confirms the whole diff at once.
