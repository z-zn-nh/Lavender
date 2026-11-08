"""Live check of the configured model (LAVENDER_MODEL_*). Not part of pytest."""

import asyncio
import time

from lavender.model import ChatRequest, ToolDescription
from lavender.model.openai_compat import OpenAICompatClient
from lavender.models import Message


async def main() -> None:
    client = OpenAICompatClient.from_env()
    if client is None:
        raise SystemExit("LAVENDER_MODEL_API_KEY is not set")
    msg = Message(id="m1", conversation_id="smoke", content="帮我查一下上次聊的图书馆是哪天")
    for phase in ("classify", "act"):
        request = ChatRequest(phase=phase, conversation_id="smoke", messages=[msg],
                              tools=[ToolDescription(name="search_archive", description="Search earlier chat.",
                                                     parameters={"type": "object", "properties": {"query": {"type": "string"}},
                                                                 "required": ["query"]})])
        start = time.monotonic()
        response = await client.chat(request)
        print(phase, f"{time.monotonic() - start:.1f}s", response.model_dump(exclude_defaults=True))


asyncio.run(main())
