"""勤務表を「ルールを必ず守る」かたちで作る（混合整数計画・scipy の HiGHS を使う）。

- 必須ルール（配置人数・リーダー/看護師/介護職の人数・公休数・回数上下限・連勤・禁止の並び・
  夜勤→明け→休み・勤務できない日・固定セル）はすべて「破れない制約」にする。
- 希望・組み合わせNG・公平性・並びの好み・前回案からの変更量は目的関数（なるべく）にする。
- 成立しないときは表を作らない。必須ルールに「はみ出し」を許したモデルを解き、
  最低でも何をどれだけ破らないと作れないかを示す（kinmuhyojev の IIS 診断に相当）。
- 解けた表は Engine のチェックで必ず再検証し、違反が1つでもあれば出力しない。
"""

from __future__ import annotations

import time
from collections import OrderedDict

from .engine import (
    HARD,
    W_BALANCE,
    W_CHANGE,
    W_FAIR_NIGHT,
    W_FAIR_WEEKEND,
    W_ISOLATED,
    W_LONG_OFF,
    W_PAIR,
    Engine,
)

W_EST = 100000.0  # 推定設定からのはみ出し 1人日あたり（希望などより十分大きく）
PAIR_BANDS = {"night": (1, 2), "all": (0, 1, 2)}
BAND_LABEL = {0: "日勤帯", 1: "準夜帯", 2: "夜勤帯"}


class SolverUnavailable(RuntimeError):
    pass


def _scipy():
    try:
        import numpy as np  # type: ignore
        from scipy.optimize import Bounds, LinearConstraint, milp  # type: ignore
        from scipy.sparse import coo_array  # type: ignore
    except ImportError as exc:  # pragma: no cover - 環境依存
        raise SolverUnavailable(
            "この環境には scipy（数理最適化の部品）がないため、ルールを必ず守る勤務表を作れません。\n"
            "→ `pip install scipy` を実行してから、もう一度 generate してください。"
        ) from exc
    return np, Bounds, LinearConstraint, milp, coo_array


class _Model:
    def __init__(self):
        self.lb: list[float] = []
        self.ub: list[float] = []
        self.cost: list[float] = []
        self.integer: list[int] = []
        self.rows: list[tuple[list[tuple[int, float]], float, float]] = []

    def var(self, lb=0.0, ub=1.0, cost=0.0, integer=True) -> int:
        self.lb.append(lb)
        self.ub.append(ub)
        self.cost.append(cost)
        self.integer.append(1 if integer else 0)
        return len(self.lb) - 1

    def con(self, terms, lb, ub):
        merged: dict[int, float] = {}
        for j, a in terms:
            merged[j] = merged.get(j, 0.0) + a
        terms = [(j, a) for j, a in merged.items() if a != 0]
        if not terms:
            if lb <= 1e-9 and ub >= -1e-9:
                return
            # 変数が1つもないのに満たせない条件（例: 全日固定なのに公休が必要）→ 成立しないことを明示する
            terms = [(self.var(0.0, 0.0), 1.0)]
        self.rows.append((terms, lb, ub))


INF = float("inf")


class Builder:
    """Engine が持つ前処理結果（候補記号・固定・必要人数など）から MILP を組み立てる。"""

    def __init__(self, eng: Engine, elastic: bool = False, seed: int = 1, objective: bool = True,
                 relax_estimated: bool = False):
        self.e = eng
        self.elastic = elastic
        self.relax_estimated = relax_estimated
        self.seed = seed
        self.objective = objective
        self.m = _Model()
        self.x: dict[tuple[int, int, int], int] = {}
        self.slacks: list[tuple[int, str, tuple]] = []  # (変数, 種類, 詳細)
        self.impossible: list[str] = []
        self._build()

    # ---------------- 変数 ----------------
    def _candidates(self):
        e = self.e
        S, D = e.S, e.D
        cand = [[set() for _ in range(D)] for _ in range(S)]
        for s in range(S):
            for d in range(D):
                if e.locked[s][d]:
                    cand[s][d] = {e.grid[s][d]}
                else:
                    cand[s][d] = set(e.allowed[s][d])
        # 夜勤の後に続く記号（明け・休み）を置ける場所に足す
        changed = True
        while changed:
            changed = False
            for s in range(S):
                for d in range(D):
                    if e.locked[s][d]:
                        continue
                    for c in list(cand[s][d]):
                        for k, f in enumerate(e.follow[c]):
                            t = d + 1 + k
                            if t >= D or e.locked[s][t] or f in cand[s][t]:
                                continue
                            only_absent = len(e.allowed[s][t]) == 1 and e.ABSENT in e.allowed[s][t]
                            if only_absent:
                                continue
                            cand[s][t].add(f)
                            changed = True
        return cand

    def _build(self):
        e, m = self.e, self.m
        S, D = e.S, e.D
        cand = self._candidates()
        for s in range(S):
            for d in range(D):
                for c in sorted(cand[s][d]):
                    fixed = e.locked[s][d]
                    self.x[(s, d, c)] = m.var(1.0 if fixed else 0.0, 1.0)
        self.cand = cand
        # 1日1記号
        for s in range(S):
            for d in range(D):
                m.con([(self.x[(s, d, c)], 1.0) for c in cand[s][d]], 1.0, 1.0)
        self._chains()
        self._forbidden()
        self._consecutive()
        self._days_off_and_limits()
        self._staffing()
        if not self.elastic and self.objective:
            self._objective()

    def X(self, s, d, codes):
        return [(self.x[(s, d, c)], 1.0) for c in codes if (s, d, c) in self.x]

    def _soft_con(self, terms, lb, ub, kind, detail, weight=1.0, est=False):
        """必須ルール。elastic のときは、はみ出し量（スラック）を許して最小化する。
        relax_estimated のときは、前月から推定しただけの設定（est）だけ、大きな罰つきではみ出しを許す。"""
        if self.relax_estimated and est and not self.elastic:
            # 推定設定からのはみ出し: 夜勤系の人数不足は重く、同じ日に不足が集中しないよう段階的に重くする
            w = W_EST * (3.0 if kind == "staffing" and detail[1] in (1, 2) else 1.0)
            for side, sign, ok in (("under", 1.0, lb > -INF), ("over", -1.0, ub < INF)):
                if not ok:
                    continue
                for k, mult in enumerate((1.0, 3.0, 6.0)):
                    sv = self.m.var(0.0, 1.0 if k < 2 else INF, w * mult, integer=False)
                    self.slacks.append((sv, kind, detail + (side,)))
                    terms = terms + [(sv, sign)]
            self.m.con(terms, lb, ub)
            return
        if self.elastic:
            if lb > -INF:
                sl = self.m.var(0.0, INF, weight, integer=False)
                self.slacks.append((sl, kind, detail + ("under",)))
                terms = terms + [(sl, 1.0)]
            if ub < INF:
                sh = self.m.var(0.0, INF, weight, integer=False)
                self.slacks.append((sh, kind, detail + ("over",)))
                terms = terms + [(sh, -1.0)]
        self.m.con(terms, lb, ub)

    # ---------------- 必須ルール ----------------
    def _chains(self):
        e, m = self.e, self.m
        S, D = e.S, e.D
        parents: dict[tuple[int, int, int], list[int]] = {}
        for s in range(S):
            for d in range(D):
                for c in self.cand[s][d]:
                    if not e.follow[c]:
                        continue
                    if e.locked[s][d]:
                        continue  # 固定セルの続きは Engine が固定済み（衝突は conflicts に出る）
                    xv = self.x[(s, d, c)]
                    for k, f in enumerate(e.follow[c]):
                        t = d + 1 + k
                        if t >= D:
                            break
                        if e.forced[s][t]:
                            continue
                        key = (s, t, f)
                        if key not in self.x:
                            m.ub[xv] = 0.0  # 続きを置けない日には夜勤を入れられない
                            break
                        m.con([(self.x[key], 1.0), (xv, -1.0)], 0.0, INF)
                        parents.setdefault(key, []).append(xv)
        # 明けなど「前日の夜勤からしか生まれない記号」
        for s in range(S):
            for d in range(D):
                if e.locked[s][d]:
                    continue
                for c in self.cand[s][d]:
                    if not e.is_derived_kind[c]:
                        continue
                    xv = self.x[(s, d, c)]
                    par = parents.get((s, d, c), [])
                    m.con([(xv, 1.0)] + [(p, -1.0) for p in par], -INF, 0.0)

    def _forbidden(self):
        e = self.e
        for s in range(e.S):
            for d in range(e.D):
                if e.forced[s][d]:
                    continue
                for (a, b) in e.forbidden:
                    if (s, d, b) not in self.x:
                        continue
                    if d == 0:
                        if e.prior_last[s] == a:
                            self._soft_con([(self.x[(s, 0, b)], 1.0)], -INF, 0.0, "forbidden", (s, d, a, b))
                        continue
                    if (s, d - 1, a) in self.x:
                        if e.locked[s][d] and e.locked[s][d - 1]:
                            continue  # 両方固定（Engine のチェックで表示）
                        self._soft_con([(self.x[(s, d - 1, a)], 1.0), (self.x[(s, d, b)], 1.0)], -INF, 1.0,
                                       "forbidden", (s, d, a, b))

    def _work_terms(self, s, d):
        e = self.e
        return [(self.x[(s, d, c)], 1.0) for c in self.cand[s][d] if e.work[c] > 0]

    def _consecutive(self):
        e = self.e
        D = e.D
        for s in range(e.S):
            maxc = e.maxc[s]
            pr = e.prior_run[s]
            for i in range(-pr, D - maxc):
                window = range(i, i + maxc + 1)
                const = sum(1 for t in window if t < 0)
                days = [t for t in window if 0 <= t < D]
                if const and all(e.locked[s][t] and e.work[e.grid[s][t]] > 0 for t in days):
                    continue  # 前月からの続きで避けられない
                if all(e.locked[s][t] for t in days):
                    continue  # すべて固定（Engine のチェックで表示）
                terms = []
                for t in days:
                    terms += self._work_terms(s, t)
                self._soft_con(terms, -INF, maxc - const, "consecutive", (s, max(i, 0)), est=e.est_consec[s])

    def _days_off_and_limits(self):
        e = self.e
        for s in range(e.S):
            req = e.req_off[s]
            if req is not None:
                terms = []
                for d in range(e.D):
                    terms += self.X(s, d, [e.OFF])
                self._soft_con(terms, req, req, "days_off", (s,), est=e.est_off[s])
            for key, lo, hi, c in e.limits[s]:
                terms = []
                if c is None:
                    for d in e.weekend_days:
                        terms += self._work_terms(s, d)
                else:
                    for d in range(e.D):
                        terms += self.X(s, d, [c])
                self._soft_con(terms, lo if lo is not None else -INF, hi if hi is not None else INF,
                               "limit", (s, key), est=e.est_limit[s])

    def band_terms(self, d, band, who=None, leader=False, newcomer=False):
        e = self.e
        terms = []
        for s in range(e.S):
            if who == "nurse" and not e.nurse[s]:
                continue
            if who == "care" and not e.care[s]:
                continue
            if leader and not (e.day_leader[s] if band == 0 else e.night_leader[s]):
                continue
            if newcomer and not e.newcomer[s]:
                continue
            for c in self.cand[s][d]:
                w = e.count[c]
                if w <= 0 or band not in e.bands[c]:
                    continue
                if (leader or newcomer) and w < 1:
                    continue
                terms.append((self.x[(s, d, c)], 1.0 if (leader or newcomer) else w))
        return terms

    def _staffing(self):
        e = self.e
        self.day_min = {}
        for d in range(e.D):
            for rule in e.day_rules[d]:
                typ, key, mn, mx, nmin, cmin, lmin, nwmax, _ = rule
                if typ == "band":
                    self._soft_con(self.band_terms(d, key), mn or -INF, mx if mx is not None else INF,
                                   "staffing", (d, key, "人数"), est=e.est_staffing)
                    if key == 0 and mn:
                        self.day_min[d] = mn
                    if nmin:
                        self._soft_con(self.band_terms(d, key, "nurse"), nmin, INF, "staffing", (d, key, "看護師"), est=e.est_staffing)
                    if cmin:
                        self._soft_con(self.band_terms(d, key, "care"), cmin, INF, "staffing", (d, key, "介護職"), est=e.est_staffing)
                    if lmin:
                        self._soft_con(self.band_terms(d, key, leader=True), lmin, INF, "staffing", (d, key, "リーダー"), est=e.est_staffing)
                    if nwmax is not None:
                        self._soft_con(self.band_terms(d, key, newcomer=True), -INF, nwmax, "staffing", (d, key, "新人"), est=e.est_staffing)
                else:
                    terms = []
                    for s in range(e.S):
                        terms += self.X(s, d, [key])
                    self._soft_con(terms, mn or -INF, mx if mx is not None else INF, "staffing",
                                   (d, ("code", key), "人数"), est=e.est_staffing)

    # ---------------- なるべく（目的関数） ----------------
    def _piecewise(self, terms, target, weight, segs=3):
        """|Σterms - target| を凸な区分線形（重み 1,3,5…倍）で罰する（Engine の二乗に近い形）。"""
        m = self.m
        pos = [m.var(0.0, 1.0 if k < segs - 1 else INF, weight * (2 * k + 1), integer=False) for k in range(segs)]
        neg = [m.var(0.0, 1.0 if k < segs - 1 else INF, weight * (2 * k + 1), integer=False) for k in range(segs)]
        m.con(terms + [(p, -1.0) for p in pos] + [(n, 1.0) for n in neg], target, target)

    def _objective(self):
        e, m = self.e, self.m
        S, D = e.S, e.D
        # 記号ごとのコスト（早出・遅出などはなるべく少なく）
        for (s, d, c), j in self.x.items():
            if not e.locked[s][d]:
                m.cost[j] += e.cost[c]
        # 希望
        for s in range(S):
            for d, c, neg, w in e.soft_req[s]:
                if e.is_off[c]:
                    met = [self.x[(s, d, cc)] for cc in self.cand[s][d] if e.is_rest[cc]]
                else:
                    met = [self.x[(s, d, c)]] if (s, d, c) in self.x else []
                for j in met:
                    m.cost[j] += w if neg else -w
        # 組み合わせNG（同じ時間帯）
        for a, b, scope in e.pairs:
            for d in range(D):
                for band in PAIR_BANDS.get(scope, (1, 2)):
                    ta = [(self.x[(a, d, c)], 1.0) for c in self.cand[a][d] if e.count[c] > 0 and band in e.bands[c]]
                    tb = [(self.x[(b, d, c)], 1.0) for c in self.cand[b][d] if e.count[c] > 0 and band in e.bands[c]]
                    if not ta or not tb:
                        continue
                    y = m.var(0.0, 1.0, W_PAIR, integer=False)
                    m.con(ta + tb + [(y, -1.0)], -INF, 1.0)
        # 夜勤・土日の回数の公平さ
        for s in range(S):
            nt = e.night_target[s]
            if nt is not None:
                terms = []
                for d in range(D):
                    terms += [(self.x[(s, d, c)], 1.0) for c in self.cand[s][d] if e.is_night[c]]
                if terms:
                    self._piecewise(terms, nt, W_FAIR_NIGHT)
            wt = e.weekend_target[s]
            if wt is not None:
                terms = []
                for d in e.weekend_days:
                    terms += [(self.x[(s, d, c)], 1.0) for c in self.cand[s][d]
                              if e.work[c] > 0 and not e.is_derived_kind[c]]
                if terms:
                    self._piecewise(terms, wt, W_FAIR_WEEKEND)
        # 日勤帯の人数の偏り（必要人数を超えた分）
        for d, mn in self.day_min.items():
            terms = self.band_terms(d, 0)
            ex = [m.var(0.0, 1.0 if k < 3 else INF, W_BALANCE * (2 * k + 1), integer=False) for k in range(4)]
            m.con(terms + [(v, -1.0) for v in ex], -INF, mn)
        # 飛び石勤務・長い連休
        for s in range(S):
            rest = [[(self.x[(s, d, c)], 1.0) for c in self.cand[s][d] if e.is_rest[c]] for d in range(D)]
            for d in range(1, D - 1):
                wd = [(self.x[(s, d, c)], 1.0) for c in self.cand[s][d]
                      if e.work[c] > 0 and not e.is_night[c] and not e.is_derived_kind[c]]
                if wd and rest[d - 1] and rest[d + 1]:
                    z = m.var(0.0, 1.0, W_ISOLATED, integer=False)
                    m.con(wd + rest[d - 1] + rest[d + 1] + [(z, -1.0)], -INF, 2.0)
            for d in range(3, D):
                if all(rest[t] for t in range(d - 3, d + 1)):
                    z = m.var(0.0, 1.0, W_LONG_OFF, integer=False)
                    m.con(rest[d - 3] + rest[d - 2] + rest[d - 1] + rest[d] + [(z, -1.0)], -INF, 3.0)
        # 別案（seed 2 以降）: 小さなゆらぎを足して、同じくらい良い別の並びを選ばせる
        if self.seed and self.seed != 1:
            import random

            rng = random.Random(self.seed)
            for (s, d, c), j in self.x.items():
                if not e.locked[s][d]:
                    m.cost[j] += rng.uniform(0.0, 30.0)
        # 前回案からの変更量（--keep）
        if e.base is not None:
            for s in range(S):
                for d in range(D):
                    b = e.base[s][d]
                    if b is not None and not e.locked[s][d] and (s, d, b) in self.x:
                        m.cost[self.x[(s, d, b)]] -= W_CHANGE

    # ---------------- 解く ----------------
    def solve(self, seconds: float):
        np, Bounds, LinearConstraint, milp, coo_array = _scipy()
        m = self.m
        n = len(m.lb)
        r_i, c_i, v_i, lo, hi = [], [], [], [], []
        for r, (terms, lb, ub) in enumerate(m.rows):
            for j, a in terms:
                r_i.append(r)
                c_i.append(j)
                v_i.append(a)
            lo.append(lb)
            hi.append(ub)
        A = coo_array((v_i, (r_i, c_i)), shape=(len(m.rows), n)).tocsr()
        res = milp(
            c=np.array(m.cost, dtype=float),
            integrality=np.array(m.integer),
            bounds=Bounds(np.array(m.lb, dtype=float), np.array(m.ub, dtype=float)),
            constraints=[LinearConstraint(A, np.array(lo, dtype=float), np.array(hi, dtype=float))],
            options={"time_limit": float(seconds), "disp": False, "mip_rel_gap": 0.01},
        )
        return res

    def grid_from(self, xvals):
        e = self.e
        grid = [[-1] * e.D for _ in range(e.S)]
        for (s, d, c), j in self.x.items():
            if xvals[j] > 0.5:
                grid[s][d] = c
        return grid


def _load_grid(eng: Engine, grid):
    for s in range(eng.S):
        for d in range(eng.D):
            if grid[s][d] >= 0:
                eng.grid[s][d] = grid[s][d]
    eng._rebuild_roots()
    eng.total = eng.full_eval()


def solve_strict(state: dict, seconds: float = 60.0, keep: bool = False, seed: int = 1) -> dict:
    """ルールを必ず守る勤務表を作る。

    戻り値 status:
      ok         … 必須ルールをすべて満たす表（schedule）
      ok_estimated … 確定したルールはすべて満たすが、前月から推定しただけの設定（要確認）と合わない所がある表
                     （estimate に一覧）。推定設定を確認してもらう前提で出す
      infeasible … 必須ルールを満たす表は存在しない（problems に最低限破る必要があるもの）
      timeout    … 時間内に見つからなかった（不可能とは限らない）
      error      … 検証で違反が見つかった等（表は出さない）
    """
    t0 = time.time()
    base = state.get("schedule") if keep else None
    eng = Engine(state, base_schedule=base, load_schedule=keep)
    if eng.conflicts:
        return {"status": "infeasible", "engine": eng, "seconds": 0.0,
                "problems": OrderedDict([("固定した予定どうしの衝突", list(eng.conflicts))]),
                "note": "固定した予定（確定予定・絶対希望・手で固定したセル・前月からの続き）どうしが矛盾しています。"}
    b = Builder(eng, seed=seed)
    res = b.solve(seconds)
    elapsed = time.time() - t0

    def accept(eng, b, res, status):
        _load_grid(eng, b.grid_from(res.x))
        issues = eng.issues()
        hard = [i for i in issues if i["level"] == "hard"]
        if hard:
            return {"status": "error", "engine": eng, "seconds": round(time.time() - t0, 1),
                    "problems": OrderedDict([("内部チェックで見つかった違反", [i["msg"] for i in hard])]),
                    "note": "計算結果を確認したところルール違反が見つかったため、勤務表は出力しません（不具合の可能性）。"}
        est = [i["msg"] for i in issues if i["level"] == "estimate"]
        return {"status": "ok_estimated" if est else "ok", "engine": eng, "schedule": eng.schedule_dict(),
                "seconds": round(time.time() - t0, 1), "optimal": res.status == 0, "estimate": est}

    if res.x is not None and res.status in (0, 1):
        return accept(eng, b, res, "ok")
    has_est = eng.est_staffing or any(eng.est_off) or any(eng.est_limit) or any(eng.est_consec)
    if res.status == 2 and has_est:
        # 前月から推定しただけの設定は、合わせられなくてもよい（要確認として示す）。確定したルールは守る
        eng2 = Engine(state, base_schedule=base, load_schedule=keep)
        b2 = Builder(eng2, seed=seed, relax_estimated=True)
        res2 = b2.solve(max(10.0, seconds - (time.time() - t0)))
        if res2.x is not None and res2.status in (0, 1):
            return accept(eng2, b2, res2, "ok_estimated")
    if res.status == 2:
        problems, note, near = explain(state, keep, max(10.0, seconds / 2))
        return {"status": "infeasible", "engine": eng, "near": near, "seconds": round(time.time() - t0, 1),
                "problems": problems, "note": note}
    return {"status": "timeout", "engine": eng, "seconds": round(elapsed, 1), "problems": OrderedDict(),
            "note": f"{int(seconds)}秒以内にルールをすべて満たす勤務表を見つけられませんでした（不可能とは限りません）。"
                    "`--seconds 120` などで時間を延ばして、もう一度試してください。"}


def explain(state: dict, keep: bool, seconds: float):
    """必須ルールに「はみ出し」を許したモデルで、最低限どのルールをどれだけ破る必要があるかを調べる。"""
    eng = Engine(state, base_schedule=None, load_schedule=keep)
    b = Builder(eng, elastic=True)
    res = b.solve(seconds)
    if res.x is None:
        return (OrderedDict([("動かせない条件どうしの衝突", [
            "固定したセル・勤務できない日・夜勤→明けの並びなど、動かせない条件だけで矛盾しています。"])]),
                "動かせない条件どうしが矛盾しているため、勤務表を作れません。", None)
    _load_grid(eng, b.grid_from(res.x))
    groups: OrderedDict[str, list[str]] = OrderedDict()
    labels = {"staffing": "配置人数", "days_off": "公休数", "limit": "回数の上下限", "consecutive": "連勤の上限",
              "forbidden": "禁止の並び", "sequence": "夜勤の流れ", "availability": "勤務できない日",
              "request": "絶対希望", "conflict": "固定の衝突"}
    total = 0
    for i in eng.issues():
        if i["level"] != "hard":
            continue
        total += 1
        groups.setdefault(labels.get(i["cat"], i["cat"]), []).append(i["msg"])
    note = (f"必須ルールをすべて満たす勤務表は存在しません（計算で確認しました）。"
            f"いちばん近い案でも、次の{total}か所でルールを破る必要があります。")
    return groups, note, eng


def bottlenecks(eng: Engine) -> list[str]:
    """リーダー・介護職・看護師など、人数の条件が「その条件を満たせる人」の数で足りるかの目安。"""
    out = []
    D = eng.D
    for band in (0, 1, 2):
        for label, pick in (("リーダー", "leader"), ("介護職", "care"), ("看護師", "nurse")):
            need = 0
            for d in range(D):
                for r in eng.day_rules[d]:
                    if r[0] == "band" and r[1] == band:
                        need += {"leader": r[6], "care": r[5], "nurse": r[4]}[pick]
            if not need:
                continue
            cap = 0
            names = []
            for s in range(eng.S):
                ok = {"leader": eng.day_leader[s] if band == 0 else eng.night_leader[s],
                      "care": eng.care[s], "nurse": eng.nurse[s]}[pick]
                if not ok:
                    continue
                codes = [c for c in range(len(eng.codes)) if eng.solver_kind[c] and band in eng.bands[c]
                         and eng.count[c] >= 1]
                days = sum(1 for d in range(D) if any(c in eng.allowed_set[s][d] for c in codes)
                           or (eng.locked[s][d] and eng.grid[s][d] in codes))
                days = min(days, D - (eng.req_off[s] or 0))
                for key, lo, hi, c in eng.limits[s]:
                    if c is not None and c in codes and hi is not None and all(
                            cc == c for cc in codes if any(cc in eng.allowed_set[s][d] for d in range(D))):
                        days = min(days, int(hi))
                if days:
                    names.append(eng.staff[s]["name"])
                cap += days
            if cap < need:
                who = "、".join(names) if names else "なし"
                out.append(f"{BAND_LABEL[band]}の{label}: 月に延べ{int(need)}回必要ですが、できる人（{who}）が"
                           f"入れるのは最大でも延べ{cap}回 → {int(need) - cap}回足りません")
    return out


def feasible(state: dict, keep: bool, seconds: float):
    """必須ルールを満たす表が存在するか（True / False / 時間切れで None）。"""
    eng = Engine(state, base_schedule=None, load_schedule=keep)
    if eng.conflicts:
        return False
    res = Builder(eng, objective=False).solve(seconds)
    if res.x is not None and res.status in (0, 1):
        return True
    if res.status == 2:
        return False
    return None


def _candidates(state: dict, near: Engine) -> list[tuple[str, list[dict]]]:
    """いちばん近い案で破ったルールから「1つだけ変えるならこれ」の候補を作る。"""
    from .model import View

    v = View(state)
    e = near
    out: list[tuple[str, list[dict]]] = []
    band_name = {0: "day", 1: "evening", 2: "night"}
    # 公休
    fewer = [s for s in range(e.S) if e.req_off[s] is not None
             and sum(1 for c in e.grid[s] if c >= 0 and e.is_off[c]) < e.req_off[s]]
    more = [s for s in range(e.S) if e.req_off[s] is not None
            and sum(1 for c in e.grid[s] if c >= 0 and e.is_off[c]) > e.req_off[s]]
    if fewer:
        base = v.default_days_off()
        for k in (1, 2, 3):
            if base - k >= 4:
                out.append((f"公休の標準を{base - k}日にする（今は{base}日）",
                            [{"op": "ward", "set": {"defaultDaysOff": base - k}}]))
    if more:
        ops = []
        names = []
        for s in more:
            offs = sum(1 for c in e.grid[s] if c >= 0 and e.is_off[c])
            ops.append({"op": "staff", "staff": e.staff[s]["name"], "set": {"daysOff": offs}})
            names.append(f"{e.staff[s]['name']}さん{offs}日")
        out.append(("公休数を " + "、".join(names) + " にする（夜勤明けの休みなどで必要数より多くなる人）", ops))
    # 配置人数
    short: dict[tuple[str, int, str], int] = {}
    for d in range(e.D):
        tot = [0.0] * 3
        nur = [0.0] * 3
        lead = [0] * 3
        for s in range(e.S):
            c = e.grid[s][d]
            if c < 0 or e.count[c] <= 0:
                continue
            for b in e.bands[c]:
                tot[b] += e.count[c]
                if e.nurse[s]:
                    nur[b] += e.count[c]
                if e.count[c] >= 1 and (e.day_leader[s] if b == 0 else e.night_leader[s]):
                    lead[b] += 1
        dtype = "holiday" if e.holiday_type[d] else "weekday"
        for r in e.day_rules[d]:
            if r[0] != "band":
                continue
            b = r[1]
            if r[2] and tot[b] < r[2] - 1e-9:
                key = (dtype if b == 0 else "all", b, "min")
                short[key] = max(short.get(key, 0), int(round(r[2] - tot[b])))
            if r[4] and nur[b] < r[4] - 1e-9:
                key = (dtype if b == 0 else "all", b, "nurseMin")
                short[key] = max(short.get(key, 0), int(round(r[4] - nur[b])))
            if r[6] and lead[b] < r[6]:
                short[("all", b, "leaderMin")] = 1
    dlabel = {"weekday": "平日", "holiday": "土日祝", "all": "毎日"}
    blabel = {0: "日勤帯", 1: "準夜帯", 2: "夜勤帯"}
    for (days, b, field), gap in short.items():
        rules = [r for r in state["staffing"] if r.get("band") == band_name[b]
                 and (r.get("days") == days or (days == "all") or r.get("days") == "all")]
        if field == "leaderMin":
            ops = [{"op": "staffing", "days": r["days"], "band": band_name[b], "set": {"leaderMin": 0}}
                   for r in rules if r.get("leaderMin")]
            if ops:
                out.append((f"{blabel[b]}のリーダー必須をやめる（リーダーがいない日を許す）", ops))
            continue
        rule = next((r for r in rules if r.get("days") == days), None) or (rules[0] if rules else None)
        if not rule or not rule.get(field):
            continue
        cur = int(rule[field])
        for k in sorted({1, 2, min(gap, 3)}):
            if cur - k < 0:
                continue
            new = {field: cur - k}
            if field == "min" and rule.get("nurseMin") and rule["nurseMin"] > cur - k:
                new["nurseMin"] = cur - k
            if field == "min" and rule.get("max") is not None and rule["max"] > cur - k and b != 0:
                new["max"] = rule["max"]
            what = "人数" if field == "min" else "看護師の最低人数"
            out.append((f"{dlabel.get(rule['days'], rule['days'])}の{blabel[b]}の{what}を{cur - k}人にする（今は{cur}人）",
                        [{"op": "staffing", "days": rule["days"], "band": band_name[b], "set": new}]))
    # 回数の上下限
    ops, names = [], []
    for s in range(e.S):
        for key, lo, hi, c in e.limits[s]:
            if c is None:
                n = sum(1 for d in e.weekend_days if e.grid[s][d] >= 0 and e.work[e.grid[s][d]] > 0)
            else:
                n = sum(1 for x in e.grid[s] if x == c)
            if (lo is not None and n < lo) or (hi is not None and n > hi):
                nlo = min(lo, n) if lo is not None else None
                nhi = max(hi, n) if hi is not None else None
                ops.append({"op": "staff", "staff": e.staff[s]["name"], "set": {"limits": {key: [nlo, nhi]}}})
                names.append(f"{e.staff[s]['name']}さんの{key}を{nlo if nlo is not None else ''}〜{nhi if nhi is not None else ''}回")
    if ops:
        out.append(("回数の上下限を " + "、".join(names) + " に広げる", ops))
    return out


def suggest(state: dict, keep: bool, near: Engine | None, budget: float = 40.0, limit: int = 4) -> list[dict]:
    """候補を1つずつ試算し、「これを変えれば作れる」と確かめられたものだけ返す。"""
    from .ops import OpError, apply_ops

    if near is None:
        return []
    t0 = time.time()
    found: list[dict] = []
    tried_fields = set()
    cands = _candidates(state, near)
    for label, ops in cands:
        left = budget - (time.time() - t0)
        if left < 2 or len(found) >= limit:
            break
        group = label.split("を")[0]
        if group in tried_fields:
            continue  # 同じ項目は、より小さい変更で作れると分かったら大きい変更は試さない
        try:
            trial, _, _ = apply_ops(state, ops)
        except OpError:
            continue
        ok = feasible(trial, keep, min(15.0, left))
        if ok:
            found.append({"label": label, "ops": ops})
            tried_fields.add(group)
    if not found and len(cands) > 1 and budget - (time.time() - t0) > 3:
        ops_all, labels = [], []
        seen = set()
        for label, ops in cands:
            group = label.split("を")[0]
            if group in seen:
                continue
            seen.add(group)
            ops_all += ops
            labels.append(label)
        try:
            trial, _, _ = apply_ops(state, ops_all)
            if feasible(trial, keep, min(15.0, budget - (time.time() - t0))):
                found.append({"label": "次をまとめて変える: " + " ＋ ".join(labels), "ops": ops_all})
        except OpError:
            pass
    return found
