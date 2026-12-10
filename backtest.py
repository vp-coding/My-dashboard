"""Backtest: does the participant-OI verdict predict Nifty's next-day move?

python backtest.py 180   -> look back ~180 calendar days
"""
import csv
import io
import os
import sys
from datetime import date, timedelta

import requests

from nse_data import CACHE, HEADERS, compute, fetch_day

IDX_URL = "https://archives.nseindia.com/content/indices/ind_close_all_{d}.csv"


def nifty_close(d: date, s: requests.Session):
    key = d.strftime("%d%m%Y")
    path = os.path.join(CACHE, f"ind_close_all_{key}.csv")
    if os.path.exists(path):
        text = open(path, encoding="utf-8").read()
    else:
        r = s.get(IDX_URL.format(d=key), headers=HEADERS, timeout=20)
        if r.status_code != 200 or "Nifty 50" not in r.text:
            return None
        text = r.text
        open(path, "w", encoding="utf-8").write(text)
    for row in csv.reader(io.StringIO(text)):
        if row and row[0].strip() == "Nifty 50":
            return float(row[5])
    return None


def main(back_days=180):
    s = requests.Session()
    end = date.today()
    days, closes = [], {}
    d = end - timedelta(days=back_days)
    while d <= end:
        if d.weekday() < 5:
            data = fetch_day(d, s)
            if data:
                c = nifty_close(d, s)
                if c:
                    days.append((d, data))
                    closes[d] = c
        d += timedelta(days=1)
    res = compute(days)
    dates = [d for d, _ in days]
    # daily[i] compares dates[i+1] vs dates[i]; its verdict is known on dates[i+1] evening,
    # so the "next move" is close(dates[i+2]) vs close(dates[i+1]).
    signals = {}
    def add(name, view, move):
        if view in ("Bullish", "Bearish"):
            hit = (view == "Bullish") == (move > 0)
            n, h = signals.get(name, (0, 0))
            signals[name] = (n + 1, h + hit)
    ups = 0
    for i, day in enumerate(res["daily"]):
        if i + 2 >= len(dates):
            break
        move = closes[dates[i + 2]] - closes[dates[i + 1]]
        ups += move > 0
        add("Method 1 votes, all participants", day["conclusion"], move)
        add("Old rule: FII + Pro", day["conclusion_fii_pro"], move)
        add("Method 2 strength, all", day["strength_conclusion"], move)
        add("Final (both agree)", day["final"], move)
        for p in ("FII", "Pro", "Client", "DII"):
            add(f"{p} votes alone", day["participants"][p]["view"], move)
            add(f"{p} strength alone", day["participants"][p]["strength_view"], move)
        fut = day["participants"]["FII"]["rows"][0]["chg_net"]
        add("FII index futures net change alone", "Bullish" if fut > 0 else "Bearish" if fut < 0 else "", move)
        cl = day["participants"]["Client"]["view"]
        add("Client votes, contrarian", {"Bullish": "Bearish", "Bearish": "Bullish"}.get(cl, ""), move)
    total = len(res["daily"]) - 1
    print(f"Trading days: {len(dates)} ({dates[0]} to {dates[-1]}), signals tested: {total}, Nifty up days: {ups}/{total} = {100*ups/total:.0f}%")
    for name, (n, h) in sorted(signals.items(), key=lambda kv: -kv[1][1] / max(kv[1][0], 1)):
        print(f"{name:40s} right {h:3d}/{n:3d} = {100*h/n:5.1f}%")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 180)
