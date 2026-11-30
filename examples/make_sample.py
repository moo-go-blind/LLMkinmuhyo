"""同梱サンプル（架空の25人病棟・2026年12月の勤務表）を作る。

    pip install scipy openpyxl
    python3 examples/make_sample.py            → examples/sample_prev_2026-12.xlsx

12月の勤務表そのものを、このスキルの厳密な作成（ルールをすべて守る）で作る。
そのため、この表を「前月」として1月を作ると、推定した設定のまま違反0件で作れる。
"""

from __future__ import annotations

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "kinmuhyo", "scripts"))

from kmh import calendar as cal  # noqa: E402
from kmh import model  # noqa: E402
from kmh.exact import solve_strict  # noqa: E402

NURSES = ["青木 花子", "石川 美咲", "上田 由美", "江口 さくら", "大野 結衣", "加藤 恵", "木村 彩", "工藤 舞",
          "小林 愛", "佐藤 綾", "清水 優子", "鈴木 真央", "高橋 葵", "田中 瞳", "中村 楓", "西田 琴音",
          "野村 光", "橋本 七海", "林 美月", "藤井 遥"]
PART = ["松本 京子", "森 和子"]          # 平日の日勤だけ
CARE = ["山口 健太", "山田 翔", "吉田 誠"]  # 介護福祉士・日勤だけ
NIGHT_LEADERS = NURSES[:6]


def december_state(weekday: int, holiday: int, night: int, days_off: int, leave: int = 3) -> dict:
    st = model.new_state(month="2026-12", ward_name="3階東病棟", shift_system="two_shift")
    st["ward"]["defaultDaysOff"] = days_off
    st["ward"]["maxConsecutiveWorkDays"] = 5
    st["ward"]["unconfirmed"] = []
    st["staffing"] = [
        {"days": "weekday", "band": "day", "min": weekday, "nurseMin": weekday - 1, "careMin": 1, "leaderMin": 0},
        {"days": "holiday", "band": "day", "min": holiday, "nurseMin": holiday - 1, "careMin": 1, "leaderMin": 0},
        {"days": "weekday", "code": "早", "min": 1},
        {"days": "all", "band": "night", "min": night, "max": night, "nurseMin": night, "leaderMin": 1},
    ]
    for c in st["codes"]:
        if c["symbol"] == "早":
            c["enabled"] = True
    for name in NURSES:
        st["staff"].append({"name": name, "nightLeader": name in NIGHT_LEADERS,
                            "canDo": ["日", "早", "夜"], "limits": {"夜": [3, 6]}})
    for name in PART:
        st["staff"].append({"name": name, "employment": "part", "canDo": ["日"], "ngDays": ["sat", "sun", "holiday"]})
    for name in CARE:
        st["staff"].append({"name": name, "job": "care", "canDo": ["日"]})
    # 年末の有休消化（1人 leave 日）と研修。12月も人手がぎりぎりになり、1月の推定人数が現実的になる
    st["requests"] = [{"staff": "高橋 葵", "date": "2026-12-17", "code": "研", "level": "fixed"},
                      {"staff": "西田 琴音", "date": "2026-12-11", "code": "研", "level": "fixed"}]
    everyone = NURSES + PART + CARE
    weekdays = [d for d in cal.date_range("2026-12-01", "2026-12-31") if cal.weekday_index(d) < 5]
    for i, name in enumerate(everyone):
        for k in range(leave):
            day = weekdays[(i * 3 + k * 7) % len(weekdays)]
            if any(r["staff"] == name and r["date"] == day for r in st["requests"]):
                continue
            st["requests"].append({"staff": name, "date": day, "code": "有", "level": "fixed"})
    st["prior"] = {}
    return model.normalize(st)


def write_xlsx(state: dict, schedule: dict, path: str) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment

    days = cal.date_range(state["period"]["start"], state["period"]["end"])
    leaders = set(NIGHT_LEADERS)
    # 夜勤リーダーの印: その夜のリーダー可の人のうち1人に「夜L」
    marked = {n: ["公" if x == "休" else x for x in row] for n, row in schedule.items()}  # この病棟の公休は「公」
    for i in range(len(days)):
        for name in NURSES:
            if name in leaders and schedule[name][i] == "夜":
                marked[name][i] = "夜L"
                break
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet"
    ws.cell(1, 1, "令和8年12月 勤務表（3階東病棟）")
    header = ["No", "氏名", "職種"] + [int(d[8:10]) for d in days]
    for c, v in enumerate(header, 1):
        ws.cell(3, c, v)
    for k, d in enumerate(days):
        ws.cell(4, 4 + k, cal.WEEKDAY_JA[cal.weekday_index(d)])
    r = 5
    order = NURSES + PART + CARE
    for no, name in enumerate(order, 1):
        ws.cell(r, 1, no)
        ws.cell(r, 2, name)
        ws.cell(r, 3, "介護福祉士" if name in CARE else "看護師")
        for k, v in enumerate(marked[name]):
            ws.cell(r, 4 + k, v).alignment = Alignment(horizontal="center")
        r += 1
    ws.cell(r, 2, "日勤数")
    for k in range(len(days)):
        ws.cell(r, 4 + k, sum(1 for n in order if schedule[n][k] in ("日", "早")))
    ws.column_dimensions["B"].width = 12
    wb.save(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--weekday", type=int, default=11)
    ap.add_argument("--holiday", type=int, default=7)
    ap.add_argument("--night", type=int, default=3)
    ap.add_argument("--days-off", type=int, default=9)
    ap.add_argument("--leave", type=int, default=3, help="1人あたりの有休の日数")
    ap.add_argument("--out", default=os.path.join(HERE, "sample_prev_2026-12.xlsx"))
    a = ap.parse_args()
    st = december_state(a.weekday, a.holiday, a.night, a.days_off, a.leave)
    res = solve_strict(st, seconds=120)
    if res["status"] != "ok":
        print(res["status"], res.get("note"))
        for k, v in (res.get("problems") or {}).items():
            print(k, v[:5])
        sys.exit(1)
    write_xlsx(st, res["schedule"], a.out)
    print(a.out)


if __name__ == "__main__":
    main()
