import html
import os
import smtplib
from email.message import EmailMessage
from curl_cffi import requests


def send_ntfy(title: str, body: str, priority: str = "default", tags: str = "", click_url: str = ""):
    topic = (os.environ.get("NTFY_TOPIC") or "").strip()
    if not topic:
        print("[WARN] ntfy enabled in config, but NTFY_TOPIC secret is not set. Skipping.")
        return

    server = (os.environ.get("NTFY_SERVER") or "https://ntfy.sh").strip().rstrip("/")
    headers = {"Title": title, "Priority": priority}
    if tags:
        headers["Tags"] = tags
    if click_url:
        headers["Click"] = click_url
    if token := (os.environ.get("NTFY_TOKEN") or "").strip():
        headers["Authorization"] = f"Bearer {token}"

    resp = requests.post(f"{server}/{topic}", data=body.encode("utf-8"), headers=headers, timeout=15)
    resp.raise_for_status()


def send_email(title: str, body: str, click_url: str = ""):
    host = (os.environ.get("SMTP_HOST") or "smtp.gmail.com").strip()
    port = int((os.environ.get("SMTP_PORT") or "587").strip())
    user = (os.environ.get("SMTP_USER") or "").strip()
    password = (os.environ.get("SMTP_PASS") or "").strip()
    raw_to = (os.environ.get("EMAIL_TO") or user).strip()
    recipients = [r.strip() for r in raw_to.split(",") if r.strip()]

    if not (user and password and recipients):
        print("[WARN] email enabled in config, but SMTP_USER/SMTP_PASS/EMAIL_TO secrets are missing. Skipping.")
        return

    msg = EmailMessage()
    msg["Subject"] = title
    msg["From"] = (os.environ.get("EMAIL_FROM") or user).strip()
    msg["To"] = ", ".join(recipients)

    plain_text = f"{body}\n\nBook here: {click_url}" if click_url else body
    msg.set_content(plain_text)

    escaped_body = html.escape(body).replace("\n", "<br>")
    btn = (
        f'<p style="margin-top:16px;"><a href="{html.escape(click_url)}" '
        f'style="background:#e50914;color:#fff;padding:10px 18px;text-decoration:none;border-radius:6px;font-weight:bold;">'
        f"Book Tickets Now</a></p>"
        if click_url
        else ""
    )
    msg.add_alternative(
        f"<html><body style='font-family:sans-serif;line-height:1.5;'>"
        f"<h3>{html.escape(title)}</h3><p>{escaped_body}</p>{btn}</body></html>",
        subtype="html",
    )

    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=20) as server:
            server.login(user, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=20) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(user, password)
            server.send_message(msg)


def notify(
    event_type: str,
    title: str,
    body: str,
    notif_cfg: dict,
    priority: str = "default",
    tags: str = "",
    click_url: str = "",
):
    enabled = notif_cfg.get("channels", {})
    routed = notif_cfg.get("routing", {}).get(event_type, [k for k, v in enabled.items() if v])

    for channel in routed:
        if not enabled.get(channel, False):
            continue
        try:
            if channel == "ntfy":
                send_ntfy(title, body, priority=priority, tags=tags, click_url=click_url)
            elif channel == "email":
                send_email(title, body, click_url=click_url)
        except Exception as exc:
            print(f"[ERROR] Failed to send notification via {channel}: {exc}")
