"""ちょっと変なテスト用の前月勤務表（Excel / PDF）を作る。実在しない架空データ。

    python3 examples/weird/make_weird_samples.py

- weird_prev_2027-01.xlsx … 5階西病棟（3交代・21人）。結合セル・チーム区切り行・全角混じり・未知の記号・
                             途中入職/退職・産休・集計行のズレ・余計なシートなど
- weird_prev_2027-02.pdf  … 2階 地域包括ケア病棟（2交代・20人・28日）。○☆★／の記号・◎だけのリーダー・
                             2ページに分割（2ページ目は見出しなし）・修正跡「○→／」など
必要: openpyxl, reportlab, IPAゴシック（/usr/share/fonts/opentype/ipafont-gothic/ipag.ttf）
"""

from __future__ import annotations

import datetime as dt
import os
import random

HERE = os.path.dirname(os.path.abspath(__file__))
WD = "月火水木金土日"
JP_HOLIDAYS = {dt.date(2027, 1, 1), dt.date(2027, 1, 11), dt.date(2027, 2, 11), dt.date(2027, 2, 23)}


def month_days(y, m):
    d = dt.date(y, m, 1)
    out = []
    while d.month == m:
        out.append(d)
        d += dt.timedelta(days=1)
    return out


# ---------------------------------------------------------------------------
# Excel: 3交代
# ---------------------------------------------------------------------------

def greedy_rows(rng: random.Random, days: list, eligible: list, mode: str, offs_target: int = 10) -> list[list[str]]:
    """毎日の夜勤人数が一定になるよう、1日ずつ順に割り当てる（ゆるい貪欲法）。

    mode="three": 準2人・深2人（準の翌日は日勤にしない）
    mode="two"  : 夜2人 → 翌日は明 → 翌々日はなるべく休み
    """
    n, nd = len(eligible), len(days)
    seq: list[list[str]] = [[] for _ in range(n)]
    nights = [0] * n
    offs = [0] * n
    run = [0] * n
    for d_i, d in enumerate(days):
        today: list[str | None] = [None] * n
        prev = [s[-1] if s else "公" for s in seq]
        if mode == "two":
            for i in range(n):
                if prev[i] == "夜":
                    today[i] = "明"
                elif prev[i] == "明":
                    today[i] = "公"
            slots = [("夜", 2)]
        else:
            slots = [("深", 2), ("準", 2)]
        for code, need in slots:
            def ok(i):
                if today[i] is not None or not eligible[i] or run[i] >= 5:
                    return False
                if mode == "three" and code == "深" and prev[i] == "準":
                    return True
                return not (mode == "three" and code == "準" and prev[i] == "深" and rng.random() < 0.7)
            # 同じ夜勤を2日続けやすくする（準準・深深）
            cont = [i for i in range(n) if ok(i) and prev[i] == code and seq[i][-2:-1] != [code]]
            pool = sorted((i for i in range(n) if ok(i) and i not in cont), key=lambda i: (nights[i] - (6 if eligible[i] == "heavy" else 0), rng.random()))
            for i in (cont + pool)[:need]:
                today[i] = code
                nights[i] += 1
        holiday = d.weekday() >= 5 or d in JP_HOLIDAYS
        for i in range(n):
            if today[i] is not None:
                continue
            behind = offs_target * (d_i + 1) / nd - offs[i]
            p_off = 0.15 + 0.35 * max(0.0, behind) + (0.25 if holiday else 0.0)
            if run[i] >= 5 or (mode == "three" and prev[i] == "準") or rng.random() < p_off:
                today[i] = "公"
            else:
                today[i] = "日"
        for i in range(n):
            seq[i].append(today[i])
            if today[i] == "公":
                offs[i] += 1
                run[i] = 0
            else:
                run[i] += 1
    return seq


def make_excel(path: str) -> None:
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    rng = random.Random(20270101)
    days = month_days(2027, 1)
    nd = len(days)

    staff = [
        # (チーム, 氏名, 職種, 特記)
        ("A", "青山　 美穂", "看護師", "leader"),
        ("A", "井上 千晴", "看護師", "leader"),
        ("A", "佐々木（旧姓 村上）恵", "看護師", ""),
        ("A", "Tanaka Emily", "看護師", ""),
        ("A", "宇野 かおり", "准看護師", ""),
        ("A", "★新田 ひかり", "看護師", "newcomer"),
        ("A", "林 さくら(介)", "介護福祉士", "weekday"),
        ("A", "森本 由香", "看護師", "join"),      # 1/16 入職
        ("A", "小田切 桃", "看護師", "maternity"),  # 産休
        ("B", "大河内 玲奈", "看護師", "leader"),
        ("B", "岸 真由美", "看護師", ""),
        ("B", "久我山 なつき", "看護師", ""),
        ("B", "坂東 舞子", "看護師", "retire"),    # 1/20 退職
        ("B", "志村 あおい", "看護師", ""),
        ("B", "関 ゆり子", "看護助手", "weekday"),
        ("B", "高嶺 しずか", "看護師", "leader"),
        ("B", "土屋 ほのか", "看護師", ""),
        ("B", "長谷部 雪", "看護師", "newcomer"),
        ("B", "西園寺 りん", "看護師", ""),
        ("B", "野々村 紬", "看護師", ""),
        ("B", "（応援）浜田 まき", "看護師", "helper"),  # 他病棟からの応援、少しだけ
    ]
    eligible = [tag not in ("weekday", "maternity", "join", "helper", "newcomer") for _, _, _, tag in staff]
    base = greedy_rows(rng, days, eligible, "three")
    join_part = greedy_rows(random.Random(7), days, [True], "three")[0]
    rows = []
    for i, (team, name, job, tag) in enumerate(staff):
        r = list(base[i])
        if tag == "weekday":
            r = ["公" if (d.weekday() >= 5 or d in JP_HOLIDAYS) else "日" for d in days]
        if tag == "maternity":
            r = ["産"] * nd
        if tag == "join":
            r = [""] * 15 + ["日" if x in ("準", "深") else x for x in join_part[15:]]
        if tag == "retire":
            r = r[:20] + [""] * (nd - 20)
            r[17], r[18], r[19] = "有", "有", "有"
        if tag == "helper":
            r = [""] * nd
            for d in (4, 5, 12, 13, 24):
                r[d] = "日"
        if tag == "newcomer":
            r = ["日" if x in ("準", "深") else x for x in r]
            r[7] = "研" if r[7] == "日" else r[7]
            r[21] = "研" if r[21] == "日" else r[21]
        if tag == "leader":
            r = [x + ("L" if x in ("準", "深") and k % 2 == 0 else "") for k, x in enumerate(r)]
        rows.append(r)

    # 細かいクセを散らす
    def put(name_part, day, val, want=("日",)):
        """day に一番近い、want の勤務が入っている日を val に置き換える（夜勤→明けなどの並びを壊さないため）"""
        idx = next(i for i, s in enumerate(staff) if name_part in s[1])
        for delta in sorted(range(-nd, nd), key=abs):
            k = day - 1 + delta
            if 0 <= k < nd and rows[idx][k].strip().rstrip("L") in want:
                rows[idx][k] = val
                return

    put("井上", 9, "準Ｌ", ("準",))   # 全角L
    put("井上", 6, "深ﾘ", ("深",))    # 半角カナのリ
    put("井上", 2, "日 ")             # 末尾スペース
    put("佐々木", 1, "希", ("公",))   # 希望休（未知の記号）
    put("佐々木", 9, "希", ("公",))
    put("Tanaka", 10, "年休")         # 有と年休が混在
    put("Tanaka", 20, "有")
    put("宇野", 14, "当")             # 当直（未知の記号）
    put("大河内", 18, "日/研")        # 半日研修（未知の記号）
    put("岸", 9, "／", ("公",))       # 全角スラッシュの休み
    put("岸", 23, "／", ("公",))
    put("久我山", 1, "夏", ("公",))   # 1月なのに夏休
    put("志村", 12, "研修(外部)")     # 記号じゃなくて文章
    put("土屋", 27, "前休")
    put("西園寺", 30, "?", ("日", "公"))  # 謎
    put("野々村", 5, "○")            # 日勤の別記号
    put("野々村", 19, "○")

    wb = Workbook()
    legend = wb.active
    legend.title = "記号の説明"
    legend["A1"] = "記号の説明（2025年4月改訂）"
    legend["A1"].font = Font(bold=True, size=14)
    for i, (s, desc) in enumerate([
        ("日", "日勤 8:30-17:00"), ("準", "準夜 16:30-1:00"), ("深", "深夜 0:30-9:00"),
        ("公", "公休"), ("／", "公休（古い書き方）"), ("有 / 年休", "年次有給休暇"),
        ("希", "希望休"), ("当", "当直（師長・主任のみ）"), ("L / ﾘ", "リーダー"),
        ("研", "研修"), ("産", "産前産後休暇"), ("夏", "夏季休暇の振替"),
    ], start=3):
        legend.cell(i, 1, s)
        legend.cell(i, 2, desc)
    legend.column_dimensions["B"].width = 28

    # 参考シート（短い・選ばれないはず）
    ref = wb.create_sheet("12月(参考)")
    ref["A1"] = "12月最終週（参考）"
    ref.append(["氏名"] + list(range(25, 32)))
    for i, (_, name, _, _) in enumerate(staff[:6]):
        ref.append([name] + ["日", "公", "準", "準", "公", "深", "深"][i % 2:] + ["公"] * (i % 2))

    ws = wb.create_sheet("R9.1月", 1)
    wb.active = 1
    thin = Side(style="thin", color="999999")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center")
    sat_fill = PatternFill("solid", fgColor="DCE9F7")
    sun_fill = PatternFill("solid", fgColor="FBE1E1")
    team_fill = PatternFill("solid", fgColor="FFF2CC")

    first_day_col = 5  # E
    last_col = first_day_col + nd - 1
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=last_col + 3)
    ws["A1"] = "令和９年１月度　勤務割振表　５階西病棟（混合）"
    ws["A1"].font = Font(bold=True, size=16)
    ws["A1"].alignment = center
    ws.merge_cells(start_row=2, start_column=last_col - 8, end_row=2, end_column=last_col + 3)
    ws.cell(2, last_col - 8, "師長　〇〇　　作成：2026/12/20　※変更は必ず師長へ")
    ws.cell(2, 1, "※赤字は希望")

    header_row = 4
    for c, label in enumerate(["No.", "氏　名", "職種", "ﾁｰﾑ"], start=1):
        ws.merge_cells(start_row=header_row, start_column=c, end_row=header_row + 1, end_column=c)
        ws.cell(header_row, c, label).alignment = center
    for k, d in enumerate(days):
        col = first_day_col + k
        cell = ws.cell(header_row, col, d)  # 本物の日付セル（表示は「d」）
        cell.number_format = "d"
        cell.alignment = center
        w = ws.cell(header_row + 1, col, WD[d.weekday()] + ("祝" if d in JP_HOLIDAYS else ""))
        w.alignment = center
        fill = sun_fill if d.weekday() == 6 or d in JP_HOLIDAYS else sat_fill if d.weekday() == 5 else None
        if fill:
            cell.fill = fill
            w.fill = fill
    extra = ["公休数", "夜勤数", "備考"]
    for j, label in enumerate(extra):
        ws.merge_cells(start_row=header_row, start_column=last_col + 1 + j, end_row=header_row + 1, end_column=last_col + 1 + j)
        ws.cell(header_row, last_col + 1 + j, label).alignment = center

    r = header_row + 2
    no = 0
    current_team = None
    notes = {"森本": "1/16入職", "坂東": "1/20付 退職", "小田切": "産休 〜4/30", "浜田": "3階東より応援",
             "新田": "新人(4月入職)", "長谷部": "新人", "林": "平日のみ", "関": "平日のみ・9-16時"}
    for i, (team, name, job, tag) in enumerate(staff):
        if team != current_team:
            if current_team is not None:
                r += 1  # 空行
            ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=4)
            ws.cell(r, 1, f"【{team}チーム】").fill = team_fill
            ws.cell(r, 1).font = Font(bold=True)
            current_team = team
            r += 1
        no += 1
        ws.cell(r, 1, no)
        ws.cell(r, 2, name)
        ws.cell(r, 3, job)
        ws.cell(r, 4, team)
        for k, v in enumerate(rows[i]):
            cell = ws.cell(r, first_day_col + k, v if v != "" else None)
            cell.alignment = center
            cell.border = border
            if v in ("希",):
                cell.font = Font(color="FF0000", bold=True)
        offs = sum(1 for v in rows[i] if v.strip() in ("公", "／", "希"))
        nights = sum(1 for v in rows[i] if v.strip().rstrip("LＬﾘ") in ("準", "深"))
        ws.cell(r, last_col + 1, offs)
        ws.cell(r, last_col + 2, nights)
        note = next((t for key, t in notes.items() if key in name), "")
        ws.cell(r, last_col + 3, note)
        if "浜田" in name:
            ws.cell(r, 2).comment = Comment("1月だけ。2月以降は未定", "主任")
        r += 1

    # 集計行（1か所わざとズレている）
    r += 1
    def count(day_idx, kinds):
        return sum(1 for row in rows if row[day_idx].strip().rstrip("LＬﾘ") in kinds)
    for label, kinds in (("日勤者数", ("日", "○")), ("準夜者数", ("準",)), ("深夜者数", ("深",))):
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=4)
        ws.cell(r, 1, label).alignment = Alignment(horizontal="right")
        for k in range(nd):
            v = count(k, kinds)
            if label == "日勤者数" and k == 14:
                v += 1  # 15日：数え間違い
            ws.cell(r, first_day_col + k, v).alignment = center
        r += 1
    ws.cell(r + 1, 2, "※ 1/15 の日勤者数は手入力（要確認）")

    ws.column_dimensions["B"].width = 22
    ws.column_dimensions["C"].width = 10
    from openpyxl.utils import get_column_letter
    for k in range(nd):
        ws.column_dimensions[get_column_letter(first_day_col + k)].width = 4.2
    ws.column_dimensions[get_column_letter(last_col + 3)].width = 18
    ws.freeze_panes = ws.cell(header_row + 2, first_day_col)

    summary = wb.create_sheet("集計")
    summary["A1"] = "月間集計（R9.1月 シートから手で転記）"
    summary.append(["氏名", "公休", "夜勤"])
    for i, (_, name, _, _) in enumerate(staff):
        summary.append([name, "=COUNTIF('R9.1月'!E%d:AI%d,\"公\")" % (i + 7, i + 7), ""])

    wb.save(path)


# ---------------------------------------------------------------------------
# PDF: 2交代・2ページ
# ---------------------------------------------------------------------------

def make_pdf(path: str) -> None:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from reportlab.lib.styles import ParagraphStyle

    pdfmetrics.registerFont(TTFont("IPAG", "/usr/share/fonts/opentype/ipafont-gothic/ipag.ttf"))
    days = month_days(2027, 2)
    nd = len(days)
    staff = [
        ("看", "石田 ひろみ", "leader"),
        ("看", "上原 さとみ", "leader"),
        ("看", "江藤 若菜", ""),
        ("准", "大槻 典子", ""),
        ("看", "金城 美咲", "leader"),
        ("看", "久保田 アンナ マリア", ""),
        ("看", "小松 遥", "newcomer"),
        ("介", "佐野 恵子", "early_late"),
        ("介", "島袋 りえ", "early_late"),
        ("看", "鈴木 鈴（夜専）", "night_only"),
        ("看", "瀬川 ももこ", ""),
        ("看", "田所 光", ""),
        ("看", "千葉 真琴", "leader"),
        ("看", "辻 あゆみ（パ）", "part"),
        ("看", "手塚 涼子", ""),
        ("介", "時任 きよ", "early_late"),
        ("看", "中村 中村", ""),  # 姓と名が同じ
        ("看", "根岸 ちか", ""),
        ("看", "野口 晶", "leader"),
        ("看", "（未定）", "vacant"),
    ]
    eligible = ["heavy" if tag == "night_only" else tag in ("", "leader") for _, _, tag in staff]
    rows = greedy_rows(random.Random(20270201), days, eligible, "two", offs_target=9)
    rows = [[{"日": "○", "夜": "☆", "明": "★", "公": "／"}[x] for x in r] for r in rows]
    for i, (_, name, tag) in enumerate(staff):
        r = rows[i]
        if tag == "leader":
            r = [("◎" if x == "○" and k % 3 == 0 else "☆L" if x == "☆" else x) for k, x in enumerate(r)]
        if tag == "early_late":
            r = [("早" if k % 4 == 0 else "遅" if k % 4 == 2 else "○") if x == "○" else x for k, x in enumerate(r)]
        if tag == "night_only":
            r = ["／" if x == "○" else x for x in r]  # 夜勤専従：日勤は入れない
        if tag == "part":
            r = ["／" if (d.weekday() >= 5 or d in JP_HOLIDAYS or d.weekday() == 2) else "○" for d in days]
        if tag == "vacant":
            r = [""] * nd
        rows[i] = r
    def put(i, day, val, want=("○",)):
        for delta in sorted(range(-nd, nd), key=abs):
            k = day - 1 + delta
            if 0 <= k < nd and rows[i][k] in want:
                rows[i][k] = val
                return

    put(2, 5, "○→／")      # 修正跡
    put(3, 10, "有")
    put(3, 17, "有")
    put(5, 1, "／希", ("／",))  # 希望休の印付き
    put(10, 14, "研")
    put(11, 21, "忌")      # 忌引
    put(17, 17, "1/2有")   # 謎の書き方
    k = next(k for k in range(5, nd) if rows[14][k] == "☆")
    rows[14][k] = "Ｎ"      # 全角N（夜勤の別記号）
    rows[3][next(k for k in range(nd - 1) if rows[3][k] == "★") ] = "明"  # 1か所だけ「明」

    def tally(r):
        d = sum(1 for x in r if x in ("○", "◎", "早", "遅"))
        n = sum(1 for x in r if x.startswith("☆") or x == "Ｎ")
        o = sum(1 for x in r if x.startswith("／"))
        return d, n, o

    header = ["No", "氏名", "資格"] + [str(d.day) for d in days] + ["日", "夜", "休"]
    weekday = ["", "", ""] + [WD[d.weekday()] + ("祝" if d in JP_HOLIDAYS else "") for d in days] + ["", "", ""]
    body = []
    for i, (job, name, _) in enumerate(staff):
        d, n, o = tally(rows[i])
        body.append([str(i + 1), name, job] + rows[i] + [str(d), str(n), str(o)])
    totals = []
    for label, kinds in (("日勤計", ("○", "◎", "早", "遅")), ("夜勤計", ("☆", "☆L", "Ｎ"))):
        totals.append(["", label, ""] + [str(sum(1 for r in rows if r[k] in kinds)) for k in range(nd)] + ["", "", ""])

    font = ParagraphStyle("t", fontName="IPAG", fontSize=13, leading=16)
    small = ParagraphStyle("s", fontName="IPAG", fontSize=7.5, leading=9)
    col_w = [16, 92, 20] + [21.5] * nd + [18, 18, 18]

    def table(data, with_header):
        t = Table(data, colWidths=col_w, rowHeights=15)
        style = [
            ("FONT", (0, 0), (-1, -1), "IPAG", 7.5),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("ALIGN", (1, 0), (1, -1), "LEFT"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
        ]
        if with_header:
            style += [("BACKGROUND", (0, 0), (-1, 1), colors.HexColor("#EEEEEE"))]
        for k, d in enumerate(days):
            if d.weekday() >= 5 or d in JP_HOLIDAYS:
                col = 3 + k
                style.append(("BACKGROUND", (col, 2 if with_header else 0), (col, -1), colors.HexColor("#FDECEC")))
        t.setStyle(TableStyle(style))
        return t

    doc = SimpleDocTemplate(path, pagesize=landscape(A4), leftMargin=18, rightMargin=18, topMargin=20, bottomMargin=20,
                            title="勤務表 2027年2月", author="sample")
    story = [
        Paragraph("2027年2月　勤務表　2階 地域包括ケア病棟", font),
        Paragraph("○日勤 ◎日勤リーダー 早早出 遅遅出 ☆夜勤(16h) ★明け ／公休 有有休 研研修 忌忌引　（1/2ページ）", small),
        Spacer(1, 6),
        table([header, weekday] + body[:11], True),
        PageBreak(),
        Paragraph("（2/2ページ）　※続き", small),
        Spacer(1, 6),
        table(body[11:] + totals, False),
        Spacer(1, 10),
        Paragraph("作成日 2027年1月25日　師長印［　　］　※夜勤専従は月144時間以内", small),
    ]
    doc.build(story)


if __name__ == "__main__":
    make_excel(os.path.join(HERE, "weird_prev_2027-01.xlsx"))
    make_pdf(os.path.join(HERE, "weird_prev_2027-02.pdf"))
    print("ok")
