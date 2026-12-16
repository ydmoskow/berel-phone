"""Live smoke test of the Sefaria tools (network, no keys needed). python scripts/smoke_sefaria.py"""
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from berel_phone.sefaria import SefariaClient  # noqa: E402
from berel_phone.tools import SefariaTools  # noqa: E402


async def main():
    client = SefariaClient(api_key=os.getenv("SEFARIA_API_KEY", ""))
    tools = SefariaTools(client)
    for name, args in [("get_text", {"ref": "Kesubos 2a:1"}), ("get_links", {"ref": "Bereishis 1:1"}),
                       ("search_texts", {"query": "מאימתי קורין", "book": "Berakhot", "size": 3}),
                       ("get_calendar", {}), ("resolve_name", {"name": "Brachos"})]:
        res = await tools.execute(name, args)
        print(name, json.dumps(res, ensure_ascii=False)[:300])
    await client.aclose()


asyncio.run(main())
