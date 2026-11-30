# Default conventions

Copy this file to `conventions.md` and edit it to match the way you write your notes.

- A tick, check mark, line through an item, or the word "done" next to an item means it is
  complete. Emit `complete_task` and put the visible mark in `evidence`.
- An arrow or a date written next to an item means the item moves to that date. Emit
  `reschedule_task` with the new date.
- A heading or labelled section such as "Notes" marks informational lines. Emit `add_note` for
  those lines.
- A plain line with no completion or move marker is a new task or objective. Use `kind=objective`
  only when the line clearly describes a longer-term aim.
- If a mark or heading is unclear, emit `flag_ambiguous` instead of guessing.
