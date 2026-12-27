"""Small async client for the public Sefaria REST API (https://developers.sefaria.org/).

Endpoints used:
  GET  /api/v3/texts/{ref}?version=source&version=english&return_format=text_only
  POST /api/search-wrapper           (Elasticsearch-backed full text search)
  GET  /api/links/{ref}?with_text=0  (commentaries and other connections)
  GET  /api/calendars?diaspora=0|1   (parsha, daf yomi, ...)
  GET  /api/name/{name}?limit=N      (title / ref autocomplete)

Results are trimmed hard: this is a phone call, the model only needs a little text.
"""
from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import quote

import httpx

MAX_TEXT_CHARS = 1500
_TAG_RE = re.compile(r"<[^>]+>")

# Ashkenazi / yeshivish spellings a caller (or the model) may use -> Sefaria titles.
ASHKENAZI_TITLES = {
    "Bereishis": "Genesis", "Bereishit": "Genesis", "Shemos": "Exodus", "Shemot": "Exodus",
    "Vayikra": "Leviticus", "Bamidbar": "Numbers", "Devarim": "Deuteronomy",
    "Brachos": "Berakhot", "Berachos": "Berakhot", "Berachot": "Berakhot", "Shabbos": "Shabbat",
    "Kesubos": "Ketubot", "Kesuvos": "Ketubot", "Yevamos": "Yevamot", "Makkos": "Makkot",
    "Bava Basra": "Bava Batra", "Bava Kama": "Bava Kamma", "Sukkos": "Sukkah",
    "Taanis": "Taanit", "Megilla": "Megillah", "Shevuos": "Shevuot", "Menachos": "Menachot",
    "Bechoros": "Bekhorot", "Kerisos": "Keritot", "Horayos": "Horayot", "Avos": "Pirkei Avot",
    "Pirkei Avos": "Pirkei Avot", "Eruvin": "Eruvin", "Nedarim": "Nedarim", "Nazir": "Nazir",
    "Tosfos": "Tosafot", "Mishna Brura": "Mishnah Berurah", "Mishnah Brurah": "Mishnah Berurah",
    "Koheles": "Ecclesiastes", "Shir Hashirim": "Song of Songs", "Mishlei": "Proverbs",
    "Tehillim": "Psalms", "Iyov": "Job", "Rus": "Ruth", "Esther": "Esther", "Eicha": "Lamentations",
    # Yiddish (YIVO-style) forms Berel uses in Yiddish mode
    "Bereyshis": "Genesis", "Shmos": "Exodus", "Bamidber": "Numbers", "Brokhes": "Berakhot",
    "Shabes": "Shabbat", "Kesubes": "Ketubot", "Yevomes": "Yevamot", "Bava Basre": "Bava Batra",
    "Toysfes": "Tosafot", "Mishne Brure": "Mishnah Berurah", "Shulkhn Orekh": "Shulchan Arukh",
    "Pirkey Oves": "Pirkei Avot", "Tilim": "Psalms",
}
_TITLE_RE = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in sorted(ASHKENAZI_TITLES, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)
_LOWER_MAP = {k.lower(): v for k, v in ASHKENAZI_TITLES.items()}


def normalize_ref(ref: str) -> str:
    ref = (ref or "").strip()
    return _TITLE_RE.sub(lambda m: _LOWER_MAP[m.group(1).lower()], ref)


def clean_text(value: Any, limit: int = MAX_TEXT_CHARS) -> str:
    """Flatten Sefaria's (possibly nested) text arrays, strip HTML, trim."""
    if isinstance(value, list):
        value = " ".join(clean_text(v, limit) for v in value)
    text = html.unescape(_TAG_RE.sub("", str(value or "")))
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[: limit].rsplit(" ", 1)[0] + " ..."
    return text


class SefariaClient:
    def __init__(
        self,
        base_url: str = "https://www.sefaria.org",
        api_key: str = "",
        diaspora: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 8.0,
    ):
        headers = {"User-Agent": "berel-phone/0.1 (+open source voice chavrusa)"}
        if api_key:
            headers["x-api-key"] = api_key
        self.diaspora = diaspora
        self._client = httpx.AsyncClient(
            base_url=base_url, headers=headers, timeout=timeout, transport=transport
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get_text(self, ref: str) -> dict:
        ref = normalize_ref(ref)
        r = await self._client.get(
            f"/api/v3/texts/{quote(ref, safe='')}",
            params=[("version", "source"), ("version", "english"), ("return_format", "text_only")],
        )
        if r.status_code == 404:
            return {"ok": False, "error": f"Sefaria has no text at '{ref}'."}
        r.raise_for_status()
        data = r.json()
        out: dict[str, Any] = {"ok": True, "ref": data.get("ref", ref), "heRef": data.get("heRef", "")}
        for v in data.get("versions") or []:
            lang = v.get("language")
            key = "hebrew" if lang == "he" else "english" if lang == "en" else None
            if key and key not in out:
                out[key] = clean_text(v.get("text"))
                out[key + "_version"] = v.get("versionTitle", "")
                if v.get("license"):
                    out[key + "_license"] = str(v.get("license"))
        if data.get("warnings") and not (out.get("hebrew") or out.get("english")):
            out["ok"] = False
            out["error"] = clean_text(data.get("warnings"), 300)
        return out

    async def search_texts(self, query: str, book: str = "", size: int = 5) -> dict:
        size = max(1, min(int(size or 5), 10))
        body = {"query": query, "type": "text", "size": 50 if book else size}
        r = await self._client.post("/api/search-wrapper", json=body)
        r.raise_for_status()
        hits = (r.json().get("hits") or {}).get("hits") or []
        book_norm = normalize_ref(book).lower() if book else ""
        results = []
        seen = set()
        for h in hits:
            hid = h.get("_id", "")
            ref = hid.split(" (")[0]
            if book_norm and book_norm not in ref.lower():
                continue
            if ref in seen:
                continue
            seen.add(ref)
            hl = h.get("highlight") or {}
            snippet = next(iter(hl.values()), [""])
            results.append({"ref": ref, "snippet": clean_text(snippet[:1], 200)})
            if len(results) >= size:
                break
        return {"ok": True, "query": query, "results": results}

    async def get_links(self, ref: str, category: str = "Commentary") -> dict:
        ref = normalize_ref(ref)
        r = await self._client.get(f"/api/links/{quote(ref, safe='')}", params={"with_text": 0})
        r.raise_for_status()
        data = r.json()
        if isinstance(data, dict) and data.get("error"):
            return {"ok": False, "error": clean_text(data["error"], 300)}
        out, seen = [], set()
        for link in data or []:
            if category and link.get("category") != category:
                continue
            title = (link.get("collectiveTitle") or {}).get("en") or link.get("index_title", "")
            if title in seen:
                continue
            seen.add(title)
            out.append({"commentator": title, "ref": link.get("ref"), "category": link.get("category")})
            if len(out) >= 15:
                break
        return {"ok": True, "ref": ref, "links": out}

    async def get_calendar(self) -> dict:
        r = await self._client.get("/api/calendars", params={"diaspora": 1 if self.diaspora else 0})
        r.raise_for_status()
        items = []
        for it in (r.json().get("calendar_items") or [])[:10]:
            items.append({
                "title": (it.get("title") or {}).get("en"),
                "value": (it.get("displayValue") or {}).get("en"),
                "ref": it.get("ref"),
            })
        return {"ok": True, "location": "diaspora" if self.diaspora else "Israel", "items": items}

    async def resolve_name(self, name: str) -> dict:
        name = normalize_ref(name)
        r = await self._client.get(f"/api/name/{quote(name, safe='')}", params={"limit": 5})
        r.raise_for_status()
        d = r.json()
        return {
            "ok": True,
            "is_ref": d.get("is_ref"),
            "ref": d.get("ref"),
            "book": d.get("book"),
            "completions": [
                {"title": c.get("title"), "key": c.get("key"), "type": c.get("type")}
                for c in (d.get("completion_objects") or [])[:5]
            ],
        }
