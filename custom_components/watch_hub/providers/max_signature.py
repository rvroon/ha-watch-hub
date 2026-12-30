"""Sign a request to Max the way its apps do.

Max's apps add an ``x-disco-client-id`` header: an HMAC-SHA256 over
``timestamp:METHOD:path:body``, keyed with a secret the app fetches from Max at
runtime (not a secret baked into the app). The scheme was learned from the Kodi
add-on plugin.video.skyott's sibling for Max, see THIRD_PARTY_NOTICES.md; this
is written independently from that description.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time


def sign_request(
    key_id: str,
    key: str,
    method: str,
    path: str,
    body: str = "",
    *,
    now: int | None = None,
) -> str:
    """Return the value for the ``x-disco-client-id`` header.

    ``key`` is base64, as Max hands it out. ``path`` includes the query string.
    """
    secret = base64.b64decode(key)
    timestamp = int(time.time()) if now is None else now
    message = f"{timestamp}:{method.upper()}:{path}:{body}"
    digest = hmac.new(secret, message.encode(), hashlib.sha256).hexdigest()
    # Max drops leading zeros of the hex digest, never to an empty string
    digest = digest.lstrip("0") or "0"
    return f"{key_id}:{timestamp}:{digest}"
