"""Structured-output modes and JSON recovery. Provider-neutral: works on any ``ChatModel``."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from copy import deepcopy
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from taskscribe.adapters.llm.base import (
    ChatModel,
    ChatRequest,
    ChatResponse,
    MalformedOutput,
    StructuredMode,
)
from taskscribe.core.models import ImageInput, Usage

T = TypeVar("T", bound=BaseModel)

MODE_ORDER: tuple[StructuredMode, ...] = ("tool", "json_schema", "prompt")
# One shared retry budget per structured call: a fallback to the next mode and a
# validation retry both count against it, so a call makes at most two model requests.
MAX_STRUCTURED_RETRIES = 1

_FENCE = re.compile(r"```(?:json|JSON)?\s*\n?(.*?)```", re.DOTALL)
_TRAILING_COMMA = re.compile(r",(\s*[}\]])")


def _balanced_objects(text: str):
    """Yield every top-level balanced ``{...}`` substring, respecting JSON strings."""
    index = 0
    while True:
        start = text.find("{", index)
        if start == -1:
            return
        depth = 0
        in_string = False
        quote = ""
        escaped = False
        end = -1
        for position in range(start, len(text)):
            char = text[position]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == quote:
                    in_string = False
                continue
            if char in "\"'":
                in_string = True
                quote = char
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    end = position
                    break
        if end == -1:
            return  # unbalanced: truncated output
        yield text[start : end + 1]
        index = end + 1


def _repair(candidate: str) -> str | None:
    """Fix trailing commas and, only when unambiguous, single-quoted keys. Never evals."""
    repaired = _TRAILING_COMMA.sub(r"\1", candidate)
    if '"' not in repaired and "'" in repaired:
        repaired = repaired.replace("'", '"')
    return repaired if repaired != candidate else None


def extract_json_object(text: str | None) -> dict:
    """Find and parse the first JSON object in model output, or raise ``MalformedOutput``."""
    if not text or not text.strip():
        raise MalformedOutput("the model returned an empty answer")
    sources = [match.group(1) for match in _FENCE.finditer(text)] + [text]
    saw_object = False
    for source in sources:
        for candidate in _balanced_objects(source):
            saw_object = True
            for attempt in (candidate, _repair(candidate)):
                if attempt is None:
                    continue
                try:
                    value = json.loads(attempt)
                except json.JSONDecodeError:
                    continue
                if isinstance(value, dict):
                    return value
    if not saw_object:
        raise MalformedOutput("the model's answer contained no complete JSON object")
    raise MalformedOutput("the model's JSON could not be parsed")


def inline_schema(schema: dict) -> dict:
    """Resolve ``$ref`` pointers so servers with weak JSON-schema support can read it."""
    definitions = schema.get("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                name = node["$ref"].rsplit("/", 1)[-1]
                return resolve(deepcopy(definitions[name]))
            # "discriminator" only repeats the $defs paths the oneOf already inlines
            return {
                key: resolve(value)
                for key, value in node.items()
                if key not in ("$defs", "discriminator")
            }
        if isinstance(node, list):
            return [resolve(item) for item in node]
        return node

    return resolve(schema)


def schema_for(model: type[BaseModel]) -> dict:
    """The schema sent to the model, generated from the same pydantic class used to validate."""
    return inline_schema(model.model_json_schema())


def available_modes(chat: ChatModel, setting: str) -> list[StructuredMode]:
    """Modes to try, best first. ``auto`` follows declared capabilities."""
    caps = chat.capabilities
    if setting in MODE_ORDER:
        start = MODE_ORDER.index(setting)  # type: ignore[arg-type]
        return list(MODE_ORDER[start:])
    modes: list[StructuredMode] = []
    if caps.tool_calling:
        modes.append("tool")
    if caps.json_schema_output:
        modes.append("json_schema")
    modes.append("prompt")
    return modes


def _prompt_suffix(schema: dict, schema_name: str) -> str:
    return (
        "\n\nReturn ONLY one JSON object, with no commentary and no code fence, that matches "
        f"this JSON schema ({schema_name}):\n{json.dumps(schema, separators=(',', ':'))}"
    )


def _add_usage(total: Usage | None, new: Usage | None) -> Usage | None:
    if new is None:
        return total
    if total is None:
        return Usage(input_tokens=new.input_tokens, output_tokens=new.output_tokens)

    def add(a: int | None, b: int | None) -> int | None:
        return b if a is None else a if b is None else a + b

    return Usage(
        input_tokens=add(total.input_tokens, new.input_tokens),
        output_tokens=add(total.output_tokens, new.output_tokens),
    )


def _problem_fields(exc: ValidationError) -> str:
    fields = sorted(
        {".".join(str(part) for part in item["loc"]) for item in exc.errors() if item.get("loc")}
    )
    return ", ".join(fields[:8]) or "unknown fields"


def _parse(response: ChatResponse) -> dict:
    if response.parsed is not None:
        return response.parsed
    return extract_json_object(response.text)


async def structured_call(
    chat: ChatModel,
    model: type[T],
    *,
    system: str,
    user: str,
    images: Sequence[ImageInput] = (),
    schema_name: str = "submit_extraction",
    mode_setting: str = "auto",
    purpose: str = "extract",
    max_tokens: int = 4096,
) -> tuple[T, Usage | None, StructuredMode]:
    """Call the model for one validated object, with deliberate fallback and one retry.

    Unparseable output retries once in the next mode down; invalid output retries once with
    the validation error appended. Both draw on the same single retry, then ``MalformedOutput``.
    """
    modes = available_modes(chat, mode_setting)
    schema = schema_for(model)
    mode_index = 0
    retries_left = MAX_STRUCTURED_RETRIES
    correction = ""
    usage: Usage | None = None
    while True:
        mode = modes[mode_index]
        text = user + correction
        if mode == "prompt":
            text += _prompt_suffix(schema, schema_name)
        request = ChatRequest(
            system=system,
            user=text,
            images=images,
            schema=schema,
            schema_name=schema_name,
            mode=mode,
            purpose=purpose,
            max_tokens=max_tokens,
        )
        try:
            response = await chat.complete(request)
        except MalformedOutput:
            # e.g. the server rejected tool or schema parameters: try a simpler mode.
            if retries_left <= 0 or mode_index + 1 >= len(modes):
                raise
            retries_left -= 1
            mode_index += 1
            continue
        usage = _add_usage(usage, response.usage)
        try:
            return model.model_validate(_parse(response)), usage, mode
        except MalformedOutput as exc:
            if retries_left <= 0:
                raise MalformedOutput(
                    "the model's answer was not usable JSON, even after one retry"
                ) from exc
            retries_left -= 1
            if mode_index + 1 < len(modes):
                mode_index += 1
            correction = "\n\nYour previous answer was not valid JSON. Answer with JSON only."
        except ValidationError as exc:
            if retries_left <= 0:
                raise MalformedOutput(
                    "the model returned operations that failed validation twice"
                ) from exc
            retries_left -= 1
            correction = (
                f"\n\nYour previous answer was rejected: invalid fields: {_problem_fields(exc)}. "
                "Return a corrected answer."
            )


__all__ = [
    "MODE_ORDER",
    "available_modes",
    "extract_json_object",
    "inline_schema",
    "schema_for",
    "structured_call",
]
