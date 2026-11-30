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

## Operations and guards

The model never writes to the database. It proposes operations against IDs in the supplied context;
model-independent guards (`core/guards.py`) then check every operation. A guard that fires turns the
operation into a `flag_ambiguous` with a specific reason; nothing is dropped or applied silently.

| Guard | Reason shown |
|---|---|
| unknown or closed task ID | `unknown task id` |
| date in the past, or beyond `GUARD_FUTURE_HORIZON_DAYS` | `date in the past`, `date implausibly far in the future` |
| page text does not resemble the task (below `GUARD_MATCH_MIN`) | `page text does not resemble task #N` |
| new task that closely matches an open one (at or above `GUARD_DUPLICATE_MIN`) | `possible duplicate of #N` |
| several operations on one task, or near-identical creations | `several operations on task #N`, `near-identical new tasks on one page` |
| empty title or note | `empty title`, `empty note` |

Titles are also trimmed, capped in length and stripped of control characters. A proposal that would
complete or move more than `GUARD_MASS_CHANGE_FRACTION` of the open tasks carries a warning and needs
an extra confirmation. An extraction with zero operations is "nothing found", not success.

The user resolves each flag in one tap: pick a candidate task, create as a new task, or ignore it.
Unresolved flags change nothing on confirm. At confirm time, an operation whose task is no longer
open is skipped (and counted), not fatal.
