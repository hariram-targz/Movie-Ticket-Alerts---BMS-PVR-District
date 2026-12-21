from typing import Any
from curl_cffi import requests
from scrapers.base import classify_response, make_session, normalize_status, parse_time_to_24h

PVR_MSESSIONS_URL = "https://api3.pvrcinemas.com/api/v1/booking/content/msessions"


def _extract_cinema_blocks(payload: dict) -> list[dict]:
    """Defensively locate cinema session blocks across PVR API schema variations."""
    output = payload.get("output") or {}
    if isinstance(output, list):
        return output

    # Common PVR msessions structure: output.movieCinemaSessions[i].cinemaSessions
    for key in ("movieCinemaSessions", "cinemaSessions", "cinemas", "sessions"):
        block = output.get(key)
        if isinstance(block, list) and block:
            return block
    return []


def _parse_pvr_sessions(
    data: dict,
    target_date: str,
    booking_url: str,
) -> list[dict]:
    shows: list[dict] = []
    blocks = _extract_cinema_blocks(data)

    for block in blocks:
        # Handle either direct cinema dicts or nested experienceSessions/cinemaSessions
        cinema_entries = block.get("cinemaSessions") or block.get("cinemas") or [block]
        block_lang = block.get("language") or block.get("movieLanguage") or ""
        block_format = block.get("filmFormat") or block.get("format") or ""

        for entry in cinema_entries:
            cinema_obj = entry.get("cinema") if isinstance(entry.get("cinema"), dict) else entry
            cinema_name = (
                cinema_obj.get("name")
                or cinema_obj.get("cinemaName")
                or entry.get("theatreName")
                or "Unknown PVR Cinema"
            )

            # Sessions may sit directly under entry or nested inside experienceSessions
            session_groups = entry.get("experienceSessions") or [{"shows": entry.get("shows") or entry.get("sessions") or []}]

            for group in session_groups:
                group_exp = group.get("experience") or group.get("format") or block_format
                raw_shows = group.get("shows") or group.get("sessions") or []

                for s in raw_shows:
                    show_date = str(s.get("showDate") or s.get("date") or target_date)[:10]
                    if show_date != target_date:
                        continue

                    raw_time = s.get("showTime") or s.get("startTime") or s.get("time") or ""
                    fmt = (
                        s.get("filmFormat")
                        or s.get("screenFormat")
                        or s.get("experience")
                        or group_exp
                        or "2D"
                    )
                    lang = s.get("language") or block_lang or "Unknown"
                    avail_seats = s.get("availableSeats")
                    if isinstance(avail_seats, str) and avail_seats.isdigit():
                        avail_seats = int(avail_seats)
                    elif not isinstance(avail_seats, int):
                        avail_seats = None

                    status = normalize_status(
                        s.get("status") or s.get("bookingStatus") or s.get("seatStatus"),
                        seats_available=avail_seats,
                    )

                    shows.append({
                        "platform": "pvr",
                        "date": target_date,
                        "cinema": str(cinema_name).strip(),
                        "time_24h": parse_time_to_24h(raw_time),
                        "format": str(fmt).strip(),
                        "language": str(lang).strip(),
                        "status": status,
                        "booking_url": booking_url,
                    })
    return shows


def fetch_shows(platform_cfg: dict, target_dates: list[str]) -> tuple[str, str, list[dict]]:
    """Fetch normalized showtimes from PVR INOX for each target date."""
    city = platform_cfg["city"]
    movie_id = str(platform_cfg["movie_id"])
    booking_url = platform_cfg["booking_url"]

    headers = {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": "https://www.pvrcinemas.com",
        "Referer": "https://www.pvrcinemas.com/",
        "appVersion": "1.0",
        "chain": "PVR",
        "city": city,
        "country": "INDIA",
        "platform": "WEBSITE",
    }

    all_shows: list[dict] = []
    session = make_session()

    for date_str in target_dates:
        payload: dict[str, Any] = {
            "city": city,
            "mid": movie_id,
            "dated": date_str,
            "experience": "ALL",
            "lat": "28.5355",
            "lng": "77.3910",
            "type": "MOVIES",
        }
        try:
            resp = session.post(PVR_MSESSIONS_URL, json=payload, headers=headers, timeout=20)
        except requests.RequestsError as exc:
            return "HTTP_ERROR", f"Network/TLS error on PVR: {exc}", []

        status, result = classify_response(resp, expected_json=True)
        if status != "OK":
            return status, str(result), []

        # PVR wraps API responses with { "result": "success", "code": 10001, "output": ... }
        if not isinstance(result, dict) or ("output" not in result and "result" not in result):
            return "PARSE_ERROR", "PVR JSON missing expected 'output'/'result' keys", []

        all_shows.extend(_parse_pvr_sessions(result, date_str, booking_url))

    return "OK", f"Checked {len(target_dates)} date(s)", all_shows
