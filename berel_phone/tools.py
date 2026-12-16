"""Tool declarations (provider-neutral JSON schema) and the executor for Sefaria tools.

end_call and switch_language are "control" tools handled by the call session itself.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from .sefaria import SefariaClient

log = logging.getLogger("berel.tools")

MAX_RESULT_CHARS = 4000

CONTROL_TOOLS = {"end_call", "switch_language"}

TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "get_text",
        "description": "Fetch a passage from Sefaria (Hebrew/Aramaic and English). Use before discussing or quoting any text. Examples: 'Berakhot 2a', 'Genesis 1:1', 'Rashi on Genesis 1:1', 'Mishnah Berurah 1:1'.",
        "parameters": {
            "type": "object",
            "properties": {"ref": {"type": "string", "description": "Sefaria-style reference"}},
            "required": ["ref"],
        },
    },
    {
        "name": "search_texts",
        "description": "Full-text search of Sefaria's library to locate a passage. Hebrew or Aramaic words work best. Optionally restrict to one book by title.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "book": {"type": "string", "description": "Optional book title, e.g. 'Ketubot' or 'Sefat Emet'. Do not put the book name in the query."},
                "size": {"type": "integer", "description": "Max results, 1-10"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_links",
        "description": "List commentaries and other texts linked to a specific segment (e.g. 'Genesis 1:1', 'Berakhot 2a:1'). Then call get_text on the one you will cite.",
        "parameters": {
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "category": {"type": "string", "description": "Link category filter, default 'Commentary'. Others: 'Talmud', 'Halakhah', 'Midrash', 'Quoting Commentary'. Empty string for all."},
            },
            "required": ["ref"],
        },
    },
    {
        "name": "get_calendar",
        "description": "Today's learning calendar from Sefaria: parsha of the week, haftarah, daf yomi, daily Mishnah, daily Rambam, etc.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "resolve_name",
        "description": "Resolve an uncertain book title or reference to Sefaria's canonical name (autocomplete).",
        "parameters": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "switch_language",
        "description": "Switch the call's speech language (both what the caller hears and what is recognized). Use 'he-IL' when the caller speaks or asks for Hebrew, 'yiddish' when they speak or ask for Yiddish, 'en-US' for English.",
        "parameters": {
            "type": "object",
            "properties": {"language": {"type": "string", "enum": ["en-US", "he-IL", "yiddish"]}},
            "required": ["language"],
        },
    },
    {
        "name": "end_call",
        "description": "End the phone call politely when the caller says goodbye or that they are done. The system speaks the goodbye line.",
        "parameters": {
            "type": "object",
            "properties": {"reason": {"type": "string"}},
        },
    },
]

FILLERS = {
    "en": ["Let me open that up.", "One moment, I'm opening it.", "Let me look inside.", "Okay, pulling it up."],
    "he": ["רגע, אני פותח את זה.", "שנייה, אני מסתכל בפנים."],
    # Yiddish in YIVO-style Latin letters, read by the English voice (default Yiddish mode)
    "yi": ["A rege, ikh efn es.", "Vart a minut, ikh kuk arayn.", "Lomir zen vos es shteyt."],
    # Yiddish in unpointed heimish Hebrew-letter spelling, read by the Hebrew voice (YI_TTS_LANGUAGE=he-IL)
    "yi-hebrew": ["א רגע, איך עפן עס.", "ווארט א מינוט, איך קוק אריין."],
}


def trim_result(result: dict) -> dict:
    raw = json.dumps(result, ensure_ascii=False)
    if len(raw) <= MAX_RESULT_CHARS:
        return result
    return {"ok": result.get("ok", True), "truncated": True, "data": raw[:MAX_RESULT_CHARS]}


class SefariaTools:
    def __init__(self, client: SefariaClient):
        self.client = client

    async def execute(self, name: str, args: dict[str, Any]) -> dict:
        args = dict(args or {})
        try:
            if name == "get_text":
                res = await self.client.get_text(str(args.get("ref", "")))
            elif name == "search_texts":
                res = await self.client.search_texts(
                    str(args.get("query", "")), str(args.get("book", "") or ""), int(args.get("size") or 5)
                )
            elif name == "get_links":
                cat = args.get("category")
                res = await self.client.get_links(str(args.get("ref", "")), "Commentary" if cat is None else str(cat))
            elif name == "get_calendar":
                res = await self.client.get_calendar()
            elif name == "resolve_name":
                res = await self.client.resolve_name(str(args.get("name", "")))
            else:
                res = {"ok": False, "error": f"Unknown tool {name}"}
        except Exception as exc:  # network errors, bad refs, etc.
            log.warning("tool %s failed: %s", name, exc)
            res = {"ok": False, "error": "The lookup failed. Tell the caller you can't pull it up right now."}
        return trim_result(res)
