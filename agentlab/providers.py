"""Provider adapters: neutral messages in, LLMResponse out.

- AnthropicProvider: Claude via the official `anthropic` SDK.
- OpenAICompatProvider: OpenAI, plus anything with an OpenAI-compatible endpoint
  (Gemini, Ollama, many others) by changing `base_url` and `api_key_env`.
- OllamaProvider: local models on your own GPU through Ollama's native API ($0).
  Uses only the standard library, and controls context size and memory release.
- MockProvider: scripted replies for offline tests and dry runs (costs $0).

SDKs are imported lazily, so you only install the ones you use.
"""

from __future__ import annotations

import json
import os
import random
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Protocol

from .schema import LLMResponse, Message, ToolCall, Usage


class Provider(Protocol):
    model: str

    def chat(self, system: str, messages: list[Message], tools: list[dict[str, Any]],
             max_tokens: int = 2048) -> LLMResponse: ...


# --------------------------------------------------------------------------- #
# Anthropic (Claude)
# --------------------------------------------------------------------------- #
class AnthropicProvider:
    def __init__(self, model: str, api_key_env: str = "ANTHROPIC_API_KEY",
                 cache_system_prompt: bool = True):
        try:
            import anthropic  # noqa: PLC0415
        except ImportError as e:
            raise RuntimeError("pip install anthropic") from e
        key = os.environ.get(api_key_env)
        if not key:
            raise RuntimeError(f"Set {api_key_env} in your .env file")
        self.client = anthropic.Anthropic(api_key=key)
        self.model = model
        self.cache_system_prompt = cache_system_prompt

    @staticmethod
    def _to_native(messages: list[Message]) -> list[dict[str, Any]]:
        native: list[dict[str, Any]] = []
        for m in messages:
            if m["role"] == "user":
                native.append({"role": "user", "content": m["content"]})
            elif m["role"] == "assistant":
                blocks: list[dict[str, Any]] = []
                if m.get("content"):
                    blocks.append({"type": "text", "text": m["content"]})
                for tc in m.get("tool_calls", []):
                    blocks.append({"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.args})
                native.append({"role": "assistant", "content": blocks or [{"type": "text", "text": ""}]})
            elif m["role"] == "tool":
                block = {"type": "tool_result", "tool_use_id": m["tool_call_id"],
                         "content": m["content"], "is_error": m.get("is_error", False)}
                # Claude expects all tool results for one turn in a single user message.
                if native and native[-1]["role"] == "user" and isinstance(native[-1]["content"], list) \
                        and native[-1]["content"] and native[-1]["content"][0].get("type") == "tool_result":
                    native[-1]["content"].append(block)
                else:
                    native.append({"role": "user", "content": [block]})
        return native

    def chat(self, system, messages, tools, max_tokens=2048):
        native_tools = [{"name": t["name"], "description": t["description"],
                         "input_schema": t["parameters"]} for t in tools]
        system_param: Any = system
        if self.cache_system_prompt:
            # Prompt caching: repeated system prompt + tools are billed at the cache-read rate.
            system_param = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        kwargs: dict[str, Any] = dict(model=self.model, max_tokens=max_tokens,
                                      system=system_param, messages=self._to_native(messages))
        if native_tools:
            kwargs["tools"] = native_tools
        resp = self.client.messages.create(**kwargs)

        text_parts, calls = [], []
        for block in resp.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                calls.append(ToolCall(id=block.id, name=block.name, args=dict(block.input or {})))
        u = resp.usage
        cache_read = getattr(u, "cache_read_input_tokens", 0) or 0
        cache_write = getattr(u, "cache_creation_input_tokens", 0) or 0
        usage = Usage(input_tokens=u.input_tokens + cache_read + cache_write,
                      output_tokens=u.output_tokens, cache_read_tokens=cache_read)
        stop = {"tool_use": "tool_use", "max_tokens": "max_tokens"}.get(resp.stop_reason, "end")
        return LLMResponse(text="".join(text_parts), tool_calls=calls, usage=usage,
                           stop_reason=stop, model=self.model)


# --------------------------------------------------------------------------- #
# OpenAI-compatible (OpenAI, Gemini, Ollama, ...)
# --------------------------------------------------------------------------- #
class OpenAICompatProvider:
    def __init__(self, model: str, api_key_env: str = "OPENAI_API_KEY",
                 base_url: str | None = None):
        try:
            import openai  # noqa: PLC0415
        except ImportError as e:
            raise RuntimeError("pip install openai") from e
        key = os.environ.get(api_key_env)
        if not key:
            raise RuntimeError(f"Set {api_key_env} in your .env file")
        self.client = openai.OpenAI(api_key=key, base_url=base_url)
        self.model = model

    @staticmethod
    def _to_native(system: str, messages: list[Message]) -> list[dict[str, Any]]:
        native: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "user":
                native.append({"role": "user", "content": m["content"]})
            elif m["role"] == "assistant":
                msg: dict[str, Any] = {"role": "assistant", "content": m.get("content") or None}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [{**tc.extra, "id": tc.id, "type": "function",
                                          "function": {"name": tc.name, "arguments": json.dumps(tc.args)}}
                                         for tc in m["tool_calls"]]
                native.append(msg)
            elif m["role"] == "tool":
                native.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
        return native

    def chat(self, system, messages, tools, max_tokens=2048):
        native_tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                          "parameters": t["parameters"]}} for t in tools]
        kwargs: dict[str, Any] = dict(model=self.model, messages=self._to_native(system, messages),
                                      max_tokens=max_tokens)
        if native_tools:
            kwargs["tools"] = native_tools
        resp = self.client.chat.completions.create(**kwargs)
        choice = resp.choices[0]
        calls = []
        for tc in choice.message.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"_raw": tc.function.arguments}
            # Keep any extra fields (Gemini 3 returns `extra_content` with a thought signature
            # that must be echoed back on the next request, or the API answers 400).
            extra: dict[str, Any] = {}
            try:
                raw = tc.model_dump(exclude_none=True)
                extra = {k: v for k, v in raw.items() if k not in ("id", "type", "function")}
            except Exception:
                pass
            calls.append(ToolCall(id=tc.id, name=tc.function.name, args=args, extra=extra))
        u = resp.usage
        usage = Usage(input_tokens=getattr(u, "prompt_tokens", 0) or 0,
                      output_tokens=getattr(u, "completion_tokens", 0) or 0)
        stop = "tool_use" if calls else ("max_tokens" if choice.finish_reason == "length" else "end")
        return LLMResponse(text=choice.message.content or "", tool_calls=calls, usage=usage,
                           stop_reason=stop, model=self.model)


# --------------------------------------------------------------------------- #
# Ollama (local, free) - native /api/chat so we can set context size and unload time
# --------------------------------------------------------------------------- #
class OllamaProvider:
    def __init__(self, model: str, host: str | None = None, num_ctx: int = 8192,
                 keep_alive: str = "5m", think: bool | None = None, timeout: int = 600,
                 temperature: float | None = None):
        self.model = model
        self.host = (host or os.environ.get("OLLAMA_HOST") or "http://localhost:11434").rstrip("/")
        if not self.host.startswith("http"):
            self.host = "http://" + self.host
        self.num_ctx = num_ctx          # context window; bigger = more VRAM
        self.keep_alive = keep_alive    # how long the model stays loaded after the last call
        self.think = think              # Qwen3-style thinking mode; False = faster, fewer tokens
        self.temperature = temperature  # 0 = greedy: near-deterministic, so an eval measures
        self.timeout = timeout          # the change you made and not the sampler

    @staticmethod
    def _to_native(system: str, messages: list[Message]) -> list[dict[str, Any]]:
        native: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "user":
                native.append({"role": "user", "content": m["content"]})
            elif m["role"] == "assistant":
                msg: dict[str, Any] = {"role": "assistant", "content": m.get("content") or ""}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [{"function": {"name": tc.name, "arguments": tc.args}}
                                         for tc in m["tool_calls"]]
                native.append(msg)
            elif m["role"] == "tool":
                native.append({"role": "tool", "content": m["content"], "tool_name": m.get("name", "")})
        return native

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(f"{self.host}/api/chat", data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 (local host)
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            # Ollama answered and said no. Surface its reason: telling someone to check whether the
            # app is running, when the app just rejected an option, sends them hunting in the wrong place.
            try:
                body = json.loads(e.read().decode("utf-8")).get("error", "")
            except Exception:
                body = ""
            raise RuntimeError(f"Ollama rejected the request ({e.code}): {body or e.reason}") from None
        except urllib.error.URLError as e:
            raise RuntimeError(f"Can't reach Ollama at {self.host}. Is the Ollama app running? "
                               f"Try: ollama pull {self.model}") from e

    def unload(self) -> bool:
        """Drop this model from VRAM now, instead of waiting out keep_alive.

        keep_alive keeps a model resident so the next step doesn't pay the reload, which is
        right during a run and wrong between two models on one 6 GB card: the first is still
        holding memory the second needs. Returns False if Ollama couldn't be reached.
        """
        try:
            self._post({"model": self.model, "messages": [], "keep_alive": 0})
            return True
        except RuntimeError:
            return False

    def chat(self, system, messages, tools, max_tokens=2048):
        payload: dict[str, Any] = {
            "model": self.model, "messages": self._to_native(system, messages), "stream": False,
            "keep_alive": self.keep_alive,
            "options": {"num_ctx": self.num_ctx, "num_predict": max_tokens,
                        **({} if self.temperature is None else {"temperature": self.temperature})},
        }
        if tools:
            payload["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                                   "parameters": t["parameters"]}} for t in tools]
        if self.think is not None:
            payload["think"] = self.think
        try:
            data = self._post(payload)
        except RuntimeError as e:
            # Thinking is a per-model capability: Llama and the Qwen instruct builds reject it.
            # One machine-wide `think` setting shouldn't stop you comparing models, so drop the
            # option and retry once, then remember not to send it again this run.
            if "think" not in payload or "think" not in str(e).lower():
                raise
            payload.pop("think")
            self.think = None
            data = self._post(payload)
        msg = data.get("message", {})
        calls = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function", {})
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {"_raw": args}
            calls.append(ToolCall(id=f"call_{i}_{len(messages)}", name=fn.get("name", ""), args=args))
        usage = Usage(input_tokens=data.get("prompt_eval_count", 0) or 0,
                      output_tokens=data.get("eval_count", 0) or 0)
        stop = "tool_use" if calls else ("max_tokens" if data.get("done_reason") == "length" else "end")
        # With thinking on, Ollama returns the reasoning in its own field. Dropping it meant a
        # reply that was *all* reasoning arrived here as an empty string and was reported as a
        # finished answer. Keep it for the trace; it never counts as the answer.
        return LLMResponse(text=msg.get("content") or "", tool_calls=calls, usage=usage,
                           stop_reason=stop, model=self.model,
                           thinking=msg.get("thinking") or "")


# --------------------------------------------------------------------------- #
# Mock (offline, free)
# --------------------------------------------------------------------------- #
class MockProvider:
    """Replays scripted responses. Each script item is an LLMResponse or a function
    (messages) -> LLMResponse. After the script runs out it answers 'Done.'"""

    def __init__(self, model: str = "mock", script: list[LLMResponse | Callable[[list[Message]], LLMResponse]] | None = None):
        self.model = model
        self.script = list(script or [])
        self.calls: list[list[Message]] = []

    def chat(self, system, messages, tools, max_tokens=2048):
        self.calls.append(list(messages))
        if self.script:
            item = self.script.pop(0)
            resp = item(messages) if callable(item) else item
        else:
            resp = LLMResponse(text="Done.")
        if resp.usage.input_tokens == 0:
            resp.usage = Usage(input_tokens=sum(len(str(m.get("content", ""))) for m in messages) // 4 + 50,
                               output_tokens=len(resp.text) // 4 + 10)
        resp.model = self.model
        return resp


# --------------------------------------------------------------------------- #
# Retry: providers go down, get overloaded, or rate-limit you. Retrying with a
# growing wait ("exponential backoff") turns most of those into a slow success
# instead of a failed run. Only transient errors are retried; a bad request or
# a wrong API key fails immediately, because retrying it would never help.
# --------------------------------------------------------------------------- #
TRANSIENT_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}
TRANSIENT_WORDS = ("rate limit", "rate_limit", "resource_exhausted", "overloaded", "quota",
                   "too many requests", "temporarily unavailable", "high demand", "timeout",
                   "connection", "unavailable")


def is_transient(error: Exception) -> bool:
    status = getattr(error, "status_code", None) or getattr(getattr(error, "response", None), "status_code", None)
    if status in TRANSIENT_STATUS:
        return True
    if status is not None:
        return False  # a real 4xx such as 400 or 401: retrying cannot help
    text = f"{type(error).__name__} {error}".lower()
    return any(w in text for w in TRANSIENT_WORDS)


def retry_after_seconds(error: Exception) -> float | None:
    """Use the provider's own Retry-After header when it sends one."""
    headers = getattr(getattr(error, "response", None), "headers", None)
    value = headers.get("retry-after") if headers else None
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


class RetryingProvider:
    """Wraps any provider: retries transient failures with a growing wait."""

    def __init__(self, inner: Provider, max_attempts: int = 4, base_delay: float = 2.0,
                 max_delay: float = 60.0, on_retry: Callable[[int, float, Exception], None] | None = None,
                 min_interval: float = 0.0):
        self.inner = inner
        self.max_attempts = max(1, int(max_attempts))
        self.base_delay = base_delay
        self.max_delay = max_delay
        self.on_retry = on_retry
        # Pace requests instead of only reacting to rejection. A thorough agent fires a dozen
        # calls in twenty seconds; Gemini's free tier allows fifteen a minute, so the loop
        # trips the limit by running normally. Retrying after the fact costs a minute of
        # backoff and often loses the run anyway - four runs went that way in one afternoon.
        self.min_interval = max(0.0, float(min_interval))
        self._last_call: float | None = None   # None, not 0.0: a clock can read zero

    def _pace(self) -> None:
        if not self.min_interval:
            return
        if self._last_call is not None:
            gap = time.monotonic() - self._last_call
            if gap < self.min_interval:
                time.sleep(self.min_interval - gap)
        self._last_call = time.monotonic()

    @property
    def model(self) -> str:
        return self.inner.model

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)  # pass through the wrapped provider's own settings

    def chat(self, system, messages, tools, max_tokens=2048):
        delay = self.base_delay
        for attempt in range(1, self.max_attempts + 1):
            try:
                self._pace()
                return self.inner.chat(system, messages, tools, max_tokens=max_tokens)
            except Exception as e:
                if attempt == self.max_attempts or not is_transient(e):
                    raise
                wait = retry_after_seconds(e) or delay
                wait = min(wait, self.max_delay) + random.uniform(0, 0.5)  # jitter: avoid lockstep retries
                if self.on_retry:
                    self.on_retry(attempt, wait, e)
                time.sleep(wait)
                delay = min(delay * 2, self.max_delay)
        raise RuntimeError("unreachable")


# --------------------------------------------------------------------------- #
# Factory
# --------------------------------------------------------------------------- #
PRESETS: dict[str, dict[str, Any]] = {
    "openai": {"api_key_env": "OPENAI_API_KEY"},
    "gemini": {"api_key_env": "GEMINI_API_KEY",
               "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/"},
    # Both are OpenAI-compatible, so they need no code beyond a base URL and a key name.
    # NVIDIA NIM hosts open-weight models (GLM, DeepSeek, Llama, Qwen) free, no card, ~40 RPM.
    "nvidia": {"api_key_env": "NVIDIA_API_KEY",
               "base_url": "https://integrate.api.nvidia.com/v1"},
    # Groq runs open models on LPU hardware - fast, free developer plan, no card.
    "groq": {"api_key_env": "GROQ_API_KEY",
             "base_url": "https://api.groq.com/openai/v1"},
    # Z.ai serves the GLM family direct. The Flash models are free, ~1 req/sec, no card, and
    # unlike most free tiers Z.ai states it does not train on API traffic without consent.
    # Note: open.bigmodel.cn is the separate China platform, with a different base URL.
    "zai": {"api_key_env": "ZAI_API_KEY",
            "base_url": "https://api.z.ai/api/paas/v4/"},
}


def make_provider(provider: str, model: str, **overrides: Any) -> Provider:
    if provider == "mock":
        return MockProvider(model=model)
    if provider == "anthropic":
        return AnthropicProvider(model=model, **overrides)
    if provider == "ollama":
        return OllamaProvider(model=model, **overrides)
    if provider in PRESETS:
        opts = {**PRESETS[provider], **overrides}
        return OpenAICompatProvider(model=model, **opts)
    raise ValueError(f"Unknown provider '{provider}'. Use one of: mock, anthropic, ollama, {', '.join(PRESETS)}")


# --------------------------------------------------------------------------- #
# Ollama housekeeping (free the GPU between models)
# --------------------------------------------------------------------------- #
def _ollama_host(host: str | None = None) -> str:
    h = (host or os.environ.get("OLLAMA_HOST") or "http://localhost:11434").rstrip("/")
    return h if h.startswith("http") else "http://" + h


def ollama_loaded_models(host: str | None = None) -> list[str]:
    """Models currently resident in memory, newest first. Empty if Ollama isn't reachable."""
    try:
        with urllib.request.urlopen(f"{_ollama_host(host)}/api/ps", timeout=5) as r:  # noqa: S310
            return [m["name"] for m in json.loads(r.read().decode("utf-8")).get("models", [])]
    except Exception:
        return []


def _same_model(a: str, b: str) -> bool:
    """`qwen3:4b` and `qwen3:4b` are one model; a bare name means the `latest` tag."""
    tag = lambda s: s if ":" in s else s + ":latest"
    return tag(a) == tag(b)


def ollama_unload_others(keep: str, host: str | None = None) -> list[str]:
    """Unload every resident model except `keep`.

    Called before a local run so the previous run's model stops holding VRAM the next one
    needs, while a rerun of the same model stays warm and skips the reload.
    """
    dropped = []
    for name in ollama_loaded_models(host):
        if _same_model(name, keep):
            continue
        if OllamaProvider(name, host=host).unload():
            dropped.append(name)
    return dropped


def ollama_unload_all(host: str | None = None) -> list[str]:
    """Unload every resident model. Returns the names it asked to drop."""
    names = ollama_loaded_models(host)
    for name in names:
        OllamaProvider(name, host=host).unload()
    return names
