"""LLM client: Groq (default, OpenAI-compatible API) or a local Ollama server.

Groq calls try the primary model first and fall back to LLM_FALLBACK_MODEL on
rate limits, server errors or timeouts, as long as no text has been streamed yet.
Reasoning models (GPT-OSS, Qwen thinking mode) have their reasoning hidden so
only the final answer reaches the user.
"""
import json
import logging
import re
from collections.abc import Iterator

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)


class LLMError(Exception):
    pass


class _Retryable(Exception):
    """Failure worth retrying on the fallback model."""


def active_model() -> str:
    s = get_settings()
    return s.llm_model if s.llm_provider == "groq" else s.ollama_model


# ====================================================================== Groq

def _groq_models() -> list[str]:
    s = get_settings()
    return [m for m in dict.fromkeys([s.llm_model, s.llm_fallback_model]) if m]


def _groq_client() -> httpx.Client:
    s = get_settings()
    if not s.groq_api_key:
        raise LLMError("GROQ_API_KEY is not set. Add it to your .env file (get one at https://console.groq.com/keys).")
    return httpx.Client(base_url=s.groq_url, timeout=httpx.Timeout(s.llm_timeout, connect=10.0),
                        headers={"Authorization": f"Bearer {s.groq_api_key}"})


def _groq_body(model: str, messages: list[dict], stream: bool, temperature: float, schema: dict | bool | None) -> dict:
    s = get_settings()
    body: dict = {"model": model, "messages": messages, "stream": stream,
                  "temperature": temperature, "max_completion_tokens": s.llm_max_tokens}
    if "gpt-oss" in model:
        body["reasoning_effort"] = s.llm_reasoning_effort
        body["include_reasoning"] = False
    elif "qwen" in model:
        body["reasoning_format"] = "hidden"
    if schema:
        if isinstance(schema, dict):
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "result", "schema": schema, "strict": "gpt-oss" in model}}
        else:
            body["response_format"] = {"type": "json_object"}
    return body


def _groq_check(resp: httpx.Response, model: str) -> None:
    if resp.status_code < 400:
        return
    resp.read()
    try:
        msg = resp.json().get("error", {}).get("message", "")
    except ValueError:
        msg = resp.text[:300]
    if resp.status_code == 401:
        raise LLMError("Groq rejected the API key (401). Check GROQ_API_KEY in .env.")
    if resp.status_code == 429:
        wait = resp.headers.get("retry-after")
        raise _Retryable(f"Groq rate limit reached for {model}" + (f"; retry in {wait}s" if wait else "") + ".")
    if resp.status_code >= 500 or resp.status_code == 503:
        raise _Retryable(f"Groq server error {resp.status_code} for {model}.")
    if resp.status_code == 404 or "model" in msg.lower() and "not" in msg.lower():
        raise _Retryable(f"Model '{model}' is not available on Groq: {msg}")
    raise LLMError(f"Groq error {resp.status_code}: {msg}")


def _net_error(model: str, e: Exception) -> str:
    """Readable description of a network failure talking to Groq."""
    if isinstance(e, httpx.TimeoutException):
        return f"{model} did not respond within {get_settings().llm_timeout:.0f}s"
    if isinstance(e, httpx.ConnectError):
        return f"could not connect to Groq for {model} (check your internet connection)"
    return f"the connection to Groq dropped for {model}"


def _groq_stream(messages: list[dict], temperature: float) -> Iterator[str]:
    errors = []
    for model in _groq_models():
        started = False
        try:
            with _groq_client() as c, c.stream("POST", "/chat/completions",
                                               json=_groq_body(model, messages, True, temperature, None)) as r:
                _groq_check(r, model)
                for line in r.iter_lines():
                    if not line.startswith("data: "):
                        continue
                    data = line[6:].strip()
                    if data == "[DONE]":
                        break
                    chunk = json.loads(data)
                    if chunk.get("error"):
                        raise LLMError(chunk["error"].get("message", "Groq stream error"))
                    choices = chunk.get("choices") or [{}]
                    piece = (choices[0].get("delta") or {}).get("content")
                    if piece:
                        started = True
                        yield piece
            if model != _groq_models()[0]:
                log.info("answered with fallback model %s", model)
            return
        except _Retryable as e:
            errors.append(str(e))
        except httpx.TransportError as e:  # any network failure: connect, timeout, reset, protocol
            if started:
                raise LLMError("The answer was cut off because " + _net_error(model, e) + ". Please ask again.") from e
            errors.append(_net_error(model, e))
        log.warning("Groq model %s failed, trying fallback: %s", model, errors[-1])
    raise LLMError("All Groq models failed: " + "; ".join(e.rstrip(".") for e in errors) + ".")


def _groq_complete(messages: list[dict], temperature: float, schema: dict | bool) -> str:
    errors = []
    for model in _groq_models():
        try:
            with _groq_client() as c:
                r = c.post("/chat/completions", json=_groq_body(model, messages, False, temperature, schema))
                if r.status_code == 400 and isinstance(schema, dict):
                    # model can't do this schema strictly: fall back to plain JSON mode
                    r = c.post("/chat/completions", json=_groq_body(model, messages, False, temperature, True))
                _groq_check(r, model)
                return r.json()["choices"][0]["message"].get("content") or ""
        except _Retryable as e:
            errors.append(str(e))
        except httpx.TransportError as e:
            errors.append(_net_error(model, e))
        log.warning("Groq model %s failed, trying fallback: %s", model, errors[-1])
    raise LLMError("All Groq models failed: " + "; ".join(e.rstrip(".") for e in errors) + ".")


# ====================================================================== Ollama

def _ollama_body(messages: list[dict], stream: bool, json_mode: bool | dict, temperature: float) -> dict:
    s = get_settings()
    num_predict = max(s.ollama_num_predict, 2500) if json_mode else s.ollama_num_predict
    body = {"model": s.ollama_model, "messages": messages, "stream": stream,
            "options": {"num_ctx": s.ollama_num_ctx, "num_predict": num_predict, "temperature": temperature}}
    if json_mode:
        body["format"] = json_mode if isinstance(json_mode, dict) else "json"  # dict = JSON schema
    return body


def _ollama_client() -> httpx.Client:
    s = get_settings()
    return httpx.Client(base_url=s.ollama_url, timeout=httpx.Timeout(s.ollama_timeout, connect=5.0))


def _ollama_check(resp: httpx.Response) -> None:
    s = get_settings()
    if resp.status_code == 404:
        raise LLMError(f"Ollama model '{s.ollama_model}' not found. Run: ollama pull {s.ollama_model}")
    if resp.status_code >= 400:
        resp.read()
        raise LLMError(f"Ollama error {resp.status_code}: {resp.text[:300]}")


def _ollama_stream(messages: list[dict], temperature: float) -> Iterator[str]:
    try:
        with _ollama_client() as c, c.stream("POST", "/api/chat", json=_ollama_body(messages, True, False, temperature)) as r:
            _ollama_check(r)
            for line in r.iter_lines():
                if not line:
                    continue
                data = json.loads(line)
                if data.get("error"):
                    raise LLMError(data["error"])
                piece = (data.get("message") or {}).get("content", "")
                if piece:
                    yield piece
                if data.get("done"):
                    break
    except httpx.ConnectError:
        raise LLMError("Cannot reach Ollama at " + get_settings().ollama_url + ". Is `ollama serve` running?")
    except httpx.TimeoutException:
        raise LLMError("The local model timed out. Try a smaller model or a shorter question.")


def _ollama_complete(messages: list[dict], temperature: float, schema: dict | bool) -> str:
    try:
        with _ollama_client() as c:
            r = c.post("/api/chat", json=_ollama_body(messages, False, schema, temperature))
            _ollama_check(r)
            return r.json()["message"]["content"]
    except httpx.ConnectError:
        raise LLMError("Cannot reach Ollama at " + get_settings().ollama_url + ". Is `ollama serve` running?")
    except httpx.TimeoutException:
        raise LLMError("The local model timed out.")


# ====================================================================== public API

def _strip_think(pieces: Iterator[str]) -> Iterator[str]:
    """Drop a leading <think>...</think> block if a model emits one inline."""
    buf, deciding = "", True
    for p in pieces:
        if not deciding:
            yield p
            continue
        buf += p
        stripped = buf.lstrip()
        if stripped.startswith("<think>"):
            if "</think>" in buf:
                rest = buf.split("</think>", 1)[1].lstrip()
                deciding = False
                if rest:
                    yield rest
        elif len(stripped) >= 7 or not "<think>".startswith(stripped):
            deciding = False
            yield buf
    if deciding and buf and not buf.lstrip().startswith("<think>"):
        yield buf


def stream_chat(messages: list[dict], temperature: float = 0.1) -> Iterator[str]:
    if get_settings().llm_provider == "ollama":
        yield from _strip_think(_ollama_stream(messages, temperature))
    else:
        yield from _strip_think(_groq_stream(messages, temperature))


def chat(messages: list[dict], temperature: float = 0.1) -> str:
    return "".join(stream_chat(messages, temperature))


def chat_json(messages: list[dict], schema: dict | None = None, temperature: float = 0.0, retries: int = 1) -> dict:
    """Ask for JSON. With `schema`, structured outputs constrain the result."""
    ollama = get_settings().llm_provider == "ollama"
    last = ""
    for attempt in range(retries + 1):
        t = temperature + 0.2 * attempt
        last = _ollama_complete(messages, t, schema or True) if ollama else _groq_complete(messages, t, schema or True)
        parsed = _parse_json(re.sub(r"(?s)^\s*<think>.*?</think>", "", last))
        if parsed is not None:
            return parsed
        log.warning("invalid JSON from model (attempt %d): %r", attempt + 1, last[:500])
    raise LLMError("The model returned invalid JSON.")


def _parse_json(content: str) -> dict | None:
    content = content.strip()
    try:
        return json.loads(content)
    except ValueError:
        pass
    m = re.search(r"\{.*\}", content, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except ValueError:
            pass
    return None


def health() -> dict:
    s = get_settings()
    model = active_model()
    try:
        if s.llm_provider == "ollama":
            with _ollama_client() as c:
                tags = c.get("/api/tags", timeout=3).json()
            names = [m["name"] for m in tags.get("models", [])]
            ok = model in names or any(n.split(":")[0] == model for n in names)
        else:
            with _groq_client() as c:
                r = c.get("/models", timeout=5)
            if r.status_code == 401:
                return {"ok": False, "model": model, "provider": "groq", "error": "Invalid GROQ_API_KEY"}
            names = [m["id"] for m in r.json().get("data", [])]
            ok = model in names
        return {"ok": ok, "model": model, "provider": s.llm_provider,
                "error": None if ok else f"Model {model} is not available"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "model": model, "provider": s.llm_provider, "error": str(e)}
