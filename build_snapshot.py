"""금융위원회 공공데이터로 공개용 시장 스냅샷(latest.json)을 만든다. 표준 라이브러리만 쓴다.

입력은 공공데이터포털 두 API뿐이다(증권사·포털 시세, 계좌, 다른 저장소의 자료를 읽지 않는다).
  15094808 금융위원회_주식시세정보 / 15094807 금융위원회_지수시세정보
인증키는 환경변수 DATA_GO_KR_KEY로만 받고, 주소와 키는 로그·오류 문구에 남기지 않는다.

사용법: DATA_GO_KR_KEY=... python build_snapshot.py --out site/latest.json --cache .cache/prices
"""
import argparse
import datetime
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import warnings

import lists

SCHEMA = 1
BASE = "https://apis.data.go.kr/1160100/"
STOCK = "GetStockSecuritiesInfoService_V3/getStockPriceInfo_V3"
INDEX = "GetMarketIndexInfoService_V3/getStockMarketIndex_V3"
KST = datetime.timezone(datetime.timedelta(hours=9))
MARKETS = {"KOSPI": "코스피", "KOSDAQ": "코스닥"}
KINDS = ("value", "up", "turnover")
TOP_N = 50
PAGE_ROWS = 1000
MAX_BYTES = 1_000_000                           # client/public_snapshot.py가 읽는 한도와 같다
REQUEST_GAP = 0.15                              # 요청 시작 사이 최소 간격(초, 동시에 받는 작업 전체 기준)
TRIES = 6                                       # 1→2→4→8→16초 쉬며 다시 시도한다
MIN_ROWS = {"KOSPI": 700, "KOSDAQ": 1200}      # 이보다 적으면 덜 받은 것으로 보고 멈춘다
MIN_INDEX_DAYS = 200                            # 52주 고점·RSI에 필요한 거래일
LOOKBACK_DATES = 5                              # 지수가 먼저 올라오고 주식이 늦은 날을 위해 거슬러 볼 날 수

SOURCE = {
    "provider": "금융위원회",
    "portal": "공공데이터포털(data.go.kr)",
    "datasets": [
        {"name": "금융위원회_주식시세정보", "url": "https://www.data.go.kr/data/15094808/openapi.do"},
        {"name": "금융위원회_지수시세정보", "url": "https://www.data.go.kr/data/15094807/openapi.do"},
    ],
    "license": "공공누리 제1유형(출처표시)",
    "license_url": "https://www.kogl.or.kr/info/license.do",
    "attribution": "본 자료는 금융위원회가 공공데이터포털에서 공공누리 제1유형(출처표시)으로 개방한 "
                   "'금융위원회_주식시세정보'와 '금융위원회_지수시세정보'를 가공해 만들었습니다.",
}
NOTICE = ("기준일 정규장 종가이며 실시간 시세가 아닙니다. 다음 영업일 오후에 갱신됩니다. "
          "거래량·거래대금은 한국거래소 거래만 포함합니다. 투자 권유가 아닌 참고 자료입니다.")
PRICE_NOTE = ("금융위 시세는 수정주가가 아니어서, 계산 구간에 액면분할·병합·무상증자·권리락 등이 있으면 공식 등락률로 과거 가격을 맞춰 계산하고 "
              "'가격 조정'으로 표시합니다. 맞출 수 없는 종목은 정배열·기준봉·낙폭·기간 상승에서 뺍니다. 현금배당은 반영하지 않습니다.")


class SnapshotError(RuntimeError):
    """사용자에게 보여도 되는 오류(키·주소를 담지 않는다)."""


# ---------------------------------------------------------------- 조회

def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "market-snapshot/1"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


class Pace:
    """동시에 받는 작업들이 함께 지키는 요청 간격. 한 요청이 실패하면 나머지도 같이 쉰다."""

    def __init__(self, clock=time.monotonic, sleep=time.sleep):
        self.lock, self.next, self.clock, self.sleep = threading.Lock(), 0.0, clock, sleep

    def turn(self, gap):
        while True:
            with self.lock:
                now = self.clock()
                if now >= self.next:
                    self.next = now + gap
                    return
                left = self.next - now
            self.sleep(left)

    def hold(self, seconds):
        with self.lock:
            self.next = max(self.next, self.clock() + seconds)


PACE = Pace()


def call(path, key, params, get=_get, tries=TRIES, wait=1):
    """한 쪽을 받아 (행 목록, 전체 건수)를 준다. wait는 재시도 대기의 배수다(테스트는 0)."""
    # 포털은 키를 '인코딩'·'디코딩' 두 모양으로 준다. 어느 쪽을 넣어도 한 번만 인코딩되게 한다.
    key = urllib.parse.unquote(key.strip()) if "%" in key else key.strip()
    url = BASE + path + "?" + urllib.parse.urlencode({"serviceKey": key, "resultType": "json", **params})
    reason = ""
    for n in range(tries):
        if n:
            PACE.hold(wait * 2 ** (n - 1))
        PACE.turn(REQUEST_GAP if wait else 0)
        try:
            text = get(url)
        except urllib.error.HTTPError as exc:
            # 닫지 않으면 Python 3.14가 정리하면서 주소(키 포함)를 ResourceWarning으로 찍는다.
            status = exc.code
            exc.close()
            reason = f"HTTP {status}"
            if status in (401, 403):
                break
            continue
        except Exception as exc:                 # 예외 문구에는 주소(키)가 들어갈 수 있어 종류만 남긴다
            reason = type(exc).__name__
            continue
        try:
            data = json.loads(text)
            data = data.get("response", data)
            header, body = data["header"], data.get("body") or {}
        except (ValueError, KeyError, AttributeError, TypeError):
            found = re.search(r"<(?:returnAuthMsg|returnReasonCode|errMsg)>([A-Z0-9_ .]{1,60})<", text)
            reason = "응답 형식 오류" + (f"({found.group(1)})" if found else "")
            continue
        if str(header.get("resultCode")) not in ("00", "0"):
            reason = f"API 오류 코드 {re.sub(r'[^0-9A-Za-z_-]', '', str(header.get('resultCode')))[:10]}"
            continue
        items = body.get("items") or {}
        rows = items.get("item") if isinstance(items, dict) else items
        rows = [rows] if isinstance(rows, dict) else list(rows or [])
        return rows, int(body.get("totalCount") or 0)
    raise SnapshotError(f"{path.split('/')[-1]} 조회 실패: {reason} ({n + 1}번 시도)")


def fetch_all(path, key, params, get=_get, **kw):
    rows, page = [], 1
    while True:
        got, total = call(path, key, {**params, "numOfRows": PAGE_ROWS, "pageNo": page}, get, **kw)
        rows += got
        if len(rows) >= total:
            return rows
        if not got or page >= 20:
            raise SnapshotError(f"{path.split('/')[-1]} 일부만 받음({len(rows)}/{total})")
        page += 1


def num(v):
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return None


def fetch_index(key, name, today, get=_get, **kw):
    begin = (today - datetime.timedelta(days=400)).strftime("%Y%m%d")
    rows = fetch_all(INDEX, key, {"idxNm": name, "beginBasDt": begin}, get, **kw)
    out = {}
    for r in rows:
        close, high = num(r.get("clpr")), num(r.get("hipr"))
        if r.get("idxNm") == name and close and re.fullmatch(r"\d{8}", str(r.get("basDt"))):
            out[str(r["basDt"])] = {"date": str(r["basDt"]), "close": close, "high": max(high or 0, close), "change_pct": num(r.get("fltRt"))}
    return [out[d] for d in sorted(out)]


def fetch_stocks(key, date, get=_get, **kw):
    rows = []
    for r in fetch_all(STOCK, key, {"basDt": date}, get, **kw):
        code = str(r.get("srtnCd") or "")
        code = code[1:] if len(code) == 7 and code[0] == "A" else code
        close = num(r.get("clpr"))
        if str(r.get("basDt")) != date or r.get("mrktCtg") not in MARKETS or not re.fullmatch(r"[0-9A-Z]{6}", code) or not close:
            continue
        rows.append({"code": code, "name": str(r.get("itmsNm") or code).strip(), "market": r["mrktCtg"], "close": close,
                     "open": num(r.get("mkp")) or 0.0, "high": num(r.get("hipr")) or 0.0, "low": num(r.get("lopr")) or 0.0,
                     "change_pct": num(r.get("fltRt")) or 0.0, "official_pct": num(r.get("fltRt")), "volume": num(r.get("trqu")) or 0.0,
                     "value": num(r.get("trPrc")) or 0.0, "shares": num(r.get("lstgStCnt")) or 0.0, "cap": num(r.get("mrktTotAmt")) or 0.0})
    return rows


# ---------------------------------------------------------------- 계산

def rsi14(values, n=14):
    """와일더 RSI(14)."""
    if len(values) < n + 1:
        return None
    diff = [b - a for a, b in zip(values, values[1:])]
    gain, loss = sum(max(d, 0) for d in diff[:n]) / n, sum(max(-d, 0) for d in diff[:n]) / n
    for d in diff[n:]:
        gain, loss = (gain * (n - 1) + max(d, 0)) / n, (loss * (n - 1) + max(-d, 0)) / n
    return round(100.0 if loss == 0 else 100 - 100 / (1 + gain / loss), 1)


def iso(d):
    return f"{d[:4]}-{d[4:6]}-{d[6:]}"


def index_state(days, basis):
    days = [d for d in days if d["date"] <= basis][-260:]
    if len(days) < MIN_INDEX_DAYS or days[-1]["date"] != basis:
        raise SnapshotError("지수 자료가 모자랍니다.")
    top = max(days, key=lambda d: d["high"])
    last = days[-1]
    return {"close": last["close"], "change_pct": last["change_pct"], "high": top["high"], "high_date": iso(top["date"]),
            "drawdown_pct": round((last["close"] / top["high"] - 1) * 100, 1), "rsi14": rsi14([d["close"] for d in days])}


def rankable(row):
    """순위 대상: 거래가 있었던 보통주(우선주·스팩 제외). 단축코드 끝자리가 0이 아니면 우선주다."""
    return row["code"][-1] == "0" and "스팩" not in row["name"] and row["volume"] > 0


def rankings(rows):
    for r in rows:
        r["turnover"] = r["volume"] / r["shares"] * 100 if r["shares"] else 0.0
    keys = {"value": lambda r: r["value"], "up": lambda r: r["change_pct"], "turnover": lambda r: r["turnover"]}
    out = {}
    for kind in KINDS:
        pool = [r for r in rows if rankable(r) and keys[kind](r) > 0]
        pool.sort(key=lambda r: (-keys[kind](r), -r["value"], r["code"]))
        out[kind] = [{"code": r["code"], "name": r["name"], "close": int(r["close"]), "change_pct": round(r["change_pct"], 2),
                      "value_won": int(r["value"]), "turnover_pct": round(r["turnover"], 2), "cap_won": int(r["cap"])} for r in pool[:TOP_N]]
    return out


def breadth(rows):
    """등락 종목 수(우선주·스팩 포함 전체 상장 종목). 거래가 없던 종목은 따로 센다."""
    live = [r for r in rows if r["volume"] > 0]
    return {"up": sum(r["change_pct"] > 0 for r in live), "flat": sum(r["change_pct"] == 0 for r in live),
            "down": sum(r["change_pct"] < 0 for r in live), "no_trade": len(rows) - len(live), "total": len(rows)}


def build(key, now=None, get=_get, cache=None, log=lambda text: None, **kw):
    now = now or datetime.datetime.now(KST)
    index = {m: fetch_index(key, name, now.date(), get, **kw) for m, name in MARKETS.items()}
    dates = sorted({d["date"] for d in index["KOSPI"]} & {d["date"] for d in index["KOSDAQ"]}, reverse=True)[:LOOKBACK_DATES]
    for basis in dates:
        rows = fetch_stocks(key, basis, get, **kw)
        if rows:
            break
    else:
        raise SnapshotError("최근 거래일의 주식 시세가 없습니다.")
    days = [d["date"] for d in index["KOSPI"] if d["date"] <= basis][-lists.HISTORY_DAYS:]
    if len(days) < lists.HISTORY_DAYS:
        raise SnapshotError(f"거래일이 {len(days)}일뿐입니다.")
    markets = {}
    for m in MARKETS:
        mine = [r for r in rows if r["market"] == m]
        if len(mine) < MIN_ROWS[m]:
            raise SnapshotError(f"{m} 종목이 {len(mine)}개뿐입니다(덜 받은 것으로 봅니다).")
        markets[m] = {"index": index_state(index[m], basis), "breadth": breadth(mine), "rankings": rankings(mine)}
    history, fetched = lists.load_history(days, lambda d: rows if d == basis else fetch_stocks(key, d, get, **kw), cache, sum(MIN_ROWS.values()), log)
    log(f"일별 시세 {len(days)}일: 새로 받음 {fetched}일, 저장본 {len(days) - fetched}일")
    pool = [r for r in rows if rankable(r)]
    for m in MARKETS:
        mine = [r for r in pool if r["market"] == m]
        markets[m].update(leaders=lists.leaders(mine, history), periods=lists.period_rankings(mine, history, days, TOP_N))
    combined, names = lists.market_lists(pool, history, basis, rsi14)
    for kind, (fixed, excluded) in names.items():
        log(f"{kind}: {len(combined[kind]['items'])}종목, 가격 보정 {len(fixed)}종목 {', '.join(fixed[:40])}")
        log(f"{kind}: 보정할 수 없어 제외 {len(excluded)}종목 {', '.join(excluded[:40])}")
    adjustments = lists.adjustments(pool, history)
    log(f"adjustments: 52주 안 기준가 변경 {len(adjustments)}건")
    snap = {"schema": SCHEMA, "basis_date": iso(basis), "generated_at": now.astimezone(KST).isoformat(timespec="seconds"),
            "source": SOURCE, "notice": NOTICE, "price_note": PRICE_NOTE,
            "markets": markets, "lists": combined, "adjustments": adjustments}
    check(snap)
    return snap


# ---------------------------------------------------------------- 내보내기 전 검사

ITEM = {"code": str, "name": str, "close": int, "change_pct": float, "value_won": int, "turnover_pct": float, "cap_won": int}
SHAPE = {
    "": {"schema", "basis_date", "generated_at", "source", "notice", "price_note", "markets", "lists", "adjustments"},
    "market": {"index", "breadth", "rankings", "leaders", "periods"},
    "index": {"close", "change_pct", "high", "high_date", "drawdown_pct", "rsi14"},
    "breadth": {"up", "flat", "down", "no_trade", "total"},
}


def _keys(obj, want, where):
    if not isinstance(obj, dict) or set(obj) != set(want):
        raise SnapshotError(f"허용하지 않은 항목 구성: {where or '최상위'}")


def check(snap):
    """허용한 항목만, 말이 되는 값으로 들어 있는지 본다. 하나라도 어긋나면 배포하지 않는다."""
    _keys(snap, SHAPE[""], "")
    if snap["schema"] != SCHEMA or snap["source"] != SOURCE or snap["notice"] != NOTICE or snap["price_note"] != PRICE_NOTE:
        raise SnapshotError("출처·안내 문구가 바뀌었습니다.")
    if not re.fullmatch(r"\d{4}-\d\d-\d\d", snap["basis_date"]) or snap["basis_date"] > snap["generated_at"][:10]:
        raise SnapshotError("기준일이 이상합니다.")
    _keys(snap["markets"], MARKETS, "markets")
    for m, data in snap["markets"].items():
        _keys(data, SHAPE["market"], m)
        _keys(data["index"], SHAPE["index"], f"{m}.index")
        _keys(data["breadth"], SHAPE["breadth"], f"{m}.breadth")
        _keys(data["rankings"], KINDS, f"{m}.rankings")
        i, b = data["index"], data["breadth"]
        if not (i["close"] > 0 and -100 < i["drawdown_pct"] <= 0 and i["rsi14"] is not None and 0 <= i["rsi14"] <= 100):
            raise SnapshotError(f"{m} 지수 값이 이상합니다.")
        if b["up"] + b["flat"] + b["down"] + b["no_trade"] != b["total"]:
            raise SnapshotError(f"{m} 등락 종목 수가 맞지 않습니다.")
        for kind, items in data["rankings"].items():
            sort_key = {"value": "value_won", "up": "change_pct", "turnover": "turnover_pct"}[kind]
            if len(items) > TOP_N or (kind != "up" and len(items) < TOP_N):
                raise SnapshotError(f"{m}.{kind} 개수가 이상합니다.")
            for it in items:
                _keys(it, ITEM, f"{m}.{kind}")
                if any(type(it[k]) is not t for k, t in ITEM.items()) or it["close"] <= 0 or not re.fullmatch(r"[0-9A-Z]{6}", it["code"]):
                    raise SnapshotError(f"{m}.{kind} 값 형식이 이상합니다.")
            if [it[sort_key] for it in items] != sorted((it[sort_key] for it in items), reverse=True):
                raise SnapshotError(f"{m}.{kind} 순서가 이상합니다.")
        lists.check_market(m, data, TOP_N)
    lists.check_lists(snap["lists"])
    lists.check_adjustments(snap["adjustments"], snap["basis_date"])


def read_checked(path):
    """파일로 받은 스냅샷을 읽어 검사한다(배포 직전·올리기 직전)."""
    with open(path, encoding="utf-8") as f:
        text = f.read(MAX_BYTES + 1)
    if len(text.encode()) > MAX_BYTES:
        raise SnapshotError("파일이 너무 큽니다.")

    def bad(name):
        raise SnapshotError(f"숫자가 아닌 값이 있습니다({name}).")
    snap = json.loads(text, parse_constant=bad)
    try:
        check(snap)
    except (KeyError, TypeError, AttributeError) as exc:
        raise SnapshotError(f"형식이 다릅니다({type(exc).__name__}).") from None
    return snap


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", metavar="파일", help="만들지 않고 이미 만든 파일만 검사한다(인증키 불필요)")
    ap.add_argument("--out", default="site/latest.json")
    ap.add_argument("--cache", help="일별 시세를 저장해 두고 다시 쓸 폴더")
    args = ap.parse_args(argv)
    if args.check:
        try:
            snap = read_checked(args.check)
        except (OSError, ValueError, SnapshotError, lists.ListError) as exc:
            print(f"검사 실패(배포하지 않음): {exc}", file=sys.stderr)
            return 1
        print(f"검사 통과: 기준일 {snap['basis_date']}")
        return 0
    # 경고 문구에는 요청 주소가 들어갈 수 있다. 만들기 단계에서는 어떤 경고도 로그에 찍지 않는다.
    warnings.showwarning = lambda *a, **k: None
    key = os.environ.get("DATA_GO_KR_KEY", "")
    if not key.strip():
        print("중단: DATA_GO_KR_KEY가 없습니다.", file=sys.stderr)
        return 1
    try:
        snap = build(key, cache=args.cache, log=print)
    except (SnapshotError, lists.ListError) as exc:
        print(f"중단(배포하지 않음): {exc}", file=sys.stderr)
        return 1
    except Exception as exc:                     # 역추적에는 키가 섞일 수 있어 종류만 남긴다
        print(f"중단(배포하지 않음): 예상하지 못한 오류 {type(exc).__name__}", file=sys.stderr)
        return 1
    text = json.dumps(snap, ensure_ascii=False, separators=(",", ":"))
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"완료: 기준일 {snap['basis_date']}, {len(text.encode()) / 1024:.0f}KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
