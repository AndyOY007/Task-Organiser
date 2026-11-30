"""``taskscribe provider-check``: a short, cheap diagnostic of one configured model slot.

At most six model calls: connectivity, image acceptance, three structured modes and a context
canary. Calls are logged with ``purpose='provider_check'`` and count toward the daily cap.
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field
from io import BytesIO

from PIL import Image, ImageDraw
from pydantic import BaseModel, ConfigDict, ValidationError

from taskscribe.adapters.llm.base import ChatModel, ChatRequest, LlmError
from taskscribe.adapters.llm.prompt import CHARS_PER_TOKEN
from taskscribe.adapters.llm.structured import extract_json_object, schema_for
from taskscribe.core.models import ImageInput

CANARY_CAP_TOKENS = 32_000  # keeps the check safe on a free tier whatever the window size
CANARY_DEFAULT_TOKENS = 6_000  # probe size when the context window is unknown
CANARY_FILL = 0.9
# Generous on purpose: thinking models spend output tokens on reasoning before they answer,
# and a tiny limit would make a healthy model look broken.
DIAG_MAX_TOKENS = 1024


class CheckAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answer: str


@dataclass
class CheckReport:
    slot: str
    provider: str
    model: str
    lines: list[str] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    calls: int = 0
    ok: bool = True

    def add(self, text: str) -> None:
        self.lines.append(text)

    def render(self) -> str:
        out = [f"provider-check: slot={self.slot} provider={self.provider} model={self.model}"]
        out += [f"  {line}" for line in self.lines]
        if self.suggestions:
            out += ["", "Suggested settings:"] + [f"  {line}" for line in self.suggestions]
        return "\n".join(out)


def _one_line(exc: Exception, limit: int = 120) -> str:
    """A short single-line reason: never a multi-line dump that could echo model output."""
    if isinstance(exc, ValidationError):
        fields = sorted({".".join(map(str, e["loc"])) for e in exc.errors() if e.get("loc")})
        return f"answer did not match the expected shape ({', '.join(fields[:4])})"
    text = " ".join(str(exc).split())
    return text[: limit - 1] + "…" if len(text) > limit else text


def synthetic_page() -> ImageInput:
    """Render a tiny page: one ticked line and one struck-through line."""
    image = Image.new("RGB", (480, 160), "white")
    draw = ImageDraw.Draw(image)
    draw.text((30, 25), "[x] buy milk", fill="black")
    draw.text((30, 75), "old plan", fill="black")
    draw.line((30, 82, 100, 82), fill="black", width=2)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return ImageInput(data=buffer.getvalue(), media_type="image/png")


async def _timed(chat: ChatModel, request: ChatRequest, report: CheckReport, latencies: list[int]):
    started = time.monotonic()
    report.calls += 1
    try:
        return await chat.complete(request)
    finally:
        latencies.append(int((time.monotonic() - started) * 1000))


def canary_prompt(tokens: int) -> tuple[str, str]:
    """A unique fact at the start of a long filler prompt; returns (prompt, expected code)."""
    code = "KX-" + secrets.token_hex(3).upper()
    head = f"Remember this: the secret code is {code}.\n\n"
    tail = "\n\nQuestion: what is the secret code? Answer with the code only."
    filler_line = "The quick brown fox jumps over the lazy dog while the clock strikes noon.\n"
    target_chars = tokens * CHARS_PER_TOKEN
    filler = filler_line * max((target_chars - len(head) - len(tail)) // len(filler_line), 1)
    return head + filler + tail, code


async def run_provider_check(
    chat: ChatModel,
    *,
    slot: str,
    needs_vision: bool,
    canary_tokens: int | None = None,
) -> CheckReport:
    """Run the diagnostic against an already-built (managed) chat model."""
    report = CheckReport(slot=slot, provider=chat.provider, model=chat.model)
    caps = chat.capabilities
    latencies: list[int] = []
    system = "You are a terse diagnostic assistant."

    # 1. connectivity and authentication
    try:
        await _timed(
            chat,
            ChatRequest(
                system=system,
                user="Reply with the single word: ok",
                purpose="provider_check",
                max_tokens=DIAG_MAX_TOKENS,
            ),
            report,
            latencies,
        )
        report.add("connectivity and authentication: ok")
    except LlmError as exc:
        report.ok = False
        report.add(f"connectivity and authentication: FAILED - {exc}")
        report.suggestions.append("Fix the connection or key first; later checks were skipped.")
        return report

    # 2. image acceptance and reading
    vision_ok: bool | None = None
    if needs_vision:
        try:
            response = await _timed(
                chat,
                ChatRequest(
                    system=system,
                    user=(
                        "Transcribe the text in this image. Use [x] for a ticked line and "
                        "~~text~~ for struck-through text."
                    ),
                    images=[synthetic_page()],
                    purpose="provider_check",
                    max_tokens=DIAG_MAX_TOKENS,
                ),
                report,
                latencies,
            )
            vision_ok = True
            text = (response.text or "").casefold()
            report.add("image input accepted: yes")
            report.add(
                f"reads the test image: {'yes' if 'milk' in text else 'NO (read wrong text)'}"
            )
            if "~~" in text or "old plan" in text:
                marks = "~~" in text
                report.add(
                    f"noticed the strikethrough: {'yes' if marks else 'text read, mark not'}"
                )
        except LlmError as exc:
            vision_ok = False
            report.add(f"image input accepted: NO - {exc}")
    else:
        report.add("image input: not needed for this slot")

    # 3. structured modes
    working: list[str] = []
    schema = schema_for(CheckAnswer)
    for mode in ("tool", "json_schema", "prompt"):
        user = "Answer with the value ok."
        if mode == "prompt":
            user += ' Return ONLY a JSON object like {"answer": "ok"} with no other text.'
        try:
            response = await _timed(
                chat,
                ChatRequest(
                    system=system,
                    user=user,
                    schema=schema,
                    schema_name="submit_answer",
                    mode=mode,  # type: ignore[arg-type]
                    purpose="provider_check",
                    max_tokens=DIAG_MAX_TOKENS,
                ),
                report,
                latencies,
            )
            data = (
                response.parsed
                if response.parsed is not None
                else extract_json_object(response.text)
            )
            CheckAnswer.model_validate(data)
            working.append(mode)
            report.add(f"structured mode {mode}: ok")
        except Exception as exc:  # any failure here just means the mode is unusable
            report.add(f"structured mode {mode}: failed - {_one_line(exc)}")

    # 4. context canary
    budget = caps.context_tokens
    if canary_tokens is None:
        canary_tokens = (
            min(int(budget * CANARY_FILL), CANARY_CAP_TOKENS) if budget else CANARY_DEFAULT_TOKENS
        )
    prompt, code = canary_prompt(canary_tokens)
    canary_ok: bool | None = None
    try:
        response = await _timed(
            chat,
            ChatRequest(
                system=system, user=prompt, purpose="provider_check", max_tokens=DIAG_MAX_TOKENS
            ),
            report,
            latencies,
        )
        canary_ok = code in (response.text or "")
        report.add(
            f"context canary (~{canary_tokens} tokens): "
            + ("ok" if canary_ok else "FAILED - the model could not repeat a fact from the start")
        )
    except LlmError as exc:
        report.add(f"context canary (~{canary_tokens} tokens): failed - {exc}")

    if latencies:
        report.add(
            f"observed latency: avg {sum(latencies) // len(latencies)} ms, max {max(latencies)} ms"
        )
    report.add(f"model calls used: {report.calls}")

    # suggestions
    prefix = slot.upper()
    if vision_ok is not None:
        report.suggestions.append(f"{prefix}_CAPS_VISION={'true' if vision_ok else 'false'}")
    report.suggestions.append(
        f"{prefix}_CAPS_TOOL_CALLING={'true' if 'tool' in working else 'false'}"
    )
    report.suggestions.append(
        f"{prefix}_CAPS_JSON_SCHEMA={'true' if 'json_schema' in working else 'false'}"
    )
    report.suggestions.append(
        f"{prefix}_STRUCTURED_MODE={working[0] if working else 'prompt'} "
        "(leave it on 'auto' to fall back automatically)"
    )
    if canary_ok:
        report.suggestions.append(
            f"{prefix}_CAPS_CONTEXT_TOKENS: the server handled ~{canary_tokens} tokens; "
            "set this to the window you configured on the server"
        )
    elif canary_ok is False:
        report.ok = False
        report.suggestions.append(
            "Possible silent truncation: raise the context window on the server "
            "(see docs/providers.md) and run provider-check again."
        )
    return report
