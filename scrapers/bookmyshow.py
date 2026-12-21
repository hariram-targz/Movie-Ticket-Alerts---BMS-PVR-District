import json
import re
from typing import Any
from curl_cffi import requests
from scrapers.base import classify_response, make_session, normalize_status, parse_time_to_24h

# BMS embeds showtime state in window.__INITIAL_STATE__ (JSON.parse or raw object)
INITIAL_STATE_JSON_PARSE_RE = re.compile(
    r'window\.__INITIAL_STATE__\s*=\s*JSON\.parse\(\s*"((?:\\.|[^"\\])*)"\s*\)',
    re.DOTALL,
)
INITIAL_STATE_RAW_RE = re.compile(
    r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\})\s*;?\s*</script>",
    re.DOTALL,
)


def _extract_bms_state(html_text: str) -> dict | None:
    m_parsed = INITIAL_STATE_JSON_PARSE_RE.search(html_text)
    if m_parsed:
        try:
            unescaped = json.loads(f'"{m_parsed.group(1)}"')
            return json.loads(unescaped)
        except json.JSONDecodeError:
            pass

    m_raw = INITIAL_STATE_RAW_RE.search(html_text)
    if m_raw:
        try:
            return json.loads(m_raw.group(1))
        except json.JSONDecodeError:
            pass

    return None


def _iter_dicts(obj: Any):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _iter_dicts(v)
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_dicts(item)


def _infer_format_from_slug(slug: str) -> str:
    s = slug.lower()
    if "imax-3d" in s:
        return "IMAX 3D"
    if "imax" in s:
        return "IMAX 2D"
    if "4dx" in s:
        return "4DX"
    if "3d" in s:
        return "3D"
    return "2D"


def _parse_bms_shows(
    state: dict,
    target_date: str,
    bms_date: str,
    default_format: str,
    booking_url: str,
) -> list[dict]:
    shows: list[dict] = []
    seen_ids: set[str] = set()

    # Check if BMS actually returned venues for bms_date
    for node in _iter_dicts(state):
        # BMS venue objects typically expose VenueName + ShowTimes (or showtimes/shows)
        venue_name = node.get("VenueName") or node.get("venueName")
        raw_showtimes = node.get("ShowTimes") or node.get("showtimes")
        if not venue_name or not isinstance(raw_showtimes, list):
            continue

        for st in raw_showtimes:
            if not isinstance(st, dict):
                continue

            # Verify date code when present (e.g., ShowDateCode: "20261229")
            date_code = str(st.get("ShowDateCode") or st.get("showDateCode") or bms_date)
            if date_code != bms_date:
                continue

            raw_time = (
                st.get("ShowTimeDisplay")
                or st.get("ShowTime")
                or st.get("showTime")
                or ""
            )
            if not raw_time:
                continue

            time_24h = parse_time_to_24h(raw_time)
            fmt = (
                st.get("EventDimension")
                or st.get("Dimension")
                or st.get("Attributes")
                or default_format
            )
            lang = st.get("EventLanguage") or st.get("Language") or "English"

            dedup_key = f"{venue_name}|{time_24h}|{fmt}"
            if dedup_key in seen_ids:
                continue
            seen_ids.add(dedup_key)

            # BMS availability flag: "1" = available, "2" = fast filling, "0" = sold out
            avail_code = st.get("AvailStatus") or st.get("availStatus") or st.get("MaxSeats")
            status = normalize_status(avail_code)

            shows.append({
                "platform": "bookmyshow",
                "date": target_date,
                "cinema": str(venue_name).strip(),
                "time_24h": time_24h,
                "format": str(fmt).strip(),
                "language": str(lang).strip(),
                "status": status,
                "booking_url": booking_url,
            })

    return shows


def fetch_shows(platform_cfg: dict, target_dates: list[str]) -> tuple[str, str, list[dict]]:
    """Fetch normalized showtimes from BookMyShow using curl_cffi Chrome impersonation."""
    region_slug = platform_cfg["region_slug"]
    movie_slug = platform_cfg["movie_slug"]
    event_code = platform_cfg["event_code"]
    default_format = _infer_format_from_slug(movie_slug)

    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
        "Cache-Control": "no-cache",
        "Referer": f"https://in.bookmyshow.com/explore/movies-{region_slug}",
    }

    all_shows: list[dict] = []
    session = make_session()

    for date_str in target_dates:
        bms_date = date_str.replace("-", "")  # "2026-12-29" -> "20261229"
        url = (
            f"https://in.bookmyshow.com/movies/{region_slug}/{movie_slug}"
            f"/buytickets/{event_code}/{bms_date}"
        )
        try:
            resp = session.get(url, headers=headers, timeout=20, allow_redirects=True)
        except requests.RequestsError as exc:
            return "HTTP_ERROR", f"Network/TLS error on BookMyShow: {exc}", []

        status, result = classify_response(resp, expected_json=False)
        if status != "OK":
            return status, str(result), []

        # Critical guard: BMS redirects unavailable future dates back to today's date URL
        final_url = str(resp.url)
        if bms_date not in final_url:
            continue

        state = _extract_bms_state(result)
        if not state:
            return "PARSE_ERROR", "BookMyShow HTML missing window.__INITIAL_STATE__ payload", []

        all_shows.extend(_parse_bms_shows(state, date_str, bms_date, default_format, url))

    return "OK", f"Checked {len(target_dates)} date(s)", all_shows
