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

from insights import enrich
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


EMO = {"Bullish": "\U0001F7E2", "Bearish": "\U0001F534", "Neutral": "\u26AA", "Mixed": "\U0001F7E1"}
DOT = {1: "\U0001F7E2", -1: "\U0001F534", 0: "\u26AA"}


def short_num(n: int) -> str:
    """Indian-style short numbers: 1,03,395 -> 1.03L, 27,708 -> 27.7K."""
    a, sign = abs(n), "+" if n > 0 else "\u2212" if n < 0 else ""
    if a >= 1_00_000:
        return f"{sign}{a / 1_00_000:.2f}L"
    if a >= 1_000:
        return f"{sign}{a / 1_000:.1f}K"
    return f"{sign}{a}"


def telegram_message(res, page_url=None) -> str:
    """Short, colour-coded summary (Telegram HTML)."""
    d = res["daily"][-1]
    lines = [f"\U0001F4CA <b>NSE F&amp;O View \u00B7 {d['date']}</b>"]
    n = d.get("nifty")
    if n:
        bu = d.get("buildup", "")
        lines.append(f"Nifty {n['close']:,.0f} ({n['pct']:+.2f}%) \u00B7 <b>{bu}</b> {EMO.get(d.get('buildup_view'), '')}")
    hr = res.get("hit_rate") or {}
    bias = d["strength_conclusion"]
    rel = f" \u2014 right {hr['pct']}% of days since {hr['since'][:6]}" if hr.get("pct") is not None else ""
    lines += ["", f"{EMO[bias]} <b>Bias: {bias.upper()}</b> <i>(strength method{rel})</i>"]
    lines.append(" \u00B7 ".join(f"{p} {EMO[d['participants'][p]['strength_view']]}" for p in ("FII", "Pro", "Client", "DII")))

    ctx = res.get("context") or []
    if ctx:
        lines.append("")
        lines += [f"\U0001F4CC {c['text']}" for c in ctx[:3]]

    lines += ["", "<b>Today by category</b> <i>(Idx Fut \u00B7 Idx Call \u00B7 Idx Put \u00B7 Stk Fut \u00B7 Stk Call \u00B7 Stk Put)</i>"]
    for p in ("FII", "Pro", "Client", "DII"):
        pv = d["participants"][p]
        lines.append(f"{''.join(DOT[r['vote']] for r in pv['rows'])} {p}")
    fut = res["segments"]["Index Future"]["FII"]
    lines += ["", f"FII index futures: {fut['long_pct'][-1]:.0f}% long, net {short_num(fut['net'][-1])}",
              f"<i>Votes {d['overall_score']:+d} \u00B7 Final {d['final']} \u00B7 Not investment advice</i>"]
    if page_url:
        lines += [f'\U0001F517 <a href="{page_url}">Open full dashboard</a>']
    return "\n".join(lines)


def send_telegram(res, page_url=None):
    token, chats = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID", "")
    chat_ids = [c.strip() for c in chats.replace(";", ",").split(",") if c.strip()]
    if not token or not chat_ids:
        print("Telegram not configured; skipping message")
        return
    text = telegram_message(res, page_url)
    failed = 0
    for chat in chat_ids:  # several people or a channel: comma-separated in the secret
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          data={"chat_id": chat, "text": text, "parse_mode": "HTML",
                                "disable_web_page_preview": "true"}, timeout=20)
        ok = r.ok and r.json().get("ok")
        print(f"Telegram to recipient #{chat_ids.index(chat) + 1}:", "sent" if ok else f"FAILED {r.text[:200]}")
        failed += 0 if ok else 1
    if failed == len(chat_ids):
        raise SystemExit("Telegram: no message could be sent")


def set_output(publish: bool):
    """Tell the GitHub workflow whether to deploy the page."""
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"publish={'true' if publish else 'false'}\n")


def already_published(label: str) -> bool:
    """True if the live page already shows this date (so the retry run stays quiet)."""
    url = os.environ.get("PAGE_URL")
    if not url:
        return False
    try:
        return f'"latest": "{label}"' in requests.get(url, timeout=20).text
    except requests.RequestException:
        return False


def main():
    if "--check" in sys.argv:
        sys.exit(check())
    today = datetime.now(IST).date()
    days = last_trading_days(4, end=today)
    if len(days) < 2:
        sys.exit("Not enough trading days found")
    # Scheduled runs: send only when today's file is out, and only once per day.
    if os.environ.get("SCHEDULED") == "true":
        if days[-1][0] != today:
            print(f"Today's NSE file is not out yet (latest {days[-1][0]}); nothing sent.")
            set_output(False)
            return
        if already_published(today.strftime("%d %b")):
            print("Today's data was already sent by the earlier run; nothing sent.")
            set_output(False)
            return
    res = enrich(compute(days), end=today)
    res["summary"] = text_summary(res)
    res["generated"] = datetime.now(IST).strftime("%d %b %Y %I:%M %p IST")
    build_site(res)
    send_telegram(res, os.environ.get("PAGE_URL"))
    set_output(True)


if __name__ == "__main__":
    main()
