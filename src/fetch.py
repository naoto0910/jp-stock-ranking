"""データ取得: 銘柄一覧(JPX) / 株価(Yahoo Finance) / 財務(Yahoo Finance) / 信用残(JPX)"""
from __future__ import annotations

import io
import json
import logging
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf

log = logging.getLogger(__name__)
JST = timezone(timedelta(hours=9))
JPX = "https://www.jpx.co.jp"
UA = {"User-Agent": "Mozilla/5.0 (stock-ranking bot)"}


# ---------------------------------------------------------------- 銘柄一覧
def load_universe(markets: list[str]) -> pd.DataFrame:
    page = requests.get(f"{JPX}/markets/statistics-equities/misc/01.html", headers=UA, timeout=30).text
    m = re.search(r'href="([^"]*data_j\.xlsx?)"', page)
    if not m:
        raise RuntimeError("JPXの銘柄一覧ファイルが見つかりません")
    raw = requests.get(JPX + m.group(1), headers=UA, timeout=60).content
    df = pd.read_excel(io.BytesIO(raw), dtype=str)
    df = df[df["市場・商品区分"].isin(markets)]
    out = pd.DataFrame({
        "code": df["コード"].str.strip(),
        "name": df["銘柄名"].str.strip(),
        "market": df["市場・商品区分"].str.replace("（内国株式）", "", regex=False),
        "sector": df["33業種区分"].str.strip(),
    })
    log.info("銘柄数: %d", len(out))
    return out.reset_index(drop=True)


# ---------------------------------------------------------------- 株価
def fetch_prices(codes: list[str], batch: int = 100) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """終値・出来高・株式分割（分割比率、分割の無い日は0）を返す"""
    closes, vols, splits = [], [], []
    for i in range(0, len(codes), batch):
        tickers = [f"{c}.T" for c in codes[i:i + batch]]
        for attempt in range(4):
            try:
                df = yf.download(tickers, period="2y", interval="1d", auto_adjust=True, actions=True,
                                 group_by="column", threads=True, progress=False)
                break
            except Exception as e:  # noqa: BLE001
                log.warning("株価取得失敗 (%s) リトライ %d", e, attempt + 1)
                time.sleep(10 * (attempt + 1))
        else:
            continue
        if df.empty:
            continue
        closes.append(df["Close"])
        vols.append(df["Volume"])
        if "Stock Splits" in df:
            splits.append(df["Stock Splits"])
        log.info("株価 %d/%d", min(i + batch, len(codes)), len(codes))
        time.sleep(1)
    close = pd.concat(closes, axis=1) if closes else pd.DataFrame()
    vol = pd.concat(vols, axis=1) if vols else pd.DataFrame()
    split = pd.concat(splits, axis=1) if splits else pd.DataFrame()
    for d in (close, vol, split):
        d.columns = [c.removesuffix(".T") for c in d.columns]
    return close, vol, split


# ---------------------------------------------------------------- 財務
def _num(v):
    try:
        f = float(v)
        return None if math.isnan(f) or math.isinf(f) else f
    except (TypeError, ValueError):
        return None


def _row(df: pd.DataFrame, name: str) -> dict[int, float]:
    """決算書の1行を {年: 値} にする（古い→新しい順）"""
    if df is None or df.empty or name not in df.index:
        return {}
    s = df.loc[name]
    out = {}
    for col, v in s.items():
        v = _num(v)
        if v is not None:
            out[int(pd.Timestamp(col).year)] = v
    return dict(sorted(out.items()))


INFO_KEYS = ["longName", "trailingEps", "bookValue", "dividendRate", "trailingAnnualDividendRate",
             "payoutRatio", "returnOnEquity", "operatingMargins", "grossMargins", "revenueGrowth",
             "totalCash", "totalDebt", "operatingCashflow", "sharesOutstanding", "totalRevenue",
             "lastFiscalYearEnd", "targetMeanPrice", "targetHighPrice", "targetLowPrice",
             "numberOfAnalystOpinions", "recommendationKey"]
TEXT_KEYS = {"longName", "recommendationKey"}


def _info_ok(info: dict) -> bool:
    return any(info.get(k) is not None for k in ("sharesOutstanding", "marketCap", "trailingEps", "bookValue"))


def fetch_fundamental(code: str) -> dict:
    t = yf.Ticker(f"{code}.T")
    info = t.info or {}
    if not _info_ok(info):
        # Yahooに制限されると中身が空で返ってくる。空のまま保存しないよう失敗扱いにする
        raise RuntimeError("info が空")
    inc, bs, cf = t.income_stmt, t.balance_sheet, t.cashflow
    divs = t.dividends
    dividends = [[d.strftime("%Y-%m-%d"), round(float(v), 4)]
                 for d, v in divs.items()] if divs is not None and len(divs) else []
    return {
        "info": {k: (info.get(k) if k in TEXT_KEYS else _num(info.get(k))) for k in INFO_KEYS},
        "revenue": _row(inc, "Total Revenue"),
        "op_income": _row(inc, "Operating Income"),
        "net_income": _row(inc, "Net Income Common Stockholders") or _row(inc, "Net Income"),
        "equity": _row(bs, "Stockholders Equity"),
        "assets": _row(bs, "Total Assets"),
        "div_paid": _row(cf, "Cash Dividends Paid"),
        "buyback": _row(cf, "Repurchase Of Capital Stock"),
        "ocf": _row(cf, "Operating Cash Flow"),
        "dividends": dividends,
        "fetched_at": datetime.now(JST).isoformat(timespec="seconds"),
    }


# ---------------------------------------------------------------- 決算発表予定日
EARNINGS_PAGE = f"{JPX}/listing/event-schedules/financial-announcement/index.html"


def update_earnings_schedule(path: Path, keep_days: int = 400) -> dict[str, list[str]]:
    """JPXの決算発表予定日の一覧を取ってきて、これまでの分と合わせて保存する。
    JPXのページには先の予定しか載らないので、過去の発表日は自分で残しておく。"""
    sched: dict[str, list[str]] = json.loads(path.read_text()) if path.exists() else {}
    try:
        html = requests.get(EARNINGS_PAGE, timeout=30).text
        links = sorted(set(re.findall(r'href="([^"]+\.xlsx?)"', html)))
        added = 0
        for link in links:
            raw = requests.get(JPX + link if link.startswith("/") else link, timeout=60).content
            x = pd.read_excel(io.BytesIO(raw), header=None, skiprows=5)
            for d, c in zip(x[0], x[1]):
                d = pd.to_datetime(d, errors="coerce")
                if pd.isna(d) or pd.isna(c):
                    continue
                c = str(c).strip().split(".")[0]
                ds = d.strftime("%Y-%m-%d")
                if ds not in sched.setdefault(c, []):
                    sched[c].append(ds)
                    added += 1
        log.info("決算発表予定日: %d ファイル / 新しく %d 件", len(links), added)
    except Exception as e:  # noqa: BLE001
        log.warning("決算発表予定日の取得に失敗（前回までの分で続行）: %s", e)
    cutoff = (datetime.now(JST) - timedelta(days=keep_days)).strftime("%Y-%m-%d")
    sched = {c: sorted(d for d in ds if d >= cutoff) for c, ds in sched.items()}
    sched = {c: ds for c, ds in sched.items() if ds}
    path.write_text(json.dumps(sched, ensure_ascii=False, sort_keys=True))
    return sched


def update_fundamentals(cache_path: Path, codes: list[str], refresh_days: int,
                        max_refresh: int, workers: int, earnings: dict | None = None,
                        recheck_days: int = 7) -> dict:
    """財務データを取り直す。
    - 決算発表があった銘柄は翌朝に取り直す（Yahooの反映が遅いこともあるので、発表の recheck_days 日後にもう一度）
    - それ以外は refresh_days 日たったら取り直す（予定表に載っていない銘柄などの保険）"""
    cache: dict = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    earnings = earnings or {}
    now = datetime.now(JST)
    today = now.strftime("%Y-%m-%d")
    look = (now - timedelta(days=30)).strftime("%Y-%m-%d")

    def after_earnings(c, f):
        fd = f[:10]
        for d in earnings.get(c, []):
            if not (look <= d < today):
                continue
            if fd <= d:                           # 発表日より後にまだ取っていない
                return True
            re_d = (datetime.fromisoformat(d) + timedelta(days=recheck_days)).strftime("%Y-%m-%d")
            if re_d <= today and fd < re_d:       # 発表から recheck_days 日後の取り直しがまだ
                return True
        return False

    def reason(c):
        rec = cache.get(c, {})
        f = rec.get("fetched_at")
        if (f is None or "dividends" not in rec or "numberOfAnalystOpinions" not in rec.get("info", {})
                or not _info_ok(rec.get("info", {}))):
            return "missing"
        if after_earnings(c, f):
            return "earnings"
        if now - datetime.fromisoformat(f) > timedelta(days=refresh_days):
            return "old"
        return None

    why = {c: reason(c) for c in codes}
    prio = {"earnings": 0, "missing": 1, "old": 2}
    todo = sorted([c for c in codes if why[c]],
                  key=lambda c: (prio[why[c]], cache.get(c, {}).get("fetched_at") or ""))[:max_refresh]
    n = {k: sum(1 for c in todo if why[c] == k) for k in prio}
    log.info("財務データ更新: %d 銘柄（決算発表後 %d / データ不足 %d / 期限切れ %d）",
             len(todo), n["earnings"], n["missing"], n["old"])

    def job(c):
        for attempt in range(3):
            try:
                return c, fetch_fundamental(c)
            except Exception as e:  # noqa: BLE001
                log.debug("%s 失敗: %s", c, e)
                time.sleep(10 * (attempt + 1))
        return c, None

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for fut in as_completed([ex.submit(job, c) for c in todo]):
            c, data = fut.result()
            if data:
                cache[c] = data
            done += 1
            if done % 100 == 0:
                log.info("財務 %d/%d", done, len(todo))
                cache_path.write_text(json.dumps(cache, ensure_ascii=False))
    cache_path.write_text(json.dumps(cache, ensure_ascii=False))
    return cache


# ---------------------------------------------------------------- 信用残
_MARGIN_RE = re.compile(
    r"(\d{3}[0-9A-Z]0) JP\w{10}株数 Shs\. ([\d,]+) (?:▲ ?)?[\d,]+ [\d.\-]+%? ([\d,]+) ")


def fetch_margin() -> tuple[dict[str, float], str | None]:
    """JPX「銘柄別信用取引残高」PDFから {コード: 信用倍率(買残/売残)} を作る"""
    import pdfplumber

    page = requests.get(f"{JPX}/markets/statistics-equities/margin/01.html", headers=UA, timeout=30).text
    m = re.search(r'href="([^"]*?(\d{8})_mtall\.pdf)"', page)
    if not m:
        log.warning("信用残PDFが見つかりません")
        return {}, None
    raw = requests.get(JPX + m.group(1), headers=UA, timeout=120).content
    out: dict[str, float] = {}
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        for p in pdf.pages:
            for code5, sell, buy in _MARGIN_RE.findall(p.extract_text() or ""):
                s, b = int(sell.replace(",", "")), int(buy.replace(",", ""))
                code = code5[:4]
                out[code] = b / s if s > 0 else (999.0 if b > 0 else None)
    out = {k: v for k, v in out.items() if v is not None}
    log.info("信用倍率: %d 銘柄 (%s)", len(out), m.group(2))
    return out, m.group(2)
