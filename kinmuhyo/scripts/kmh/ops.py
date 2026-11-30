"""変更操作（操作JSON）を状態に反映する。

LLMは自然言語の指示を、ここで定義された小さな操作JSONの配列に変換して渡すだけ。
勤務表全体や設定ファイル全体をLLMに書かせないことで、トークン消費と誤りを減らす。
すべての操作を検証してから一括反映し、1つでもエラーがあれば何も変更しない。
"""

from __future__ import annotations

import copy
import re

from . import calendar as cal
from .model import (
    KIND_LABELS,
    NGDAY_LABELS,
    SOLVER_KINDS,
    STAFF_FIELD_LABELS,
    View,
    find_staff,
    norm_text,
    normalize,
    normalize_staff,
)


class OpError(ValueError):
    pass


WEEKDAY_JA_TO_KEY = {ja: key for ja, key in zip(cal.WEEKDAY_JA, cal.WEEKDAY_KEYS)}
BAND_ALIASES = {"day": "day", "日勤": "day", "日勤帯": "day", "日中": "day",
                "evening": "evening", "準夜": "evening", "準夜帯": "evening",
                "night": "night", "夜勤": "night", "夜勤帯": "night", "深夜": "night", "深夜帯": "night"}
DAYS_ALIASES = {"weekday": "weekday", "平日": "weekday", "holiday": "holiday", "土日祝": "holiday", "休日": "holiday",
                "土日": "holiday", "all": "all", "毎日": "all", "全日": "all"}
LEVEL_ALIASES = {"fixed": "fixed", "確定": "fixed", "予定": "fixed", "absolute": "absolute", "絶対": "absolute",
                 "prefer": "prefer", "できれば": "prefer", "希望": "prefer", "possible": "possible", "可能なら": "possible"}


# ---------------------------------------------------------------------------
# 日付指定
# ---------------------------------------------------------------------------

def resolve_dates(view: View, spec) -> list[str]:
    """'12' '1/12' '2027-01-12' '12-15' '12〜15' '3,5,7' '毎週水' '土日祝' '平日' 'all' → 期間内の日付リスト"""
    if isinstance(spec, list):
        out = []
        for item in spec:
            out += resolve_dates(view, item)
        return list(dict.fromkeys(out))
    text = norm_text(spec).replace("～", "-").replace("〜", "-").replace("~", "-").replace("から", "-")
    text = text.replace("まで", "").replace("日", "") if re.fullmatch(r"[\d/\-月日から〜~～まで,、\s年]+", norm_text(spec)) else text
    days = view.days
    if text in ("all", "全", "全日", "毎"):
        return list(days)
    if text in ("土日祝", "休日", "weekend"):
        return [d for d in days if view.is_holiday_type(d)]
    if text in ("平", "平日", "weekday"):
        return [d for d in days if not view.is_holiday_type(d)]
    m = re.fullmatch(r"毎週?([月火水木金土日]+)(?:曜)?", text)
    if m:
        wds = {cal.WEEKDAY_JA.index(ch) for ch in m.group(1)}
        return [d for d in days if cal.weekday_index(d) in wds]
    if "," in text or "、" in text:
        return resolve_dates(view, [x for x in re.split(r"[,、]", text) if x.strip()])
    if "-" in text and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        parts = text.split("-")
        if len(parts) == 2 or (len(parts) == 6 and re.fullmatch(r"\d{4}-\d{2}-\d{2}-\d{4}-\d{2}-\d{2}", text)):
            if len(parts) == 6:
                a, b = "-".join(parts[:3]), "-".join(parts[3:])
            else:
                a, b = parts
            da, db = _one_date(view, a), _one_date(view, b if ("/" in b or len(b) > 2 or "/" not in a) else a.split("/")[0] + "/" + b)
            if da > db:
                raise OpError(f"日付範囲が逆です: {spec}")
            return [d for d in days if da <= d <= db]
    return [_one_date(view, text)]


def _one_date(view: View, text: str) -> str:
    text = text.strip().replace("月", "/").rstrip("/")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        if text not in view.days:
            raise OpError(f"{text} は勤務表の期間外です（{view.days[0]}〜{view.days[-1]}）。")
        return text
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})", text)
    if m:
        mo, dd = int(m.group(1)), int(m.group(2))
        hits = [d for d in view.days if int(d[5:7]) == mo and int(d[8:10]) == dd]
    elif re.fullmatch(r"\d{1,2}", text):
        dd = int(text)
        hits = [d for d in view.days if int(d[8:10]) == dd]
    else:
        raise OpError(f"日付「{text}」を読めません（例: 12 / 1/12 / 2027-01-12 / 12-15 / 毎週水）。")
    if not hits:
        raise OpError(f"日付「{text}」は勤務表の期間外です。")
    if len(hits) > 1:
        raise OpError(f"日付「{text}」が複数該当します。月/日で指定してください。")
    return hits[0]


def _staff_targets(state: dict, spec) -> list[dict]:
    if spec in ("all", "全員", "*"):
        return list(state["staff"])
    if isinstance(spec, list):
        return [find_staff(state, x) for x in spec]
    if isinstance(spec, dict):
        out = state["staff"]
        for key, value in spec.items():
            out = [s for s in out if s.get(key) == value]
        return out
    return [find_staff(state, str(spec))]


def _code_symbol(view: View, symbol) -> str:
    sym = norm_text(symbol)
    if sym in view.codes:
        return sym
    for c in view.state["codes"]:
        if norm_text(c["name"]) == sym or KIND_LABELS.get(c["kind"]) == sym:
            return c["symbol"]
    aliases = {"休み": "off", "公休": "off", "休": "off", "有休": "paid_leave", "有給": "paid_leave", "夜勤": "night",
               "日勤": "day", "明け": "post_night"}
    if sym in aliases:
        hit = next((c["symbol"] for c in view.state["codes"] if c["kind"] == aliases[sym]), None)
        if hit:
            return hit
    raise OpError(f"勤務記号「{symbol}」がありません。使える記号: {' '.join(view.codes)}")


# ---------------------------------------------------------------------------
# 個別操作
# ---------------------------------------------------------------------------

def _op_cell(state, op, msgs, flags):
    v = View(state)
    if not state.get("schedule"):
        raise OpError("まだ勤務表がありません。先に generate してください。")
    force = bool(op.get("force"))
    sym = _code_symbol(v, op["code"])
    code = v.codes[sym]
    targets = _staff_targets(state, op["staff"])
    dates = resolve_dates(v, op["date"])
    sched = state["schedule"]
    locks = state.setdefault("locks", {})
    forced = state.setdefault("forced", {})
    di = {d: i for i, d in enumerate(v.days)}
    problems = []
    for st in targets:
        row = sched.setdefault(st["name"], [v.off_symbol] * len(v.days))
        lk = set(locks.get(st["name"], []))
        for day in dates:
            i = di[day]
            why = _cell_problem(v, st, day, i, sym, row, lk)
            if why and not force:
                problems.append(f"{st['name']} {cal.label(day)}「{sym}」: {why}")
                continue
            old = row[i]
            # 夜勤を外す場合、続きの明け/休みを解除
            chain_old = v.follow_chain(old)
            if chain_old and old != sym:
                for k, f in enumerate(chain_old):
                    t = i + 1 + k
                    if t < len(row) and row[t] == f and t not in lk:
                        row[t] = v.off_symbol
            row[i] = sym
            lk.add(i)
            for k, f in enumerate(v.follow_chain(sym)):
                t = i + 1 + k
                if t < len(row):
                    row[t] = f
                    lk.add(t)
            if force:
                forced.setdefault(st["name"], [])
                if i not in forced[st["name"]]:
                    forced[st["name"]].append(i)
                # 衝突する確定予定は外す
                state["requests"] = [r for r in state["requests"]
                                     if not (r["staff"] == st["name"] and r["date"] == day and r.get("level") in ("fixed", "absolute")
                                             and r.get("code") != sym)]
        locks[st["name"]] = sorted(lk)
    if problems:
        raise OpError("次の変更はルールに反します（本当に必要なら force:true で強制できます）:\n  " + "\n  ".join(problems[:15]))
    msgs.append(f"勤務表: {', '.join(s['name'] for s in targets[:5])}{'ほか' if len(targets) > 5 else ''} "
                f"{_dates_text(dates)} →「{sym}」{'（強制）' if force else ''}")
    flags.add("cells")


def _cell_problem(v: View, st: dict, day: str, i: int, sym: str, row: list, locked: set) -> str | None:
    code = v.codes[sym]
    if not v.is_active(st, day):
        return "在籍期間外です" if code["kind"] != "absent" else None
    if code["kind"] == "post_night":
        return "明けは夜勤の翌日に自動で入ります。夜勤を入れる日を指定してください"
    if not code["enabled"] and code["kind"] in SOLVER_KINDS:
        return "この勤務記号は使用しない設定です"
    if code["work"] > 0 and code["kind"] in SOLVER_KINDS and code["kind"] != "off":
        if sym not in v.can_do_symbols(st):
            return f"{st['name']}はこの勤務ができない設定です"
        wd = cal.WEEKDAY_KEYS[cal.weekday_index(day)]
        if wd in st["offWeekdays"]:
            return f"毎週{cal.WEEKDAY_JA[cal.weekday_index(day)]}曜は固定休の設定です"
        tags = set()
        if wd == "sat":
            tags.add("sat")
        if wd == "sun":
            tags.add("sun")
        if day in v.holidays:
            tags.add("holiday")
        if cal.weekday_index(day) < 5 and day not in v.holidays:
            tags.add("weekday")
        if tags & set(st["ngDays"]):
            return "勤務不可の曜日（" + "・".join(NGDAY_LABELS[t] for t in tags & set(st["ngDays"])) + "）です"
    # 前の夜勤の続き（明け・休み）にあたる日か
    prior = list((v.state.get("prior") or {}).get(st["name"]) or [])
    ext = prior + row
    pos = len(prior) + i
    for back in range(1, 4):
        r = pos - back
        if r < 0:
            break
        chain = v.follow_chain(ext[r])
        if len(chain) >= back and all(ext[r + 1 + j] == chain[j] for j in range(back) if r + 1 + j < len(ext)):
            if sym != chain[back - 1]:
                when = cal.label(v.days[r - len(prior)]) if r >= len(prior) else "前月末"
                return (f"{when}の「{ext[r]}」の続き（{''.join(chain)}）にあたる日です。"
                        f"先に{when}の勤務を変えるか、強制してください")
            break
    for k, f in enumerate(v.follow_chain(sym)):
        t = i + 1 + k
        if t < len(row) and t in locked and row[t] != f:
            return f"翌日以降に「{f}」が必要ですが「{row[t]}」で固定されています"
    forbidden = {tuple(p) for p in v.state.get("forbidden", [])}
    if i > 0 and (i - 1) in locked and (row[i - 1], sym) in forbidden:
        return f"禁止の並び「{row[i - 1]}→{sym}」になります"
    if i + 1 < len(row) and (i + 1) in locked and (sym, row[i + 1]) in forbidden:
        return f"禁止の並び「{sym}→{row[i + 1]}」になります"
    for r in v.state.get("requests", []):
        if r["staff"] == st["name"] and r["date"] == day and r.get("level") in ("fixed", "absolute"):
            want = str(r.get("code"))
            if want.startswith("!") and want[1:] == sym:
                return f"「{sym}」以外の絶対希望があります"
            if not want.startswith("!") and want != sym:
                return f"「{want}」の{'確定予定' if r['level'] == 'fixed' else '絶対希望'}があります"
    return None


def _op_unlock(state, op, msgs, flags):
    if op.get("all"):
        state["locks"] = {}
        state["forced"] = {}
        msgs.append("手動変更の固定をすべて解除")
        flags.add("cells")
        return
    v = View(state)
    di = {d: i for i, d in enumerate(v.days)}
    dates = resolve_dates(v, op.get("date", "all"))
    for st in _staff_targets(state, op["staff"]):
        idx = {di[d] for d in dates}
        state["locks"][st["name"]] = [i for i in state.get("locks", {}).get(st["name"], []) if i not in idx]
        state.setdefault("forced", {})[st["name"]] = [i for i in state.get("forced", {}).get(st["name"], []) if i not in idx]
    msgs.append(f"固定解除: {op['staff']} {_dates_text(dates)}")
    flags.add("cells")


def _op_request(state, op, msgs, flags):
    v = View(state)
    dates = resolve_dates(v, op["date"])
    targets = _staff_targets(state, op["staff"])
    names = {s["name"] for s in targets}
    if op.get("remove"):
        before = len(state["requests"])
        state["requests"] = [r for r in state["requests"] if not (r["staff"] in names and r["date"] in dates)]
        msgs.append(f"希望・予定を削除: {before - len(state['requests'])}件")
        flags.add("settings")
        return
    raw = str(op["code"])
    neg = raw.startswith("!") or raw.endswith("以外")
    core = raw.lstrip("!").replace("以外", "")
    sym = _code_symbol(v, core)
    level = LEVEL_ALIASES.get(str(op.get("level", "prefer")), None)
    if level is None:
        raise OpError("level は fixed(確定予定) / absolute(絶対) / prefer(できれば) / possible(可能なら) のいずれかです。")
    if v.codes[sym]["kind"] in ("paid_leave", "training", "meeting", "business_trip", "health_check", "am_leave",
                                "pm_leave", "other_leave") and "level" not in op:
        level = "fixed"
    state["requests"] = [r for r in state["requests"] if not (r["staff"] in names and r["date"] in dates)]
    for st in targets:
        for day in dates:
            state["requests"].append({"staff": st["name"], "date": day, "code": ("!" if neg else "") + sym,
                                      "level": level, "memo": str(op.get("memo", ""))})
    msgs.append(f"希望・予定: {', '.join(names)} {_dates_text(dates)}「{sym}{'以外' if neg else ''}」({level})")
    flags.add("settings")


def _parse_weekdays(value) -> list[str]:
    if value in (None, "", []):
        return []
    items = value if isinstance(value, list) else re.findall(r"[月火水木金土日]|mon|tue|wed|thu|fri|sat|sun", str(value))
    out = []
    for x in items:
        x = norm_text(x)
        out.append(WEEKDAY_JA_TO_KEY.get(x, x))
    return out


def _parse_ngdays(value) -> list[str]:
    if value in (None, "", []):
        return []
    if isinstance(value, list):
        items = value
    else:
        text = norm_text(value)
        items = []
        if "平日" in text:
            items.append("weekday")
        if "土" in text:
            items.append("sat")
        if "日" in text.replace("平日", ""):
            items.append("sun")
        if "祝" in text:
            items.append("holiday")
        items += [x for x in re.findall(r"weekday|sat|sun|holiday", text)]
    return [{"土": "sat", "日": "sun", "祝": "holiday", "平日": "weekday"}.get(x, x) for x in items]


def _apply_staff_fields(v: View, st: dict, fields: dict) -> list[str]:
    changed = []
    for key, value in fields.items():
        if key == "name":
            st["name"] = norm_text(value)
        elif key == "canDo":
            if isinstance(value, str) and re.search(r"[+\-]", value):
                cur = set(st["canDo"] if st["canDo"] is not None else v.can_do_symbols(st))
                for sign, sym in re.findall(r"([+\-])\s*([^+\-,\s]+)", value):
                    sym = _code_symbol(v, sym)
                    (cur.add if sign == "+" else cur.discard)(sym)
                st["canDo"] = sorted(cur)
            elif value is None or value == "all":
                st["canDo"] = None
            else:
                items = value if isinstance(value, list) else re.split(r"[,、\s]+", str(value))
                st["canDo"] = sorted({_code_symbol(v, x) for x in items if x})
        elif key == "ngDays":
            st["ngDays"] = _parse_ngdays(value)
        elif key == "offWeekdays":
            st["offWeekdays"] = _parse_weekdays(value)
        elif key == "limits":
            lims = dict(st["limits"])
            for lk, pair in (value or {}).items():
                lk = norm_text(lk)
                if lk not in ("土日祝",):
                    lk = _code_symbol(v, lk)
                if pair is None:
                    lims.pop(lk, None)
                elif isinstance(pair, (int, float)):
                    lims[lk] = [int(pair), int(pair)]
                else:
                    lims[lk] = list(pair)
            st["limits"] = lims
        elif key in ("job",):
            st["job"] = "care" if str(value) in ("care", "介護", "介護職", "介護福祉士", "助手") else "nurse"
        elif key in ("employment",):
            st["employment"] = "part" if str(value) in ("part", "非常勤", "パート", "短時間") else "full"
        elif key in ("start", "end"):
            st[key] = resolve_dates_loose(value)
        elif key in ("newcomer", "dayLeader", "nightLeader", "daysOff", "maxConsecutive", "note"):
            st[key] = value
        elif key == "leader":
            st["dayLeader"] = st["nightLeader"] = bool(value)
            key = "dayLeader"
            changed.append("nightLeader")
        else:
            raise OpError(f"職員の項目「{key}」は変更できません。使える項目: name, {', '.join(STAFF_FIELD_LABELS)}")
        changed.append(key)
    st["unconfirmed"] = [x for x in st.get("unconfirmed", []) if x not in changed]
    return changed


def resolve_dates_loose(value):
    if value in (None, ""):
        return None
    text = norm_text(value).replace("/", "-")
    if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", text):
        y, m, d = text.split("-")
        return f"{int(y):04d}-{int(m):02d}-{int(d):02d}"
    raise OpError(f"日付は YYYY-MM-DD で指定してください: {value}")


def _op_staff(state, op, msgs, flags):
    v = View(state)
    targets = _staff_targets(state, op["staff"])
    if not targets:
        raise OpError("対象の職員がいません。")
    fields = op.get("set") or {}
    old_names = [s["name"] for s in targets]
    for st in targets:
        _apply_staff_fields(v, st, fields)
        new = normalize_staff(st)
        st.clear()
        st.update(new)
    for old, st in zip(old_names, targets):
        if old != st["name"]:
            _rename_staff_refs(state, old, st["name"])
    msgs.append(f"職員設定: {', '.join(old_names[:6])}{'ほか' if len(old_names) > 6 else ''} ← "
                + ", ".join(f"{STAFF_FIELD_LABELS.get(k, k)}={_short(fields[k])}" for k in fields))
    flags.add("settings")


def _rename_staff_refs(state, old, new):
    for key in ("schedule", "locks", "forced", "prior"):
        data = state.get(key)
        if isinstance(data, dict) and old in data:
            data[new] = data.pop(old)
    for r in state["requests"]:
        if r["staff"] == old:
            r["staff"] = new
    for p in state["avoidPairs"]:
        p["staff"] = [new if x == old else x for x in p["staff"]]


def _op_confirm(state, op, msgs, flags):
    if op.get("ward"):
        state["ward"]["unconfirmed"] = []
        msgs.append("病棟設定の要確認を解除")
    if "staff" in op:
        fields = op.get("fields")
        for st in _staff_targets(state, op["staff"]):
            st["unconfirmed"] = [] if not fields else [x for x in st["unconfirmed"] if x not in fields]
        msgs.append(f"要確認を解除: {op['staff']}" + (f"（{', '.join(fields)}）" if fields else ""))
    flags.add("meta")


def _op_staff_add(state, op, msgs, flags):
    v = View(state)
    base = {}
    if op.get("copyFrom"):
        base = copy.deepcopy(find_staff(state, op["copyFrom"]))
        base["unconfirmed"] = []
    base["name"] = op["name"]
    fields = {k: val for k, val in op.items() if k not in ("op", "name", "copyFrom", "after")}
    st = normalize_staff(base)
    _apply_staff_fields(v, st, fields)
    st = normalize_staff(st)
    if any(s["name"] == st["name"] for s in state["staff"]):
        raise OpError(f"職員「{st['name']}」は既にいます。")
    pos = len(state["staff"])
    if op.get("after"):
        pos = state["staff"].index(find_staff(state, op["after"])) + 1
    state["staff"].insert(pos, st)
    if state.get("schedule") is not None:
        state["schedule"][st["name"]] = [v.off_symbol] * len(v.days)
    msgs.append(f"職員追加: {st['name']}")
    flags.add("settings")


def _op_staff_remove(state, op, msgs, flags):
    for st in _staff_targets(state, op["staff"]):
        state["staff"].remove(st)
        for key in ("schedule", "locks", "forced", "prior"):
            data = state.get(key)
            if isinstance(data, dict):
                data.pop(st["name"], None)
        state["requests"] = [r for r in state["requests"] if r["staff"] != st["name"]]
        state["avoidPairs"] = [p for p in state["avoidPairs"] if st["name"] not in p["staff"]]
        msgs.append(f"職員削除: {st['name']}")
    flags.add("settings")


def _op_staffing(state, op, msgs, flags):
    v = View(state)
    days_raw = op.get("days", "all")
    days_key = DAYS_ALIASES.get(norm_text(days_raw))
    day_list = [days_key] if days_key else resolve_dates(v, days_raw)
    band = BAND_ALIASES.get(norm_text(op.get("band", ""))) if op.get("band") else None
    code = _code_symbol(v, op["code"]) if op.get("code") else None
    if not band and not code:
        raise OpError("staffing には band（日勤/準夜/夜勤）か code（勤務記号）が必要です。")
    fields = op.get("set") or {}
    allowed = {"min", "max", "nurseMin", "careMin", "leaderMin", "newcomerMax"}
    bad = set(fields) - allowed
    if bad:
        raise OpError(f"配置人数の項目「{', '.join(bad)}」は使えません。使える項目: {', '.join(sorted(allowed))}")
    for dk in day_list:
        match = [r for r in state["staffing"] if r.get("days") == dk and (r.get("band") == band if band else r.get("code") == code)]
        if op.get("remove"):
            for r in match:
                state["staffing"].remove(r)
            continue
        if match:
            rule = match[0]
        else:
            # 同じ帯の汎用ルールを引き継いで作る（特定日だけ変える時など）
            parent = None
            if band:
                dtype = v.day_type(dk) if dk not in ("weekday", "holiday", "all") else dk
                parent = next((r for r in state["staffing"] if r.get("band") == band and r.get("days") == dtype), None) \
                    or next((r for r in state["staffing"] if r.get("band") == band and r.get("days") == "all"), None)
            rule = dict(parent) if parent else {"min": 0, "max": None}
            rule["days"] = dk
            if band:
                rule["band"] = band
                rule.pop("code", None)
            else:
                rule["code"] = code
                rule.pop("band", None)
            state["staffing"].append(rule)
        for key, val in fields.items():
            rule[key] = None if val in ("", None) else val
        if rule.get("min") is not None and rule.get("max") is not None and rule["min"] > rule["max"]:
            raise OpError("配置人数の上限が下限より小さくなっています。")
    if code:
        c = v.codes[code]
        if not c["enabled"]:
            c["enabled"] = True
    target = (band and {"day": "日勤帯", "evening": "準夜帯", "night": "夜勤帯"}[band]) or f"「{code}」"
    msgs.append(f"配置人数: {days_raw} {target} " + ("削除" if op.get("remove") else ", ".join(f"{k}={val}" for k, val in fields.items())))
    state["ward"]["unconfirmed"] = [x for x in state["ward"].get("unconfirmed", []) if x != "staffing"]
    flags.add("settings")


def _op_ward(state, op, msgs, flags):
    fields = op.get("set") or {}
    allowed = {"name", "maxConsecutiveWorkDays", "nightAfterRest", "defaultDaysOff", "shiftSystem"}
    bad = set(fields) - allowed
    if bad:
        raise OpError(f"病棟の項目「{', '.join(bad)}」は使えません。使える項目: {', '.join(sorted(allowed))}")
    state["ward"].update(fields)
    state["ward"]["unconfirmed"] = [x for x in state["ward"].get("unconfirmed", []) if x not in fields]
    msgs.append("病棟設定: " + ", ".join(f"{k}={val}" for k, val in fields.items()))
    flags.add("settings")


def _op_period(state, op, msgs, flags):
    fields = op.get("set") or {}
    p = state["period"]
    v = View(state)
    if "start" in fields or "end" in fields:
        p["start"] = resolve_dates_loose(fields.get("start", p["start"]))
        p["end"] = resolve_dates_loose(fields.get("end", p["end"]))
        p["holidays"] = cal.public_holidays_between(p["start"], p["end"])
        state["schedule"] = None
        state["locks"] = {}
        state["forced"] = {}
        msgs.append(f"期間を {p['start']}〜{p['end']} に変更（勤務表は作り直しが必要）")
        v = View(state)
    if "holidays" in fields:
        p["holidays"] = sorted(set(resolve_dates(v, fields["holidays"]) if fields["holidays"] else []))
    if "addHolidays" in fields:
        p["holidays"] = sorted(set(p["holidays"]) | set(resolve_dates(v, fields["addHolidays"])))
    if "removeHolidays" in fields:
        p["holidays"] = sorted(set(p["holidays"]) - set(resolve_dates(v, fields["removeHolidays"])))
    msgs.append("祝日扱い: " + (", ".join(cal.label(d) for d in p["holidays"]) or "なし"))
    flags.add("settings")


def _op_forbid(state, op, msgs, flags):
    v = View(state)
    seq = [_code_symbol(v, x) for x in op["seq"]]
    if len(seq) != 2:
        raise OpError("seq は [前日の記号, 翌日の記号] の2つです。")
    cur = [p for p in state["forbidden"] if p != seq]
    if not op.get("remove"):
        cur.append(seq)
    state["forbidden"] = cur
    msgs.append(f"禁止の並び「{seq[0]}→{seq[1]}」を{'解除' if op.get('remove') else '追加'}")
    flags.add("settings")


def _op_pair(state, op, msgs, flags):
    a, b = (find_staff(state, x)["name"] for x in op["staff"])
    if a == b:
        raise OpError("同じ職員同士は指定できません。")
    cur = [p for p in state["avoidPairs"] if set(p["staff"]) != {a, b}]
    if not op.get("remove"):
        cur.append({"staff": [a, b], "scope": op.get("scope", "night")})
    state["avoidPairs"] = cur
    msgs.append(f"組み合わせNG: {a} × {b} を{'解除' if op.get('remove') else '追加'}（{'夜勤' if op.get('scope', 'night') == 'night' else '全勤務'}）")
    flags.add("settings")


def _op_code(state, op, msgs, flags):
    sym = norm_text(op["symbol"])
    if op.get("add"):
        spec = dict(op["add"])
        kind = spec.get("kind", "other_leave")
        if kind not in KIND_LABELS:
            raise OpError(f"kind は {', '.join(KIND_LABELS)} のいずれかです。")
        if any(c["symbol"] == sym for c in state["codes"]):
            raise OpError(f"勤務記号「{sym}」は既にあります。")
        work = kind not in ("off", "paid_leave", "other_leave", "absent")
        state["codes"].append({"symbol": sym, "name": spec.get("name", sym), "kind": kind,
                               "start": spec.get("start"), "end": spec.get("end"),
                               "bands": spec.get("bands", ["day"] if kind in ("day", "early", "late", "long_day") else []),
                               "count": spec.get("count", 1 if kind in ("day", "early", "late", "long_day") else 0),
                               "work": spec.get("work", 1 if work else 0), "enabled": True,
                               "cost": spec.get("cost", 8 if kind in ("early", "late", "long_day") else 0),
                               "follow": [], "color": spec.get("color")})
        msgs.append(f"勤務記号を追加: {sym}（{KIND_LABELS[kind]}）")
    else:
        code = next((c for c in state["codes"] if c["symbol"] == sym), None)
        if not code:
            raise OpError(f"勤務記号「{sym}」がありません。")
        fields = op.get("set") or {}
        new_symbol = fields.pop("symbol", None)
        for key, val in fields.items():
            if key not in ("name", "start", "end", "bands", "count", "work", "enabled", "cost", "color"):
                raise OpError(f"勤務記号の項目「{key}」は変更できません。")
            code[key] = val
        if new_symbol:
            from .importer import rename_symbol

            new_symbol = norm_text(new_symbol)
            rename_symbol(state, sym, new_symbol)
            for key in ("schedule", "prior"):
                for name, row in (state.get(key) or {}).items():
                    state[key][name] = [new_symbol if x == sym else x for x in row]
            for r in state["requests"]:
                if r["code"].lstrip("!") == sym:
                    r["code"] = r["code"].replace(sym, new_symbol)
            for st in state["staff"]:
                if st["canDo"]:
                    st["canDo"] = [new_symbol if x == sym else x for x in st["canDo"]]
                if sym in st["limits"]:
                    st["limits"][new_symbol] = st["limits"].pop(sym)
        msgs.append(f"勤務記号「{sym}」: " + ", ".join(f"{k}={val}" for k, val in (op.get("set") or {}).items()))
    flags.add("settings")


def _op_prior(state, op, msgs, flags):
    v = View(state)
    st = find_staff(state, op["staff"])
    codes = op["codes"] if isinstance(op["codes"], list) else list(norm_text(op["codes"]))
    state.setdefault("prior", {})[st["name"]] = [_code_symbol(v, x) for x in codes][-7:]
    msgs.append(f"前月末の勤務: {st['name']} {''.join(state['prior'][st['name']])}（右端が前日）")
    flags.add("settings")


HANDLERS = {
    "cell": _op_cell,
    "unlock": _op_unlock,
    "request": _op_request,
    "staff": _op_staff,
    "confirm": _op_confirm,
    "staff_add": _op_staff_add,
    "staff_remove": _op_staff_remove,
    "staffing": _op_staffing,
    "ward": _op_ward,
    "period": _op_period,
    "forbid": _op_forbid,
    "pair": _op_pair,
    "code": _op_code,
    "prior": _op_prior,
}


def apply_ops(state: dict, ops: list[dict]) -> tuple[dict, list[str], set[str]]:
    """全操作を検証付きで反映した新しい状態を返す。エラー時は OpError（元の状態は変更しない）。"""
    if isinstance(ops, dict):
        ops = [ops]
    work = copy.deepcopy(state)
    msgs: list[str] = []
    flags: set[str] = set()
    errors = []
    for n, op in enumerate(ops, 1):
        name = op.get("op")
        handler = HANDLERS.get(name)
        if not handler:
            errors.append(f"{n}番目: 不明な操作「{name}」（使える操作: {', '.join(HANDLERS)}）")
            continue
        try:
            handler(work, op, msgs, flags)
        except OpError as exc:
            errors.append(f"{n}番目({name}): {exc}")
        except (KeyError, TypeError) as exc:
            errors.append(f"{n}番目({name}): 必要な項目がありません/形式が違います: {exc}")
        except ValueError as exc:
            errors.append(f"{n}番目({name}): {exc}")
    if errors:
        raise OpError("変更は反映していません。\n" + "\n".join(errors))
    try:
        normalize(work)
    except ValueError as exc:
        raise OpError(f"変更は反映していません。{exc}") from exc
    if "settings" in flags and work.get("schedule"):
        work["stale"] = True
    return work, msgs, flags


def _dates_text(dates: list[str]) -> str:
    if not dates:
        return "（該当日なし）"
    if len(dates) == 1:
        return cal.label(dates[0])
    if len(dates) > 3:
        return f"{cal.label(dates[0], False)}〜{cal.label(dates[-1], False)}の{len(dates)}日"
    return "・".join(cal.label(d, False) for d in dates)


def _short(value) -> str:
    text = str(value)
    return text if len(text) <= 30 else text[:27] + "…"
