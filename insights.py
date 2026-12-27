"""Extra context on top of nse_data.compute():

- Nifty 50 close, % change and the price + open-interest "buildup" label
- Running hit rate of the strength method (how often it called the next day right)
- 20-day context: FII index futures long% extremes and buying/selling streaks
- Positional view: the multi-day trend of FII stock futures positions
- Bias: the one daily conclusion shown on the page and in Telegram (FII + Pro)

The live option program reads the data in the published page, so keep the existing keys
even where the page itself no longer shows them.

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


POS_TREND_DAYS = 10    # trading days for the positional trend
POS_RECENT_DAYS = 3    # most recent days, to spot a stall or a turn
POS_TREND_PT = 1.3     # long% move (points) that counts as a trend: about the top/bottom 10% of 10-day moves
POS_TURN_PT = 0.5      # recent move against the trend that counts as a possible turn
POS_RANGE_DAYS = 60
POS_HORIZON = 10       # days ahead for the track record
# Result of the 3-year study (Dec 2023 to Dec 2026, see positional_study.py): Bullish/Bearish
# readings matched Nifty's direction 10 days later 133 times out of 254, i.e. no reliable edge.
POS_STUDY = {"right": 133, "total": 254, "pct": 52, "horizon_days": 10, "period": "Dec 2023 to Dec 2026"}
EXPIRY_DROP = 0.95     # market-wide stock futures OI falling over 5% in a day = expiry/rollover


def _pos_series(hist):
    """FII stock futures long%, with day-to-day moves zeroed on expiry/rollover days."""
    rows = [(d, x["FII"]["fut_stk_long"], x["FII"]["fut_stk_short"], x["TOTAL"]["fut_stk_long"])
            for d, x, _ in hist if "FII" in x and "TOTAL" in x]
    pct = [100 * l / (l + s) for _, l, s, _ in rows]
    move, lmove, smove, expiry = [0.0], [0.0], [0.0], [False]
    for i in range(1, len(rows)):
        exp = rows[i][3] < rows[i - 1][3] * EXPIRY_DROP
        expiry.append(exp)
        move.append(0.0 if exp else pct[i] - pct[i - 1])
        lmove.append(0.0 if exp else 100 * (rows[i][1] / rows[i - 1][1] - 1))
        smove.append(0.0 if exp else 100 * (rows[i][2] / rows[i - 1][2] - 1))
    return rows, pct, move, lmove, smove, expiry


def _pos_reading(move, i):
    trend = sum(move[i - POS_TREND_DAYS + 1:i + 1])
    recent = sum(move[i - POS_RECENT_DAYS + 1:i + 1])
    before = trend - recent
    if before >= POS_TREND_PT and recent <= -POS_TURN_PT:
        return "Caution", trend, recent, "FII were adding longs, but cut them in the last 3 days"
    if before <= -POS_TREND_PT and recent >= POS_TURN_PT:
        return "Caution", trend, recent, "FII were adding shorts, but covered in the last 3 days"
    if trend >= POS_TREND_PT and recent > -POS_TURN_PT:
        return ("Bullish", trend, recent, "FII keep adding longs" if recent >= 0.3
                else "FII added longs; the build-up has paused in the last 3 days")
    if trend <= -POS_TREND_PT and recent < POS_TURN_PT:
        return ("Bearish", trend, recent, "FII keep adding shorts" if recent <= -0.3
                else "FII added shorts; the build-up has paused in the last 3 days")
    return "Neutral", trend, recent, "No clear build-up in either direction"


def positional(hist):
    """Positional (multi-day) reading from FII stock futures. Describes the trend; it is not a forecast."""
    rows, pct, move, lmove, smove, expiry = _pos_series(hist)
    n = len(rows)
    if n < POS_TREND_DAYS + 1:
        return None
    reading, trend, recent, reason = _pos_reading(move, n - 1)
    win = pct[-POS_RANGE_DAYS:]
    # track record: did Nifty move the reading's way over the next POS_HORIZON days?
    close = {d: c for d, _, c in hist}
    right = total = 0
    for i in range(POS_TREND_DAYS, n - POS_HORIZON):
        r = _pos_reading(move, i)[0]
        c0, c1 = close.get(rows[i][0]), close.get(rows[i + POS_HORIZON][0])
        if r in ("Bullish", "Bearish") and c0 and c1:
            total += 1
            right += (c1 > c0) == (r == "Bullish")
    last5 = slice(n - 5, n)
    return {
        "data_date": rows[-1][0].isoformat(),
        "reading": reading,
        "reason": reason,
        "long_pct": round(pct[-1], 1),
        "trend_pts": round(trend, 2),
        "trend_days": POS_TREND_DAYS,
        "recent_pts": round(recent, 2),
        "range_60d": [round(min(win), 1), round(max(win), 1)],
        "longs_5d_pct": round(sum(lmove[last5]), 1),
        "shorts_5d_pct": round(sum(smove[last5]), 1),
        "expiry_in_window": any(expiry[n - POS_TREND_DAYS:]),
        "series": [{"date": rows[i][0].isoformat(), "long_pct": round(pct[i], 2)}
                   for i in range(max(0, n - 30), n)],
        "study": POS_STUDY,
        "record": {"right": right, "total": total, "horizon_days": POS_HORIZON,
                   "pct": round(100 * right / total) if total else None,
                   "since": rows[POS_TREND_DAYS][0].strftime("%d %b %Y")},
    }


BIAS_DAYS = 10    # trading days shown in the bias history


def bias_reason(fii: str, pro: str) -> str:
    """One plain sentence on why the FII + Pro bias reads as it does."""
    if fii == pro:
        return "FII and Pro both had no clear side" if fii == "Neutral" else f"FII and Pro were both {fii.lower()}"
    if "Neutral" not in (fii, pro):
        return f"FII were {fii.lower()} and Pro were {pro.lower()}: opposite sides, so neutral"
    lead, view = ("Pro", pro) if fii == "Neutral" else ("FII", fii)
    return f"{lead} were {view.lower()} and {'FII' if lead == 'Pro' else 'Pro'} had no clear side"


def bias(hist_res, closes):
    """The one daily bias: FII and Pro net positions. Same side = that side, opposite = Neutral;
    if only one of them is neutral, the other decides. Describes the day; it is not a forecast."""
    rows = []
    for i, day in enumerate(hist_res["daily"]):
        c0, c1 = closes[i], closes[i + 1]
        p = day["participants"]
        rows.append({"date": day["date"], "bias": day["conclusion_fii_pro"],
                     "fii": p["FII"]["view"], "fii_score": p["FII"]["score"],
                     "pro": p["Pro"]["view"], "pro_score": p["Pro"]["score"],
                     "nifty_pct": round(100 * (c1 / c0 - 1), 2) if c0 and c1 else None})
    if not rows:
        return None
    last = rows[-1]
    return {**last, "reason": bias_reason(last["fii"], last["pro"]), "history": rows[-BIAS_DAYS:]}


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
    res["positional"] = positional(hist)
    res["bias"] = bias(hist_res, closes)
    return res
