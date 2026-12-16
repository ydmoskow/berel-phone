import pytest

from berel_phone.sefaria import normalize_ref
from berel_phone.tools import SefariaTools


def test_normalize_ref():
    assert normalize_ref("Kesubos 2a") == "Ketubot 2a"
    assert normalize_ref("Rashi on Bereishis 1:1") == "Rashi on Genesis 1:1"
    assert normalize_ref("Tosfos on Bava Basra 21a") == "Tosafot on Bava Batra 21a"
    assert normalize_ref("Genesis 1:1") == "Genesis 1:1"


@pytest.mark.asyncio
async def test_tools_against_fake_sefaria(fake_sefaria):
    t = SefariaTools(fake_sefaria)
    text = await t.execute("get_text", {"ref": "Brachos 2a:1"})
    assert text["ok"] and "<b>" not in text["english"] and len(text["english"]) <= 1510
    assert text["hebrew"].startswith("מאימתי")
    missing = await t.execute("get_text", {"ref": "Nonexistent 1:1"})
    assert missing["ok"] is False
    s = await t.execute("search_texts", {"query": "בראשית ברא"})
    assert s["results"][0]["ref"] == "Genesis 1:1" and "<b>" not in s["results"][0]["snippet"]
    links = await t.execute("get_links", {"ref": "Genesis 1:1"})
    assert [l["commentator"] for l in links["links"]] == ["Rashi"]   # deduped, commentary only
    cal = await t.execute("get_calendar", {})
    assert cal["location"] == "Israel" and cal["items"][0]["value"] == "Vayigash"
    name = await t.execute("resolve_name", {"name": "Kesubos"})
    assert name["completions"][0]["key"] == "Ketubot"
    unknown = await t.execute("nope", {})
    assert unknown["ok"] is False
