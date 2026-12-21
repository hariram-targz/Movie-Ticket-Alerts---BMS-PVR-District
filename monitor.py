import json
import os
from datetime import datetime
from pathlib import Path
from curl_cffi import requests

STATE_FILE = Path(".cache/state.json")


def matches_filters(show: dict, f: dict) -> bool:
    cinema = show["cinema"].lower()
    fmt = show["format"].lower()
    lang = show["language"].lower()

    # 1. Cinema include / exclude
    if f["cinemas_include"] and not any(c.lower() in cinema for c in f["cinemas_include"]):
        return False
    if any(c.lower() in cinema for c in f["cinemas_exclude"]):
        return False

    # 2. Format include / exclude (e.g., IMAX only, no 3D)
    if f["formats_include"] and not any(x.lower() in fmt for x in f["formats_include"]):
        return False
    if any(x.lower() in fmt for x in f["formats_exclude"]):
        return False

    # 3. Language
    if f["languages_include"] and not any(l.lower() in lang for l in f["languages_include"]):
        return False

    # 4. Availability
    if f.get("exclude_sold_out") and show["status"] == "SOLD_OUT":
        return False

    # 5. Showtime window (24-hour HH:MM)
    window = f.get("showtime_window") or {}
    if window.get("after") and show["time_24h"] < window["after"]:
        return False
    if window.get("before") and show["time_24h"] > window["before"]:
        return False

    return True


def show_fingerprint(show: dict) -> str:
    return f"{show['platform']}|{show['date']}|{show['cinema']}|{show['time_24h']}|{show['format']}"


def send_ntfy(title: str, body: str, priority: str = "default", tags: str = "", click_url: str = ""):
    server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    topic = os.environ["NTFY_TOPIC"]
    headers = {
        "Title": title,
        "Priority": priority,
    }
    if tags:
        headers["Tags"] = tags
    if click_url:
        headers["Click"] = click_url
    if token := os.environ.get("NTFY_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"

    requests.post(f"{server}/{topic}", data=body.encode("utf-8"), headers=headers, timeout=15)


def handle_platform_health(platform: str, status: str, detail: str, state: dict, alert_cfg: dict):
    health = state.setdefault("health", {}).setdefault(platform, {"failures": 0, "alerted": False})

    if status == "OK":
        if health["alerted"] and alert_cfg.get("notify_on_recovery"):
            send_ntfy(
                title=f"[RECOVERED] {platform.upper()} monitor is back online",
                body=f"{platform.upper()} returned a valid response again.",
                priority="low",
                tags="white_check_mark",
            )
        health["failures"] = 0
        health["alerted"] = False
        return

    # BLOCKED / HTTP_ERROR / PARSE_ERROR
    health["failures"] += 1
    threshold = alert_cfg.get("block_alert_threshold", 2)
    if health["failures"] >= threshold and not health["alerted"]:
        send_ntfy(
            title=f"[{status}] {platform.upper()} check failed",
            body=f"Failed {health['failures']}x in a row.\nReason: {detail}",
            priority="default",
            tags="warning",
        )
        health["alerted"] = True
