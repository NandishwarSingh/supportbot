"""Asks a language model through OpenRouter. If one is down or slow, the next one is asked too and the first reply counts."""
import asyncio
import os
import time

import httpx

ADDRESS = "https://openrouter.ai/api/v1/chat/completions"
MODELS = {
    "deepseek/deepseek-v4.1-flash-1214": ["coreweave/fp8", "deepinfra/fp8"],
    "qwen/qwen4-35b-a3b": ["coreweave/bf16", "featherless/bf16"],
    "openai/gpt-6-luna": [],
}
HEAD_START = 6  # seconds a model gets before the next one is asked as well


class NoReply(Exception):
    pass


class Models:
    def __init__(self, key, order=None):
        self.order = order or list(MODELS)
        self.http = httpx.AsyncClient(headers={"Authorization": f"Bearer {key}"}, limits=httpx.Limits(max_connections=60))

    async def close(self):
        await self.http.aclose()

    def body(self, model, messages, think):
        body = {"model": model, "messages": messages, "temperature": 0, "max_tokens": 4000,
                "reasoning": {"effort": "low"} if think else {"enabled": False},
                # Only providers that don't keep what they are sent.
                "provider": {"data_collection": "deny"}}
        if MODELS.get(model):
            body["provider"]["order"] = MODELS[model]
        return body

    async def post(self, body, seconds):
        got = await self.http.post(ADDRESS, json=body, timeout=seconds)
        got.raise_for_status()
        return got.json()

    async def ask(self, messages, until, think=True):
        """The reply as text. `until` is the moment, by time.monotonic(), when it's too late to be of use."""
        order, waiting = list(self.order), set()
        try:
            while (left := until - time.monotonic()) > 0.5 and (order or waiting):
                if order:
                    waiting.add(asyncio.create_task(self.one(order.pop(0), messages, think, left)))
                done, waiting = await asyncio.wait(waiting, timeout=min(left, HEAD_START) if order else left, return_when=asyncio.FIRST_COMPLETED)
                for reply in done:
                    if reply.result():
                        return reply.result()
        finally:
            for late in waiting:
                late.cancel()
        raise NoReply

    async def one(self, model, messages, think, seconds):
        """One model's reply, or None if it failed."""
        try:
            got = await self.post(self.body(model, messages, think), seconds)
            return (got["choices"][0]["message"]["content"] or "").strip()
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
            return None


def from_settings():
    order = [m for m in os.environ.get("MODELS", "").split(",") if m]
    return Models(os.environ["OPENROUTER_API_KEY"], order)
