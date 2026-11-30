from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from taskscribe.core.guards import (
    GuardConfig,
    clean_text,
    exceeds_mass_change,
    run_guards,
    source_agreement,
)
from taskscribe.core.models import (
    AddNote,
    CompleteTask,
    CreateTask,
    FlagAmbiguous,
    RescheduleTask,
    Task,
)

TODAY = date(2026, 1, 5)


def _task(task_id: int, title: str, status: str = "open") -> Task:
    return Task(
        id=task_id,
        kind="task",
        title=title,
        status=status,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


TASKS = [
    _task(1, "Call the dentist"),
    _task(2, "Draft quarterly summary"),
    _task(3, "Buy printer paper"),
]


def _only(result):
    assert len(result.operations) == 1
    return result.operations[0]


def test_guard_1_unknown_task_id_is_flagged():
    result = run_guards(
        [CompleteTask(task_id=99, evidence="x", source_text="x thing")], TASKS, TODAY
    )
    flag = _only(result)
    assert isinstance(flag, FlagAmbiguous) and flag.reason == "unknown task id"
    assert flag.candidate_task_ids == [99]


def test_guard_1_closed_task_id_is_flagged():
    tasks = [_task(1, "Call the dentist", status="done")]
    result = run_guards(
        [CompleteTask(task_id=1, evidence="x", source_text="x Call the dentist")], tasks, TODAY
    )
    assert _only(result).reason == "unknown task id"


def test_guard_2_past_dates_are_flagged_on_create_and_reschedule():
    result = run_guards(
        [
            CreateTask(title="Old", due_date=date(2025, 12, 1), source_text="Old"),
            RescheduleTask(
                task_id=1, new_due_date=date(2025, 12, 1), source_text="call the dentist -> dec"
            ),
        ],
        TASKS,
        TODAY,
    )
    assert [op.reason for op in result.operations] == ["date in the past"] * 2


def test_guard_2_dates_beyond_the_horizon_are_flagged_and_horizon_is_configurable():
    far = TODAY + timedelta(days=1000)
    op = CreateTask(title="Far away", due_date=far, source_text="Far away")
    assert _only(run_guards([op], TASKS, TODAY)).reason == "date implausibly far in the future"
    allowed = GuardConfig(future_horizon_days=2000)
    assert isinstance(_only(run_guards([op], TASKS, TODAY, allowed)), CreateTask)


def test_guard_3_source_text_must_resemble_the_task():
    wrong = CompleteTask(task_id=1, evidence="tick", source_text="✓ water the plants")
    flag = _only(run_guards([wrong], TASKS, TODAY))
    assert isinstance(flag, FlagAmbiguous)
    assert flag.reason == "page text does not resemble task #1"
    assert flag.intended == "complete_task" and flag.candidate_task_ids == [1]


def test_guard_3_matching_text_passes_even_with_marks_and_extra_words():
    ok = CompleteTask(task_id=1, evidence="[x]", source_text="[x] call the dentist friday")
    assert isinstance(_only(run_guards([ok], TASKS, TODAY)), CompleteTask)
    assert source_agreement("Call the dentist", "~~call the dentist~~") >= 90


def test_guard_3_threshold_is_configurable():
    op = CompleteTask(task_id=2, evidence="x", source_text="quarterly report draft")
    assert isinstance(
        _only(run_guards([op], TASKS, TODAY, GuardConfig(match_min=10))), CompleteTask
    )
    assert isinstance(
        _only(run_guards([op], TASKS, TODAY, GuardConfig(match_min=100))), FlagAmbiguous
    )


def test_guard_4_duplicate_creation_is_flagged_with_the_candidate():
    op = CreateTask(title="Call the dentist", source_text="Call the dentist")
    flag = _only(run_guards([op], TASKS, TODAY))
    assert flag.reason == "possible duplicate of #1" and flag.candidate_task_ids == [1]
    assert flag.intended == "create_task" and flag.intended_title == "Call the dentist"


def test_guard_4_distinct_creation_passes():
    op = CreateTask(title="Renew passport", source_text="Renew passport")
    assert isinstance(_only(run_guards([op], TASKS, TODAY)), CreateTask)


def test_guard_5_two_operations_on_one_task_are_both_flagged():
    result = run_guards(
        [
            CompleteTask(task_id=2, evidence="x", source_text="x draft quarterly summary"),
            RescheduleTask(
                task_id=2,
                new_due_date=date(2026, 2, 1),
                source_text="draft quarterly summary -> feb",
            ),
        ],
        TASKS,
        TODAY,
    )
    assert all(isinstance(op, FlagAmbiguous) for op in result.operations)
    assert all("several operations on task #2" in op.reason for op in result.operations)


def test_guard_5_near_identical_creations_are_flagged():
    result = run_guards(
        [
            CreateTask(title="Email the landlord", source_text="a"),
            CreateTask(title="Email the landlord.", source_text="b"),
            CreateTask(title="Something else entirely", source_text="c"),
        ],
        [],
        TODAY,
    )
    kinds = [type(op).__name__ for op in result.operations]
    assert kinds == ["FlagAmbiguous", "FlagAmbiguous", "CreateTask"]


def test_guard_6_mass_change_is_detected_over_the_fraction():
    many = [CompleteTask(task_id=t.id, evidence="x", source_text=f"x {t.title}") for t in TASKS[:2]]
    result = run_guards(many, TASKS, TODAY)  # 2 of 3 open tasks
    assert result.mass_change is True
    assert exceeds_mass_change(many[:1], 3, 0.5) is False
    assert exceeds_mass_change(many, 0, 0.5) is False
    assert (
        run_guards(many, TASKS, TODAY, GuardConfig(mass_change_fraction=0.9)).mass_change is False
    )


def test_guard_7_titles_are_trimmed_capped_and_stripped_of_control_characters():
    op = CreateTask(title="  Pay\x00 the\x07 bill\n now  ", source_text="s")
    assert _only(run_guards([op], [], TODAY)).title == "Pay the bill now"
    long = CreateTask(title="x" * 1000, source_text="s")
    assert len(_only(run_guards([long], [], TODAY)).title) <= 200


def test_guard_7_empty_title_is_flagged_not_dropped():
    op = CreateTask(title=" \x00 ", source_text="a blank line")
    flag = _only(run_guards([op], [], TODAY))
    assert isinstance(flag, FlagAmbiguous) and flag.reason == "empty title"


def test_empty_note_is_flagged_and_note_text_is_cleaned():
    assert isinstance(
        _only(run_guards([AddNote(body="\x00", source_text="s")], [], TODAY)), FlagAmbiguous
    )
    note = _only(run_guards([AddNote(body="ask\x00  about desk", source_text="s")], [], TODAY))
    assert note.body == "ask about desk"


def test_fired_guards_are_reported_and_model_flags_do_not_count():
    result = run_guards(
        [
            FlagAmbiguous(source_text="?", reason="model unsure"),
            CompleteTask(task_id=99, evidence="x", source_text="x"),
        ],
        TASKS,
        TODAY,
    )
    assert result.fired == ["unknown task id"]


def test_input_is_not_mutated_and_a_flag_never_disappears():
    ops = [CompleteTask(task_id=99, evidence="x", source_text="x")]
    result = run_guards(ops, TASKS, TODAY)
    assert isinstance(ops[0], CompleteTask) and len(result.operations) == 1


def test_clean_text_normalises_whitespace():
    assert clean_text("a\r\n\tb   c", 100) == "a b c"
