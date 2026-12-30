
"""Gold Robot - Vigonomics
Gold monitoring, price movement alerts and ntfy notifications.
"""

import csv
import io
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from datetime import datetime, timedelta, timezone


DROP_STEP = 0.5
IST = timezone(timedelta(hours=5, minutes=30))


def get(url, retries=3):
    """Download data with retry and HTTP 429 handling."""

    headers = {"User-Agent": "Vigonomics-GoldRobot/2.0"}

    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)

            with urllib.request.urlopen(req, timeout=30) as response:
                return response.read().decode("utf-8")

        except urllib.error.HTTPError as e:

            if e.code == 429 or e.code >= 500:
                retry_after = e.headers.get("Retry-After", "")
                try:
                    delay = min(int(retry_after), 20)
                except (ValueError, TypeError):
                    delay = 3 * (attempt + 1)

                print(f"HTTP {e.code}: retrying in {delay}s")
                if attempt < retries - 1:
                    time.sleep(delay)
                    continue

            raise

        except (urllib.error.URLError, TimeoutError, OSError) as e:

            print(f"Request failed: {e}")

            if attempt < retries - 1:
                time.sleep(3 * (attempt + 1))
            else:
                raise


def first(*sources):
    """Try backup sources when one fails."""

    for source in sources:
        try:
            value = source()
            if value is not None:
                return value
        except Exception as e:
            print("Source failed:", e)

    return None


def fred(series):
    url = (
        "https://fred.stlouisfed.org/graph/fredgraph.csv?id="
        + urllib.parse.quote(series)
    )

    content = get(url)
    rows = csv.reader(io.StringIO(content))
    next(rows, None)

    data = {}

    for row in rows:
        if len(row) >= 2 and row[1] not in (".", ""):
            try:
                data[row[0]] = float(row[1])
            except ValueError:
                continue

    if not data:
        raise ValueError(f"No FRED data for {series}")

    return data


def latest(series):
    data = fred(series)
    return data[max(data)]


def us_cpi():
    data = fred("CPIAUCNS")
    last = max(data)

    year_ago = (
        str(int(last[:4]) - 1) + last[4:]
    )

    if year_ago not in data:
        raise ValueError("Previous-year CPI unavailable")

    return round(
        (data[last] / data[year_ago] - 1) * 100, 1
    )


def yahoo_brent():
    data = json.loads(
        get("https://query1.finance.yahoo.com/v8/finance/chart/BZ=F")
    )

    price = data["chart"]["result"][0]["meta"]["regularMarketPrice"]

    if price is None:
        raise ValueError("Brent price unavailable")

    return float(price)


def war_headline():
    query = urllib.parse.quote(
        '(airstrike OR "military strike" OR invasion OR ceasefire) sourcelang:english'
    )

    url = (
        "https://api.gdeltproject.org/api/v2/doc/doc"
        "?mode=artlist&format=json&maxrecords=1"
        "&sort=datedesc&timespan=12h&query=" + query
    )

    data = json.loads(get(url))

    articles = data.get("articles", [])

    if not articles:
        raise ValueError("No recent war headlines")

    return articles[0]["title"]


def fetch():

    usd = first(
        lambda: float(
            json.loads(
                get("https://xaus.com/api/v1/spot")
            )["spot_usd_oz"]
        ),
        lambda: float(
            json.loads(
                get("https://api.gold-api.com/price/XAU")
            )["price"]
        )
    )

    inr = first(
        lambda: float(
            json.loads(
                get("https://open.er-api.com/v6/latest/USD")
            )["rates"]["INR"]
        )
    )

    gold = (
        round(usd * inr / 31.1035 * 10)
        if usd is not None and inr is not None
        else None
    )

    return {
        "gold": gold,
        "crude": first(
            yahoo_brent,
            lambda: latest("DCOILBRENTEU")
        ),
        "fed": first(
            lambda: latest("DFEDTARU")
        ),
        "cpi": first(us_cpi),
        "war": first(war_headline),
    }


def decide(state, new, now, factor):
    """Generate gold price movement alerts."""

    alerts = []

    gold = new.get("gold")

    if gold is None:
        print("Gold unavailable. Skipping price alert.")
        return alerts

    ref = state.get("ref") or {}
    ref_gold = ref.get("gold")

    # First successful run establishes reference.
    if ref_gold is None:
        state["ref"] = {"gold": gold}
        print("Initial gold reference established.")
        return alerts

    change = (gold / ref_gold - 1) * 100

    if abs(change) >= DROP_STEP:

        direction = "UP" if change > 0 else "DOWN"

        message = (
            f"GOLD PRICE ALERT: {direction}\n"
            f"Movement: {abs(change):.2f}%\n"
            f"International gold: Rs {gold:,.0f} per 10g"
        )

        if factor > 0:
            mcx = round(gold * factor)

            message += (
                f"\nEstimated MCX price: Rs {mcx:,} per 10g"
            )

        message += (
            "\nReference: Rs "
            f"{ref_gold:,.0f} per 10g"
            "\nGold Robot - Vigonomics"
        )

        alerts.append(message)

        # New reference after significant movement.
        state["ref"] = {"gold": gold}

        print(f"Gold movement detected: {change:.2f}%")

    else:
        print(f"Gold movement: {change:.2f}% - No alert.")

    return alerts


def send(message):

    topic = os.environ.get("NTFY_TOPIC", "").strip()

    if not topic:
        raise ValueError("NTFY_TOPIC secret is missing")

    url = "https://ntfy.sh/" + urllib.parse.quote(
        topic, safe=""
    )

    request = urllib.request.Request(
        url,
        data=message.encode("utf-8"),
        headers={
            "Title": "Gold Robot - Vigonomics",
            "Priority": "high",
            "Content-Type": "text/plain; charset=utf-8"
        },
        method="POST"
    )

    with urllib.request.urlopen(request, timeout=30) as response:
        print("Notification sent:", response.status)


def main():

    try:
        with open("data.json", "r") as file:
            state = json.load(file)

    except FileNotFoundError:
        state = {}

    now = datetime.now(IST)

    print("Gold Robot started:", now.isoformat())

    new = fetch()

    # Update only values received successfully.
    for key, value in new.items():
        if value is not None:
            state[key] = value

    # Check current data availability.
    
    state["ok"] = {
        key: value is not None
        for key, value in new.items()
    }

    # Save successful gold observations for the dashboard chart.
    history = state.get("history", [])
    if not isinstance(history, list):
        history = []

    if new.get("gold") is not None:
        observed_at = now.isoformat(timespec="seconds")
        history.append({
            "time": observed_at,
            "gold": int(new["gold"])
        })
        state["gold_updated"] = observed_at

    # Keep the latest 288 observations (approximately 3 days).
    state["history"] = history[-288:]

    factor = float(
        os.environ.get("MCX_FACTOR") or 0
    )

    state["mcx_factor"] = factor if factor > 0 else None

    last_gold = state.get("gold")
    state["mcx_estimate"] = (
        round(last_gold * factor)
        if last_gold is not None and factor > 0
        else None
    )


    alerts = decide(state, new, now, factor)

    for message in alerts:
        send(message)

    state["checked"] = now.strftime(
        "%d %b %H:%M IST"
    )

    # Save safely.
    temp_file = "data.json.tmp"

    with open(temp_file, "w") as file:
        json.dump(state, file, indent=2)

    os.replace(temp_file, "data.json")

    print("Gold Robot completed successfully.")
    print(json.dumps(state, indent=2))


if __name__ == "__main__":
    main()
