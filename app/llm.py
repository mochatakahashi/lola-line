"""The AI model: Groq's free plan, or any other service with an OpenAI-style chat API.

Tests use a fake with the same two methods.
"""

from __future__ import annotations

import json
import logging
from typing import AsyncIterator, NamedTuple, Protocol

import httpx

log = logging.getLogger("lola_line")

# Reasoning models think before they answer, and the thinking counts toward the token limit.
REASONING_HEADROOM = 512

ERROR_HINTS = {
    401: " Check AI_API_KEY in your settings.",
    403: " Check AI_API_KEY in your settings.",
    404: " Check AI_MODEL and AI_BASE_URL in your settings.",
    429: " The free plan's limit was reached: wait a minute and try again.",
}


# gpt-oss models sometimes garble their answer format, and Groq then refuses the answer as a bad
# "tool call" (code tool_use_failed). Asking again almost always works.
RETRY_CODES = {"tool_use_failed"}
MAX_ATTEMPTS = 3


class AIServiceError(RuntimeError):
    """The AI service answered with an error: a wrong key, a rate limit, an unknown model..."""

    def __init__(self, message: str, status: int = 0, code: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class Message(NamedTuple):
    role: str  # "user" (the person) or "model" (the AI)
    text: str


class LLM(Protocol):
    def stream(
        self, system: str, messages: list[Message], *, max_tokens: int = 300, temperature: float = 0.9
    ) -> AsyncIterator[str]: ...

    async def complete_json(self, system: str, prompt: str) -> dict: ...


def merge_messages(messages: list[Message]) -> list[Message]:
    """Join back-to-back messages from the same side and make sure the person speaks first."""
    merged: list[Message] = []
    for message in messages:
        text = message.text.strip()
        if not text:
            continue
        if merged and merged[-1].role == message.role:
            merged[-1] = Message(message.role, f"{merged[-1].text} {text}")
        else:
            merged.append(Message(message.role, text))
    if merged and merged[0].role != "user":
        merged.insert(0, Message("user", "(The call connects. The person answers: Hello?)"))
    return merged


def parse_json_object(text: str) -> dict:
    """Read a JSON object from the AI's reply, even when it's wrapped in ``` marks or extra words."""
    text = (text or "").strip()
    candidates = [text]
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    log.warning("Report card: the AI did not return valid JSON")
    return {}


class OpenAICompatibleLLM:
    """An AI service with an OpenAI-style chat API. Groq is the default: its free plan needs no card.

    Other services (OpenRouter, a local Ollama, ...) work too: set AI_BASE_URL and AI_MODEL.
    """

    def __init__(
        self,
        api_key: str,
        model: str,
        base_url: str = "https://api.groq.com/openai/v1",
        reasoning_effort: str = "",
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.model = model
        self.reasoning_effort = reasoning_effort.strip().lower()
        self.client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=httpx.Timeout(30.0, connect=10.0),
            transport=transport,
        )

    def _payload(
        self, chat: list[dict], max_tokens: int, temperature: float, *, stream: bool, json_output: bool = False
    ) -> dict:
        payload = {
            "model": self.model,
            "messages": chat,
            "temperature": temperature,
            "max_completion_tokens": max_tokens,
            "stream": stream,
        }
        if self.reasoning_effort:
            payload["max_completion_tokens"] = max_tokens + REASONING_HEADROOM
            payload["reasoning_effort"] = self.reasoning_effort
            payload["include_reasoning"] = False  # only the answer, never the thinking, is spoken
        if json_output:
            payload["response_format"] = {"type": "json_object"}
        return payload

    @staticmethod
    def _basic(payload: dict) -> dict:
        """The same request with only the most widely supported settings, for services that refuse the others."""
        basic = {key: payload[key] for key in ("model", "messages", "temperature", "stream")}
        basic["max_tokens"] = payload["max_completion_tokens"]
        return basic

    @staticmethod
    def _error_from(detail: object, status: int) -> AIServiceError:
        code = ""
        if isinstance(detail, dict):
            message = str(detail.get("message", ""))
            code = str(detail.get("code") or "")
            status = int(detail.get("status_code") or status or 0)
        else:
            message = str(detail)
        hint = ERROR_HINTS.get(status, "")
        return AIServiceError(f"AI service error {status}: {message.strip()[:300]}{hint}", status, code)

    async def _error(self, response: httpx.Response) -> AIServiceError:
        await response.aread()
        try:
            detail = response.json().get("error", "")
        except ValueError:
            detail = response.text
        return self._error_from(detail, response.status_code)

    def _next_try(self, error: AIServiceError, payload: dict, attempt: int) -> dict | None:
        """The request to send after an error, or None to give up."""
        if attempt >= MAX_ATTEMPTS:
            return None
        if error.code in RETRY_CODES:
            log.warning("The AI garbled its answer (%s), asking again", error.code)
            return payload
        if error.status == 400 and "max_tokens" not in payload:
            log.warning("The AI service refused a setting, retrying with basic settings: %s", error)
            return self._basic(payload)
        return None

    async def _stream_once(self, payload: dict) -> AsyncIterator[str]:
        async with self.client.stream("POST", "/chat/completions", json=payload) as response:
            if response.status_code >= 400:
                raise await self._error(response)
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue  # blank lines and keep-alive comments
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                event = json.loads(data)
                if event.get("error"):
                    raise self._error_from(event["error"], response.status_code)
                for choice in event.get("choices") or []:
                    text = (choice.get("delta") or {}).get("content")
                    if text:
                        yield text

    async def stream(
        self, system: str, messages: list[Message], *, max_tokens: int = 300, temperature: float = 0.9
    ) -> AsyncIterator[str]:
        chat = [{"role": "system", "content": system}] + [
            {"role": "assistant" if m.role == "model" else "user", "content": m.text} for m in merge_messages(messages)
        ]
        payload: dict | None = self._payload(chat, max_tokens, temperature, stream=True)
        attempt = 0
        while True:
            attempt += 1
            spoke = False
            try:
                async for text in self._stream_once(payload):
                    spoke = True
                    yield text
                return
            except AIServiceError as error:
                # Once words were sent to the caller, asking again would repeat them: give up instead.
                payload = None if spoke else self._next_try(error, payload, attempt)
                if payload is None:
                    raise

    async def _complete_once(self, payload: dict) -> dict:
        response = await self.client.post("/chat/completions", json=payload)
        if response.status_code >= 400:
            raise await self._error(response)
        choices = response.json().get("choices") or [{}]
        return parse_json_object((choices[0].get("message") or {}).get("content") or "")

    async def complete_json(self, system: str, prompt: str) -> dict:
        chat = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
        payload: dict | None = self._payload(chat, 400, 0.4, stream=False, json_output=True)
        attempt = 0
        while True:
            attempt += 1
            try:
                return await self._complete_once(payload)
            except AIServiceError as error:
                payload = self._next_try(error, payload, attempt)
                if payload is None:
                    raise
