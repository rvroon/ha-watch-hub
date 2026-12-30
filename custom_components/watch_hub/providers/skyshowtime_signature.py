"""Sign SkyShowtime API requests.

SkyShowtime only answers requests that carry an HMAC signature. The signature
is made with a key that its own apps hold, so the website signs its calls the
same way. The scheme, the client id and the key were learned from the Kodi
add-on plugin.video.skyott; none of its code is used here. See
THIRD_PARTY_NOTICES.md.

The key is not a secret of the user's: it is the same for every install of the
SkyShowtime app. SkyShowtime can change it, and then this stops working until
the new one is found.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
from collections.abc import Mapping

# What SkyShowtime's own Android app presents when it signs a request.
CLIENT_ID = "SKYSHOWTIME-ANDROID-v1"
VERSION = "1.0"
# Stored base64-wrapped, as the app ships it; the real key is the bytes inside.
_KEY = base64.b64decode("amZqOXFHZzZhREhhQmJGcEg2d05Fdk42Y0h1SHRaVnBwSFJ2Qmdacw==")


def _md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


def sky_signature(
    method: str,
    path: str,
    headers: Mapping[str, str],
    body: str = "",
    *,
    now: float | None = None,
) -> str:
    """Return the x-sky-signature header for one request.

    Only the x-skyott-* headers are part of it, and only the path of the URL,
    never the query. The timestamp is seconds since the epoch.
    """
    timestamp = int(time.time() if now is None else now)
    text_headers = "".join(
        f"{name.lower()}: {value}\n"
        for name, value in sorted(headers.items())
        if name.lower().startswith("x-skyott")
    )
    to_hash = (
        f"{method}\n{path}\n\n{CLIENT_ID}\n{VERSION}\n"
        f"{_md5(text_headers)}\n{timestamp}\n{_md5(body)}\n"
    )
    digest = hmac.new(_KEY, to_hash.encode(), hashlib.sha1).digest()
    signature = base64.b64encode(digest).decode()
    return (
        f'SkyOTT client="{CLIENT_ID}",signature="{signature}",'
        f'timestamp="{timestamp}",version="{VERSION}"'
    )
