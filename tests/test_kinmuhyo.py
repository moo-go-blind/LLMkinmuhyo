"""kinmuhyo スキルのテスト（架空データのみ。勤務表の作成部分は scipy が必要）。

  python3 -m unittest discover -s skills/tests
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "kinmuhyo", "scripts")
sys.path.insert(0, SCRIPTS)

from kmh import calendar as cal  # noqa: E402
from kmh import engine, exact, model  # noqa: E402
from kmh.export import build_spec, read_back  # noqa: E402
from kmh.importer import detect, import_previous  # noqa: E402
from kmh.ops import OpError, apply_ops, resolve_dates  # noqa: E402
from kmh.render import render_all  # noqa: E402
from kmh.xlsx import SpecBuilder, read_workbook, write_spec  # noqa: E402


def sample_state(month="2027-01", nurses=20, care=3):
    st = model.new_state(month=month, ward_name="テスト病棟")
    st["staffing"] = [
        {"days": "weekday", "band": "day", "min": 8, "nurseMin": 7, "careMin": 1, "leaderMin": 1, "newcomerMax": 2},
        {"days": "holiday", "band": "day", "min": 6, "nurseMin": 5, "careMin": 1, "leaderMin": 1, "newcomerMax": 2},
        {"days": "all", "band": "night", "min": 3, "max": 3, "nurseMin": 3, "leaderMin": 1, "newcomerMax": 1},
    ]
    st["ward"]["defaultDaysOff"] = 10
    for i in range(1, nurses + 1):
        st["staff"].append({"name": f"看護師{i:02d}", "dayLeader": i <= 8, "nightLeader": i <= 6,
                            "newcomer": i in (17, 18), "canDo": ["日"] if i >= nurses - 1 else ["日", "夜"],
                            "ngDays": ["sat", "sun", "holiday"] if i >= nurses - 1 else []})
    for i in range(1, care + 1):
        st["staff"].append({"name": f"介護職{i:02d}", "job": "care", "canDo": ["日"]})
    return model.normalize(st)


class CalendarTest(unittest.TestCase):
    def test_holidays(self):
        h = cal.holidays_of_year(2026)
        self.assertIn("2026-05-06", h)  # 振替休日
        self.assertIn("2026-09-22", h)  # 国民の休日
        self.assertEqual(cal.public_holidays_between("2027-01-01", "2027-01-31"), ["2027-01-01", "2027-01-11"])


class EngineTest(unittest.TestCase):
    def test_solves_without_hard_violations(self):
        st = sample_state()
        st["requests"] = [{"staff": "看護師03", "date": "2027-01-05", "code": "有", "level": "fixed"},
                          {"staff": "看護師04", "date": "2027-01-10", "code": "休", "level": "prefer"}]
        st["prior"] = {"看護師01": ["日", "日", "休", "休", "日", "日", "夜"]}
        sched, eng, _ = engine.solve(st, seconds=4)
        hard = [i for i in eng.issues() if i["level"] == "hard"]
        self.assertEqual(hard, [], [i["msg"] for i in hard])
        self.assertEqual(sched["看護師03"][4], "有")
        self.assertEqual(sched["看護師01"][:2], ["明", "休"])  # 前月末の夜勤の続き
        for name, row in sched.items():
            for i, x in enumerate(row[:-1]):
                if x == "夜":
                    self.assertEqual(row[i + 1], "明", name)
        # 土日祝不可の職員は土日に入らない
        days = cal.date_range("2027-01-01", "2027-01-31")
        for i, d in enumerate(days):
            if cal.weekday_index(d) >= 5:
                self.assertEqual(sched["看護師20"][i], "休")

    def test_capacity_shortage_is_reported(self):
        st = sample_state(nurses=12, care=1)
        cap = engine.Engine(st).capacity()
        self.assertGreater(cap["short"], 0)


class OpsTest(unittest.TestCase):
    def setUp(self):
        self.st = sample_state()
        self.st["schedule"], _, _ = engine.solve(self.st, seconds=2)

    def test_dates(self):
        v = model.View(self.st)
        self.assertEqual(resolve_dates(v, "12-14"), ["2027-01-12", "2027-01-13", "2027-01-14"])
        self.assertEqual(len(resolve_dates(v, "毎週水")), 4)
        self.assertEqual(resolve_dates(v, "1/5"), ["2027-01-05"])

    def test_rule_violation_needs_force(self):
        ops = [{"op": "cell", "staff": "看護師20", "date": "2", "code": "日"}]  # 土曜・土日祝不可
        with self.assertRaises(OpError):
            apply_ops(self.st, ops)
        new, _, _ = apply_ops(self.st, [dict(ops[0], force=True)])
        self.assertEqual(new["schedule"]["看護師20"][1], "日")
        self.assertIn(1, new["forced"]["看護師20"])

    def test_all_or_nothing(self):
        with self.assertRaises(OpError):
            apply_ops(self.st, [{"op": "ward", "set": {"maxConsecutiveWorkDays": 4}},
                                {"op": "staff", "staff": "存在しない人", "set": {"newcomer": True}}])
        self.assertEqual(self.st["ward"]["maxConsecutiveWorkDays"], 5)

    def test_regen_keeps_locked_cell(self):
        # 生成結果は時間制限つきで毎回少し変わるので、夜勤の続き（明・休）でない日勤の日を選ぶ
        row = self.st["schedule"]["看護師05"]
        d = next(i for i in range(1, len(row)) if row[i] == "日" and row[i - 1] not in ("夜", "明"))
        new, _, _ = apply_ops(self.st, [{"op": "cell", "staff": "看護師05", "date": str(d + 1), "code": "休"}])
        sched, eng, _ = engine.solve(new, seconds=2, keep=True)
        self.assertEqual(sched["看護師05"][d], "休")
        self.assertIn(d, new["locks"]["看護師05"])

    def test_staff_settings(self):
        new, _, flags = apply_ops(self.st, [
            {"op": "staff", "staff": "看護師05さん", "set": {"canDo": "-夜", "offWeekdays": "水", "limits": {"土日祝": [None, 3]}}},
            {"op": "staffing", "days": "土日祝", "band": "日勤", "set": {"min": 7}},
        ])
        s = model.find_staff(new, "看護師05")
        self.assertEqual(s["canDo"], ["日"])
        self.assertEqual(s["offWeekdays"], ["wed"])
        self.assertTrue(new["stale"])
        self.assertIn("settings", flags)


class ImportTest(unittest.TestCase):
    def make_prev_xlsx(self, path):
        """病院でよくある形（タイトル行・No/氏名/職種・日付・曜日行・集計行）の前月表"""
        prev = sample_state(month="2026-12")
        prev["ward"]["defaultDaysOff"] = 9
        sched, _, _ = engine.solve(prev, seconds=2)
        b = SpecBuilder()
        sh = b.sheet("12月")
        b.put(sh, 1, 1, "令和8年12月 勤務表")
        for c, t in enumerate(["No", "氏名", "職種"], 1):
            b.put(sh, 3, c, t)
        for d in range(31):
            b.put(sh, 3, 4 + d, d + 1)
            b.put(sh, 4, 4 + d, "火水木金土日月"[d % 7])
        for r, (name, row) in enumerate(sched.items(), 5):
            b.put(sh, r, 1, r - 4)
            b.put(sh, r, 2, name)
            b.put(sh, r, 3, "介護福祉士" if "介護" in name else "看護師")
            for d, x in enumerate(row):
                y = {"休": "公", "夜": "夜L" if name in ("看護師01", "看護師02") else "夜"}.get(x, x)
                b.put(sh, r, 4 + d, y)
        b.put(sh, r + 1, 2, "日勤数")
        with open(path, "wb") as fh:
            fh.write(write_spec(b.spec()))
        return sched

    def test_import_previous_month(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "prev.xlsx")
            prev = self.make_prev_xlsx(path)
            _, grid = read_workbook(path)[0]
            lay = detect(grid)
            self.assertEqual(lay["headerRow"], 2)
            self.assertEqual(len(lay["staffRows"]), 23)
            st = model.new_state(month="2027-01")
            text = import_previous(st, path)
            self.assertIn("職員 23人", text)
            self.assertEqual(len(st["staff"]), 23)
            self.assertIn("公", [c["symbol"] for c in st["codes"]])  # 病棟の記号に合わせる
            a = model.find_staff(st, "看護師01")
            self.assertTrue(a["nightLeader"])
            self.assertEqual(model.find_staff(st, "介護職01")["job"], "care")
            self.assertEqual(model.find_staff(st, "看護師20")["ngDays"], ["sat", "sun", "holiday"])
            self.assertEqual(len(st["prior"]["看護師01"]), 7)
            self.assertEqual(st["prior"]["看護師01"][-1], {"休": "公"}.get(prev["看護師01"][-1], prev["看護師01"][-1]))


class SourceFormatTest(unittest.TestCase):
    """Excel以外（CSV・TSV・PDF・画像・書き起こし）からの取り込み"""

    def setUp(self):
        prev = sample_state(month="2026-12")
        prev["ward"]["defaultDaysOff"] = 9
        self.sched, _, _ = engine.solve(prev, seconds=2)
        self.days = cal.date_range("2026-12-01", "2026-12-31")
        self.rows = [["氏名", "職種"] + [str(i + 1) for i in range(31)],
                     ["", ""] + [cal.WEEKDAY_JA[cal.weekday_index(d)] for d in self.days]]
        for name, row in self.sched.items():
            self.rows.append([name, "介護福祉士" if "介護" in name else "看護師"] + row)
        self.rows.append(["日勤数", ""] + [str(sum(1 for r in self.sched.values() if r[i] == "日")) for i in range(31)])

    def _write(self, path, delimiter=",", encoding="utf-8", rows=None):
        import csv

        with open(path, "w", encoding=encoding, newline="") as fh:
            csv.writer(fh, delimiter=delimiter).writerows(rows or self.rows)

    def _import(self, path, **kw):
        st = model.new_state(month="2027-01")
        text = import_previous(st, path, prev_month="2026-12", **kw)
        return st, text

    def test_csv_shift_jis_and_tsv(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = os.path.join(tmp, "prev.csv"), os.path.join(tmp, "prev.tsv")
            self._write(a, encoding="cp932")
            self._write(b, delimiter="\t")
            st_a, text = self._import(a)
            st_b, _ = self._import(b)
            self.assertEqual(len(st_a["staff"]), 23)
            self.assertIn("✓ 集計行「日勤数」", text)
            self.assertEqual(st_a["staff"], st_b["staff"])
            self.assertEqual(st_a["prior"]["看護師01"], self.sched["看護師01"][-7:])

    def test_pdf_table(self):
        try:
            import pdfplumber  # noqa: F401
            from reportlab.lib.pagesizes import A3, landscape
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.cidfonts import UnicodeCIDFont
            from reportlab.platypus import SimpleDocTemplate, Table, TableStyle
        except ImportError:
            self.skipTest("pdfplumber / reportlab がない環境")
        pdfmetrics.registerFont(UnicodeCIDFont("HeiseiKakuGo-W5"))
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "prev.pdf")
            doc = SimpleDocTemplate(path, pagesize=landscape(A3))
            table = Table(self.rows)
            table.setStyle(TableStyle([("FONT", (0, 0), (-1, -1), "HeiseiKakuGo-W5", 7),
                                       ("GRID", (0, 0), (-1, -1), 0.3, "black")]))
            doc.build([table])
            st, text = self._import(path)
            self.assertEqual(len(st["staff"]), 23, text)
            self.assertIn("✓ 集計行「日勤数」", text)

    def test_image_needs_transcription(self):
        from kmh.sources import NeedsTranscription

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "shift.jpg")
            with open(path, "wb") as fh:
                fh.write(b"\xff\xd8\xff")
            with self.assertRaises(NeedsTranscription) as ctx:
                self._import(path)
            self.assertIn("image-tiles", str(ctx.exception))

    def test_transcribed_csv_checks(self):
        rows = [list(r) for r in self.rows]
        for r in rows[2:-1]:
            r[2:] = ["空" if x == "休" else x for x in r[2:]]
        target = next(r for r in rows[2:-1] if "夜" in r[2:-1])
        i = target.index("夜", 2)
        target[i] = "日"            # 誤読（夜→日）
        rows[3][10] = ""            # 書き漏れ
        rows[4][5] = "?"            # 読めない
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "transcribed.csv")
            self._write(path, rows=rows)
            st, text = self._import(path, transcribed=True)
            self.assertIn("書き起こしが空のセル 1個", text)
            self.assertIn("読めなかったセル(?) 1個", text)
            self.assertIn("集計行「日勤数」と合わない日", text)
            self.assertIn("夜勤→明けの並びが崩れている所", text)
            self.assertIn(target[0], text.split("夜勤→明けの並び")[1])
            self.assertEqual(len(st["staff"]), 23)


class RoundTripTest(unittest.TestCase):
    def test_excel_and_html_round_trip(self):
        st = sample_state()
        st["schedule"], _, _ = engine.solve(st, seconds=2)
        with tempfile.TemporaryDirectory() as tmp:
            res = render_all(st, tmp)
            with open(res["paths"]["html"], encoding="utf-8") as fh:
                html = fh.read()
            self.assertNotIn("__KINMUHYO_DATA__", html)
            # Excelのセルを1つ書き換えて読み戻す
            spec = build_spec(st)
            sheet = spec["sheets"][0]
            meta = sheet["meta"]
            row, col = meta["firstStaffRow"] + 4, meta["firstDayCol"] + 9
            old = st["schedule"]["看護師05"][9]
            new_code = "有" if old != "有" else "休"
            for cell in sheet["cells"]:
                if cell[0] == row and cell[1] == col:
                    cell[2] = new_code
            path = os.path.join(tmp, "edited.xlsx")
            with open(path, "wb") as fh:
                fh.write(write_spec(spec))
            new, notes = read_back(path, st)
            self.assertEqual(new["schedule"]["看護師05"][9], new_code)
            self.assertIn(9, new["locks"]["看護師05"])
            # 別チャットでの復元（状態なし）
            restored, _ = read_back(res["paths"]["html"], None)
            self.assertEqual(restored["schedule"], st["schedule"])
            restored2, _ = read_back(res["paths"]["xlsx"], None)
            self.assertEqual(restored2["schedule"], st["schedule"])


class CliTest(unittest.TestCase):
    def test_cli_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli = [sys.executable, os.path.join(SCRIPTS, "kinmuhyo.py"), "--out", tmp]
            run = lambda *a: subprocess.run(cli + list(a), capture_output=True, text=True)  # noqa: E731
            r = run("init", "--month", "2027-02", "--shift", "three_shift")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            ops = [{"op": "staff_add", "name": f"N{i:02d}", "leader": i <= 8} for i in range(1, 27)]
            ops.append({"op": "staffing", "days": "平日", "band": "日勤", "set": {"min": 8, "nurseMin": 8, "careMin": 0}})
            ops.append({"op": "staffing", "days": "土日祝", "band": "日勤", "set": {"min": 5, "nurseMin": 5, "careMin": 0}})
            r = run("edit", json.dumps(ops, ensure_ascii=False))
            self.assertEqual(r.returncode, 0, r.stdout)
            r = run("generate", "--seconds", "4")
            self.assertIn("ルール違反: 0件", r.stdout)
            r = run("edit", '[{"op":"cell","staff":"N03","date":"10","code":"休"}]', "--regen", "--seconds", "2")
            self.assertEqual(r.returncode, 0, r.stdout)
            r = run("edit", '[{"op":"nope"}]')
            self.assertEqual(r.returncode, 2)
            self.assertIn("不明な操作", r.stdout)
            self.assertTrue(os.path.exists(os.path.join(tmp, "kinmuhyo_2027-02.html")))


class StrictTest(unittest.TestCase):
    """ルールを必ず守る作成（scipy）。違反のある表は出さず、作れないときは理由と試算を返す。"""

    def test_feasible_has_no_violations(self):
        st = sample_state()
        st["requests"] = [{"staff": "看護師03", "date": "2027-01-05", "code": "有", "level": "fixed"},
                          {"staff": "看護師05", "date": "2027-01-07", "code": "!夜", "level": "absolute"}]
        st["prior"] = {"看護師01": ["日", "日", "休", "休", "日", "日", "夜"]}
        st["avoidPairs"] = [{"staff": ["看護師01", "看護師02"], "scope": "all"}]
        res = exact.solve_strict(st, seconds=60)
        self.assertEqual(res["status"], "ok", res.get("note"))
        eng = res["engine"]
        hard = [i["msg"] for i in eng.issues() if i["level"] == "hard"]
        self.assertEqual(hard, [])
        sched = res["schedule"]
        self.assertEqual(sched["看護師03"][4], "有")
        self.assertNotEqual(sched["看護師05"][6], "夜")
        self.assertEqual(sched["看護師01"][:2], ["明", "休"])  # 前月末の夜勤の続き
        # 組み合わせNG（全勤務）: 同じ時間帯に2人とも入らない
        for d in range(eng.D):
            a, b = eng.grid[0][d], eng.grid[1][d]
            if eng.count[a] > 0 and eng.count[b] > 0:
                self.assertFalse(set(eng.bands[a]) & set(eng.bands[b]), f"{d + 1}日 {eng.sym[a]} {eng.sym[b]}")

    def test_infeasible_returns_reasons_and_suggestion(self):
        st = sample_state(nurses=14, care=2)
        res = exact.solve_strict(st, seconds=60)
        self.assertEqual(res["status"], "infeasible")
        self.assertNotIn("schedule", res)
        self.assertTrue(res["problems"])
        found = exact.suggest(st, False, res["near"], budget=60)
        self.assertTrue(found)
        fixed, _, _ = apply_ops(st, found[0]["ops"])
        self.assertTrue(exact.feasible(fixed, False, 30))

    def test_bottleneck_leaders(self):
        st = sample_state()
        for s in st["staff"]:
            s["nightLeader"] = s["name"] in ("看護師01", "看護師02")
            if s["nightLeader"]:
                s["limits"] = {"夜": [0, 5]}
        eng = engine.Engine(st, load_schedule=False)
        hints = exact.bottlenecks(eng)
        self.assertTrue(any("リーダー" in h and "足りません" in h for h in hints), hints)
        self.assertEqual(exact.solve_strict(st, seconds=60)["status"], "infeasible")


class StrictCliTest(unittest.TestCase):
    def test_failure_keeps_state_and_regen_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli = [sys.executable, os.path.join(SCRIPTS, "kinmuhyo.py"), "--out", tmp]
            run = lambda *a: subprocess.run(cli + list(a), capture_output=True, text=True)  # noqa: E731
            self.assertEqual(run("init", "--month", "2027-02").returncode, 0)
            ops = [{"op": "staff_add", "name": f"N{i:02d}"} for i in range(1, 9)]
            ops.append({"op": "staffing", "days": "平日", "band": "日勤", "set": {"min": 6, "nurseMin": 6, "careMin": 0}})
            self.assertEqual(run("edit", json.dumps(ops, ensure_ascii=False)).returncode, 0)
            r = run("generate", "--seconds", "20")
            self.assertEqual(r.returncode, 3, r.stdout)
            self.assertIn("作れませんでした", r.stdout)
            st = model.load(tmp)
            self.assertIsNone(st["schedule"])
            self.assertEqual(st["lastFailure"]["status"], "infeasible")
            with open(os.path.join(tmp, "kinmuhyo_2027-02.html"), encoding="utf-8") as fh:
                self.assertIn("lastFailure", fh.read())
            # 成立する条件に直すと作れる
            ops = [{"op": "staffing", "days": "平日", "band": "日勤", "set": {"min": 2, "nurseMin": 2}},
                   {"op": "staffing", "days": "土日祝", "band": "日勤", "set": {"min": 1, "nurseMin": 1}},
                   {"op": "staffing", "days": "毎日", "band": "夜勤", "set": {"min": 1, "max": 1, "nurseMin": 1}}]
            self.assertEqual(run("edit", json.dumps(ops, ensure_ascii=False)).returncode, 0)
            r = run("generate", "--seconds", "30")
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertIn("ルール違反: 0件", r.stdout)
            st = model.load(tmp)
            self.assertNotIn("lastFailure", st)
            # 成立しない変更 + --regen は反映しない
            r = run("edit", '[{"op":"staffing","days":"毎日","band":"夜勤","set":{"min":5,"max":5,"nurseMin":5}}]',
                    "--regen", "--seconds", "20")
            self.assertEqual(r.returncode, 3, r.stdout)
            self.assertIn("変更は反映していません", r.stdout)
            self.assertEqual(model.load(tmp)["staffing"], st["staffing"])


class WeirdImportTest(unittest.TestCase):
    def test_weird_excel_inference(self):
        path = os.path.join(ROOT, "examples", "weird", "weird_prev_2027-01.xlsx")
        st = model.new_state(month="2027-02", shift_system="mixed")
        text = import_previous(st, path, mapping={"希": "off", "当": "other_leave", "日/研": "training",
                                                  "研修(外部)": "training"})
        self.assertIn("小田切 桃: 前月はずっと「産」", text)
        self.assertIn("森本 由香: 1/1〜1/15が空欄", text)
        self.assertIn("坂東 舞子: 1/21以降が空欄", text)
        leave = [r for r in st["requests"] if r["staff"] == "小田切 桃"]
        self.assertEqual(len(leave), 28)
        mori = model.find_staff(st, "森本")
        self.assertIsNone(mori["daysOff"])  # 途中入職の空欄を公休と数えない
        evening = next(r for r in st["staffing"] if r.get("band") == "evening")
        self.assertEqual(evening["leaderMin"], 0)  # 前月は準夜リーダーがいない日があった
        self.assertEqual(exact.solve_strict(st, seconds=60)["status"], "ok")


class EstimateTest(unittest.TestCase):
    """前月から推定しただけ（要確認）の設定は、合わなくても表を作り [要確認] で示す。"""

    def test_estimated_staffing_bends_but_confirmed_rules_hold(self):
        st = sample_state(nurses=14, care=2)
        st["ward"]["unconfirmed"] = ["staffing"]
        res = exact.solve_strict(st, seconds=60)
        self.assertEqual(res["status"], "ok_estimated", res.get("note"))
        issues = res["engine"].issues()
        self.assertEqual([i for i in issues if i["level"] == "hard"], [])
        est = [i for i in issues if i["level"] == "estimate"]
        self.assertTrue(est)
        self.assertTrue(all(i["cat"] == "staffing" for i in est))
        # 夜勤帯の不足は1日に集中させない（0人の夜を作らない）
        self.assertFalse(any("夜勤帯の人数不足 0/" in i["msg"] for i in est), [i["msg"] for i in est])

    def test_confirmed_staffing_still_fails(self):
        st = sample_state(nurses=14, care=2)
        st["ward"]["unconfirmed"] = []
        self.assertEqual(exact.solve_strict(st, seconds=60)["status"], "infeasible")

    def test_bundled_sample_works_as_is(self):
        path = os.path.join(ROOT, "examples", "sample_prev_2026-12.xlsx")
        st = model.new_state(month="2027-01")
        import_previous(st, path)
        res = exact.solve_strict(st, seconds=60)
        self.assertEqual(res["status"], "ok", res.get("note"))


class CapStaffingTest(unittest.TestCase):
    def test_inferred_day_staffing_is_capped_by_next_month(self):
        from kmh import importer

        path = os.path.join(ROOT, "examples", "sample_prev_2026-12.xlsx")
        st = model.new_state(month="2027-01")
        text = import_previous(st, path)
        self.assertIn("作る前にユーザーに確認すること（2点", text)
        self.assertIn("前月の実績は1人あたり", text)
        weekday = next(r for r in st["staffing"] if r.get("band") == "day" and r["days"] == "weekday")
        before = weekday["min"]
        # 公休がもっと多い月なら、配れる人数まで下げる（夜勤は下げない）
        st["ward"]["defaultDaysOff"] = 15
        night_before = next(r for r in st["staffing"] if r.get("band") == "night")["min"]
        capped = importer._cap_staffing(st)
        self.assertIsNotNone(capped)
        self.assertLess(weekday["min"], before)
        self.assertEqual(next(r for r in st["staffing"] if r.get("band") == "night")["min"], night_before)
        cap = engine.Engine(st, load_schedule=False).capacity()
        self.assertLessEqual(cap["demand"], cap["supply"])
        self.assertLessEqual(cap["nurseDemand"], cap["nurseSupply"])


class ViewTest(unittest.TestCase):
    def test_view_and_html_only_guide(self):
        from kmh.render import paths_text, view_text

        st = sample_state()
        st["schedule"], _, _ = engine.solve(st, seconds=2)
        text = view_text(st, ["看護師01"], ["2027-01-15"])
        self.assertIn("看護師01（看護師・日L・夜L） 2027-01", text)
        self.assertIn("回数:", text)
        self.assertIn("1/15(金):", text)
        paths = {"html": "/x/kinmuhyo_2027-01.html", "xlsx": "/x/a.xlsx", "csv": "/x/a.csv", "staff_csv": "/x/b.csv"}
        lines = "\n".join(paths_text(paths, "/x"))
        self.assertIn("kinmuhyo_2027-01.html をダウンロードして、ブラウザで開いて", lines)
        self.assertIn("頼まれたときだけ渡すファイル", lines)
        self.assertIn("ブラウザで勤務表", "\n".join(paths_text(paths, "/x", opened=True)))


if __name__ == "__main__":
    unittest.main()
