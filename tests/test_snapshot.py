"""네트워크 없이 합성 응답으로 확인한다."""
import contextlib
import copy
import datetime
import gc
import http.client
import io
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
import warnings
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "client")]
import build_snapshot as bs  # noqa: E402
import lists  # noqa: E402
import public_snapshot as ps  # noqa: E402

NOW = datetime.datetime(2027, 1, 4, 14, 7, tzinfo=bs.KST)
KEY = "abc+/=SECRETKEY=="
MIN_ROWS = {"KOSPI": 60, "KOSDAQ": 70}          # 빠르게 돌도록 종목 수를 줄인 시장으로 확인한다


def setUpModule():
    p = mock.patch.dict(bs.MIN_ROWS, MIN_ROWS)
    p.start()
    unittest.addModuleCleanup(p.stop)


def dates(n, last=datetime.date(2026, 12, 30)):
    out = []
    while len(out) < n:
        if last.weekday() < 5:
            out.append(last.strftime("%Y%m%d"))
        last -= datetime.timedelta(days=1)
    return out[::-1]


def stock(i, market, **kw):
    return {"basDt": "20261230", "srtnCd": f"{i:05d}0", "itmsNm": f"종목{i}", "mrktCtg": market, "clpr": "1000", "vs": "1",
            "fltRt": str(round((i % 60 - 29) / 2, 2)), "trqu": str(1000 + i), "trPrc": str(10 ** 9 + i * 10 ** 6),
            "lstgStCnt": "100000", "mrktTotAmt": "5000000000", **kw}


def stocks():
    rows = [stock(i, "KOSPI") for i in range(120)] + [stock(i, "KOSDAQ") for i in range(1000, 1130)]
    rows += [stock(3000, "KOSPI", srtnCd="A000995", itmsNm="가우", trPrc=str(10 ** 15)),
             stock(3001, "KOSPI", itmsNm="나스팩1호", trPrc=str(10 ** 15)),
             stock(3002, "KOSPI", srtnCd="A777770", itmsNm="1등", trPrc=str(10 ** 14), fltRt="29.9"),
             stock(3003, "KOSPI", itmsNm="정지", trqu="0", trPrc="0", fltRt="0"), stock(3004, "KONEX", trPrc=str(10 ** 15))]
    return rows


class Api:
    """주소를 읽어 합성 응답을 주는 가짜 포털."""

    def __init__(self, rows=None, stock_from="20261230", wrap=True):
        self.rows, self.stock_from, self.wrap, self.urls = stocks() if rows is None else rows, stock_from, wrap, []
        self.days = dates(300)

    def past(self, r, date):
        """기준일 자료에서 지난 날짜의 자료를 만든다(기준일 종가·등락률과 이어지는 물결 모양 가격)."""
        back = len(self.days) - 1 - self.days.index(date)
        if not back:
            return {"mkp": r["clpr"], "hipr": r["clpr"], "lopr": r["clpr"], **r}
        seed = int(str(r["srtnCd"])[-6:]) // 10

        def close(k):
            top = float(r["clpr"])
            return top if k == 0 else round(top / (1 + float(r["fltRt"]) / 100) * (1 - 0.2 * math.sin((k - 1) / (9 + seed % 13))), 1)
        c, p = close(back), close(back + 1)
        return {**r, "clpr": str(c), "fltRt": str(round((c / p - 1) * 100, 2)), "mkp": str(p), "hipr": str(max(c, p)), "lopr": str(min(c, p))}

    def __call__(self, url):
        self.urls.append(url)
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        assert q["serviceKey"] == KEY
        if "getStockMarketIndex" in url:
            days = [d for d in dates(300) if d >= q["beginBasDt"]]
            rows = [{"idxNm": q["idxNm"], "basDt": d, "clpr": 5000 + n % 7, "hipr": 9000 if n == 100 else 5010, "fltRt": -1.16}
                    for n, d in enumerate(days)]
        else:
            rows = [{**self.past(r, q["basDt"]), "basDt": q["basDt"]} for r in self.rows] if q["basDt"] <= self.stock_from else []
        size, page = int(q["numOfRows"]), int(q["pageNo"])
        body = {"header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
                "body": {"totalCount": len(rows), "items": {"item": rows[(page - 1) * size:page * size]}}}
        return json.dumps({"response": body} if self.wrap else body)


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.api = Api()
        self.snap = bs.build(KEY, NOW, self.api, wait=0)

    def test_rankings(self):
        k = self.snap["markets"]["KOSPI"]["rankings"]
        self.assertEqual(k["value"][0], {"code": "777770", "name": "1등", "close": 1000, "change_pct": 29.9, "value_won": 10 ** 14,
                                         "turnover_pct": 4.0, "cap_won": 5 * 10 ** 9})
        names = {x["name"] for kind in k.values() for x in kind}
        self.assertFalse(names & {"가우", "나스팩1호", "정지", "종목3004"})
        self.assertEqual([len(k[x]) for x in bs.KINDS], [50, 50, 50])
        self.assertTrue(all(x["change_pct"] > 0 for x in k["up"]))

    def test_breadth_and_index(self):
        m = self.snap["markets"]["KOSPI"]
        b = m["breadth"]
        self.assertEqual((b["total"], b["no_trade"]), (124, 1))
        self.assertEqual(b["up"] + b["flat"] + b["down"], 123)
        self.assertEqual(m["index"]["high"], 9000)
        self.assertEqual(m["index"]["drawdown_pct"], round((m["index"]["close"] / 9000 - 1) * 100, 1))

    def test_basis_and_attribution(self):
        self.assertEqual(self.snap["basis_date"], "2026-12-30")
        self.assertIn("공공누리 제1유형(출처표시)", self.snap["source"]["attribution"])
        self.assertIn("실시간 시세가 아닙니다", self.snap["notice"])
        self.assertLess(len(json.dumps(self.snap, ensure_ascii=False).encode()), 200_000)
        self.assertNotIn("SECRET", json.dumps(self.snap))

    def test_only_government_api_is_called(self):
        self.assertTrue(all(u.startswith("https://apis.data.go.kr/1160100/") for u in self.api.urls))
        self.assertLess(len(self.api.urls), 270)

    def test_stock_later_than_index_steps_back(self):
        self.assertEqual(bs.build(KEY, NOW, Api(stock_from="20261229"), wait=0)["basis_date"], "2026-12-29")

    def test_second_stage_lists(self):
        m = self.snap["markets"]["KOSPI"]
        self.assertEqual(m["leaders"][0]["code"], "777770")
        week = m["periods"]["1w"]
        self.assertEqual(week["value"][0]["value_won"], 5 * 10 ** 14)
        self.assertEqual(len(week["value"]), 50)
        self.assertIn("액면분할", self.snap["price_note"])
        self.assertEqual(self.snap["lists"]["drawdown"]["candidates"], 200)
        self.assertTrue(self.snap["lists"]["aligned"]["items"])
        self.assertEqual({x["market"] for x in self.snap["lists"]["aligned"]["items"]}, {"KOSPI", "KOSDAQ"})

    def test_saved_days_are_reused(self):
        with tempfile.TemporaryDirectory() as d:
            first, again = Api(), Api()
            one = bs.build(KEY, NOW, first, cache=d, wait=0)
            self.assertEqual(len(os.listdir(d)), lists.HISTORY_DAYS)
            two = bs.build(KEY, NOW, again, cache=d, wait=0)
            self.assertEqual(one, two)
            self.assertEqual(one, self.snap)
            self.assertLess(len(again.urls), 8)

    def test_unwrapped_answer_and_encoded_key(self):
        self.assertEqual(bs.build(urllib.parse.quote(KEY, safe=""), NOW, Api(wrap=False), wait=0), self.snap)

    def test_partial_market_stops(self):
        with self.assertRaisesRegex(bs.SnapshotError, "KOSDAQ 종목이"):
            bs.build(KEY, NOW, Api(stocks()[:150]), wait=0)

    def test_rsi(self):
        self.assertEqual(bs.rsi14(list(range(20))), 100.0)
        self.assertIsNone(bs.rsi14([1] * 10))
        self.assertAlmostEqual(bs.rsi14([10, 11] * 20), 50, delta=5)


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.snap = bs.build(KEY, NOW, Api(), wait=0)

    def test_extra_or_broken_fields_stop(self):
        item = lambda s: s["markets"]["KOSPI"]["rankings"]["value"][0]
        for change in (lambda s: s.update(account="1"), lambda s: item(s).update(signal=1), lambda s: item(s).update(close="1000"),
                       lambda s: s["markets"]["KOSPI"]["breadth"].update(up=1), lambda s: s["source"].update(attribution=""),
                       lambda s: s["markets"]["KOSPI"]["rankings"]["value"].reverse(), lambda s: s["markets"].pop("KOSDAQ"),
                       lambda s: s.update(basis_date="2027-01-05"), lambda s: s.update(price_note=""),
                       lambda s: s["lists"].update(signal={}), lambda s: s["lists"]["aligned"]["items"][0].update(memo="x"),
                       lambda s: s["lists"]["aligned"]["items"][0].update(group="매수"),
                       lambda s: s["lists"]["aligned"]["items"][0].update(ma200_dir="보합"),
                       lambda s: s["lists"]["aligned"]["items"][0].pop("ma200_dir"),
                       lambda s: s["lists"]["drawdown"].update(candidates=0),
                       lambda s: s["markets"]["KOSPI"]["periods"]["1w"]["value"].reverse(),
                       lambda s: s["markets"]["KOSPI"]["leaders"][0].update(change_pct=float("nan"))):
            bad = copy.deepcopy(self.snap)
            change(bad)
            with self.assertRaises((bs.SnapshotError, lists.ListError)):
                bs.check(bad)

    def test_key_never_leaks(self):
        def fail(exc):
            def get(url):
                raise exc(url)
            return get
        answers = (fail(lambda u: ValueError(u)), fail(lambda u: urllib.error.HTTPError(u, 403, u, {}, None)),
                   lambda u: f"<x><returnAuthMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</returnAuthMsg><q>{u}</q></x>",
                   lambda u: json.dumps({"header": {"resultCode": u, "resultMsg": u}}), lambda u: "[]")
        for get in answers:
            out = io.StringIO()
            real = bs.build
            self.addCleanup(setattr, warnings, "showwarning", warnings.showwarning)
            with mock.patch.dict(os.environ, {"DATA_GO_KR_KEY": KEY}), contextlib.redirect_stderr(out), contextlib.redirect_stdout(out), \
                    mock.patch.object(bs, "build", lambda key, **kw: real(key, NOW, get, wait=0)):
                self.assertEqual(bs.main(["--out", os.devnull]), 1)
                gc.collect()
            self.assertNotIn("SECRET", out.getvalue())
            self.assertIn("배포하지 않음", out.getvalue())
        self.assertRegex(out.getvalue(), "응답 형식 오류")

    def test_http_error_is_closed(self):
        """경고 숨김에 기대지 않고, 오류 응답 자체가 닫히는지 본다(Python 3.14 ResourceWarning)."""
        for code in (403, 500):
            made = []

            def get(url):
                made.append(urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(b"x")))
                raise made[-1]

            with self.assertRaisesRegex(bs.SnapshotError, f"HTTP {code} \\("):
                bs.call(bs.STOCK, KEY, {}, get, wait=0)
            self.assertEqual(len(made), 1 if code == 403 else bs.TRIES)
            self.assertTrue(all(e.fp.closed for e in made))

    def test_real_http_error_leaves_no_key_in_process_log(self):
        """실제 urllib로 403을 받은 별도 프로세스의 출력 전체에 키가 없는지, 모든 경고를 켜고 본다."""
        code = ("import http.server, threading, sys; sys.path.insert(0, sys.argv[1]); import build_snapshot as bs\n"
                "class H(http.server.BaseHTTPRequestHandler):\n"
                "    def do_GET(self): self.send_error(403)\n"
                "    def log_message(self, *a): pass\n"
                "s = http.server.HTTPServer(('127.0.0.1', 0), H); threading.Thread(target=s.serve_forever, daemon=True).start()\n"
                "bs.BASE = f'http://127.0.0.1:{s.server_port}/'; sys.exit(bs.main(['--out', '/dev/null']))\n")
        env = {**os.environ, "DATA_GO_KR_KEY": KEY, "no_proxy": "*"}
        r = subprocess.run([sys.executable, "-W", "always", "-X", "dev", "-c", code, ROOT], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("HTTP 403", r.stderr)
        self.assertNotIn("SECRET", r.stdout + r.stderr)
        self.assertNotIn("serviceKey", r.stdout + r.stderr)

    def test_dropped_connection_is_retried(self):
        """연결 끊김·시간 초과·5xx를 겪어도 이어서 받고, 기다리는 시간은 1→2→4→8초로 는다."""
        ok = Api()
        bad = [http.client.RemoteDisconnected("x"), urllib.error.URLError("x"), TimeoutError(), "503"]
        now, slept = [0.0], []

        def sleep(s):
            slept.append(round(s, 2))
            now[0] += s

        def get(url):
            if not bad:
                return ok(url)
            exc = bad.pop(0)
            raise urllib.error.HTTPError(url, 503, "x", {}, io.BytesIO(b"")) if exc == "503" else exc

        with mock.patch.object(bs, "PACE", bs.Pace(lambda: now[0], sleep)):
            rows, total = bs.call(bs.STOCK, KEY, {"basDt": "20261230", "numOfRows": 10, "pageNo": 1}, get)
            self.assertEqual((len(rows), slept), (10, [1, 2, 4, 8]))
            bs.call(bs.STOCK, KEY, {"basDt": "20261230", "numOfRows": 10, "pageNo": 1}, get)
            self.assertEqual(slept[4:], [bs.REQUEST_GAP])

    def test_one_failure_makes_every_worker_wait(self):
        now, slept = [0.0], []

        def sleep(s):
            slept.append(round(s, 2))
            now[0] += s
        pace = bs.Pace(lambda: now[0], sleep)
        pace.turn(0.15)
        pace.hold(8)
        pace.turn(0.15)
        self.assertEqual(slept, [8])

    def test_failure_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"DATA_GO_KR_KEY": ""}), \
                contextlib.redirect_stderr(io.StringIO()):
            path = os.path.join(d, "x.json")
            self.assertEqual(bs.main(["--out", path]), 1)
            self.assertFalse(os.path.exists(path))

    def test_workflow_only_checks_and_deploys(self):
        with open(os.path.join(ROOT, ".github/workflows/publish.yml"), encoding="utf-8") as f:
            text = f.read()
        for word in ("pull_request", "secrets.", "schedule", "self-hosted", "DATA_GO_KR_KEY"):
            self.assertNotIn(word, text)
        self.assertIn("path: site\n", text)
        self.assertIn("build_snapshot.py --check data/latest.json", text)
        self.assertTrue(all(re.search(r"@[0-9a-f]{40} ", line) for line in text.splitlines() if "uses:" in line))


class ClientTest(unittest.TestCase):
    def setUp(self):
        ps._CACHE.clear()
        ps._CACHE.update(at=None, data=None)

    def test_cache_then_stale_then_none(self):
        now, calls = [0], []

        def ok(url):
            calls.append(url)
            return {"basis_date": "2026-12-30"}

        def bad(url):
            raise OSError

        self.assertEqual(ps.load_snapshot("u", bad, lambda: 0), (None, "none"))
        ps._CACHE["at"] = None
        self.assertEqual(ps.load_snapshot("u", ok, lambda: now[0])[1], "fresh")
        now[0] = 599
        ps.load_snapshot("u", ok, lambda: now[0])
        self.assertEqual(len(calls), 1)
        now[0] = 700
        self.assertEqual(ps.load_snapshot("u", bad, lambda: now[0]), ({"basis_date": "2026-12-30"}, "stale"))

    def test_https_only(self):
        with self.assertRaises(ValueError):
            ps._read("http://example.com/latest.json")


if __name__ == "__main__":
    unittest.main()
