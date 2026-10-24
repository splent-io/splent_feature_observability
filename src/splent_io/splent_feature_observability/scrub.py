"""What an error report keeps, and what it never carries.

A report leaves the site: to GlitchTip or Sentry, to a mailbox, to a Matrix
room. It must carry enough to find the bug and nothing that lets whoever
reads it into an account or tells them who a user is. So:

- no cookies, no request body, no query string, no header but a few that
  say nothing about the visitor (the content type, the request id);
- no IP address, no email address, no user but its id;
- the URL's path with anything that looks like a token in it replaced
  (``/reset/<token>``), and so in every message;
- no local variables (the SDK is told not to collect them), and no value
  under a key that names a credential (``password``, ``token``, ``dsn``...).

The Sentry SDK is told not to send personal data as well
(``send_default_pii=False``); this is what holds when a feature puts some in
an exception's message or in a log line anyway.
"""

import re

from splent_framework.audit import secret_key

#: The headers a report keeps, by name in small letters.
KEPT_HEADERS = frozenset(
    {"accept", "content-length", "content-type", "x-request-id", "host"}
)

EMAIL = "[email]"
TOKEN = "[token]"
REMOVED = "[removed]"

#: The longest message a report keeps.
MAX_TEXT = 2000

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# A token as SPLENT mints them: secrets.token_urlsafe (a long run of
# letters of both cases, digits, - and _) or a hex digest. A slug of words
# in small letters (my-feature-model-2024) or a long number is left alone.
_TOKEN = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])")
_HEX = re.compile(r"^[0-9a-fA-F]{32,}$")
_LOWER = re.compile(r"[a-z]")
_UPPER = re.compile(r"[A-Z]")
_DIGIT = re.compile(r"[0-9]")
_AUTHORIZATION = re.compile(r"(?i)\b(bearer|basic|token)\s+[A-Za-z0-9._~+/=-]+")
# A query string: everything after ? up to the end of the URL.
_QUERY = re.compile(r"\?[^\s#'\"<>]*")
_URL = re.compile(r"https?://[^\s'\"<>]+")


def _token(match) -> str:
    text = match.group(0)
    if _HEX.match(text):
        return TOKEN
    if _LOWER.search(text) and _UPPER.search(text) and _DIGIT.search(text):
        return TOKEN
    return text


def _url(match) -> str:
    return _QUERY.sub("?" + REMOVED, match.group(0))


def scrub_text(text, limit: int = MAX_TEXT) -> str:
    """``text`` without email addresses, tokens, credentials after Bearer or
    Basic, and the query string of any URL in it, at most ``limit``
    characters."""
    if text is None:
        return ""
    text = str(text)
    text = _URL.sub(_url, text)
    text = _AUTHORIZATION.sub(lambda m: f"{m.group(1)} {REMOVED}", text)
    text = _EMAIL.sub(EMAIL, text)
    text = _TOKEN.sub(_token, text)
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def scrub_path(path) -> str:
    """A URL or a path, without its query string and without the tokens in
    it."""
    text = str(path or "")
    text = text.split("?", 1)[0].split("#", 1)[0]
    return scrub_text(text)


def scrub_value(value, depth: int = 0):
    """``value`` with every string scrubbed and every credential removed,
    walking dicts and lists a few levels down."""
    if depth > 6:
        return REMOVED
    if isinstance(value, dict):
        return {
            key: REMOVED if secret_key(key) else scrub_value(item, depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [scrub_value(item, depth + 1) for item in value]
    if isinstance(value, str):
        return scrub_text(value)
    return value


def scrub_event(event, hint=None):
    """The Sentry SDK's ``before_send``: an event as it may leave the site."""
    request = event.get("request")
    if isinstance(request, dict):
        kept = {}
        if request.get("url"):
            kept["url"] = scrub_path(request["url"])
        if request.get("method"):
            kept["method"] = request["method"]
        headers = request.get("headers") or {}
        if isinstance(headers, dict):
            kept["headers"] = {
                name: value
                for name, value in headers.items()
                if str(name).lower() in KEPT_HEADERS
            }
        event["request"] = kept

    user = event.get("user")
    if isinstance(user, dict):
        event["user"] = {"id": user["id"]} if user.get("id") is not None else {}

    for item in (event.get("exception") or {}).get("values") or []:
        if isinstance(item, dict) and "value" in item:
            item["value"] = scrub_text(item["value"])
        for frame in ((item or {}).get("stacktrace") or {}).get("frames") or []:
            frame.pop("vars", None)

    logentry = event.get("logentry")
    if isinstance(logentry, dict):
        for key in ("message", "formatted"):
            if key in logentry:
                logentry[key] = scrub_text(logentry[key])
        if "params" in logentry:
            logentry["params"] = scrub_value(logentry["params"])
    if isinstance(event.get("message"), str):
        event["message"] = scrub_text(event["message"])

    for key in ("extra", "contexts"):
        if isinstance(event.get(key), dict):
            event[key] = scrub_value(event[key])

    crumbs = event.get("breadcrumbs")
    values = crumbs.get("values") if isinstance(crumbs, dict) else crumbs
    for crumb in values or []:
        scrub_breadcrumb(crumb)

    event.pop("server_name", None)
    return event


def scrub_breadcrumb(crumb, hint=None):
    """The Sentry SDK's ``before_breadcrumb``: a log line or an HTTP call
    the report keeps, scrubbed. The data of a breadcrumb (a URL called, a
    query run) keeps only its method and status."""
    if not isinstance(crumb, dict):
        return crumb
    if "message" in crumb:
        crumb["message"] = scrub_text(crumb["message"])
    data = crumb.get("data")
    if isinstance(data, dict):
        crumb["data"] = {
            key: scrub_text(value) if isinstance(value, str) else value
            for key, value in data.items()
            if key in ("method", "status_code", "reason", "url")
        }
        if "url" in crumb["data"]:
            crumb["data"]["url"] = scrub_path(crumb["data"]["url"])
    return crumb
