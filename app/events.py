import asyncio
import json
from collections import defaultdict
from typing import Any

class EventHub:
    def __init__(self):
        self.subscribers: dict[str, set[asyncio.Queue]] = defaultdict(set)

    async def publish(self, topic: str, event: str, data: dict[str, Any]):
        message = {"event": event, "data": data}
        for queue in list(self.subscribers[topic]):
            await queue.put(message)

    async def subscribe(self, topic: str):
        queue: asyncio.Queue = asyncio.Queue()
        self.subscribers[topic].add(queue)
        try:
            while True:
                message = await queue.get()
                yield f"event: {message['event']}\ndata: {json.dumps(message['data'], ensure_ascii=False)}\n\n"
        finally:
            self.subscribers[topic].discard(queue)

hub = EventHub()
