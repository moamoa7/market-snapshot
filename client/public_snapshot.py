"""공유 앱(app.py)에서 공개 스냅샷을 읽는 함수. 표준 라이브러리만 쓴다.

    from public_snapshot import load_snapshot
    data, state = load_snapshot("https://<계정>.github.io/market-snapshot/latest.json")

state: "fresh"(방금 읽음·캐시), "stale"(읽기 실패라 마지막 정상본), "none"(보여줄 것이 없음, data=None).
화면에는 data["price_note"](2단계 목록을 보일 때), data["basis_date"]와 data["source"]["attribution"], data["notice"]를 꼭 함께 보인다.
종목명 등 글자는 HTML로 넣을 때 이스케이프한다.
"""
import json
import threading
import time
import urllib.request

SCHEMA = 1
TTL = 600            # 하루 한 번 바뀌는 자료라 10분이면 충분하다
MAX_BYTES = 1_000_000

_LOCK = threading.Lock()
_CACHE = {"at": None, "data": None}


def _read(url):
    if not url.startswith("https://"):
        raise ValueError("https 주소만 읽습니다")
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "shared-app/1"}), timeout=8) as r:
        raw = r.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("파일이 너무 큽니다")
    data = json.loads(raw.decode("utf-8"))
    if data.get("schema") != SCHEMA or not data.get("basis_date") or not data.get("markets") or not data["source"]["attribution"]:
        raise ValueError("형식이 다릅니다")
    return data


def load_snapshot(url, read=_read, clock=time.monotonic):
    with _LOCK:
        if _CACHE["at"] is not None and clock() - _CACHE["at"] < TTL:
            return _CACHE["data"], _CACHE.get("state", "fresh")
        try:
            _CACHE.update(data=read(url), state="fresh")
        except Exception:
            _CACHE["state"] = "stale" if _CACHE["data"] else "none"
        _CACHE["at"] = clock()
        return _CACHE["data"], _CACHE["state"]
