"""The made-up box of the browser tests answers late, as on a slow computer (docs/testing.md).

Python loads this file by itself when its folder is on PYTHONPATH. It changes only
`sdrbox serve`, and only while SLOW_API, the longest delay in seconds, is set.
"""

import os
import sys

if os.environ.get("SLOW_API") and "serve" in sys.orig_argv:
    import asyncio
    import random

    import fastapi

    # These hold a page together: the live stream, the login and the first status.
    AT_ONCE = ("/api/events", "/api/auth", "/api/status")
    longest = max(0.1, float(os.environ["SLOW_API"]))
    delays = random.Random(int(os.environ.get("SLOW_SEED", "1")))
    call = fastapi.FastAPI.__call__

    async def late(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] == "http" and path.startswith("/api/") and path not in AT_ONCE:
            await asyncio.sleep(delays.uniform(0.1, longest))
        await call(self, scope, receive, send)

    fastapi.FastAPI.__call__ = late
