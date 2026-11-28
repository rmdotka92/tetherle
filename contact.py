"""The /contact form: the Impressum's second way to reach the site's owner
(§ 5 DDG wants one besides email).

A message is emailed straight to CONTACT_EMAIL through Resend's API, with the
sender's address as Reply-To, so answering is just pressing Reply. Nothing is
stored on our side and nothing is logged about the sender or the message —
the inbox is the only copy.

Without RESEND_API_KEY the form is hidden and /contact only shows the email
address. If Resend fails, the visitor is told to email instead (and an error
goes to Sentry, since a broken contact channel needs fixing quickly).

Spam: a hidden "website" field that people never see but form-filling bots
do (filled in -> pretend success, send nothing), a per-IP rate limit
(ratelimit.CONTACT_IP) and length caps.
"""

import json
import logging
import os
import re
import urllib.error
import urllib.request

log = logging.getLogger("contact")

# Shown on /impressum and /contact; the one inbox for all the games.
CONTACT_EMAIL = os.environ.get("CONTACT_EMAIL", "contact@dharamgames.com")

# Resend -> API Keys -> "Sending access", for the shared dharamgames.com domain.
RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "")
# Must be on a domain verified in Resend: dharamgames.com, shared by the games'
# contact forms (docs/deploy.md). The name says which game a message came from,
# and so does the subject line below.
CONTACT_FROM = os.environ.get("CONTACT_FROM", "Tetherle contact form <contact-form@dharamgames.com>")

ENABLED = bool(RESEND_API_KEY)

RESEND_URL = "https://api.resend.com/emails"
TIMEOUT = 10  # seconds

MAX_NAME = 100
MAX_EMAIL = 254
MAX_MESSAGE = 5000

# Deliberately loose: one @, a dot in the domain, no spaces. Resend rejects
# anything it can't use as Reply-To anyway.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class SendFailed(Exception):
    pass


def validate(name: str, email: str, message: str) -> str | None:
    """The reason to show the visitor, or None if the message can be sent."""
    if not message:
        return "Please write a message."
    if len(message) > MAX_MESSAGE:
        return f"Please keep the message under {MAX_MESSAGE} characters."
    if len(email) > MAX_EMAIL or not _EMAIL_RE.match(email):
        return "Please enter a valid email address, so we can reply."
    if len(name) > MAX_NAME:
        return f"Please keep the name under {MAX_NAME} characters."
    return None


def send(name: str, email: str, message: str) -> None:
    """Email the message to CONTACT_EMAIL. Raises SendFailed."""
    sender = f"{name} <{email}>" if name else email
    body = {
        "from": CONTACT_FROM,
        "to": [CONTACT_EMAIL],
        "reply_to": email,
        "subject": f"tetherle.com contact form: {name or email}",
        "text": f"From: {sender}\n\n{message}\n",
    }
    request = urllib.request.Request(
        RESEND_URL,
        data=json.dumps(body).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {RESEND_API_KEY}",
            "Content-Type": "application/json",
            # Resend's API sits behind Cloudflare, which turns away Python's
            # default "Python-urllib" user agent.
            "User-Agent": "tetherle-contact-form/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT):
            return
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode(errors="replace")
        raise SendFailed(f"Resend answered {e.code}: {detail}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise SendFailed(f"Resend unreachable: {e}") from e
