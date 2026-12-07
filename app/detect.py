"""Small text helpers: spotting leaked codes, control tags and the 'coach' keyword, and tidying the AI's text."""

from __future__ import annotations

import re

NUMBER_WORDS = {
    "zero": "0",
    "oh": "0",
    "o": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
}
_TOKEN = re.compile(r"\d+|[a-z]+")

# Money amounts and similar numbers that are not codes: "48,500", "3500 pesos", "10 minutes".
_AMOUNT = re.compile(
    r"\d{1,3}(?:,\d{3})+(?:\.\d+)?"
    r"|\d+(?:\.\d+)?\s*(?:pesos?|php|dollars?|usd|percent|years?|minutes?|hours?|days?)\b",
    re.IGNORECASE,
)

_GIVING_INFO = re.compile(
    r"\b(?:the|my) (?:code|otp|one[- ]time pin|pin|password|card number|cvv) is\b"
    r"|\bmy card number\b",
    re.IGNORECASE,
)

_COACH = re.compile(
    r"\bcoach\b|\b(?:pause|stop|end) (?:the |this )?(?:practice|training|simulation)\b",
    re.IGNORECASE,
)

_TAG = re.compile(r"\[\[\s*([A-Za-z_]+)\s*(?::\s*([A-Za-z_]+)\s*)?\]\]")
_PARTIAL_TAG = re.compile(r"\[(?:\[\s*[A-Za-z_]*\s*(?::\s*[A-Za-z_]*\s*)?\]?)?")


def digit_runs(text: str) -> list[str]:
    """Runs of written or spoken digits: 'four eight 2, 9' -> ['4829']."""
    runs: list[str] = []
    current = ""
    for token in _TOKEN.findall(text.lower()):
        if token.isdigit():
            current += token
        elif token in NUMBER_WORDS and (token not in ("oh", "o") or current):
            current += NUMBER_WORDS[token]
        else:
            if current:
                runs.append(current)
            current = ""
    if current:
        runs.append(current)
    return runs


def leaked_info(text: str, practice_code: str | None = None) -> str | None:
    """If the person just gave away a code or card details, say what they gave. Otherwise None."""
    runs = digit_runs(_AMOUNT.sub(" ", text))
    if practice_code:
        joined = "".join(runs)
        for start in range(len(practice_code) - 3):
            if practice_code[start : start + 4] in joined:
                return "read out the one-time PIN"
    if any(len(run) >= 6 for run in runs):
        return "read out a code or number"
    if _GIVING_INFO.search(text):
        return "started giving a code or card details"
    return None


def wants_coach(text: str) -> bool:
    """True when the person asks to pause the practice and talk to the coach."""
    return bool(_COACH.search(text))


def hide_numbers(text: str) -> str:
    """Hide long digit sequences, so leaked codes never end up in a report card."""
    return re.sub(r"\d[\d\s-]{2,}\d", "[number hidden]", text)


def clean_for_speech(text: str) -> str:
    """Drop markdown symbols that sound odd when spoken."""
    return text.replace("*", "").replace("#", "")


def _ends_sentence(text: str) -> bool:
    """True when `text` ends with . ! or ?, except a one-letter abbreviation like the "U." in "U.S."."""
    if not text or text[-1] not in ".!?":
        return False
    letter, before = text[-2:-1], text[-3:-2]
    return not (text[-1] == "." and letter.isalpha() and not before.isalpha())


class SentenceSpacer:
    """Puts back the space between sentences that arrive stuck together, like "now.The PIN".

    gpt-oss sometimes writes its reply in two or three parts, and they come back joined with no
    space between them. The text arrives in small pieces ("now." + "The"), so the end of the last
    piece is remembered.
    """

    def __init__(self) -> None:
        self._tail = ""  # the last few characters passed on

    def feed(self, text: str) -> str:
        out = []
        tail = self._tail
        for char in text:
            if char.isupper() and _ends_sentence(tail):
                out.append(" ")
                tail += " "
            out.append(char)
            tail = (tail + char)[-3:]
        self._tail = tail
        return "".join(out)


class TagFilter:
    """Removes control tags like [[END:fell]] from streamed text, and remembers them.

    Tags can arrive split across chunks ("[[EN" + "D:fell]]"), so anything that might be
    the start of a tag is held back until it is clearly a tag or clearly normal text.
    """

    def __init__(self) -> None:
        self._buffer = ""
        self.tags: list[tuple[str, str]] = []

    def feed(self, chunk: str) -> str:
        self._buffer += chunk
        out = ""
        while self._buffer:
            start = self._buffer.find("[")
            if start == -1:
                out += self._buffer
                self._buffer = ""
                break
            out += self._buffer[:start]
            self._buffer = self._buffer[start:]
            match = _TAG.match(self._buffer)
            if match:
                self.tags.append((match.group(1).upper(), (match.group(2) or "").lower()))
                self._buffer = self._buffer[match.end() :]
                continue
            if len(self._buffer) < 40 and _PARTIAL_TAG.fullmatch(self._buffer):
                break  # might still become a tag; wait for more text
            out += self._buffer[0]
            self._buffer = self._buffer[1:]
        return out

    def flush(self) -> str:
        rest, self._buffer = self._buffer, ""
        if _PARTIAL_TAG.fullmatch(rest):
            return ""  # an unfinished tag at the very end: drop it
        return rest

    def has(self, name: str) -> bool:
        return any(tag == name for tag, _ in self.tags)

    def value(self, name: str) -> str | None:
        for tag, value in self.tags:
            if tag == name:
                return value
        return None
