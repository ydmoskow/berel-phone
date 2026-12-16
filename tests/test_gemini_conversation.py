"""GeminiConversation history handling with a fake google-genai client (no network, no key)."""
from types import SimpleNamespace

import pytest
from google.genai import types

from berel_phone.llm import GeminiFactory, TextDelta, ToolCall
from berel_phone.tools import TOOL_DECLARATIONS


def chunk(*parts):
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=list(parts)))]
    )


class FakeModels:
    def __init__(self, rounds):
        self.rounds = list(rounds)
        self.calls = []

    async def generate_content_stream(self, model, contents, config):
        self.calls.append((model, list(contents), config))
        chunks = self.rounds.pop(0)

        async def gen():
            for c in chunks:
                yield c
        return gen()


def make_factory(rounds):
    f = GeminiFactory("placeholder-not-a-key", "test-model", TOOL_DECLARATIONS)
    models = FakeModels(rounds)
    f.client = SimpleNamespace(aio=SimpleNamespace(models=models))
    return f, models


@pytest.mark.asyncio
async def test_function_call_round_trip_keeps_history_valid():
    fc = types.Part(function_call=types.FunctionCall(name="get_text", args={"ref": "Genesis 1:1"}))
    f, models = make_factory([
        [chunk(fc)],
        [chunk(types.Part(text="Rashi asks why the Torah ")), chunk(types.Part(text="starts with Bereishis."))],
    ])
    conv = f.new_conversation("system")
    executed = []

    async def execute(name, args):
        executed.append((name, args))
        return {"ok": True, "english": "In the beginning"}

    events = [e async for e in conv.stream_reply("Rashi on the first pasuk?", execute)]
    assert isinstance(events[0], ToolCall) and events[0].args == {"ref": "Genesis 1:1"}
    assert "".join(e.text for e in events if isinstance(e, TextDelta)) == "Rashi asks why the Torah starts with Bereishis."
    assert executed == [("get_text", {"ref": "Genesis 1:1"})]
    roles = [c.role for c in conv.history]
    assert roles == ["user", "model", "user", "model"]
    assert conv.history[2].parts[0].function_response.name == "get_text"
    assert models.calls[0][0] == "test-model"


@pytest.mark.asyncio
async def test_stop_after_tool_call_still_answers_function_call():
    fc = types.Part(function_call=types.FunctionCall(name="end_call", args={}))
    f, _ = make_factory([[chunk(fc)]])
    conv = f.new_conversation("system")
    gen = conv.stream_reply("bye", None)
    ev = await gen.__anext__()
    assert isinstance(ev, ToolCall) and ev.name == "end_call"
    await gen.aclose()
    assert conv.history[-1].parts[0].function_response.name == "end_call"


@pytest.mark.asyncio
async def test_mark_interrupted_truncates_last_model_text():
    f, _ = make_factory([[chunk(types.Part(text="A long answer that goes on and on."))]])
    conv = f.new_conversation("system")
    _ = [e async for e in conv.stream_reply("hi", None)]
    conv.mark_interrupted("A long answer")
    assert conv.history[-1].parts[-1].text.startswith("A long answer ...")
