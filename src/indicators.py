"""各銘柄の指標（生の値）を計算する"""
from __future__ import annotations


import numpy as np
import pandas as pd


def _cagr(series: dict, years: int):
    """{年:値} の最新値と years 年前の値から年平均成長率。基準が0以下なら特別扱い。"""
    if len(series) < 2:
        return None
    ys = sorted(series)
    last = ys[-1]
    base_y = max([y for y in ys if y <= last - years] or [ys[0]])
    span = last - base_y
    if span <= 0:
        return None
    a, b = series[base_y], series[last]
    if a > 0 and b > 0:
        return (b / a) ** (1 / span) - 1
    if a <= 0 < b:
        return 1.0          # 赤字→黒字転換は大きくプラス扱い
    if b <= 0:
        return -1.0         # 直近が赤字
    return None


def _yoy(series: dict):
    if len(series) < 2:
        return None
    ys = sorted(series)
    a, b = series[ys[-2]], series[ys[-1]]
    if a > 0:
        return b / a - 1
    if a <= 0 < b:
        return 1.0
    return -1.0


def annual_dps(dividends: list, today: pd.Timestamp, fy_month: int = 12) -> dict[int, float]:
    """決算期ごとの1株配当。決算期変更や支払い時期のズレに強いように、
    「各決算月末までの直近 N 回分の合計」（N=1年あたりの通常の支払い回数）で数える"""
    if not dividends:
        return {}
    dates = pd.to_datetime([d for d, _ in dividends])
    amts = np.array([a for _, a in dividends], dtype=float)
    years = dates.year
    counts = pd.Series(1, index=years).groupby(level=0).sum()
    counts = counts[(counts.index > years.min()) & (counts.index < today.year)]  # 端の年は除く
    n = max(1, min(int(counts.median()) if len(counts) else 1, 4))
    out = {}
    for y in range(int(years.min()), today.year + 1):
        end = pd.Timestamp(year=y, month=fy_month, day=1) + pd.offsets.MonthEnd(0)
        if end + pd.Timedelta(days=5) > today:      # まだ確定していない期
            break
        idx = np.where(dates <= end + pd.Timedelta(days=5))[0][-n:]
        if len(idx) < n:
            continue
        # 一番古い支払いが18か月以上前なら、その期は配当が途切れている
        out[y] = 0.0 if dates[idx[0]] < end - pd.Timedelta(days=550) else float(amts[idx].sum())
    return out


def dividend_stats(dividends: list, today: pd.Timestamp, fy_month: int = 12) -> dict:
    """減配していない連続年数（その中の増配年数・据え置き年数）/ 直近の期の減配 / 5年配当成長率"""
    none = {"div_increase_years": 0, "div_keep_years": 0, "no_cut_years": 0,
            "div_cut_recent": False, "div_growth_5y": None}
    d = {y: v for y, v in annual_dps(dividends, today, fy_month).items() if v > 0}
    if not d:
        return none
    last = max(d)
    if last < today.year - 1 - (fy_month > today.month):   # 直近の期に配当がない＝無配
        return none
    inc = keep = 0
    y = last
    while y - 1 in d and d[y] >= d[y - 1] * 0.97:   # 3%未満の減少は誤差扱い（据え置き）
        if d[y] > d[y - 1] * 1.001:
            inc += 1
        else:
            keep += 1
        y -= 1
    cut = (last - 1) in d and d[last] < d[last - 1] * 0.97
    g5 = (d[last] / d[last - 5]) ** (1 / 5) - 1 if (last - 5) in d else None
    return {"div_increase_years": inc, "div_keep_years": keep, "no_cut_years": inc + keep,
            "div_cut_recent": bool(cut), "div_growth_5y": g5}


SERIES_KEYS = ("revenue", "op_income", "net_income", "equity", "assets", "div_paid", "buyback", "ocf")


def _norm(f: dict) -> dict:
    """キャッシュ(JSON)から読むと年が文字列になるので数値に戻す"""
    if not f:
        return f
    f = dict(f)
    for k in SERIES_KEYS:
        f[k] = {int(y): v for y, v in (f.get(k) or {}).items()}
    return f


def _div_pct(d: dict) -> dict:
    if d["div_growth_5y"] is not None:
        d["div_growth_5y"] *= 100
    return d


def _fy_month(info: dict) -> int:
    ts = info.get("lastFiscalYearEnd")
    return pd.Timestamp(ts, unit="s").month if ts else 12


def _latest(series: dict):
    return series[max(series)] if series else None


def technicals(close: pd.Series, vol: pd.Series) -> dict:
    close = close.dropna()
    vol = vol.reindex(close.index).fillna(0)
    out = {k: None for k in ["price", "return_12m", "ma50_over_ma200", "dev_ma200", "rsi",
                             "macd", "volume_surge", "return_5d", "return_1m", "return_3m", "ma25_over_ma75",
                             "dev_ma25", "high52_ratio", "bb_pos", "turnover", "macd_slope"]}
    if len(close) < 30:
        return out
    out["price"] = float(close.iloc[-1])
    out["prev_close"] = float(close.iloc[-2])
    last = close.iloc[-1]
    if len(close) >= 21:
        out["return_1m"] = float(last / close.iloc[-21] - 1)
        out["return_5d"] = float(last / close.iloc[-6] - 1)
    if len(close) >= 63:
        out["return_3m"] = float(last / close.iloc[-63] - 1)
    if len(close) >= 75:
        ma25, ma75 = close.rolling(25).mean().iloc[-1], close.rolling(75).mean().iloc[-1]
        out["ma25_over_ma75"] = 1.0 if ma25 > ma75 else (0.5 if last > ma75 else 0.0)
        out["dev_ma25"] = float(last / ma25 - 1)
    hi = close.iloc[-250:].max()
    out["high52_ratio"] = float(last / hi) if hi > 0 else None
    m20, s20 = close.iloc[-20:].mean(), close.iloc[-20:].std()
    if s20 > 0:   # ボリンジャーバンド(20日,±2σ)の中の位置。0=−2σ, 1=+2σ
        out["bb_pos"] = float((last - (m20 - 2 * s20)) / (4 * s20))
    out["turnover"] = float((close.iloc[-20:] * vol.iloc[-20:]).mean() / 1e8)   # 20日平均売買代金(億円)
    if len(close) >= 250:
        out["return_12m"] = float(close.iloc[-1] / close.iloc[-250] - 1)
    if len(close) >= 200:
        ma50, ma200 = close.rolling(50).mean().iloc[-1], close.rolling(200).mean().iloc[-1]
        # 1=ゴールデンクロス状態, 0.5=50日線は下だが株価は200日線より上, 0=下降
        out["ma50_over_ma200"] = 1.0 if ma50 > ma200 else (0.5 if close.iloc[-1] > ma200 else 0.0)
        out["dev_ma200"] = float(close.iloc[-1] / ma200 - 1)
    # RSI (Wilder)
    diff = close.diff()
    up = diff.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    dn = (-diff.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = up.iloc[-1] / dn.iloc[-1] if dn.iloc[-1] > 0 else np.inf
    out["rsi"] = float(100 - 100 / (1 + rs))
    # MACD: シグナル上抜けからの日数（正）/ 下抜けからの日数（負）
    macd = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    hist = (macd - macd.ewm(span=9, adjust=False).mean()).values
    sign = np.sign(hist[-1])
    n = 0
    while n + 1 < len(hist) and np.sign(hist[-(n + 2)]) == sign:
        n += 1
    out["macd"] = float((n + 1) * (1 if sign >= 0 else -1))
    # 勢い: MACDとシグナル線の差（ヒストグラム）が直近3日でどれだけ広がったか（株価比%）
    if len(hist) >= 4 and last > 0:
        out["macd_slope"] = float((hist[-1] - hist[-4]) / last * 100)
    if len(vol) >= 60 and vol.iloc[-60:].mean() > 0:
        out["volume_surge"] = float(vol.iloc[-5:].mean() / vol.iloc[-60:].mean())
    return out


def compute_all(universe: pd.DataFrame, close: pd.DataFrame, vol: pd.DataFrame,
                fund: dict, margin: dict) -> pd.DataFrame:
    today = pd.Timestamp.now().normalize()
    rows = []
    for r in universe.itertuples():
        c = r.code
        f = _norm(fund.get(c, {}))
        info = f.get("info", {})
        tech = technicals(close[c], vol[c]) if c in close.columns else technicals(pd.Series(dtype=float), pd.Series(dtype=float))
        price = tech["price"]
        eps, bps = info.get("trailingEps"), info.get("bookValue")
        dps = info.get("dividendRate") or info.get("trailingAnnualDividendRate") or 0.0
        shares = info.get("sharesOutstanding")
        mcap = price * shares if price and shares else None
        ni, eq, assets = f.get("net_income", {}), f.get("equity", {}), f.get("assets", {})
        ni_last = _latest(ni)

        per = price / eps if price and eps and eps > 0 else None
        eps_g = _cagr(ni, 3)
        rev = info.get("totalRevenue") or _latest(f.get("revenue", {}))
        payout = info.get("payoutRatio")
        tr = None
        if ni_last and ni_last > 0:
            tr = (abs(_latest(f.get("div_paid", {})) or 0) + abs(_latest(f.get("buyback", {})) or 0)) / ni_last
        ocf = info.get("operatingCashflow") or _latest(f.get("ocf", {}))

        row = {
            "code": c, "name": r.name, "market": r.market, "sector": r.sector,
            "has_fund": bool(f),
            "price": price,
            "market_cap": mcap,
            # 配当
            "dividend_yield": dps / price * 100 if price else None,
            **_div_pct(dividend_stats(f.get("dividends", []), today, _fy_month(info))),
            "payout_ratio": payout * 100 if payout is not None else None,
            "total_return_ratio": tr * 100 if tr is not None else None,
            # 割安
            "per": per,
            "loss": bool(eps is not None and eps <= 0),
            "profitable": (0.0 if eps <= 0 else 1.0) if eps is not None else None,
            "pbr": price / bps if price and bps and bps > 0 else None,
            "psr": mcap / rev if mcap and rev and rev > 0 else None,
            "peg": per / (eps_g * 100) if per and eps_g and eps_g > 0 else None,
            # 収益
            "roe": info["returnOnEquity"] * 100 if info.get("returnOnEquity") is not None else None,
            "operating_margin": info["operatingMargins"] * 100 if info.get("operatingMargins") is not None else None,
            "gross_margin": info["grossMargins"] * 100 if info.get("grossMargins") is not None else None,
            "equity_ratio": _latest(eq) / _latest(assets) * 100 if eq and assets and _latest(assets) else None,
            # 成長
            "eps_growth_3y": eps_g * 100 if eps_g is not None else None,
            "revenue_growth_3y": _cagr(f.get("revenue", {}), 3) * 100 if _cagr(f.get("revenue", {}), 3) is not None else None,
            "op_income_growth": _yoy(f.get("op_income", {})) * 100 if _yoy(f.get("op_income", {})) is not None else None,
            "revenue_growth_q": info["revenueGrowth"] * 100 if info.get("revenueGrowth") is not None else None,
            # 健全性
            "ocf_positive": (1.0 if ocf > 0 else 0.0) if ocf is not None else None,
            "net_cash_ratio": ((info.get("totalCash") or 0) - (info.get("totalDebt") or 0)) / mcap * 100
            if mcap and info.get("totalCash") is not None else None,
            # テクニカル・需給
            **{k: v for k, v in tech.items() if k != "price"},
            "margin_ratio": margin.get(c),
            # アナリスト予想（表示のみ・点数には使わない）
            "target_price": info.get("targetMeanPrice"),
            "target_high": info.get("targetHighPrice"),
            "target_low": info.get("targetLowPrice"),
            "analysts": info.get("numberOfAnalystOpinions"),
            "recommendation": info.get("recommendationKey"),
        }
        rows.append(row)
    return pd.DataFrame(rows)
