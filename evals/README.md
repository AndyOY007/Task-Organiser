# Evaluation cases

This directory holds the offline evaluation skeleton. It lets you compare prompts and providers on
your own handwriting, which no public benchmark covers.

## Case format

One directory per case:

```text
evals/cases/<case-name>/
  image.png          # gitignored; image.jpg and image.jpeg are also accepted
  open_tasks.json    # list of {id, title, due_date?}
  expected_ops.json  # list of validated operation objects
```

`open_tasks.json` and `expected_ops.json` use the pydantic models from `core/models.py`. An expected
operation must include its `op` discriminator, for example:

```json
[
  {
    "op": "complete_task",
    "task_id": 1,
    "evidence": "x mark",
    "source_text": "x Review draft"
  }
]
```

Images are deliberately gitignored because notes are private. Keep real cases outside version
control or scrub them before sharing; task titles in the JSON can be personal too.

## Running

Generate the two synthetic images, then run the harness:

```sh
python evals/generate_images.py
.venv/bin/taskscribe eval evals/cases
```

`taskscribe eval` accepts either one case directory or a parent directory. It uses the configured
`LLM_PROVIDER`, so set `LLM_PROVIDER=fake` for an offline smoke test or leave the Anthropic provider
configured to score real extraction. `--date YYYY-MM-DD` overrides "today" for cases with fixed
dates. Every case runs through the same `validate_operations` and date-default code as production,
so the score reflects what the application would actually apply.

## Scores

Output is one line per case plus an aggregate:

- `type`: operation-type accuracy, as matched expected/actual operation counts over the larger count.
- `date`: share of expected explicit dates that appear in the same operation in the actual result.
  Cases without expected dates score 1.0.
- `wrong_ids`: task IDs in the actual result that are neither open in the case nor expected.
- `missed_completions`: expected `(task_id, source_text)` completion pairs that are absent.
- `duplicate_creations`: non-create expected source lines that were incorrectly emitted as new
  tasks, which is what a failed carry-over match looks like.

## Shipped cases

- `create-and-complete`: one known task is marked complete and one new dated task is added.
- `reschedule-and-ambiguous`: one task moves to a new date and an unknown task ID is flagged.

Both images are generated locally by `evals/generate_images.py`; no image bytes are committed.
