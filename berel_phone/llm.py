"""LLM layer: a per-call Conversation that streams text and runs tools (Gemini function calling).

A Conversation yields events:
  TextDelta(text)            - a piece of the spoken reply, as soon as the model produces it
  ToolCall(name, args)       - emitted BEFORE the tool runs (so the call can say a filler line)
The conversation runs the tool itself through the `execute_tool` callback and keeps going until the
model produces a final answer. The consumer may stop iterating at any point (interrupt, end_call);
history is kept consistent either way.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, Protocol

log = logging.getLogger("berel.llm")

ExecuteTool = Callable[[str, dict], Awaitable[dict]]


@dataclass
class TextDelta:
    text: str


@dataclass
class ToolCall:
    name: str
    args: dict = field(default_factory=dict)


Event = TextDelta | ToolCall


class Conversation(Protocol):
    def stream_reply(self, user_text: str, execute_tool: ExecuteTool) -> AsyncIterator[Event]: ...

    def mark_interrupted(self, spoken_text: str) -> None: ...

    def add_note(self, text: str) -> None: ...


class LLMFactory(Protocol):
    def new_conversation(self, system_prompt: str) -> Conversation: ...


class GeminiFactory:
    """Creates Gemini conversations. Uses the google-genai SDK (Apache-2.0)."""

    def __init__(self, api_key: str, model: str, tool_declarations: list[dict], thinking_level: str = "",
                 max_tool_rounds: int = 5):
        from google import genai  # imported lazily so tests don't need network or a key

        self._genai = genai
        self.client = genai.Client(api_key=api_key)
        self.model = model
        self.tool_declarations = tool_declarations
        self.thinking_level = thinking_level
        self.max_tool_rounds = max_tool_rounds

    def new_conversation(self, system_prompt: str) -> "GeminiConversation":
        return GeminiConversation(self, system_prompt)


class GeminiConversation:
    def __init__(self, factory: GeminiFactory, system_prompt: str):
        from google.genai import types

        self.types = types
        self.f = factory
        self.history: list[Any] = []
        decls = [
            types.FunctionDeclaration(
                name=d["name"], description=d["description"], parameters_json_schema=d["parameters"]
            )
            for d in factory.tool_declarations
        ]
        cfg: dict[str, Any] = dict(
            system_instruction=system_prompt,
            tools=[types.Tool(function_declarations=decls)],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            max_output_tokens=600,
        )
        if factory.thinking_level:
            cfg["thinking_config"] = types.ThinkingConfig(thinking_level=factory.thinking_level)
        self.config = types.GenerateContentConfig(**cfg)

    def add_note(self, text: str) -> None:
        t = self.types
        self.history.append(t.Content(role="user", parts=[t.Part(text=f"[system note] {text}")]))
        self.history.append(t.Content(role="model", parts=[t.Part(text="Understood.")]))

    def mark_interrupted(self, spoken_text: str) -> None:
        t = self.types
        for content in reversed(self.history):
            if content.role != "model":
                continue
            if any(p.text for p in content.parts or [] if not getattr(p, "thought", False)):
                kept = [p for p in content.parts if not p.text or getattr(p, "thought", False)]
                cut = (spoken_text or "").strip()
                content.parts = kept + [t.Part(text=(cut + " ... [cut off by the caller]").strip())]
                return

    async def stream_reply(self, user_text: str, execute_tool: ExecuteTool) -> AsyncIterator[Event]:
        t = self.types
        self.history.append(t.Content(role="user", parts=[t.Part(text=user_text)]))
        for _round in range(self.f.max_tool_rounds + 1):
            parts: list[Any] = []
            calls: list[Any] = []
            committed = False
            try:
                stream = await self.f.client.aio.models.generate_content_stream(
                    model=self.f.model, contents=self.history, config=self.config
                )
                async for chunk in stream:
                    cand = (chunk.candidates or [None])[0]
                    if not cand or not cand.content or not cand.content.parts:
                        continue
                    for p in cand.content.parts:
                        parts.append(p)  # keep raw parts (thought signatures must round-trip)
                        if p.function_call:
                            calls.append(p.function_call)
                        elif p.text and not getattr(p, "thought", False):
                            yield TextDelta(p.text)
                self.history.append(t.Content(role="model", parts=parts or [t.Part(text="")]))
                committed = True
            finally:
                if not committed:
                    # Cancelled mid-stream: keep only the text that was produced.
                    spoken = [p for p in parts if p.text and not getattr(p, "thought", False)]
                    if spoken:
                        self.history.append(t.Content(role="model", parts=spoken))
            if not calls:
                return
            responses: list[Any] = []
            try:
                for c in calls:
                    args = dict(c.args or {})
                    yield ToolCall(c.name, args)
                    result = await execute_tool(c.name, args)
                    responses.append(t.Part.from_function_response(name=c.name, response=result))
            finally:
                # Every function_call needs a function_response, even if we were stopped.
                done = {r.function_response.name for r in responses}
                for c in calls:
                    if c.name not in done:
                        responses.append(t.Part.from_function_response(
                            name=c.name, response={"ok": True, "note": "not executed"}))
                self.history.append(t.Content(role="user", parts=responses))
        yield TextDelta("I'm sorry, I couldn't finish looking that up.")
