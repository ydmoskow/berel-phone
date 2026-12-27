"""Meeting mode: Berel sits in a Zoom / Google Meet and answers only when someone says his name.

The meeting audio reaches Twilio through the Voice SDK call placed by the bot's camera webpage
(see meeting.py), so this WebSocket is an ordinary Conversation Relay session. The difference is what
we do with each `prompt`: everything the room says arrives here, and we

  * keep it as a running meeting transcript (context for the next question),
  * answer only when the utterance addresses Berel by name ("Berel, what does Rashi say?"), or right
    after he spoke (his own question back, "Berel?" ... "what's this week's parsha"),
  * let people cut him off: Twilio stops his audio on speech (barge-in) and sends `interrupt`;
    "Berel, stop" or "wait" also ends his turn,
  * leave the meeting when asked ("Berel, please leave the meeting").

Sources he fetches with get_text are pushed to the webpage as Voice SDK user-defined messages, so the
room sees the passage on his video tile. The page also gets small state messages (thinking/listening).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Awaitable, Callable

from .session import CallSession

log = logging.getLogger("berel.meet")

Notify = Callable[[dict], Awaitable[None]]

_LAT = r"(?<![A-Za-z\u00C0-\u017F])"
_LAT_END = r"(?![A-Za-z\u00C0-\u017F])"
_HEB = r"(?<![\u05D0-\u05EA])"
_HEB_END = r"(?![\u05D0-\u05EA])"
# Berel as speech recognizers tend to write it (English and Hebrew letters).
NAME_RX = re.compile(
    _LAT + r"(?:reb\s+)?(?:berel|berl|beryl|berrel|berrell|burrel|burrell|burel|bearl|beral|berele|barrel|"
    r"bérel|berrill|baryl|bérl)" + _LAT_END
    + "|" + _HEB + r"(?:בערל|בעריל|בערעל|בארל|ברל|בערלע)" + _HEB_END,
    re.IGNORECASE,
)
STOP_RX = re.compile(
    r"^(?:please\s+)?(?:stop|enough|quiet|be quiet|that's enough|ok(?:ay)? thanks?|thank you|thanks|wait|"
    r"hold on|never ?mind|די|מספיק|תפסיק|שקט|רגע|תודה|גענוג|שטיל)[\s.!,]*$", re.IGNORECASE)
STOP_START_RX = re.compile(
    r"^(?:(?:ok|okay|no|please)[\s,]+)?(?:stop|wait|hold on|hang on|enough|quiet|shh+|one (?:sec|second|moment)|"
    r"די|מספיק|תפסיק|שקט|רגע|חכה|שטיל|גענוג)\b", re.IGNORECASE)
TO_HIM_RX = re.compile(
    r"\b(?:you|your|can you|could you|would you|what about|how about|and what|show (?:me|us)|bring (?:up|it)|"
    r"tell (?:me|us)|explain|read (?:it|that|us)|go on|continue|repeat|say (?:that|it) again)\b|"
    r"(?:אתה|תביא|תראה|תסביר|תקרא|ומה עם|מה לגבי|תמשיך|תחזור)", re.IGNORECASE)
LEAVE_RX = re.compile(
    r"\b(?:leave|exit|get out of|drop off|hang up)\b.*\b(?:meeting|call|zoom|room)\b|^(?:please\s+)?(?:leave(?: us| now)?|go away|go home)[\s.!,]*$"
    r"|צא מה|תעזוב את|תצא מה", re.IGNORECASE)

MEETING_GOODBYE = {"en": "Okay, I'll leave the meeting now. Kol tuv!",
                   "he": "בסדר, אני יוצא מהפגישה עכשיו. כל טוב!",
                   "yi": "Gut, ikh gey shoyn aroys fun der zitsung. Kol tuv!",
                   "yi-hebrew": "גוט, איך גיי שוין ארויס. כל טוב!"}
YES = {"en": "Yes?", "he": "כן?", "yi": "Yo?", "yi-hebrew": "יא?"}

NAME_ONLY_S = 10.0   # "Berel?" ... the next words are the question
FOLLOW_S = 12.0      # he asked something back: the next words answer him
CONVO_S = 30.0       # right after he spoke, "what about Tosfos?" goes to him too
CTX_CHARS = 3000     # room talk passed with a question
CARD_HE, CARD_EN = 230, 260   # one compact card: a few lines of each


def strip_name(text: str) -> str:
    out = NAME_RX.sub(" ", text)
    return re.sub(r"^[\s,.!?;:\-\"'״׳]+|[\s,;:\-]+$", "", re.sub(r"\s{2,}", " ", out)).strip()


def is_restricted(lic: str | None) -> bool:
    lic = (lic or "").strip().lower()
    return lic.startswith("copyright") or "all rights reserved" in lic or lic.startswith("©")


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + " …"


def source_card(result: dict) -> dict | None:
    """The card shown on Berel's tile for a get_text result (copyrighted translations are not shown)."""
    if not result.get("ok") or not (result.get("hebrew") or result.get("english")):
        return None
    he, en = result.get("hebrew", ""), result.get("english", "")
    card = {"t": "card", "ref": result.get("ref", ""), "heRef": result.get("heRef", "")}
    locks = []
    if he:
        if is_restricted(result.get("hebrew_license")):
            locks.append("Hebrew edition")
        else:
            card["he"] = _clip(he, CARD_HE)
    if en:
        if is_restricted(result.get("english_license")):
            locks.append("translation")
        else:
            card["en"] = _clip(en, CARD_EN)
            card["env"] = result.get("english_version", "")[:80]
    if locks:
        card["lock"] = " and ".join(locks).capitalize() + " under copyright: read it on Sefaria"
    return card


class MeetingSession(CallSession):
    def __init__(self, *args, notify: Notify | None = None,
                 on_leave: Callable[[str], Awaitable[None]] | None = None,
                 clock: Callable[[], float] = time.monotonic, **kwargs):
        super().__init__(*args, **kwargs)
        self.notify_cb = notify
        self.on_leave = on_leave
        self.clock = clock
        self.mid = ""
        self.room: list[str] = []          # what the room said since Berel last answered
        self.await_until = 0.0
        self.follow_until = 0.0
        self.convo_until = 0.0
        self.questions = 0
        self._notes: asyncio.Queue = asyncio.Queue()
        self._note_task: asyncio.Task | None = None

    # ---- page notifications (ordered, fire-and-forget) ----
    def notify(self, msg: dict) -> None:
        if not self.notify_cb:
            return
        self._notes.put_nowait(msg)
        if self._note_task is None or self._note_task.done():
            self._note_task = asyncio.create_task(self._drain_notes())

    async def _drain_notes(self) -> None:
        while not self._notes.empty():
            msg = self._notes.get_nowait()
            try:
                await self.notify_cb(msg)
            except Exception as exc:  # noqa: BLE001
                log.info("notify failed: %s", type(exc).__name__)

    # ---- inbound ----
    async def handle(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            return
        kind = msg.get("type")
        if kind == "setup":
            self.call_sid = msg.get("callSid", "")
            self.mid = str((msg.get("customParameters") or {}).get("mid", ""))
            log.info("meeting setup call=%s mid=%s", self.call_sid, self.mid)
            self.notify({"t": "state", "s": "listening"})
        elif kind == "prompt":
            if not msg.get("last", True):
                return
            text = (msg.get("voicePrompt") or "").strip()
            if text and not self.ended:
                await self.heard(text)
        elif kind == "interrupt":
            await self._interrupt(msg.get("utteranceUntilInterrupt", ""))
            self.notify({"t": "state", "s": "listening"})
        elif kind == "dtmf":
            return
        else:
            await super().handle(raw)

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    async def heard(self, text: str) -> None:
        now = self.clock()
        named = bool(NAME_RX.search(text))
        rest = strip_name(text) if named else text
        if named and LEAVE_RX.search(rest):
            await self.leave("asked to leave")
            return
        if self.busy and not named:
            if STOP_START_RX.match(text):
                await self.stop_talking()
            else:
                self._log_room(text)
            return
        if named and rest and STOP_RX.match(rest):   # "Berel, stop" / "thanks, Berel"
            await self.stop_talking()
            return
        if named and not rest:                          # just "Berel?": he answers "Yes?" and waits
            await self._cancel_task()
            self.await_until = now + NAME_ONLY_S
            await self.send({"type": "text", "token": YES[self.mode.short], "last": True, **self._lang_tag()})
            self.notify({"t": "state", "s": "listening", "asked": text})
            return
        to_him = named or now < self.await_until or now < self.follow_until or \
            (now < self.convo_until and bool(TO_HIM_RX.search(text)))
        if not to_him:
            self._log_room(text)
            return
        self.await_until = self.follow_until = 0.0
        self.questions += 1
        context = self._room_context()
        turn = (f"[What the room said since you last spoke]\n{context}\n\n" if context else "") + \
            f"[Said to you now] {text}"
        self.room.clear()
        self.notify({"t": "state", "s": "thinking", "asked": text})
        await self._start_reply(turn)

    def _log_room(self, text: str) -> None:
        self.room.append(text)
        total = 0
        for i in range(len(self.room) - 1, -1, -1):
            total += len(self.room[i]) + 3
            if total > CTX_CHARS:
                del self.room[: i + 1]
                break

    def _room_context(self) -> str:
        return "\n".join(f"- {t}" for t in self.room)

    async def stop_talking(self) -> None:
        await self._cancel_task()
        if self.current is not None and self.current.spoken_turn:
            self.conv.mark_interrupted(self.current.spoken_turn)
        self.current = None
        self.convo_until = self.clock() + CONVO_S
        self.notify({"t": "state", "s": "listening"})

    # ---- outbound ----
    async def _execute_tool(self, name: str, args: dict) -> dict:
        result = await super()._execute_tool(name, args)
        if name == "get_text":
            card = source_card(result)
            if card:
                self.notify(card)
        elif name in ("search_texts", "get_links", "get_calendar", "resolve_name"):
            self.notify({"t": "state", "s": "thinking", "look": name})
        return result

    async def _respond(self, text: str) -> None:
        await super()._respond(text)
        said = (self.current.spoken_turn if self.current else "").strip()
        now = self.clock()
        self.convo_until = now + CONVO_S
        if said.endswith("?"):
            self.follow_until = now + FOLLOW_S
        if said:
            self.notify({"t": "said", "text": said[-400:]})

    async def end_call(self) -> None:  # the model's end_call = leave the meeting
        await self.leave("model end_call")

    async def leave(self, reason: str) -> None:
        if self.ended:
            return
        self.ended = True
        await self._cancel_task()
        self.notify({"t": "state", "s": "leaving"})
        await self.send({"type": "text", "token": MEETING_GOODBYE[self.mode.short], "last": True,
                         **self._lang_tag()})
        await asyncio.sleep(self.end_call_delay_s)
        await self.send({"type": "end", "handoffData": json.dumps({"reason": reason})})
        if self.on_leave and self.mid:
            try:
                await self.on_leave(self.mid)
            except Exception as exc:  # noqa: BLE001
                log.warning("on_leave failed: %s", exc)

    async def close(self) -> None:
        await super().close()
        if self._note_task and not self._note_task.done():
            try:
                await asyncio.wait_for(self._note_task, 3)
            except Exception:  # noqa: BLE001
                self._note_task.cancel()
