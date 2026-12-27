"""A question Flash waits on, the way it is said out loud.

On screen a question comes with all of it: the command, the addresses, the
whole message. Said, it has to be taken in by ear, so a message is said the
way a person would ("The message to Mom is: “Also get eggs.” Send it?"), and
anything long is cut, with the rest left on screen. The page and the phone say
the same words: they come with the question ("say" on an "ask").
"""

from __future__ import annotations

import re
from typing import Optional

# Words of a message read out in full, and of a command or a file.
MESSAGE_CHARS = 280
DETAIL_CHARS = 160
ON_SCREEN = "and more on screen"


def _flat(text: object) -> str:
    return " ".join(str(text or "").split())


def _cut(text: str, most: int) -> str:
    """TEXT, or as many of its whole words as fit MOST."""

    if len(text) <= most:
        return text
    return f"{text[:most].rsplit(' ', 1)[0].rstrip(' ,;:.')}, {ON_SCREEN}"


def _ended(text: str) -> str:
    return text if re.search(r"[.!?\u2026]$", text) else f"{text}."


def _who(line: str) -> str:
    """The people in a To line by name, without their addresses."""

    people = []
    for part in re.split(r",\s*(?=[^,]*@)|;", line):
        name = _flat(re.sub(r"<[^>]*>", "", part)).strip(" \"'")
        people.append(name or _flat(part).strip(" <>"))
    people = [p for p in people if p]
    if len(people) > 3:
        return f"{', '.join(people[:2])} and {len(people) - 2} more"
    if len(people) > 1:
        return f"{', '.join(people[:-1])} and {people[-1]}"
    return people[0] if people else ""


def _line(question: str, name: str) -> str:
    found = re.search(rf"^{name}: *(.*)$", question, re.MULTILINE)
    return found.group(1) if found else ""


def said(question: str, draft: Optional[dict] = None) -> str:
    """QUESTION, with the DRAFT it offers if any, as Flash says it."""

    kind = str((draft or {}).get("kind") or "")
    if draft and kind == "imessage":
        # "Mom, +1 555 123 4567": the name is enough to know them by.
        to = _line(question, "To")
        name, _, handle = to.rpartition(", ")
        who = name if name and re.search(r"[\d@]", handle) else to
        words = _flat(draft.get("text"))
        extra = " with an attachment" if _line(question, "Attachment") else ""
        if not words:
            return f"Send the attachment to {who or 'them'}?"
        return (f"The message to {who or 'them'}{extra} is: "
                f"\u201c{_ended(_cut(words, MESSAGE_CHARS))}\u201d Send it?")
    if draft and kind == "email":
        who = _who(str(draft.get("to") or "")) or "them"
        copied = _who(str(draft.get("cc") or ""))
        blind = _who(str(draft.get("bcc") or ""))
        sender = _flat(draft.get("account"))
        subject = _flat(draft.get("subject"))
        body = _ended(_cut(_flat(draft.get("body")), MESSAGE_CHARS))
        return ("The email" + (f" from {sender}" if sender else "")
                + f" to {who}"
                + (f", copying {copied}," if copied else "")
                + (f", blind copying {blind}," if blind else "")
                + (f" about \u201c{subject}\u201d" if subject else "")
                + " says: "
                f"\u201c{body}\u201d Send it?")
    first, _, rest = str(question or "").partition("\n")
    first, detail = _flat(first), _cut(_flat(rest), DETAIL_CHARS)
    return f"Flash asks: {first}" + (f" {_ended(detail)}" if detail else "")
