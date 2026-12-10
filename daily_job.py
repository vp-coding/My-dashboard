"""Daily job: fetch the last trading days, build a static dashboard page, send Telegram.

Used by the GitHub Actions workflow, and can also run on your PC:
    python daily_job.py            -> builds site/index.html, sends Telegram if configured
    python daily_job.py --check    -> only tests that NSE can be downloaded from here

Telegram settings come from environment variables (GitHub secrets):
    TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import requests

from nse_data import compute, fetch_day, last_trading_days, text_summary

BASE = os.path.dirname(os.path.abspath(__file__))
IST = timezone(timedelta(hours=5, minutes=30))


def check():
    """Exit 0 if a recent NSE file downloads from this machine, else exit 1."""
    today = datetime.now(IST).date()
    for back in range(0, 10):
        d = today - timedelta(days=back)
        if d.weekday() >= 5:
            continue
        data = fetch_day(d)
        if data:
            print(f"OK: downloaded NSE file for {d}. FII index futures long = {data['FII']['fut_idx_long']:,}")
            return 0
    print("FAILED: no NSE file could be downloaded")
    return 1


def build_site(res):
    with open(os.path.join(BASE, "templates", "index.html"), encoding="utf-8") as f:
        html = f.read()
    inject = "<script>window.STATIC_DATA = " + json.dumps(res) + ";</script>\n"
    html = html.replace("</head>", inject + "</head>", 1)
    out = os.path.join(BASE, "site")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)
    print("Built", os.path.join(out, "index.html"))


def send_telegram(text, page_url=None):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("Telegram not configured; skipping message")
        return
    if page_url:
        text += f"\n\nDashboard: {page_url}"
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      data={"chat_id": chat, "text": text}, timeout=20)
    print("Telegram:", r.status_code, r.json().get("ok"))
    r.raise_for_status()


def main():
    if "--check" in sys.argv:
        sys.exit(check())
    days = last_trading_days(4, end=datetime.now(IST).date())
    if len(days) < 2:
        sys.exit("Not enough trading days found")
    res = compute(days)
    res["summary"] = text_summary(res)
    res["generated"] = datetime.now(IST).strftime("%d %b %Y %I:%M %p IST")
    build_site(res)
    send_telegram(res["summary"], os.environ.get("PAGE_URL"))


if __name__ == "__main__":
    main()
