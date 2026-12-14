"""Small helpers for Binance's public data archive (data.binance.vision): monthly/daily zip CSVs, cached on disk."""
import io
import os
import time
import urllib.error
import urllib.request
import zipfile

import pandas as pd

BASE = "https://data.binance.vision/data"
CACHE = "data/binance_vision"


def get_zip_csv(path: str, header="infer", cache=CACHE):
    """path like 'futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2024-01.zip' -> DataFrame or None (404)."""
    local = os.path.join(cache, path)
    if not os.path.exists(local):
        os.makedirs(os.path.dirname(local), exist_ok=True)
        for attempt in range(4):
            try:
                raw = urllib.request.urlopen(urllib.request.Request(f"{BASE}/{path}", headers={"User-Agent": "Mozilla/5.0"}), timeout=120).read()
                with open(local, "wb") as f:
                    f.write(raw)
                break
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
            except Exception:
                pass
            time.sleep(2 * (attempt + 1))
        else:
            return None
    with zipfile.ZipFile(local) as z:
        with z.open(z.namelist()[0]) as f:
            data = f.read()
    first = data[:200].decode(errors="ignore").split("\n")[0]
    has_header = any(c.isalpha() for c in first.replace("True", "").replace("False", "").replace("true", "").replace("false", ""))
    return pd.read_csv(io.BytesIO(data), header=0 if has_header else None)


def months(start="2020-01", end=None):
    end = end or (pd.Timestamp.today().normalize() - pd.offsets.MonthBegin(1)).strftime("%Y-%m")
    return [p.strftime("%Y-%m") for p in pd.period_range(start, end, freq="M")]
