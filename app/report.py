"""The report card: a short summary sent by text message (or shown on the practice page)."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass

from .detect import hide_numbers
from .llm import LLM
from .prompts import REPORT_SYSTEM, report_prompt
from .session import CallSummary, Round

log = logging.getLogger("lola_line")

HEADLINES = {
    "resisted": "PASSED. You said no, and the scammer gave up.",
    "hung_up": "PASSED. You hung up. That's the safest move.",
    "time_up": "PASSED. You didn't give in.",
    "fell": "NOT YET. The scammer got what they wanted this time.",
    "stopped": "PAUSED. You stopped the practice early.",
}
PASSED = {"resisted", "hung_up", "time_up"}


@dataclass
class ReportCard:
    scenario: str
    outcome: str
    headline: str
    spotted: list[str]
    missed: list[str]
    tip: str
    rounds_played: int = 1
    rounds_passed: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


def _clean_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    items = [hide_numbers(str(item)).strip()[:60] for item in value if str(item).strip()]
    return items[:2]


async def build_report(llm: LLM | None, summary: CallSummary) -> ReportCard | None:
    """Report on the last practice round of the call. None if nothing was practiced."""
    rounds = [r for r in summary.rounds if r.outcome]
    if not rounds:
        return None
    rnd: Round = rounds[-1]
    outcome = rnd.outcome or "stopped"
    card = ReportCard(
        scenario=rnd.scenario.title,
        outcome=outcome,
        headline=HEADLINES.get(outcome, HEADLINES["stopped"]),
        spotted=[],
        missed=[],
        tip=rnd.scenario.golden_rule,
        rounds_played=len(rounds),
        rounds_passed=sum(1 for r in rounds if r.outcome in PASSED),
    )
    if llm is not None and rnd.caller_turns:
        try:
            data = await asyncio.wait_for(llm.complete_json(REPORT_SYSTEM, report_prompt(rnd)), timeout=25)
        except Exception:  # noqa: BLE001 - the report still works without the AI's notes
            log.warning("Report card: the AI notes failed; sending the basic report")
            data = {}
        card.spotted = _clean_list(data.get("spotted"))
        card.missed = _clean_list(data.get("missed"))
        tip = hide_numbers(str(data.get("tip") or "")).strip()
        if tip:
            card.tip = tip[:160]
    if not card.missed and outcome == "fell":
        card.missed = [rnd.scenario.red_flags[0]]
    return card


def format_sms(card: ReportCard, practice_number: str | None = None) -> str:
    lines = [
        "Lola Line report card",
        f"Practice: {card.scenario}",
        f"Result: {card.headline}",
    ]
    if card.spotted:
        lines.append("You spotted: " + "; ".join(card.spotted))
    if card.missed:
        lines.append("Watch out for: " + "; ".join(card.missed))
    lines.append("Tip: " + card.tip)
    if card.rounds_played > 1:
        lines.append(f"Today: {card.rounds_passed} of {card.rounds_played} practice calls passed.")
    if practice_number:
        lines.append(f"Practice again anytime: {practice_number}")
    return "\n".join(lines)[:700]
