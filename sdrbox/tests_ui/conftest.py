"""For all browser tests."""

import functools

try:
    from playwright import sync_api
except ImportError:  # each test file then skips itself
    sync_api = None


def _again(fetch):
    """The dashboard's web server closes a connection that was idle for five seconds. A page
    that asks every five seconds then meets it closing: the browser asks again by itself, but
    Route.fetch() raises ECONNRESET, the test's answer never comes and the page waits for ever.
    Playwright tries again only for this error, and only when told to."""

    @functools.wraps(fetch)
    def wrapper(self, **options):
        if (options.get("method") or self.request.method) == "GET":
            options.setdefault("max_retries", 3)
        return fetch(self, **options)

    return wrapper


if sync_api:
    sync_api.Route.fetch = _again(sync_api.Route.fetch)
