"""Local web dashboard. Run:  python app.py   then open http://localhost:5000"""
from flask import Flask, jsonify, render_template, request

from insights import enrich
from nse_data import compute, last_trading_days, text_summary

app = Flask(__name__)
app.json.sort_keys = False  # keep category order as defined


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/data")
def data():
    n = max(2, min(int(request.args.get("days", 4)), 10))
    try:
        days = last_trading_days(n)
    except Exception as e:  # network / NSE errors
        return jsonify({"error": f"Could not fetch from NSE: {e}"}), 502
    if len(days) < 2:
        return jsonify({"error": "Not enough trading days found"}), 404
    res = enrich(compute(days))
    res["summary"] = text_summary(res)
    return jsonify(res)


if __name__ == "__main__":
    # host=0.0.0.0 lets a phone on the same Wi-Fi open http://<PC-IP>:5000
    app.run(host="0.0.0.0", port=5000, debug=False)
