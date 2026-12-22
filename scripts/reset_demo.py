"""Reset the demo site's data and chaos state (POST /__reset, localhost only)."""

from __future__ import annotations

import os
import urllib.request

url = os.getenv("DEMO_SITE_URL", "http://localhost:8080").rstrip("/") + "/__reset"
if not url.startswith(("http://", "https://")):
    raise SystemExit("DEMO_SITE_URL must be an http(s) URL")
req = urllib.request.Request(url, method="POST")  # noqa: S310 - scheme checked above
with urllib.request.urlopen(req, timeout=5) as r:  # noqa: S310 - scheme checked above
    print(r.read().decode())
