# pylint: disable=C0114,C0116
import threading
import time

from flash import askaloud, web


def imessage(to, text, extra=""):
    return (f"Send this iMessage?\nTo: {to}\n\n{text}{extra}",
            {"kind": "imessage", "text": text})


def test_a_text_is_said_the_way_a_person_would():
    assert askaloud.said(*imessage("Mom, +1 555 123 4567",
                                   "Also get eggs")) == (
        "The message to Mom is: \u201cAlso get eggs.\u201d Send it?")
    # nobody known by name, and a message with its own ending
    assert askaloud.said(*imessage("+15551234567", "On my way!")) == (
        "The message to +15551234567 is: \u201cOn my way!\u201d Send it?")
    # words in it that look like who it goes to are only words
    said = askaloud.said(*imessage("Sam", "Note\nTo: do list"))
    assert said.startswith("The message to Sam is: \u201cNote To: do list")


def test_an_attachment_is_said_too():
    question, draft = imessage("Mom, mom@example.com", "",
                               "\n\nAttachment: /Users/me/a.jpg")
    assert askaloud.said(question, draft) == "Send the attachment to Mom?"
    question, draft = imessage("Mom, mom@example.com", "Look",
                               "\n\nAttachment: /Users/me/a.jpg")
    assert "to Mom with an attachment is: \u201cLook.\u201d" in (
        askaloud.said(question, draft))


def test_an_email_is_said_by_who_and_what_about_and_cut_when_long():
    draft = {"kind": "email", "to": "Ann Lee <ann@example.com>, "
             "bo@example.com", "cc": "", "subject": "Friday",
             "body": "Hello Ann,\n\n" + "See you at the lake. " * 40}
    said = askaloud.said("Send this email?\nTo: x", draft)
    assert said.startswith("The email to Ann Lee and bo@example.com about "
                           "\u201cFriday\u201d says: \u201cHello Ann, See")
    assert said.endswith("and more on screen.\u201d Send it?")
    assert len(said) < 420
    many = dict(draft, to=", ".join(f"p{i}@example.com" for i in range(6)),
                cc="Cy <cy@example.com>")
    said = askaloud.said("Send this email?", many)
    assert "p0@example.com, p1@example.com and 4 more, copying Cy," in said


def test_anything_else_is_the_question_and_a_little_of_what():
    assert askaloud.said("Run this command?\nrm -rf build") == (
        "Flash asks: Run this command? rm -rf build.")
    assert askaloud.said("Print this?") == "Flash asks: Print this?"
    long = askaloud.said("Write this file?\n" + "word " * 200)
    assert long.endswith(f"{askaloud.ON_SCREEN}.") and len(long) < 240


def test_a_question_comes_with_what_is_said():
    """The page and a phone say the same words: Flash's."""

    session = web.Session()
    chat = session.new_chat()
    sent = []
    keep = session.emit
    session.emit = lambda chat, item: (sent.append(item), keep(chat, item))
    ask = session.answerer(chat)
    thread = threading.Thread(target=ask, args=("Run this command?\nls",),
                              daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not session.asks:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    entry = next(iter(session.asks.values()))
    assert session.answer(entry.id, "n")
    thread.join(5)
    asked = [item for item in sent if item.get("type") == "ask"]
    assert asked[0]["say"] == "Flash asks: Run this command? ls."


def test_email_voice_approval_includes_from_and_blind_copy():
    text = askaloud.said(
        "Send?",
        {
            "kind": "email",
            "account": "from@example.com",
            "to": "to@example.com",
            "bcc": "blind@example.com",
            "body": "Hi",
        },
    )
    assert "from from@example.com" in text
    assert "blind copying blind@example.com" in text
