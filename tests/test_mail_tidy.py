# pylint: disable=C0114,C0115,C0116

"""Email previews read as the message: links named by their words, no
tracking, no boilerplate footer, and the paragraphs the sender meant."""

import re
from email.message import EmailMessage

from flash import briefing, mail

# A newsletter's plain text, written in markdown, as some senders do.
NEWSLETTER = (
    "Plus, new puzzles.\n\n"
    "[View in browser](https://nl.example-news.com/f/a/AbC~~/AAAA~/RgRn"
    "?utm_source=nl&utm_campaign=games)|[example-news.com]"
    "(https://nl.example-news.com/f/a/XyZ~~/BBBB~/RgRo)\n\n"
    "December 9, 2026\n\n"
    "This week players solved the grid in record time, and the editors "
    "picked a new theme for next week.\n"
    "Read [the full column](https://www.example-news.com/games/column"
    "?id=7&utm_medium=email&fbclid=abc) for the answers.\n\n"
    "You received this email because you signed up for Gameplay.\n"
    "[Unsubscribe](https://nl.example-news.com/unsub) | "
    "[Manage preferences](https://nl.example-news.com/prefs)\n"
    "Example News Company, 100 Main Street, New York, NY 10001")

# A notification's plain text: links in angle brackets, a row of the
# sender's own pages, then why it was sent and its street address.
NOTICE = (
    "You have a new voicemail from (555) 010-0199.\n"
    "Play message <https://accounts.example.com/chooser?Email=someone%40"
    "example.org&continue=https://voice.example.com/voicemail?itemId%3D"
    "c.FAKE123>\n"
    "YOUR ACCOUNT <https://voice.example.com>\n"
    "HELP CENTER <https://support.example.com/voice#topic=12345>\n"
    "HELP FORUM <https://forums.example.com/forum/#!forum/voice>\n"
    "This email was sent to you because you indicated that you'd like to "
    "receive email notifications for voicemail. If you don't want to "
    "receive such emails in the future, please update your email "
    "notification settings <https://voice.example.com/settings#voicemail>."
    "\nExample LLC 1 Sample Pkwy Mountain View CA 94000 USA")


def _shown(text: str) -> str:
    """TEXT as a reader sees it: each link its name."""
    return re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)


def _links(text: str) -> list[tuple[str, str]]:
    return re.findall(r"\[([^\]]*)\]\((https?://[^)\s]+)\)", text)


def test_a_newsletter_reads_without_its_markup_or_masthead():
    shown = mail.preview(NEWSLETTER)
    assert shown.startswith("Plus, new puzzles.")
    assert "View in browser" not in shown
    # Every link is whole markdown, never a link inside a link's address.
    assert "](" not in _shown(shown) and "[" not in _shown(shown)
    assert ("the full column",
            "https://www.example-news.com/games/column?id=7") in \
        _links(shown)
    assert "utm_" not in shown and "fbclid" not in shown
    assert "December 9, 2026" in shown


def test_a_newsletter_loses_its_footer():
    shown = mail.preview(NEWSLETTER)
    assert shown.rstrip("…").endswith("for the answers.")
    for gone in ("received this email", "Unsubscribe", "Manage",
                 "Main Street"):
        assert gone not in shown


def test_a_notification_names_its_links_and_drops_the_boilerplate():
    shown = mail.preview(NOTICE)
    assert "<http" not in shown and "http" not in _shown(shown)
    assert any(label == "Play message" for label, _ in _links(shown))
    for gone in ("Your account", "Help center", "Help forum",
                 "This email was sent", "settings", "Sample Pkwy"):
        assert gone not in shown


def test_a_notification_keeps_its_lines_apart():
    shown = mail.preview(NOTICE)
    # Short lines the sender set apart read as their own paragraphs.
    assert "0199.\n\n[Play message]" in shown


def test_a_notification_run_together_on_one_line_still_reads():
    # Some mail comes with its line breaks gone.
    shown = mail.preview(" ".join(NOTICE.split()))
    assert "<http" not in shown and "http" not in _shown(shown)
    assert "This email was sent" not in shown and "Pkwy" not in shown
    assert "Help forum" not in shown
    assert "voicemail from (555) 010-0199" in shown


def test_a_bare_link_is_named_by_its_site_and_keeps_its_full_stop():
    shown = mail.preview("The report is at https://reports.example.com/q4"
                         "?utm_source=mail&id=3.")
    assert shown == ("The report is at [reports.example.com]"
                     "(https://reports.example.com/q4?id=3).")


def test_a_link_written_as_its_address_is_named_by_its_site():
    shown = mail.preview("See [https://example.org/a/b](https://example.org"
                         "/a/b) today.")
    assert shown == "See [example.org](https://example.org/a/b) today."


def test_a_personal_message_keeps_its_words_and_lines():
    text = "Hi Sam,\nAre we still on for lunch?\nSee you,\nAlex"
    assert mail.preview(text) == \
        "Hi Sam,\n\nAre we still on for lunch?\n\nSee you,\n\nAlex"


def test_wrapped_prose_still_reads_as_one_paragraph():
    text = ("This is a long line of a plain text message that wraps at\n"
            "seventy characters or so, as many mail apps still do today.")
    # One line break, which reads on into the next line.
    assert "\n\n" not in mail.preview(text)


def test_a_cut_preview_never_breaks_a_link():
    text = ("word " * 60) + "[a link](https://example.com/" + "x" * 50 + \
        ") and more words after it"
    for most in range(250, 400, 7):
        shown = mail.preview(text, most=most)
        assert len(shown) <= most
        assert shown.count("[") == shown.count("](")


def test_tracking_is_taken_off_and_the_rest_kept():
    assert mail.clean_link("https://a.example/x?id=1&utm_source=n&mc_eid=2"
                           "&page=3#top") == "https://a.example/x?id=1&page=3#top"
    assert mail.clean_link("https://a.example/x?q=a%20b") == \
        "https://a.example/x?q=a%20b"


HTML = """<html><head><style>.x{color:red}</style>
<script>alert(1)</script></head><body>
<div style="display:none;max-height:0">Hidden preview text &zwnj;&nbsp;
&zwnj;&nbsp;</div>
<table><tr><td><a href="https://shop.example.com/?utm_campaign=x">
<img src="https://track.example.com/open.gif"></a></td></tr></table>
<h1>Your order shipped</h1>
<p>Your <b>blue mug</b> is on its way.
<a href="https://shop.example.com/track?order=12&amp;utm_source=mail">
Track your package</a>.</p>
<p onclick="steal()">Questions? Reply to this message.</p>
<div class="webmail_quote">On Mon, someone wrote:<blockquote>old</blockquote>
</div>
<p style="font-size:12px">You are receiving this email because you
ordered from Example Shop. <a href="https://shop.example.com/u">Unsubscribe
</a>. &copy; 2026 Example Shop, 5 Market St.</p>
</body></html>"""


def test_html_mail_reads_clean_and_safe():
    message = EmailMessage()
    message.set_content("Your order shipped. Track it: "
                        "https://shop.example.com/track?order=12")
    message.add_alternative(HTML, subtype="html")
    shown = mail._readable(message)
    assert shown.startswith("## Your order shipped")
    assert "Your **blue mug** is on its way." in shown
    assert ("Track your package",
            "https://shop.example.com/track?order=12") in _links(shown)
    for gone in ("Hidden preview", "alert", "color", "open.gif",
                 "steal", "<", "old", "someone wrote", "Unsubscribe",
                 "Market St", "utm_"):
        assert gone not in shown


def test_html_given_as_a_providers_text_reads_as_markdown():
    shown = mail.preview(HTML)
    assert "<p" not in shown and "Your **blue mug**" in shown


def test_the_terminal_briefing_shows_an_emails_words_not_its_markup():
    shown = briefing._plain(mail.preview(NEWSLETTER))
    assert "](" not in shown and "the full column for the answers" in shown


def test_a_link_with_brackets_in_its_address_stays_one_link():
    shown = mail.preview("Read it <https://example.com/wiki/Mug_(cup)>")
    assert shown == "[Read it](https://example.com/wiki/Mug_%28cup%29)"
