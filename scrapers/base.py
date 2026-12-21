import re
from datetime import datetime
from typing import Any
from curl_cffi import requests

# Common WAF / bot-challenge markers that often arrive with HTTP 200 or 403
WAF_MARKERS = (
    "just a moment...",
    "/cdn-cgi/challenge-platform",
    "cf-turnstile",
    "attention required! | cloudflare",
    "access denied",
    "you don't have permission to access",
    "pardon our interruption",
    "bot protection",
)


def make_session() -> requests.Session:
    """Create a curl_cffi session impersonating the latest Chrome TLS/HTTP2 fingerprint."""
    return requests.Session(impersonate="chrome")


def classify_response(
    resp: requests.Response,
    expected_json: bool = False,
) -> tuple[str, Any]:
    """
    Classify an HTTP response into:
      - ("OK", parsed_json_or_html)
      - ("BLOCKED", reason)
      - ("HTTP_ERROR", reason)
      - ("PARSE_ERROR", reason)
    """
    headers_lower = {k.lower(): v.lower() for k, v in resp.headers.items()}

    if resp.status_code in (403, 429) or "cf-mitigated" in headers_lower:
        server = headers_lower.get("server", "unknown")
        return "BLOCKED", f"WAF/Rate limit (HTTP {resp.status_code}, server={server})"

    if resp.status_code >= 400:
        return "HTTP_ERROR", f"HTTP {resp.status_code} for {resp.url}"

    snippet = resp.text[:6000].lower()
    for marker in WAF_MARKERS:
        if marker in snippet:
            return "BLOCKED", f"Soft-block challenge page detected ('{marker}')"

    if expected_json:
        try:
            return "OK", resp.json()
        except ValueError:
            return "PARSE_ERROR", "Expected JSON response, received HTML/invalid payload"

    return "OK", resp.text


def parse_time_to_24h(raw_time: str) -> str:
    """Normalize '08:35 PM', '8:35 pm', '20:35:00', or '2035' -> '20:35'."""
    if not raw_time:
        return "00:00"
    s = re.sub(r"\s+", " ", str(raw_time).strip().upper())

    # Handle BMS-style 4-digit HHMM (e.g., "2035")
    if re.fullmatch(r"\d{4}", s):
        return f"{s[:2]}:{s[2:]}"

    for fmt in ("%I:%M %p", "%I:%M%p", "%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(s, fmt).strftime("%H:%M")
        except ValueError:
            continue

    match = re.search(r"(\d{1,2}:\d{2}\s*[AP]M|\d{2}:\d{2})", s)
    if match:
        return parse_time_to_24h(match.group(1))
    return "00:00"


def normalize_status(raw_status: Any, seats_available: int | None = None) -> str:
    """Map platform-specific availability codes/strings to AVAILABLE | FILLING_FAST | SOLD_OUT."""
    if seats_available is not None:
        if seats_available <= 0:
            return "SOLD_OUT"
        if seats_available <= 15:
            return "FILLING_FAST"
        return "AVAILABLE"

    val = str(raw_status or "").strip().upper()
    if val in {"0", "SOLD", "SOLD_OUT", "SOLDOUT", "FULL", "BOOKED", "UNAVAILABLE", "FALSE"}:
        return "SOLD_OUT"
    if val in {"2", "FAST", "FILLING", "FILLING_FAST", "ALMOST_FULL", "ORANGE"}:
        return "FILLING_FAST"
    return "AVAILABLE"
