"""Scan Nifty 100 + Midcap 150 + Smallcap 250 and write fundamentals.json.
Test:  python fundamentals_scan.py --limit 10     Full: python fundamentals_scan.py
Needs: pip install yfinance pandas requests"""
import argparse, io, json, math, sys, time
from datetime import datetime, timedelta, timezone
import pandas as pd, requests, yfinance as yf

LISTS = {"Large": "ind_nifty100list.csv", "Mid": "ind_niftymidcap150list.csv",
         "Small": "ind_niftysmallcap250list.csv"}
BASES = ["https://nsearchives.nseindia.com/content/indices/",
         "https://niftyindices.com/IndexConstituent/"]

def universe():
    out = []
    for seg, name in LISTS.items():
        for base in BASES:
            try:
                r = requests.get(base + name, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
                r.raise_for_status()
                df = pd.read_csv(io.StringIO(r.text))
                out += [(s, n, i, seg) for s, n, i in zip(df["Symbol"], df["Company Name"], df["Industry"])]
                break
            except Exception as e:
                print("List failed:", base + name, e)
        else:
            sys.exit("Could not download " + name)
    return out

def num(x):
    try:
        x = float(x)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None

ALIASES = {"Total Revenue": ["Total Revenue", "Operating Revenue", "Revenue"],
           "Net Income": ["Net Income", "Net Income Common Stockholders"]}

def find(df, name):
    """The row label in df for name, ignoring spaces and capitals."""
    if df is None or df.empty:
        return None
    have = {str(i).replace(" ", "").lower(): i for i in df.index}
    for n in ALIASES.get(name, [name]):
        label = have.get(n.replace(" ", "").lower())
        if label is not None and df.loc[label].notna().any():
            return label
    return None

def row(df, name):
    """Statement row, oldest to newest, keeping gaps as None."""
    name = find(df, name)
    if name is None:
        return []
    return [num(v) for v in df.loc[name].sort_index()]

def cagr(v):
    while v and v[0] is None:  # Yahoo often leaves the oldest year empty
        v = v[1:]
    if len(v) < 3 or v[0] is None or v[-1] is None or v[0] <= 0 or v[-1] <= 0:
        return None
    return ((v[-1] / v[0]) ** (1 / (len(v) - 1)) - 1) * 100

def yoy(df, name):
    """Latest quarter against the same quarter a year earlier, matched by date."""
    name = find(df, name)
    if name is None:
        return None
    s = df.loc[name].dropna().sort_index()
    if s.empty:
        return None
    last = s.index[-1]
    old = [v for d, v in s.items() if 350 <= (last - d).days <= 380]
    return (s.iloc[-1] / old[0] - 1) * 100 if old and old[0] > 0 else None

def pct(x):
    return None if x is None else x * 100

# key: (pillar, weight, bad value, good value)
RULES = {"roe": ("Quality", 15, 5, 22), "margin": ("Quality", 10, 3, 20),
         "debt_equity": ("Health", 12, 1.5, 0.1), "cash_conversion": ("Health", 13, 0.3, 1.1),
         "rev_cagr": ("Growth", 10, 0, 18), "pat_cagr": ("Growth", 10, 0, 22),
         "q_sales": ("Growth", 4, 0, 20), "q_profit": ("Growth", 6, -5, 25),
         "pe": ("Valuation", 10, 70, 18), "pb": ("Valuation", 4, 12, 2),
         "ev_ebitda": ("Valuation", 6, 40, 12)}

def score(m, financial):
    skip = {"debt_equity", "cash_conversion", "ev_ebitda", "margin"} if financial else set()
    got, have, total = {}, {}, 0
    for k, (p, w, bad, good) in RULES.items():
        if k in skip:
            continue
        total += w
        v = m.get(k)
        if v is None:
            continue
        if k in ("pe", "pb", "ev_ebitda") and v <= 0:
            f = 0
        else:
            f = max(0, min(1, (v - bad) / (good - bad)))
        got[p] = got.get(p, 0) + f * w
        have[p] = have.get(p, 0) + w
    if not have:
        return None, {}, 0
    cover = round(100 * sum(have.values()) / total)
    return (round(100 * sum(got.values()) / sum(have.values())),
            {p: round(100 * got[p] / have[p]) for p in have}, cover)

def analyse(sym, name, industry, seg):
    t = yf.Ticker(sym + ".NS")
    info, inc, bal, cf, q = t.info, t.income_stmt, t.balance_sheet, t.cashflow, t.quarterly_income_stmt
    h = t.history(period="1y", auto_adjust=False)["Close"].dropna()
    if h.empty:
        raise ValueError("no price data")
    financial = industry == "Financial Services"
    rev, pat = row(inc, "Total Revenue"), row(inc, "Net Income")
    if not rev and inc is not None and not inc.empty:
        print("No revenue row for", sym, "- labels:", [str(i) for i in inc.index if "Rev" in str(i)])
    cfo, eq = row(cf, "Operating Cash Flow"), row(bal, "Stockholders Equity")
    debt = row(bal, "Total Debt")
    pairs = [(c, p) for c, p in zip(cfo[-3:], pat[-3:]) if c is not None and p is not None]
    profit = sum(p for _, p in pairs)
    price = float(h.iloc[-1])
    dma200 = float(h.tail(200).mean()) if len(h) >= 200 else None
    m = {"roe": pct(num(info.get("returnOnEquity"))),
         "margin": pct(num(info.get("profitMargins"))),
         "debt_equity": debt[-1] / eq[-1] if debt and eq and debt[-1] is not None and eq[-1] and eq[-1] > 0 else None,
         "cash_conversion": sum(c for c, _ in pairs) / profit if pairs and profit > 0 else None,
         "rev_cagr": cagr(rev), "pat_cagr": cagr(pat),
         "q_sales": yoy(q, "Total Revenue"), "q_profit": yoy(q, "Net Income"),
         "pe": num(info.get("trailingPE")), "pb": num(info.get("priceToBook")),
         "ev_ebitda": num(info.get("enterpriseToEbitda"))}
    total, pillars, cover = score(m, financial)
    flags = []
    if eq and eq[-1] is not None and eq[-1] <= 0: flags.append("Negative net worth")
    if pat and pat[-1] is not None and pat[-1] < 0: flags.append("Loss in latest year")
    if not financial:
        if m["debt_equity"] and m["debt_equity"] > 1.5: flags.append("High debt")
        if pairs and profit > 0 and m["cash_conversion"] < 0.5: flags.append("Weak cash flow vs profit")
    if m["q_profit"] is not None and m["q_profit"] < -20: flags.append("Quarterly profit down over 20%")
    if total is None or cover < 70: verdict = "Not enough data"
    elif total >= 70 and not flags and m["rev_cagr"] is not None and m["pat_cagr"] is not None: verdict = "Shortlist"
    elif total >= 55: verdict = "Watchlist"
    else: verdict = "Weak"
    years = [str(d.year) for d in sorted(inc.columns)] if not inc.empty else []
    return {"sym": sym, "name": name, "industry": industry, "seg": seg,
            "price": round(price, 2), "score": total, "cover": cover, "pillars": pillars,
            "verdict": verdict, "flags": flags,
            "from_high": round((price / float(h.max()) - 1) * 100, 1),
            "dma200": round(dma200, 2) if dma200 else None,
            "about": (info.get("longBusinessSummary") or "")[:600],
            "metrics": {k: None if v is None else round(v, 2) for k, v in m.items()},
            "years": years, "revenue": [None if v is None else round(v / 1e7) for v in rev],
            "profit": [None if v is None else round(v / 1e7) for v in pat]}

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int)
    a = ap.parse_args()
    stocks = universe()[:a.limit]
    done, failed = [], []
    for i, s in enumerate(stocks, 1):
        for attempt in range(3):
            try:
                done.append(analyse(*s))
                break
            except Exception as e:
                if attempt == 2: failed.append(s[0]); print("Failed", s[0], e)
                else: time.sleep(10 * (attempt + 1))
        print(f"{i}/{len(stocks)} {s[0]}")
        time.sleep(1)
    if len(done) < 0.8 * len(stocks):
        sys.exit(f"Only {len(done)} of {len(stocks)} fetched; old file kept.")
    now = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%d %b %Y %H:%M IST")
    with open("fundamentals.json", "w") as f:
        json.dump({"updated": now, "failed": failed, "stocks": done}, f, allow_nan=False)
    print("Saved", len(done), "stocks; failed", len(failed))
