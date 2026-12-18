"""Long-term scanner: Nifty 500 stocks vs your 4 rules. Writes longterm_scan.json"""
import csv, io, json, re, sys, time, datetime
from urllib.parse import quote
import requests
from bs4 import BeautifulSoup

# ---- YOUR RULES (change numbers here) ----
MIN_MCAP = 500      # Rs crore
MIN_SALES_G = 20    # 5-yr sales CAGR %
MIN_PROFIT_G = 20   # 5-yr profit CAGR %
MIN_PROMOTER = 50   # %
MAX_PLEDGE = 1      # %
MAX_PEG = 1.5
DELAY = 1.5         # seconds between requests (be polite)

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36"}
URLS = ["https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv",
        "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv"]
S = requests.Session(); S.headers.update(UA)

def num(t):
    t = re.sub(r"[,%₹\s]|Cr\.?", "", t or "")
    try: return float(t)
    except ValueError: return None

def universe():
    for u in URLS:
        try:
            r = S.get(u, timeout=30); r.raise_for_status()
            return [(x["Symbol"].strip(), x["Company Name"].strip(), x.get("Industry", "").strip())
                    for x in csv.DictReader(io.StringIO(r.text))]
        except Exception as e:
            print("list failed:", u, e)
    sys.exit("Could not download the Nifty 500 list")

def fetch(sym):
    for suffix in ("consolidated/", ""):
        url = f"https://www.screener.in/company/{quote(sym)}/{suffix}"
        r = None
        for a in range(3):
            try: r = S.get(url, timeout=30)
            except requests.RequestException: time.sleep(5); continue
            if r.status_code == 429: time.sleep(20 * (a + 1)); continue
            break
        time.sleep(DELAY)
        if r is not None and r.status_code == 200 and "top-ratios" in r.text:
            return r.text
    return None

def row(s, sec, *labels):
    for tr in s.select(f"#{sec} table tr"):
        td = tr.find_all("td")
        if td and any(td[0].get_text(strip=True).lower().startswith(l.lower()) for l in labels):
            return [num(x.get_text()) for x in td[1:]]
    return []

def parse(html):
    s = BeautifulSoup(html, "lxml"); d = {}
    for li in s.select("#top-ratios li"):
        n, v = li.select_one(".name"), li.select_one(".number")
        if n and v: d[n.get_text(strip=True)] = num(v.get_text())
    for t in s.select("table.ranges-table"):
        th = t.find("th").get_text(strip=True)
        for tr in t.select("tr")[1:]:
            td = [x.get_text(strip=True) for x in tr.find_all("td")]
            if len(td) == 2: d[f"{th}|{td[0].rstrip(':')}"] = num(td[1])
    promo = [x for x in row(s, "quarterly-shp", "Promoters") if x is not None]
    cfo = [x for x in row(s, "cash-flow", "Cash from Operating") if x is not None]
    sales = row(s, "quarters", "Sales", "Revenue"); prof = row(s, "quarters", "Net Profit")
    pledge = next((v for k, v in d.items() if "pledge" in k.lower()), None)
    if pledge is None:
        sh = s.select_one("#shareholding")
        m = re.search(r"pledged[^0-9]{0,40}([\d.]+)\s*%", sh.get_text(" ") if sh else "", re.I)
        pledge = float(m.group(1)) if m else 0.0   # Screener shows pledge only when present
    def yoy(x):
        x = [v for v in x if v is not None]
        return round((x[-1] / x[-5] - 1) * 100, 1) if len(x) >= 5 and x[-5] > 0 else None
    return dict(mcap=d.get("Market Cap"), price=d.get("Current Price"), pe=d.get("Stock P/E"),
                roce=d.get("ROCE"), sales_g=d.get("Compounded Sales Growth|5 Years"),
                profit_g=d.get("Compounded Profit Growth|5 Years"),
                promoter=promo[-1] if promo else None, pledge=pledge,
                cfo_last=cfo[-1] if cfo else None, cfo_prev=cfo[-2] if len(cfo) > 1 else None,
                q_sales_yoy=yoy(sales), q_profit_yoy=yoy(prof))

def evaluate(r):
    pe, pg = r["pe"], r["profit_g"]
    r["peg"] = round(pe / pg, 2) if pe and pg and pg > 0 else None
    ok = lambda v, f: v is not None and f(v)
    r["checks"] = {
        "Market cap": ok(r["mcap"], lambda v: v > MIN_MCAP),
        "Sales growth": ok(r["sales_g"], lambda v: v > MIN_SALES_G),
        "Profit growth": ok(r["profit_g"], lambda v: v > MIN_PROFIT_G),
        "Promoter holding": ok(r["promoter"], lambda v: v > MIN_PROMOTER),
        "No pledge": ok(r["pledge"], lambda v: v < MAX_PLEDGE),
        "Operating cash flow": ok(r["cfo_last"], lambda v: v > 0) and ok(r["cfo_prev"], lambda v: v > 0),
        "PEG": ok(r["peg"], lambda v: v < MAX_PEG)}
    r["score"] = sum(r["checks"].values()); r["passed_all"] = r["score"] == len(r["checks"])
    r["weak_quarter"] = any(v is not None and v < 0 for v in (r["q_sales_yoy"], r["q_profit_yoy"]))
    return r

def main():
    uni = universe(); out, fails = [], 0
    for i, (sym, name, ind) in enumerate(uni, 1):
        html = fetch(sym)
        if not html: fails += 1; print(f"[{i}/{len(uni)}] {sym}: no data"); continue
        try: r = evaluate(parse(html))
        except Exception as e: fails += 1; print(sym, "parse error", e); continue
        r.update(symbol=sym, name=name, industry=ind); out.append(r)
        print(f"[{i}/{len(uni)}] {sym}: {r['score']}/7")
    if fails > 0.3 * len(uni):
        sys.exit(f"Too many failures ({fails}); not overwriting old results")
    out = [r for r in out if r["score"] >= 6]
    out.sort(key=lambda r: (-r["score"], r["peg"] if r["peg"] is not None else 99))
    json.dump(dict(generated_at=datetime.datetime.utcnow().isoformat() + "Z", scanned=len(uni),
                   failed=fails, results=out), open("longterm_scan.json", "w"), indent=1)
    print("Done:", sum(r["passed_all"] for r in out), "pass all rules")

if __name__ == "__main__":
    main()
