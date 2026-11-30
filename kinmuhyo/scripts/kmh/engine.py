"""勤務表の数理最適化エンジン（局所探索＋焼きなまし法、標準ライブラリのみ）。

- ハード条件（配置人数・勤務可否・禁止の並び・連勤上限・公休数・回数上下限・確定予定）は
  大きな重みのペナルティとして扱い、0件を目指す。
- ソフト条件（希望・夜勤/土日の公平性・飛び石勤務・人数の偏り・前回案からの変更量）は
  小さな重みで調整する。
- 同じ評価関数を「チェック（違反の説明）」にも使い、生成と検証の判定を一致させる。
"""

from __future__ import annotations

import math
import random
import time

from . import calendar as cal
from .model import NIGHT_KINDS, REST_KINDS, SOLVER_KINDS, View, find_staff

HARD = 10000.0
W_OFFDEV = 12000.0
W_PAIR = 3000.0
W_REQ = {"prefer": 800.0, "possible": 150.0}
W_FAIR_NIGHT = 40.0
W_FAIR_WEEKEND = 25.0
W_BALANCE = 4.0
W_ISOLATED = 40.0
W_LONG_OFF = 60.0
W_CHANGE = 250.0

BAND_INDEX = {"day": 0, "evening": 1, "night": 2}
WEEKEND_KEY = "土日祝"


class Issue(dict):
    """チェック結果1件。level: hard / soft / info"""


class Engine:
    def __init__(self, state: dict, base_schedule: dict | None = None, load_schedule: bool = True):
        self.state = state
        self.v = View(state)
        v = self.v
        self.days = v.days
        self.D = len(self.days)
        self.staff = state["staff"]
        self.S = len(self.staff)
        self.codes = [c for c in state["codes"]]
        self.sym = [c["symbol"] for c in self.codes]
        self.idx = {c["symbol"]: i for i, c in enumerate(self.codes)}
        self.warnings: list[str] = []
        C = len(self.codes)
        self.kind = [c["kind"] for c in self.codes]
        self.work = [float(c["work"]) for c in self.codes]
        self.count = [float(c["count"]) for c in self.codes]
        self.bands = [[BAND_INDEX[b] for b in c["bands"] if b in BAND_INDEX] for c in self.codes]
        self.cost = [float(c.get("cost") or 0) for c in self.codes]
        self.is_off = [k == "off" for k in self.kind]
        self.is_rest = [k in REST_KINDS for k in self.kind]
        self.is_night = [k in NIGHT_KINDS for k in self.kind]
        self.is_derived_kind = [k == "post_night" for k in self.kind]
        self.solver_kind = [k in SOLVER_KINDS and self.codes[i]["enabled"] for i, k in enumerate(self.kind)]
        self.OFF = self.idx[v.off_symbol]
        self.ABSENT = self.idx[v.absent_symbol]
        self.follow = []
        for c in self.codes:
            chain = v.follow_chain(c["symbol"]) if c["enabled"] or c["kind"] == "night" else []
            self.follow.append([self.idx[x] for x in chain if x in self.idx])
        self.forbidden = set()
        for pair in state.get("forbidden", []):
            if len(pair) == 2 and pair[0] in self.idx and pair[1] in self.idx:
                self.forbidden.add((self.idx[pair[0]], self.idx[pair[1]]))
        self.holiday_type = [v.is_holiday_type(d) for d in self.days]
        self.weekend_days = [d for d in range(self.D) if self.holiday_type[d]]
        self._build_staff_constraints()
        self._build_estimated()
        self._build_rules()
        self._build_pairs()
        self._build_requests()
        self._build_prior()
        self._init_grid(load_schedule)
        self._fix_req_off()
        self.base = None
        if base_schedule:
            self.base = []
            for st in self.staff:
                row = base_schedule.get(st["name"]) or []
                self.base.append([self.idx.get(x) if i < len(row) else None
                                  for i, x in enumerate(row[: self.D])] + [None] * (self.D - len(row[: self.D])))
        self._build_targets()
        self.day_cache = [0.0] * self.D
        self.staff_cache = [0.0] * self.S
        self.total = self.full_eval()

    # ------------------------------------------------------------------
    # 前処理
    # ------------------------------------------------------------------
    def _day_tags(self, day: str) -> set[str]:
        wd = cal.weekday_index(day)
        tags = set()
        if wd == 5:
            tags.add("sat")
        elif wd == 6:
            tags.add("sun")
        if day in self.v.holidays:
            tags.add("holiday")
        if wd < 5 and day not in self.v.holidays:
            tags.add("weekday")
        return tags

    def _build_staff_constraints(self):
        v = self.v
        self.allowed = []  # ソルバーが置いてよい記号
        self.allowed_set = []
        self.req_off = []
        self.maxc = []
        self.nurse = []
        self.care = []
        self.newcomer = []
        self.day_leader = []
        self.night_leader = []
        self.limits = []
        primary_day = sorted(
            [i for i, c in enumerate(self.codes) if self.solver_kind[i] and 0 in self.bands[i] and not self.is_night[i]],
            key=lambda i: self.cost[i],
        )
        self.primary_day = primary_day
        default_maxc = int(self.state["ward"].get("maxConsecutiveWorkDays") or 5)
        for st in self.staff:
            can = [self.idx[s] for s in v.can_do_symbols(st) if s in self.idx]
            rows, sets = [], []
            for d, day in enumerate(self.days):
                if not v.is_active(st, day):
                    opts = [self.ABSENT]
                else:
                    tags = self._day_tags(day)
                    wd_key = cal.WEEKDAY_KEYS[cal.weekday_index(day)]
                    if wd_key in st["offWeekdays"]:
                        opts = [self.OFF]
                    elif tags & set(st["ngDays"]):
                        opts = [self.OFF]
                    else:
                        opts = can + [self.OFF]
                rows.append(opts)
                sets.append(set(opts))
            self.allowed.append(rows)
            self.allowed_set.append(sets)
            forced_off = sum(1 for opts in rows if opts == [self.OFF])
            self.req_off.append(max(v.staff_days_off(st), forced_off))
            self.maxc.append(int(st["maxConsecutive"] or default_maxc))
            self.nurse.append(st["job"] == "nurse")
            self.care.append(st["job"] == "care")
            self.newcomer.append(bool(st["newcomer"]))
            self.day_leader.append(bool(st["dayLeader"]))
            self.night_leader.append(bool(st["nightLeader"]))
            lims = []
            for key, (lo, hi) in st["limits"].items():
                if key == WEEKEND_KEY:
                    lims.append((key, lo, hi, None))
                elif key in self.idx:
                    lims.append((key, lo, hi, self.idx[key]))
                else:
                    self.warnings.append(f"{st['name']} の回数制限「{key}」は勤務記号にないため無視しました。")
            self.limits.append(lims)

    def _build_estimated(self):
        """前月の表から推定しただけ（要確認のまま）の設定。合わせられなくても表は出し、「要確認」として示す。"""
        ward_unc = set(self.state["ward"].get("unconfirmed") or [])
        self.est_staffing = "staffing" in ward_unc
        self.lv_staffing = "estimate" if self.est_staffing else "hard"
        self.est_off, self.est_limit, self.est_consec = [], [], []
        for st in self.staff:
            unc = set(st.get("unconfirmed") or [])
            self.est_off.append("daysOff" in unc or (st.get("daysOff") is None and "defaultDaysOff" in ward_unc))
            self.est_limit.append("limits" in unc)
            self.est_consec.append("maxConsecutive" in unc
                                   or (not st.get("maxConsecutive") and "maxConsecutiveWorkDays" in ward_unc))

    def _build_rules(self):
        rules = self.state.get("staffing", [])
        self.day_rules = []
        has_day_leader = any(self.day_leader)
        has_night_leader = any(self.night_leader)
        warned = set()
        for d, day in enumerate(self.days):
            dtype = "holiday" if self.holiday_type[d] else "weekday"
            chosen: dict[str, tuple[int, dict]] = {}
            for r in rules:
                days = r.get("days", "all")
                if days == day:
                    spec = 3
                elif days == dtype:
                    spec = 2
                elif days == "all":
                    spec = 1
                else:
                    continue
                key = ("band:" + r["band"]) if r.get("band") else ("code:" + str(r.get("code")))
                if key not in chosen or chosen[key][0] < spec:
                    chosen[key] = (spec, r)
            compiled = []
            for key, (_, r) in chosen.items():
                if r.get("band"):
                    b = BAND_INDEX.get(r["band"])
                    if b is None:
                        continue
                    leader_min = int(r.get("leaderMin") or 0)
                    has = has_day_leader if b == 0 else has_night_leader
                    if leader_min and not has:
                        tag = "day" if b == 0 else "night"
                        if tag not in warned:
                            warned.add(tag)
                            self.warnings.append(
                                ("日勤" if b == 0 else "夜勤") + "リーダーができる人がまだ設定されていないため、"
                                "リーダー人数の条件は今回使っていません（リーダー可の人を設定すると必ず守ります）。"
                            )
                        leader_min = 0
                    compiled.append(("band", b, _num(r.get("min")), _numn(r.get("max")), _num(r.get("nurseMin")),
                                     _num(r.get("careMin")), leader_min, _numn(r.get("newcomerMax")), r))
                else:
                    c = self.idx.get(r.get("code"))
                    if c is None:
                        continue
                    compiled.append(("code", c, _num(r.get("min")), _numn(r.get("max")), 0, 0, 0, None, r))
            self.day_rules.append(compiled)

    def _build_pairs(self):
        self.pairs = []
        for p in self.state.get("avoidPairs", []):
            try:
                a = self.staff.index(find_staff(self.state, p["staff"][0]))
                b = self.staff.index(find_staff(self.state, p["staff"][1]))
            except (ValueError, KeyError, IndexError):
                continue
            self.pairs.append((a, b, p.get("scope", "night")))

    def _build_requests(self):
        self.hard_req = []  # (s, d, code, level)
        self.soft_req = [[] for _ in range(self.S)]  # (d, code, neg, weight)
        self.not_req = [[] for _ in range(self.S)]  # 絶対の「〜以外」
        day_index = {day: i for i, day in enumerate(self.days)}
        for r in self.state.get("requests", []):
            if r.get("date") not in day_index:
                continue
            try:
                s = self.staff.index(find_staff(self.state, r["staff"]))
            except ValueError:
                continue
            d = day_index[r["date"]]
            code = str(r.get("code", ""))
            neg = code.startswith("!")
            sym = code[1:] if neg else code
            if sym not in self.idx:
                self.warnings.append(f"希望の勤務記号「{sym}」が見つかりません（{r['staff']} {r['date']}）。")
                continue
            c = self.idx[sym]
            level = r.get("level", "prefer")
            if level in ("fixed", "absolute"):
                if neg:
                    self.not_req[s].append((d, c))
                    if c in self.allowed_set[s][d] and len(self.allowed[s][d]) > 1:
                        self.allowed[s][d] = [x for x in self.allowed[s][d] if x != c]
                        self.allowed_set[s][d].discard(c)
                else:
                    self.hard_req.append((s, d, c, level))
            else:
                self.soft_req[s].append((d, c, neg, W_REQ.get(level, 150.0)))

    def _build_prior(self):
        prior = self.state.get("prior") or {}
        self.prior = []
        for st in self.staff:
            row = prior.get(st["name"]) or []
            self.prior.append([self.idx.get(x) for x in row[-7:]])
        self.prior_last = [p[-1] if p else None for p in self.prior]
        self.prior_run = []
        for p in self.prior:
            run = 0
            for c in reversed(p):
                if c is not None and self.work[c] > 0:
                    run += 1
                else:
                    break
            self.prior_run.append(run)

    def _init_grid(self, load_schedule: bool):
        S, D = self.S, self.D
        self.grid = [[-1] * D for _ in range(S)]
        self.locked = [[False] * D for _ in range(S)]
        self.forced = [[False] * D for _ in range(S)]
        self.root = [[-1] * D for _ in range(S)]
        self.conflicts: list[str] = []
        schedule = self.state.get("schedule") if load_schedule else None
        locks = self.state.get("locks") or {}
        forced = self.state.get("forced") or {}

        def place(s, d, c, why):
            if self.locked[s][d] and self.grid[s][d] != c:
                self.conflicts.append(
                    f"{self.staff[s]['name']} {cal.label(self.days[d])}: {why}「{self.sym[c]}」と既存の固定「{self.sym[self.grid[s][d]]}」が衝突"
                )
                return False
            self.grid[s][d] = c
            self.locked[s][d] = True
            return True

        # 前月からの夜勤の続き（明け・休み）
        for s in range(S):
            p = self.prior[s]
            for back in range(1, len(p) + 1):
                c = p[-back]
                if c is None or not self.follow[c]:
                    continue
                chain = self.follow[c]
                for k, f in enumerate(chain):
                    t = k + 1 - back  # 期間内の日インデックス
                    if 0 <= t < D:
                        if place(s, t, f, "前月夜勤の続き"):
                            self.root[s][t] = -2
                break
        # 確定予定・絶対希望
        for s, d, c, level in self.hard_req:
            if place(s, d, c, "確定予定/絶対希望"):
                self._lock_chain(s, d, c)
        # 手動固定セル
        if schedule:
            for s, st in enumerate(self.staff):
                row = schedule.get(st["name"]) or []
                for d in locks.get(st["name"], []):
                    if 0 <= d < D and d < len(row) and row[d] in self.idx:
                        c = self.idx[row[d]]
                        if place(s, d, c, "手動変更"):
                            self._lock_chain(s, d, c)
                for d in forced.get(st["name"], []):
                    if 0 <= d < D:
                        self.forced[s][d] = True
        # 既存の勤務表を読み込む
        if schedule:
            for s, st in enumerate(self.staff):
                row = schedule.get(st["name"]) or []
                for d in range(D):
                    if self.locked[s][d]:
                        continue
                    if d < len(row) and row[d] in self.idx:
                        self.grid[s][d] = self.idx[row[d]]
        self._rebuild_roots()

    def _fix_req_off(self):
        """休みしか置けない日を公休数の下限にするとき、有休・産休などで固定された日は数えない。"""
        for s, st in enumerate(self.staff):
            forced_off = sum(1 for d in range(self.D) if self.allowed[s][d] == [self.OFF]
                             and not (self.locked[s][d] and self.grid[s][d] != self.OFF))
            self.req_off[s] = max(self.v.staff_days_off(st), forced_off)

    def _lock_chain(self, s, d, c):
        for k, f in enumerate(self.follow[c]):
            t = d + 1 + k
            if t >= self.D:
                break
            if self.locked[s][t] and self.grid[s][t] != f:
                self.conflicts.append(
                    f"{self.staff[s]['name']} {cal.label(self.days[t])}: 「{self.sym[c]}」の後は「{self.sym[f]}」が必要ですが「{self.sym[self.grid[s][t]]}」で固定されています"
                )
                continue
            self.grid[s][t] = f
            self.locked[s][t] = True

    def _rebuild_roots(self):
        for s in range(self.S):
            row = self.grid[s]
            for d in range(self.D):
                if self.root[s][d] == -2:
                    continue
                self.root[s][d] = -1
            for d in range(self.D):
                c = row[d]
                if c < 0 or not self.follow[c]:
                    continue
                ok = True
                for k, f in enumerate(self.follow[c]):
                    t = d + 1 + k
                    if t < self.D and row[t] != f:
                        ok = False
                        break
                if ok:
                    for k in range(len(self.follow[c])):
                        t = d + 1 + k
                        if t < self.D:
                            self.root[s][t] = d

    def _build_targets(self):
        """夜勤・土日勤務の公平化の目標回数。"""
        night_codes = [i for i in range(len(self.codes)) if self.is_night[i] and self.solver_kind[i]]
        demand = 0.0
        for d in range(self.D):
            for rule in self.day_rules[d]:
                if rule[0] == "band" and rule[1] in (1, 2):
                    demand += rule[2]
        # 2交代の夜勤は準夜帯・深夜帯の両方を1人で満たすので重複を除く
        if night_codes and all(len(self.bands[c]) == 2 for c in night_codes):
            demand /= 2
        cap = []
        for s in range(self.S):
            ok = any(c in night_codes for row in self.allowed[s] for c in row)
            lim = next((l for l in self.limits[s] if l[3] is not None and self.is_night[l[3]]), None)
            if lim and lim[2] == 0:
                ok = False
            active = sum(1 for row in self.allowed[s] if len(row) > 1)
            cap.append(active if ok else 0)
        total_cap = sum(cap) or 1
        self.night_target = [demand * c / total_cap if c else None for c in cap]
        wk_demand = 0.0
        for d in self.weekend_days:
            for rule in self.day_rules[d]:
                if rule[0] == "band":
                    wk_demand += rule[2]
        if night_codes and all(len(self.bands[c]) == 2 for c in night_codes):
            wk_demand -= sum(r[2] for d in self.weekend_days for r in self.day_rules[d] if r[0] == "band" and r[1] == 1)
        wcap = [sum(1 for d in self.weekend_days if len(self.allowed[s][d]) > 1) for s in range(self.S)]
        total_w = sum(wcap) or 1
        self.weekend_target = [wk_demand * c / total_w if c else None for c in wcap]

    # ------------------------------------------------------------------
    # 評価
    # ------------------------------------------------------------------
    def full_eval(self) -> float:
        for d in range(self.D):
            self.day_cache[d] = self.day_pen(d)
        for s in range(self.S):
            self.staff_cache[s] = self.staff_pen(s)
        return sum(self.day_cache) + sum(self.staff_cache)

    def day_pen(self, d: int, issues: list | None = None) -> float:
        tot = [0.0, 0.0, 0.0]
        nur = [0.0, 0.0, 0.0]
        car = [0.0, 0.0, 0.0]
        lead = [0, 0, 0]
        newc = [0, 0, 0]
        code_n: dict[int, int] = {}
        grid = self.grid
        count = self.count
        bands = self.bands
        for s in range(self.S):
            c = grid[s][d]
            if c < 0:
                continue
            code_n[c] = code_n.get(c, 0) + 1
            w = count[c]
            if w <= 0:
                continue
            for b in bands[c]:
                tot[b] += w
                if self.nurse[s]:
                    nur[b] += w
                elif self.care[s]:
                    car[b] += w
                if w >= 1:
                    if (self.day_leader[s] if b == 0 else self.night_leader[s]):
                        lead[b] += 1
                    if self.newcomer[s]:
                        newc[b] += 1
        pen = 0.0
        for rule in self.day_rules[d]:
            typ, key, mn, mx, nmin, cmin, lmin, nwmax, raw = rule
            if typ == "band":
                t = tot[key]
                checks = (
                    ("人数", t, mn, mx),
                    ("看護師", nur[key], nmin, None),
                    ("介護職", car[key], cmin, None),
                    ("リーダー", lead[key], lmin, None),
                    ("新人", newc[key], None, nwmax),
                )
                label = {0: "日勤帯", 1: "準夜帯", 2: "夜勤帯"}[key]
                weight = HARD if key == 0 else HARD * 2.5  # 夜勤帯の欠員はより重く
                total_gap = max(0.0, mn - t) if mn else 0.0
                for name, val, lo, hi in checks:
                    if lo and val < lo - 1e-9:
                        pen += weight * (lo - val)
                        if name == "看護師" and (lo - val) <= total_gap + 1e-9:
                            continue  # 総人数の不足と同じ内容は重ねて表示しない
                        if issues is not None:
                            issues.append(Issue(level=self.lv_staffing, cat="staffing", day=self.days[d],
                                                msg=f"{cal.label(self.days[d])} {label}の{name}不足 {_fmt(val)}/{_fmt(lo)}人"))
                    if hi is not None and val > hi + 1e-9:
                        pen += HARD * (val - hi)
                        if issues is not None:
                            issues.append(Issue(level=self.lv_staffing, cat="staffing", day=self.days[d],
                                                msg=f"{cal.label(self.days[d])} {label}の{name}超過 {_fmt(val)}/上限{_fmt(hi)}人"))
                if key == 0 and mn and t > mn:
                    pen += W_BALANCE * (t - mn) ** 2
            else:
                n = code_n.get(key, 0)
                if mn and n < mn:
                    pen += HARD * (mn - n)
                    if issues is not None:
                        issues.append(Issue(level=self.lv_staffing, cat="staffing", day=self.days[d],
                                            msg=f"{cal.label(self.days[d])} 「{self.sym[key]}」不足 {n}/{_fmt(mn)}人"))
                if mx is not None and n > mx:
                    pen += HARD * (n - mx)
                    if issues is not None:
                        issues.append(Issue(level=self.lv_staffing, cat="staffing", day=self.days[d],
                                            msg=f"{cal.label(self.days[d])} 「{self.sym[key]}」超過 {n}/上限{_fmt(mx)}人"))
        for a, b, scope in self.pairs:
            ca, cb = grid[a][d], grid[b][d]
            if ca < 0 or cb < 0 or count[ca] <= 0 or count[cb] <= 0:
                continue
            # 同じ時間帯（日勤帯・準夜帯・夜勤帯）に2人とも入っていたら NG。夜勤だけなら準夜帯・夜勤帯のみ
            common = sorted(set(bands[ca]) & set(bands[cb]) & set((1, 2) if scope == "night" else (0, 1, 2)))
            if common:
                pen += W_PAIR * len(common)
                if issues is not None:
                    label = {0: "日勤帯", 1: "準夜帯", 2: "夜勤帯"}[common[0]]
                    issues.append(Issue(level="soft", cat="pair", day=self.days[d],
                                        msg=f"{cal.label(self.days[d])} {self.staff[a]['name']}と{self.staff[b]['name']}が同じ{label}"
                                            f"（{self.sym[ca]}・{self.sym[cb]}）"))
        return pen

    def staff_pen(self, s: int, issues: list | None = None) -> float:
        row = self.grid[s]
        D = self.D
        name = self.staff[s]["name"]
        work = self.work
        pen = 0.0
        # 公休数
        offs = 0
        for c in row:
            if c >= 0 and self.is_off[c]:
                offs += 1
        req = self.req_off[s]
        if req is not None and offs != req:
            pen += W_OFFDEV * abs(offs - req)
            if issues is not None:
                issues.append(Issue(level="estimate" if self.est_off[s] else "hard", cat="days_off", staff=name,
                                    msg=f"{name} 公休 {offs}日（必要 {req}日）"))
        # 回数上下限
        for key, lo, hi, c in self.limits[s]:
            if c is None:
                n = sum(1 for d in self.weekend_days if row[d] >= 0 and work[row[d]] > 0)
            else:
                n = sum(1 for x in row if x == c)
            if lo is not None and n < lo:
                pen += HARD * (lo - n)
                if issues is not None:
                    issues.append(Issue(level="estimate" if self.est_limit[s] else "hard", cat="limit", staff=name, msg=f"{name} {key} {n}回（下限 {lo}回）"))
            if hi is not None and n > hi:
                pen += HARD * (n - hi)
                if issues is not None:
                    issues.append(Issue(level="estimate" if self.est_limit[s] else "hard", cat="limit", staff=name, msg=f"{name} {key} {n}回（上限 {hi}回）"))
        # 連勤・禁止の並び・夜勤後の流れ・勤務可否
        maxc = self.maxc[s]
        run = self.prior_run[s]
        prev = self.prior_last[s]
        prev_run_start = -run
        locked = self.locked[s]
        forced = self.forced[s]
        allowed = self.allowed_set[s]
        for d in range(D):
            c = row[d]
            if c < 0:
                prev = None
                run = 0
                continue
            if work[c] > 0:
                if run == 0:
                    prev_run_start = d
                run += 1
            else:
                if run > maxc:
                    pen += self._run_pen(s, prev_run_start, d, run, maxc, issues)
                run = 0
            if prev is not None and (prev, c) in self.forbidden:
                if not forced[d]:
                    pen += HARD
                if issues is not None:
                    issues.append(Issue(level="info" if forced[d] else "hard", cat="forbidden", staff=name, day=self.days[d],
                                        msg=f"{name} {cal.label(self.days[d])} 禁止の並び「{self.sym[prev]}→{self.sym[c]}」" + ("（強制変更）" if forced[d] else "")))
            fl = self.follow[c]
            if fl:
                for k, f in enumerate(fl):
                    t = d + 1 + k
                    if t < D and row[t] != f:
                        if not (forced[t] or forced[d]):
                            pen += HARD
                        if issues is not None:
                            issues.append(Issue(level="info" if (forced[t] or forced[d]) else "hard", cat="sequence", staff=name, day=self.days[t],
                                                msg=f"{name} {cal.label(self.days[d])}「{self.sym[c]}」の後は「{self.sym[f]}」が必要（{cal.label(self.days[t])}が「{self.sym[row[t]] if row[t] >= 0 else '空'}」）"))
                        break
            if self.is_derived_kind[c]:
                pc = row[d - 1] if d > 0 else self.prior_last[s]
                if pc is None or pc < 0 or not self.follow[pc] or self.follow[pc][0] != c:
                    if self.root[s][d] != -2 and not forced[d]:
                        pen += HARD
                        if issues is not None:
                            issues.append(Issue(level="hard", cat="sequence", staff=name, day=self.days[d],
                                                msg=f"{name} {cal.label(self.days[d])}「{self.sym[c]}」の前日が夜勤ではありません"))
            if self.solver_kind[c] and c not in allowed[d] and not self.is_off[c]:
                if not forced[d]:
                    pen += HARD
                if issues is not None:
                    issues.append(Issue(level="info" if forced[d] else "hard", cat="availability", staff=name, day=self.days[d],
                                        msg=f"{name} {cal.label(self.days[d])}「{self.sym[c]}」は勤務できない設定" + ("（強制変更）" if forced[d] else "")))
            elif self.kind[c] != "absent" and len(allowed[d]) == 1 and self.ABSENT in allowed[d]:
                pen += HARD
                if issues is not None:
                    issues.append(Issue(level="hard", cat="availability", staff=name, day=self.days[d],
                                        msg=f"{name} {cal.label(self.days[d])} は在籍期間外です"))
            prev = c
        if run > maxc:
            pen += self._run_pen(s, prev_run_start, D, run, maxc, issues)
        # 絶対の「〜以外」
        for d, c in self.not_req[s]:
            if row[d] == c:
                pen += HARD
                if issues is not None:
                    issues.append(Issue(level="hard", cat="request", staff=name, day=self.days[d],
                                        msg=f"{name} {cal.label(self.days[d])}「{self.sym[c]}」以外の絶対希望に反しています"))
        # 希望
        for d, c, neg, w in self.soft_req[s]:
            x = row[d]
            if x < 0:
                continue
            if self.is_off[c]:
                met = self.is_rest[x]
            else:
                met = x == c
            if neg:
                met = not met
            if not met:
                pen += w
                if issues is not None:
                    lvl = "できれば" if w >= 800 else "可能なら"
                    want = ("「" + self.sym[c] + "」以外") if neg else "「" + self.sym[c] + "」"
                    issues.append(Issue(level="soft", cat="request", staff=name, day=self.days[d],
                                        msg=f"{name} {cal.label(self.days[d])} {want}希望（{lvl}）→「{self.sym[x]}」"))
        # 公平性
        nt = self.night_target[s]
        if nt is not None:
            n = 0
            for c in row:
                if c >= 0 and self.is_night[c]:
                    n += 1
            pen += W_FAIR_NIGHT * (n - nt) ** 2
        wt = self.weekend_target[s]
        if wt is not None:
            n = 0
            for d in self.weekend_days:
                c = row[d]
                if c >= 0 and work[c] > 0 and not self.is_derived_kind[c]:
                    n += 1
            pen += W_FAIR_WEEKEND * (n - wt) ** 2
        # 並びの好み
        rest = self.is_rest
        off_run = 0
        for d in range(D):
            c = row[d]
            if c < 0:
                continue
            pen += self.cost[c]
            if 0 < d < D - 1 and work[c] > 0 and not self.is_night[c] and not self.is_derived_kind[c]:
                a, b = row[d - 1], row[d + 1]
                if a >= 0 and b >= 0 and rest[a] and rest[b]:
                    pen += W_ISOLATED
            if rest[c]:
                off_run += 1
                if off_run > 3:
                    pen += W_LONG_OFF
            else:
                off_run = 0
        if self.base is not None:
            base = self.base[s]
            for d in range(D):
                b = base[d]
                if b is not None and row[d] != b and not locked[d]:
                    pen += W_CHANGE
        return pen

    def _run_pen(self, s, start, end, run, maxc, issues):
        """連勤超過。期間内の部分がすべて固定（前月からの続き等）なら避けられないので注意扱い。"""
        name = self.staff[s]["name"]
        lo = max(start, 0)
        unavoidable = start <= 0 and all(self.locked[s][t] for t in range(lo, min(end, self.D)))
        first = self.days[lo]
        if issues is not None:
            if start < 0 or (start == 0 and self.prior_run[s]):
                where = "前月末"
            else:
                where = cal.label(first)
            issues.append(Issue(level="info" if unavoidable else ("estimate" if self.est_consec[s] else "hard"),
                                cat="consecutive", staff=name, day=first,
                                msg=f"{name} {where}から{run}連勤（上限 {maxc}）" + ("：前月からの続きのため避けられません" if unavoidable else "")))
        return 0.0 if unavoidable else HARD * (run - maxc)

    # ------------------------------------------------------------------
    # 変更操作（夜勤→明け→休みのブロックを保ったまま変更）
    # ------------------------------------------------------------------
    def set_cell(self, s: int, d: int, c: int, undo: list) -> bool:
        if self.locked[s][d] or self.root[s][d] != -1:
            return False
        row = self.grid[s]
        old = row[d]
        if old == c:
            return False
        D = self.D
        new_chain = self.follow[c]
        # 新ブロックが置けるか先に確認
        for k, f in enumerate(new_chain):
            t = d + 1 + k
            if t >= D:
                break
            r = self.root[s][t]
            if self.locked[s][t]:
                if row[t] != f or r not in (-1, d):
                    return False
                continue
            if r not in (-1, d):
                return False
            if self.follow[row[t]] if row[t] >= 0 else False:
                return False
        # 旧ブロックを外す
        if old >= 0 and self.follow[old]:
            for k in range(len(self.follow[old])):
                t = d + 1 + k
                if t >= D:
                    break
                if self.root[s][t] == d and not self.locked[s][t]:
                    undo.append((s, t, row[t], self.root[s][t]))
                    # 明けは日勤に、夜勤後の休みは休みのまま → 公休数を変えずに夜勤を外せる
                    if self.work[row[t]] > 0:
                        day = next((x for x in self.primary_day if x in self.allowed_set[s][t]), None)
                        row[t] = day if day is not None else self.OFF
                    else:
                        row[t] = self.OFF
                    self.root[s][t] = -1
        undo.append((s, d, old, self.root[s][d]))
        row[d] = c
        for k, f in enumerate(new_chain):
            t = d + 1 + k
            if t >= D:
                break
            undo.append((s, t, row[t], self.root[s][t]))
            row[t] = f
            self.root[s][t] = d
        return True

    def revert(self, undo: list):
        for s, t, c, r in reversed(undo):
            self.grid[s][t] = c
            self.root[s][t] = r

    def swap_range(self, s1: int, s2: int, d: int, undo: list) -> bool:
        """同じ日（夜勤ブロックごと）を2人で入れ替える。人数配置は変わらない。"""
        D = self.D
        g1, g2 = self.grid[s1], self.grid[s2]
        if g1[d] == g2[d]:
            return False
        L = max(len(self.follow[g1[d]]) if g1[d] >= 0 else 0, len(self.follow[g2[d]]) if g2[d] >= 0 else 0)
        end = min(D - 1, d + L)
        for s, g in ((s1, g1), (s2, g2)):
            if self.root[s][d] != -1:
                return False
            for t in range(d, end + 1):
                if self.locked[s][t]:
                    return False
                r = self.root[s][t]
                if r != -1 and r < d:
                    return False
                c = g[t]
                if c >= 0 and self.follow[c] and t + len(self.follow[c]) > end and end < D - 1:
                    return False
        for t in range(d, end + 1):
            c1, c2 = g1[t], g2[t]
            if self.root[s1][t] == -1 and c2 >= 0 and self.solver_kind[c2] and c2 not in self.allowed_set[s1][t]:
                return False
            if self.root[s2][t] == -1 and c1 >= 0 and self.solver_kind[c1] and c1 not in self.allowed_set[s2][t]:
                return False
        for t in range(d, end + 1):
            undo.append((s1, t, g1[t], self.root[s1][t]))
            undo.append((s2, t, g2[t], self.root[s2][t]))
            g1[t], g2[t] = g2[t], g1[t]
            self.root[s1][t], self.root[s2][t] = self.root[s2][t], self.root[s1][t]
        return True

    def swap_days(self, s: int, d1: int, d2: int, undo: list) -> bool:
        """同じ職員の2日を入れ替える（夜勤ブロック以外）。公休数・回数は変わらない。"""
        g = self.grid[s]
        if d1 == d2 or g[d1] == g[d2]:
            return False
        for d in (d1, d2):
            if self.locked[s][d] or self.root[s][d] != -1 or (g[d] >= 0 and self.follow[g[d]]):
                return False
        if g[d2] >= 0 and self.solver_kind[g[d2]] and g[d2] not in self.allowed_set[s][d1]:
            return False
        if g[d1] >= 0 and self.solver_kind[g[d1]] and g[d1] not in self.allowed_set[s][d2]:
            return False
        undo.append((s, d1, g[d1], -1))
        undo.append((s, d2, g[d2], -1))
        g[d1], g[d2] = g[d2], g[d1]
        return True

    def _apply_delta(self, undo: list) -> float:
        days = {t for _, t, _, _ in undo}
        staff = {s for s, _, _, _ in undo}
        delta = 0.0
        self._saved = []
        for d in days:
            nv = self.day_pen(d)
            self._saved.append(("d", d, self.day_cache[d]))
            delta += nv - self.day_cache[d]
            self.day_cache[d] = nv
        for s in staff:
            nv = self.staff_pen(s)
            self._saved.append(("s", s, self.staff_cache[s]))
            delta += nv - self.staff_cache[s]
            self.staff_cache[s] = nv
        return delta

    def _restore_cache(self):
        for typ, i, val in self._saved:
            if typ == "d":
                self.day_cache[i] = val
            else:
                self.staff_cache[i] = val

    # ------------------------------------------------------------------
    # 初期解
    # ------------------------------------------------------------------
    def construct(self, rng: random.Random):
        S, D = self.S, self.D
        # 未固定セルを空にする
        for s in range(S):
            for d in range(D):
                if not self.locked[s][d]:
                    self.grid[s][d] = -1
                    if self.root[s][d] != -2:
                        self.root[s][d] = -1
        night_codes = [i for i in range(len(self.codes)) if self.is_night[i] and self.solver_kind[i]]
        nights = [sum(1 for c in self.grid[s] if c >= 0 and self.is_night[c]) for s in range(S)]
        # 1) 夜勤系（準夜帯・夜勤帯）の必要人数を埋める
        for d in range(D):
            for band in (2, 1):
                rule = next((r for r in self.day_rules[d] if r[0] == "band" and r[1] == band), None)
                if not rule:
                    continue
                need, leader_need = rule[2], rule[6]
                newc_max = rule[7]
                codes = [c for c in night_codes if band in self.bands[c]]
                if not codes:
                    continue
                for _ in range(40):
                    cov = sum(self.count[self.grid[s][d]] for s in range(S)
                              if self.grid[s][d] >= 0 and band in self.bands[self.grid[s][d]])
                    if cov >= need - 1e-9:
                        break
                    leaders = sum(1 for s in range(S) if self.grid[s][d] >= 0 and band in self.bands[self.grid[s][d]]
                                  and self.night_leader[s])
                    newcs = sum(1 for s in range(S) if self.grid[s][d] >= 0 and band in self.bands[self.grid[s][d]]
                                and self.newcomer[s])
                    best = None
                    for s in range(S):
                        if self.grid[s][d] != -1:
                            continue
                        for c in codes:
                            if c not in self.allowed_set[s][d]:
                                continue
                            ok = True
                            for k, f in enumerate(self.follow[c]):
                                t = d + 1 + k
                                if t < D and self.grid[s][t] != -1 and self.grid[s][t] != f:
                                    ok = False
                            prev = self.grid[s][d - 1] if d > 0 else self.prior_last[s]
                            if prev is not None and prev >= 0 and (prev, c) in self.forbidden:
                                ok = False
                            hi = next((l[2] for l in self.limits[s] if l[3] == c), None)
                            if hi is not None and nights[s] >= hi:
                                ok = False
                            if not ok:
                                continue
                            target = self.night_target[s] or 0
                            score = nights[s] - target + rng.random() * 0.5
                            if leaders < leader_need:
                                score -= 5 if self.night_leader[s] else 0
                            if newc_max is not None and newcs >= newc_max and self.newcomer[s]:
                                score += 10
                            if best is None or score < best[0]:
                                best = (score, s, c)
                    if best is None:
                        break
                    _, s, c = best
                    self.grid[s][d] = c
                    for k, f in enumerate(self.follow[c]):
                        t = d + 1 + k
                        if t < D:
                            self.grid[s][t] = f
                            self.root[s][t] = d
                    nights[s] += 1
        # 2) 残りを日勤で埋める
        for s in range(S):
            for d in range(D):
                if self.grid[s][d] != -1:
                    continue
                opts = self.allowed[s][d]
                day = next((c for c in self.primary_day if c in self.allowed_set[s][d]), None)
                self.grid[s][d] = day if day is not None else (self.OFF if self.OFF in opts else opts[0])
        # 3) 公休を必要数まで、人数に余裕のある日へ
        def day_surplus(d):
            rule = next((r for r in self.day_rules[d] if r[0] == "band" and r[1] == 0), None)
            mn = rule[2] if rule else 0
            cov = sum(self.count[self.grid[x][d]] for x in range(S) if 0 in self.bands[self.grid[x][d]])
            return cov - mn

        surplus = [day_surplus(d) for d in range(D)]
        order = list(range(S))
        changed = True
        while changed:
            changed = False
            rng.shuffle(order)
            for s in order:
                row = self.grid[s]
                offs = sum(1 for c in row if self.is_off[c])
                if self.req_off[s] is None or offs >= self.req_off[s]:
                    continue
                cands = [d for d in range(D) if not self.locked[s][d] and self.root[s][d] == -1
                         and row[d] >= 0 and self.work[row[d]] > 0 and not self.follow[row[d]]]
                if not cands:
                    continue

                def score(d):
                    run_left = 0
                    t = d - 1
                    while t >= 0 and self.work[row[t]] > 0:
                        run_left += 1
                        t -= 1
                    run_right = 0
                    t = d + 1
                    while t < D and self.work[row[t]] > 0:
                        run_right += 1
                        t += 1
                    return surplus[d] * 2 + min(run_left, run_right) + rng.random()

                d = max(cands, key=score)
                surplus[d] -= self.count[row[d]] if 0 in self.bands[row[d]] else 0
                row[d] = self.OFF
                changed = True
        self._rebuild_roots()
        self.total = self.full_eval()

    # ------------------------------------------------------------------
    # 焼きなまし
    # ------------------------------------------------------------------
    def anneal(self, seconds: float, rng: random.Random, t0: float = 3000.0, t1: float = 1.0) -> dict:
        free = [(s, d) for s in range(self.S) for d in range(self.D) if not self.locked[s][d]]
        if not free or self.S == 0:
            return {"iterations": 0}
        best_total = self.total
        best_grid = [row[:] for row in self.grid]
        best_root = [row[:] for row in self.root]
        start = time.time()
        it = 0
        T = t0
        accepted = 0
        multi = [s for s in range(self.S)]
        while True:
            it += 1
            if (it & 255) == 0:
                el = time.time() - start
                if el >= seconds:
                    break
                T = t0 * (t1 / t0) ** (el / seconds)
            undo: list = []
            r = rng.random()
            if r < 0.35:
                s, d = free[rng.randrange(len(free))]
                opts = self.allowed[s][d]
                if len(opts) < 2:
                    continue
                ok = self.set_cell(s, d, opts[rng.randrange(len(opts))], undo)
            elif r < 0.7:
                s1, d = free[rng.randrange(len(free))]
                s2 = multi[rng.randrange(self.S)]
                if s1 == s2:
                    continue
                ok = self.swap_range(s1, s2, d, undo)
            else:
                s, d1 = free[rng.randrange(len(free))]
                d2 = rng.randrange(self.D)
                ok = self.swap_days(s, d1, d2, undo)
            if not ok:
                if undo:
                    self.revert(undo)
                continue
            delta = self._apply_delta(undo)
            if delta <= 0 or rng.random() < math.exp(-delta / T):
                self.total += delta
                accepted += 1
                if self.total < best_total - 1e-9:
                    best_total = self.total
                    best_grid = [row[:] for row in self.grid]
                    best_root = [row[:] for row in self.root]
            else:
                self.revert(undo)
                self._restore_cache()
        self.grid = best_grid
        self.root = best_root
        self.total = self.full_eval()
        return {"iterations": it, "accepted": accepted, "seconds": round(time.time() - start, 1)}

    # ------------------------------------------------------------------
    # 人手の見積もり（成立しない設定を早めに説明するため）
    # ------------------------------------------------------------------
    def capacity(self) -> dict:
        supply = 0
        nurse_supply = 0
        for s in range(self.S):
            workable = sum(1 for d in range(self.D) if any(self.work[c] > 0 for c in self.allowed[s][d]))
            fixed_rest = sum(1 for d in range(self.D) if self.locked[s][d] and self.grid[s][d] >= 0
                             and self.work[self.grid[s][d]] == 0 and not self.is_off[self.grid[s][d]])
            off = self.req_off[s] or 0
            cap = max(0, min(workable, self.D - off - fixed_rest))
            supply += cap
            if self.nurse[s]:
                nurse_supply += cap
        night_codes = [i for i in range(len(self.codes)) if self.is_night[i] and self.solver_kind[i]]
        two_shift = night_codes and all(len(self.bands[c]) == 2 for c in night_codes)
        per_night = 1
        if night_codes:
            c = night_codes[0]
            per_night = 1 + sum(1 for f in self.follow[c] if self.work[f] > 0)
        demand = 0.0
        nurse_demand = 0.0
        detail = {"day": 0.0, "night": 0.0}
        for d in range(self.D):
            for rule in self.day_rules[d]:
                if rule[0] != "band":
                    continue
                total, nurse = rule[2], max(rule[4], 0)
                if rule[1] == 0:
                    demand += total
                    nurse_demand += nurse
                    detail["day"] += total
                elif two_shift:
                    if rule[1] == 2 or not any(r[0] == "band" and r[1] == 2 for r in self.day_rules[d]):
                        demand += total * per_night
                        nurse_demand += nurse * per_night
                        detail["night"] += total * per_night
                else:
                    demand += total
                    nurse_demand += nurse
                    detail["night"] += total
        return {"supply": supply, "demand": round(demand), "day": round(detail["day"]),
                "night": round(detail["night"]), "short": round(demand - supply),
                "nurseSupply": nurse_supply, "nurseDemand": round(nurse_demand),
                "nurseShort": round(nurse_demand - nurse_supply)}

    # ------------------------------------------------------------------
    # 出力
    # ------------------------------------------------------------------
    def schedule_dict(self) -> dict:
        out = {}
        for s, st in enumerate(self.staff):
            out[st["name"]] = [self.sym[c] if c >= 0 else "" for c in self.grid[s]]
        return out

    def issues(self) -> list[Issue]:
        result: list[Issue] = []
        for d in range(self.D):
            self.day_pen(d, result)
        for s in range(self.S):
            self.staff_pen(s, result)
        for text in self.conflicts:
            result.append(Issue(level="hard", cat="conflict", msg=text))
        return result

    def stats(self) -> dict:
        """職員ごとの集計（HTML・Excelの集計列に使う）。"""
        out = {}
        for s, st in enumerate(self.staff):
            row = self.grid[s]
            counts: dict[str, int] = {}
            for c in row:
                if c >= 0:
                    counts[self.sym[c]] = counts.get(self.sym[c], 0) + 1
            out[st["name"]] = {
                "off": sum(1 for c in row if c >= 0 and self.is_off[c]),
                "offTarget": self.req_off[s],
                "night": sum(1 for c in row if c >= 0 and self.is_night[c]),
                "weekend": sum(1 for d in self.weekend_days if row[d] >= 0 and self.work[row[d]] > 0 and not self.is_derived_kind[row[d]]),
                "workDays": round(sum(self.work[c] for c in row if c >= 0), 1),
                "counts": counts,
            }
        return out


def _num(value) -> float:
    return float(value) if value not in (None, "") else 0.0


def _numn(value):
    return None if value in (None, "") else float(value)


def _fmt(value: float) -> str:
    return str(int(value)) if abs(value - round(value)) < 1e-9 else f"{value:.1f}"


def solve(state: dict, seconds: float = 15.0, seed: int = 1, keep: bool = False) -> tuple[dict, Engine, dict]:
    """勤務表を生成する。keep=True なら現在の勤務表をなるべく保ったまま調整する。"""
    rng = random.Random(seed)
    base = state.get("schedule") if keep else None
    eng = Engine(state, base_schedule=base, load_schedule=keep)
    if not keep or not state.get("schedule"):
        eng.construct(rng)
    else:
        # 欠けたセルを埋める
        for s in range(eng.S):
            for d in range(eng.D):
                if eng.grid[s][d] < 0:
                    opts = eng.allowed[s][d]
                    eng.grid[s][d] = eng.OFF if eng.OFF in opts else opts[0]
        eng._rebuild_roots()
        eng.total = eng.full_eval()
    info = eng.anneal(seconds, rng, t0=3000.0 if not keep else 120.0)
    return eng.schedule_dict(), eng, info
