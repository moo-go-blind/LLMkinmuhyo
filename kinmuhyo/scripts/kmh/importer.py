"""前月の勤務表（Excel/CSV）を読み取り、職員と勤務パターンを推定して設定に取り込む。

病院ごとに表の形はバラバラなので、
1. 日付が横に並ぶ行（1,2,3… や日付セル）を探して見出し行とする
2. その左側で名前が最も多く並ぶ列を氏名列とする
3. 記号を既知の辞書で勤務種類に対応づける（不明な記号は報告して --map で指定してもらう）
という順に自動判定し、判定結果は必ず人が確認できるよう要約を返す。
"""

from __future__ import annotations

import datetime as _dt
import math
import re
from collections import Counter

from . import calendar as cal
from .model import (
    NIGHT_KINDS,
    REST_KINDS,
    SOLVER_KINDS,
    View,
    norm_text,
    normalize,
    normalize_staff,
    preset_codes,
)
from .sources import read_source

SYMBOL_KINDS = {
    "day": ["日", "日勤", "D", "○", "〇", "◯", "日L", "日リ"],
    "early": ["早", "早出", "早番"],
    "late": ["遅", "遅出", "遅番"],
    "long_day": ["長", "長日", "長日勤", "ロ"],
    "night": ["夜", "夜勤", "N", "入", "夜入", "☆", "夜L", "夜リ"],
    "post_night": ["明", "明け", "明ケ", "ア", "★", "明休"],
    "evening": ["準", "準夜", "E", "準L"],
    "deep_night": ["深", "深夜", "深L"],
    "off": ["休", "公", "公休", "/", "／", "×", "-", "ー", "週休", "休日", "所休", "指休", "指"],
    "paid_leave": ["有", "有休", "年", "年休", "有給", "年有"],
    "other_leave": ["夏", "夏休", "特", "特休", "代", "代休", "振", "振休", "産", "育", "病", "欠", "慶", "忌", "介休", "リ休"],
    "training": ["研", "研修"],
    "meeting": ["会", "会議"],
    "business_trip": ["出", "出張"],
    "health_check": ["健", "健診"],
    "am_leave": ["前休", "AM休", "午前休", "AM"],
    "pm_leave": ["後休", "PM休", "午後休", "PM"],
}
_LOOKUP = {norm_text(s): k for k, values in SYMBOL_KINDS.items() for s in values}
LEADER_MARKS = ("L", "リ", "ﾘ", "◎", "R")
SUMMARY_WORDS = ("計", "合計", "人数", "日勤数", "夜勤数", "準夜数", "深夜数", "備考", "勤務者", "集計", "総数",
                 "日付", "曜日", "勤務表", "リーダー数", "Total", "氏名", "名前", "職員名", "スタッフ名")
JOB_WORDS = {"care": ("介護", "助手", "CW", "ケア", "補助"), "nurse": ("看護", "Ns", "NS", "准看", "保健師", "助産")}
WEEKDAY_CHARS = set("月火水木金土日")


def classify_symbol(raw: str) -> tuple[str | None, bool]:
    """記号 → (種類, リーダー印付きか)"""
    text = norm_text(raw).replace(" ", "")
    if not text:
        return None, False
    if text in _LOOKUP:
        return _LOOKUP[text], text.endswith(LEADER_MARKS) and len(text) > 1
    for mark in LEADER_MARKS:
        if text.endswith(mark) and len(text) > 1 and text[: -len(mark)] in _LOOKUP:
            return _LOOKUP[text[: -len(mark)]], True
        if text.startswith(mark) and len(text) > 1 and text[len(mark):] in _LOOKUP:
            return _LOOKUP[text[len(mark):]], True
    return None, False


# ---------------------------------------------------------------------------
# レイアウト判定
# ---------------------------------------------------------------------------

def _as_day(value):
    """セル値 → ('date', date) / ('num', 日) / None"""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if 1 <= value <= 31 and float(value).is_integer():
            return ("num", int(value))
        if 36000 <= value <= 60000:
            return ("date", _dt.date(1899, 12, 30) + _dt.timedelta(days=int(value)))
        return None
    text = norm_text(value)
    m = re.fullmatch(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?(?:\s.*)?", text)
    if m:
        try:
            return ("date", _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            return None
    m = re.fullmatch(r"(\d{1,2})[/月](\d{1,2})日?(?:\s*[(（].*)?", text)
    if m:
        return ("md", (int(m.group(1)), int(m.group(2))))
    m = re.fullmatch(r"(\d{1,2})日?(?:\s*[(（]?[月火水木金土日][)）]?)?", text)
    if m and 1 <= int(m.group(1)) <= 31:
        return ("num", int(m.group(1)))
    return None


def _day_number(parsed) -> int:
    kind, val = parsed
    if kind == "date":
        return val.day
    if kind == "md":
        return val[1]
    return val


def find_header(grid: list[list]) -> tuple[int, int, int] | None:
    """(行, 開始列, 終了列) 0始まり。日付が連続して並ぶ最長の区間。"""
    best = None
    for r, row in enumerate(grid[:40]):
        c = 0
        while c < len(row):
            p = _as_day(row[c])
            if not p:
                c += 1
                continue
            start = c
            prev = _day_number(p)
            c += 1
            while c < len(row):
                q = _as_day(row[c])
                if not q:
                    break
                n = _day_number(q)
                if not (n == prev + 1 or (n == 1 and prev >= 28)):
                    break
                prev = n
                c += 1
            length = c - start
            if length >= 7 and (best is None or length > best[2] - best[1] + 1):
                best = (r, start, c - 1)
    return best


def _year_month_hint(grid: list[list]) -> tuple[int, int] | None:
    for row in grid[:12]:
        for cell in row:
            if not isinstance(cell, str):
                continue
            text = norm_text(cell)
            m = re.search(r"(20\d{2})\s*年\s*(\d{1,2})\s*月", text)
            if m:
                return int(m.group(1)), int(m.group(2))
            m = re.search(r"令和\s*(\d{1,2}|元)\s*年\s*(\d{1,2})\s*月", text)
            if m:
                y = 1 if m.group(1) == "元" else int(m.group(1))
                return 2018 + y, int(m.group(2))
            m = re.search(r"(20\d{2})[/-](\d{1,2})(?![/-]\d)", text)
            if m:
                return int(m.group(1)), int(m.group(2))
    return None


def detect(grid: list[list], header_row=None, name_col=None, month: str | None = None,
           fallback_month: str | None = None) -> dict:
    h = find_header(grid)
    if header_row is not None:
        row = grid[header_row - 1]
        cols = [i for i, v in enumerate(row) if _as_day(v)]
        if not cols:
            raise ValueError(f"{header_row}行目に日付が見つかりません。")
        h = (header_row - 1, cols[0], cols[-1])
    if not h:
        raise ValueError("日付が横に並んだ見出し行が見つかりません。--header-row で行番号を指定してください。")
    hr, c0, c1 = h
    parsed = [_as_day(grid[hr][c]) for c in range(c0, c1 + 1)]
    # 日付を決める
    dates: list[str] = []
    if parsed[0][0] == "date":
        first = parsed[0][1]
        dates = [(first + _dt.timedelta(days=i)).isoformat() for i in range(len(parsed))]
    else:
        if parsed[0][0] == "md":
            ym = None
            mo, dd = parsed[0][1]
        else:
            mo, dd = None, parsed[0][1]
        ym = None
        if month:
            y, m_ = (int(x) for x in month.split("-"))
            ym = (y, m_)
        else:
            ym = _year_month_hint(grid)
        if ym is None and fallback_month:
            y, m_ = (int(x) for x in fallback_month.split("-"))
            ym = (y, m_)
        if ym is None:
            raise ValueError("表の年月が分かりません。--prev-month YYYY-MM で前月の年月を指定してください。")
        y, m_ = ym
        if mo is not None:
            m_ = mo
        first = _dt.date(y, m_, dd)
        dates = [(first + _dt.timedelta(days=i)).isoformat() for i in range(len(parsed))]
    # 氏名列
    data_rows = list(range(hr + 1, min(len(grid), hr + 120)))
    if name_col is not None:
        nc = name_col - 1
    else:
        best_nc, best_score = None, 0
        for c in range(0, c0):
            score = 0
            for r in data_rows:
                v = grid[r][c] if c < len(grid[r]) else None
                if isinstance(v, str) and len(norm_text(v)) >= 2 and classify_symbol(v)[0] is None \
                        and not any(w in v for w in SUMMARY_WORDS):
                    score += 1
            label = norm_text(grid[hr][c]) if c < len(grid[hr]) and grid[hr][c] else ""
            if any(w in label for w in ("氏名", "名前", "職員", "スタッフ")):
                score += 5
            if score > best_score:
                best_nc, best_score = c, score
        if best_nc is None:
            raise ValueError("氏名の列が見つかりません。--name-col で列番号(A=1)を指定してください。")
        nc = best_nc
    # 職種列
    job_col = None
    for c in range(0, c0):
        if c == nc:
            continue
        hits = 0
        for r in data_rows:
            v = grid[r][c] if c < len(grid[r]) else None
            if isinstance(v, str) and any(w in v for ws in JOB_WORDS.values() for w in ws):
                hits += 1
        if hits >= 3:
            job_col = c
            break
    # 職員行
    staff_rows, skipped, summary_rows = [], [], []
    width = c1 - c0 + 1
    for r in data_rows:
        row = grid[r]
        name = row[nc] if nc < len(row) else None
        if name is None:
            # 氏名列が空でも、その左右に集計名がある行（「日勤数」など）は検算に使う
            label = next((norm_text(row[c]) for c in range(0, c0) if c < len(row) and isinstance(row[c], str)
                          and any(w in row[c] for w in SUMMARY_WORDS)), None)
            if label:
                summary_rows.append((r, label))
            continue
        n = norm_text(name)
        if not n or n.isdigit():
            continue
        if any(w in n for w in SUMMARY_WORDS):
            summary_rows.append((r, n))
            continue
        if all(ch in WEEKDAY_CHARS for ch in n.replace(" ", "")):
            continue
        filled = sum(1 for c in range(c0, c1 + 1) if c < len(row) and row[c] not in (None, ""))
        if filled < width * 0.3:
            if filled:
                skipped.append(n)
            continue
        staff_rows.append(r)
    return {"headerRow": hr, "firstCol": c0, "lastCol": c1, "nameCol": nc, "jobCol": job_col,
            "dates": dates, "staffRows": staff_rows, "skipped": skipped, "summaryRows": summary_rows}


def inspect(path: str, max_rows: int = 14, max_cols: int = 14) -> str:
    """表の先頭をコンパクトに表示し、自動判定の結果を添える（LLMがレイアウトを確認する用）。"""
    lines = []
    for name, grid in read_source(path):
        lines.append(f"## シート「{name}」 {len(grid)}行 × {max((len(r) for r in grid), default=0)}列")
        for r, row in enumerate(grid[:max_rows]):
            cells = ["" if v is None else str(v)[:6] for v in row[:max_cols]]
            if any(cells):
                lines.append(f"{r + 1:>3}| " + " | ".join(cells))
        try:
            lay = detect(grid, fallback_month="2000-01")
            lines.append(
                f"→ 自動判定: 見出し{lay['headerRow'] + 1}行目 / 日付列 {_col(lay['firstCol'])}〜{_col(lay['lastCol'])}"
                f" / 氏名列 {_col(lay['nameCol'])} / 職員 {len(lay['staffRows'])}人"
                + (f" / 職種列 {_col(lay['jobCol'])}" if lay["jobCol"] is not None else "")
            )
        except ValueError as exc:
            lines.append(f"→ 自動判定できず: {exc}")
    return "\n".join(lines)


def _col(c: int) -> str:
    from .xlsx import col_letter

    return col_letter(c + 1)


# ---------------------------------------------------------------------------
# 取り込み
# ---------------------------------------------------------------------------

def _pick_sheet(sheets, sheet):
    if sheet is None:
        scored = []
        for name, grid in sheets:
            h = find_header(grid)
            scored.append(((h[2] - h[1]) if h else -1, name, grid))
        scored.sort(key=lambda x: -x[0])
        if not scored or scored[0][0] < 0:
            raise ValueError("勤務表らしいシートが見つかりません。--sheet でシート名を指定してください。")
        return scored[0][1], scored[0][2]
    for name, grid in sheets:
        if name == sheet:
            return name, grid
    if str(sheet).isdigit() and 1 <= int(sheet) <= len(sheets):
        return sheets[int(sheet) - 1]
    raise ValueError(f"シート「{sheet}」がありません: {', '.join(n for n, _ in sheets)}")


def rename_symbol(state: dict, old: str, new: str) -> None:
    if old == new:
        return
    if any(c["symbol"] == new for c in state["codes"]):
        return
    for c in state["codes"]:
        if c["symbol"] == old:
            c["symbol"] = new
        c["follow"] = [new if x == old else x for x in c.get("follow", [])]
    state["forbidden"] = [[new if x == old else x for x in p] for p in state.get("forbidden", [])]
    for r in state.get("staffing", []):
        if r.get("code") == old:
            r["code"] = new


def import_previous(state: dict, path: str, sheet=None, header_row=None, name_col=None,
                    prev_month: str | None = None, mapping: dict | None = None,
                    blank_as_off: bool = True, replace_staff: bool = True, transcribed: bool = False) -> str:
    sheets = read_source(path)
    sheet_name, grid = _pick_sheet(sheets, sheet)
    start = state["period"]["start"]
    fallback = cal.add_days(start, -1)[:7]
    lay = detect(grid, header_row, name_col, prev_month, fallback)
    mapping = {norm_text(k): v for k, v in (mapping or {}).items()}

    # 夜勤方式に応じて勤務記号を補う
    raw_rows = []
    kinds_seen: Counter = Counter()
    raw_by_kind: dict[str, Counter] = {}
    unknown: Counter = Counter()
    blanks = 0
    unreadable: list[str] = []
    overflow_fixed: list[str] = []
    blank_cells: list[str] = []
    for r in lay["staffRows"]:
        row = grid[r]
        name = norm_text(row[lay["nameCol"]])
        job_raw = norm_text(row[lay["jobCol"]]) if lay["jobCol"] is not None and lay["jobCol"] < len(row) else ""
        cells = []
        for c in range(lay["firstCol"], lay["lastCol"] + 1):
            raw = row[c] if c < len(row) else None
            text = norm_text(raw).replace(" ", "") if raw is not None else ""
            day_label = cal.label(lay["dates"][c - lay["firstCol"]], False)
            if not text and transcribed:
                # 書き起こし漏れ（元の表の空欄は「空」と書く約束）
                blank_cells.append(f"{name} {day_label}")
                cells.append((None, False, ""))
                continue
            if not text or text == "空":
                blanks += 1
                cells.append(("off" if blank_as_off else None, False, ""))
                continue
            if text in ("?", "？", "??"):
                unreadable.append(f"{name} {day_label}")
                cells.append((None, False, ""))
                continue
            if text in mapping:
                target = mapping[text]
                kind = target if target in _ALL_KINDS else None
                if kind is None:
                    k2, _ = classify_symbol(target)
                    kind = k2 or next((c2["kind"] for c2 in state["codes"] if c2["symbol"] == target), None)
                leader = False
            else:
                kind, leader = classify_symbol(text)
            if kind is None and c == lay["firstCol"] and len(text) > 1:
                # 左の列（職種・氏名）の文字がはみ出して先頭の日に混ざった場合（PDFに多い）
                for cut in range(1, min(4, len(text))):
                    k2, l2 = classify_symbol(text[cut:])
                    if k2:
                        overflow_fixed.append(f"{name}「{text}」→「{text[cut:]}」")
                        text, kind, leader = text[cut:], k2, l2
                        break
            if kind is None:
                unknown[text] += 1
                cells.append((None, False, text))
                continue
            kinds_seen[kind] += 1
            base = text
            if leader:
                for mark in LEADER_MARKS:
                    if base.endswith(mark):
                        base = base[: -len(mark)]
                        break
                    if base.startswith(mark):
                        base = base[len(mark):]
                        break
            raw_by_kind.setdefault(kind, Counter())[base] += 1
            cells.append((kind, leader, text))
        raw_rows.append((name, job_raw, cells))

    _ensure_codes(state, kinds_seen)
    # 記号を前月の表に合わせる（例: 公休が「公」なら「公」を使う）
    for kind, counter in raw_by_kind.items():
        top, _ = counter.most_common(1)[0]
        if len(top) <= 3:
            code = next((c for c in state["codes"] if c["kind"] == kind), None)
            if code and (classify_symbol(top)[0] == kind or top in mapping):
                rename_symbol(state, code["symbol"], top)
    sym_of = {}
    for c in state["codes"]:
        sym_of.setdefault(c["kind"], c["symbol"])
    for kind in kinds_seen:
        code = next((c for c in state["codes"] if c["kind"] == kind), None)
        if code and kind in SOLVER_KINDS:
            code["enabled"] = True

    v = View(state)
    dates = lay["dates"]
    holiday_type = [cal.weekday_index(d) >= 5 or cal.is_public_holiday(d) for d in dates]
    prev_default_off = sum(holiday_type)
    next_default_off = v.default_days_off()

    staff_list = []
    prior = {}
    max_runs = []
    after_post_rest = [0, 0]
    staff_notes: list[str] = []
    leave_requests: list[dict] = []
    prev_offs: list[int] = []
    for name, job_raw, cells in raw_rows:
        kinds = [k for k, _, _ in cells]
        syms = [sym_of.get(k, "") if k else "" for k in kinds]
        # 月の途中から・途中までしか記号がない人（途中入職・退職・異動）は、その範囲だけで推定する
        lead = next((i for i, (_, _, t) in enumerate(cells) if t), len(cells))
        trail = next((i for i, (_, _, t) in enumerate(reversed(cells)) if t), len(cells))
        a0 = lead if lead >= 5 else 0
        a1 = len(cells) - (trail if trail >= 5 else 0)
        if a1 <= a0:
            a0, a1 = 0, len(cells)
        if a0:
            staff_notes.append(f"{name}: {cal.label(dates[0], False)}〜{cal.label(dates[a0 - 1], False)}が空欄 → 途中から勤務した人として推定"
                               "（今月は全日勤務する前提。違えば start で入職日を指定）")
        if a1 < len(cells):
            staff_notes.append(f"{name}: {cal.label(dates[a1], False)}以降が空欄 → 退職・異動かもしれません"
                               "（今月も勤務する前提にしています。違えば end か staff_remove）")
        act = list(range(a0, a1))
        act_ratio = len(act) / max(1, len(dates))
        # 1か月ずっと休暇（産休・育休・病休など）の人は、今月も同じ休暇が続くと仮定する
        leave_kinds = {k for k in kinds if k}
        if leave_kinds and leave_kinds <= {"other_leave", "paid_leave"} and sum(1 for k in kinds if k) >= 0.8 * len(kinds):
            top = Counter(t for _, _, t in cells if t).most_common(1)[0][0]
            sym = top if top in v.codes else sym_of.get(kinds[0], top)
            for day in v.days:
                leave_requests.append({"staff": name, "date": day, "code": sym, "level": "fixed"})
            staff_notes.append(f"{name}: 前月はずっと「{top}」→ 今月も全日「{sym}」（確定予定）にしました。復帰する場合は request の remove で消してください")
            staff_list.append(normalize_staff({
                "name": name, "job": "nurse" if not any(w in job_raw for w in JOB_WORDS["care"]) else "care",
                "employment": "part", "canDo": [], "daysOff": 0, "limits": {},
                "unconfirmed": ["canDo", "daysOff", "employment"], "note": f"前月はずっと「{top}」",
            }))
            continue
        job = "nurse"
        if any(w in job_raw for w in JOB_WORDS["care"]) or any(w in name for w in ("(介)", "（介）")):
            job = "care"
        unconfirmed = ["canDo", "dayLeader", "nightLeader", "newcomer"]
        if not job_raw:
            unconfirmed.append("job")
        work_kinds = {k for k in kinds if k in SOLVER_KINDS and k != "off"}
        can_do = sorted({sym_of[k] for k in work_kinds if k in sym_of}) or None
        day_leader = any(l and k in ("day", "early", "late", "long_day") for k, l, _ in cells)
        night_leader = any(l and k in NIGHT_KINDS for k, l, _ in cells)
        if day_leader:
            unconfirmed.remove("dayLeader")
        if night_leader:
            unconfirmed.remove("nightLeader")
        worked = [i for i, k in enumerate(kinds) if k and v.is_work(sym_of.get(k, ""))]
        weekend_work = sum(1 for i in worked if holiday_type[i])
        weekday_work = len(worked) - weekend_work
        ng_days, off_weekdays = [], []
        if weekend_work == 0 and weekday_work >= 5 and sum(holiday_type) >= 6:
            ng_days = ["sat", "sun", "holiday"]
            unconfirmed.append("ngDays")
        for wd in range(5):
            idx = [i for i, d in enumerate(dates) if cal.weekday_index(d) == wd and not holiday_type[i]]
            if len(idx) >= 4 and len(worked) >= 8 and all(kinds[i] in ("off",) for i in idx):
                off_weekdays.append(cal.WEEKDAY_KEYS[wd])
        if off_weekdays:
            unconfirmed.append("offWeekdays")
        offs = sum(1 for i in act if kinds[i] == "off")
        expected_off = round(sum(1 for i in act if holiday_type[i]))
        if len(act) == len(cells):
            prev_offs.append(offs)
        days_off = None
        if abs(offs - expected_off) >= 2 and len(dates) >= 28 and act_ratio >= 0.8:
            days_off = max(0, next_default_off + offs - expected_off)
            unconfirmed.append("daysOff")
        limits = {}
        scale = len(v.days) / max(1, len(act))  # 前月と今月の日数の違い（途中入職なら勤務した期間）で回数を換算
        for k in NIGHT_KINDS:
            n = sum(1 for i in act if kinds[i] == k)
            if n and k in sym_of:
                m = n * scale
                limits[sym_of[k]] = [max(0, math.floor(m) - 1), math.ceil(m) + 1]
        if limits:
            unconfirmed.append("limits")
        worked_act = [i for i in worked if a0 <= i < a1]
        employment = "part" if ng_days or (len(worked_act) < 0.6 * max(1, len(act) - expected_off)) else "full"
        if employment == "part":
            unconfirmed.append("employment")
        run = best = 0
        for k in kinds:
            if k and v.is_work(sym_of.get(k, "")):
                run += 1
                best = max(best, run)
            else:
                run = 0
        max_runs.append(best)
        for i, k in enumerate(kinds[:-1]):
            if k == "post_night":
                after_post_rest[1] += 1
                if kinds[i + 1] in REST_KINDS:
                    after_post_rest[0] += 1
        staff_list.append(normalize_staff({
            "name": name, "job": job, "employment": employment,
            "dayLeader": day_leader, "nightLeader": night_leader,
            "canDo": can_do, "ngDays": ng_days, "offWeekdays": off_weekdays,
            "daysOff": days_off, "limits": limits, "unconfirmed": unconfirmed,
            "note": "前月の表（画像/PDFから書き起こし）から推定" if transcribed else "前月実績から推定",
        }))
        before = [i for i, d in enumerate(dates) if d < start]
        tail = before[-7:]
        if tail and dates[tail[-1]] == cal.add_days(start, -1):
            prior[name] = [syms[i] for i in tail]

    if leave_requests:
        names_leave = {r["staff"] for r in leave_requests}
        state["requests"] = [r for r in state.get("requests", []) if r["staff"] not in names_leave] + leave_requests
    if replace_staff:
        state["staff"] = staff_list
    else:
        names = {s["name"] for s in state["staff"]}
        state["staff"] += [s for s in staff_list if s["name"] not in names]
    state["prior"] = prior
    ward = state["ward"]
    if max_runs:
        runs = sorted(max_runs)
        ward["maxConsecutiveWorkDays"] = max(4, min(7, runs[-2] if len(runs) > 1 else runs[-1]))
    if after_post_rest[1]:
        ward["nightAfterRest"] = after_post_rest[0] / after_post_rest[1] >= 0.85
    _infer_staffing(state, raw_rows, dates, holiday_type, sym_of)
    est = {"staffing", "maxConsecutiveWorkDays", "nightAfterRest"}
    if ward.get("defaultDaysOff") is None:
        est.add("defaultDaysOff")  # 「土日祝の数」は仮の値
    ward["unconfirmed"] = sorted(set(ward.get("unconfirmed", [])) | est)
    state["schedule"] = None
    state["locks"] = {}
    state["forced"] = {}
    normalize(state)
    capped = _cap_staffing(state)

    # 要約
    lines = [
        f"読み込み: {path}（シート「{sheet_name}」、見出し{lay['headerRow'] + 1}行目、氏名列{_col(lay['nameCol'])}、"
        f"{cal.label(dates[0], False)}〜{cal.label(dates[-1], False)}）",
        f"職員 {len(staff_list)}人: " + "、".join(s["name"] for s in staff_list[:60]),
        "記号の対応: " + "、".join(
            f"{'/'.join(sorted(raw_by_kind[k]))}→{sym_of.get(k, '?')}({_KIND_JA.get(k, k)})" for k in raw_by_kind),
    ]
    if blanks:
        lines.append(f"元の表の空欄 {blanks}セルは{'公休' if blank_as_off else '不明'}として読みました。")
    if blank_cells:
        lines.append(f"⚠ 書き起こしが空のセル {len(blank_cells)}個（不明扱い）: " + "、".join(blank_cells[:12]) + ("…" if len(blank_cells) > 12 else ""))
    if unreadable:
        lines.append(f"⚠ 読めなかったセル(?) {len(unreadable)}個: " + "、".join(unreadable[:12]) + ("…" if len(unreadable) > 12 else "")
                     + " → 元の表で確認してもらってください（推定には使っていません）")
    if overflow_fixed:
        lines.append("隣の列からのはみ出しを補正: " + "、".join(overflow_fixed[:6]) + ("…" if len(overflow_fixed) > 6 else ""))
    if lay.get("skipped"):
        lines.append("⚠ 記号が少ないため読み飛ばした行: " + "、".join(lay["skipped"][:10]) + "（職員なら列のずれを確認）")
    for note in staff_notes:
        lines.append("⚠ " + note)
    lines += _cross_check(grid, lay, raw_rows)
    lines += _sequence_check(raw_rows, lay["dates"])
    if transcribed:
        lines.append("書き起こしの確認用（人数を元の表と見比べてもらう）:")
        for name, _, cells in raw_rows:
            cnt = Counter(_KIND_JA.get(k, k) for k, _, _ in cells if k)
            lines.append(f"  {name}: " + " ".join(f"{k}{n}" for k, n in cnt.most_common()))
    if unknown:
        lines.append("⚠ 不明な記号: " + "、".join(f"「{k}」{n}回" for k, n in unknown.most_common()) +
                     " → `--map 記号=種類`（種類: " + ", ".join(_ALL_KINDS) + "）で指定して再実行してください。")
    if prior:
        lines.append(f"前月末7日分を {len(prior)}人分 引き継ぎ（月初の明け・連勤に反映）")
    else:
        lines.append(f"※ 表の最終日が {cal.add_days(start, -1)} ではないため、前月末の引き継ぎはしていません。")
    lines.append(
        f"推定: 最大連勤 {ward['maxConsecutiveWorkDays']}日 / 夜勤明けの翌日休み {'あり' if ward['nightAfterRest'] else 'なし'}"
        f" / 標準公休 {next_default_off}日（土日祝の数）"
    )
    lines.append("推定した配置人数: " + "; ".join(_rule_text(r) for r in state["staffing"]))
    month = int(start[5:7])
    if capped:
        before, after, cap = capped
        lines.append(
            f"⚠ 前月どおりの人数（{_day_text(before)}）だと、{month}月は働ける人数が足りません"
            f"（必要 延べ{cap['demand']}人日 / 公休を除いて働ける 延べ{cap['supply']}人日）。"
            f"{month}月に配れる人数に合わせて {_day_text(after)} と推定しました（要確認）。")
    lines.append("⚠ リーダー可・新人・職種は記号から分からないことが多いので、必ず確認してください（show で要確認一覧）。")
    prev_median = sorted(prev_offs)[len(prev_offs) // 2] if prev_offs else None
    lines.append(f"作る前にユーザーに確認すること（2点。答えをもらってから generate。「そのままでいい」なら推定のまま generate）:")
    lines.append(f"  1. 必要人数: " + "、".join(_rule_text(r) for r in state["staffing"])
                 + (f"（前月どおりだと {_day_text(capped[0])} ですが、{month}月は足りないため減らしています）" if capped else ""))
    lines.append(f"  2. 公休: {month}月は{next_default_off}日（土日祝の数で仮置き）"
                 + (f"。前月の実績は1人あたり{prev_median}日" if prev_median is not None else ""))
    return "\n".join(lines)


def _day_text(mins: dict) -> str:
    label = {"weekday": "平日日勤", "holiday": "土日祝日勤"}
    out = []
    for k, v in mins.items():
        total, nurse = v
        out.append(f"{label[k]}{total}人" + (f"（看護師{nurse}人）" if nurse is not None else ""))
    return "・".join(out)


def _cap_staffing(state: dict, margin: float = 0.0):
    """前月の少ない日から推定した日勤の人数が、来月に働ける人数を超えるなら、配れる人数まで下げる。

    前月に人手の余裕があると、どの日も最低人数より多く配置されているため、推定が高く出る
    （例: 12月は公休9日・1月は12日）。全体の人数と看護師の人数の両方を見る。
    夜勤の人数は下げない（安全のため。足りなければ作成時に要確認で出る）。
    """
    from .engine import Engine

    rules = {r["days"]: r for r in state["staffing"]
             if r.get("band") == "day" and r.get("days") in ("weekday", "holiday") and r.get("min")}
    if not rules or not state["staff"]:
        return None
    eng = Engine(state, load_schedule=False)
    cap = eng.capacity()
    limit = cap["supply"] - math.ceil(cap["supply"] * margin)
    nlimit = cap["nurseSupply"] - math.ceil(cap["nurseSupply"] * margin)
    demand, ndemand = cap["demand"], cap["nurseDemand"]
    if demand <= limit and ndemand <= nlimit:
        return None
    n_days = {"weekday": sum(1 for h in eng.holiday_type if not h), "holiday": sum(1 for h in eng.holiday_type if h)}

    def snap():
        return {k: (int(r["min"]), int(r["nurseMin"]) if r.get("nurseMin") else None)
                for k, r in sorted(rules.items(), reverse=True)}

    before = snap()
    for _ in range(200):
        if demand <= limit and ndemand <= nlimit:
            break
        field = "min" if demand > limit else "nurseMin"
        cands = [k for k, r in rules.items() if (r.get(field) or 0) > 1]
        if not cands:
            break
        idx = 0 if field == "min" else 1
        # 平日・土日祝を同じ割合で減らす（同じなら平日から）
        k = max(cands, key=lambda k: (rules[k][field] / (before[k][idx] or 1), k == "weekday"))
        r = rules[k]
        old_n = int(r.get("nurseMin") or 0)
        if field == "min":
            r["min"] = int(r["min"]) - 1
            demand -= n_days[k]
            care = int(r.get("careMin") or 0)
            if r.get("nurseMin"):
                r["nurseMin"] = max(0, min(old_n, r["min"] - care))
        else:
            r["nurseMin"] = old_n - 1
        ndemand -= (old_n - int(r.get("nurseMin") or 0)) * n_days[k]
    return before, snap(), cap


_LABEL_KINDS = [
    ("準夜", [{"evening"}]), ("深夜", [{"deep_night"}]), ("夜勤", [{"night"}, {"night", "evening", "deep_night"}]),
    ("日勤", [{"day"}, {"day", "early", "late", "long_day"}]), ("早", [{"early"}]), ("遅", [{"late"}]),
    ("明", [{"post_night"}]), ("公休", [{"off"}]), ("休", [{"off"}, {"off", "paid_leave", "other_leave"}]),
    ("有", [{"paid_leave"}]),
]


def _cross_check(grid, lay, raw_rows) -> list[str]:
    """元の表にある集計行（日勤数・夜勤数など）と、読み取った記号の数を日ごとに突き合わせる。"""
    lines = []
    for r, label in lay.get("summaryRows", []):
        options = next((opts for word, opts in _LABEL_KINDS if word in label), None)
        if not options:
            continue
        row = grid[r]
        best = None
        for kinds in options:
            mism, compared = [], 0
            for i, c in enumerate(range(lay["firstCol"], lay["lastCol"] + 1)):
                val = row[c] if c < len(row) else None
                if not isinstance(val, (int, float)) or isinstance(val, bool):
                    continue
                compared += 1
                got = sum(1 for _, _, cells in raw_rows if cells[i][0] in kinds)
                if got != val:
                    mism.append(f"{cal.label(lay['dates'][i], False)}（表{val:g}/読取{got}）")
            if compared and (best is None or len(mism) < len(best[0])):
                best = (mism, compared)
        if not best:
            continue
        mism, compared = best
        if not mism:
            lines.append(f"✓ 集計行「{label}」と読み取り結果が{compared}日分すべて一致")
        elif len(mism) > compared * 0.6:
            lines.append(f"※ 集計行「{label}」は数え方が違うようなので検算に使えませんでした")
        else:
            lines.append(f"⚠ 集計行「{label}」と合わない日: " + "、".join(mism[:10])
                         + " → その日の記号の読み間違い・行ずれの可能性")
    return lines


def _sequence_check(raw_rows, dates) -> list[str]:
    """夜勤→明けの並びが崩れている所（読み間違い・行ずれの手がかり）。"""
    odd = []
    for name, _, cells in raw_rows:
        kinds = [k for k, _, _ in cells]
        for i, k in enumerate(kinds):
            if k == "post_night" and i > 0 and kinds[i - 1] not in ("night", None):
                odd.append(f"{name} {cal.label(dates[i], False)}（前日が「{_KIND_JA.get(kinds[i - 1], '?')}」）")
            if k == "night" and i + 1 < len(kinds) and kinds[i + 1] not in ("post_night", None):
                odd.append(f"{name} {cal.label(dates[i], False)}（翌日が明けでない）")
    if not odd:
        return []
    return ["⚠ 夜勤→明けの並びが崩れている所: " + "、".join(odd[:8]) + ("…" if len(odd) > 8 else "")
            + " → 読み間違いか、この病棟の運用か確認"]


_ALL_KINDS = list(SYMBOL_KINDS.keys())
_KIND_JA = {
    "day": "日勤", "early": "早出", "late": "遅出", "long_day": "長日勤", "night": "夜勤", "post_night": "明け",
    "evening": "準夜", "deep_night": "深夜", "off": "公休", "paid_leave": "有休", "other_leave": "その他休暇",
    "training": "研修", "meeting": "会議", "business_trip": "出張", "health_check": "健診",
    "am_leave": "午前休", "pm_leave": "午後休",
}


def _ensure_codes(state: dict, kinds_seen: Counter) -> None:
    have = {c["kind"] for c in state["codes"]}
    library = {c["kind"]: c for c in preset_codes("mixed")}
    added_night = False
    for kind in kinds_seen:
        if kind in have:
            continue
        if kind in library:
            code = dict(library[kind])
        else:
            code = {"symbol": _KIND_JA.get(kind, kind)[:2], "name": _KIND_JA.get(kind, kind), "kind": kind,
                    "start": None, "end": None, "bands": [], "count": 0, "work": 0, "enabled": True, "cost": 0,
                    "follow": [], "color": None}
        if any(c["symbol"] == code["symbol"] for c in state["codes"]):
            code["symbol"] = code["symbol"] + "2"
        state["codes"].append(code)
        if kind in ("evening", "deep_night", "night"):
            added_night = True
    if added_night:
        kinds = {c["kind"] for c in state["codes"]}
        two = "night" in kinds
        three = "evening" in kinds or "deep_night" in kinds
        state["ward"]["shiftSystem"] = "mixed" if two and three else ("three_shift" if three else "two_shift")
        if three and not state.get("forbidden"):
            from .model import preset_forbidden

            state["forbidden"] = preset_forbidden("three_shift")


def _infer_staffing(state, raw_rows, dates, holiday_type, sym_of):
    v = View(state)
    bands = {"day": [], "evening": [], "night": []}
    code_counts: dict[str, list] = {}
    care_day = []
    for i, _ in enumerate(dates):
        tot = {"day": 0.0, "evening": 0.0, "night": 0.0}
        care = 0.0
        per_code: Counter = Counter()
        for name, job_raw, cells in raw_rows:
            kind = cells[i][0]
            if not kind:
                continue
            sym = sym_of.get(kind)
            code = v.codes.get(sym)
            if not code:
                continue
            per_code[sym] += 1
            for b in code["bands"]:
                tot[b] += code["count"]
            if "day" in code["bands"] and any(w in job_raw for w in JOB_WORDS["care"]):
                care += code["count"]
        for b in bands:
            bands[b].append(tot[b])
        care_day.append(care)
        for sym in per_code:
            code_counts.setdefault(sym, [0] * len(dates))
        for sym, lst in code_counts.items():
            lst[i] = per_code.get(sym, 0)

    # リーダー印のある勤務が帯ごとに毎日あったか（印がまったくなければ「不明」→ 条件は残し、リーダー設定後に効く）
    lead_days = {"day": 0, "evening": 0, "night": 0}
    lead_any = {"day": False, "evening": False, "night": False}
    for i, _ in enumerate(dates):
        have = set()
        for name, job_raw, cells in raw_rows:
            kind, leader, _t = cells[i]
            if not kind or not leader:
                continue
            code = v.codes.get(sym_of.get(kind))
            for b in (code or {}).get("bands", []):
                have.add(b)
                lead_any[b] = True
        for b in have:
            lead_days[b] += 1

    def leader_min(band):
        if not lead_any[band]:
            return 1
        return 1 if lead_days[band] >= len(dates) else 0

    def stat(values, mode=False):
        if not values:
            return 0
        if mode:
            return Counter(round(x) for x in values).most_common(1)[0][0]
        vals = sorted(values)
        return int(vals[1] if len(vals) > 2 else vals[0])

    rules = []
    for dtype, flag in (("weekday", False), ("holiday", True)):
        idx = [i for i in range(len(dates)) if holiday_type[i] == flag]
        if not idx:
            continue
        dmin = stat([bands["day"][i] for i in idx])
        cmin = stat([care_day[i] for i in idx])
        if dmin:
            rules.append({"days": dtype, "band": "day", "min": dmin, "max": None, "nurseMin": max(0, dmin - cmin),
                          "careMin": cmin, "leaderMin": leader_min("day"), "newcomerMax": None})
        for sym, lst in code_counts.items():
            code = v.codes.get(sym)
            if code and code["kind"] in ("early", "late", "long_day"):
                m = stat([lst[i] for i in idx], mode=True)
                if m:
                    rules.append({"days": dtype, "code": sym, "min": m, "max": None})
    for band in ("evening", "night"):
        vals = bands[band]
        if not any(vals):
            continue
        m = stat(vals, mode=True)
        if band == "evening" and "evening" not in sym_of and "night" in sym_of:
            continue  # 2交代のみなら夜勤帯の条件だけで足りる
        lm = leader_min(band)
        if band == "evening" and lead_any["night"] and not lead_any["evening"]:
            lm = leader_min("night")  # 2交代の夜勤（準夜帯・夜勤帯の両方）
        rules.append({"days": "all", "band": band, "min": m, "max": m, "nurseMin": m, "careMin": 0,
                      "leaderMin": lm, "newcomerMax": None})
    if rules:
        state["staffing"] = rules


def _rule_text(r: dict) -> str:
    from .model import BAND_LABELS, DAYTYPE_LABELS

    days = DAYTYPE_LABELS.get(r.get("days"), r.get("days"))
    target = BAND_LABELS.get(r.get("band"), "") if r.get("band") else f"「{r.get('code')}」"
    text = f"{days}{target} {r.get('min') or 0}人"
    if r.get("max") not in (None, "") and r.get("max") != r.get("min"):
        text += f"〜{r['max']}人"
    return text
