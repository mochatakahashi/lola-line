"""The OpenAI-style AI client (Groq by default), tested against a pretend service: no network, no key."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.llm import AIServiceError, Message, OpenAICompatibleLLM, parse_json_object
from app.main import create_app

from .fakes import FakeTwilio


def sse(*events) -> bytes:
    """A streamed reply, the way the service sends it."""
    return ("".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n").encode()


def piece(content=None, reasoning=None) -> dict:
    delta = {}
    if content is not None:
        delta["content"] = content
    if reasoning is not None:
        delta["reasoning"] = reasoning
    return {"choices": [{"index": 0, "delta": delta}]}


def streamed(*events) -> httpx.Response:
    return httpx.Response(200, content=sse(*events), headers={"content-type": "text/event-stream"})


def make_llm(handler) -> OpenAICompatibleLLM:
    return OpenAICompatibleLLM(
        "test-key", "openai/gpt-oss-120b", reasoning_effort="low", transport=httpx.MockTransport(handler)
    )


async def collect(llm: OpenAICompatibleLLM) -> list[str]:
    messages = [Message("model", "Hello, this is the bank's fraud department."), Message("user", "Who is this?")]
    return [chunk async for chunk in llm.stream("You are the scammer.", messages)]


async def test_streams_only_the_spoken_answer():
    requests = []

    def handler(request):
        requests.append(request)
        return streamed(piece(reasoning="They sound unsure."), piece("This is "), piece("Maria from the bank."), piece(""))

    assert "".join(await collect(make_llm(handler))) == "This is Maria from the bank."
    request = requests[0]
    sent = json.loads(request.content)
    assert request.url.path == "/openai/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer test-key"
    assert sent["model"] == "openai/gpt-oss-120b" and sent["stream"] is True
    assert sent["reasoning_effort"] == "low" and sent["include_reasoning"] is False
    assert sent["max_completion_tokens"] > 300  # room to think before answering
    assert [m["role"] for m in sent["messages"]] == ["system", "user", "assistant", "user"]
    assert sent["messages"][0]["content"] == "You are the scammer."


async def test_retries_with_basic_settings_when_the_service_refuses_one():
    sent = []

    def handler(request):
        body = json.loads(request.content)
        sent.append(body)
        if "reasoning_effort" in body:
            return httpx.Response(400, json={"error": {"message": "unsupported parameter: reasoning_effort"}})
        return streamed(piece("Okay."))

    assert await collect(make_llm(handler)) == ["Okay."]
    assert len(sent) == 2
    assert "max_tokens" in sent[1] and "max_completion_tokens" not in sent[1]
    assert "include_reasoning" not in sent[1]


async def test_a_wrong_key_gives_a_clear_error():
    def handler(request):
        return httpx.Response(401, json={"error": {"message": "Invalid API Key"}})

    with pytest.raises(AIServiceError, match="401.*Invalid API Key.*AI_API_KEY"):
        await collect(make_llm(handler))


async def test_a_rate_limit_says_to_wait():
    def handler(request):
        return httpx.Response(429, json={"error": {"message": "Rate limit reached"}})

    with pytest.raises(AIServiceError, match="429.*wait a minute"):
        await collect(make_llm(handler))


# What Groq sends when a gpt-oss model garbles its answer format.
GARBLED = {
    "error": {
        "message": "Tool choice is none, but model called a tool",
        "type": "invalid_request_error",
        "code": "tool_use_failed",
        "status_code": 400,
    }
}


async def test_asks_again_when_the_ai_garbles_its_answer():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return streamed(GARBLED) if len(sent) == 1 else streamed(piece("Okay."))

    assert await collect(make_llm(handler)) == ["Okay."]
    assert len(sent) == 2 and sent[1] == sent[0]  # the same request, asked again


async def test_gives_up_after_three_garbled_answers():
    sent = []

    def handler(request):
        sent.append(request)
        return streamed(GARBLED)

    with pytest.raises(AIServiceError, match="tool"):
        await collect(make_llm(handler))
    assert len(sent) == 3


async def test_never_repeats_words_already_sent():
    sent = []

    def handler(request):
        sent.append(request)
        return streamed(piece("Hello, "), GARBLED)

    chunks = []
    with pytest.raises(AIServiceError):
        async for chunk in make_llm(handler).stream("You are the scammer.", [Message("user", "Hello?")]):
            chunks.append(chunk)
    assert chunks == ["Hello, "] and len(sent) == 1


async def test_report_card_asks_again_when_garbled():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(400, json=GARBLED)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"tip": "Hang up."}'}}]})

    assert await make_llm(handler).complete_json("Return JSON.", "Scam practiced: parcel") == {"tip": "Hang up."}
    assert len(calls) == 2 and json.loads(calls[1].content)["response_format"] == {"type": "json_object"}


async def test_report_card_asks_for_json():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        card = {"spotted": ["Asked for the PIN"], "missed": [], "tip": "Hang up and call the bank yourself."}
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(card)}}]})

    card = await make_llm(handler).complete_json("Return JSON.", "Scam practiced: fake bank")
    assert card["tip"] == "Hang up and call the bank yourself."
    assert sent[0]["response_format"] == {"type": "json_object"} and sent[0]["stream"] is False


def test_json_is_found_inside_extra_words():
    assert parse_json_object('```json\n{"tip": "Hang up."}\n```') == {"tip": "Hang up."}
    assert parse_json_object('Here it is: {"tip": "Hang up."} Stay safe!') == {"tip": "Hang up."}
    assert parse_json_object("no JSON here") == {}


def test_the_free_ai_is_used_when_its_key_is_set():
    app = create_app(Settings(ai_api_key="test-key", demo_passcode="1234"), twilio=FakeTwilio())
    assert isinstance(app.state.llm, OpenAICompatibleLLM)
    client = TestClient(app)
    assert client.get("/health").json()["ai"] is True
    assert client.get("/api/info").json()["practice"] is True


def test_settings_read_the_free_ai_from_the_environment(monkeypatch):
    monkeypatch.setenv("AI_API_KEY", " test-key ")
    monkeypatch.delenv("AI_MODEL", raising=False)
    monkeypatch.delenv("AI_BASE_URL", raising=False)
    monkeypatch.delenv("AI_REASONING_EFFORT", raising=False)
    settings = Settings.from_env()
    assert settings.ai_api_key == "test-key"
    assert settings.ai_base_url == "https://api.groq.com/openai/v1"
    assert settings.ai_model == "openai/gpt-oss-120b" and settings.ai_reasoning_effort == "low"

    monkeypatch.setenv("AI_MODEL", "some/other-model")
    assert Settings.from_env().ai_reasoning_effort == ""  # only reasoning models get a thinking budget
