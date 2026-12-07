"""The web server: Twilio webhooks, the call WebSocket, the 'Call me' button and the practice page.

Run it with:  uvicorn app.main:app --port 8080
"""

from __future__ import annotations

import hmac
import json
import logging
import re
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode
from xml.sax.saxutils import escape, quoteattr

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import Settings
from .llm import LLM, OpenAICompatibleLLM
from .report import build_report, format_sms
from .scenarios import SCENARIOS
from .session import CallSession, CallSummary, is_phone_number
from .twilio_service import TwilioService

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("lola_line")

STATIC = Path(__file__).parent / "static"


class CallMeRequest(BaseModel):
    phone: str
    passcode: str
    scenario: str = ""


def base_url(settings: Settings, connection: Request | WebSocket) -> str:
    """This server's public address, like https://lola-line.onrender.com."""
    if settings.public_url:
        return settings.public_url
    headers = connection.headers
    secure = connection.url.scheme in ("https", "wss")
    proto = (headers.get("x-forwarded-proto") or ("https" if secure else "http")).split(",")[0].strip()
    host = headers.get("x-forwarded-host") or headers.get("host") or connection.url.netloc
    return f"{proto}://{host}"


def websocket_url(base: str) -> str:
    return "wss://" + base.split("://", 1)[-1] + "/ws"


def conversation_relay_twiml(settings: Settings, ws_url: str, action_url: str, scenario_id: str = "") -> str:
    """The TwiML that connects a phone call to our WebSocket through ConversationRelay."""
    attributes = {
        "url": ws_url,
        "language": settings.language,
        # The call opens in the coach's voice; the app switches voices during the call.
        "ttsProvider": settings.coach_voice.provider,
        "voice": settings.coach_voice.voice,
        "transcriptionProvider": "Deepgram",
        "deepgramSmartFormat": "true",
        "interruptible": "any",
        "dtmfDetection": "true",
        "hints": "OTP,PIN,e-wallet,Lola,coach",
    }
    attribute_text = " ".join(f"{name}={quoteattr(value)}" for name, value in attributes.items())
    parameter = f'<Parameter name="scenario" value={quoteattr(scenario_id)} />' if scenario_id else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f"<Response><Connect action={quoteattr(action_url)}>"
        f"<ConversationRelay {attribute_text}>{parameter}</ConversationRelay>"
        "</Connect></Response>"
    )


def create_app(
    settings: Settings | None = None, llm: LLM | None = None, twilio: TwilioService | None = None
) -> FastAPI:
    settings = settings or Settings.from_env()
    if llm is None and settings.ai_api_key:
        llm = OpenAICompatibleLLM(
            settings.ai_api_key, settings.ai_model, settings.ai_base_url, settings.ai_reasoning_effort
        )
        log.info("AI: %s at %s", settings.ai_model, settings.ai_base_url)
    if llm is None:
        log.warning("AI_API_KEY is not set: calls will only explain that the line isn't ready.")
    twilio = twilio or TwilioService(settings)

    app = FastAPI(title="Lola Line", docs_url=None, redoc_url=None)
    app.state.settings, app.state.llm, app.state.twilio = settings, llm, twilio
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    last_call_at: dict[str, float] = {}

    async def send_report(summary: CallSummary) -> None:
        if not (settings.send_sms and summary.caller_number and summary.caller_spoke):
            return
        try:
            card = await build_report(llm, summary)
            if card:
                await twilio.send_sms(summary.caller_number, format_sms(card, settings.twilio_phone_number or None))
        except Exception:  # noqa: BLE001
            log.exception("Could not send the report card")

    async def twilio_params(request: Request) -> dict | None:
        """The request's form fields, or None if it didn't really come from Twilio."""
        params = {}
        if request.method == "POST":
            params = dict(parse_qsl((await request.body()).decode("utf-8", "replace"), keep_blank_values=True))
        url = base_url(settings, request) + request.url.path
        if request.url.query:
            url += "?" + request.url.query
        if not twilio.is_from_twilio(url, params, request.headers.get("x-twilio-signature")):
            return None
        return params

    @app.get("/health")
    async def health() -> dict:
        return {
            "ok": True,
            "ai": llm is not None,
            "twilio": settings.twilio_ready,
            "max_call_seconds": settings.max_call_seconds,  # 0: no limit (300 on Vercel)
        }

    @app.get("/")
    async def home() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/practice")
    async def practice_page() -> FileResponse:
        return FileResponse(STATIC / "practice.html")

    @app.get("/api/info")
    async def info() -> dict:
        return {
            "phone_number": settings.twilio_phone_number or None,
            "call_me": settings.call_me_ready,
            "practice": bool(llm is not None and settings.demo_passcode),
            "scenarios": [{"id": s.id, "title": s.title} for s in SCENARIOS.values()],
        }

    @app.api_route("/twiml", methods=["GET", "POST"])
    async def twiml(request: Request) -> Response:
        """Twilio asks this address what to do when a call starts."""
        if await twilio_params(request) is None:
            return PlainTextResponse("Forbidden", status_code=403)
        base = base_url(settings, request)
        scenario = request.query_params.get("scenario", "")
        scenario = scenario if scenario in SCENARIOS else ""
        xml = conversation_relay_twiml(settings, websocket_url(base), f"{base}/connect-action", scenario)
        return Response(xml, media_type="text/xml")

    @app.api_route("/connect-action", methods=["GET", "POST"])
    async def connect_action(request: Request) -> Response:
        """Twilio calls this when the AI conversation ends."""
        params = await twilio_params(request)
        if params is None:
            return PlainTextResponse("Forbidden", status_code=403)
        if params.get("SessionStatus") == "failed":
            log.warning("Call session failed: %s %s", params.get("ErrorCode"), params.get("ErrorMessage"))
            sorry = escape("Sorry, Lola Line is having trouble right now. Please try again later. Goodbye.")
            xml = f'<?xml version="1.0" encoding="UTF-8"?><Response><Say>{sorry}</Say><Hangup/></Response>'
        else:
            xml = '<?xml version="1.0" encoding="UTF-8"?><Response><Hangup/></Response>'
        return Response(xml, media_type="text/xml")

    @app.websocket("/ws")
    async def call_socket(websocket: WebSocket) -> None:
        """The live call: Twilio sends what the person says, we send back what to say."""
        url = websocket_url(base_url(settings, websocket))
        same_url_https = "https://" + url.split("://", 1)[-1]
        if not twilio.is_from_twilio([url, same_url_https], {}, websocket.headers.get("x-twilio-signature")):
            await websocket.close(code=1008)
            return
        await websocket.accept()

        async def send(message: dict) -> None:
            await websocket.send_text(json.dumps(message))

        session = CallSession(
            send,
            llm,
            settings,
            channel="phone",
            sms_sender=twilio.send_sms if settings.send_sms else None,
        )
        try:
            while True:
                raw = await websocket.receive_text()
                try:
                    message = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                await session.handle(message)
        except WebSocketDisconnect:
            pass
        finally:
            summary = await session.close()
            # Send the report card before this handler returns: hosts like Vercel may stop
            # whatever is still running after that.
            await send_report(summary)

    @app.websocket("/ws-practice")
    async def practice_socket(websocket: WebSocket) -> None:
        """The browser practice page: the same call, typed instead of spoken."""
        await websocket.accept()
        passcode = websocket.query_params.get("passcode", "")
        if not settings.demo_passcode or not hmac.compare_digest(
            passcode.encode(), settings.demo_passcode.encode()
        ):
            await websocket.send_text(json.dumps({"type": "error", "description": "Wrong passcode."}))
            await websocket.close(code=1008)
            return
        if llm is None:
            await websocket.send_text(
                json.dumps({"type": "error", "description": "The AI key (AI_API_KEY) is missing on the server."})
            )
            await websocket.close()
            return

        async def send(message: dict) -> None:
            await websocket.send_text(json.dumps(message))

        session = CallSession(send, llm, settings, channel="browser", extra_events=True)
        try:
            while True:
                raw = await websocket.receive_text()
                try:
                    message = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if message.get("type") == "hangup":
                    summary = await session.close()
                    card = await build_report(llm, summary)
                    await send({"type": "report", "report": card.to_dict() if card else None})
                    await websocket.close()
                    return
                await session.handle(message)
        except WebSocketDisconnect:
            pass
        finally:
            await session.close()

    @app.post("/api/call-me")
    async def call_me(body: CallMeRequest, request: Request) -> JSONResponse:
        """The 'Call me' button: the practice line calls your phone."""
        if not settings.call_me_ready:
            return JSONResponse({"ok": False, "error": "Calling isn't set up on this server yet."}, status_code=503)
        if not hmac.compare_digest(body.passcode.strip().encode(), settings.demo_passcode.encode()):
            return JSONResponse({"ok": False, "error": "Wrong passcode."}, status_code=403)
        phone = re.sub(r"[\s().-]", "", body.phone)
        if not is_phone_number(phone):
            return JSONResponse(
                {"ok": False, "error": "Enter your number with the country code, like +639171234567."},
                status_code=400,
            )
        now = time.monotonic()
        if now - last_call_at.get(phone, -1e9) < 60:
            return JSONResponse({"ok": False, "error": "Please wait a minute before calling again."}, status_code=429)
        last_call_at[phone] = now

        url = f"{base_url(settings, request)}/twiml"
        if body.scenario in SCENARIOS:
            url += "?" + urlencode({"scenario": body.scenario})
        try:
            await twilio.place_call(phone, url)
        except Exception as error:  # noqa: BLE001 - show the reason, it helps with setup problems
            log.warning("Could not place a call: %s", error)
            return JSONResponse({"ok": False, "error": f"Twilio couldn't place the call: {error}"[:300]}, status_code=502)
        return JSONResponse({"ok": True})

    return app


app = create_app()
