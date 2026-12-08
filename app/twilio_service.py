"""Talking to Twilio: checking that requests really come from Twilio, texts and outgoing calls."""

from __future__ import annotations

import asyncio
import logging

from .config import Settings

log = logging.getLogger("lola_line")


class TwilioService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.client = None
        self.validator = None
        if settings.twilio_ready:
            from twilio.rest import Client

            self.client = Client(settings.twilio_account_sid, settings.twilio_auth_token)
        if settings.twilio_auth_token:
            from twilio.request_validator import RequestValidator

            self.validator = RequestValidator(settings.twilio_auth_token)
        self._warned = False

    def is_from_twilio(self, url: str | list[str], params: dict, signature: str | None) -> bool:
        """Check the X-Twilio-Signature header, so strangers can't use the line.

        `url` can be a list of the ways the same address can be written; any match counts.
        """
        if not self.settings.validate_twilio_signature:
            return True
        if self.validator is None:
            if not self._warned:
                log.warning("TWILIO_AUTH_TOKEN is not set, so requests can't be checked. Add it to lock the line down.")
                self._warned = True
            return True
        urls = [url] if isinstance(url, str) else url
        if any(self.validator.validate(candidate, params, signature or "") for candidate in urls):
            return True
        log.warning(
            "Rejected a request with a bad or missing Twilio signature (checked %s). If PUBLIC_URL is wrong, fix it; "
            "to switch the check off while testing, set VALIDATE_TWILIO_SIGNATURE=false.",
            ", ".join(urls),
        )
        return False

    async def send_sms(self, to: str, body: str) -> bool:
        if self.client is None or not self.settings.twilio_phone_number:
            return False
        try:
            await asyncio.to_thread(
                self.client.messages.create, to=to, from_=self.settings.twilio_phone_number, body=body
            )
            return True
        except Exception as error:  # noqa: BLE001 - a failed text must never break the call
            log.warning("Could not send a text message: %s", error)
            return False

    async def place_call(self, to: str, twiml_url: str) -> str:
        """Make the line call someone (used by the 'Call me' button)."""
        if self.client is None or not self.settings.twilio_phone_number:
            raise RuntimeError("Twilio is not set up")
        call = await asyncio.to_thread(
            self.client.calls.create,
            to=to,
            from_=self.settings.twilio_phone_number,
            url=twiml_url,
            method="POST",
            record=self.settings.record_calls,  # only when RECORD_CALLS is on
            trim="do-not-trim",  # keeps the silence at the start, so the recording's timing matches the call's
        )
        return call.sid
