"""Fetch NSE participant-wise F&O open interest and compute the dashboard metrics.

Source: https://archives.nseindia.com/content/nsccl/fao_participant_oi_DDMMYYYY.csv
(the same file the Excel Power Query uses). Files are cached in ./cache so each
day is downloaded only once. Weekends/holidays are skipped automatically: a
missing file (404) just means no trading that day.
"""
from __future__ import annotations

import csv
import io
import os
import time
from datetime import date, datetime, timedelta

import requests

BASE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(BASE, "cache")
URL = "https://archives.nseindia.com/content/nsccl/fao_participant_oi_{d}.csv"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "text/csv,*/*",
}

PARTICIPANTS = ["Client", "DII", "FII", "Pro"]
COLS = [
    "fut_idx_long", "fut_idx_short", "fut_stk_long", "fut_stk_short",
    "opt_idx_call_long", "opt_idx_put_long", "opt_idx_call_short", "opt_idx_put_short",
    "opt_stk_call_long", "opt_stk_put_long", "opt_stk_call_short", "opt_stk_put_short",
    "total_long", "total_short",
]
# segment -> (long column, short column, sign: +1 bullish when net long rises, -1 for puts)
SEGMENTS = {
    "Index Future": ("fut_idx_long", "fut_idx_short", 1),
    "Index Call": ("opt_idx_call_long", "opt_idx_call_short", 1),
    "Index Put": ("opt_idx_put_long", "opt_idx_put_short", -1),
    "Stock Future": ("fut_stk_long", "fut_stk_short", 1),
    "Stock Call": ("opt_stk_call_long", "opt_stk_call_short", 1),
    "Stock Put": ("opt_stk_put_long", "opt_stk_put_short", -1),
}
# Method 2 threshold: a shift of at least this many percentage points in a
# participant's bullish share counts as a move; smaller shifts are Neutral.
STRENGTH_PP = 0.5


def _parse(text: str) -> dict:
    rows = list(csv.reader(io.StringIO(text)))
    out = {}
    for r in rows:
        if r and r[0].strip() in PARTICIPANTS + ["TOTAL"]:
            out[r[0].strip()] = {c: int(float(v)) for c, v in zip(COLS, r[1:15])}
    if not all(p in out for p in PARTICIPANTS):
        raise ValueError("unexpected CSV layout")
    return out


def _get(s: requests.Session, url: str, tries: int = 3) -> requests.Response:
    """GET with a few retries: NSE's archive server sometimes drops a connection or
    answers 5xx for a moment, which used to crash the whole run."""
    for attempt in range(1, tries + 1):
        try:
            r = s.get(url, headers=HEADERS, timeout=20)
            if r.status_code < 500:
                return r
            err = requests.HTTPError(f"NSE answered {r.status_code}", response=r)
        except requests.RequestException as e:
            err = e
        if attempt < tries:
            time.sleep(5 * attempt)
    raise err


def fetch_day(d: date, session: requests.Session | None = None) -> dict | None:
    """Return parsed data for a date, or None if NSE has no file (holiday / not yet published)."""
    os.makedirs(CACHE, exist_ok=True)
    key = d.strftime("%d%m%Y")
    path = os.path.join(CACHE, f"fao_participant_oi_{key}.csv")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return _parse(f.read())
    s = session or requests.Session()
    r = _get(s, URL.format(d=key))
    if r.status_code == 404 or "Client" not in r.text:
        return None
    r.raise_for_status()
    data = _parse(r.text)  # validate before caching
    with open(path, "w", encoding="utf-8") as f:
        f.write(r.text)
    return data


def last_trading_days(n: int = 4, end: date | None = None, max_back: int = 20):
    """Walk back from `end` (default today) and collect the last n days NSE published."""
    end = end or date.today()
    s = requests.Session()
    days = []
    d = end
    for _ in range(max_back):
        if d.weekday() < 5:
            data = fetch_day(d, s)
            if data:
                days.append((d, data))
                if len(days) == n:
                    break
        d -= timedelta(days=1)
    return list(reversed(days))  # oldest first


def _view(x, eps=0):
    return "Bullish" if x > eps else "Bearish" if x < -eps else "Neutral"


VAL = {"Bullish": 1, "Bearish": -1, "Neutral": 0}


def compute(days):
    """Build everything the dashboard shows. `days` is oldest-first [(date, data), ...].

    Method 1 (your sheet's method): for each participant and segment, net change =
    change in long - change in short. Buying = +1 vote, selling = -1 vote; for puts
    the vote is inverted. Sum of the 6 votes gives the participant's view.

    Method 2 (position strength): for each participant and segment, the bullish
    share of their position = long / (long + short) for futures and calls, and
    short / (long + short) for puts (put writers are bullish). The day's shift in
    that share, in percentage points, is comparable across segments and sizes.
    """
    labels = [d.strftime("%d %b") for d, _ in days]
    result = {"dates": labels, "latest": labels[-1] if labels else None,
              "segments": {}, "segment_sign": {k: v[2] for k, v in SEGMENTS.items()}}

    for seg, (lc, sc, sign) in SEGMENTS.items():
        seg_out = {}
        for p in PARTICIPANTS:
            longs = [data[p][lc] for _, data in days]
            shorts = [data[p][sc] for _, data in days]
            net = [l - s for l, s in zip(longs, shorts)]
            diff = lambda xs: [None] + [xs[i] - xs[i - 1] for i in range(1, len(xs))]
            long_pct = [round(100 * l / (l + s), 2) if l + s else None for l, s in zip(longs, shorts)]
            bull_pct = [None if v is None else (v if sign > 0 else round(100 - v, 2)) for v in long_pct]
            bull_shift = [None] + [
                None if bull_pct[i] is None or bull_pct[i - 1] is None else round(bull_pct[i] - bull_pct[i - 1], 2)
                for i in range(1, len(days))]
            seg_out[p] = {
                "long": longs, "short": shorts, "net": net,
                "chg_long": diff(longs), "chg_short": diff(shorts), "chg_net": diff(net),
                "long_pct": long_pct, "bull_pct": bull_pct, "bull_shift": bull_shift,
            }
        result["segments"][seg] = seg_out

    def action(chg, side):
        if chg is None or chg == 0:
            return ""
        if side == "long":
            return "Long added" if chg > 0 else "Long closed"
        return "Short added" if chg > 0 else "Short closed"

    daily = []
    for i in range(1, len(days)):
        day = {"date": labels[i], "participants": {}}
        for p in PARTICIPANTS:
            rows, score, shifts = [], 0, []
            for seg, (lc, sc, sign) in SEGMENTS.items():
                v = result["segments"][seg][p]
                cn = v["chg_net"][i]
                vote = (1 if cn > 0 else -1 if cn < 0 else 0) * sign
                score += vote
                sh = v["bull_shift"][i]
                if sh is not None:
                    shifts.append(sh)
                rows.append({
                    "segment": seg,
                    "chg_long": v["chg_long"][i], "chg_short": v["chg_short"][i], "chg_net": cn,
                    "long_action": action(v["chg_long"][i], "long"),
                    "short_action": action(v["chg_short"][i], "short"),
                    "net_action": "Bought net" if cn > 0 else "Sold net" if cn < 0 else "",
                    "vote": vote,
                    "bull_pct": v["bull_pct"][i], "bull_shift": sh,
                    "strength_view": _view(sh or 0, STRENGTH_PP),
                })
            strength = round(sum(shifts) / len(shifts), 2) if shifts else 0
            day["participants"][p] = {
                "rows": rows, "score": score, "view": _view(score),
                "strength": strength, "strength_view": _view(strength, STRENGTH_PP),
            }
        P_ = day["participants"]
        # Overall = all four participants (method 1 views summed), as requested.
        total = sum(VAL[P_[p]["view"]] for p in PARTICIPANTS)
        day["overall_score"] = total
        day["conclusion"] = _view(total)
        # Your sheet's original rule, kept for reference.
        day["conclusion_fii_pro"] = _view(sum(VAL[P_[p]["view"]] for p in ("FII", "Pro")))
        # Method 2 overall: sum of the four participants' strength views.
        s_total = sum(VAL[P_[p]["strength_view"]] for p in PARTICIPANTS)
        day["strength_score"] = s_total
        day["strength_conclusion"] = _view(s_total)
        # Combined: both methods agree -> that view; otherwise Mixed.
        a, b = day["conclusion"], day["strength_conclusion"]
        day["final"] = a if a == b else ("Mixed" if "Neutral" not in (a, b) else (a if b == "Neutral" else b) + " (weak)")
        daily.append(day)
    result["daily"] = daily
    return result


def text_summary(res) -> str:
    """Short plain-text summary, for Telegram/WhatsApp later."""
    if not res.get("daily"):
        return "No data"
    d = res["daily"][-1]
    lines = [
        f"NSE Participant OI - {d['date']}",
        f"FINAL: {d['final']}",
        f"  Method 1 (net buy/sell votes, all participants): {d['conclusion']} ({d['overall_score']:+d})",
        f"  Method 2 (position strength): {d['strength_conclusion']} ({d['strength_score']:+d})",
        f"  FII + Pro only (old sheet rule): {d['conclusion_fii_pro']}",
        "",
    ]
    for p in ("FII", "Pro", "Client", "DII"):
        pv = d["participants"][p]
        lines.append(f"{p}: {pv['view']} (votes {pv['score']:+d}/6), strength {pv['strength']:+.2f} pts -> {pv['strength_view']}")
        for r in pv["rows"]:
            sh = "" if r["bull_shift"] is None else f", bull share {r['bull_shift']:+.2f} pts"
            lines.append(f"   {r['segment']}: {r['chg_net']:+,} ({r['net_action'] or 'flat'}{sh})")
    fii = res["segments"]["Index Future"]["FII"]
    lines.append("")
    lines.append(f"FII index futures long%: {fii['long_pct'][-1]}% (net {fii['net'][-1]:+,})")
    return "\n".join(lines)


if __name__ == "__main__":
    days = last_trading_days(4)
    print("Fetched:", [d.isoformat() for d, _ in days])
    print(text_summary(compute(days)))
