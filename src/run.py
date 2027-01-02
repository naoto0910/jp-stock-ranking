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

from fetch import (JST, fetch_margin, fetch_prices, load_universe, update_earnings_schedule,
                   update_fundamentals)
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


REC = {"strong_buy": "強い買い", "buy": "買い", "hold": "中立", "underperform": "弱気", "sell": "売り"}


def _target(row) -> dict | None:
    """アナリストの目標株価（表示用）。無ければ None"""
    tp, n = _clean(row.get("target_price"), 1), row.get("analysts")
    if not tp or not n:
        return None
    hi, lo = _clean(row.get("target_high"), 1), _clean(row.get("target_low"), 1)
    t = {"tp": tp, "hi": hi, "lo": lo,
         "n": int(n), "up": _clean((tp / row.price - 1) * 100, 1) if row.price else None,
         "rec": REC.get(row.get("recommendation"))}
    # 分割があったのに目標株価の幅が今の株価から完全に外れている＝分割前の目標株価が残っている可能性
    if row.get("recent_split") and row.price and ((lo and lo > row.price) or (hi and hi < row.price)):
        t["warn"] = True
    return t


def build_ranking(df: pd.DataFrame, rcfg: dict, prev: dict) -> dict:
    sr_ids = (rcfg.get("sector_relative") or {}).get("indicators", [])
    cats = [{"name": cn, "items": [{"id": k, **v, **({"sector": True} if k in sr_ids else {})}
                                    for k, v in items.items()]}
            for cn, items in rcfg["categories"].items()]
    ids = [it["id"] for c in cats for it in c["items"]]
    pts = {it["id"]: it["points"] for c in cats for it in c["items"]}
    scale = 100 / sum(pts.values())
    sr = rcfg.get("sector_relative") or {}
    r = ratios(df, ids, tuple(sr.get("indicators", [])), sr.get("weight", 0.5), sr.get("min_companies", 20))
    total = sum(r[k] * pts[k] for k in ids) * scale
    order = total.sort_values(ascending=False).index
    stocks = []
    for rank, idx in enumerate(order, 1):
        row = df.loc[idx]
        stocks.append({
            "code": row.code, "name": row["name"], "market": row.market, "sector": row.sector,
            "price": _clean(row.price, 1), "pc": _clean(row.get("prev_close"), 1),
            "mcap": _clean(row.market_cap / 1e8 if row.market_cap else None, 0),
            "score": _clean(total[idx], 1), "rank": rank, "prev_rank": prev.get(row.code),
            "r": {k: _clean(r.at[idx, k]) for k in ids},
            "v": {**{k: _clean(row[k]) for k in ids},
                  **({"macd_slope": _clean(row["macd_slope"], 4)} if "macd" in ids else {}),
            **({"div_keep_years": _clean(row["div_keep_years"]), "div_cut_recent": bool(row["div_cut_recent"])}
               if "div_increase_years" in ids else {})},
            "t": _target(row),
        })
    return {"title": rcfg["title"], "categories": cats, "stocks": stocks}


def build_analyst(df: pd.DataFrame, ranked: dict, prev: dict) -> dict:
    """アナリスト予想がある銘柄を「目標株価まで何%あるか」の大きい順に並べる（点数ではない）"""
    pos = {k: {s["code"]: (s["rank"], s["score"]) for s in v["stocks"]} for k, v in ranked.items()}
    rows, excluded = [], 0
    for _, row in df.iterrows():
        t = _target(row)
        if not t or t["up"] is None:
            continue
        if t.get("warn"):
            excluded += 1
            continue
        rows.append({
            "code": row.code, "name": row["name"], "market": row.market, "sector": row.sector,
            "price": _clean(row.price, 1), "pc": _clean(row.get("prev_close"), 1),
            "mcap": _clean(row.market_cap / 1e8 if row.market_cap else None, 0),
            "t": t, "score": t["up"],
            "long": pos.get("long", {}).get(row.code), "short": pos.get("short", {}).get(row.code),
        })
    rows.sort(key=lambda r: r["score"], reverse=True)
    for i, r in enumerate(rows, 1):
        r["rank"], r["prev_rank"] = i, prev.get(r["code"])
    return {"title": "目標株価との差", "kind": "analyst", "stocks": rows, "excluded": excluded}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="テスト用: 銘柄数を絞る")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    cfg = yaml.safe_load((ROOT / "config.yaml").read_text())
    sp, fc = cfg["split"], cfg["fetch"]
    markets = sorted(set(sp["long_markets"]) | set(sp["short_markets"]))
    uni = load_universe(markets)
    if args.limit:
        uni = uni.sample(n=min(args.limit, len(uni)), random_state=1).reset_index(drop=True)
    codes = uni["code"].tolist()

    close, vol, splits = fetch_prices(codes)
    CACHE.mkdir(exist_ok=True)
    earnings = update_earnings_schedule(CACHE / "earnings_schedule.json")
    fund = update_fundamentals(CACHE / "fundamentals.json", codes, fc["fundamentals_refresh_days"],
                               fc["max_fundamental_refresh"], fc["workers"], earnings,
                               fc.get("earnings_recheck_days", 7))
    try:
        margin, margin_date = fetch_margin()
    except Exception as e:  # noqa: BLE001
        log.warning("信用残の取得に失敗: %s", e)
        margin, margin_date = {}, None

    df = compute_all(uni, close, vol, fund, margin)
    df = df[df["price"].notna()].reset_index(drop=True)
    # 直近1年に株式分割があった銘柄（アナリストの目標株価が分割前のまま残っていることがある）
    recent = set(splits.columns[(splits.iloc[-250:].fillna(0) > 0).any()]) if len(splits) else set()
    df["recent_split"] = df["code"].isin(recent)
    lk = {m.replace("（内国株式）", "") for m in sp["long_markets"]}
    sk = {m.replace("（内国株式）", "") for m in sp["short_markets"]}
    is_long = (df["dividend_yield"].fillna(0) >= sp["long_yield_threshold"]) & df["market"].isin(lk)
    parts = {"long": df[is_long], "short": df[df["market"].isin(sk)]}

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
                     for k in parts},
    }
    out["rankings"]["analyst"] = build_analyst(df, out["rankings"], prev_rank.get("analyst", {}))
    DOCS.mkdir(parents=True, exist_ok=True)
    text = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    latest.write_text(text)
    hist = DOCS / "history"
    hist.mkdir(exist_ok=True)
    (hist / f"{datetime.now(JST):%Y-%m-%d}.json").write_text(json.dumps(
        {k: [[s["code"], s["rank"], s["score"]] for s in v["stocks"]] for k, v in out["rankings"].items()},
        separators=(",", ":")))
    log.info("完了: %s", " / ".join(f'{v["title"]} {len(v["stocks"])} 銘柄' for v in out["rankings"].values()))


if __name__ == "__main__":
    main()
