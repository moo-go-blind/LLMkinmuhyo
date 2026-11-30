"""HTML（固定テンプレート＋データ埋め込み）・Excel・CSV の出力と、LLM向けの短い要約。"""

from __future__ import annotations

import datetime as _dt
import json
import os

from . import calendar as cal
from .engine import Engine
from .export import STAFF_COLUMNS, build_spec, code_color, output_stem, staff_row, write_csvs, write_xlsx
from .model import (
    BAND_LABELS,
    DAYTYPE_LABELS,
    JOB_LABELS,
    KIND_LABELS,
    NGDAY_LABELS,
    SOLVER_KINDS,
    STAFF_FIELD_LABELS,
    View,
    find_staff,
)

TEMPLATE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "assets", "template.html")


def evaluate(state: dict) -> tuple[list[dict], list[str], Engine | None]:
    if not state["staff"]:
        return [], ["職員が登録されていません。"], None
    eng = Engine(state, load_schedule=True)
    issues = [dict(i) for i in eng.issues()] if state.get("schedule") else []
    if not state.get("schedule"):
        issues = [dict(level="hard", cat="conflict", msg=m) for m in eng.conflicts]
    return issues, eng.warnings, eng


def render_all(state: dict, out_dir: str, solve_info: str = "") -> dict:
    os.makedirs(out_dir, exist_ok=True)
    v = View(state)
    issues, warnings, eng = evaluate(state)
    stem = output_stem(state)
    spec = build_spec(state)
    paths = {}
    paths["xlsx"] = write_xlsx(state, os.path.join(out_dir, stem + ".xlsx"), spec)
    csvs = write_csvs(state, out_dir, stem)
    paths["csv"] = csvs[0]
    paths["staff_csv"] = csvs[1]
    days = []
    for d in v.days:
        wd = cal.weekday_index(d)
        typ = "sun" if (wd == 6 or d in v.holidays) else "sat" if wd == 5 else "wd"
        days.append({"full": d, "day": int(d[8:10]), "label": cal.label(d, False), "wd": cal.WEEKDAY_JA[wd],
                     "type": typ, "hol": d in v.holidays})
    prior_labels = []
    for k in range(7, 0, -1):
        d = cal.add_days(v.days[0], -k)
        prior_labels.append({"label": str(int(d[8:10])), "wd": cal.WEEKDAY_JA[cal.weekday_index(d)]})
    solver_syms = [c["symbol"] for c in state["codes"] if c["enabled"] and c["kind"] in SOLVER_KINDS and c["kind"] != "off"]
    data = {
        "state": state,
        "days": days,
        "priorLabels": prior_labels,
        "issues": issues,
        "warnings": warnings,
        "colors": {c["symbol"]: code_color(c) for c in state["codes"]},
        "offSymbol": v.off_symbol,
        "daysOffTarget": {s["name"]: v.staff_days_off(s) for s in state["staff"]},
        "defaultDaysOff": v.default_days_off(),
        "solverWorkSymbols": solver_syms,
        "kindLabels": KIND_LABELS,
        "fieldLabels": STAFF_FIELD_LABELS,
        "staffColumns": STAFF_COLUMNS,
        "staffRows": [staff_row(v, s) for s in state["staff"]],
        "spec": spec,
        "stem": stem,
        "generatedAt": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "solveInfo": solve_info,
    }
    with open(TEMPLATE, encoding="utf-8") as fh:
        template = fh.read()
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = template.replace("__KINMUHYO_DATA__", payload, 1)
    paths["html"] = os.path.join(out_dir, stem + ".html")
    with open(paths["html"], "w", encoding="utf-8") as fh:
        fh.write(html)
    cap = eng.capacity() if eng is not None and state["staffing"] else None
    return {"paths": paths, "issues": issues, "warnings": warnings, "capacity": cap}


def capacity_text(cap: dict | None) -> list[str]:
    if not cap:
        return []
    lines = []
    if cap["short"] > 0:
        lines.append(
            f"⚠ 人手が足りない見込み: 必要な勤務は延べ{cap['demand']}人日（日勤帯{cap['day']}・夜勤系{cap['night']}）、"
            f"公休などを除いて勤務できるのは延べ{cap['supply']}人日 → 約{cap['short']}人日不足。")
    elif cap.get("nurseShort", 0) > 0:
        lines.append(
            f"⚠ 看護師が足りない見込み: 看護師の最低人数を満たすには延べ{cap['nurseDemand']}人日必要ですが、"
            f"看護師が勤務できるのは延べ{cap['nurseSupply']}人日 → 約{cap['nurseShort']}人日不足。")
    if lines:
        lines.append("  対策の例: 配置人数（看護師の最低人数・土日祝の人数）を減らす / 公休数を見直す / 応援・非常勤を追加する。"
                     "公休は守り、足りない日が赤く表示されます。")
    return lines


# ---------------------------------------------------------------------------
# LLM向けの短い要約（チャットではこれを要約して伝える）
# ---------------------------------------------------------------------------

def failure_record(res: dict, hints: list[str]) -> dict:
    """作れなかったときの理由（状態ファイルに残し、HTMLにも表示する）。"""
    return {
        "at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "status": res["status"],
        "note": res.get("note") or "",
        "hints": hints,
        "problems": [{"title": k, "items": v} for k, v in (res.get("problems") or {}).items()],
    }


def failure_text(fail: dict, limit: int = 8) -> list[str]:
    lines = ["❌ 勤務表を作れませんでした。" + fail["note"]]
    if fail["hints"]:
        lines.append("原因の目安:")
        lines += [f"  - {h}" for h in fail["hints"]]
    if fail["problems"]:
        lines.append("いちばん近い案でも破ってしまうルール:")
        for g in fail["problems"]:
            items = g["items"]
            more = f" …ほか{len(items) - limit}件" if len(items) > limit else ""
            lines.append(f"  [{g['title']} {len(items)}か所] " + "、".join(items[:limit]) + more)
    if fail.get("suggestions"):
        if fail["suggestions"][0]["label"].startswith("次をまとめて"):
            lines.append("試算: 1つ変えるだけでは作れません。次をまとめて変えれば作れます（計算で確認済み。操作JSONつき）:")
        else:
            lines.append("試算: 次のどれか1つを変えれば作れます（計算で確認済み。操作JSONつき）:")
        for sg in fail["suggestions"]:
            lines.append(f"  ・{sg['label']}  → edit '{json.dumps(sg['ops'], ensure_ascii=False)}'")
    elif fail["status"] == "infeasible":
        lines.append("試算: 条件を1つ変えるだけで作れる案は見つかりませんでした（複数の条件を見直す必要があります）。")
    lines.append("→ ルール違反のある勤務表は出力していません。どの条件を変えるか（人を増やす・回数や人数の条件を変える等）を"
                 "ユーザーに選んでもらってください。HTMLの「チェック結果」にも理由を表示しています。")
    return lines


def issues_text(issues: list[dict], limit: int = 12) -> list[str]:
    hard = [i for i in issues if i["level"] == "hard"]
    soft = [i for i in issues if i["level"] == "soft"]
    info = [i for i in issues if i["level"] == "info"]
    est = [i for i in issues if i["level"] == "estimate"]
    lines = []
    if hard:
        lines.append(f"⚠ この勤務表はルール違反が{len(hard)}件あるため未完成です（手で変えた・強制した・設定を変えた等）。"
                     "完成した表として渡さず、違反の内容を伝えてください。")
    lines.append(f"ルール違反: {len(hard)}件" + (f" / 推定の設定と合わない所（要確認）: {len(est)}件" if est else "")
                 + f" / 希望どおりでない等: {len(soft)}件" + (f" / 注意: {len(info)}件" if info else ""))
    if est:
        # 同じ内容（日付以外）をまとめる: 「夜勤帯の人数不足 2/3人 × 20日（1/4, 1/5, …）」
        import re as _re

        grouped: dict[str, list[str]] = {}
        for i in est:
            m = _re.match(r"^(\d+/\d+)\([^)]*\) (.*)$", i["msg"])
            key, day = (m.group(2), m.group(1)) if m else (i["msg"], "")
            grouped.setdefault(key, []).append(day)
        for key, days in list(grouped.items())[:limit]:
            ds = [d for d in days if d]
            lines.append(f"[要確認] {key}" + (f" × {len(ds)}日（{', '.join(ds[:6])}{' …' if len(ds) > 6 else ''}）" if ds else ""))
        if len(grouped) > limit:
            lines.append(f"[要確認] …ほか{len(grouped) - limit}種類（HTMLのチェック結果タブ参照）")
    for title, group in (("[違反]", hard), ("[希望]", soft)):
        for i in group[:limit]:
            lines.append(f"{title} {i['msg']}")
        if len(group) > limit:
            lines.append(f"{title} …ほか{len(group) - limit}件（HTMLのチェック結果タブ参照）")
    return lines


def paths_text(paths: dict, out_dir: str, opened: bool | None = None) -> list[str]:
    name = os.path.basename(paths["html"])
    if opened:
        guide = f"ブラウザで勤務表（{name}）を開きました。"
    elif opened is False:
        guide = f"{os.path.abspath(paths['html'])} をブラウザで開いて確認してください。"
    else:
        guide = f"{name} をダウンロードして、ブラウザで開いて確認してください（スマホでも開けます）。"
    lines = [
        "渡すファイル（HTMLだけを添付する。中身はチャットに貼らない）:",
        f"  HTML : {paths['html']}",
        f"ユーザーへの案内（そのまま一言添える）: 「{guide}」",
    ]
    if opened is False:
        lines.append("  ※ --open で開こうとしましたが、この環境ではブラウザを開けませんでした。")
    lines += [
        "頼まれたときだけ渡すファイル:",
        f"  Excel: {paths['xlsx']}",
        f"  CSV  : {paths['csv']} / {paths['staff_csv']}",
        f"状態（渡さない）: {os.path.join(out_dir, 'kinmuhyo_state.json')}",
    ]
    return lines


def view_text(state: dict, staff_names: list[str] | None = None, dates: list[str] | None = None) -> str:
    """チャットで答えるための短い表示（職員1人の1か月 / ある日に誰が何の勤務か）。"""
    if not state.get("schedule"):
        return "まだ勤務表がありません。先に generate してください。"
    v = View(state)
    sched = state["schedule"]
    days = v.days
    idx = {d: i for i, d in enumerate(days)}
    issues, _, _ = evaluate(state)
    lines = []
    for name in staff_names or []:
        st = find_staff(state, name)
        row = sched.get(st["name"]) or []
        tags = []
        if st["dayLeader"]:
            tags.append("日L")
        if st["nightLeader"]:
            tags.append("夜L")
        if st["newcomer"]:
            tags.append("新人")
        lines.append(f"{st['name']}（{JOB_LABELS.get(st['job'], st['job'])}{'・' + '・'.join(tags) if tags else ''}）"
                     f" {days[0][:7]}")
        week = []
        for i, d in enumerate(days):
            week.append(f"{int(d[8:10])}{cal.WEEKDAY_JA[cal.weekday_index(d)]}{row[i] if i < len(row) else ''}")
            if cal.weekday_index(d) == 6 or i == len(days) - 1:
                lines.append("  " + " ".join(week))
                week = []
        counts: dict[str, int] = {}
        for x in row:
            if x:
                counts[x] = counts.get(x, 0) + 1
        order = [c["symbol"] for c in state["codes"]]
        lines.append("  回数: " + " ".join(f"{k}{counts[k]}" for k in sorted(counts, key=lambda k: order.index(k) if k in order else 99)))
        mine = [i for i in issues if i.get("staff") == st["name"] and i["level"] != "info"]
        for i in mine[:6]:
            lines.append(f"  {'⚠' if i['level'] == 'hard' else '△'} {i['msg']}")
    order = [c["symbol"] for c in state["codes"]]
    for d in dates or []:
        if d not in idx:
            continue
        i = idx[d]
        groups: dict[str, list[str]] = {}
        for st in state["staff"]:
            row = sched.get(st["name"]) or []
            x = row[i] if i < len(row) else ""
            if not x:
                continue
            code = v.codes.get(x) or {}
            mark = ""
            bands = code.get("bands") or []
            if (st["dayLeader"] and "day" in bands) or (st["nightLeader"] and ("night" in bands or "evening" in bands)):
                mark += "L"
            if st["newcomer"]:
                mark += "新"
            if st["job"] == "care":
                mark += "介"
            groups.setdefault(x, []).append(st["name"].split(" ")[0] + (f"({mark})" if mark else ""))
        lines.append(f"{cal.label(d)}:")
        for x in sorted(groups, key=lambda k: order.index(k) if k in order else 99):
            lines.append(f"  {x} {len(groups[x])}人: " + "、".join(groups[x]))
        day_issues = [j for j in issues if j.get("day") == d and j["level"] != "info" and not j.get("staff")]
        for j in day_issues[:4]:
            lines.append(f"  {'⚠' if j['level'] == 'hard' else '△'} {j['msg']}")
    if lines:
        lines.append("（L=リーダー可、新=新人、介=介護職。⚠=ルール違反、△=要確認・希望どおりでない）")
    return "\n".join(lines) if lines else "表示する職員・日付がありません。"


def rule_text(r: dict) -> str:
    days = DAYTYPE_LABELS.get(r.get("days"), r.get("days"))
    target = BAND_LABELS.get(r.get("band"), "") if r.get("band") else f"「{r.get('code')}」"
    mn, mx = r.get("min") or 0, r.get("max")
    text = f"{days}{target} {mn}" + (f"〜{mx}人" if mx is not None and mx != mn else ("人" if mx is not None else "人以上"))
    sub = []
    for key, lab in (("nurseMin", "看"), ("careMin", "介"), ("leaderMin", "L")):
        if r.get(key):
            sub.append(f"{lab}{r[key]}")
    if r.get("newcomerMax") is not None:
        sub.append(f"新≤{r['newcomerMax']}")
    return text + (f"({' '.join(sub)})" if sub else "")


def staff_brief(v: View, st: dict) -> str:
    parts = [JOB_LABELS[st["job"]] + ("・非常勤" if st["employment"] == "part" else "")]
    role = [x for x, f in (("日L", st["dayLeader"]), ("夜L", st["nightLeader"]), ("新人", st["newcomer"])) if f]
    if role:
        parts.append("/".join(role))
    parts.append("勤務:" + ("全部" if st["canDo"] is None else ("".join(st["canDo"]) or "なし")))
    if st["ngDays"]:
        parts.append("".join(NGDAY_LABELS[x] for x in st["ngDays"]) + "不可")
    if st["offWeekdays"]:
        parts.append("毎週" + "".join(cal.WEEKDAY_JA[cal.WEEKDAY_KEYS.index(x)] for x in st["offWeekdays"]) + "休")
    if st["daysOff"] is not None:
        parts.append(f"公休{st['daysOff']}")
    for k, (lo, hi) in st["limits"].items():
        parts.append(f"{k}{'' if lo is None else lo}〜{'' if hi is None else hi}回")
    if st["maxConsecutive"] is not None:
        parts.append(f"連勤≤{st['maxConsecutive']}")
    if st["start"] or st["end"]:
        parts.append(f"在籍{st['start'] or ''}〜{st['end'] or ''}")
    if st["note"] and st["note"] != "前月実績から推定":
        parts.append("メモ:" + st["note"][:30])
    return " ".join(parts)


def settings_text(state: dict, staff_name: str | None = None, only_unconfirmed: bool = False, full: bool = False) -> str:
    v = View(state)
    if staff_name:
        st = find_staff(state, staff_name)
        reqs = [r for r in state["requests"] if r["staff"] == st["name"]]
        lines = [f"{st['name']}: {staff_brief(v, st)}",
                 f"公休の目標: {v.staff_days_off(st)}日",
                 "要確認: " + ("、".join(STAFF_FIELD_LABELS[x] for x in st["unconfirmed"]) or "なし"),
                 "希望・予定: " + ("、".join(f"{cal.label(r['date'], False)}{r['code']}({r['level']})" for r in reqs) or "なし")]
        if state.get("schedule"):
            lines.append("勤務表: " + "".join(state["schedule"].get(st["name"], [])))
        return "\n".join(lines)
    w = state["ward"]
    staff = state["staff"]
    lines = [
        f"病棟: {w['name']} / 期間 {state['period']['start']}〜{state['period']['end']} / "
        f"{ {'two_shift': '2交代', 'three_shift': '3交代', 'mixed': '混合'}.get(w['shiftSystem'])} / 最大連勤{w['maxConsecutiveWorkDays']} / "
        f"明け翌日{'休み' if w['nightAfterRest'] else '指定なし'} / 標準公休{v.default_days_off()}日"
        + (f" / 祝日:{','.join(cal.label(d, False) for d in state['period']['holidays'])}" if state["period"]["holidays"] else ""),
        "配置: " + "; ".join(rule_text(r) for r in state["staffing"]),
    ]
    if state["forbidden"]:
        lines.append("禁止の並び: " + ", ".join(f"{a}→{b}" for a, b in state["forbidden"]))
    if state["avoidPairs"]:
        lines.append("組み合わせNG: " + ", ".join(f"{p['staff'][0]}×{p['staff'][1]}" for p in state["avoidPairs"]))
    if w.get("unconfirmed"):
        lines.append("病棟の要確認: " + ", ".join(w["unconfirmed"]))
    enabled = [c["symbol"] for c in state["codes"] if c["enabled"]]
    lines.append("使用中の記号: " + " ".join(enabled))
    nurses = sum(1 for s in staff if s["job"] == "nurse")
    night_syms = {c["symbol"] for c in state["codes"] if c["kind"] in ("night", "evening", "deep_night") and c["enabled"]}
    night_ok = sum(1 for s in staff if set(v.can_do_symbols(s)) & night_syms)
    lines.append(
        f"職員 {len(staff)}人（看{nurses} 介{len(staff) - nurses}）夜勤可{night_ok} 夜L{sum(s['nightLeader'] for s in staff)} "
        f"日L{sum(s['dayLeader'] for s in staff)} 新人{sum(s['newcomer'] for s in staff)} 非常勤{sum(s['employment'] == 'part' for s in staff)}"
    )
    unc = [s for s in staff if s["unconfirmed"]]
    if unc:
        by_field: dict[str, list[str]] = {}
        for s in unc:
            for f in s["unconfirmed"]:
                by_field.setdefault(STAFF_FIELD_LABELS[f], []).append(s["name"])
        lines.append(f"要確認 {len(unc)}人（項目別）:")
        for f, names in by_field.items():
            lines.append(f"  {f}: {len(names)}人" + ("" if len(names) > 8 and not full else " " + "、".join(names)))
    if not only_unconfirmed:
        lines.append("職員一覧:" if full else "標準と違う設定の職員:")
        for s in staff:
            custom = s["canDo"] is not None or s["ngDays"] or s["offWeekdays"] or s["daysOff"] is not None or s["limits"] \
                or s["maxConsecutive"] is not None or s["start"] or s["end"] or s["dayLeader"] or s["nightLeader"] or s["newcomer"]
            if full or custom:
                lines.append(f"  {s['name']}: {staff_brief(v, s)}")
    lines.append(f"希望・予定 {len(state['requests'])}件" + (" / 勤務表あり" if state.get("schedule") else " / 勤務表まだなし")
                 + (" / ※設定変更後まだ作り直していない" if state.get("stale") else ""))
    return "\n".join(lines)


def changed_cells(before: dict | None, after: dict, days: list[str], locks: dict, limit: int = 15) -> list[str]:
    if not before:
        return []
    out = []
    for name, row in after.items():
        old = before.get(name) or []
        lk = set(locks.get(name, []))
        for i, x in enumerate(row):
            if i < len(old) and old[i] != x and i not in lk:
                out.append(f"{name} {cal.label(days[i])} {old[i]}→{x}")
    if len(out) > limit:
        return out[:limit] + [f"…ほか{len(out) - limit}セル"]
    return out
