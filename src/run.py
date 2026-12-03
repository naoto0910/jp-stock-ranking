"""毎朝の更新処理: データ取得 → 指標計算 → 採点 → docs/data/latest.json を出力"""
from __future__ import annotations

import argparse
import json
import logging
import math
from datetime import datetime
from pathlib import Path

import pandas as pd
import yaml

from fetch import JST, fetch_margin, fetch_prices, load_universe, update_fundamentals
from indicators import compute_all
from score import INDICATORS, ratios

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs" / "data"
CACHE = ROOT / "cache"
log = logging.getLogger("run")


def _clean(v, nd=3):
    if v is None:
        return None
    if isinstance(v, (bool,)):
        return v
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    return None if math.isnan(f) or math.isinf(f) else round(f, nd)


def build_ranking(df: pd.DataFrame, rcfg: dict, prev: dict) -> dict:
    cats = [{"name": cn, "items": [{"id": k, **v} for k, v in items.items()]}
            for cn, items in rcfg["categories"].items()]
    ids = [it["id"] for c in cats for it in c["items"]]
    pts = {it["id"]: it["points"] for c in cats for it in c["items"]}
    scale = 100 / sum(pts.values())
    r = ratios(df, ids)
    total = sum(r[k] * pts[k] for k in ids) * scale
    order = total.sort_values(ascending=False).index
    stocks = []
    for rank, idx in enumerate(order, 1):
        row = df.loc[idx]
        stocks.append({
            "code": row.code, "name": row["name"], "market": row.market, "sector": row.sector,
            "price": _clean(row.price, 1), "mcap": _clean(row.market_cap / 1e8 if row.market_cap else None, 0),
            "score": _clean(total[idx], 1), "rank": rank, "prev_rank": prev.get(row.code),
            "r": {k: _clean(r.at[idx, k]) for k in ids},
            "v": {k: _clean(row[k]) for k in ids},
        })
    return {"title": rcfg["title"], "categories": cats, "stocks": stocks}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="テスト用: 銘柄数を絞る")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    cfg = yaml.safe_load((ROOT / "config.yaml").read_text())
    sp, fc = cfg["split"], cfg["fetch"]
    markets = sorted(set(sp["dividend_markets"]) | set(sp["growth_markets"]))
    uni = load_universe(markets)
    if args.limit:
        uni = uni.sample(n=min(args.limit, len(uni)), random_state=1).reset_index(drop=True)
    codes = uni["code"].tolist()

    close, vol = fetch_prices(codes)
    CACHE.mkdir(exist_ok=True)
    fund = update_fundamentals(CACHE / "fundamentals.json", codes, fc["fundamentals_refresh_days"],
                               fc["max_fundamental_refresh"], fc["workers"])
    try:
        margin, margin_date = fetch_margin()
    except Exception as e:  # noqa: BLE001
        log.warning("信用残の取得に失敗: %s", e)
        margin, margin_date = {}, None

    df = compute_all(uni, close, vol, fund, margin)
    df = df[df["price"].notna()].reset_index(drop=True)
    mk = {m.replace("（内国株式）", "") for m in sp["dividend_markets"]}
    gk = {m.replace("（内国株式）", "") for m in sp["growth_markets"]}
    is_div = (df["dividend_yield"].fillna(0) >= sp["dividend_yield_threshold"]) & df["market"].isin(mk)
    parts = {"dividend": df[is_div], "growth": df[~is_div & df["market"].isin(gk)]}

    latest = DOCS / "latest.json"
    prev_rank = {}
    if latest.exists():
        old = json.loads(latest.read_text())
        prev_rank = {k: {s["code"]: s["rank"] for s in v["stocks"]} for k, v in old["rankings"].items()}

    out = {
        "updated_at": datetime.now(JST).strftime("%Y-%m-%d %H:%M"),
        "price_date": str(close.index.max().date()) if len(close) else None,
        "margin_date": margin_date,
        "labels": cfg["labels"],
        "indicators": INDICATORS,
        "rankings": {k: build_ranking(parts[k], cfg["rankings"][k], prev_rank.get(k, {}))
                     for k in ("dividend", "growth")},
    }
    DOCS.mkdir(parents=True, exist_ok=True)
    text = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    latest.write_text(text)
    hist = DOCS / "history"
    hist.mkdir(exist_ok=True)
    (hist / f"{datetime.now(JST):%Y-%m-%d}.json").write_text(json.dumps(
        {k: [[s["code"], s["rank"], s["score"]] for s in v["stocks"]] for k, v in out["rankings"].items()},
        separators=(",", ":")))
    log.info("完了: 配当株 %d 銘柄 / グロース株 %d 銘柄",
             len(out["rankings"]["dividend"]["stocks"]), len(out["rankings"]["growth"]["stocks"]))


if __name__ == "__main__":
    main()
