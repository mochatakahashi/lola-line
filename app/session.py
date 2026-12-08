"""One practice call: the scam round, the coach, and what goes on the report card.

This speaks Twilio's ConversationRelay WebSocket protocol. Twilio sends `setup`,
`prompt` (what the person said), `interrupt`, `dtmf` and `error` messages. We send back
`text` (words to speak), `config` (to switch voices) and `end` (to finish the call).
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Awaitable, Callable, Coroutine

from .config import Settings
from .detect import SentenceSpacer, TagFilter, clean_for_speech, leaked_info, wants_coach
from .llm import LLM, Message
from .prompts import (
    COACH_INTRO,
    DISCLOSURE,
    DISCLOSURE_RECORDED,
    NOT_CONFIGURED,
    TIME_UP_GOODBYE,
    coach_system,
    scammer_system,
)
from .scenarios import SCENARIOS, Scenario, pick_scenario

log = logging.getLogger("lola_line")

Send = Callable[[dict], Awaitable[None]]
SmsSender = Callable[[str, str], Awaitable[bool]]

_PHONE_NUMBER = re.compile(r"\+[1-9]\d{6,14}")
_OUTCOMES = {"resisted", "fell", "stopped"}

FALLBACK_LINE = {
    "scammer": "Sorry, the line is bad. Can you hear me?",
    "coach": "Sorry, I lost you for a second. Could you say that again?",
}

# When a call has a time limit (settings.max_call_seconds), it wraps up by itself before the line is cut:
COACH_SECONDS = 90  # the practice scam stops this long before the limit, so the coach has time for feedback
GOODBYE_SECONDS = 40  # the coach says goodbye this long before the limit
REPORT_SECONDS = 10  # the call ends at least this long before the limit, leaving time for the report card
ANOTHER_ROUND_SECONDS = 60  # another practice scam is only offered if it would get this long


def is_phone_number(value: str | None) -> bool:
    return bool(value and _PHONE_NUMBER.fullmatch(value))


def speaking_seconds(text: str) -> float:
    """Rough time it takes to say `text` out loud."""
    return 0.6 + len(text.split()) / 2.6


class Phase(str, Enum):
    STARTING = "starting"
    SCAM = "scam"
    COACH = "coach"
    ENDED = "ended"


@dataclass
class Turn:
    speaker: str  # "caller", "scammer" or "coach"
    text: str
    interrupted: bool = False


@dataclass
class Round:
    scenario: Scenario
    turns: list[Turn] = field(default_factory=list)  # the practice scam
    debrief: list[Turn] = field(default_factory=list)  # the talk with the coach afterwards
    outcome: str | None = None  # resisted, fell, stopped, time_up or hung_up
    detail: str = ""
    coach_intro: str = ""
    practice_code: str | None = None

    @property
    def caller_turns(self) -> int:
        return sum(1 for turn in self.turns if turn.speaker == "caller")


@dataclass
class CallSummary:
    call_sid: str
    channel: str  # "phone" or "browser"
    caller_number: str | None
    rounds: list[Round]

    @property
    def caller_spoke(self) -> bool:
        return any(rnd.caller_turns for rnd in self.rounds)


async def _cancel(task: asyncio.Task | None) -> None:
    if task is None or task.done() or task is asyncio.current_task():
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:  # noqa: BLE001 - already logged by the task itself
        pass


class CallSession:
    def __init__(
        self,
        send: Send,
        llm: LLM | None,
        settings: Settings,
        *,
        channel: str = "phone",
        sms_sender: SmsSender | None = None,
        extra_events: bool = False,
        rng: random.Random | None = None,
    ) -> None:
        self._send_raw = send
        self.llm = llm
        self.settings = settings
        self.channel = channel
        self.sms_sender = sms_sender
        # Extra message types for the browser practice page. Never sent to Twilio.
        self.extra_events = extra_events
        self.rng = rng or random.Random()

        self.phase = Phase.STARTING
        self.call_sid = ""
        self.caller_number: str | None = None
        self.rounds: list[Round] = []
        self.voice = "coach"  # the call starts in the coach's voice (set in the TwiML)

        self._send_lock = asyncio.Lock()
        self._reply_task: asyncio.Task | None = None
        self._nudge_task: asyncio.Task | None = None
        self._clock_task: asyncio.Task | None = None
        self._background: set[asyncio.Task] = set()
        self._nudges_used = 0
        self._closed = False
        self._started_at = 0.0  # when the call connected (event loop time)
        self._talking_until = 0.0  # when everything sent so far will have been spoken

    @property
    def round(self) -> Round | None:
        return self.rounds[-1] if self.rounds else None

    # ------------------------------------------------------------------ incoming messages

    async def handle(self, message: dict) -> None:
        handlers = {
            "setup": self.on_setup,
            "prompt": self.on_prompt,
            "interrupt": self.on_interrupt,
            "dtmf": self.on_dtmf,
            "error": self.on_error,
        }
        handler = handlers.get(message.get("type", ""))
        if handler is not None:
            await handler(message)

    async def on_setup(self, message: dict) -> None:
        if self.phase is not Phase.STARTING:
            return  # a repeated setup (for example after a reconnect): keep going as we are
        self._started_at = self._now()
        self.call_sid = message.get("callSid", "")
        direction = (message.get("direction") or "inbound").lower()
        number = message.get("to") if direction.startswith("outbound") else message.get("from")
        self.caller_number = number if is_phone_number(number) else None
        log.info("Call %s started (%s, %s)", self.call_sid, self.channel, direction)

        if self.llm is None:
            await self._send_text(NOT_CONFIGURED)
            self.phase = Phase.ENDED
            self._spawn(self._end_call_after())
            return

        wanted = (message.get("customParameters") or {}).get("scenario", "")
        scenario = SCENARIOS.get(wanted) or pick_scenario(self.rng)
        if self.settings.max_call_seconds > 0:
            self._clock_task = self._task(self._watch_the_clock())
        # Twilio records only the calls the line makes ("Call me"), and only when RECORD_CALLS is on.
        recorded = self.settings.record_calls and direction.startswith("outbound")
        await self._send_text(DISCLOSURE_RECORDED if recorded else DISCLOSURE)
        await self._start_round(scenario)

    async def on_prompt(self, message: dict) -> None:
        if not message.get("last", True):
            return  # a partial transcript; wait for the full sentence
        text = (message.get("voicePrompt") or "").strip()
        if not text or self.phase not in (Phase.SCAM, Phase.COACH):
            return
        self._stop_nudges()
        await _cancel(self._reply_task)
        self._record("caller", text)

        if self.phase is Phase.COACH:
            self._start_reply(self._coach_reply())
            return

        rnd = self.round
        if wants_coach(text):
            await self._finish_round("stopped", "asked for the coach")
            return
        leak = leaked_info(text, rnd.practice_code)
        if leak:
            await self._finish_round("fell", leak)
            return
        self._start_reply(self._scammer_reply())

    async def on_interrupt(self, message: dict) -> None:
        """The person talked over the AI. Stop talking, and remember only what they heard."""
        heard = (message.get("utteranceUntilInterrupt") or "").strip()
        self._talking_until = self._now()  # the speech stopped where they cut in
        self._stop_nudges()
        await _cancel(self._reply_task)
        for turn in reversed(self._turns()):
            if turn.speaker != "caller":
                turn.text = heard
                turn.interrupted = True
                break

    async def on_dtmf(self, message: dict) -> None:
        if message.get("digit") in ("0", "*") and self.phase is Phase.SCAM:
            self._stop_nudges()
            await _cancel(self._reply_task)
            await self._finish_round("stopped", "pressed a key to pause")

    async def on_error(self, message: dict) -> None:
        log.warning("Twilio reported an error on call %s: %s", self.call_sid, message.get("description"))

    async def close(self) -> CallSummary:
        """The call is over (hung up or finished). Returns what happened, for the report card."""
        if not self._closed:
            self._closed = True
            self._stop_nudges()
            await _cancel(self._reply_task)
            await _cancel(self._clock_task)
            rnd = self.round
            if rnd is not None and rnd.outcome is None:
                rnd.outcome, rnd.detail = "hung_up", "hung up on the scammer"
            self.phase = Phase.ENDED
            log.info("Call %s ended", self.call_sid)
        return CallSummary(self.call_sid, self.channel, self.caller_number, list(self.rounds))

    # ------------------------------------------------------------------ the scam round

    async def _start_round(self, scenario: Scenario) -> None:
        rnd = Round(scenario=scenario)
        self.rounds.append(rnd)
        self.phase = Phase.SCAM
        self._nudges_used = 0
        log.info("Call %s: practice scam '%s'", self.call_sid, scenario.id)
        if scenario.sends_practice_code:
            rnd.practice_code = f"{self.rng.randint(0, 999_999):06d}"
            await self._send_practice_code(rnd.practice_code)
        await self._switch_voice("scammer")
        await self._send_text(scenario.opening_line)
        self._record("scammer", scenario.opening_line)
        self._schedule_nudge(scenario.opening_line)

    async def _scammer_reply(self) -> None:
        rnd = self.round
        system = scammer_system(rnd, self.settings.region_hint)
        text, tags = await self._stream("scammer", system, self._scam_messages(rnd))
        if tags.has("END"):
            outcome = tags.value("END")
            outcome = outcome if outcome in _OUTCOMES else "stopped"
            detail = "agreed to give the scammer what they wanted" if outcome == "fell" else ""
            await self._finish_round(outcome, detail)
        elif rnd.caller_turns >= self.settings.max_caller_turns:
            await self._finish_round("time_up")
        else:
            self._schedule_nudge(text)

    async def _finish_round(self, outcome: str, detail: str = "") -> None:
        """End the scam and hand the call to the coach."""
        rnd = self.round
        if rnd is None or rnd.outcome is not None or self.phase is not Phase.SCAM:
            return
        rnd.outcome, rnd.detail = outcome, detail
        self.phase = Phase.COACH
        self._stop_nudges()
        log.info("Call %s: round ended (%s)", self.call_sid, outcome)
        await self._switch_voice("coach")
        rnd.coach_intro = COACH_INTRO.get(outcome, COACH_INTRO["stopped"])
        await self._send_text(rnd.coach_intro)
        self._start_reply(self._coach_reply())

    def _scam_messages(self, rnd: Round) -> list[Message]:
        messages: list[Message] = []
        was_cut_off = False
        for turn in rnd.turns:
            if turn.speaker == "caller":
                prefix = "(cuts you off) " if was_cut_off else ""
                messages.append(Message("user", prefix + turn.text))
                was_cut_off = False
            else:
                if turn.text:
                    messages.append(Message("model", turn.text + ("..." if turn.interrupted else "")))
                was_cut_off = turn.interrupted
        return messages

    # ------------------------------------------------------------------ the coach

    async def _coach_reply(self) -> None:
        rnd = self.round
        another_round = self._time_for_another_round()
        system = coach_system(rnd, self.settings.region_hint, another_round)
        _, tags = await self._stream("coach", system, self._coach_messages(rnd), max_tokens=400)
        if tags.has("AGAIN") and another_round:
            practiced = {r.scenario.id for r in self.rounds}
            await self._start_round(pick_scenario(self.rng, exclude=practiced))
        elif tags.has("AGAIN"):
            await self._say_goodbye()  # no time left on this call for another practice scam
        elif tags.has("BYE"):
            self.phase = Phase.ENDED
            await self._end_call_after()

    def _coach_messages(self, rnd: Round) -> list[Message]:
        messages = [Message("user", "(The practice call just ended. Give your feedback now.)")]
        for turn in rnd.debrief:
            role = "user" if turn.speaker == "caller" else "model"
            messages.append(Message(role, turn.text + ("..." if turn.interrupted else "")))
        return messages

    async def _end_call_after(self) -> None:
        """Let everything already said finish playing, then end the call."""
        wait = max(0.0, self._talking_until - self._now()) + 0.5
        limit = self.settings.max_call_seconds
        if limit > 0:  # but end in time to send the report card
            wait = min(wait, max(0.0, limit - REPORT_SECONDS - self._elapsed()))
        await asyncio.sleep(wait * self.settings.speech_wait_scale)
        await self._send({"type": "end", "handoffData": json.dumps({"reason": "goodbye"})})

    # ------------------------------------------------------------------ the time limit

    async def _watch_the_clock(self) -> None:
        """Wrap the call up before the host's time limit cuts the line."""
        limit = self.settings.max_call_seconds
        await asyncio.sleep(max(0.0, limit - COACH_SECONDS - self._elapsed()))
        if self.phase is Phase.SCAM:
            await self._let_reply_finish()
            if self.phase is Phase.SCAM:
                await self._finish_round("time_up")
        await asyncio.sleep(max(0.0, limit - GOODBYE_SECONDS - self._elapsed()))
        if self.phase is not Phase.ENDED:
            await self._let_reply_finish()
            if self.phase is not Phase.ENDED:
                await self._say_goodbye()

    async def _let_reply_finish(self, timeout: float = 8.0) -> None:
        """Let the AI finish writing its reply (it writes much faster than it speaks).

        Stops waiting as soon as the call moves on, for example when that reply ends the round.
        """
        phase = self.phase
        give_up_at = self._now() + timeout
        while self.phase is phase and (task := self._reply_task) is not None and not task.done():
            left = give_up_at - self._now()
            if left <= 0:
                await _cancel(task)  # the AI is stuck: drop this reply
                return
            await asyncio.wait({task}, timeout=left)

    async def _say_goodbye(self) -> None:
        """Out of time: the coach says goodbye and ends the call before the line is cut."""
        self._stop_nudges()
        rnd = self.round
        if rnd is not None and rnd.outcome is None:
            rnd.outcome = "time_up"
        self.phase = Phase.ENDED
        await self._switch_voice("coach")
        await self._send_text(TIME_UP_GOODBYE)
        self._record("coach", TIME_UP_GOODBYE)
        await self._end_call_after()

    def _time_for_another_round(self) -> bool:
        """False when the call is too close to its time limit for another practice scam."""
        limit = self.settings.max_call_seconds
        return limit <= 0 or limit - COACH_SECONDS - self._elapsed() >= ANOTHER_ROUND_SECONDS

    # ------------------------------------------------------------------ talking

    async def _stream(
        self, speaker: str, system: str, messages: list[Message], *, max_tokens: int = 300
    ) -> tuple[str, TagFilter]:
        """Stream the AI's reply to the call as it is written, so speech starts sooner."""
        turn = self._record(speaker, "")
        tags = TagFilter()
        spacer = SentenceSpacer()
        started = self._now()
        spoken = False
        try:
            async for chunk in self.llm.stream(system, messages, max_tokens=max_tokens):
                words = spacer.feed(clean_for_speech(tags.feed(chunk)))
                if words:
                    await self._send({"type": "text", "token": words, "last": False})
                    turn.text += words
                    spoken = True
            rest = spacer.feed(clean_for_speech(tags.flush()))
            if rest:
                await self._send({"type": "text", "token": rest, "last": False})
                turn.text += rest
                spoken = True
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("The AI failed on call %s", self.call_sid)
        if not spoken and not tags.tags:
            # Nothing came back (an error, or the reply was blocked): say something natural.
            turn.text = FALLBACK_LINE[speaker]
            await self._send({"type": "text", "token": turn.text, "last": False})
            spoken = True
        if spoken:
            await self._send({"type": "text", "token": "", "last": True})
        turn.text = turn.text.strip()
        if spoken:
            self._will_say(turn.text, started)
        if self.settings.log_transcripts:
            log.info("%s: %s %s", speaker, turn.text, tags.tags or "")
        return turn.text, tags

    async def _send_text(self, text: str) -> None:
        await self._send({"type": "text", "token": text, "last": True})
        self._will_say(text)

    async def _switch_voice(self, who: str) -> None:
        if self.voice == who:
            return
        voice = self.settings.coach_voice if who == "coach" else self.settings.scammer_voice
        await self._send(
            {
                "type": "config",
                "language": {"code": self.settings.language, "ttsProvider": voice.provider, "voice": voice.voice},
            }
        )
        self.voice = who
        if self.extra_events:
            await self._send({"type": "speaker", "speaker": who})

    async def _send_practice_code(self, code: str) -> None:
        body = (
            f"Lola Line practice message: your one-time PIN is {code}. Never share this code with anyone. "
            "(Practice only, not from a real bank.)"
        )
        if self.extra_events:
            await self._send({"type": "sms", "body": body})
        elif self.sms_sender and self.caller_number:
            self._spawn(self.sms_sender(self.caller_number, body))

    async def _send(self, message: dict) -> None:
        if self._closed:
            return
        async with self._send_lock:
            try:
                await self._send_raw(message)
            except Exception:  # noqa: BLE001 - the connection is gone; the call is ending
                log.debug("Could not send %s on call %s", message.get("type"), self.call_sid)

    # ------------------------------------------------------------------ when the person goes quiet

    def _schedule_nudge(self, after_text: str) -> None:
        if self._nudge_task is not None and self._nudge_task is not asyncio.current_task():
            self._nudge_task.cancel()
        self._nudge_task = None
        rnd = self.round
        if self.phase is not Phase.SCAM or rnd is None or self._nudges_used >= len(rnd.scenario.nudges):
            return
        delay = speaking_seconds(after_text) * self.settings.speech_wait_scale + self.settings.nudge_after_seconds
        self._nudge_task = asyncio.create_task(self._nudge(delay))

    async def _nudge(self, delay: float) -> None:
        await asyncio.sleep(delay)
        rnd = self.round
        if self.phase is not Phase.SCAM or rnd is None or self._nudges_used >= len(rnd.scenario.nudges):
            return
        line = rnd.scenario.nudges[self._nudges_used]
        self._nudges_used += 1
        await self._send_text(line)
        self._record("scammer", line)
        self._schedule_nudge(line)

    def _stop_nudges(self) -> None:
        if self._nudge_task is not None and self._nudge_task is not asyncio.current_task():
            self._nudge_task.cancel()
        self._nudge_task = None

    # ------------------------------------------------------------------ bookkeeping

    def _turns(self) -> list[Turn]:
        rnd = self.round
        if rnd is None:
            return []
        return rnd.debrief if self.phase is Phase.COACH or rnd.outcome else rnd.turns

    def _record(self, speaker: str, text: str) -> Turn:
        turn = Turn(speaker, text)
        if self.round is not None:
            self._turns().append(turn)
        return turn

    def _now(self) -> float:
        return asyncio.get_running_loop().time()

    def _elapsed(self) -> float:
        """Seconds since the call connected."""
        return self._now() - self._started_at

    def _will_say(self, text: str, started: float | None = None) -> None:
        """Note when `text` will have been spoken. Speech plays in order, after whatever is still playing."""
        start = max(self._talking_until, self._now() if started is None else started)
        self._talking_until = start + speaking_seconds(text)

    def _start_reply(self, coro: Coroutine) -> None:
        previous = self._reply_task
        if previous is not None and not previous.done() and previous is not asyncio.current_task():
            previous.cancel()  # one reply at a time
        self._reply_task = self._task(coro)

    def _spawn(self, coro: Coroutine) -> None:
        task = self._task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def _task(self, coro: Coroutine) -> asyncio.Task:
        """Run `coro` as a task that logs unexpected errors."""
        task = asyncio.create_task(self._guarded(coro))
        # A task cancelled before it starts never runs `coro`: close it, or Python warns that it was never awaited.
        task.add_done_callback(lambda _: coro.close())
        return task

    async def _guarded(self, coro: Coroutine) -> None:
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Unexpected error on call %s", self.call_sid)
