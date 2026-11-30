"""Excel / CSV 出力と、手で直したExcel・CSV・HTMLからの読み戻し。

Excelは人が手で直せることを最優先にした形:
  勤務表 / 職員設定 / 配置人数 / 希望・予定 / 病棟設定 / 勤務記号 （＋隠しシート _system）
各シートは見出し名で列を探して読み戻すので、列の順番を入れ替えても大丈夫。
"""

from __future__ import annotations

import copy
import csv
import io
import json
import os
import re

from . import calendar as cal
from .model import (
    BAND_LABELS,
    DAYTYPE_LABELS,
    EMPLOYMENT_LABELS,
    JOB_LABELS,
    KIND_LABELS,
    LEVEL_LABELS,
    NGDAY_LABELS,
    STAFF_FIELD_LABELS,
    View,
    norm_text,
    normalize,
    normalize_staff,
)
from .xlsx import SpecBuilder, read_any, read_workbook, ref, write_spec

KIND_COLORS = {
    "day": "FFFFFF", "early": "FFF4D6", "late": "FCE4D6", "long_day": "FFE9C7",
    "night": "DCD6F7", "evening": "D6E4F7", "deep_night": "C9D3EE", "post_night": "ECE9F7",
    "off": "E2F0D9", "paid_leave": "C6EFCE", "other_leave": "D9EAD3", "training": "FFF2CC",
    "meeting": "FFF2CC", "business_trip": "FFF2CC", "health_check": "FFF2CC",
    "am_leave": "EAF4E4", "pm_leave": "EAF4E4", "absent": "D9D9D9",
}
YES = "○"
SYSTEM_SHEET = "_system"


def code_color(code: dict) -> str:
    return (code.get("color") or KIND_COLORS.get(code["kind"], "FFFFFF")).lstrip("#").upper()


def limits_text(limits: dict) -> str:
    parts = []
    for key, (lo, hi) in limits.items():
        parts.append(f"{key}:{'' if lo is None else lo}-{'' if hi is None else hi}")
    return ", ".join(parts)


def parse_limits(text) -> dict:
    out = {}
    if text in (None, ""):
        return out
    for part in re.split(r"[,、\n]+", norm_text(text)):
        m = re.fullmatch(r"\s*(.+?)\s*[:：]\s*(\d*)\s*[-〜~]\s*(\d*)\s*", part)
        if m:
            out[m.group(1)] = [int(m.group(2)) if m.group(2) else None, int(m.group(3)) if m.group(3) else None]
        else:
            m = re.fullmatch(r"\s*(.+?)\s*[:：]\s*(\d+)\s*", part)
            if m:
                out[m.group(1)] = [int(m.group(2)), int(m.group(2))]
    return out


def ngdays_text(items: list[str]) -> str:
    return "".join(NGDAY_LABELS[x] if x != "weekday" else "平日" for x in items)


def weekdays_text(items: list[str]) -> str:
    return "".join(cal.WEEKDAY_JA[cal.WEEKDAY_KEYS.index(x)] for x in items)


STAFF_COLUMNS = ["氏名", "職種", "雇用", "新人", "日勤リーダー", "夜勤リーダー", "できる勤務", "勤務不可の曜日",
                 "固定休の曜日", "公休数", "回数の上下限", "最大連勤", "勤務開始日", "勤務終了日", "要確認", "メモ"]
STAFFING_COLUMNS = ["対象日", "時間帯/記号", "最低人数", "上限人数", "看護師の最低", "介護職の最低", "リーダーの最低", "新人の上限"]
REQUEST_COLUMNS = ["氏名", "日付", "記号", "強さ", "メモ"]
CODE_COLUMNS = ["記号", "名称", "種類", "開始", "終了", "人数カウント", "勤務日数", "時間帯", "使用", "自動で続く記号", "色"]


def staff_row(v: View, st: dict) -> list:
    return [
        st["name"],
        JOB_LABELS[st["job"]],
        EMPLOYMENT_LABELS[st["employment"]],
        YES if st["newcomer"] else "",
        YES if st["dayLeader"] else "",
        YES if st["nightLeader"] else "",
        "すべて" if st["canDo"] is None else " ".join(st["canDo"]) or "なし",
        ngdays_text(st["ngDays"]),
        weekdays_text(st["offWeekdays"]),
        st["daysOff"] if st["daysOff"] is not None else "",
        limits_text(st["limits"]),
        st["maxConsecutive"] if st["maxConsecutive"] is not None else "",
        st["start"] or "",
        st["end"] or "",
        "、".join(STAFF_FIELD_LABELS.get(x, x) for x in st["unconfirmed"]),
        st["note"],
    ]


def staffing_row(r: dict) -> list:
    days = r.get("days", "all")
    return [
        DAYTYPE_LABELS.get(days, days),
        BAND_LABELS.get(r.get("band"), "") if r.get("band") else f"記号:{r.get('code')}",
        r.get("min") if r.get("min") is not None else "",
        r.get("max") if r.get("max") is not None else "",
        r.get("nurseMin") if r.get("nurseMin") is not None else "",
        r.get("careMin") if r.get("careMin") is not None else "",
        r.get("leaderMin") if r.get("leaderMin") is not None else "",
        r.get("newcomerMax") if r.get("newcomerMax") is not None else "",
    ]


# ---------------------------------------------------------------------------
# Excel spec
# ---------------------------------------------------------------------------

def build_spec(state: dict, stats: dict | None = None) -> dict:
    v = View(state)
    b = SpecBuilder()
    title = b.style(b=1, sz=14)
    note = b.style(color="595959", sz=9)
    head = b.style(b=1, fill="DDEBF7", h="center", border=1, wrap=1)
    head_sat = b.style(b=1, fill="DDEBF7", color="1F4E9E", h="center", border=1)
    head_sun = b.style(b=1, fill="FCE4E4", color="C00000", h="center", border=1)
    head_prior = b.style(b=1, fill="EDEDED", color="7F7F7F", h="center", border=1)
    name_st = b.style(border=1, b=1)
    plain = b.style(border=1)
    center = b.style(border=1, h="center")
    prior_st = b.style(border=1, h="center", color="7F7F7F", fill="F2F2F2")
    total_st = b.style(border=1, h="center", fill="F7F7F7")
    code_style = {c["symbol"]: b.style(border=1, h="center", fill=code_color(c),
                                       b=1 if c["kind"] in ("night", "evening", "deep_night") else 0)
                  for c in state["codes"]}

    # 勤務表
    sh = b.sheet("勤務表")
    period = f"{state['period']['start']}〜{state['period']['end']}"
    b.put(sh, 1, 1, f"{state['ward']['name']} 勤務表（{period}）", title)
    b.put(sh, 2, 1, "記号を直接書き換えて保存 → チャットにアップロードすると、その変更を反映して再チェックできます。"
                    "灰色の列は前月末（月初の連勤・明けの判定に使用）。", note)
    prior_n = 7
    first_prior_col = 4
    first_col = first_prior_col + prior_n
    last_col = first_col + len(v.days) - 1
    hr = 4
    for col, text in ((1, "氏名"), (2, "職種"), (3, "役割")):
        b.put(sh, hr, col, text, head)
        b.put(sh, hr + 1, col, "", head)
    for k in range(prior_n):
        day = cal.add_days(state["period"]["start"], k - prior_n)
        b.put(sh, hr, first_prior_col + k, cal.label(day, False), head_prior)
        b.put(sh, hr + 1, first_prior_col + k, cal.WEEKDAY_JA[cal.weekday_index(day)], head_prior)
    for i, day in enumerate(v.days):
        wd = cal.weekday_index(day)
        st_ = head_sun if (wd == 6 or day in v.holidays) else head_sat if wd == 5 else head
        b.put(sh, hr, first_col + i, cal.label(day, False), st_)
        b.put(sh, hr + 1, first_col + i, ("祝" if day in v.holidays else cal.WEEKDAY_JA[wd]), st_)
    summary_cols = [("公休", [v.off_symbol]), ("夜勤", [c["symbol"] for c in state["codes"] if c["kind"] in ("night", "evening", "deep_night")]),
                    ("有休", [c["symbol"] for c in state["codes"] if c["kind"] == "paid_leave"])]
    for k, (label, _) in enumerate(summary_cols):
        b.put(sh, hr, last_col + 1 + k, label, head)
        b.put(sh, hr + 1, last_col + 1 + k, "計", head)
    b.put(sh, hr, last_col + 1 + len(summary_cols), "必要公休", head)
    b.put(sh, hr + 1, last_col + 1 + len(summary_cols), "", head)
    sched = state.get("schedule") or {}
    prior = state.get("prior") or {}
    row = hr + 2
    first_staff_row = row
    for st in state["staff"]:
        role = "".join(x for x, f in (("日L", st["dayLeader"]), ("夜L", st["nightLeader"]), ("新", st["newcomer"])) if f)
        b.put(sh, row, 1, st["name"], name_st)
        b.put(sh, row, 2, JOB_LABELS[st["job"]] + ("" if st["employment"] == "full" else "(非)"), center)
        b.put(sh, row, 3, role, center)
        p = (prior.get(st["name"]) or [])[-prior_n:]
        p = [""] * (prior_n - len(p)) + p
        for k, x in enumerate(p):
            b.put(sh, row, first_prior_col + k, x, prior_st)
        cells = sched.get(st["name"]) or [""] * len(v.days)
        for i, x in enumerate(cells):
            b.put(sh, row, first_col + i, x, code_style.get(x, center))
        rng = f"{ref(row, first_col)}:{ref(row, last_col)}"
        for k, (_, syms) in enumerate(summary_cols):
            formula = "+".join(f'COUNTIF({rng},"{s}")' for s in syms) or "0"
            b.put(sh, row, last_col + 1 + k, {"f": formula}, total_st)
        b.put(sh, row, last_col + 1 + len(summary_cols), v.staff_days_off(st), total_st)
        row += 1
    last_staff_row = row - 1
    # 日ごとの集計（数式なので手で直しても自動更新）
    row += 1
    b.put(sh, row, 1, "日ごとの人数（自動計算）", b.style(b=1))
    row += 1
    band_codes = {}
    for c in state["codes"]:
        for band in c["bands"]:
            band_codes.setdefault(band, []).append(c)
    for band in ("day", "evening", "night"):
        codes = band_codes.get(band)
        if not codes:
            continue
        if band == "evening" and not any(r.get("band") == "evening" for r in state["staffing"]):
            continue
        b.put(sh, row, 1, BAND_LABELS[band] + " 人数", name_st)
        b.put(sh, row + 1, 1, BAND_LABELS[band] + " 必要", b.style(border=1, color="7F7F7F"))
        for i, day in enumerate(v.days):
            col = first_col + i
            rng = f"{ref(first_staff_row, col)}:{ref(last_staff_row, col)}" if last_staff_row >= first_staff_row else None
            terms = []
            for c in codes:
                w = c["count"]
                if w and rng:
                    terms.append((f"{w}*" if w != 1 else "") + f'COUNTIF({rng},"{c["symbol"]}")')
            b.put(sh, row, col, {"f": "+".join(terms) or "0"}, total_st)
            need = _need(state, v, day, band)
            b.put(sh, row + 1, col, need if need is not None else "", b.style(border=1, h="center", color="7F7F7F"))
        row += 2
    sh["widths"] = {"1": 14, "2": 8, "3": 7}
    for k in range(prior_n):
        sh["widths"][str(first_prior_col + k)] = 4.2
    for i in range(len(v.days)):
        sh["widths"][str(first_col + i)] = 4.6
    for k in range(len(summary_cols) + 1):
        sh["widths"][str(last_col + 1 + k)] = 6
    sh["freeze"] = [hr + 2, first_col]
    sh["meta"] = {"headerRow": hr, "nameCol": 1, "firstDayCol": first_col, "firstPriorCol": first_prior_col,
                  "priorDays": prior_n, "firstStaffRow": first_staff_row, "codeStyles": code_style,
                  "days": v.days}

    # 職員設定
    sh2 = b.sheet("職員設定")
    b.put(sh2, 1, 1, "職員ごとの設定（書き換えてアップロードすると反映できます。空欄＝病棟の標準）", note)
    b.put(sh2, 2, 1, "できる勤務: 記号をスペース区切り（例: 日 早 夜）/ 曜日: 土日祝・水 など / 回数の上下限: 夜:3-5, 土日祝:-4", note)
    for c, text in enumerate(STAFF_COLUMNS, 1):
        b.put(sh2, 3, c, text, head)
    warn = b.style(border=1, fill="FFF2CC", color="9C5700")
    for r, st in enumerate(state["staff"], 4):
        for c, val in enumerate(staff_row(v, st), 1):
            style = warn if (c == 15 and val) else (center if 2 <= c <= 6 or c in (10, 12) else plain)
            b.put(sh2, r, c, val, style)
    sh2["widths"] = {"1": 14, "2": 8, "3": 7, "4": 5, "5": 7, "6": 7, "7": 14, "8": 10, "9": 9, "10": 7,
                     "11": 16, "12": 7, "13": 11, "14": 11, "15": 24, "16": 24}
    sh2["freeze"] = [4, 2]

    # 配置人数
    sh3 = b.sheet("配置人数")
    b.put(sh3, 1, 1, "対象日: 平日 / 土日祝 / 毎日 / 日付(2027-01-05)。時間帯: 日勤帯・準夜帯・夜勤帯、または「記号:早」", note)
    for c, text in enumerate(STAFFING_COLUMNS, 1):
        b.put(sh3, 2, c, text, head)
    for r, rule in enumerate(state["staffing"], 3):
        for c, val in enumerate(staffing_row(rule), 1):
            b.put(sh3, r, c, val, center if c > 2 else plain)
    sh3["widths"] = {str(i): 12 for i in range(1, 9)}

    # 希望・予定
    sh4 = b.sheet("希望・予定")
    b.put(sh4, 1, 1, "強さ: 確定予定（有休・研修など）/ 絶対 / できれば / 可能なら。記号の前に ! で「その勤務以外」", note)
    for c, text in enumerate(REQUEST_COLUMNS, 1):
        b.put(sh4, 2, c, text, head)
    for r, req in enumerate(sorted(state["requests"], key=lambda x: (x["date"], x["staff"])), 3):
        vals = [req["staff"], req["date"], req["code"], LEVEL_LABELS.get(req.get("level"), req.get("level")), req.get("memo", "")]
        for c, val in enumerate(vals, 1):
            b.put(sh4, r, c, val, plain)
    sh4["widths"] = {"1": 14, "2": 12, "3": 8, "4": 10, "5": 30}

    # 病棟設定
    sh5 = b.sheet("病棟設定")
    ward = state["ward"]
    rows = [
        ("病棟名", ward["name"]),
        ("期間開始", state["period"]["start"]),
        ("期間終了", state["period"]["end"]),
        ("勤務方式", {"two_shift": "2交代", "three_shift": "3交代", "mixed": "2交代・3交代混合"}.get(ward["shiftSystem"], ward["shiftSystem"])),
        ("最大連勤", ward["maxConsecutiveWorkDays"]),
        ("夜勤明けの翌日休み", "あり" if ward["nightAfterRest"] else "なし"),
        ("標準公休数", ward["defaultDaysOff"] if ward.get("defaultDaysOff") is not None else f"自動（土日祝の数={v.default_days_off()}）"),
        ("祝日扱いの日", ", ".join(state["period"]["holidays"])),
        ("禁止の並び", ", ".join(f"{a}→{b_}" for a, b_ in state["forbidden"])),
        ("組み合わせNG", ", ".join(f"{p['staff'][0]}×{p['staff'][1]}({'夜勤' if p.get('scope', 'night') == 'night' else '全勤務'})" for p in state["avoidPairs"])),
    ]
    b.put(sh5, 1, 1, "項目", head)
    b.put(sh5, 1, 2, "値", head)
    for r, (k, val) in enumerate(rows, 2):
        b.put(sh5, r, 1, k, name_st)
        b.put(sh5, r, 2, val, plain)
    sh5["widths"] = {"1": 20, "2": 60}

    # 勤務記号
    sh6 = b.sheet("勤務記号")
    for c, text in enumerate(CODE_COLUMNS, 1):
        b.put(sh6, 1, c, text, head)
    for r, code in enumerate(state["codes"], 2):
        vals = [code["symbol"], code["name"], KIND_LABELS.get(code["kind"], code["kind"]), code["start"] or "",
                code["end"] or "", code["count"], code["work"], "・".join(BAND_LABELS.get(x, x) for x in code["bands"]),
                YES if code["enabled"] else "×", " ".join(code.get("follow") or []), code_color(code)]
        for c, val in enumerate(vals, 1):
            b.put(sh6, r, c, val, code_style.get(code["symbol"]) if c == 1 else plain)
    sh6["widths"] = {"1": 7, "2": 10, "3": 11, "4": 7, "5": 7, "6": 10, "7": 9, "8": 14, "9": 6, "10": 12, "11": 8}

    # 隠しシート（固定セルなど見えない情報）
    sh7 = b.sheet(SYSTEM_SHEET)
    sh7["hidden"] = True
    payload = json.dumps(state, ensure_ascii=False)
    for i in range(0, len(payload), 30000):
        b.put(sh7, i // 30000 + 1, 1, payload[i:i + 30000])
    return b.spec()


def _need(state, v: View, day: str, band: str):
    dtype = v.day_type(day)
    best = None
    for r in state["staffing"]:
        if r.get("band") != band:
            continue
        spec = 3 if r.get("days") == day else 2 if r.get("days") == dtype else 1 if r.get("days") == "all" else 0
        if spec and (best is None or spec > best[0]):
            best = (spec, r.get("min"))
    return best[1] if best else None


def write_xlsx(state: dict, path: str, spec: dict | None = None) -> str:
    spec = spec or build_spec(state)
    with open(path, "wb") as fh:
        fh.write(write_spec(spec))
    return path


def write_csvs(state: dict, out_dir: str, stem: str) -> list[str]:
    v = View(state)
    paths = []
    sched = state.get("schedule") or {}
    path = os.path.join(out_dir, f"{stem}.csv")
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["氏名", "職種"] + [cal.label(d) for d in v.days] + ["公休", "夜勤"])
        for st in state["staff"]:
            row = sched.get(st["name"]) or [""] * len(v.days)
            offs = sum(1 for x in row if v.kind(x) == "off")
            nights = sum(1 for x in row if v.kind(x) in ("night", "evening", "deep_night"))
            w.writerow([st["name"], JOB_LABELS[st["job"]]] + row + [offs, nights])
    paths.append(path)
    path2 = os.path.join(out_dir, f"{stem}_staff.csv")
    with open(path2, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(STAFF_COLUMNS)
        for st in state["staff"]:
            w.writerow(staff_row(v, st))
    paths.append(path2)
    return paths


# ---------------------------------------------------------------------------
# 読み戻し
# ---------------------------------------------------------------------------

def _header_map(row: list) -> dict[str, int]:
    return {norm_text(x): i for i, x in enumerate(row) if x not in (None, "")}


def _find_header_row(grid: list[list], must: str) -> int | None:
    for i, row in enumerate(grid[:10]):
        if any(norm_text(x) == must for x in row if x is not None):
            return i
    return None


def _cell(row, i):
    return row[i] if i is not None and i < len(row) else None


def _yes(x) -> bool:
    return norm_text(x) in ("○", "◯", "〇", "o", "O", "1", "TRUE", "True", "true", "はい", "可", "✓", "レ")


def state_from_html(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.search(r'<script id="kinmuhyo-data" type="application/json">(.*?)</script>', text, re.S)
    if not m:
        raise ValueError("このHTMLには勤務表データが入っていません。")
    data = json.loads(m.group(1).replace("<\\/", "</"))
    return normalize(data["state"])


def read_back(path: str, current: dict | None) -> tuple[dict, list[str]]:
    """手で直したファイルを読み、(新しい状態, 変更点の説明) を返す。"""
    lower = path.lower()
    if lower.endswith((".html", ".htm")):
        new = state_from_html(path)
        return new, ["HTMLに埋め込まれた勤務表・設定を復元しました。"]
    if lower.endswith(".json"):
        with open(path, encoding="utf-8") as fh:
            new = normalize(json.load(fh))
        return new, ["状態ファイルを復元しました。"]
    sheets = read_any(path)
    names = {n: g for n, g in sheets}
    base = None
    if SYSTEM_SHEET in names:
        payload = "".join(str(r[0]) for r in names[SYSTEM_SHEET] if r and r[0] is not None)
        try:
            base = normalize(json.loads(payload))
        except (ValueError, json.JSONDecodeError):
            base = None
    if base is None:
        if current is None:
            raise ValueError("このファイルだけでは設定を復元できません（kinmuhyo が出力したExcelをアップロードしてください）。")
        base = copy.deepcopy(current)
    new = copy.deepcopy(base)
    notes: list[str] = []
    for name, grid in sheets:
        key = norm_text(name)
        if key == "職員設定" or (_find_header_row(grid, "できる勤務") is not None and key != "勤務表"):
            _read_staff_sheet(new, grid, notes)
    for name, grid in sheets:
        key = norm_text(name)
        if key == "配置人数":
            _read_staffing_sheet(new, grid, notes)
        elif key == "希望・予定":
            _read_request_sheet(new, grid, notes)
        elif key == "病棟設定":
            _read_ward_sheet(new, grid, notes)
    for name, grid in sheets:
        if norm_text(name) == "勤務表" or (len(sheets) == 1 and _find_header_row(grid, "氏名") is not None
                                          and _find_header_row(grid, "できる勤務") is None):
            _read_schedule_sheet(new, grid, notes)
    normalize(new)
    if current is None:
        notes.insert(0, "Excelから設定・勤務表を復元しました。")
    elif not notes:
        notes.append("変更はありませんでした。")
    return new, notes


def _read_schedule_sheet(state: dict, grid: list[list], notes: list[str]):
    v = View(state)
    hdr = _find_header_row(grid, "氏名")
    if hdr is None:
        notes.append("勤務表シートの見出し（氏名）が読めなかったため、勤務表は変更していません。")
        return

    def norm_label(x):
        if isinstance(x, (int, float)) and 36000 < x < 60000:
            d = _date_cell(x)
            return f"{int(d[5:7])}/{int(d[8:10])}"
        return re.sub(r"\s*[(（].*$", "", norm_text(x))

    labels = [norm_label(x) if x is not None else "" for x in grid[hdr]]
    col_of = {}
    for c, lab in enumerate(labels):
        if lab and lab not in col_of:
            col_of[lab] = c
    day_cols = {}
    for i, day in enumerate(v.days):
        lab = cal.label(day, False)
        if lab in col_of:
            day_cols[i] = col_of[lab]
    if not day_cols:  # 「1,2,3…」だけの見出し
        nums = {int(day[8:10]): i for i, day in enumerate(v.days)}
        if len(nums) == len(v.days):
            for c, lab in enumerate(labels):
                if re.fullmatch(r"\d{1,2}", lab) and int(lab) in nums and nums[int(lab)] not in day_cols:
                    day_cols[nums[int(lab)]] = c
    if not day_cols:
        notes.append("勤務表シートの日付列が読めなかったため、勤務表は変更していません。")
        return
    prior_cols = {}
    first_day_col = min(day_cols.values())
    for k in range(1, 8):
        lab = cal.label(cal.add_days(v.days[0], -k), False)
        if lab in col_of and col_of[lab] < first_day_col:
            prior_cols[k] = col_of[lab]
    hr = hdr
    name_col = _header_map(grid[hdr]).get("氏名", 0)
    sched = state.get("schedule") or {}
    locks = state.setdefault("locks", {})
    changed = 0
    unknown = set()
    names_seen = []
    for r in range(hr + 1, len(grid)):
        row = grid[r]
        name = norm_text(_cell(row, name_col))
        if not name:
            continue
        try:
            from .model import find_staff

            st = find_staff(state, name)
        except ValueError:
            continue
        names_seen.append(st["name"])
        cur = sched.setdefault(st["name"], [v.off_symbol] * len(v.days))
        lk = set(locks.get(st["name"], []))
        for i, c in day_cols.items():
            val = norm_text(_cell(row, c)).replace(" ", "")
            if not val:
                val = v.off_symbol
            if val not in v.codes:
                unknown.add(val)
                continue
            if cur[i] != val:
                cur[i] = val
                lk.add(i)
                changed += 1
        locks[st["name"]] = sorted(lk)
        if prior_cols:
            p = list((state.get("prior") or {}).get(st["name"]) or [])
            p = [""] * (7 - len(p)) + p[-7:]
            for k, c in prior_cols.items():
                val = norm_text(_cell(row, c)).replace(" ", "")
                if val in v.codes or val == "":
                    p[7 - k] = val
            state.setdefault("prior", {})[st["name"]] = p
    state["schedule"] = sched
    if changed:
        notes.append(f"勤務表: {changed}セルの手修正を反映し、固定しました。")
    if unknown:
        notes.append("⚠ 勤務記号として登録されていない文字は無視しました: " + "、".join(sorted(unknown)))


def _read_staff_sheet(state: dict, grid: list[list], notes: list[str]):
    hdr = _find_header_row(grid, "氏名")
    if hdr is None:
        return
    hm = _header_map(grid[hdr])
    old = {s["name"]: s for s in state["staff"]}
    v = View(state)
    out = []
    changes = []
    for r in range(hdr + 1, len(grid)):
        row = grid[r]
        name = norm_text(_cell(row, hm.get("氏名")))
        if not name:
            continue
        prev = old.get(name)
        st = copy.deepcopy(prev) if prev else {"name": name}

        def get(col):
            return _cell(row, hm.get(col))

        if "職種" in hm:
            st["job"] = "care" if "介護" in norm_text(get("職種")) else "nurse"
        if "雇用" in hm:
            st["employment"] = "part" if norm_text(get("雇用")) in ("非常勤", "パート", "part", "短時間") else "full"
        for col, key in (("新人", "newcomer"), ("日勤リーダー", "dayLeader"), ("夜勤リーダー", "nightLeader")):
            if col in hm:
                st[key] = _yes(get(col))
        if "できる勤務" in hm:
            text = norm_text(get("できる勤務"))
            st["canDo"] = None if text in ("", "すべて", "全部", "全て") else ([] if text == "なし" else
                                                                       [x for x in re.split(r"[\s,、]+", text) if x])
        if "勤務不可の曜日" in hm:
            from .ops import _parse_ngdays

            st["ngDays"] = _parse_ngdays(get("勤務不可の曜日"))
        if "固定休の曜日" in hm:
            from .ops import _parse_weekdays

            st["offWeekdays"] = _parse_weekdays(get("固定休の曜日"))
        if "公休数" in hm:
            val = get("公休数")
            st["daysOff"] = int(val) if isinstance(val, (int, float)) else None
        if "回数の上下限" in hm:
            st["limits"] = parse_limits(get("回数の上下限"))
        if "最大連勤" in hm:
            val = get("最大連勤")
            st["maxConsecutive"] = int(val) if isinstance(val, (int, float)) else None
        for col, key in (("勤務開始日", "start"), ("勤務終了日", "end")):
            if col in hm:
                st[key] = _date_cell(get(col))
        if "メモ" in hm:
            st["note"] = str(get("メモ") or "")
        if "要確認" in hm:
            text = norm_text(get("要確認"))
            inv = {label: key for key, label in STAFF_FIELD_LABELS.items()}
            st["unconfirmed"] = [inv[x] for x in re.split(r"[、,\s]+", text) if x in inv]
        new = normalize_staff(st)
        if prev is None:
            changes.append(f"追加 {name}")
        else:
            diffs = [STAFF_FIELD_LABELS.get(k, k) for k in STAFF_FIELD_LABELS if k != "unconfirmed" and prev.get(k) != new.get(k)]
            if diffs:
                changes.append(f"{name}（{'・'.join(diffs)}）")
        out.append(new)
    removed = [n for n in old if n not in {s["name"] for s in out}]
    if out:
        state["staff"] = out
        for n in removed:
            for key in ("schedule", "locks", "forced", "prior"):
                if isinstance(state.get(key), dict):
                    state[key].pop(n, None)
        if changes or removed:
            notes.append("職員設定: " + "、".join(changes[:20]) + (f"、削除 {'・'.join(removed)}" if removed else ""))
            state["stale"] = bool(state.get("schedule"))
    _ = v


def _date_cell(val):
    import datetime as _dt

    if val in (None, ""):
        return None
    if isinstance(val, (int, float)) and 36000 < val < 60000:
        return (_dt.date(1899, 12, 30) + _dt.timedelta(days=int(val))).isoformat()
    from .ops import resolve_dates_loose

    return resolve_dates_loose(val)


def _read_staffing_sheet(state, grid, notes):
    hdr = _find_header_row(grid, "対象日")
    if hdr is None:
        return
    hm = _header_map(grid[hdr])
    inv_days = {v_: k for k, v_ in DAYTYPE_LABELS.items()}
    inv_band = {v_: k for k, v_ in BAND_LABELS.items()}
    rules = []
    for row in grid[hdr + 1:]:
        days = norm_text(_cell(row, hm.get("対象日")))
        target = norm_text(_cell(row, hm.get("時間帯/記号")))
        if not days or not target:
            continue
        rule = {"days": inv_days.get(days, _date_cell(days) if re.match(r"\d", days) else days)}
        if target.startswith("記号"):
            rule["code"] = target.split(":", 1)[-1].strip()
        else:
            rule["band"] = inv_band.get(target, {"日勤": "day", "準夜": "evening", "夜勤": "night", "深夜": "night"}.get(target, "day"))
        for col, key in (("最低人数", "min"), ("上限人数", "max"), ("看護師の最低", "nurseMin"), ("介護職の最低", "careMin"),
                         ("リーダーの最低", "leaderMin"), ("新人の上限", "newcomerMax")):
            val = _cell(row, hm.get(col))
            rule[key] = val if isinstance(val, (int, float)) else None
        if rule.get("min") is None:
            rule["min"] = 0
        rules.append(rule)
    if _norm_rules(rules) != _norm_rules(state["staffing"]):
        state["staffing"] = rules
        notes.append("配置人数の表を反映しました。")
        state["stale"] = bool(state.get("schedule"))


def _norm_rules(rules):
    keys = ("days", "band", "code", "min", "max", "nurseMin", "careMin", "leaderMin", "newcomerMax")
    return sorted(json.dumps({k: r.get(k) for k in keys}, sort_keys=True, ensure_ascii=False) for r in rules)


def _read_request_sheet(state, grid, notes):
    hdr = _find_header_row(grid, "氏名")
    if hdr is None:
        return
    hm = _header_map(grid[hdr])
    inv = {v_: k for k, v_ in LEVEL_LABELS.items()}
    reqs = []
    for row in grid[hdr + 1:]:
        name = norm_text(_cell(row, hm.get("氏名")))
        if not name:
            continue
        reqs.append({"staff": name, "date": _date_cell(_cell(row, hm.get("日付"))),
                     "code": norm_text(_cell(row, hm.get("記号"))),
                     "level": inv.get(norm_text(_cell(row, hm.get("強さ"))), "prefer"),
                     "memo": str(_cell(row, hm.get("メモ")) or "")})
    key = lambda r: (r["staff"], r["date"], r["code"], r["level"])  # noqa: E731
    if sorted(map(key, reqs)) != sorted(map(key, state["requests"])):
        state["requests"] = reqs
        notes.append(f"希望・予定の表を反映しました（{len(reqs)}件）。")
        state["stale"] = bool(state.get("schedule"))


def _read_ward_sheet(state, grid, notes):
    vals = {norm_text(r[0]): (r[1] if len(r) > 1 else None) for r in grid if r and r[0]}
    ward = state["ward"]
    before = json.dumps([ward, state["period"]["holidays"], state["forbidden"], state["avoidPairs"]], ensure_ascii=False, sort_keys=True)
    if "病棟名" in vals and vals["病棟名"]:
        ward["name"] = norm_text(vals["病棟名"])
    if isinstance(vals.get("最大連勤"), (int, float)):
        ward["maxConsecutiveWorkDays"] = int(vals["最大連勤"])
    if "夜勤明けの翌日休み" in vals:
        ward["nightAfterRest"] = norm_text(vals["夜勤明けの翌日休み"]) in ("あり", "○", "はい", "true")
    if "標準公休数" in vals:
        val = vals["標準公休数"]
        ward["defaultDaysOff"] = int(val) if isinstance(val, (int, float)) else None
    if "祝日扱いの日" in vals:
        text = norm_text(vals["祝日扱いの日"])
        state["period"]["holidays"] = sorted(x for x in re.findall(r"\d{4}-\d{2}-\d{2}", text))
    if "禁止の並び" in vals:
        text = norm_text(vals["禁止の並び"])
        state["forbidden"] = [[a.strip(), b.strip()] for a, b in re.findall(r"([^,、→\s]+)\s*→\s*([^,、→\s]+)", text)]
    if "組み合わせNG" in vals:
        text = norm_text(vals["組み合わせNG"])
        pairs = []
        for a, b, scope in re.findall(r"([^,、×]+?)\s*×\s*([^,、(（]+)\s*[(（]?(夜勤|全勤務)?[)）]?", text):
            pairs.append({"staff": [a.strip(), b.strip()], "scope": "all" if scope == "全勤務" else "night"})
        state["avoidPairs"] = pairs
    after = json.dumps([ward, state["period"]["holidays"], state["forbidden"], state["avoidPairs"]], ensure_ascii=False, sort_keys=True)
    if before != after:
        notes.append("病棟設定の表を反映しました。")
        state["stale"] = bool(state.get("schedule"))


def output_stem(state: dict) -> str:
    start = state["period"]["start"]
    end = state["period"]["end"]
    if start[8:] == "01" and cal.month_bounds(start[:7])[1] == end:
        return f"kinmuhyo_{start[:7]}"
    return f"kinmuhyo_{start}_{end}"


def bytes_of_spec(spec: dict) -> bytes:
    return write_spec(spec)


_ = (io, read_workbook)
