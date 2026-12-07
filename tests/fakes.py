"""Stand-ins for the AI and Twilio, so tests run offline and for free."""

from __future__ import annotations

import asyncio


class FakeLLM:
    def __init__(self, scammer=(), coach=(), report=None, delay=0.0, chunk=7, fail=False):
        self.replies = {"scammer": list(scammer), "coach": list(coach)}
        self.report = report if report is not None else {
            "spotted": ["Asked for the PIN"],
            "missed": [],
            "tip": "Hang up and call your bank yourself.",
        }
        self.delay = delay
        self.chunk = chunk
        self.fail = fail
        self.calls: list[tuple[str, str, object]] = []

    async def stream(self, system, messages, *, max_tokens=300, temperature=0.9):
        kind = "coach" if system.startswith("You are the friendly coach") else "scammer"
        self.calls.append((kind, system, list(messages)))
        if self.fail:
            raise RuntimeError("the AI is down")
        text = self.replies[kind].pop(0) if self.replies[kind] else "Okay."
        for start in range(0, len(text), self.chunk):
            if self.delay:
                await asyncio.sleep(self.delay)
            yield text[start : start + self.chunk]

    async def complete_json(self, system, prompt):
        self.calls.append(("report", system, prompt))
        return dict(self.report)

    def kinds(self):
        return [kind for kind, _, _ in self.calls]


class FakeTwilio:
    def __init__(self):
        self.sms: list[tuple[str, str]] = []
        self.calls: list[tuple[str, str]] = []

    def is_from_twilio(self, url, params, signature):
        return True

    async def send_sms(self, to, body):
        self.sms.append((to, body))
        return True

    async def place_call(self, to, twiml_url):
        self.calls.append((to, twiml_url))
        return "CA0000"
