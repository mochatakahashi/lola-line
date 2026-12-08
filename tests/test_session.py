import asyncio
import random
import time

from app.config import Settings
from app.prompts import COACH_INTRO, DISCLOSURE, DISCLOSURE_RECORDED, NOT_CONFIGURED, TIME_UP_GOODBYE
from app.report import build_report, format_sms
from app.scenarios import SCENARIOS
from app.session import CallSession, Phase

from .fakes import FakeLLM

CALLER = "+639171234567"


def make_session(llm, **overrides):
    sent: list[dict] = []
    texts: list[tuple[str, str]] = []

    async def send(message):
        sent.append(message)

    async def sms(to, body):
        texts.append((to, body))
        return True

    settings = Settings(**{"nudge_after_seconds": 999, "speech_wait_scale": 0, **overrides})
    session = CallSession(send, llm, settings, sms_sender=sms, rng=random.Random(7))
    return session, sent, texts


async def settle(session, rounds=200):
    """Wait until the AI has finished replying (replies can chain, e.g. scammer -> coach)."""
    for _ in range(rounds):
        await asyncio.sleep(0.005)
        task = session._reply_task
        if (task is None or task.done()) and not session._background:
            await asyncio.sleep(0.005)
            task = session._reply_task
            if task is None or task.done():
                return


def setup_message(scenario="bank_otp"):
    return {
        "type": "setup",
        "callSid": "CA123",
        "from": CALLER,
        "to": "+15550001111",
        "direction": "inbound",
        "customParameters": {"scenario": scenario},
    }


def spoken(sent):
    return "".join(m["token"] for m in sent if m["type"] == "text")


async def test_call_starts_with_disclosure_then_scammer_voice():
    llm = FakeLLM()
    session, sent, texts = make_session(llm)
    await session.handle(setup_message("bank_otp"))
    await settle(session)

    assert sent[0] == {"type": "text", "token": DISCLOSURE, "last": True}
    config = next(m for m in sent if m["type"] == "config")
    assert config["language"]["voice"] == session.settings.scammer_voice.voice
    assert sent[-1] == {"type": "text", "token": SCENARIOS["bank_otp"].opening_line, "last": True}
    # The bank scenario texts a pretend one-time PIN to the caller.
    code = session.round.practice_code
    assert texts and texts[0][0] == CALLER and code in texts[0][1]
    assert session.phase is Phase.SCAM


async def test_a_recorded_call_says_so_at_the_start():
    for record_calls, direction, disclosure in (
        (True, "outbound-api", DISCLOSURE_RECORDED),
        (True, "inbound", DISCLOSURE),  # only calls the line makes ("Call me") are recorded
        (False, "outbound-api", DISCLOSURE),
    ):
        session, sent, _ = make_session(FakeLLM(), record_calls=record_calls)
        await session.handle({**setup_message(), "direction": direction})
        await settle(session)
        assert sent[0] == {"type": "text", "token": disclosure, "last": True}
        await session.close()


async def test_resisting_hands_over_to_the_coach_and_goodbye_ends_the_call():
    llm = FakeLLM(
        scammer=["Fine. Your account will be frozen then. [[END:resisted]]"],
        coach=["You did really well. Want to try another?", "Take care, and see you next time! [[BYE]]"],
    )
    session, sent, _ = make_session(llm)
    await session.handle(setup_message("grandchild"))
    await session.handle({"type": "prompt", "voicePrompt": "No. I will call my son myself.", "last": True})
    await settle(session)

    assert "[[" not in spoken(sent)
    assert "Fine. Your account will be frozen then." in spoken(sent)
    assert session.round.outcome == "resisted"
    assert session.phase is Phase.COACH
    configs = [m for m in sent if m["type"] == "config"]
    assert configs[-1]["language"]["voice"] == session.settings.coach_voice.voice
    assert {"type": "text", "token": COACH_INTRO["resisted"], "last": True} in sent
    assert "You did really well." in spoken(sent)

    await session.handle({"type": "prompt", "voicePrompt": "I'm done for today, thank you.", "last": True})
    await settle(session)
    assert sent[-1]["type"] == "end"
    assert session.phase is Phase.ENDED


async def test_reading_out_the_pin_stops_the_scam_immediately():
    llm = FakeLLM(coach=["Let's talk about what happened."])
    session, sent, _ = make_session(llm)
    await session.handle(setup_message("bank_otp"))
    code = session.round.practice_code
    await session.handle({"type": "prompt", "voicePrompt": "Okay, it's " + " ".join(code), "last": True})
    await settle(session)

    assert session.round.outcome == "fell"
    assert session.round.detail == "read out the one-time PIN"
    assert llm.kinds() == ["coach"]  # the scammer never got to answer
    assert {"type": "text", "token": COACH_INTRO["fell"], "last": True} in sent


async def test_sentences_stuck_together_get_their_space_back():
    # gpt-oss sometimes writes a reply in parts that arrive with no space between them.
    llm = FakeLLM(scammer=["Please hold.I need the PIN now.Read it to me, please."], chunk=3)
    session, sent, _ = make_session(llm)
    await session.handle(setup_message("bank_otp"))
    await session.handle({"type": "prompt", "voicePrompt": "Who is this?", "last": True})
    await settle(session)

    fixed = "Please hold. I need the PIN now. Read it to me, please."
    assert fixed in spoken(sent)
    assert session.round.turns[-1].text == fixed


async def test_saying_coach_pauses_the_practice():
    llm = FakeLLM(coach=["No problem, let's talk."])
    session, _, _ = make_session(llm)
    await session.handle(setup_message("parcel"))
    await session.handle({"type": "prompt", "voicePrompt": "Coach, I need help", "last": True})
    await settle(session)
    assert session.round.outcome == "stopped"


async def test_interruption_stops_speech_and_keeps_only_what_was_heard():
    llm = FakeLLM(
        scammer=["Ma'am, please listen to me very carefully, your money is in danger right now.", "Don't hang up!"],
        delay=0.02,
    )
    session, sent, _ = make_session(llm)
    await session.handle(setup_message("bank_otp"))
    await session.handle({"type": "prompt", "voicePrompt": "Who is this?", "last": True})
    while not any(m["type"] == "text" and m.get("last") is False for m in sent):
        await asyncio.sleep(0.005)

    count_before = len(sent)
    await session.handle({"type": "interrupt", "utteranceUntilInterrupt": "Ma'am, please", "durationUntilInterruptMs": 900})
    await asyncio.sleep(0.1)
    assert len(sent) == count_before  # nothing more is said after the interruption
    scammer_turn = session.round.turns[-1]
    assert scammer_turn.text == "Ma'am, please" and scammer_turn.interrupted

    await session.handle({"type": "prompt", "voicePrompt": "I don't believe you.", "last": True})
    await settle(session)
    _, _, messages = llm.calls[-1]
    assert messages[-2].text == "Ma'am, please..."
    assert messages[-1].text == "(cuts you off) I don't believe you."


async def test_partial_prompts_are_ignored():
    llm = FakeLLM()
    session, _, _ = make_session(llm)
    await session.handle(setup_message())
    await session.handle({"type": "prompt", "voicePrompt": "Who is", "last": False})
    await settle(session)
    assert llm.calls == []


async def test_quiet_caller_gets_nudged_twice_at_most():
    llm = FakeLLM()
    session, sent, _ = make_session(llm, nudge_after_seconds=0.01)
    await session.handle(setup_message("parcel"))
    await asyncio.sleep(0.2)
    nudges = [m["token"] for m in sent if m["type"] == "text" and m["token"] in SCENARIOS["parcel"].nudges]
    assert nudges == list(SCENARIOS["parcel"].nudges)


async def test_another_round_uses_a_different_scam():
    llm = FakeLLM(
        scammer=["Fine, goodbye. [[END:resisted]]"],
        coach=["Great job! Want another?", "Here comes another one! [[AGAIN]]"],
    )
    session, sent, _ = make_session(llm)
    await session.handle(setup_message("grandchild"))
    await session.handle({"type": "prompt", "voicePrompt": "No, this is a scam.", "last": True})
    await settle(session)
    await session.handle({"type": "prompt", "voicePrompt": "Yes, another one please.", "last": True})
    await settle(session)

    assert len(session.rounds) == 2
    assert session.rounds[1].scenario.id != "grandchild"
    assert session.phase is Phase.SCAM
    assert sent[-1]["token"] == session.rounds[1].scenario.opening_line
    assert [m for m in sent if m["type"] == "config"][-1]["language"]["voice"] == session.settings.scammer_voice.voice


async def test_a_time_limit_wraps_the_call_up_before_the_line_is_cut(monkeypatch):
    # On Vercel every call is cut off after 5 minutes. Here the limit is 0.6 seconds: the scam
    # stops 0.5 seconds before it, and the coach says goodbye 0.3 seconds before it.
    monkeypatch.setattr("app.session.COACH_SECONDS", 0.5)
    monkeypatch.setattr("app.session.GOODBYE_SECONDS", 0.3)
    llm = FakeLLM(scammer=["Sir, this is urgent."], coach=["You kept your PIN safe. Any questions?"])
    session, sent, _ = make_session(llm, max_call_seconds=0.6)
    started = time.monotonic()
    await session.handle(setup_message("bank_otp"))
    await session.handle({"type": "prompt", "voicePrompt": "Who is calling?", "last": True})
    while sent[-1]["type"] != "end" and time.monotonic() - started < 2:
        await asyncio.sleep(0.01)

    assert sent[-1]["type"] == "end"
    assert time.monotonic() - started < 0.6  # before the line would be cut
    assert session.round.outcome == "time_up"
    assert {"type": "text", "token": COACH_INTRO["time_up"], "last": True} in sent
    coach_prompt = next(system for kind, system, _ in llm.calls if kind == "coach")
    assert "This call is almost over" in coach_prompt and "[[AGAIN]]" not in coach_prompt
    assert sent[-2] == {"type": "text", "token": TIME_UP_GOODBYE, "last": True}
    assert session.phase is Phase.ENDED


async def test_no_new_practice_scam_when_the_call_is_almost_out_of_time():
    llm = FakeLLM(
        scammer=["Fine, goodbye. [[END:resisted]]"],
        coach=["Great job! Any questions?", "Here comes another one! [[AGAIN]]"],
    )
    # With a 100-second limit the practice scam has to stop 10 seconds in: too soon for another one.
    session, sent, _ = make_session(llm, max_call_seconds=100)
    await session.handle(setup_message("grandchild"))
    await session.handle({"type": "prompt", "voicePrompt": "No, this is a scam.", "last": True})
    await settle(session)
    await session.handle({"type": "prompt", "voicePrompt": "Can I try another one?", "last": True})
    await settle(session)

    assert len(session.rounds) == 1
    assert session.round.outcome == "resisted"
    assert sent[-2] == {"type": "text", "token": TIME_UP_GOODBYE, "last": True}
    assert sent[-1]["type"] == "end"
    assert session.phase is Phase.ENDED
    await session.close()  # stops the clock


async def test_ai_failure_says_a_natural_line_instead_of_going_silent():
    llm = FakeLLM(fail=True)
    session, sent, _ = make_session(llm)
    await session.handle(setup_message())
    await session.handle({"type": "prompt", "voicePrompt": "Hello?", "last": True})
    await settle(session)
    assert "Sorry, the line is bad. Can you hear me?" in spoken(sent)
    assert sent[-1] == {"type": "text", "token": "", "last": True}


async def test_missing_ai_key_explains_and_hangs_up():
    session, sent, _ = make_session(None)
    await session.handle(setup_message())
    await asyncio.sleep(0.05)
    assert sent[0]["token"] == NOT_CONFIGURED
    assert sent[-1]["type"] == "end"


async def test_hanging_up_counts_as_a_pass_on_the_report_card():
    llm = FakeLLM(scammer=["Please, it's urgent, read me the code."])
    session, _, _ = make_session(llm)
    await session.handle(setup_message("bank_otp"))
    await session.handle({"type": "prompt", "voicePrompt": "Hmm, which bank is this?", "last": True})
    await settle(session)
    summary = await session.close()

    assert summary.rounds[0].outcome == "hung_up"
    card = await build_report(llm, summary)
    assert card.headline.startswith("PASSED")
    sms = format_sms(card, "+15550001111")
    assert sms.startswith("Lola Line report card")
    assert "Practice again anytime: +15550001111" in sms


async def test_report_card_never_contains_the_leaked_code():
    llm = FakeLLM(
        coach=["Let's talk."],
        report={"spotted": [], "missed": ["Read out 4 8 2 9 1 3 to him"], "tip": "Never share 482913."},
    )
    session, _, _ = make_session(llm)
    await session.handle(setup_message("bank_otp"))
    await session.handle({"type": "prompt", "voicePrompt": "It's 4 8 2 9 1 3", "last": True})
    await settle(session)
    card = await build_report(llm, await session.close())
    text = format_sms(card)
    assert "4 8 2 9" not in text and "482913" not in text
    assert card.headline.startswith("NOT YET")
