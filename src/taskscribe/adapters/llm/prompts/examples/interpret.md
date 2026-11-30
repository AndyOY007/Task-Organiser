Example 1 (made-up data)

Open tasks:
- #4: Book dentist | 2026-03-09
- #7: Draft quarterly summary | 2026-03-09
- #9: Order printer paper | 2026-03-10

Transcription:
Monday
[x] book dentist
[ ] draft quarterly summary -> Thursday
~~order printer paper~~
call the plumber 14/03
Ideas: ask about a standing desk

Answer:
{"transcription": "Monday\n[x] book dentist\n[ ] draft quarterly summary -> Thursday\n~~order printer paper~~\ncall the plumber 14/03\nIdeas: ask about a standing desk", "operations": [
{"op": "complete_task", "task_id": 4, "evidence": "[x]", "source_text": "[x] book dentist"},
{"op": "reschedule_task", "task_id": 7, "new_due_date": "2026-03-12", "source_text": "[ ] draft quarterly summary -> Thursday"},
{"op": "flag_ambiguous", "source_text": "~~order printer paper~~", "reason": "struck through: done or cancelled?", "candidate_task_ids": [9]},
{"op": "create_task", "title": "Call the plumber", "kind": "task", "due_date": "2026-03-14", "due_date_source": "explicit", "source_text": "call the plumber 14/03"},
{"op": "add_note", "body": "Ask about a standing desk", "source_text": "Ideas: ask about a standing desk"}
]}

Example 2 (made-up data)

Open tasks:
- #2: Water the plants | no date

Transcription:
water plants
[unclear] the car

Answer:
{"transcription": "water plants\n[unclear] the car", "operations": [
{"op": "flag_ambiguous", "source_text": "water plants", "reason": "same as open task #2? no completion mark", "candidate_task_ids": [2]},
{"op": "flag_ambiguous", "source_text": "[unclear] the car", "reason": "unreadable word", "candidate_task_ids": []}
]}
