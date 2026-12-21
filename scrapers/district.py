import json
import re
from typing import Any
from curl_cffi import requests
from scrapers.base import classify_response, make_session, normalize_status, parse_time_to_24h

NEXT_DATA_RE = re.compile(
    r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)


def _extract_next_data(html_text: str) -> dict | None:
    match = NEXT_DATA_RE.search(html_text)
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError:
        return None


def _iter_dicts(obj: Any):
    """Depth-first walk yielding every dict inside a nested JSON tree."""
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _iter_dicts(v)
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_dicts(item)


def _date_is_open(next_data: dict, target_date: str) -> bool:
    """
    Verify target_date actually appears in District's SSR payload.
    Prevents false positives when ?fromdate=YYYY-MM-DD falls back to today's shows.
    """
    raw = json.dumps(next_data)
    return target_date in raw


def _parse_district_shows(
    next_data: dict,
    target_date: str,
    booking_url: str,
) -> list[dict]:
    shows: list[dict] = []
    seen_ids: set[str] = set()

    if not _date_is_open(next_data, target_date):
        return shows

    # Extract fallback movie language from top-level page props if present
    page_props = next_data.get("props", {}).get("pageProps", {})
    default_lang = (
        page_props.get("movie", {}).get("language")
        or page_props.get("meta", {}).get("language")
        or "English"
    )

    for node in _iter_dicts(page_props):
        # Identify a cinema container holding a list of sessions/shows
        raw_sessions = node.get("sessions") or node.get("shows") or node.get("showtimes")
        if not isinstance(raw_sessions, list) or not raw_sessions:
            continue
        if not isinstance(raw_sessions[0], dict):
            continue

        cinema_name = (
            node.get("cinemaName")
            or node.get("name")
            or node.get("venueName")
            or (node.get("cinema") or {}).get("name")
        )
        if not cinema_name:
            continue

        for s in raw_sessions:
            show_time_raw = (
                s.get("showTime")
                or s.get("startTime")
                or s.get("time")
                or s.get("displayTime")
                or ""
            )
            if not show_time_raw:
                continue

            # If individual session carries a date/ISO timestamp, enforce exact match
            iso_date = str(s.get("showDate") or s.get("date") or show_time_raw)
            if re.match(r"^\d{4}-\d{2}-\d{2}", iso_date) and iso_date[:10] != target_date:
                continue

            # Extract HH:MM if show_time_raw is an ISO string like "2026-12-29T19:55:00"
            if "T" in str(show_time_raw):
                show_time_raw = str(show_time_raw).split("T", 1)[1][:5]

            time_24h = parse_time_to_24h(show_time_raw)
            fmt = (
                s.get("format")
                or s.get("screenFormat")
                or s.get("dimension")
                or s.get("audiFormat")
                or node.get("format")
                or "2D"
            )
            lang = s.get("language") or node.get("language") or default_lang

            # Deduplicate in case District mirrors the same sessions in two state slices
            dedup_key = f"{cinema_name}|{time_24h}|{fmt}"
            if dedup_key in seen_ids:
                continue
            seen_ids.add(dedup_key)

            avail = s.get("availSeats") if isinstance(s.get("availSeats"), int) else None
            status = normalize_status(
                s.get("status") or s.get("availabilityStatus") or s.get("isAvailable"),
                seats_available=avail,
            )

            shows.append({
                "platform": "district",
                "date": target_date,
                "cinema": str(cinema_name).strip(),
                "time_24h": time_24h,
                "format": str(fmt).strip(),
                "language": str(lang).strip(),
                "status": status,
                "booking_url": f"{booking_url}?fromdate={target_date}",
            })

    return shows


def fetch_shows(platform_cfg: dict, target_dates: list[str]) -> tuple[str, str, list[dict]]:
    """Fetch normalized showtimes from District's SSR __NEXT_DATA__ payload."""
    base_url = platform_cfg["booking_url"].split("?")[0].rstrip("/")
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-IN,en;q=0.9",
        "Referer": "https://www.district.in/movies/",
    }

    all_shows: list[dict] = []
    session = make_session()

    for date_str in target_dates:
        url = f"{base_url}?fromdate={date_str}"
        try:
            resp = session.get(url, headers=headers, timeout=20, allow_redirects=True)
        except requests.RequestsError as exc:
            return "HTTP_ERROR", f"Network/TLS error on District: {exc}", []

        status, result = classify_response(resp, expected_json=False)
        if status != "OK":
            return status, str(result), []

        next_data = _extract_next_data(result)
        if not next_data:
            return "PARSE_ERROR", "District HTML missing __NEXT_DATA__ script tag", []

        all_shows.extend(_parse_district_shows(next_data, date_str, base_url))

    return "OK", f"Checked {len(target_dates)} date(s)", all_shows
