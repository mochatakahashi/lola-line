import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from twilio.request_validator import RequestValidator

from app.config import Settings
from app.main import create_app
from app.prompts import DISCLOSURE
from app.twilio_service import TwilioService

from .fakes import FakeLLM, FakeSocket, FakeTwilio


def ready_settings(**overrides):
    values = dict(
        twilio_account_sid="AC" + "0" * 32,
        twilio_auth_token="token",
        twilio_phone_number="+15550001111",
        demo_passcode="lola123",
        nudge_after_seconds=999,
        speech_wait_scale=0,
    )
    values.update(overrides)
    return Settings(**values)


def test_twiml_connects_the_call_to_our_websocket():
    client = TestClient(create_app(ready_settings(), FakeLLM(), FakeTwilio()))
    response = client.post("/twiml?scenario=bank_otp", data={"CallSid": "CA1"})
    assert response.status_code == 200
    xml = response.text
    assert '<ConversationRelay url="wss://testserver/ws"' in xml
    assert 'voice="21m00Tcm4TlvDq8ikWAM"' in xml
    assert 'interruptible="any"' in xml
    assert '<Parameter name="scenario" value="bank_otp" />' in xml
    assert '<Connect action="http://testserver/connect-action">' in xml


def test_twilio_signature_is_checked():
    settings = ready_settings(twilio_auth_token="secret-token")
    client = TestClient(create_app(settings, FakeLLM(), TwilioService(settings)))
    params = {"CallSid": "CA1", "From": "+639171234567"}

    assert client.post("/twiml", data=params).status_code == 403

    signature = RequestValidator("secret-token").compute_signature("http://testserver/twiml", params)
    response = client.post("/twiml", data=params, headers={"X-Twilio-Signature": signature})
    assert response.status_code == 200


def test_connect_action_says_sorry_when_the_session_failed():
    client = TestClient(create_app(ready_settings(), FakeLLM(), FakeTwilio()))
    failed = client.post("/connect-action", data={"SessionStatus": "failed", "ErrorCode": "39001"})
    assert "<Say>" in failed.text and "<Hangup/>" in failed.text
    ended = client.post("/connect-action", data={"SessionStatus": "ended"})
    assert "<Say>" not in ended.text and "<Hangup/>" in ended.text


def test_a_full_phone_call_over_the_websocket_ends_with_a_text_report():
    twilio = FakeTwilio()
    llm = FakeLLM(scammer=["Fine, I'll call someone else. [[END:resisted]]"], coach=["Well done!"])
    with TestClient(create_app(ready_settings(), llm, twilio)) as client:
        with client.websocket_connect("/ws") as ws:
            ws.send_json(
                {
                    "type": "setup",
                    "callSid": "CA1",
                    "from": "+639171234567",
                    "to": "+15550001111",
                    "direction": "inbound",
                    "customParameters": {"scenario": "grandchild"},
                }
            )
            assert ws.receive_json() == {"type": "text", "token": DISCLOSURE, "last": True}
            assert ws.receive_json()["type"] == "config"
            assert ws.receive_json()["last"] is True  # the scammer's opening line

            ws.send_json({"type": "prompt", "voicePrompt": "No, I'll call my grandson myself.", "last": True})
            seen = []
            while not (seen and seen[-1].get("token") == "" and len(seen) > 3 and "Well done" in "".join(
                m.get("token", "") for m in seen)):
                seen.append(ws.receive_json())
            assert any(m["type"] == "config" for m in seen)  # switched to the coach's voice

            # Hang up, and wait for the text in here: leaving this block also stops the server's
            # handler, which real servers don't do.
            ws.close()
            for _ in range(100):
                if twilio.sms:
                    break
                time.sleep(0.02)
    assert twilio.sms and twilio.sms[-1][0] == "+639171234567"
    assert "Lola Line report card" in twilio.sms[-1][1]
    assert "PASSED" in twilio.sms[-1][1]


async def test_the_report_card_is_sent_before_the_call_handler_returns():
    # Hosts like Vercel may stop whatever is still running once the handler returns.
    twilio = FakeTwilio(sms_delay=0.05)
    app = create_app(ready_settings(), FakeLLM(), twilio)
    call_socket = next(route.endpoint for route in app.routes if getattr(route, "path", "") == "/ws")
    setup = {"type": "setup", "callSid": "CA1", "from": "+639171234567", "customParameters": {"scenario": "grandchild"}}
    said = {"type": "prompt", "voicePrompt": "Who is this?", "last": True}

    await call_socket(FakeSocket([setup, said]))  # the person hangs up after saying one thing

    assert twilio.sms and "Lola Line report card" in twilio.sms[-1][1]


def test_practice_page_needs_the_passcode():
    client = TestClient(create_app(ready_settings(), FakeLLM(), FakeTwilio()))
    with client.websocket_connect("/ws-practice?passcode=wrong") as ws:
        assert ws.receive_json() == {"type": "error", "description": "Wrong passcode."}


def test_practice_page_call_and_report():
    llm = FakeLLM(scammer=["Thank you so much! [[END:fell]]"], coach=["Let's look at what happened."])
    client = TestClient(create_app(ready_settings(), llm, FakeTwilio()))
    with client.websocket_connect("/ws-practice?passcode=lola123") as ws:
        ws.send_json({"type": "setup", "callSid": "browser-1", "customParameters": {"scenario": "parcel"}})
        first = [ws.receive_json() for _ in range(4)]
        assert first[0]["token"] == DISCLOSURE
        assert {"type": "speaker", "speaker": "scammer"} in first
        ws.send_json({"type": "prompt", "voicePrompt": "Okay, I'll pay the fee.", "last": True})
        messages = []
        while "what happened" not in "".join(m.get("token", "") for m in messages):
            messages.append(ws.receive_json())
        assert {"type": "speaker", "speaker": "coach"} in messages
        ws.send_json({"type": "hangup"})
        while True:
            message = ws.receive_json()
            if message["type"] == "report":
                break
    report = message["report"]
    assert report["outcome"] == "fell"
    assert report["headline"].startswith("NOT YET")


def test_call_me_button():
    twilio = FakeTwilio()
    client = TestClient(create_app(ready_settings(), FakeLLM(), twilio))

    wrong = client.post("/api/call-me", json={"phone": "+639171234567", "passcode": "nope"})
    assert wrong.status_code == 403
    bad_number = client.post("/api/call-me", json={"phone": "0917 123 4567", "passcode": "lola123"})
    assert bad_number.status_code == 400

    ok = client.post(
        "/api/call-me", json={"phone": "+63 917 123 4567", "passcode": "lola123", "scenario": "bank_otp"}
    )
    assert ok.json() == {"ok": True}
    assert twilio.calls == [("+639171234567", "http://testserver/twiml?scenario=bank_otp")]

    again = client.post("/api/call-me", json={"phone": "+639171234567", "passcode": "lola123"})
    assert again.status_code == 429


async def test_call_me_calls_are_recorded_only_when_switched_on(monkeypatch):
    monkeypatch.delenv("RECORD_CALLS", raising=False)
    assert Settings.from_env().record_calls is False
    monkeypatch.setenv("RECORD_CALLS", "true")
    assert Settings.from_env().record_calls is True

    for record_calls in (False, True):
        service = TwilioService(ready_settings(record_calls=record_calls))
        made = []
        service.client = SimpleNamespace(
            calls=SimpleNamespace(create=lambda **options: made.append(options) or SimpleNamespace(sid="CA1"))
        )
        assert await service.place_call("+639171234567", "https://example.com/twiml") == "CA1"
        assert made[0]["record"] is record_calls
        assert made[0]["trim"] == "do-not-trim"


def test_call_me_is_off_until_twilio_is_set_up():
    client = TestClient(create_app(Settings(), FakeLLM(), FakeTwilio()))
    assert client.get("/api/info").json()["call_me"] is False
    response = client.post("/api/call-me", json={"phone": "+639171234567", "passcode": "x"})
    assert response.status_code == 503


def test_pages_load():
    client = TestClient(create_app(ready_settings(), FakeLLM(), FakeTwilio()))
    assert "Lola Line" in client.get("/").text
    assert "Practice by typing" in client.get("/practice").text
    assert client.get("/static/style.css").status_code == 200
    assert client.get("/health").json() == {"ok": True, "ai": True, "twilio": True, "max_call_seconds": 0}


def test_calls_on_vercel_get_a_five_minute_limit(monkeypatch):
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("MAX_CALL_SECONDS", raising=False)
    assert Settings.from_env().max_call_seconds == 0  # no limit elsewhere
    monkeypatch.setenv("VERCEL", "1")  # Vercel sets this on its servers
    assert Settings.from_env().max_call_seconds == 300
    monkeypatch.setenv("MAX_CALL_SECONDS", "240")
    assert Settings.from_env().max_call_seconds == 240


def test_call_websocket_needs_twilios_signature():
    settings = ready_settings(twilio_auth_token="secret-token")
    client = TestClient(create_app(settings, FakeLLM(), TwilioService(settings)))
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws") as ws:
            ws.receive_json()

    signature = RequestValidator("secret-token").compute_signature("wss://testserver/ws", {})
    with client.websocket_connect("/ws", headers={"X-Twilio-Signature": signature}) as ws:
        ws.send_json({"type": "setup", "callSid": "CA1", "from": "+639171234567", "customParameters": {}})
        assert ws.receive_json() == {"type": "text", "token": DISCLOSURE, "last": True}
