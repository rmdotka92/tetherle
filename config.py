"""App-wide secrets, loaded once and validated at import time.

SECRET_KEY signs every cookie the app issues: `pid` (identity.py), `ld_user`
(auth.py) and the Starlette `session` (app.py). There is deliberately no
fallback: a missing or weak key stops the app at startup with instructions,
instead of silently running with a guessable or per-worker random key.

Never change the key casually — every signed cookie becomes invalid at once:
anonymous players get a new identity (losing their progress and streaks),
logged-in players are logged out.
"""

import os

from dotenv import load_dotenv

load_dotenv()

MIN_SECRET_LENGTH = 32
# Values that have shipped in this codebase or its docs at some point.
_KNOWN_WEAK = {"dev-insecure-secret", "test-secret", "changeme", "secret"}


def load_secret_key() -> str:
    key = os.environ.get("SECRET_KEY", "")
    if len(key.strip()) < MIN_SECRET_LENGTH or key.strip() in _KNOWN_WEAK:
        raise RuntimeError(
            "SECRET_KEY is missing, too short (< "
            f"{MIN_SECRET_LENGTH} characters) or a known placeholder. Generate one with:\n"
            '    python -c "import secrets; print(secrets.token_hex(32))"\n'
            "and set it as SECRET_KEY=... in .env (keep it: changing it later logs "
            "everyone out and resets anonymous players' progress)."
        )
    return key


SECRET_KEY = load_secret_key()
