"""일별 시세를 모아 만드는 2단계 목록: 1주·1개월 순위, 주도주, 정배열, 기준봉, 낙폭.

금융위 시세는 수정주가가 아니다. 액면분할·감자·권리락이 끼면 이동평균·고점·기간 등락률이 틀어지므로
거래소가 발표한 등락률로 그날 기준가를 되살려 과거 가격을 맞춘다(adjust).
상태를 보여 주는 목록일 뿐 저점 판정이나 매수 신호가 아니다.
"""
import array
import collections
import concurrent.futures
import decimal
import gzip
import json
import math
import os
import re
import time

HISTORY_DAYS = 260           # 약 52주
REFRESH_DAYS = 3             # 최근 며칠은 나중에 고쳐졌을 수 있어 저장본이 있어도 다시 받는다
WORKERS = 2
TIME_BUDGET = 45 * 60        # 초. 작업 제한(60분)에 강제로 끊기기 전에 스스로 멈춰 받은 만큼 저장하게 한다
CACHE_VERSION = 1

PERIODS = {"1w": 5, "1mo": 20}
LEADER_PCT, LEADER_PCT_BIG, LEADER_VALUE = 15.0, 10.0, 100_000_000_000
VALUE_TOP = 500              # 정배열·기준봉 후보: 두 시장 합친 거래대금 상위
CAP_TOP = 200                # 낙폭 후보: 두 시장 합친 시가총액 상위
OVERHEAT_PCT, PULLBACK_PCT = 10.0, 2.0
REF_WINDOW, REF_AVG, REF_PCT, REF_VALUE, REF_MULTIPLE = 20, 20, 15.0, 50_000_000_000, 5.0
REF_MAS, NEAR_PCT = (3, 5, 8, 10, 20), 2.0
DEEP_PCT, LOW_RSI, FULL_YEAR = -30.0, 30.0, 240
MA200, MA200_LAG = 200, 20   # 200일선과 20거래일 전 200일선을 비교한다(stock-analyzer aligned_ma200과 같은 기준)
MA200_DIRS = ("상승", "하락", "횡보")

JUMP_PCT = 30.5              # 가격제한폭(±30%)을 넘는 하루 변화
ADJUST_GAP = 0.5             # 직접 계산한 등락률과 공식 등락률이 이만큼(%p) 다르면 기준가가 바뀐 날로 본다
MAX_RATIO = 200.0            # 이보다 큰 분할·병합 비율은 자료 오류로 본다
MAX_ADJUSTED = 0.3           # 후보의 이만큼 넘게 보정·제외되면 자료나 가정이 잘못된 것으로 보고 멈춘다

KINDS = ("aligned", "pre_aligned")
GROUPS = ("pullback", "trend", "overheat", "broken")
STATUSES = ("breakout", "sideways", "pullback", "broken")

Bar = collections.namedtuple("Bar", "date open high low close volume value pct")
_REIT = re.compile(r"리츠|REIT", re.IGNORECASE)
_EPS = 1e-9


class ListError(RuntimeError):
    """사용자에게 보여도 되는 오류(키·주소를 담지 않는다)."""


# ---------------------------------------------------------------- 일별 자료

def _pack(rows):
    return [[r["code"], r["open"], r["high"], r["low"], r["close"], r["volume"], r["value"], r["official_pct"]] for r in rows]


def _read_day(folder, date, min_rows):
    try:
        with gzip.open(os.path.join(folder, f"{date}.json.gz"), "rt", encoding="utf-8") as f:
            data = json.load(f)
        rows = data["rows"]
        if data["version"] == CACHE_VERSION and data["date"] == date and len(rows) >= min_rows and all(len(r) == 8 for r in rows):
            return rows
    except (OSError, EOFError, ValueError, KeyError, TypeError):
        pass
    return None


def _write_day(folder, date, rows):
    path = os.path.join(folder, f"{date}.json.gz")
    with gzip.open(path + ".tmp", "wt", encoding="utf-8") as f:
        json.dump({"version": CACHE_VERSION, "date": date, "rows": rows}, f, separators=(",", ":"))
    os.replace(path + ".tmp", path)


class History:
    """날짜별 숫자 배열. 전 종목을 봉 객체로 펼치면 400MB 가까이 써서, 종목을 볼 때만 그 종목 봉을 만든다."""

    def __init__(self):
        self.days = {}

    def add(self, date, rows):
        self.days[date] = ({r[0]: n for n, r in enumerate(rows)},
                           array.array("d", [math.nan if v is None else v for r in rows for v in r[1:]]))

    def get(self, code, default=None):
        out = []
        for date in sorted(self.days):
            index, values = self.days[date]
            n = index.get(code)
            if n is not None:
                row = values[n * 7:n * 7 + 7].tolist()
                out.append(Bar(date, *row[:6], None if math.isnan(row[6]) else row[6]))
        return out or default


def load_history(dates, fetch, folder=None, min_rows=0, log=lambda text: None, clock=time.monotonic):
    """거래일 목록(오래된 것부터) → (History, 새로 받은 날 수). 하루라도 못 받으면 멈춘다.

    fetch(날짜)는 그날 전 종목을 준다. 받은 날은 바로 저장해, 중간에 멈춰도 다음 실행이 이어받는다."""
    history, deadline = History(), clock() + TIME_BUDGET
    if folder:
        os.makedirs(folder, exist_ok=True)
        for name in os.listdir(folder):
            if name.split(".")[0] not in dates or name.endswith(".tmp"):
                os.remove(os.path.join(folder, name))
        for d in dates[:-REFRESH_DAYS]:
            rows = _read_day(folder, d, min_rows)
            if rows:
                history.add(d, rows)

    def one(date):
        if clock() > deadline:
            raise ListError("시간이 다 돼 멈췄습니다. 받은 날은 저장되니 다시 실행하면 이어받습니다.")
        rows = _pack(fetch(date))
        if len(rows) < max(min_rows, 1):
            raise ListError(f"{date} 시세가 {len(rows)}종목뿐입니다(덜 받은 것으로 봅니다).")
        if folder:
            _write_day(folder, date, rows)
        return date, rows

    todo = [d for d in dates if d not in history.days]
    log(f"일별 시세 받기 시작: 저장본 {len(dates) - len(todo)}일, 받을 날 {len(todo)}일")
    got = 0
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS)
    try:
        for done in concurrent.futures.as_completed([ex.submit(one, d) for d in todo]):
            history.add(*done.result())
            done._result = None          # 완료된 작업이 원본 행을 계속 쥐고 있지 않게 한다
            got += 1
            if got % 20 == 0:
                log(f"일별 시세 {got}/{len(todo)}일 받음")
    except Exception:
        log(f"일별 시세 {got}/{len(todo)}일까지 받고 멈춤(받은 날은 저장됨, 다음 실행이 이어받음)")
        raise
    finally:
        ex.shutdown(wait=True, cancel_futures=True)
    return history, len(todo)


# ---------------------------------------------------------------- 가격 조정(액면분할 등) 보정

NONE, FIXED, BROKEN = 0, 1, 2     # 조정 없음 / 보정함(화면에 표시) / 보정할 수 없음(제외)


def base_change(prev, b):
    """그날 기준가 / 전일 종가. 조정이 없으면 1.0, 공식 등락률로 설명되지 않는 급변이면 None."""
    raw = (b.close / prev.close - 1) * 100
    if b.pct is not None and abs(raw - b.pct) >= ADJUST_GAP and b.pct > -100:
        ratio = b.close / (1 + b.pct / 100) / prev.close
        return None if abs(b.pct) > JUMP_PCT or not 1 / MAX_RATIO <= ratio <= MAX_RATIO else ratio
    return None if abs(raw) > JUMP_PCT else 1.0


def adjustments(rows, history):
    """기준가가 바뀐 날 목록. date부터의 가격과 맞추려면 그 전 가격에 ratio를 곱한다(다른 출처의 일봉을 보정할 때 쓴다)."""
    out = []
    for r in rows:
        bars = history.get(r["code"], [])
        for prev, b in zip(bars, bars[1:]):
            ratio = base_change(prev, b)
            if ratio not in (None, 1.0):
                out.append({"code": r["code"], "date": f"{b.date[:4]}-{b.date[4:6]}-{b.date[6:]}", "ratio": round(ratio, 6),
                            "change_pct": round(float(b.pct), 2)})
    return sorted(out, key=lambda x: (x["code"], x["date"]))


def adjust(bars):
    """봉 목록 → (마지막 날 기준으로 맞춘 봉, 상태).

    거래소 등락률은 그날 기준가로 계산되므로 종가와 등락률에서 기준가를 되살릴 수 있다. 기준가가 전일 종가와 다르면
    (분할·병합·무상증자·권리락·분할 재상장) 그 전 가격에 기준가/전일 종가를 곱하고 거래량은 나눈다. 거래대금은 그대로다."""
    factor, factors = 1.0, [1.0] * len(bars)
    for n in range(len(bars) - 1, 0, -1):
        ratio = base_change(bars[n - 1], bars[n])
        if ratio is None:                 # 공식 등락률로도 설명되지 않는 급변(정리매매, 등락률 없음 등)
            return bars, BROKEN
        factor *= ratio
        factors[n - 1] = factor
    if factor == 1.0 and all(f == 1.0 for f in factors):
        return bars, NONE
    return [b if f == 1.0 else b._replace(open=b.open * f, high=b.high * f, low=b.low * f, close=b.close * f, volume=b.volume / f)
            for b, f in zip(bars, factors)], FIXED


# ---------------------------------------------------------------- 목록

def _pct(a, b):
    return round((a / b - 1) * 100, 2)


def _base(r):
    return {"code": r["code"], "name": r["name"], "close": int(r["close"]), "change_pct": round(r["change_pct"], 2),
            "value_won": int(r["value"]), "cap_won": int(r["cap"])}


def _sma(bars, n):
    return sum(b.close for b in bars[-n:]) / n if len(bars) >= n else None


def period_rankings(rows, history, dates, top_n):
    """기간 거래대금 합계·기간 등락률 순위. 등락률은 N거래일 전 종가와 기준일 종가를 비교한다."""
    out = {}
    for name, n in PERIODS.items():
        window = dates[-(n + 1):]
        pool = []
        for r in rows:
            bars = [b for b in history.get(r["code"], []) if b.date >= window[0]]
            if not bars or bars[-1].date != dates[-1]:
                continue
            bars, state = adjust(bars)
            whole = bars[0].date == window[0]
            pool.append({**_base(r), "value_won": int(sum(b.value for b in bars if b.date > window[0])),
                         "period_change_pct": _pct(bars[-1].close, bars[0].close) if whole and state != BROKEN else None,
                         "adjusted": state != NONE})
        up = [x for x in pool if (x["period_change_pct"] or 0) > 0]
        out[name] = {"value": sorted(pool, key=lambda x: (-x["value_won"], x["code"]))[:top_n],
                     "up": sorted(up, key=lambda x: (-x["period_change_pct"], -x["value_won"], x["code"]))[:top_n]}
    return out


def leaders(rows, history):
    """주도주 후보: +15% 이상, 또는 +10% 이상이면서 거래대금 1,000억 원 이상. 상장 첫날·리츠는 뺀다."""
    kept = [r for r in rows if not _REIT.search(r["name"]) and len(history.get(r["code"], [])) > 1
            and (r["change_pct"] >= LEADER_PCT or (r["change_pct"] >= LEADER_PCT_BIG and r["value"] >= LEADER_VALUE))]
    return [_base(r) for r in sorted(kept, key=lambda r: (-r["value"], r["code"]))]


def _scan(rows, history, basis, days, make):
    """후보를 훑어 항목을 만든다. 쓰는 구간(최근 days개)의 가격을 보정하고, 보정할 수 없으면 빼고 센다.

    반환: (항목, 보정한 종목 이름, 제외한 종목 이름)"""
    items, fixed, excluded = [], [], []
    for r in rows:
        bars = history.get(r["code"], [])[-days:]
        if not bars or bars[-1].date != basis:
            continue
        bars, state = adjust(bars)
        if state == BROKEN:
            excluded.append(r["name"])
            continue
        if state == FIXED:
            fixed.append(r["name"])
        item = make(r, bars)
        if item:
            items.append({**_base(r), "market": r["market"], **item, "adjusted": state == FIXED})
    if len(fixed) + len(excluded) > len(rows) * MAX_ADJUSTED:
        raise ListError(f"가격 조정 종목이 너무 많습니다({len(fixed) + len(excluded)}/{len(rows)}).")
    return items, fixed, excluded


def classify_aligned(close, ma5, support, ma20):
    dist5, dist = (close / ma5 - 1) * 100, (close / support - 1) * 100
    if (close / ma20 - 1) * 100 > OVERHEAT_PCT + _EPS:
        group = "overheat"
    elif dist < -PULLBACK_PCT - _EPS:
        group = "broken"
    elif min(dist5, dist) <= PULLBACK_PCT + _EPS:
        group = "pullback"
    else:
        group = "trend"
    return group, min(abs(dist5), abs(dist))


def _aligned(r, bars):
    if len(bars) < 60:
        return None
    ma5, ma10, ma20, ma60 = (_sma(bars, n) for n in (5, 10, 20, 60))
    close = bars[-1].close
    if close <= ma20:
        return None
    if ma5 > ma10 > ma20 > ma60:
        kind, support = "aligned", ma20
    elif ma5 > ma60 > ma20:
        kind, support = "pre_aligned", ma60
    else:
        return None
    group, near = classify_aligned(close, ma5, support, ma20)
    return {"kind": kind, "group": group, "dist_ma5_pct": _pct(close, ma5), "dist_ma20_pct": _pct(close, ma20),
            "dist_ma60_pct": _pct(close, ma60), "_near": near}


def ma200_dir(bars):
    """완성 봉(마지막이 기준일) → 200일선 방향 '상승'/'하락'/'횡보', 판단할 수 없으면 None.

    최근 220봉을 adjust로 보정해 지금 200일선과 20거래일 전 200일선을 비교한다. 변화율(%)을 소수 첫째 자리에서
    사사오입(ROUND_HALF_UP)해 0.0이면 횡보다. 봉이 모자라거나 보정할 수 없는 급변이 있으면 None."""
    bars = bars[-(MA200 + MA200_LAG):]
    if len(bars) < MA200 + MA200_LAG:
        return None
    bars, state = adjust(bars)
    if state == BROKEN:
        return None
    closes = [decimal.Decimal(repr(b.close)) for b in bars]
    now, before = sum(closes[-MA200:]), sum(closes[:MA200])      # 길이가 같아 합의 비가 곧 평균의 비다
    if before <= 0:
        return None
    pct = ((now / before - 1) * 100).quantize(decimal.Decimal("0.1"), rounding=decimal.ROUND_HALF_UP)
    return "횡보" if pct == 0 else "상승" if pct > 0 else "하락"


def _is_ref(bars, i):
    if i < REF_AVG:
        return False
    b, prev = bars[i], bars[i - 1]
    avg = sum(x.volume for x in bars[i - REF_AVG:i]) / REF_AVG
    return bool(b.open and b.close > b.open and (b.close / prev.close - 1) * 100 >= REF_PCT - _EPS
                and b.value >= REF_VALUE and avg > 0 and b.volume >= REF_MULTIPLE * avg)


def _ref(r, bars):
    hits = [i for i in range(max(REF_AVG, len(bars) - REF_WINDOW), len(bars)) if _is_ref(bars, i)]
    if not hits:
        return None
    i, last = hits[-1], bars[-1]
    b, close = bars[i], last.close
    status = ("breakout" if close > b.high else "sideways" if close >= b.close else "pullback" if close >= b.low else "broken")
    tags = []
    for n in REF_MAS:
        ma = _sma(bars, n)
        if ma and last.low and last.low <= ma <= close:
            tags.append(f"{n}일선 저가터치")
        elif ma and abs(close / ma - 1) * 100 <= NEAR_PCT + _EPS:
            tags.append(f"{n}일선 근접")
    avg = sum(x.volume for x in bars[i - REF_AVG:i]) / REF_AVG
    return {"status": status, "ref_date": f"{b.date[:4]}-{b.date[4:6]}-{b.date[6:]}", "days_ago": len(bars) - 1 - i,
            "ref_count": len(hits), "ref_high": round(b.high), "ref_low": round(b.low), "ref_close": round(b.close),
            "ref_change_pct": _pct(b.close, bars[i - 1].close), "ref_value_won": int(b.value),
            "vol_multiple": round(b.volume / avg, 1), "vs_ref_close_pct": _pct(close, b.close), "ma_tags": tags}


def _drawdown(rsi14):
    def make(r, bars):
        closes = [b.close for b in bars]
        rsi = rsi14(closes)
        if rsi is None:
            return None
        drop = round((closes[-1] / max(max(b.high, b.close) for b in bars) - 1) * 100, 1)
        if drop > DEEP_PCT and rsi > LOW_RSI:
            return None
        ma = _sma(bars, 120)
        return {"drawdown_pct": drop, "rsi14": rsi, "above_ma120": None if ma is None else closes[-1] >= ma,
                "short_history": len(bars) < FULL_YEAR}
    return make


def market_lists(rows, history, basis, rsi14):
    """두 시장을 합친 목록 3개. rows는 순위 대상(보통주·거래 있음)만 받는다. 반환: (목록, {종류: (보정, 제외) 종목 이름})."""
    by_value = sorted(rows, key=lambda r: (-r["value"], r["code"]))
    by_cap = sorted(rows, key=lambda r: (-r["cap"], r["code"]))[:CAP_TOP]
    no_reit = [r for r in by_value if not _REIT.search(r["name"])]
    out, names = {}, {}
    for kind, pool, days, make, order in (
            ("aligned", by_value[:VALUE_TOP], 60, _aligned,
             lambda x: (KINDS.index(x["kind"]), GROUPS.index(x["group"]), x["_near"], x["code"])),
            ("ref_candle", no_reit[:VALUE_TOP], REF_WINDOW + REF_AVG, _ref, lambda x: (x["days_ago"], -x["ref_value_won"], x["code"])),
            ("drawdown", by_cap, HISTORY_DAYS, _drawdown(rsi14), lambda x: (x["drawdown_pct"], x["rsi14"], x["code"]))):
        items, *names[kind] = _scan(pool, history, basis, days, make)
        items.sort(key=order)
        for x in items:
            x.pop("_near", None)
            if kind == "aligned":
                x["ma200_dir"] = ma200_dir(history.get(x["code"], []))
        out[kind] = {"candidates": len(pool), "excluded_adjust": len(names[kind][1]), "items": items}
    return out, names


# ---------------------------------------------------------------- 내보내기 전 검사

_BASE = {"code": str, "name": str, "close": int, "change_pct": float, "value_won": int, "cap_won": int}
_COMMON = {**_BASE, "market": str, "adjusted": bool}
ITEMS = {
    "leaders": _BASE,
    "period": {**_BASE, "period_change_pct": (float, type(None)), "adjusted": bool},
    "aligned": {**_COMMON, "kind": str, "group": str, "dist_ma5_pct": float, "dist_ma20_pct": float, "dist_ma60_pct": float,
                "ma200_dir": (str, type(None))},
    "ref_candle": {**_COMMON, "status": str, "ref_date": str, "days_ago": int, "ref_count": int, "ref_high": int, "ref_low": int,
                   "ref_close": int, "ref_change_pct": float, "ref_value_won": int, "vol_multiple": float,
                   "vs_ref_close_pct": float, "ma_tags": list},
    "drawdown": {**_COMMON, "drawdown_pct": float, "rsi14": float, "above_ma120": (bool, type(None)), "short_history": bool},
}
_TAG = re.compile(r"(3|5|8|10|20)일선 (저가터치|근접)")


def check_items(kind, items, where, limit):
    spec = ITEMS[kind]
    if not isinstance(items, list) or len(items) > limit:
        raise ListError(f"{where} 개수가 이상합니다.")
    for it in items:
        if not isinstance(it, dict) or set(it) != set(spec):
            raise ListError(f"허용하지 않은 항목 구성: {where}")
        for k, t in spec.items():
            if type(it[k]) not in (t if isinstance(t, tuple) else (t,)) or (type(it[k]) is float and not abs(it[k]) < 1e7):
                raise ListError(f"{where} 값 형식이 이상합니다.")
        if it["close"] <= 0 or not re.fullmatch(r"[0-9A-Z]{6}", it["code"]) or it.get("market", "KOSPI") not in ("KOSPI", "KOSDAQ"):
            raise ListError(f"{where} 값 형식이 이상합니다.")
        if (kind == "aligned" and not (it["kind"] in KINDS and it["group"] in GROUPS and it["ma200_dir"] in MA200_DIRS + (None,))
                or kind == "ref_candle" and not (it["status"] in STATUSES and 0 <= it["days_ago"] < REF_WINDOW
                                                 and all(isinstance(t, str) and _TAG.fullmatch(t) for t in it["ma_tags"]))
                or kind == "drawdown" and not (-100 < it["drawdown_pct"] <= 0 and 0 <= it["rsi14"] <= 100)):
            raise ListError(f"{where} 값이 이상합니다.")
    if len({it["code"] for it in items}) != len(items):
        raise ListError(f"{where}에 같은 종목이 두 번 있습니다.")


def check_lists(lists):
    if not isinstance(lists, dict) or set(lists) != {"aligned", "ref_candle", "drawdown"}:
        raise ListError("허용하지 않은 항목 구성: lists")
    for kind, data in lists.items():
        if set(data) != {"candidates", "excluded_adjust", "items"}:
            raise ListError(f"허용하지 않은 항목 구성: lists.{kind}")
        if type(data["candidates"]) is not int or data["candidates"] < 1 or type(data["excluded_adjust"]) is not int:
            raise ListError(f"lists.{kind} 값 형식이 이상합니다.")
        check_items(kind, data["items"], f"lists.{kind}", data["candidates"])


def check_adjustments(items, basis):
    if not isinstance(items, list) or len(items) > 5000:
        raise ListError("adjustments 개수가 이상합니다.")
    for it in items:
        if (not isinstance(it, dict) or set(it) != {"code", "date", "ratio", "change_pct"}
                or not isinstance(it["code"], str) or not re.fullmatch(r"[0-9A-Z]{6}", it["code"])
                or not isinstance(it["date"], str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", it["date"]) or it["date"] > basis
                or type(it["ratio"]) is not float or not 1 / MAX_RATIO <= it["ratio"] <= MAX_RATIO
                or type(it["change_pct"]) is not float or not abs(it["change_pct"]) <= JUMP_PCT):
            raise ListError("adjustments 값이 이상합니다.")
    if len({(it["code"], it["date"]) for it in items}) != len(items):
        raise ListError("adjustments에 같은 날이 두 번 있습니다.")


def check_market(market, data, top_n):
    check_items("leaders", data["leaders"], f"{market}.leaders", 1000)
    if set(data["periods"]) != set(PERIODS):
        raise ListError(f"허용하지 않은 항목 구성: {market}.periods")
    for period, kinds in data["periods"].items():
        if set(kinds) != {"value", "up"}:
            raise ListError(f"허용하지 않은 항목 구성: {market}.{period}")
        for kind, items in kinds.items():
            where = f"{market}.{period}.{kind}"
            check_items("period", items, where, top_n)
            keys = [it["value_won" if kind == "value" else "period_change_pct"] for it in items]
            if None in keys or keys != sorted(keys, reverse=True) or (kind == "value" and len(items) < top_n):
                raise ListError(f"{where} 순서나 개수가 이상합니다.")
