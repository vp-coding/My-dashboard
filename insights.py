"""Extra context on top of nse_data.compute():

- Nifty 50 close, % change and the price + open-interest "buildup" label
- Running hit rate of the strength method (how often it called the next day right)
- 20-day context: FII index futures long% extremes and buying/selling streaks

Everything comes from NSE's public archive files and is cached in ./cache.
"""
from __future__ import annotations

import csv
import io
import os
from datetime import date, timedelta

import requests

from nse_data import CACHE, HEADERS, PARTICIPANTS, compute, fetch_day

IDX_URL = "https://archives.nseindia.com/content/indices/ind_close_all_{d}.csv"
HISTORY_CAL_DAYS = 270      # look-back for the hit rate (about 9 months)
CONTEXT_DAYS = 20           # look-back for extremes and streaks (trading days)
MIN_STREAK = 3


def nifty_close(d: date, s: requests.Session | None = None) -> float | None:
    os.makedirs(CACHE, exist_ok=True)
    key = d.strftime("%d%m%Y")
    path = os.path.join(CACHE, f"ind_close_all_{key}.csv")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            text = f.read()
    else:
        try:
            r = (s or requests).get(IDX_URL.format(d=key), headers=HEADERS, timeout=20)
        except requests.RequestException:
            return None
        if r.status_code != 200 or "Nifty 50" not in r.text:
            return None
        text = r.text
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    for row in csv.reader(io.StringIO(text)):
        if row and row[0].strip() == "Nifty 50":
            return float(row[5])
    return None


def history(end: date, cal_days: int = HISTORY_CAL_DAYS):
    """[(date, participant data, nifty close or None)] oldest first."""
    s = requests.Session()
    out = []
    d = end - timedelta(days=cal_days)
    while d <= end:
        if d.weekday() < 5:
            try:
                data = fetch_day(d, s)
            except requests.RequestException:
                data = None
            if data:
                out.append((d, data, nifty_close(d, s)))
        d += timedelta(days=1)
    return out


def buildup(price_chg: float, oi_chg: int) -> str:
    if price_chg > 0 and oi_chg > 0:
        return "Long buildup"
    if price_chg < 0 and oi_chg > 0:
        return "Short buildup"
    if price_chg > 0 and oi_chg < 0:
        return "Short covering"
    if price_chg < 0 and oi_chg < 0:
        return "Long unwinding"
    return "No clear buildup"


BUILDUP_VIEW = {"Long buildup": "Bullish", "Short covering": "Bullish",
                "Short buildup": "Bearish", "Long unwinding": "Bearish"}


def hit_rate(hist_res, dates, closes):
    """How often the strength method's call matched the next day's Nifty move."""
    n = h = 0
    for i, day in enumerate(hist_res["daily"]):
        if i + 2 >= len(dates):
            break
        a, b = closes[i + 1], closes[i + 2]
        v = day["strength_conclusion"]
        if a is None or b is None or v not in ("Bullish", "Bearish"):
            continue
        n += 1
        h += (v == "Bullish") == (b > a)
    return {"right": h, "total": n, "pct": round(100 * h / n) if n else None,
            "since": dates[0].strftime("%d %b %Y") if dates else None}


def streaks(hist_res, who=("FII", "Pro")):
    """Runs of net buying or selling, ending on the latest day, of MIN_STREAK days or more."""
    notes = []
    daily = hist_res["daily"]
    for p in who:
        for si, row in enumerate(daily[-1]["participants"][p]["rows"]):
            sign = (row["chg_net"] > 0) - (row["chg_net"] < 0)
            if sign == 0:
                continue
            run = 0
            for day in reversed(daily):
                c = day["participants"][p]["rows"][si]["chg_net"]
                if ((c > 0) - (c < 0)) != sign:
                    break
                run += 1
            if run >= MIN_STREAK:
                verb = "bought" if sign > 0 else "sold"
                good = sign * (-1 if "Put" in row["segment"] else 1)
                notes.append({"text": f"{p} {verb} {row['segment'].lower()}s {run} days in a row",
                              "days": run, "tone": "Bullish" if good > 0 else "Bearish"})
    return sorted(notes, key=lambda x: -x["days"])


def extremes(hist_res):
    """Where today's bullish share sits within the last CONTEXT_DAYS, per participant (index futures)."""
    notes = []
    for p in ("FII", "Pro", "Client"):
        series = [v for v in hist_res["segments"]["Index Future"][p]["long_pct"][-CONTEXT_DAYS:] if v is not None]
        if len(series) < 5:
            continue
        now = series[-1]
        if now <= min(series):
            notes.append({"text": f"{p} index futures long% at a {len(series)}-day low ({now:.0f}%)", "tone": "Bearish", "days": 99})
        elif now >= max(series):
            notes.append({"text": f"{p} index futures long% at a {len(series)}-day high ({now:.0f}%)", "tone": "Bullish", "days": 99})
    return notes


def enrich(res, end: date | None = None):
    """Add nifty, buildup, hit rate and context notes to a compute() result (in place)."""
    end = end or date.today()
    hist = history(end)
    dates = [d for d, _, _ in hist]
    closes = [c for _, _, c in hist]
    hist_res = compute([(d, x) for d, x, _ in hist])

    # Nifty + buildup for each displayed day pair
    close_by_label = {d.strftime("%d %b"): c for d, _, c in hist}
    oi_by_label = {d.strftime("%d %b"): x["TOTAL"]["fut_idx_long"] for d, x, _ in hist if "TOTAL" in x}
    labels = res["dates"]
    for i, day in enumerate(res["daily"]):
        cur, prev = labels[i + 1], labels[i]
        c1, c0 = close_by_label.get(cur), close_by_label.get(prev)
        o1, o0 = oi_by_label.get(cur), oi_by_label.get(prev)
        if c1 and c0:
            chg = c1 - c0
            day["nifty"] = {"close": c1, "chg": round(chg, 2), "pct": round(100 * chg / c0, 2)}
            if o1 is not None and o0 is not None:
                day["nifty"]["oi_chg"] = o1 - o0
                day["buildup"] = buildup(chg, o1 - o0)
                day["buildup_view"] = BUILDUP_VIEW.get(day["buildup"], "Neutral")

    res["hit_rate"] = hit_rate(hist_res, dates, closes)
    notes = extremes(hist_res) + streaks(hist_res)
    res["context"] = [{"text": n["text"], "tone": n["tone"]} for n in notes[:4]]
    return res
