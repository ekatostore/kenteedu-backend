"""Emails printed in the terminal, readable (the local default).

Django's own console backend prints the raw email: long lines are cut with "=" and every
"=" becomes "=3D", so a link copied from it (an invitation, a password reset) is broken.
This prints the plain text as it was written, then each link on its own line to copy.
"""

import re
from html import unescape

from django.core.mail.backends.console import EmailBackend as DjangoConsoleBackend

LINK = re.compile(r"https?://[^\s<>\"')]+")


def _html_text(html: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?</\1>", "", html)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</h\d>", "\n", text)
    return unescape(re.sub(r"<[^>]+>", "", text))


class EmailBackend(DjangoConsoleBackend):
    def write_message(self, message):
        text = message.body or ""
        html = ""
        for alternative in getattr(message, "alternatives", None) or []:
            content, mimetype = alternative[0], alternative[1]
            if mimetype == "text/html":
                html = str(content)
        if not text.strip() and html:
            text = _html_text(html)
        links = list(dict.fromkeys(LINK.findall(text) + LINK.findall(unescape(html))))
        attachments = [
            getattr(item, "filename", None) or (item[0] if isinstance(item, tuple) else "file")
            for item in getattr(message, "attachments", None) or []
        ]
        lines = [
            f"EMAIL to {', '.join(message.to)}",
            f"From: {message.from_email}",
            f"Subject: {message.subject}",
            "",
            re.sub(r"\n{3,}", "\n\n", text.strip()),
        ]
        if attachments:
            lines += ["", "Attached: " + ", ".join(str(name) for name in attachments)]
        if links:
            lines += ["", "Links (copy from here):"] + [f"  {link}" for link in links]
        self.stream.write("\n".join(lines) + "\n")
