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


class AdjustTest(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(lists.adjust_level(bars([100, 129, 91, 100])), 0)
        self.assertEqual(lists.adjust_level(bars([1000, 200], {1: 0.0})), 2)       # 5대1 분할
        self.assertEqual(lists.adjust_level(bars([1000, 5000], {1: 0.0})), 2)      # 감자
        self.assertEqual(lists.adjust_level(bars([1000, 800], {1: 1.0})), 2)       # 상한가 폭 안의 25% 무상증자
        self.assertEqual(lists.adjust_level(bars([1000, 960], {1: 0.8})), 1)       # 5% 주식배당
        self.assertEqual(lists.adjust_level(bars([1000, 960], {1: None})), 0)
        self.assertEqual(lists.adjust_level(bars([1000, 200], {1: None})), 2)

    def test_split_is_left_out_and_small_adjustment_is_marked(self):
        up = [1000 + 10 * n for n in range(100)]
        split = up[:80] + [c / 5 for c in up[80:]]
        item, names = one("aligned", bars(split, {80: 0.5}))
        self.assertEqual((item, names), (None, ["종목"]))
        self.assertIsNone(one("drawdown", bars(split, {80: 0.5}))[0])
        small = up[:80] + [c * 0.97 for c in up[80:]]
        self.assertTrue(one("aligned", bars(small, {80: 0.56}))[0]["adjusted"])
        self.assertFalse(one("aligned", bars(up))[0]["adjusted"])

    def test_old_split_outside_the_window_does_not_matter(self):
        up = [5000.0] * 100 + [1000 + 10 * n for n in range(100)]
        self.assertFalse(one("aligned", bars(up, {100: 0.0}))[0]["adjusted"])
        self.assertIsNone(one("drawdown", bars(up, {100: 0.0}))[0])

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

    def test_new_listing_and_merge_have_no_period_change(self):
        for series in (bars([1000.0, 1100, 1200]), bars([1000.0] * 30 + [5000.0] * 3, {30: 0.0})):
            out = self.rank(series)["1w"]
            self.assertEqual(out["up"], [])
            self.assertIsNone(out["value"][0]["period_change_pct"])


class ListTest(unittest.TestCase):
    def test_aligned_kinds(self):
        item, _ = one("aligned", bars([1000 + 3 * n for n in range(80)]))
        self.assertEqual((item["kind"], item["group"]), ("aligned", "pullback"))
        self.assertEqual(one("aligned", bars([1000 + 60 * n for n in range(80)]))[0]["group"], "overheat")
        pre = one("aligned", bars([1100.0] * 40 + [1000.0] * 30 + [1000 + 45 * n for n in range(1, 6)]))[0]
        self.assertEqual(pre["kind"], "pre_aligned")
        self.assertIsNone(one("aligned", bars([2000 - 3 * n for n in range(80)]))[0])
        self.assertIsNone(one("aligned", bars([1000 + 3 * n for n in range(59)]))[0])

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
