from __future__ import annotations

from datetime import date

from taskscribe.core.models import CreateTask, DueDateSource, OpenTaskRef
from taskscribe.core.reconcile import (
    apply_date_defaults,
    match_open_task,
    next_working_day,
    weekday_name,
)


def test_next_working_day_skips_weekend():
    friday = date(2026, 1, 2)
    assert next_working_day(friday, {0, 1, 2, 3, 4}) == date(2026, 1, 5)
    assert next_working_day(friday, {0, 1, 2, 3, 4, 5}) == date(2026, 1, 3)


def test_weekday_name_is_code_computed():
    assert weekday_name(date(2026, 1, 5)) == "Monday"


def test_date_defaults_only_fill_undated_new_tasks():
    today = date(2026, 1, 2)
    undated = CreateTask(title="new", source_text="new")
    dated = CreateTask(title="dated", source_text="dated", due_date=date(2026, 1, 9))
    result = apply_date_defaults([undated, dated], today, {0, 1, 2, 3, 4})
    assert result[0].due_date == date(2026, 1, 5)
    assert result[0].due_date_source is DueDateSource.INFERRED
    assert result[1].due_date == date(2026, 1, 9)
    assert result[1].due_date_source == "explicit"


def test_fuzzy_match_prefers_existing_task():
    tasks = [OpenTaskRef(id=7, title="Send invoice to client")]
    assert match_open_task("Send invoice to client", tasks) == tasks[0]
    assert match_open_task("Something entirely different", tasks) is None
