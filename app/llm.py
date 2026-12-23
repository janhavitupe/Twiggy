"""A small LLM interface: Gemini, any OpenAI-compatible fallback, and a chain that switches over.

Messages are provider-neutral dicts:
  {"role": "user", "text"}, {"role": "assistant", "text", "calls", "raw"}, {"role": "tool", "results"}
"""
import asyncio
import json
import os
import re
import time
from dataclasses import dataclass, field

import httpx2


class LLMUnavailable(Exception):
    pass


class _Retry(Exception):
    """This provider failed. `wait` is seconds to wait, or None if waiting will not help."""

    def __init__(self, reason, wait):
        super().__init__(reason)
        self.wait = wait


@dataclass
class Call:
    id: str
    name: str
    args: dict


@dataclass
class Reply:
    text: str = ""
    calls: list = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0  # includes thinking tokens, which are billed as output
    provider: str = ""
    model: str = ""
    raw: object = None  # sent back unchanged to the same provider (Gemini thought signatures)
    thinking_tokens: int = 0  # the part of output_tokens spent thinking
    waited: float = 0.0  # seconds spent waiting for quota or a retry


async def _events(url, headers, payload):
    """POST and yield each JSON object of a server-sent event stream."""
    try:
        async with httpx2.AsyncClient(timeout=httpx2.Timeout(25, connect=10)) as http:
            async with http.stream("POST", url, headers=headers, json=payload) as response:
                if response.status_code != 200:
                    body = (await response.aread()).decode(errors="replace")
                    quota = re.findall(r'"quota(?:Id|Value)":\s*"([^"]+)"', body)
                    raise _Retry(f"HTTP {response.status_code}: {quota or body[:300]}",
                                 _wait(response.status_code, response.headers, body))
                async for line in response.aiter_lines():
                    if line.startswith("data:") and line[5:].strip() not in ("", "[DONE]"):
                        yield json.loads(line[5:])
    except (httpx2.HTTPError, json.JSONDecodeError) as error:
        raise _Retry(type(error).__name__, 1) from error


def _wait(status, headers, body):
    if status == 429:
        if "PerDay" in body:
            return None  # the daily quota is gone
        delay = re.search(r'"retryDelay":\s*"([\d.]+)s"', body)
        return float(delay.group(1)) if delay else float(headers.get("retry-after") or 5)
    return 2 if status >= 500 else None


class Gemini:
    name = "Google Gemini"

    def __init__(self, key, model):
        self.key, self.model = key, model

    async def stream(self, system, messages, tools):
        contents = [self._content(m) for m in messages]
        payload = {"systemInstruction": {"parts": [{"text": system}]}, "contents": contents}
        if tools:
            payload["tools"] = [{"functionDeclarations": [
                {"name": t["name"], "description": t["description"],
                 "parametersJsonSchema": t["schema"]} for t in tools]}]
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:streamGenerateContent?alt=sse"
        reply, parts = Reply(provider=self.name, model=self.model), []
        async for event in _events(url, {"x-goog-api-key": self.key}, payload):
            usage = event.get("usageMetadata", {})
            reply.input_tokens = usage.get("promptTokenCount", reply.input_tokens)
            if "candidatesTokenCount" in usage or "thoughtsTokenCount" in usage:
                reply.output_tokens = (usage.get("candidatesTokenCount", 0)
                                       + usage.get("thoughtsTokenCount", 0))
                reply.thinking_tokens = usage.get("thoughtsTokenCount", 0)
            for part in (event.get("candidates") or [{}])[0].get("content", {}).get("parts", []):
                parts.append(part)
                if "functionCall" in part:
                    call = part["functionCall"]
                    reply.calls.append(Call(call.get("id") or f"call_{len(reply.calls)}",
                                            call["name"], call.get("args") or {}))
                elif part.get("text") and not part.get("thought"):
                    reply.text += part["text"]
                    yield part["text"]
        reply.raw = parts
        yield reply

    def _content(self, message):
        if message["role"] == "tool":
            return {"role": "user", "parts": [{"functionResponse": {
                "id": r["id"], "name": r["name"], "response": {"result": r["content"]}}}
                for r in message["results"]]}
        if message["role"] == "assistant":
            if message.get("raw") and message.get("provider") == self.name:
                return {"role": "model", "parts": message["raw"]}
            parts = [{"text": message["text"]}] if message["text"] else []
            parts += [{"functionCall": {"id": c.id, "name": c.name, "args": c.args}}
                      for c in message.get("calls", [])]
            return {"role": "model", "parts": parts or [{"text": "..."}]}
        return {"role": "user", "parts": [{"text": message["text"]}]}


class OpenAICompatible:
    """Groq, OpenRouter and others that speak the OpenAI chat completions protocol."""

    def __init__(self, name, base_url, key, model):
        self.name, self.base_url, self.key, self.model = name, base_url.rstrip("/"), key, model

    async def stream(self, system, messages, tools):
        chat = [{"role": "system", "content": system}]
        for m in messages:
            chat.extend(self._messages(m))
        payload = {"model": self.model, "messages": chat, "stream": True,
                   "stream_options": {"include_usage": True}}
        if tools:
            payload["tools"] = [{"type": "function", "function": {
                "name": t["name"], "description": t["description"], "parameters": t["schema"]}}
                for t in tools]
        reply, calls = Reply(provider=self.name, model=self.model), {}
        async for event in _events(f"{self.base_url}/chat/completions",
                                   {"Authorization": f"Bearer {self.key}"}, payload):
            usage = event.get("usage") or {}
            reply.input_tokens = usage.get("prompt_tokens", reply.input_tokens)
            reply.output_tokens = usage.get("completion_tokens", reply.output_tokens)
            for choice in event.get("choices", [])[:1]:
                delta = choice.get("delta", {})
                if delta.get("content"):
                    reply.text += delta["content"]
                    yield delta["content"]
                for c in delta.get("tool_calls") or []:
                    slot = calls.setdefault(c.get("index", 0), {"id": "", "name": "", "args": ""})
                    slot["id"] = c.get("id") or slot["id"]
                    slot["name"] += c.get("function", {}).get("name") or ""
                    slot["args"] += c.get("function", {}).get("arguments") or ""
        for i, c in sorted(calls.items()):
            try:
                args = json.loads(c["args"] or "{}")
            except json.JSONDecodeError:
                args = {}
            reply.calls.append(Call(c["id"] or f"call_{i}", c["name"], args if isinstance(args, dict) else {}))
        yield reply

    @staticmethod
    def _messages(m):
        if m["role"] == "tool":
            return [{"role": "tool", "tool_call_id": r["id"], "content": json.dumps(r["content"])}
                    for r in m["results"]]
        if m["role"] == "assistant":
            out = {"role": "assistant", "content": m["text"] or None}
            if m.get("calls"):
                out["tool_calls"] = [{"id": c.id, "type": "function", "function": {
                    "name": c.name, "arguments": json.dumps(c.args)}} for c in m["calls"]]
            elif not m["text"]:
                out["content"] = "..."
            return [out]
        return [{"role": "user", "content": m["text"]}]


class Chain:
    """Try each provider in order. A provider that fails is skipped for a minute."""

    def __init__(self, providers, max_wait=8.0):
        self.providers, self.max_wait = providers, max_wait
        self.skip_until = {}

    @property
    def names(self):
        return list(dict.fromkeys(p.name for p in self.providers))

    async def stream(self, system, messages, tools):
        reasons = []
        now = time.monotonic()
        ready = [p for p in self.providers if self.skip_until.get(id(p), 0) <= now]
        for provider in ready or self.providers:
            waited, attempts = 0.0, 0
            while True:
                started = False
                try:
                    async for item in provider.stream(system, messages, tools):
                        started = True
                        if isinstance(item, Reply):
                            item.waited = waited
                        yield item
                    return
                except _Retry as error:
                    reasons.append(f"{provider.name}: {error}")
                    if started:  # text already reached the user, so a retry would repeat it
                        raise LLMUnavailable("; ".join(reasons)) from error
                    attempts += 1
                    wait = None if error.wait is None else max(error.wait, attempts)
                    if wait is None or waited + wait > self.max_wait:
                        break
                    waited += wait
                    await asyncio.sleep(wait)
            self.skip_until[id(provider)] = time.monotonic() + 60
        raise LLMUnavailable("; ".join(reasons) or "no provider is configured")


def from_env():
    """Gemini, then a second Gemini model (each has its own free quota), then FALLBACK_LLM_*."""
    env, providers = os.environ.get, []
    if env("GEMINI_API_KEY"):
        providers.append(Gemini(env("GEMINI_API_KEY"), env("GEMINI_MODEL", "gemini-3.5-flash-lite")))
        backup = env("GEMINI_BACKUP_MODEL", "gemini-3.1-flash-lite")
        if backup:
            providers.append(Gemini(env("GEMINI_API_KEY"), backup))
    if env("FALLBACK_LLM_API_KEY") and env("FALLBACK_LLM_BASE_URL") and env("FALLBACK_LLM_MODEL"):
        providers.append(OpenAICompatible(env("FALLBACK_LLM_NAME", "a backup AI provider"),
                                          env("FALLBACK_LLM_BASE_URL"), env("FALLBACK_LLM_API_KEY"),
                                          env("FALLBACK_LLM_MODEL")))
    return Chain(providers, float(env("LLM_MAX_WAIT", "8")))
