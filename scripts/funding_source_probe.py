"""Which public funding-rate endpoints answer from this machine? Prints HTTP status and a sample. No keys, read-only."""
import json
import urllib.request

PROBES = {
    "binance_fapi": ("https://fapi.binance.com/fapi/v1/premiumIndex?symbol=BTCUSDT", None),
    "okx": ("https://www.okx.com/api/v5/public/funding-rate?instId=BTC-USDT-SWAP", None),
    "bybit": ("https://api.bybit.com/v5/market/tickers?category=linear&symbol=BTCUSDT", None),
    "kraken_futures": ("https://futures.kraken.com/derivatives/api/v3/tickers", None),
    "deribit": ("https://www.deribit.com/api/v2/public/ticker?instrument_name=BTC-PERPETUAL", None),
    "hyperliquid": ("https://api.hyperliquid.xyz/info", json.dumps({"type": "metaAndAssetCtxs"}).encode()),
    "binance_spot_mirror": ("https://data-api.binance.vision/api/v3/ticker/price?symbol=BTCUSDT", None),
}

for name, (url, body) in PROBES.items():
    try:
        req = urllib.request.Request(url, data=body, headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"})
        raw = urllib.request.urlopen(req, timeout=20).read()
        print(f"{name:20s} OK   {raw[:160]!r}")
    except Exception as e:
        print(f"{name:20s} FAIL {type(e).__name__}: {str(e)[:100]}")
