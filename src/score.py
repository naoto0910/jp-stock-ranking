"""指標ごとに 0〜1 の達成率を計算する（×配点 で点数になる）"""
from __future__ import annotations

import numpy as np
import pandas as pd

# 指標ごとの「点のつけ方」と表示用の単位・説明
INDICATORS = {
    "dividend_yield":     {"unit": "%", "desc": "高いほど高得点（順位）。8%超えは異常値として3割に減点。直近の期に減配していたら半分"},
    "div_increase_years": {"unit": "年", "desc": "減配していない連続期間のうち、増配1年=1、据え置き1年=0.6として10で満点。直近の期に減配していたら0点"},
    "div_growth_5y":      {"unit": "%", "desc": "5年間の1株配当の年平均成長率。高いほど高得点（順位）"},
    "no_cut_years":       {"unit": "年", "desc": "減配していない年数。10年以上で満点"},
    "payout_ratio":       {"unit": "%", "desc": "30〜50%で満点。80%超えはほぼ0点"},
    "total_return_ratio": {"unit": "%", "desc": "(配当+自社株買い)÷純利益。高いほど高得点（順位）"},
    "per":                {"unit": "倍", "desc": "低いほど高得点（順位）。赤字は0点"},
    "pbr":                {"unit": "倍", "desc": "低いほど高得点（順位）"},
    "psr":                {"unit": "倍", "desc": "時価総額÷売上。低いほど高得点（順位）"},
    "peg":                {"unit": "", "desc": "PER÷利益成長率。低いほど高得点（順位）。赤字・減益は0点"},
    "roe":                {"unit": "%", "desc": "高いほど高得点（順位）"},
    "operating_margin":   {"unit": "%", "desc": "高いほど高得点（順位）"},
    "gross_margin":       {"unit": "%", "desc": "高いほど高得点（順位）"},
    "equity_ratio":       {"unit": "%", "desc": "高いほど高得点（順位）"},
    "eps_growth_3y":      {"unit": "%", "desc": "純利益の3年平均成長率。高いほど高得点（順位）"},
    "revenue_growth_3y":  {"unit": "%", "desc": "売上の3年平均成長率。高いほど高得点（順位）"},
    "op_income_growth":   {"unit": "%", "desc": "前期比の営業利益成長率。高いほど高得点（順位）"},
    "revenue_growth_q":   {"unit": "%", "desc": "直近四半期の売上の前年同期比。高いほど高得点（順位）"},
    "ocf_positive":       {"unit": "", "desc": "営業キャッシュフローが黒字なら満点。金融業は対象外（満点扱い）"},
    "net_cash_ratio":     {"unit": "%", "desc": "(現金−有利子負債)÷時価総額。高いほど高得点（順位）"},
    "return_12m":         {"unit": "%", "desc": "過去12か月の株価リターン。高いほど高得点（順位）"},
    "ma50_over_ma200":    {"unit": "", "desc": "50日線>200日線で満点、株価だけ200日線より上なら半分"},
    "dev_ma200":          {"unit": "%", "desc": "0〜+15%で満点。+40%以上・−20%以下は0点"},
    "rsi":                {"unit": "", "desc": "30以下で満点、70以上で0点（売られすぎほど高得点）"},
    "macd":               {"unit": "日", "desc": "タイミング7割＋勢い3割。タイミング: 上抜け1日目が満点→20日目で半分、21日以上は4割、下抜け中は0（差が縮まり上抜け間近なら少し加点）。勢い: シグナル線との差が直近3日で広がっているほど高得点（順位）"},
    "return_5d":          {"unit": "%", "desc": "直近5日の値動き。下がっているほど高得点（順位）＝押し目"},
    "return_1m":          {"unit": "%", "desc": "過去1か月の株価リターン。高いほど高得点（順位）"},
    "return_3m":          {"unit": "%", "desc": "過去3か月の株価リターン。高いほど高得点（順位）"},
    "ma25_over_ma75":     {"unit": "", "desc": "25日線>75日線で満点、株価だけ75日線より上なら半分"},
    "dev_ma25":           {"unit": "%", "desc": "0〜+5%で満点。+15%以上・−10%以下は0点"},
    "high52_ratio":       {"unit": "%", "desc": "52週高値に対する今の株価。高値に近いほど高得点（順位）"},
    "bb_pos":             {"unit": "", "desc": "ボリンジャーバンド(20日)の位置。−2σ以下で満点、+2σ以上で0点"},
    "turnover":           {"unit": "億円", "desc": "20日平均の売買代金。多いほど高得点（順位）"},
    "profitable":         {"unit": "", "desc": "直近の利益が黒字なら満点"},
    "margin_ratio":       {"unit": "倍", "desc": "買残÷売残。低いほど高得点（順位）。データなしは半分"},
    "volume_surge":       {"unit": "倍", "desc": "直近5日÷60日の平均出来高。高いほど高得点（順位）"},
}


def _pct(s: pd.Series, higher_better: bool = True) -> pd.Series:
    """銘柄の中での順位を 0〜1 に（一番良い=1）"""
    r = s.rank(pct=False, ascending=higher_better, method="average")
    n = s.notna().sum()
    out = (r - 1) / (n - 1) if n > 1 else r * 0 + 0.5
    return out


def _spct(s: pd.Series, sector: pd.Series, higher_better: bool = True,
          weight: float = 0.5, min_n: int = 20) -> pd.Series:
    """全銘柄の中の順位と、同じ業種の中の順位を混ぜる（業種の社数が min_n 未満なら全体の順位だけ）"""
    overall = _pct(s, higher_better)
    within = overall.copy()
    for _, idx in s.groupby(sector).groups.items():
        g = s.loc[idx]
        if g.notna().sum() >= min_n:
            within.loc[idx] = _pct(g, higher_better)
    return (1 - weight) * overall + weight * within


def _payout(x):
    if x is None or np.isnan(x) or x <= 0:
        return 0.0
    if x < 30:
        return 0.5 + 0.5 * x / 30
    if x <= 50:
        return 1.0
    if x <= 80:
        return 1.0 - 0.7 * (x - 50) / 30
    if x <= 100:
        return 0.3 - 0.3 * (x - 80) / 20
    return 0.0


def _dev(x):
    if x is None or np.isnan(x):
        return np.nan
    x *= 100
    if x < -20 or x > 40:
        return 0.0
    if x < 0:
        return 0.7 * (x + 20) / 20
    if x <= 15:
        return 1.0
    return 1.0 - (x - 15) / 25


def _dev25(x):
    if x is None or np.isnan(x):
        return np.nan
    x *= 100
    if x < -10 or x > 15:
        return 0.0
    if x < 0:
        return 0.7 * (x + 10) / 10
    if x <= 5:
        return 1.0
    return 1.0 - (x - 5) / 10


def _bb(x):
    if x is None or np.isnan(x):
        return np.nan
    return float(np.clip(1 - x, 0, 1))


def _rsi(x):
    if x is None or np.isnan(x):
        return np.nan
    return float(np.clip((70 - x) / 40, 0, 1))


def _macd_timing(d, slope):
    """シグナル線を上抜け/下抜けしてからの日数 d（上抜け=正、下抜け=負）でタイミングの点"""
    if d is None or np.isnan(d):
        return np.nan
    if d > 0:
        return 1.0 - 0.5 * (d - 1) / 19 if d <= 20 else 0.4
    # 下抜け中: 差が縮まっている（上抜け間近）なら少しだけ
    return 0.3 if slope is not None and not np.isnan(slope) and slope > 0 else 0.0


def _macd(df: pd.DataFrame) -> pd.Series:
    slope = df["macd_slope"].astype(float)
    timing = pd.Series([_macd_timing(d, sl) for d, sl in zip(df["macd"].astype(float), slope)], index=df.index)
    momentum = _pct(slope).fillna(0.0)
    return (0.7 * timing + 0.3 * momentum).where(timing.notna())


FINANCIAL_SECTORS = ("銀行業", "証券、商品先物取引業", "保険業", "その他金融業")


def ratios(df: pd.DataFrame, ids: list[str], sector_keys: tuple = (),
           sector_weight: float = 0.5, sector_min: int = 20) -> pd.DataFrame:
    """df（あるランキングの対象銘柄）に対して、指定指標の達成率 0〜1 を返す。
    sector_keys の指標は、全体の順位と業種内の順位を sector_weight の割合で混ぜる"""
    out = pd.DataFrame(index=df.index)
    for k in ids:
        s = df[k].astype(float)
        if k in sector_keys:
            r = _spct(s, df["sector"], higher_better=k not in ("per", "pbr"),
                      weight=sector_weight, min_n=sector_min)
            if k == "per":
                r[df["loss"]] = 0.0
        elif k == "dividend_yield":
            r = _pct(s) * np.where(s > 8, 0.3, 1.0) * np.where(df["div_cut_recent"].fillna(False), 0.5, 1.0)
        elif k == "div_increase_years":
            r = ((s + 0.6 * df["div_keep_years"].astype(float)).clip(upper=10) / 10)
            r[df["div_cut_recent"].fillna(False).astype(bool)] = 0.0
        elif k == "no_cut_years":
            r = (s.clip(upper=10) / 10)
        elif k == "payout_ratio":
            r = s.map(_payout)
        elif k == "total_return_ratio":
            r = _pct(s.clip(upper=150))
        elif k == "per":
            r = _pct(s, higher_better=False)
            r[df["loss"]] = 0.0
        elif k in ("pbr", "psr", "peg", "return_5d"):
            r = _pct(s, higher_better=False)
        elif k == "margin_ratio":
            r = _pct(s, higher_better=False).fillna(0.5)
        elif k == "dev_ma25":
            r = s.map(_dev25)
        elif k == "bb_pos":
            r = s.map(_bb)
        elif k == "ocf_positive":
            # 金融業は預金・貸出や有価証券の出入りで営業CFが大きくぶれるので対象外（満点扱い）
            r = s.where(~df["sector"].isin(FINANCIAL_SECTORS), 1.0)
        elif k in ("ma50_over_ma200", "ma25_over_ma75", "profitable"):
            r = s
        elif k == "dev_ma200":
            r = s.map(_dev)
        elif k == "rsi":
            r = s.map(_rsi)
        elif k == "macd":
            r = _macd(df)
        else:  # 高いほど良い指標
            r = _pct(s)
        out[k] = pd.Series(r, index=df.index).fillna(0.0).clip(0, 1)
    return out
