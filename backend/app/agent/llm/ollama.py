"""Ollama adapter: native tool calling with a schema-constrained JSON fallback (spec 9.12).

* ``native_tools``: tool specs go in the ``tools`` parameter; the model answers with
  ``message.tool_calls``.
* ``json_mode``: the tool catalogue is described in the system prompt and the output is
  constrained with Ollama's ``format`` (JSON Schema) to ``{"tool", "args", "reasoning"}``.
* ``auto``: a one-off self-test at startup decides; the result is reported on /health.

Connection failures are retried 3 times (2 s, 10 s, 30 s) before ``LLMUnavailable``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx

from app.agent.llm.base import LLMRequest, LLMResponse, ToolCall
from app.errors import FatalAgentError, LLMOutputError, LLMUnavailable

log = logging.getLogger(__name__)

CONNECT_BACKOFF = (2.0, 10.0, 30.0)

SELF_TEST_TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Get the current weather for a city.",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
    },
}


class LLMTimeout(LLMOutputError):
    code = "LLM_TIMEOUT"


class OllamaClient:
    def __init__(self, base_url: str, model: str, timeout_s: float = 120.0, mode: str = "auto",
                 backoff: tuple[float, ...] = CONNECT_BACKOFF, num_ctx: int = 8192) -> None:
        self.num_ctx = num_ctx
        self.base_url = base_url.rstrip("/")
        self.model_name = model
        self._configured_mode = mode
        self._mode = "native_tools" if mode == "auto" else mode
        self._self_test: dict[str, Any] | None = None
        self._backoff = backoff
        self.timeout_s = timeout_s
        self._client = httpx.AsyncClient(base_url=self.base_url, timeout=httpx.Timeout(timeout_s, connect=5.0))

    @property
    def mode(self) -> str:
        return self._mode

    async def aclose(self) -> None:
        await self._client.aclose()

    # ------------------------------------------------------------------ transport
    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        last_exc: Exception | None = None
        for attempt in range(len(self._backoff) + 1):
            try:
                resp = await self._client.post(path, json=body)
            except httpx.TimeoutException as exc:
                raise LLMTimeout(f"Ollama did not answer within {self.timeout_s:.0f} s "
                                 f"({type(exc).__name__}).") from exc
            except httpx.TransportError as exc:
                last_exc = exc
                if attempt < len(self._backoff):
                    log.warning("ollama connection failed, retrying",
                                extra={"attempt": attempt + 1, "error": str(exc)})
                    await asyncio.sleep(self._backoff[attempt])
                    continue
                break
            if resp.status_code == 404 and "not found" in resp.text.lower():
                raise FatalAgentError(
                    f"Model '{self.model_name}' is not installed. Run: ollama pull {self.model_name}",
                    code="MODEL_NOT_FOUND")
            if resp.status_code >= 400:
                raise LLMOutputError(f"Ollama returned HTTP {resp.status_code}: {resp.text[:300]}")
            data: dict[str, Any] = resp.json()
            return data
        raise LLMUnavailable(
            f"Cannot reach Ollama at {self.base_url} ({last_exc}). Start it with 'ollama serve'.")

    # ------------------------------------------------------------------ public API
    async def chat(self, request: LLMRequest) -> LLMResponse:
        body: dict[str, Any] = {
            "model": self.model_name,
            "messages": list(request.messages),
            "stream": False,
            "options": {"temperature": 0, "seed": 42, "num_ctx": self.num_ctx},
        }
        use_json_tools = bool(request.tools) and self._mode == "json_mode"
        if request.tools and not use_json_tools:
            body["tools"] = request.tools
        elif use_json_tools:
            body["messages"] = _with_json_tool_instructions(request.messages, request.tools or [])
            body["format"] = _json_tool_schema(request.tools or [])
        elif request.json_schema:
            body["format"] = request.json_schema

        data = await self._post("/api/chat", body)
        msg = data.get("message") or {}
        content = msg.get("content") or ""
        calls: list[ToolCall] = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {"__unparseable__": args}
            calls.append(ToolCall(name=str(fn.get("name", "")), arguments=args))
        if use_json_tools:
            calls = _parse_json_tool(content)
        return LLMResponse(
            content=content, tool_calls=calls,
            prompt_tokens=data.get("prompt_eval_count"), completion_tokens=data.get("eval_count"),
            raw={"message": msg, "done_reason": data.get("done_reason"),
                 "total_duration_ns": data.get("total_duration")},
            mode="json_mode" if use_json_tools else ("native_tools" if request.tools else "json"),
        )

    async def list_models(self) -> list[str]:
        resp = await self._client.get("/api/tags", timeout=5.0)
        resp.raise_for_status()
        return [m.get("name", "") for m in resp.json().get("models", [])]

    async def self_test(self) -> dict[str, Any]:
        """Check whether the model emits native tool calls; switch to JSON mode if not."""
        if self._configured_mode != "auto":
            self._self_test = {"tool_calling": self._configured_mode, "tested": False}
            return self._self_test
        try:
            data = await self._post("/api/chat", {
                "model": self.model_name, "stream": False, "options": {"temperature": 0, "num_ctx": self.num_ctx},
                "messages": [{"role": "user", "content": "What is the weather in Lisbon? Use the tool."}],
                "tools": [SELF_TEST_TOOL],
            })
            ok = bool((data.get("message") or {}).get("tool_calls"))
        except FatalAgentError as exc:
            self._self_test = {"tool_calling": "unknown", "tested": False, "error": exc.message}
            return self._self_test
        self._mode = "native_tools" if ok else "json_mode"
        if not ok:
            log.warning("model did not return native tool calls; switching to JSON mode",
                        extra={"model": self.model_name})
        self._self_test = {"tool_calling": self._mode, "tested": True}
        return self._self_test

    async def health(self) -> dict[str, Any]:
        try:
            models = await self.list_models()
        except Exception as exc:  # noqa: BLE001 - health must never raise
            return {"ollama": "unavailable", "model": self.model_name, "model_present": False,
                    "tool_calling": None, "error": str(exc)}
        present = any(m == self.model_name or m.split(":")[0] == self.model_name for m in models)
        return {"ollama": "ok", "model": self.model_name, "model_present": present,
                "tool_calling": (self._self_test or {}).get("tool_calling", self._mode)}


# ---------------------------------------------------------------------- JSON-mode helpers
def _json_tool_schema(tools: list[dict[str, Any]]) -> dict[str, Any]:
    names = [t["function"]["name"] for t in tools]
    return {
        "type": "object",
        "required": ["tool", "args"],
        "properties": {
            "tool": {"type": "string", "enum": names},
            "args": {"type": "object"},
            "reasoning": {"type": "string"},
        },
    }


def _with_json_tool_instructions(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> list[
        dict[str, Any]]:
    catalogue = "\n".join(
        f"- {t['function']['name']}: {t['function']['description']} "
        f"args schema: {json.dumps(t['function']['parameters'], separators=(',', ':'))}"
        for t in tools
    )
    note = ("\n\nRespond ONLY with a JSON object {\"tool\": <name>, \"args\": {...}, \"reasoning\": <why>} "
            "choosing exactly one of these tools:\n" + catalogue)
    out = [dict(m) for m in messages]
    if out and out[0].get("role") == "system":
        out[0]["content"] = str(out[0].get("content", "")) + note
    else:
        out.insert(0, {"role": "system", "content": note})
    return out


def _parse_json_tool(content: str) -> list[ToolCall]:
    try:
        obj = json.loads(content)
    except json.JSONDecodeError:
        return []
    if not isinstance(obj, dict) or not isinstance(obj.get("tool"), str):
        return []
    raw_args = obj.get("args")
    args: dict[str, Any] = dict(raw_args) if isinstance(raw_args, dict) else {}
    if isinstance(obj.get("reasoning"), str):
        args = {**args, "reasoning": obj["reasoning"]}
    return [ToolCall(name=obj["tool"], arguments=args)]
