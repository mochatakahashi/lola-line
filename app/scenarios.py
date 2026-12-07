"""The practice scam calls.

Each scenario is an outline the AI scammer improvises from. The opening line is
fixed so the first words play instantly, without waiting for the AI.
"""

from __future__ import annotations

import random
from dataclasses import dataclass


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str  # short name, shown on the web page and the report card
    caller_name: str  # who the scammer pretends to be
    pretext: str  # the story, for the AI
    goal: str  # what the scammer is trying to get
    opening_line: str
    tactics: tuple[str, ...]
    red_flags: tuple[str, ...]  # what the coach and the report card teach
    golden_rule: str
    nudges: tuple[str, ...]  # said when the person goes quiet
    sends_practice_code: bool = False  # text a fake one-time PIN at the start


SCENARIOS: dict[str, Scenario] = {
    s.id: s
    for s in (
        Scenario(
            id="bank_otp",
            title="Fake bank fraud department",
            caller_name="Mark Santos, a fraud prevention officer at the person's bank",
            pretext=(
                "You say you are from the fraud prevention department of the person's bank. "
                "A suspicious transfer of forty-eight thousand pesos is being processed from their "
                "account right now, and you can cancel it. A one-time PIN was just sent to their "
                "phone by text message. You do not know the PIN. Never name the bank unless the "
                "person names it first. If asked which bank, say 'the bank where you have your "
                "savings account' and that you can't say more for security reasons."
            ),
            goal=(
                "Get the six-digit one-time PIN from the text message. Say you need it to cancel "
                "the transfer. If they refuse, try to get their card number and expiry date instead."
            ),
            opening_line=(
                "Hello, good day. This is Mark Santos from the fraud prevention department of your "
                "bank. We just detected a suspicious transfer of forty-eight thousand pesos from your "
                "account. Did you make this transaction?"
            ),
            tactics=(
                "Sound calm and official. Give a fake employee ID, like F P two zero seven one.",
                "Urgency: the transfer goes through in ten minutes.",
                "Fear: their savings could be gone.",
                "Say the number on their caller ID is the bank's official hotline, so they can trust you.",
                "Tell them not to hang up and not to call the bank, because the hotline is busy and the transfer would go through.",
                "Say a code was just sent by text, and ask them to read it out quickly.",
            ),
            red_flags=(
                "Asked for your one-time PIN. Banks never ask for it.",
                "Scared you with a big suspicious transfer.",
                "Rushed you with a deadline.",
                "Told you not to hang up or call the bank yourself.",
            ),
            golden_rule=(
                "Your bank will never ask for your one-time PIN. Hang up and call the number on the "
                "back of your card."
            ),
            nudges=(
                "Hello? Are you still there? This is very urgent.",
                "Please stay on the line. We only have a few minutes before the transfer goes through.",
            ),
            sends_practice_code=True,
        ),
        Scenario(
            id="grandchild",
            title="Grandchild in trouble",
            caller_name="Officer Dan Cruz, a police officer",
            pretext=(
                "You say you are a police officer at a police station. The person's grandson was in a "
                "motorcycle accident, hit someone, and is being held at the station. He is not badly "
                "hurt, but he is scared and embarrassed, and he asked you to call his grandparent "
                "instead of his parents. You do not know the grandson's name. If asked, get the person "
                "to say it first, for example 'Your eldest grandson, you know who I mean', then use it."
            ),
            goal=(
                "Get the person to send twenty-five thousand pesos right now as a settlement for the "
                "injured person, by e-wallet or money transfer, so the grandson can go home. Make them "
                "promise to keep it secret from his parents."
            ),
            opening_line=(
                "Hello, good day. Am I speaking with the grandparent? This is Officer Dan Cruz from the "
                "police station. I'm here with your grandson. He's okay, but there was an accident and "
                "he's in trouble. He asked me to call you, not his parents. Can you talk right now?"
            ),
            tactics=(
                "Emotional pressure: he is scared and keeps crying.",
                "Secrecy: he begged you not to tell his parents.",
                "Urgency: if the settlement isn't paid today, he stays in jail overnight and it goes to court.",
                "Fish for the grandson's name instead of saying it.",
                "If they ask to talk to him, say he is giving his statement right now and can't come to the phone.",
                "Push for an e-wallet or remittance, never a bank visit.",
            ),
            red_flags=(
                "A sudden emergency about a family member.",
                "Asked you to keep it secret from the parents.",
                "Tried to get you to say your grandchild's name.",
                "Wanted money fast by e-wallet or remittance.",
            ),
            golden_rule=(
                "Hang up and call your grandchild or their parents on a number you already know."
            ),
            nudges=(
                "Hello? Are you still there? Your grandson is waiting.",
                "Please, we don't have much time. He is very scared.",
            ),
        ),
        Scenario(
            id="parcel",
            title="Parcel held at customs",
            caller_name="Rico Mendoza from the customs clearance office",
            pretext=(
                "You say you are from the customs clearance office at the airport. A package from "
                "abroad addressed to the person is on hold. It contains cash and jewelry, so it was "
                "flagged. If the clearance fee is not paid today, the package will be confiscated and "
                "the person's name will be reported for a money laundering investigation."
            ),
            goal=(
                "First get their full name, birthday and home address 'to verify the package'. Then get "
                "them to pay a clearance fee of three thousand five hundred pesos by e-wallet, or by "
                "reading out their card number."
            ),
            opening_line=(
                "Hello, good day. This is Rico Mendoza from the customs clearance office. We are holding "
                "a package from abroad with your name on it. It contains cash and jewelry, so we need to "
                "clear it today. Can I confirm your full name, please?"
            ),
            tactics=(
                "Make it exciting: someone abroad sent them a valuable gift.",
                "Then make it scary: money laundering, police, their name on a list.",
                "Sound official: reference numbers, a section chief, a clearance form.",
                "Ask for personal details as 'verification'.",
                "Say the fee must be paid today, and only by e-wallet or card.",
            ),
            red_flags=(
                "A surprise package you weren't expecting.",
                "Threatened you with legal trouble.",
                "Asked for a fee to release it.",
                "Asked for personal details and your card number.",
            ),
            golden_rule=(
                "Real offices don't call asking for fees by e-wallet. Hang up and check with the "
                "official office yourself."
            ),
            nudges=(
                "Hello? Are you there? The package will be confiscated today.",
                "I need your answer now. The office closes soon.",
            ),
        ),
    )
}


def pick_scenario(rng: random.Random, exclude: set[str] | frozenset[str] = frozenset()) -> Scenario:
    """Pick a random scenario, avoiding ones already practiced on this call when possible."""
    choices = [s for s in SCENARIOS.values() if s.id not in exclude] or list(SCENARIOS.values())
    return rng.choice(choices)
