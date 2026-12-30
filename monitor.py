"""Gold robot: runs on GitHub every 15 minutes, saves data.json, sends phone alerts via ntfy."""
import json, os, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

DROP_STEP = 0.5  # alert at each 0.5% fall from the last morning/night report


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode()


def first(*sources):
    """Return the first source that works, else None."""
    for source in sources:
        try:
            return source()
        except Exception as e:
            print("source failed:", e)


def fred(series):
    lines = get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=" + series).strip().splitlines()[1:]
    rows = [l.split(",") for l in lines]
    return {d: float(v) for d, v in rows if v not in (".", "")}


def us_cpi():
    s = fred("CPIAUCNS")
    last = max(s)
    year_ago = str(int(last[:4]) - 1) + last[4:]
    return round((s[last] / s[year_ago] - 1) * 100, 1)


def yahoo_brent():
    d = json.loads(get("https://query1.finance.yahoo.com/v8/finance/chart/BZ=F"))
    return d["chart"]["result"][0]["meta"]["regularMarketPrice"]


def latest(series):
    s = fred(series)
    return s[max(s)]


def war_headline():
    q = urllib.parse.quote('(airstrike OR "military strike" OR invasion OR ceasefire) sourcelang:english')
    d = json.loads(get("https://api.gdeltproject.org/api/v2/doc/doc?mode=artlist&format=json&maxrecords=1&sort=datedesc&timespan=12h&query=" + q))
    return d["articles"][0]["title"]


def fetch():
    usd = first(lambda: float(json.loads(get("https://xaus.com/api/v1/spot"))["spot_usd_oz"]),
                lambda: float(json.loads(get("https://api.gold-api.com/price/XAU"))["price"]))
    inr = first(lambda: float(json.loads(get("https://open.er-api.com/v6/latest/USD"))["rates"]["INR"]))
    return {
        "gold": round(usd * inr / 31.1035 * 10) if usd and inr else None,  # rupees per 10g, no duty
        "crude": first(yahoo_brent, lambda: latest("DCOILBRENTEU")),
        "fed": first(lambda: latest("DFEDTARU")),
        "cpi": first(us_cpi),
        "war": first(war_headline),
    }


def reasons(new, old):
    """Plain-language causes, from what changed since the last report."""
    out = []

    def moved(key, limit):
        if new.get(key) is None or old.get(key) is None:
            return 0
        diff = new[key] - old[key]
        return 0 if abs(diff) < limit else (1 if diff > 0 else -1)

    if moved("crude", 1) > 0:
        out.append("Crude up: more inflation, so rate-hike fear (gold down)")
    if moved("crude", 1) < 0:
        out.append("Crude down: less inflation pressure (helps gold)")
    if moved("fed", 0.1) > 0:
        out.append("Fed raised rates: interest beats gold (gold down)")
    if moved("fed", 0.1) < 0:
        out.append("Fed cut rates: holding gold costs less (gold up)")
    if moved("cpi", 0.1) > 0:
        out.append("US inflation up: helps gold only if the Fed does not hike")
    if moved("cpi", 0.1) < 0:
        out.append("US inflation down: fewer hikes needed (helps gold)")
    return out or ["No big change in crude, Fed rate or inflation. Cause not clear from these."]



def decide(state, new, now, factor):
    """Send alerts only for significant gold price movements."""
    alerts = []

    gold = new.get("gold")

    if gold is None:
        return alerts

    ref = state.get("ref") or {}
    ref_gold = ref.get("gold")

    # Establish the first reference price.
    if ref_gold is None:
        state["ref"] = {"gold": gold}
        return alerts

    # Calculate percentage movement.
    change = (gold / ref_gold - 1) * 100

    # Alert only when gold moves 0.5% or more.
    if abs(change) >= DROP_STEP:
        direction = "UP" if change > 0 else "DOWN"

        message = (
            f"GOLD PRICE ALERT: {direction}\n"
            f"Movement: {abs(change):.2f}%\n"
            f"International gold: Rs {gold:,.0f} per 10g"
        )

        if factor:
            mcx_price = round(gold * factor)
            message += (
                f"\nEstimated MCX price: Rs {mcx_price:,} per 10g"
            )

        message += "\nGold Robot - Vigonomics"

        alerts.append(message)

        # Reset reference after sending an alert.
        state["ref"] = {"gold": gold}

    return alerts

    ref = state.get("ref")
    change = (gold / ref["gold"] - 1) * 100 if ref else 0
    price = f"about Rs {round(gold * factor):,}" if factor else "international price"

    slot = "night" if now.hour >= 22 else "morning" if 9 <= now.hour < 12 else None
    key = f"{now.date()} {slot}"
    if slot and state.get("slot") != key:
        word = "DOWN" if change < 0 else "UP"
        lines = [f"{slot.title()} report: gold {word} {abs(change):.2f}% ({price})"]
        if ref:
            lines += reasons(state, ref)
        if state.get("war"):
            lines.append("War news: " + state["war"])
        alerts.append("\n".join(lines))
        state["slot"] = key
        state["ref"] = {k: state.get(k) for k in ("gold", "crude", "fed", "cpi")}
        state["step"] = 0
    elif ref:
        step = int(-change / DROP_STEP)
        if step > state.get("step", 0):
            alerts.append("\n".join([f"Gold FALLING: {change:.2f}% ({price})"] + reasons(state, ref)))
            state["step"] = step
    else:
        state["ref"] = {k: state.get(k) for k in ("gold", "crude", "fed", "cpi")}
    return alerts


def send(text):
    urllib.request.urlopen(urllib.request.Request(
        "https://ntfy.sh/" + os.environ["NTFY_TOPIC"], data=text.encode(),
        headers={"Title": "Gold alert", "Priority": "high"}), timeout=30)


def main():
    try:
        with open("data.json") as f:
            state = json.load(f)
    except FileNotFoundError:
        state = {}
        send("Gold robot is connected. Alerts will arrive here.")
    now = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    new = fetch()
    for text in decide(state, new, now, float(os.environ.get("MCX_FACTOR") or 0)):
        send(text)
    state["checked"] = now.strftime("%d %b %H:%M IST")
    state["ok"] = {k: v is not None for k, v in new.items()}
    with open("data.json", "w") as f:
        json.dump(state, f, indent=1)
    print(state)


if __name__ == "__main__":
    main()
