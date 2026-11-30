#!/usr/bin/env python3
"""看護師勤務表スキル CLI（標準ライブラリのみ・Python 3.9+）

  python3 kinmuhyo.py init --month 2027-01 [--from 前月.xlsx] [--ward 病棟名]
  python3 kinmuhyo.py inspect 前月.xlsx
  python3 kinmuhyo.py import-prev 前月.xlsx|.csv|.pdf [--map 記号=種類 ...]
  python3 kinmuhyo.py prev-template --prev-month 2026-12   （画像・スキャンPDFを書き起こす見本CSV）
  python3 kinmuhyo.py show [--staff 名前] [--unconfirmed] [--full]
  python3 kinmuhyo.py generate [--seconds 20] [--seed 1] [--keep]
  python3 kinmuhyo.py edit '[{"op":"cell","staff":"青木","date":"12","code":"休"}]' [--regen]
  python3 kinmuhyo.py check
  python3 kinmuhyo.py restore 手で直した.xlsx|.csv|.html
  python3 kinmuhyo.py render

すべてのコマンドは --out DIR で保存先を指定できる（既定: /mnt/user-data/outputs → /mnt/data → ./kinmuhyo_output）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from kmh import model  # noqa: E402
from kmh.engine import solve  # noqa: E402
from kmh.export import read_back  # noqa: E402
from kmh.importer import import_previous, inspect  # noqa: E402
from kmh.ops import OpError, apply_ops  # noqa: E402
from kmh.render import capacity_text, changed_cells, issues_text, paths_text, render_all, settings_text  # noqa: E402


def _out(args) -> str:
    return args.out or model.default_out_dir()


def _parse_map(items) -> dict:
    mapping = {}
    for item in items or []:
        for part in item.split(","):
            if "=" in part:
                k, v = part.split("=", 1)
                mapping[k.strip()] = v.strip()
    return mapping


def _finish(state, out_dir, head: list[str], solve_info: str = "", show_issues: bool = True):
    model.save(state, out_dir)
    result = render_all(state, out_dir, solve_info)
    lines = list(head) + capacity_text(result.get("capacity"))
    if show_issues and state.get("schedule"):
        lines += issues_text(result["issues"])
    elif result["issues"]:
        lines += issues_text(result["issues"])
    for w in result["warnings"]:
        lines.append(f"※ {w}")
    unc = sum(1 for s in state["staff"] if s["unconfirmed"])
    if unc:
        lines.append(f"要確認の設定が残っている職員: {unc}人（`show --unconfirmed` で一覧）")
    if state.get("stale"):
        lines.append("※ 設定が変わったので、勤務表に反映するには `generate --keep` を実行してください。")
    lines += paths_text(result["paths"], out_dir)
    print("\n".join(lines))


def cmd_init(args):
    out = _out(args)
    path = model.state_path(out)
    if os.path.exists(path) and not args.force:
        print(f"既に状態ファイルがあります: {path}\n続きから作業するなら init は不要です。新しく始めるなら --force を付けてください。")
        return 1
    state = model.new_state(month=args.month, start=args.start, end=args.end,
                            shift_system=args.shift, ward_name=args.ward or "病棟")
    head = [f"新しい勤務表の設定を作成: {state['period']['start']}〜{state['period']['end']}（{args.shift}）"]
    if args.from_file:
        head.append(import_previous(state, args.from_file, sheet=args.sheet, header_row=args.header_row,
                                    name_col=args.name_col, prev_month=args.prev_month,
                                    mapping=_parse_map(args.map), blank_as_off=not args.blank_unknown,
                                    transcribed=args.transcribed))
    model.add_log(state, "init")
    _finish(state, out, head)
    return 0


def cmd_inspect(args):
    print(inspect(args.file))
    return 0


def cmd_import_prev(args):
    out = _out(args)
    state = model.load(out)
    text = import_previous(state, args.file, sheet=args.sheet, header_row=args.header_row, name_col=args.name_col,
                           prev_month=args.prev_month, mapping=_parse_map(args.map),
                           blank_as_off=not args.blank_unknown, replace_staff=not args.append,
                           transcribed=args.transcribed)
    model.add_log(state, "import-prev")
    _finish(state, out, [text])
    return 0


def cmd_prev_template(args):
    import csv

    from kmh import calendar as cal

    start, end = cal.month_bounds(args.prev_month)
    days = cal.date_range(start, end)
    out = _out(args)
    os.makedirs(out, exist_ok=True)
    path = os.path.join(out, f"transcribe_{args.prev_month}.csv")
    names = [n.strip() for n in (args.names or "").split(",") if n.strip()]
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["氏名", "職種"] + [str(int(d[8:10])) for d in days])
        w.writerow(["", ""] + [("祝" if cal.is_public_holiday(d) else cal.WEEKDAY_JA[cal.weekday_index(d)]) for d in days])
        for n in names or ["（例）青木 花子"]:
            w.writerow([n, "看護師"] + [""] * len(days))
        w.writerow(["日勤数", ""] + [""] * len(days))
    print("\n".join([
        f"書き起こし用CSVの見本: {path}",
        f"列: 氏名, 職種, 1〜{len(days)}日（{args.prev_month}）。2行目は曜日（そのまま残す）。",
        "書き方: 1人1行、元の表の記号をそのまま（「公」「夜L」「明」など）。元の表で空欄のセルは「空」、読めない所は「?」。CSVのセルは空にしない。",
        "元の表に「日勤数」「夜勤数」などの集計行があれば、その数字も書き写す（行名も元の表どおり）→ 取り込み時に検算されます。",
        f"取り込み: init --month 対象月 --from 書き起こし.csv --prev-month {args.prev_month} --transcribed",
    ]))
    return 0


def cmd_image_tiles(args):
    from kmh.sources import image_tiles

    out = os.path.join(_out(args), "tiles")
    paths = image_tiles(args.file, out, cols=args.cols, rows=args.rows, scale=args.scale)
    print("拡大した部分画像（左上→右の順。r=行のまとまり、c=列のまとまり）:")
    for p in paths:
        print("  " + p)
    print("1枚ずつ見て書き起こし、氏名と日付の列がずれていないか、重なった部分で確認してください。")
    return 0


def cmd_show(args):
    state = model.load(_out(args))
    print(settings_text(state, staff_name=args.staff, only_unconfirmed=args.unconfirmed, full=args.full))
    return 0


def cmd_generate(args):
    out = _out(args)
    state = model.load(out)
    if not state["staff"]:
        print("職員が登録されていません。前月のExcelを import-prev するか、edit の staff_add で追加してください。")
        return 1
    if args.reset:
        state["locks"] = {}
        state["forced"] = {}
    before = state.get("schedule") if args.keep else None
    seconds = args.seconds if args.seconds is not None else (8.0 if args.keep and state.get("schedule") else 20.0)
    schedule, eng, info = solve(state, seconds=seconds, seed=args.seed, keep=args.keep)
    state["schedule"] = schedule
    state["stale"] = False
    model.add_log(state, f"generate keep={args.keep} seed={args.seed}")
    head = [f"勤務表を{'調整' if args.keep and before else '作成'}しました（{state['period']['start']}〜{state['period']['end']}、"
            f"{len(state['staff'])}人、{info.get('seconds', 0)}秒）"]
    moved = changed_cells(before, schedule, eng.days, state.get("locks") or {})
    if moved:
        head.append("自動で調整した他のセル: " + "、".join(moved))
    _finish(state, out, head, solve_info=f"seed={args.seed} 反復{info.get('iterations', 0)}回")
    return 0


def cmd_edit(args):
    out = _out(args)
    state = model.load(out)
    raw = args.ops
    if args.file:
        with open(args.file, encoding="utf-8") as fh:
            raw = fh.read()
    if not raw:
        print("操作JSONを指定してください。")
        return 1
    try:
        ops = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"操作JSONを読めません: {exc}")
        return 1
    try:
        new, msgs, flags = apply_ops(state, ops)
    except OpError as exc:
        print(str(exc))
        return 2
    head = ["反映しました:"] + [f"- {m}" for m in msgs]
    model.add_log(new, "edit: " + " / ".join(msgs)[:200])
    if args.regen and new.get("schedule"):
        before = new["schedule"]
        schedule, eng, info = solve(new, seconds=args.seconds or 8.0, seed=args.seed, keep=True)
        new["schedule"] = schedule
        new["stale"] = False
        moved = changed_cells(before, schedule, eng.days, new.get("locks") or {})
        head.append("勤務表を調整しました。" + ("自動で変えた他のセル: " + "、".join(moved) if moved else "他のセルは変更なし。"))
        _finish(new, out, head, solve_info=f"keep seed={args.seed}")
    else:
        _finish(new, out, head)
    return 0


def cmd_check(args):
    out = _out(args)
    state = model.load(out)
    _finish(state, out, ["チェック結果:"])
    return 0


def cmd_render(args):
    out = _out(args)
    state = model.load(out)
    _finish(state, out, ["出力し直しました。"])
    return 0


def cmd_restore(args):
    out = _out(args)
    current = None
    if os.path.exists(model.state_path(out)):
        current = model.load(out)
    new, notes = read_back(args.file, current)
    model.add_log(new, "restore: " + os.path.basename(args.file))
    _finish(new, out, ["読み込みました:"] + [f"- {n}" for n in notes])
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="kinmuhyo", description="看護師勤務表スキル")
    p.add_argument("--out", help="保存先フォルダ")
    sub = p.add_subparsers(dest="cmd", required=True)

    def import_opts(sp):
        sp.add_argument("--sheet", help="シート名（または番号）")
        sp.add_argument("--header-row", type=int, help="日付が並ぶ行番号（1始まり）")
        sp.add_argument("--name-col", type=int, help="氏名の列番号（A=1）")
        sp.add_argument("--prev-month", help="前月の年月 YYYY-MM（表から分からない場合）")
        sp.add_argument("--map", action="append", help="記号の対応 例: --map 夏=other_leave --map ◇=日")
        sp.add_argument("--blank-unknown", action="store_true", help="空欄を公休とみなさない")
        sp.add_argument("--transcribed", action="store_true",
                        help="画像・PDFからAIが書き起こしたCSV（空のセルを書き起こし漏れとして報告し、職員ごとの集計も表示）")

    sp = sub.add_parser("init", help="新しい勤務表の設定を作る")
    sp.add_argument("--month", help="対象月 YYYY-MM")
    sp.add_argument("--start")
    sp.add_argument("--end")
    sp.add_argument("--ward")
    sp.add_argument("--shift", default="two_shift", choices=["two_shift", "three_shift", "mixed"])
    sp.add_argument("--from", dest="from_file", help="前月の勤務表（xlsx/csv）")
    sp.add_argument("--force", action="store_true")
    import_opts(sp)
    sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("inspect", help="Excel/CSVの先頭と自動判定結果を表示")
    sp.add_argument("file")
    sp.set_defaults(func=cmd_inspect)

    sp = sub.add_parser("import-prev", help="前月の勤務表から職員・パターンを取り込む")
    sp.add_argument("file")
    sp.add_argument("--append", action="store_true", help="既存の職員を残して追加")
    import_opts(sp)
    sp.set_defaults(func=cmd_import_prev)

    sp = sub.add_parser("prev-template", help="画像・スキャンPDFを書き起こすための見本CSVを作る")
    sp.add_argument("--prev-month", required=True, help="前月 YYYY-MM")
    sp.add_argument("--names", help="職員名をカンマ区切りで（分かれば）")
    sp.set_defaults(func=cmd_prev_template)

    sp = sub.add_parser("image-tiles", help="勤務表の画像・スキャンPDFを拡大して分割（書き起こし用）")
    sp.add_argument("file")
    sp.add_argument("--cols", type=int, default=2, help="横の分割数（日付方向）")
    sp.add_argument("--rows", type=int, default=2, help="縦の分割数（職員方向）")
    sp.add_argument("--scale", type=float, default=2.0)
    sp.set_defaults(func=cmd_image_tiles)

    sp = sub.add_parser("show", help="設定の要約を表示")
    sp.add_argument("--staff")
    sp.add_argument("--unconfirmed", action="store_true")
    sp.add_argument("--full", action="store_true")
    sp.set_defaults(func=cmd_show)

    sp = sub.add_parser("generate", help="勤務表を作る（--keep で今の勤務表を活かして調整）")
    sp.add_argument("--seconds", type=float)
    sp.add_argument("--seed", type=int, default=1)
    sp.add_argument("--keep", action="store_true")
    sp.add_argument("--reset", action="store_true", help="手修正の固定をすべて外して作り直す")
    sp.set_defaults(func=cmd_generate)

    sp = sub.add_parser("edit", help="操作JSONで設定・勤務表を変更")
    sp.add_argument("ops", nargs="?")
    sp.add_argument("--file")
    sp.add_argument("--regen", action="store_true", help="変更後、他のセルを最小限調整する")
    sp.add_argument("--seconds", type=float)
    sp.add_argument("--seed", type=int, default=1)
    sp.set_defaults(func=cmd_edit)

    sp = sub.add_parser("check", help="ルール違反・希望の達成状況を確認")
    sp.set_defaults(func=cmd_check)

    sp = sub.add_parser("render", help="HTML/Excel/CSVを出力し直す")
    sp.set_defaults(func=cmd_render)

    sp = sub.add_parser("restore", help="手で直したExcel/CSV、または以前のHTML/Excelから読み込む")
    sp.add_argument("file")
    sp.set_defaults(func=cmd_restore)

    args = p.parse_args(argv)
    try:
        return args.func(args) or 0
    except (ValueError, FileNotFoundError) as exc:
        print(f"エラー: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
