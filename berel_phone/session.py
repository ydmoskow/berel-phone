"""One phone call over the Conversation Relay WebSocket.

Message reference: https://www.twilio.com/docs/voice/conversationrelay/websocket-messages
Inbound:  setup, prompt, interrupt, dtmf, info, error
Outbound: text (token, last, lang), language (switch), end
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from typing import Any, Awaitable, Callable

from .llm import Conversation, TextDelta, ToolCall
from .tools import CONTROL_TOOLS, FILLERS, SefariaTools

log = logging.getLogger("berel.session")

Send = Callable[[dict], Awaitable[None]]

EN, HE = "en-US", "he-IL"
GOODBYE = {EN: "Okay, if that's all, I'm going to end the call now. Kol tuv!",
           HE: "טוב, אם זה הכל, אני מסיים את השיחה עכשיו. כל טוב!"}
SWITCHED = {EN: "Okay, we'll continue in English.", HE: "בסדר, נמשיך בעברית."}

_HEB_RE = re.compile(r"[\u0590-\u05FF\uFB1D-\uFB4F]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_MD_RE = re.compile(r"(\*\*|\*|__|`+|^#+\s*|^\s*[-•]\s+|\[|\]\([^)]*\))", re.MULTILINE)
_SENTENCE_END = re.compile(r"[.!?;:\n]")


def sanitize(text: str, keep_hebrew: bool) -> str:
    """Make model output safe for TTS: no markdown symbols; no Hebrew letters in English replies."""
    text = _MD_RE.sub("", text)
    if not keep_hebrew:
        text = _HEB_RE.sub("", text)
        text = re.sub(r"[\u0591-\u05C7]", "", text)
    return text


class ReplyStreamer:
    """Streams one talk cycle of text tokens; decides the reply language from its first sentence."""

    def __init__(self, send: Send, session_lang: str, hebrew_enabled: bool):
        self.send = send
        self.session_lang = session_lang
        self.hebrew_enabled = hebrew_enabled
        self.buffer = ""
        self.reply_lang: str | None = None
        self.cycle_open = False
        self.spoken = ""          # text sent in the current talk cycle
        self.spoken_turn = ""     # all text sent during this turn

    def _decide_lang(self, sample: str) -> str:
        if not self.hebrew_enabled:
            return EN
        heb, lat = len(_HEB_RE.findall(sample)), len(_LATIN_RE.findall(sample))
        if heb > lat:
            return HE
        if lat > heb:
            return EN
        return self.session_lang

    async def push(self, text: str) -> None:
        if self.reply_lang is None:
            self.buffer += text
            # Hold back only until we can tell the language (first sentence or ~40 chars).
            if len(self.buffer) < 40 and not _SENTENCE_END.search(self.buffer):
                return
            self.reply_lang = self._decide_lang(self.buffer)
            text, self.buffer = self.buffer, ""
        await self._emit(text, last=False)

    async def _emit(self, text: str, last: bool) -> None:
        clean = sanitize(text, keep_hebrew=(self.reply_lang == HE))
        if not clean and not last:
            return
        msg: dict[str, Any] = {"type": "text", "token": clean, "last": last}
        if not self.cycle_open and self.hebrew_enabled and self.reply_lang:
            msg["lang"] = self.reply_lang  # lang on the first token sets the reply's language
        self.cycle_open = not last
        self.spoken += clean
        self.spoken_turn += clean
        await self.send(msg)
        if last:
            self.spoken = ""

    async def close_cycle(self) -> None:
        """Flush anything buffered and mark the talk cycle finished (last=true)."""
        if self.buffer:
            if self.reply_lang is None:
                self.reply_lang = self._decide_lang(self.buffer)
            text, self.buffer = self.buffer, ""
            await self._emit(text, last=True)
        elif self.cycle_open:
            await self._emit("", last=True)
        self.reply_lang = None

    @property
    def has_spoken_this_cycle(self) -> bool:
        return bool(self.spoken.strip()) or bool(self.buffer.strip())


class CallSession:
    def __init__(self, send: Send, conversation: Conversation, tools: SefariaTools,
                 hebrew_enabled: bool = True, end_call_delay_s: float = 6.0):
        self.send_raw = send
        self.conv = conversation
        self.tools = tools
        self.hebrew_enabled = hebrew_enabled
        self.end_call_delay_s = end_call_delay_s
        self.lang = EN
        self.call_sid = ""
        self.task: asyncio.Task | None = None
        self.current: ReplyStreamer | None = None
        self.ended = False
        self._end_task: asyncio.Task | None = None
        self._send_lock = asyncio.Lock()

    async def send(self, msg: dict) -> None:
        async with self._send_lock:
            await self.send_raw(msg)

    # ---- inbound -------------------------------------------------------------------------
    async def handle(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            log.warning("non-JSON message ignored")
            return
        kind = msg.get("type")
        if kind == "setup":
            self.call_sid = msg.get("callSid", "")
            log.info("setup call=%s session=%s", self.call_sid, msg.get("sessionId"))
        elif kind == "prompt":
            if not msg.get("last", True):
                return  # partial prompt (only sent when partialPrompts=true)
            text = (msg.get("voicePrompt") or "").strip()
            if text and not self.ended:
                await self._start_reply(text)
        elif kind == "interrupt":
            await self._interrupt(msg.get("utteranceUntilInterrupt", ""))
        elif kind == "dtmf":
            await self._dtmf(str(msg.get("digit", "")))
        elif kind == "error":
            log.error("conversation relay error: %s", msg.get("description"))
        elif kind == "info":
            log.debug("info: %s", msg)
        else:
            log.info("unhandled message type %r", kind)

    async def _start_reply(self, text: str) -> None:
        await self._cancel_task()
        self.task = asyncio.create_task(self._respond(text))

    async def _cancel_task(self) -> None:
        task, self.task = self.task, None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _interrupt(self, utterance: str) -> None:
        await self._cancel_task()
        # Keep only what the caller actually heard in the conversation history. An interrupt
        # during the welcome greeting (no reply of ours yet) changes nothing.
        if self.current is not None and self.current.spoken_turn:
            self.conv.mark_interrupted(utterance)
        self.current = None

    async def _dtmf(self, digit: str) -> None:
        target = {"1": EN, "2": HE}.get(digit)
        if not target or (target == HE and not self.hebrew_enabled):
            return
        await self._cancel_task()
        await self._switch_language(target)
        self.conv.add_note(f"The caller pressed {digit}: continue the conversation in "
                           f"{'Hebrew' if target == HE else 'English'}.")
        await self.send({"type": "text", "token": SWITCHED[target], "last": True, "lang": target})

    async def _switch_language(self, target: str) -> None:
        if target == self.lang:
            return
        self.lang = target
        await self.send({"type": "language", "ttsLanguage": target, "transcriptionLanguage": target})

    # ---- outbound reply --------------------------------------------------------------------
    async def _execute_tool(self, name: str, args: dict) -> dict:
        if name == "switch_language":
            target = args.get("language")
            if target not in (EN, HE) or (target == HE and not self.hebrew_enabled):
                return {"ok": False, "error": "unsupported language"}
            await self._switch_language(target)
            return {"ok": True, "language": target}
        return await self.tools.execute(name, args)

    async def _respond(self, text: str) -> None:
        reply = ReplyStreamer(self.send, self.lang, self.hebrew_enabled)
        self.current = reply
        end_requested = False
        stream = self.conv.stream_reply(text, self._execute_tool)
        try:
            async for ev in stream:
                if isinstance(ev, TextDelta):
                    await reply.push(ev.text)
                elif isinstance(ev, ToolCall):
                    if ev.name == "end_call":
                        end_requested = True
                        break
                    if ev.name in CONTROL_TOOLS:
                        continue
                    if reply.has_spoken_this_cycle:
                        await reply.close_cycle()
                    else:
                        # Voice-first: never leave the caller in silence during a lookup.
                        key = "he" if self.lang == HE else "en"
                        await self.send({"type": "text", "token": random.choice(FILLERS[key]),
                                         "last": True, **({"lang": self.lang} if self.hebrew_enabled else {})})
            await reply.close_cycle()
        finally:
            await stream.aclose()
        if end_requested:
            # Run in its own task so a late interrupt can't cancel the goodbye + end message.
            self._end_task = asyncio.create_task(self.end_call())

    async def end_call(self) -> None:
        if self.ended:
            return
        self.ended = True
        await self.send({"type": "text", "token": GOODBYE[self.lang], "last": True,
                         **({"lang": self.lang} if self.hebrew_enabled else {})})
        # Give TTS time to play the goodbye before ending the session.
        await asyncio.sleep(self.end_call_delay_s)
        await self.send({"type": "end", "handoffData": json.dumps({"reason": "caller said goodbye"})})

    async def close(self) -> None:
        await self._cancel_task()
        if self._end_task and not self._end_task.done():
            self._end_task.cancel()
