"""The HTML part of an email, built at send time from the stored text body.

The stored body stays the record of what the traveler was told, and it is also sent as the plain-text part.
This file only lays its lines out: it adds no fact and changes no sentence.
"""

import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from app.texts import t

TEMPLATES_DIR = Path(__file__).with_name("templates")
# autoescape=True: the body and the link are data, never markup.
ENV = Environment(loader=FileSystemLoader(TEMPLATES_DIR), autoescape=True, undefined=StrictUndefined)

# The logo travels inside the email as an attachment; the HTML points at it by this id.
LOGO_CID = "issta-logo"
LOGO_BYTES = (TEMPLATES_DIR / "logo.png").read_bytes()

# "Choose here: <link>". Only our own offer link (http or https, a 43-character token) is made clickable.
LINK_LINE = re.compile(
    r"(?P<label>.+): (?P<url>https?://[^\s]+/offers/[A-Za-z0-9_-]{43}(?P<hebrew>\?lang=he)?)"
)
ROW_PREFIX = "- "


def email_view(body: str) -> dict:
    """The body as a headline and a list of blocks, in the order of its lines.

    A block is a row ("- " line), a button (the offer link), a small link (the Hebrew one) or a paragraph.
    A paragraph keeps its consecutive lines together; a blank line ends it."""
    headline, *lines = body.split("\n")
    blocks: list[dict] = []
    paragraph: list[str] | None = None
    for line in lines:
        link = LINK_LINE.fullmatch(line)
        if not line.strip():
            paragraph = None
        elif link:
            kind = "small_link" if link["hebrew"] else "button"
            blocks.append({"kind": kind, "label": link["label"], "url": link["url"]})
            paragraph = None
        elif line.startswith(ROW_PREFIX):
            blocks.append({"kind": "row", "text": line.removeprefix(ROW_PREFIX)})
            paragraph = None
        elif paragraph is None:
            paragraph = [line]
            blocks.append({"kind": "text", "lines": paragraph})
        else:
            paragraph.append(line)
    return {"headline": headline, "blocks": blocks}


def build_html(body: str, logo_src: str = f"cid:{LOGO_CID}") -> str:
    """logo_src is the attachment in a real email. The local preview passes a data: URI, so a browser shows it."""
    template = ENV.get_template("email.html")
    return template.render(**email_view(body), logo_src=logo_src, footer=t("footer", "en"))
