"""勤務表の状態（設定＋勤務表）を表すJSONの読み書き・正規化・検証。

状態ファイル kinmuhyo_state.json が唯一の正本。LLMはこのファイルを直接書かず、
CLIの edit コマンド（操作JSON）経由で変更する。
"""

from __future__ import annotations

import copy
import json
import os
import re
import unicodedata
from typing import Any

from . import calendar as cal

FORMAT = "kinmuhyo-skill"
VERSION = 1

# ---------------------------------------------------------------------------
# 勤務記号の種類
# ---------------------------------------------------------------------------

KIND_LABELS = {
    "day": "日勤",
    "early": "早出",
    "late": "遅出",
    "long_day": "長日勤",
    "night": "夜勤(2交代)",
    "evening": "準夜",
    "deep_night": "深夜",
    "post_night": "明け",
    "off": "公休",
    "paid_leave": "有休",
    "other_leave": "その他休暇",
    "training": "研修",
    "meeting": "会議",
    "business_trip": "出張",
    "health_check": "健診",
    "am_leave": "午前休",
    "pm_leave": "午後休",
    "absent": "在籍外",
}

#: ソルバーが自由に割り当てる種類（それ以外は希望/手動/派生でのみ入る）
SOLVER_KINDS = {"day", "early", "late", "long_day", "night", "evening", "deep_night", "off"}
NIGHT_KINDS = {"night", "evening", "deep_night"}
REST_KINDS = {"off", "paid_leave", "other_leave", "absent"}

BAND_LABELS = {"day": "日勤帯", "evening": "準夜帯", "night": "夜勤帯"}
DAYTYPE_LABELS = {"weekday": "平日", "holiday": "土日祝", "all": "毎日"}
JOB_LABELS = {"nurse": "看護師", "care": "介護職"}
EMPLOYMENT_LABELS = {"full": "常勤", "part": "非常勤"}
LEVEL_LABELS = {
    "fixed": "確定予定",
    "absolute": "絶対",
    "prefer": "できれば",
    "possible": "可能なら",
}
NGDAY_LABELS = {"weekday": "平日", "sat": "土", "sun": "日", "holiday": "祝"}

STAFF_FIELD_LABELS = {
    "job": "職種",
    "employment": "雇用",
    "newcomer": "新人",
    "dayLeader": "日勤リーダー",
    "nightLeader": "夜勤リーダー",
    "canDo": "できる勤務",
    "ngDays": "勤務不可の曜日",
    "offWeekdays": "固定休の曜日",
    "daysOff": "公休数",
    "limits": "回数の上下限",
    "maxConsecutive": "最大連勤",
    "start": "勤務開始日",
    "end": "勤務終了日",
    "note": "メモ",
}


def _code(symbol, name, kind, start=None, end=None, bands=None, count=0.0, work=0.0,
          enabled=True, cost=0, follow=None, color=None):
    return {
        "symbol": symbol,
        "name": name,
        "kind": kind,
        "start": start,
        "end": end,
        "bands": bands or [],
        "count": count,
        "work": work,
        "enabled": enabled,
        "cost": cost,
        "follow": follow or [],
        "color": color,
    }


def _common_tail_codes() -> list[dict]:
    return [
        _code("休", "公休", "off"),
        _code("有", "有休", "paid_leave"),
        _code("研", "研修", "training", "08:30", "17:00", work=1),
        _code("会", "会議", "meeting", "08:30", "17:00", ["day"], 1, 1),
        _code("出", "出張", "business_trip", "08:30", "17:00", work=1),
        _code("健", "健診", "health_check", "08:30", "17:00", ["day"], 1, 1),
        _code("前休", "午前休", "am_leave", "13:00", "17:00", ["day"], 0.5, 0.5),
        _code("後休", "午後休", "pm_leave", "08:30", "12:30", ["day"], 0.5, 0.5),
        _code("－", "在籍外", "absent"),
    ]


def preset_codes(shift_system: str) -> list[dict]:
    day_codes = [
        _code("日", "日勤", "day", "08:30", "17:00", ["day"], 1, 1),
        _code("早", "早出", "early", "07:00", "15:30", ["day"], 1, 1, enabled=False, cost=8),
        _code("遅", "遅出", "late", "10:30", "19:00", ["day"], 1, 1, enabled=False, cost=8),
        _code("長", "長日勤", "long_day", "08:30", "20:30", ["day"], 1, 1, enabled=False, cost=8),
    ]
    two = [
        _code("夜", "夜勤", "night", "16:30", "09:00", ["evening", "night"], 1, 1, follow=["明"]),
        _code("明", "明け", "post_night", None, "09:00", [], 0, 1),
    ]
    three = [
        _code("準", "準夜", "evening", "16:30", "01:00", ["evening"], 1, 1),
        _code("深", "深夜", "deep_night", "00:30", "09:00", ["night"], 1, 1),
    ]
    if shift_system == "three_shift":
        night = three
    elif shift_system == "mixed":
        night = two + three
    else:
        night = two
    return day_codes + night + _common_tail_codes()


def preset_staffing(shift_system: str) -> list[dict]:
    rules = [
        {"days": "weekday", "band": "day", "min": 8, "max": None, "nurseMin": 7,
         "careMin": 0, "leaderMin": 1, "newcomerMax": 2},
        {"days": "holiday", "band": "day", "min": 6, "max": None, "nurseMin": 5,
         "careMin": 0, "leaderMin": 1, "newcomerMax": 2},
    ]
    if shift_system == "three_shift":
        rules += [
            {"days": "all", "band": "evening", "min": 3, "max": 3, "nurseMin": 3,
             "careMin": 0, "leaderMin": 1, "newcomerMax": 1},
            {"days": "all", "band": "night", "min": 3, "max": 3, "nurseMin": 3,
             "careMin": 0, "leaderMin": 1, "newcomerMax": 1},
        ]
    else:
        rules += [
            {"days": "all", "band": "night", "min": 3, "max": 3, "nurseMin": 3,
             "careMin": 0, "leaderMin": 1, "newcomerMax": 1},
        ]
    return rules


def preset_forbidden(shift_system: str) -> list[list[str]]:
    if shift_system in ("three_shift", "mixed"):
        return [["準", "日"], ["準", "深"], ["準", "早"], ["準", "長"], ["深", "準"]]
    return []


def new_state(month: str | None = None, start: str | None = None, end: str | None = None,
              shift_system: str = "two_shift", ward_name: str = "病棟") -> dict:
    if month:
        start, end = cal.month_bounds(month)
    if not start or not end:
        raise ValueError("--month か --start/--end を指定してください。")
    state = {
        "format": FORMAT,
        "version": VERSION,
        "ward": {
            "name": ward_name,
            "shiftSystem": shift_system,
            "maxConsecutiveWorkDays": 5,
            "nightAfterRest": shift_system != "three_shift",
            "defaultDaysOff": None,
            "unconfirmed": [],
        },
        "period": {"start": start, "end": end, "holidays": cal.public_holidays_between(start, end)},
        "codes": preset_codes(shift_system),
        "staffing": preset_staffing(shift_system),
        "forbidden": preset_forbidden(shift_system),
        "avoidPairs": [],
        "staff": [],
        "requests": [],
        "prior": {},
        "schedule": None,
        "locks": {},
        "forced": {},
        "log": [],
    }
    return normalize(state)


# ---------------------------------------------------------------------------
# 正規化
# ---------------------------------------------------------------------------

def norm_text(value: Any) -> str:
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).strip()
    return re.sub(r"\s+", " ", text)


def name_key(value: str) -> str:
    return re.sub(r"[\s・･.。]", "", norm_text(value)).lower()


DEFAULT_STAFF = {
    "name": "",
    "job": "nurse",
    "employment": "full",
    "newcomer": False,
    "dayLeader": False,
    "nightLeader": False,
    "canDo": None,  # None = 有効な全勤務
    "ngDays": [],
    "offWeekdays": [],
    "daysOff": None,  # None = 病棟の標準公休数
    "limits": {},  # {"夜": [min, max], "土日祝": [min, max]}
    "maxConsecutive": None,
    "start": None,
    "end": None,
    "note": "",
    "unconfirmed": [],
}


def normalize_staff(raw: dict) -> dict:
    staff = copy.deepcopy(DEFAULT_STAFF)
    for key, value in raw.items():
        if key in staff:
            staff[key] = value
    staff["name"] = norm_text(staff["name"])
    if not staff["name"]:
        raise ValueError("職員名が空です。")
    if staff["job"] not in JOB_LABELS:
        staff["job"] = "care" if "介護" in str(staff["job"]) else "nurse"
    if staff["employment"] not in EMPLOYMENT_LABELS:
        staff["employment"] = "part" if str(staff["employment"]) in ("part", "非常勤", "パート") else "full"
    for key in ("newcomer", "dayLeader", "nightLeader"):
        staff[key] = bool(staff[key])
    if staff["canDo"] is not None:
        staff["canDo"] = sorted({norm_text(x) for x in staff["canDo"] if norm_text(x)})
    staff["ngDays"] = [x for x in dict.fromkeys(staff["ngDays"] or []) if x in NGDAY_LABELS]
    staff["offWeekdays"] = [x for x in dict.fromkeys(staff["offWeekdays"] or []) if x in cal.WEEKDAY_KEYS]
    limits = {}
    for key, pair in (staff["limits"] or {}).items():
        if pair is None:
            continue
        lo, hi = (list(pair) + [None, None])[:2]
        lo = None if lo in ("", None) else int(lo)
        hi = None if hi in ("", None) else int(hi)
        if lo is None and hi is None:
            continue
        if lo is not None and hi is not None and lo > hi:
            raise ValueError(f"{staff['name']} の {key} 回数: 下限 {lo} が上限 {hi} を超えています。")
        limits[norm_text(key)] = [lo, hi]
    staff["limits"] = limits
    for key in ("daysOff", "maxConsecutive"):
        if staff[key] in ("", None):
            staff[key] = None
        else:
            staff[key] = int(staff[key])
    staff["unconfirmed"] = [x for x in dict.fromkeys(staff["unconfirmed"] or []) if x in STAFF_FIELD_LABELS]
    staff["note"] = str(staff["note"] or "")
    return staff


def normalize(state: dict) -> dict:
    if state.get("format") != FORMAT:
        raise ValueError("kinmuhyo の状態ファイルではありません。")
    state.setdefault("avoidPairs", [])
    state.setdefault("requests", [])
    state.setdefault("prior", {})
    state.setdefault("schedule", None)
    state.setdefault("locks", {})
    state.setdefault("forced", {})
    state.setdefault("log", [])
    state.setdefault("forbidden", [])
    ward = state["ward"]
    ward.setdefault("unconfirmed", [])
    ward.setdefault("defaultDaysOff", None)
    period = state["period"]
    if period["start"] > period["end"]:
        raise ValueError("期間の終了日が開始日より前です。")
    for code in state["codes"]:
        code["symbol"] = norm_text(code["symbol"])
        for key, value in _code("x", "x", "off").items():
            code.setdefault(key, value)
    symbols = [c["symbol"] for c in state["codes"]]
    dup = {s for s in symbols if symbols.count(s) > 1}
    if dup:
        raise ValueError(f"勤務記号が重複しています: {', '.join(sorted(dup))}")
    if not any(c["kind"] == "off" for c in state["codes"]):
        raise ValueError("公休（kind=off）の勤務記号が必要です。")
    state["staff"] = [normalize_staff(s) for s in state["staff"]]
    names = [name_key(s["name"]) for s in state["staff"]]
    dup = {s["name"] for s in state["staff"] if names.count(name_key(s["name"])) > 1}
    if dup:
        raise ValueError(f"職員名が重複しています: {', '.join(sorted(dup))}")
    return state


# ---------------------------------------------------------------------------
# 参照ヘルパー
# ---------------------------------------------------------------------------

class View:
    """状態を読みやすく引くためのヘルパー。"""

    def __init__(self, state: dict):
        self.state = state
        self.days = cal.date_range(state["period"]["start"], state["period"]["end"])
        self.holidays = set(state["period"].get("holidays") or [])
        self.codes = {c["symbol"]: c for c in state["codes"]}
        self.off_symbol = next(c["symbol"] for c in state["codes"] if c["kind"] == "off")
        absent = [c["symbol"] for c in state["codes"] if c["kind"] == "absent"]
        self.absent_symbol = absent[0] if absent else self.off_symbol

    # 日付
    def is_holiday_type(self, day: str) -> bool:
        return cal.weekday_index(day) >= 5 or day in self.holidays

    def day_type(self, day: str) -> str:
        return "holiday" if self.is_holiday_type(day) else "weekday"

    def default_days_off(self) -> int:
        configured = self.state["ward"].get("defaultDaysOff")
        if configured is not None:
            return int(configured)
        return sum(1 for d in self.days if self.is_holiday_type(d))

    def staff_days_off(self, staff: dict) -> int:
        if staff.get("daysOff") is not None:
            return int(staff["daysOff"])
        base = self.default_days_off()
        # 在籍期間外の日は公休数から按分して減らす
        active = sum(1 for d in self.days if self.is_active(staff, d))
        if active < len(self.days):
            return round(base * active / len(self.days))
        return base

    def is_active(self, staff: dict, day: str) -> bool:
        if staff.get("start") and day < staff["start"]:
            return False
        if staff.get("end") and day > staff["end"]:
            return False
        return True

    def is_work(self, symbol: str) -> bool:
        code = self.codes.get(symbol)
        return bool(code and code["work"] > 0)

    def kind(self, symbol: str) -> str | None:
        code = self.codes.get(symbol)
        return code["kind"] if code else None

    def staff_by_name(self, name: str) -> dict:
        return find_staff(self.state, name)

    def can_do_symbols(self, staff: dict) -> list[str]:
        enabled = [c["symbol"] for c in self.state["codes"]
                   if c["enabled"] and c["kind"] in SOLVER_KINDS and c["kind"] != "off"]
        if staff.get("canDo") is None:
            return enabled
        return [s for s in enabled if s in staff["canDo"]]

    def follow_chain(self, symbol: str) -> list[str]:
        code = self.codes.get(symbol)
        if not code or not code.get("follow"):
            return []
        chain = list(code["follow"])
        if code["kind"] == "night" and self.state["ward"].get("nightAfterRest"):
            chain.append(self.off_symbol)
        return chain


def find_staff(state: dict, name: str) -> dict:
    key = name_key(name)
    staff = state["staff"]
    for s in staff:
        if name_key(s["name"]) == key:
            return s
    # 姓・名だけの一致（「林」→「林 美月」、「青木さん」→「青木 花子」）
    key2 = re.sub(r"(さん|様|ちゃん|くん|氏|ナース|看護師|師長|主任)$", "", key)
    token_hits = [s for s in staff if key2 and key2 in [name_key(t) for t in norm_text(s["name"]).split(" ")]]
    if len(token_hits) == 1:
        return token_hits[0]
    partial = [s for s in staff if key2 and (key2 in name_key(s["name"]) or name_key(s["name"]) in key2)]
    if len(partial) == 1:
        return partial[0]
    if partial:
        raise ValueError(f"職員「{name}」が複数該当します: {', '.join(s['name'] for s in partial)}")
    raise ValueError(f"職員「{name}」が見つかりません。登録名: {', '.join(s['name'] for s in staff[:40])}")


# ---------------------------------------------------------------------------
# 保存場所
# ---------------------------------------------------------------------------

STATE_NAME = "kinmuhyo_state.json"


def default_out_dir() -> str:
    env = os.environ.get("KINMUHYO_OUT")
    if env:
        return env
    for candidate in ("/mnt/user-data/outputs", "/mnt/data"):
        if os.path.isdir(candidate) and os.access(candidate, os.W_OK):
            return candidate
    return os.path.join(os.getcwd(), "kinmuhyo_output")


def state_path(out_dir: str) -> str:
    return os.path.join(out_dir, STATE_NAME)


def load(out_dir: str) -> dict:
    path = state_path(out_dir)
    if not os.path.exists(path):
        raise FileNotFoundError(
            f"状態ファイルがありません: {path}\n"
            "先に `init` するか、以前ダウンロードした勤務表(.xlsx/.html)を `restore` してください。"
        )
    with open(path, encoding="utf-8") as fh:
        return normalize(json.load(fh))


def save(state: dict, out_dir: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    path = state_path(out_dir)
    state["log"] = state.get("log", [])[-50:]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    return path


def add_log(state: dict, text: str) -> None:
    import datetime as _dt

    state.setdefault("log", []).append(
        {"at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "text": text}
    )
