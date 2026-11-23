"""API responses trimmed from real Polymarket US replies on 2026-11-18."""

MARKET_OPEN = {
    "market": {
        "id": "2639760",
        "slug": "cpc-btc-updown-5m-2026-11-18-0505z",
        "status": "MARKET_STATUS_OPEN",
        "orderPriceMinTickSize": 0.01,
        "minimumTradeQty": 0.01,
        "feeCoefficient": 0.095,
        "assetPriceTerms": {
            "marketType": "ASSET_PRICE_MARKET_TYPE_UP_DOWN",
            "asset": {"assetClass": "ASSET_CLASS_CRYPTO", "symbol": "btc"},
            "indexSymbol": "BRTI",
            "horizon": "5m",
            "windowStart": "2026-11-18T05:05:00Z",
            "windowEnd": "2026-11-18T05:10:00Z",
            "priceToBeat": {"value": "64328.84", "currency": "USD"},
            "settlementPrice": None,
        },
    }
}

MARKET_RESOLVED = {
    "market": {
        "slug": "cpc-btc-updown-5m-2026-11-18-0455z",
        "status": "MARKET_STATUS_RESOLVED",
        "orderPriceMinTickSize": 0.01,
        "minimumTradeQty": 0.01,
        "feeCoefficient": 0.095,
        "assetPriceTerms": {
            "horizon": "5m",
            "windowStart": "2026-11-18T04:55:00Z",
            "windowEnd": "2026-11-18T05:00:00Z",
            "priceToBeat": {"value": "64363.38", "currency": "USD"},
            "settlementPrice": {"value": "64358.26", "currency": "USD"},
        },
    }
}

MARKET_NOT_STARTED = {
    "market": {
        "slug": "cpc-btc-updown-5m-2026-11-18-0515z",
        "status": "MARKET_STATUS_CLOSED",
        "orderPriceMinTickSize": 0.01,
        "minimumTradeQty": 0.01,
        "feeCoefficient": 0.095,
        "assetPriceTerms": {
            "horizon": "5m",
            "windowStart": "2026-11-18T05:15:00Z",
            "windowEnd": "2026-11-18T05:20:00Z",
            "priceToBeat": None,
            "settlementPrice": None,
        },
    }
}


def level(px: str, qty: str) -> dict:
    return {"px": {"value": px, "currency": "USD"}, "qty": qty}


BOOK = {
    "marketData": {
        "marketSlug": "cpc-btc-updown-5m-2026-11-18-0505z",
        "bids": [level("0.3200", "968.6800"), level("0.3100", "362.9200"),
                 level("0.3000", "460.0000")],
        "offers": [level("0.3300", "4.0000"), level("0.3500", "80.6700"),
                   level("0.3600", "911.0000")],
        "state": "MARKET_STATE_OPEN",
        "transactTime": "2026-11-18T05:08:00.521250716Z",
    }
}

INDEX = {
    "series": [
        {
            "asset": {"assetClass": "ASSET_CLASS_CRYPTO", "symbol": "btc"},
            "currency": "USD",
            "bucket": "ASSET_PRICE_BUCKET_1S",
            "candles": [
                {"timestamp": 1794978557, "open": "64343.37", "high": "64343.37",
                 "low": "64343.37", "close": "64343.37", "tickCount": 60},
                {"timestamp": 1794978558, "open": "64343.68", "high": "64343.68",
                 "low": "64343.68", "close": "64343.68", "tickCount": 0},
            ],
        }
    ]
}
