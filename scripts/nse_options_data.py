"""Download NSE's free daily F&O bhavcopy (real settlement prices) and keep only NIFTY and BANKNIFTY index options near the money -> data/index_opts.csv.gz.
Old format (<= 2024-07-05) and new UDiFF format (after) are both parsed. Incremental: dates already in the file are skipped.
Columns: date, expiry, strike, typ, settle, oi, vol, lot, spot (spot = put-call-parity proxy of that day, from the nearest expiry)."""
import csv
import gzip
import io
import math
import os
import sys
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

OLD = "https://nsearchives.nseindia.com/content/historical/DERIVATIVES/{y}/{mon}/fo{dd}{mon}{y}bhav.csv.zip"
NEW = "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{ymd}_F_0000.csv.zip"
OUT = "data/index_opts.csv.gz"
CUTOVER = date(2024, 7, 5)          # last day served in the old format that we use
BAND, MAX_DAYS = 0.12, 50           # keep strikes within +-12% of spot and expiries within 50 days


def url_for(d: date) -> str:
    if d <= CUTOVER:
        return OLD.format(y=d.year, mon=d.strftime("%b").upper(), dd=f"{d.day:02d}")
    return NEW.format(ymd=d.strftime("%Y%m%d"))


SYMS = ("NIFTY", "BANKNIFTY")


def parse_rows(rows, d: date, syms=("NIFTY",)):
    """rows: iterable of csv dict rows from either format -> list of dicts for index options of the given symbols."""
    out = []
    for r in rows:
        if r.get("INSTRUMENT") is not None:                         # old format
            if r["INSTRUMENT"] != "OPTIDX" or r["SYMBOL"] not in syms:
                continue
            out.append({"sym": r["SYMBOL"], "expiry": datetime.strptime(r["EXPIRY_DT"], "%d-%b-%Y").date(), "strike": float(r["STRIKE_PR"]), "typ": r["OPTION_TYP"],
                        "settle": float(r["SETTLE_PR"]), "oi": float(r["OPEN_INT"] or 0), "vol": float(r["CONTRACTS"] or 0), "lot": ""})
        else:                                                       # new UDiFF format
            if r.get("FinInstrmTp") != "IDO" or r.get("TckrSymb") not in syms:
                continue
            out.append({"sym": r["TckrSymb"], "expiry": datetime.strptime(r["XpryDt"], "%Y-%m-%d").date(), "strike": float(r["StrkPric"]), "typ": r["OptnTp"],
                        "settle": float(r["SttlmPric"] or 0), "oi": float(r["OpnIntrst"] or 0), "vol": float(r["TtlTradgVol"] or 0),
                        "lot": r.get("NewBrdLotQty", "")})
    return out


def reduce_day(rows, d: date):
    """On an expiry day NSE puts the underlying's FINAL SETTLEMENT PRICE in SETTLE_PR of every expiring contract (not the option's price): we take that
    as the day's spot and turn the expiring rows into intrinsic values. Otherwise spot comes from put-call parity (S = C - P + K*exp(-rT)) on the
    nearest expiry with >= 3 days left. Keeps near-the-money strikes and near expiries."""
    live = [r for r in rows if r["expiry"] >= d and r["settle"] > 0]
    expiring = sorted(r["settle"] for r in rows if r["expiry"] == d and r["settle"] > 0)
    if expiring:
        spot = expiring[len(expiring) // 2]
        fixed = []
        for r in live:
            if r["expiry"] == d:
                iv = max(spot - r["strike"], 0.0) if r["typ"] == "CE" else max(r["strike"] - spot, 0.0)
                r = dict(r, settle=iv)
            fixed.append(r)
        live = [r for r in fixed if r["settle"] > 0]
    else:
        exps = sorted({r["expiry"] for r in live if (r["expiry"] - d).days >= 3})
        if not exps:
            return []
        near = exps[0]
        c = {r["strike"]: r["settle"] for r in live if r["expiry"] == near and r["typ"] == "CE"}
        p = {r["strike"]: r["settle"] for r in live if r["expiry"] == near and r["typ"] == "PE"}
        both = [k for k in c if k in p]
        if not both:
            return []
        k = min(both, key=lambda x: abs(c[x] - p[x]))
        spot = k * math.exp(-0.07 * (near - d).days / 365) + c[k] - p[k]
    return [dict(r, date=d, spot=round(spot, 2)) for r in live if abs(r["strike"] / spot - 1) <= BAND and (r["expiry"] - d).days <= MAX_DAYS]


def fetch_day(d: date):
    url = url_for(d)
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            raw = urllib.request.urlopen(req, timeout=60).read()
            z = zipfile.ZipFile(io.BytesIO(raw))
            rows = csv.DictReader(io.TextIOWrapper(z.open(z.namelist()[0]), encoding="utf-8"))
            allr = parse_rows(rows, d, SYMS)
            return d, [x for sy in SYMS for x in reduce_day([r for r in allr if r["sym"] == sy], d)], None
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                return d, [], "missing" if e.code == 404 else "blocked"
            err = f"http {e.code}"
        except Exception as e:                                       # network hiccup
            err = type(e).__name__
        time.sleep(2 * (attempt + 1))
    return d, [], err


def main(start=date(2018, 1, 1), out=OUT):
    os.makedirs(os.path.dirname(out), exist_ok=True)
    have, old_rows = set(), []
    if os.path.exists(out):
        with gzip.open(out, "rt") as f:
            old_rows = list(csv.DictReader(f))
        for r in old_rows:
            r.setdefault("sym", "NIFTY")
        have = {r["date"] for r in old_rows}
    today = date.today()
    days = [start + timedelta(n) for n in range((today - start).days + 1)]
    days = [d for d in days if d.weekday() < 5 and d.isoformat() not in have]
    print(f"{len(have)} days cached; downloading {len(days)} weekdays", flush=True)
    rows, bad, t0 = [], {}, time.time()
    with ThreadPoolExecutor(8) as ex:
        for n, (d, r, err) in enumerate(ex.map(fetch_day, days)):
            rows += r
            if err and err != "missing":
                bad[err] = bad.get(err, 0) + 1
            if n % 200 == 0:
                print(f"  {n}/{len(days)} {time.time() - t0:.0f}s rows {len(rows)}", flush=True)
    if bad and sum(bad.values()) > 0.2 * len(days):
        sys.exit(f"too many download failures: {bad}")
    cols = ["sym", "date", "expiry", "strike", "typ", "settle", "oi", "vol", "lot", "spot"]
    allrows = old_rows + [{k: (v.isoformat() if isinstance(v, date) else v) for k, v in r.items()} for r in rows]
    allrows.sort(key=lambda r: (r.get("sym", "NIFTY"), r["date"], r["expiry"], float(r["strike"]), r["typ"]))
    with gzip.open(out, "wt", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(allrows)
    print(f"saved {len(allrows)} rows, {len({r['date'] for r in allrows})} trading days; failures {bad}", flush=True)


if __name__ == "__main__":
    main()
