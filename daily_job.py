"""Daily job: fetch the last trading days, build a static dashboard page, send Telegram.

Used by the GitHub Actions workflow, and can also run on your PC:
    python daily_job.py            -> builds site/index.html, sends Telegram if configured
    python daily_job.py --check    -> only tests that NSE can be downloaded from here
    python daily_job.py --sample   -> sends the latest message, marked SAMPLE, to your own chat only
    python daily_job.py --send     -> sends the message saved by an earlier run with DEFER_SEND=true

In the GitHub workflow the message is saved first (DEFER_SEND=true) and sent only after
the page has deployed, so a failed deploy can't lead to the same message twice.

Telegram settings come from environment variables (GitHub secrets):
    TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

from insights import enrich
from nse_data import compute, fetch_day, last_trading_days, text_summary

BASE = os.path.dirname(os.path.abspath(__file__))
OUTBOX = os.path.join(BASE, "outbox.json")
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


# Coloured circle plus arrow: up = bullish, down = bearish, flat = neutral or mixed
EMO = {"Bullish": "\U0001F7E2\u25B2", "Bearish": "\U0001F534\u25BC",
       "Neutral": "\u26AA\u25AC", "Mixed": "\U0001F7E1\u25AC"}
DOT = {1: EMO["Bullish"], -1: EMO["Bearish"], 0: EMO["Neutral"]}
SHORT = {"Index Future": "Idx Fut", "Index Call": "Idx Call", "Index Put": "Idx Put",
         "Stock Future": "Stk Fut", "Stock Call": "Stk Call", "Stock Put": "Stk Put"}

# Morning reminder: runs that start early wait until 8:30 AM IST; after 11 AM it is too late to be useful.
MORNING_AT = (8, 30)
MORNING_UNTIL_HOUR = 11


def short_num(n: int) -> str:
    """Indian-style short numbers: 1,03,395 -> 1.03L, 27,708 -> 27.7K."""
    a, sign = abs(n), "+" if n > 0 else "\u2212" if n < 0 else ""
    if a >= 1_00_000:
        return f"{sign}{a / 1_00_000:.2f}L"
    if a >= 1_000:
        return f"{sign}{a / 1_000:.1f}K"
    return f"{sign}{a}"


def telegram_message(res, page_url=None, morning=False) -> str:
    """Short message that leads with the one FII + Pro bias (Telegram HTML)."""
    d, b = res["daily"][-1], res["bias"]
    lines = [f"{EMO[b['bias']]} <b>BIAS: {b['bias'].upper()}</b>",
             f"\U0001F305 Morning reminder \u00B7 data of {d['date']}" if morning
             else f"NSE F&amp;O positions \u00B7 {d['date']}",
             "", f"{b['reason']}."]
    for name, view, score in (("FII", b["fii"], b["fii_score"]), ("Pro", b["pro"], b["pro_score"])):
        lines.append(f"{EMO[view]} <b>{name}</b> {view} (score {score:+d} of 6)".replace("score -", "score \u2212"))

    who = ("FII", "Pro")
    table = [" " * 9 + "  ".join(f"{p:<3}" for p in who)]
    for i, row in enumerate(d["participants"]["FII"]["rows"]):
        cells = "  ".join(DOT[d["participants"][p]["rows"][i]["vote"]] for p in who)
        table.append(f"{SHORT[row['segment']]:<9}{cells}")
    lines += ["", "<pre>" + "\n".join(table) + "</pre>"]
    n = d.get("nifty")
    if n:
        lines.append(f"Nifty that day: {n['close']:,.0f} ({n['pct']:+.2f}%)")
    fut = res["segments"]["Index Future"]["FII"]
    lines += [f"FII index futures: {fut['long_pct'][-1]:.0f}% long, net {short_num(fut['net'][-1])}",
              "", "<i>Shows what FII and Pro did that day. Not a forecast or investment advice.</i>"]
    if page_url:
        lines += [f'\U0001F517 <a href="{page_url}">Open full dashboard</a>']
    return "\n".join(lines)


def send_telegram(res, page_url=None, morning=False, text=None):
    token, chats = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID", "")
    chat_ids = [c.strip() for c in chats.replace(";", ",").split(",") if c.strip()]
    if not token or not chat_ids:
        print("Telegram not configured; skipping message")
        return
    text = text or telegram_message(res, page_url, morning)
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


def page_has(marker: str) -> bool:
    """True if the live page contains this text (how a later run knows a message was already sent)."""
    url = os.environ.get("PAGE_URL")
    if not url:
        return False
    try:
        return marker in requests.get(url, params={"t": int(time.time())}, timeout=20).text
    except requests.RequestException:
        return False


def is_morning_run() -> bool:
    """The workflow passes the cron line that fired; hours 2 and 3 UTC are the morning slots."""
    parts = os.environ.get("CRON", "").split()
    return len(parts) == 5 and parts[1] in ("2", "3")


def skip(reason: str):
    print(reason + "; nothing sent.")
    set_output(False)


def send_saved():
    """Send the message that the build step saved (runs after the page has deployed)."""
    with open(OUTBOX, encoding="utf-8") as f:
        send_telegram(None, text=json.load(f)["text"])


def send_sample():
    """Send the latest message to the first private chat only. Channels and groups have negative
    ids and are skipped. The page isn't touched, so scheduled messages still go out as usual."""
    ids = [c.strip() for c in os.environ.get("TELEGRAM_CHAT_ID", "").replace(";", ",").split(",")]
    private = [c for c in ids if c.isdigit()]
    if not private:
        sys.exit("No private chat id in TELEGRAM_CHAT_ID; nothing sent")
    os.environ["TELEGRAM_CHAT_ID"] = private[0]
    today = datetime.now(IST).date()
    res = enrich(compute(last_trading_days(4, end=today)), end=today)
    text = "<i>SAMPLE \u00B7 sent only to you</i>\n\n" + telegram_message(res, os.environ.get("PAGE_URL"))
    send_telegram(None, text=text)


def main():
    if "--check" in sys.argv:
        sys.exit(check())
    if "--send" in sys.argv:
        return send_saved()
    if "--sample" in sys.argv:
        return send_sample()
    now = datetime.now(IST)
    today = now.date()
    scheduled = os.environ.get("SCHEDULED") == "true"
    morning = scheduled and is_morning_run()
    if morning:
        if now.hour >= MORNING_UNTIL_HOUR:
            return skip("Too late for the morning reminder")
        if page_has(f'"morning_sent": "{today}"'):
            return skip("This morning's reminder was already sent")
        wait = (now.replace(hour=MORNING_AT[0], minute=MORNING_AT[1], second=0, microsecond=0) - now).total_seconds()
        if wait > 0:
            print(f"Waiting {wait / 60:.0f} min until 8:30 AM IST", flush=True)
            time.sleep(wait)
    try:
        days = last_trading_days(4, end=today)
    except requests.RequestException as e:
        if scheduled:
            # NSE didn't answer even after retries; the next scheduled run tries again.
            print(f"::warning::NSE could not be reached ({type(e).__name__}); the next run will try again")
            return skip("NSE could not be reached")
        raise
    if len(days) < 2:
        sys.exit("Not enough trading days found")
    # Evening runs: send only when today's file is out, and only once per day.
    if scheduled and not morning:
        if days[-1][0] != today:
            return skip(f"Today's NSE file is not out yet (latest {days[-1][0]})")
        if page_has(f'"latest": "{today.strftime("%d %b")}"'):
            return skip("Today's data was already sent by an earlier run")
    res = enrich(compute(days), end=today)
    res["summary"] = text_summary(res)
    res["generated"] = datetime.now(IST).strftime("%d %b %Y %I:%M %p IST")
    # A manual rebuild keeps the marker, so the morning reminder isn't sent twice.
    if morning or page_has(f'"morning_sent": "{today}"'):
        res["morning_sent"] = str(today)
    build_site(res)
    if os.environ.get("DEFER_SEND") == "true":
        with open(OUTBOX, "w", encoding="utf-8") as f:
            json.dump({"text": telegram_message(res, os.environ.get("PAGE_URL"), morning)}, f)
        print("Message saved; it is sent after the page deploys")
    else:
        send_telegram(res, os.environ.get("PAGE_URL"), morning)
    set_output(True)


if __name__ == "__main__":
    main()
