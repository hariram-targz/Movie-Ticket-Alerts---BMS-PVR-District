import argparse
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from notifiers import notify
from scrapers import SCRAPERS

CONFIG_FILE = Path("config.json")
STATE_FILE = Path(".cache/state.json")


def load_json(path: Path, default: dict) -> dict:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        print(f"[WARN] Could not read {path}: {exc}. Using default.")
        return default


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    state["last_run_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def matches_filters(show: dict, f: dict) -> bool:
    cinema = show.get("cinema", "").lower()
    fmt = show.get("format", "").lower()
    lang = show.get("language", "").lower()

    cinemas_inc = f.get("cinemas_include") or []
    cinemas_exc = f.get("cinemas_exclude") or []
    if cinemas_inc and not any(c.lower() in cinema for c in cinemas_inc):
        return False
    if any(c.lower() in cinema for c in cinemas_exc):
        return False

    formats_inc = f.get("formats_include") or []
    formats_exc = f.get("formats_exclude") or []
    if formats_inc and not any(x.lower() in fmt for x in formats_inc):
        return False
    if any(x.lower() in fmt for x in formats_exc):
        return False

    langs_inc = f.get("languages_include") or []
    if langs_inc and not any(l.lower() in lang for l in langs_inc):
        return False

    if f.get("exclude_sold_out") and show.get("status") == "SOLD_OUT":
        return False

    window = f.get("showtime_window") or {}
    show_time = show.get("time_24h", "00:00")
    if window.get("after") and show_time < window["after"]:
        return False
    if window.get("before") and show_time > window["before"]:
        return False

    return True


def show_fingerprint(show: dict) -> str:
    return "|".join([
        show.get("platform", ""),
        show.get("date", ""),
        show.get("cinema", "").strip().lower(),
        show.get("time_24h", ""),
        show.get("format", "").strip().lower(),
    ])


def format_shows_message(platform: str, shows: list[dict], max_lines: int = 25) -> str:
    """Group matching shows by date and cinema for clean push/email readability."""
    grouped: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for s in sorted(shows, key=lambda x: (x["date"], x["cinema"], x["time_24h"])):
        grouped[(s["date"], s["cinema"])].append(s)

    lines: list[str] = [f"Platform: {platform.upper()}"]
    for (date_str, cinema), items in grouped.items():
        slots = []
        for s in items:
            tag = " [FAST]" if s["status"] == "FILLING_FAST" else ""
            slots.append(f"{s['time_24h']} ({s['format']}, {s['language']}){tag}")
        lines.append(f"\n{date_str} | {cinema}")
        lines.append("  " + ", ".join(slots))

    if len(lines) > max_lines:
        extra = len(lines) - max_lines
        lines = lines[:max_lines] + [f"\n...and {extra} more lines."]

    return "\n".join(lines)


def handle_platform_health(
    platform: str,
    status: str,
    detail: str,
    state: dict,
    alert_cfg: dict,
    notif_cfg: dict,
) -> None:
    health = state.setdefault("health", {}).setdefault(
        platform, {"failures": 0, "alerted": False}
    )

    if status == "OK":
        if health.get("alerted") and alert_cfg.get("notify_on_recovery", True):
            notify(
                event_type="platform_recovered",
                title=f"[RECOVERED] {platform.upper()} monitor is back online",
                body=f"{platform.upper()} returned a valid response again.\nDetail: {detail}",
                notif_cfg=notif_cfg,
                priority="low",
                tags="white_check_mark",
            )
        health["failures"] = 0
        health["alerted"] = False
        return

    health["failures"] = health.get("failures", 0) + 1
    threshold = alert_cfg.get("block_alert_threshold", 2)
    print(f"  -> Health tracker: {health['failures']}/{threshold} consecutive failure(s)")

    if health["failures"] >= threshold and not health.get("alerted"):
        notify(
            event_type="platform_error",
            title=f"[{status}] {platform.upper()} check failed",
            body=f"{platform.upper()} failed {health['failures']}x in a row.\nReason: {detail}",
            notif_cfg=notif_cfg,
            priority="default",
            tags="warning",
        )
        health["alerted"] = True


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Movie ticket drop monitor")
    parser.add_argument(
        "--date",
        default=os.environ.get("TEST_DATE", "").strip(),
        help="Override target_dates with a single YYYY-MM-DD date for testing",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=os.environ.get("DRY_RUN", "").strip().lower() in ("1", "true", "yes"),
        help="Run scrapers and filters without saving updated state to .cache/state.json",
    )
    parser.add_argument(
        "--test-notify",
        action="store_true",
        help="Send a test alert to all enabled notification channels and exit",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not CONFIG_FILE.exists():
        print(f"[FATAL] Missing {CONFIG_FILE}")
        return 1

    config = load_json(CONFIG_FILE, {})
    movie_name = config.get("movie_name", "Movie")
    target_dates = [args.date] if args.date else config.get("target_dates", [])
    platforms_cfg = config.get("platforms", {})
    filters_cfg = config.get("filters", {})
    alerts_cfg = config.get("alerts", {})
    notif_cfg = config.get(
        "notifications",
        {"channels": {"ntfy": True, "email": False}},
    )

    if args.test_notify:
        print("[TEST] Sending test notification to enabled channels...")
        notify(
            event_type="tickets_found",
            title=f"[TEST] {movie_name} Monitor Ready",
            body="If you received this, your notification channel is configured correctly.",
            notif_cfg=notif_cfg,
            priority="default",
            tags="white_check_mark",
        )
        return 0

    if not target_dates:
        print("[FATAL] No target_dates specified in config.json or --date.")
        return 1

    state = load_json(STATE_FILE, {"health": {}, "notified_shows": []})
    notified_set: set[str] = set(state.get("notified_shows", []))

    print(f"=== {movie_name} Ticket Monitor ===")
    print(f"Target dates: {', '.join(target_dates)} | Dry run: {args.dry_run}")

    notify_new_only = alerts_cfg.get("notify_on_new_shows_only", True)
    min_matching = filters_cfg.get("min_matching_shows", 1)

    for platform, p_cfg in platforms_cfg.items():
        if not p_cfg.get("enabled", False):
            print(f"\n[{platform.upper()}] Disabled in config.json — skipping.")
            continue

        scraper_fn = SCRAPERS.get(platform)
        if not scraper_fn:
            print(f"\n[{platform.upper()}] No scraper registered — skipping.")
            continue

        print(f"\n[{platform.upper()}] Checking...")
        try:
            status, detail, raw_shows = scraper_fn(p_cfg, target_dates)
        except Exception as exc:
            status, detail, raw_shows = "HTTP_ERROR", f"Unhandled scraper exception: {exc}", []

        print(f"  -> Status: {status} | {detail} | Raw shows: {len(raw_shows)}")
        handle_platform_health(platform, status, detail, state, alerts_cfg, notif_cfg)

        if status != "OK":
            continue

        matched = [s for s in raw_shows if matches_filters(s, filters_cfg)]
        print(f"  -> Matching filters: {len(matched)}")

        # Helpful debug preview when shows exist but none match your filters
        if raw_shows and not matched:
            print("  -> Sample raw shows (check spelling/format/time against config.json):")
            for sample in raw_shows[:5]:
                print(
                    f"     {sample['date']} {sample['time_24h']} | "
                    f"{sample['cinema']} | {sample['format']} | "
                    f"{sample['language']} | {sample['status']}"
                )

        if len(matched) < min_matching:
            continue

        if notify_new_only:
            to_alert = [s for s in matched if show_fingerprint(s) not in notified_set]
        else:
            to_alert = matched

        print(f"  -> New shows to alert: {len(to_alert)}")
        if not to_alert:
            continue

        booking_url = to_alert[0].get("booking_url") or p_cfg.get("booking_url", "")
        title = f"{movie_name} Tickets Live ({platform.upper()}) - {len(to_alert)} show(s)"
        body = format_shows_message(platform, to_alert)

        notify(
            event_type="tickets_found",
            title=title,
            body=body,
            notif_cfg=notif_cfg,
            priority="urgent",
            tags="ticket,rotating_light",
            click_url=booking_url,
        )

        for s in to_alert:
            notified_set.add(show_fingerprint(s))

    state["notified_shows"] = sorted(notified_set)

    if args.dry_run:
        print("\n[DRY RUN] Skipping state save to .cache/state.json.")
    else:
        save_state(state)
        print(f"\n[DONE] State saved to {STATE_FILE}.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
