"""2단계 목록 규칙을 손으로 만든 봉으로 확인한다."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import lists  # noqa: E402
from build_snapshot import rsi14  # noqa: E402
from lists import Bar  # noqa: E402

DAYS = [f"2026{1 + n // 28:02d}{1 + n % 28:02d}" for n in range(lists.HISTORY_DAYS)]


def bars(closes, official=None, volume=1000.0, value=1e9):
    """종가 목록 → 봉(마지막이 기준일). 공식 등락률은 따로 주지 않으면 종가대로다."""
    out = []
    for n, (day, c) in enumerate(zip(DAYS[-len(closes):], closes)):
        prev = closes[n - 1] if n else c
        pct = (official or {}).get(n, round((c / prev - 1) * 100, 2))
        if (official or {}).get(n) is not None:
            prev = c / (1 + pct / 100)          # 기준가가 바뀐 날은 그날 기준가에서 시작한다
        out.append(Bar(day, prev, max(c, prev), min(c, prev), c, volume, value, pct))
    return out


def row(code="000010", close=1000.0, name="종목", **kw):
    return {"code": code, "name": name, "market": "KOSPI", "close": close, "change_pct": 1.0, "value": 1e11, "cap": 1e12, "volume": 1.0, **kw}


def one(kind, series, **kw):
    r = row(close=series[-1].close, **kw)
    others = [row(f"{n:05d}0", name=f"다른{n}") for n in range(100, 110)]
    history = {r["code"]: series, **{o["code"]: bars([1000.0] * 260) for o in others}}
    out, names = lists.market_lists([r] + others, history, DAYS[-1], rsi14)
    return next((x for x in out[kind]["items"] if x["code"] == r["code"]), None), names[kind]


def split_at(prices, day, ratio):
    """day일부터 가격이 ratio배로 바뀐 원시 종가와, 거래소가 발표했을 그날 등락률."""
    raw = [c / ratio if n < day else c for n, c in enumerate(prices)]
    return raw, {day: round((prices[day] / prices[day - 1] - 1) * 100, 2)}


class AdjustTest(unittest.TestCase):
    def check(self, raw, official, state, first=None):
        got, st = lists.adjust(bars(raw, official))
        self.assertEqual(st, state)
        self.assertEqual(got[-1].close, raw[-1])
        if first is not None:
            self.assertAlmostEqual(got[0].close, first, delta=first * 0.0005)
        return got

    def test_real_cases(self):
        # 2026년 실제 사례: 거래소 기준가로 보정되는지 본다
        self.check([788000, 179200], {1: 13.71}, lists.FIXED, 157600)       # LS ELECTRIC 5대1 분할
        self.check([1000, 960], {1: 0.8}, lists.FIXED, 952.4)               # 5% 주식배당
        self.check([1000, 5000], {1: 0.0}, lists.FIXED, 5000)               # 5대1 병합
        self.check([100, 129, 91, 100], None, lists.NONE, 100)

    def test_adjustment_list(self):
        r = row()
        out = lists.adjustments([r], {r["code"]: bars([788000, 179200, 90000, 1], {1: 13.71, 2: 0.45, 3: None})})
        self.assertEqual([x["change_pct"] for x in out], [13.71, 0.45])
        self.assertAlmostEqual(out[0]["ratio"], 0.2, places=4)
        self.assertAlmostEqual(out[1]["ratio"], 0.5, places=3)
        lists.check_adjustments(out, "2026-12-31")
        for bad in ({"ratio": 1}, {"ratio": 0.0001}, {"date": "2027-01-01"}, {"code": "x"}, {"memo": 1}):
            with self.assertRaises(lists.ListError):
                lists.check_adjustments([{**out[0], **bad}], "2026-12-31")

    def test_halt_days_before_relisting(self):
        got = self.check([1000, 1000, 1000, 210], {3: 5.0}, lists.FIXED, 200)
        self.assertEqual([round(b.close) for b in got], [200, 200, 200, 210])

    def test_unexplained_jump_is_left_out(self):
        self.check([1000, 200], {1: -80.0}, lists.BROKEN)                   # 공식 등락률도 같은 급변(정리매매)
        self.check([1000, 200], {1: None}, lists.BROKEN)
        self.check([1000, 900], {1: 45.0}, lists.BROKEN)
        self.check([10, 10000], {1: 0.0}, lists.BROKEN)
        self.check([1000, 960], {1: None}, lists.NONE)

    def test_volume_moves_opposite_and_value_stays(self):
        got, _ = lists.adjust(bars([1000, 200], {1: 0.0}, volume=10.0, value=7.0))
        self.assertEqual([(b.volume, b.value) for b in got], [(50.0, 7.0), (10.0, 7.0)])

    def test_two_events_multiply(self):
        got = self.check([1000, 200, 400], {1: 0.0, 2: 0.0}, lists.FIXED, 400)       # 1대5 분할 뒤 2대1 병합
        self.assertAlmostEqual(got[1].close, 400)

    def test_lists_match_the_unsplit_series(self):
        up = [1000.0 + 10 * n for n in range(100)]
        down = [100000.0 - 300 * n for n in range(200)]
        for kind, prices in (("aligned", up), ("drawdown", down)):
            plain = one(kind, bars(prices))[0]
            raw, official = split_at(prices, 80, 0.2)
            item, (fixed, excluded) = one(kind, bars(raw, official))
            self.assertEqual((fixed, excluded, item["adjusted"], plain["adjusted"]), (["종목"], [], True, False))
            for key in ("kind", "group", "drawdown_pct"):
                self.assertEqual(item.get(key), plain.get(key))
            for key in ("dist_ma20_pct", "dist_ma60_pct", "rsi14"):
                if key in plain:
                    self.assertAlmostEqual(item[key], plain[key], delta=0.1)

    def test_split_is_not_a_reference_candle(self):
        raw = bars([1000.0] * 30 + [5000.0] * 3, {30: 0.0}, volume=1e9, value=1e12)
        self.assertIsNone(one("ref_candle", raw)[0])

    def test_old_split_outside_the_window_does_not_matter(self):
        up = [5000.0] * 100 + [1000 + 10 * n for n in range(100)]
        self.assertFalse(one("aligned", bars(up, {100: 0.0}))[0]["adjusted"])

    def test_too_many_suspects_stop(self):
        rows = [row(f"{n:05d}0") for n in range(10)]
        history = {r["code"]: bars([1000.0] * 99 + [100.0], {99: 0.0}) for r in rows}
        with self.assertRaisesRegex(lists.ListError, "너무 많습니다"):
            lists.market_lists(rows, history, DAYS[-1], rsi14)


class PeriodTest(unittest.TestCase):
    def rank(self, series):
        r = row(close=series[-1].close)
        return lists.period_rankings([r], {r["code"]: series}, DAYS, 50)

    def test_change_and_sum(self):
        out = self.rank(bars([1000.0] * 30 + [1010, 1020, 1030, 1040, 1100]))
        self.assertEqual(out["1w"]["up"][0]["period_change_pct"], 10.0)
        self.assertEqual(out["1w"]["value"][0]["value_won"], 5 * 10 ** 9)
        self.assertEqual(out["1mo"]["value"][0]["value_won"], 20 * 10 ** 9)

    def test_new_listing_has_no_period_change_and_merge_is_corrected(self):
        out = self.rank(bars([1000.0, 1100, 1200]))["1w"]
        self.assertEqual(out["up"], [])
        self.assertIsNone(out["value"][0]["period_change_pct"])
        out = self.rank(bars([1000.0] * 30 + [5500.0] * 3, {30: 10.0}))["1w"]
        self.assertAlmostEqual(out["up"][0]["period_change_pct"], 10.0, delta=0.01)
        self.assertTrue(out["up"][0]["adjusted"])
        self.assertEqual(self.rank(bars([1000.0] * 30 + [5000.0] * 3))["1w"]["up"], [])


class ListTest(unittest.TestCase):
    def test_aligned_kinds(self):
        item, _ = one("aligned", bars([1000 + 3 * n for n in range(80)]))
        self.assertEqual((item["kind"], item["group"]), ("aligned", "pullback"))
        self.assertEqual(one("aligned", bars([1000 + 60 * n for n in range(80)]))[0]["group"], "overheat")
        pre = one("aligned", bars([1100.0] * 40 + [1000.0] * 30 + [1000 + 45 * n for n in range(1, 6)]))[0]
        self.assertEqual(pre["kind"], "pre_aligned")
        self.assertIsNone(one("aligned", bars([2000 - 3 * n for n in range(80)]))[0])
        self.assertIsNone(one("aligned", bars([1000 + 3 * n for n in range(59)]))[0])

    def ma200(self, diff, n=220):
        """220봉: 맨 앞 20봉 합과 맨 뒤 20봉 합의 차이가 diff(원). 200일선 합 200,000원 기준이라 diff 100원 = 0.05%."""
        closes = [1000.0] * n
        closes[-10] += diff
        return lists.ma200_dir(bars(closes))

    def test_ma200_dir(self):
        self.assertEqual(lists.ma200_dir(bars([1000.0 + n for n in range(220)])), "상승")
        self.assertEqual(lists.ma200_dir(bars([2000.0 - n for n in range(220)])), "하락")
        self.assertEqual(lists.ma200_dir(bars([1000.0] * 220)), "횡보")
        # 변화율을 소수 첫째 자리에서 사사오입: ±0.05%는 ±0.1%, ±0.04%는 0.0%
        self.assertEqual({d: self.ma200(d) for d in (100, -100, 80, -80)}, {100: "상승", -100: "하락", 80: "횡보", -80: "횡보"})

    def test_ma200_dir_none(self):
        self.assertIsNone(self.ma200(500, n=219))                                    # 봉 219개
        self.assertIsNone(lists.ma200_dir(bars([1000.0] * 5 + [200.0] * 215, {5: -80.0})))   # 맞추지 못한 급변
        self.assertEqual(lists.ma200_dir(bars([5000.0] * 5 + [1000.0] * 215, {5: 0.0})), "횡보")  # 220봉 안 분할은 보정

    def test_aligned_has_ma200_dir(self):
        up = [1000.0 + 3 * n for n in range(260)]
        self.assertEqual(one("aligned", bars(up))[0]["ma200_dir"], "상승")
        self.assertIsNone(one("aligned", bars(up[-219:]))[0]["ma200_dir"])
        raw, official = split_at(up, 50, 0.2)                                       # 220봉 안 분할도 보정해 같은 판정
        self.assertEqual(one("aligned", bars(raw, official))[0]["ma200_dir"], "상승")
        for key in ("ref_candle", "drawdown"):
            self.assertNotIn("ma200_dir", lists.ITEMS[key])
        item = one("aligned", bars(up))[0]
        for bad in ("보합", 0, ""):
            with self.assertRaises(lists.ListError):
                lists.check_items("aligned", [{**item, "ma200_dir": bad}], "x", 10)
        lists.check_items("aligned", [item, {**item, "code": "000020", "ma200_dir": None}], "x", 10)

    def ref(self, after, **kw):
        s = bars([1000.0] * 30 + [1200.0] + after)
        s[30] = s[30]._replace(open=1010.0, high=1250.0, low=1000.0, volume=kw.get("volume", 5000.0), value=kw.get("value", 5e10))
        return one("ref_candle", s, name=kw.get("name", "종목"))[0]

    def test_ref_candle(self):
        got = {c: self.ref([c])["status"] for c in (1260.0, 1210.0, 1100.0, 990.0)}
        self.assertEqual(got, {1260.0: "breakout", 1210.0: "sideways", 1100.0: "pullback", 990.0: "broken"})
        item = self.ref([1210.0])
        self.assertEqual((item["days_ago"], item["ref_change_pct"], item["vol_multiple"], item["ref_value_won"]), (1, 20.0, 5.0, 5 * 10 ** 10))
        self.assertIsNone(self.ref([1210.0], volume=4999.0))
        self.assertIsNone(self.ref([1210.0], value=4.9e10))
        self.assertIsNone(self.ref([1210.0], name="에이리츠"))
        self.assertIsNone(self.ref([1210.0] * 20))

    def test_drawdown(self):
        item, _ = one("drawdown", bars([1000.0 - 2 * n for n in range(200)]))
        self.assertEqual((item["drawdown_pct"], item["rsi14"], item["above_ma120"], item["short_history"]), (-39.8, 0.0, False, True))
        self.assertIsNone(one("drawdown", bars([1000.0, 999.0] * 100))[0])

    def test_leaders(self):
        rows = [row("000010", change_pct=16.0, value=1e9), row("000020", change_pct=11.0, value=1e11), row("000030", change_pct=11.0, value=9e10),
                row("000040", change_pct=20.0, name="무슨리츠"), row("000050", change_pct=99.0)]
        history = {r["code"]: bars([1.0, 1.0]) for r in rows[:4]} | {"000050": bars([1.0])}
        self.assertEqual([x["code"] for x in lists.leaders(rows, history)], ["000020", "000010"])


class HistoryTest(unittest.TestCase):
    def fetch(self, fail=None):
        def get(date):
            self.calls.append(date)
            if date == fail:
                raise lists.ListError("막힘")
            return [{"code": "000010", "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0, "value": 1.0, "official_pct": 0.0}]
        return get

    def test_resume_after_failure_and_bad_file(self):
        with tempfile.TemporaryDirectory() as d:
            self.calls = []
            days = DAYS[:40]
            with self.assertRaises(lists.ListError):
                lists.load_history(days, self.fetch(days[20]), d)
            saved = set(os.listdir(d))
            self.assertTrue(saved)
            for name, data in ((days[0], b"broken"), ("20200101", b"")):
                with open(os.path.join(d, f"{name}.json.gz"), "wb") as f:
                    f.write(data)
            self.calls = []
            history, fetched = lists.load_history(days, self.fetch(), d)
            self.assertEqual(len(history.get("000010")), 40)
            self.assertIn(days[0], self.calls)
            self.assertLess(fetched, 40)
            self.assertFalse(os.path.exists(os.path.join(d, "20200101.json.gz")))

    def test_time_budget_keeps_what_was_received(self):
        with tempfile.TemporaryDirectory() as d:
            self.calls = []
            with self.assertRaisesRegex(lists.ListError, "이어받습니다"):
                lists.load_history(DAYS[:30], self.fetch(), d, clock=lambda: len(self.calls) * 300.0)
            self.assertTrue(9 <= len(os.listdir(d)) <= 13)

    def test_thin_day_stops(self):
        self.calls = []
        with self.assertRaisesRegex(lists.ListError, "1종목뿐"):
            lists.load_history(DAYS[:5], self.fetch(), None, min_rows=2)


if __name__ == "__main__":
    unittest.main()
