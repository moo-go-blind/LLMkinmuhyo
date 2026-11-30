"""標準ライブラリだけで .xlsx を読み書きする最小実装。

書き込みは「ワークブック仕様(spec)」というJSONを経由する。同じspecをHTMLにも埋め込み、
ブラウザ側（assets/template.html のJS）でも同じ形式のExcelを書き出せるようにしている。

spec = {
  "styles": [{"b":1, "fill":"FFF2CC", "color":"C00000", "h":"center", "border":1, "sz":9, "wrap":1}],
  "sheets": [{"name": "勤務表", "cells": [[row, col, value, styleIndex]], "widths": {"1": 14},
              "freeze": [row, col], "merges": [[r1, c1, r2, c2]], "hidden": false}]
}
row/col は 1 始まり。value は 文字列・数値・真偽・null・{"f": "数式"}。
"""

from __future__ import annotations

import io
import re
import zipfile
from xml.sax.saxutils import escape

# ---------------------------------------------------------------------------
# 書き込み
# ---------------------------------------------------------------------------


def col_letter(col: int) -> str:
    out = ""
    while col > 0:
        col, rem = divmod(col - 1, 26)
        out = chr(65 + rem) + out
    return out


def ref(row: int, col: int) -> str:
    return f"{col_letter(col)}{row}"


class SpecBuilder:
    """specを組み立てる小さなヘルパー。"""

    def __init__(self):
        self.styles: list[dict] = [{}]
        self._style_index: dict[str, int] = {"{}": 0}
        self.sheets: list[dict] = []

    def style(self, **kw) -> int:
        key = repr(sorted((k, v) for k, v in kw.items() if v not in (None, False, 0, "")))
        if key not in self._style_index:
            self._style_index[key] = len(self.styles)
            self.styles.append({k: v for k, v in kw.items() if v not in (None, False, 0, "")})
        return self._style_index[key]

    def sheet(self, name: str) -> dict:
        sh = {"name": name[:31], "cells": [], "widths": {}, "freeze": None, "merges": [], "hidden": False}
        self.sheets.append(sh)
        return sh

    @staticmethod
    def put(sheet: dict, row: int, col: int, value, style: int = 0):
        sheet["cells"].append([row, col, value, style])

    def spec(self) -> dict:
        return {"styles": self.styles, "sheets": self.sheets}


def _styles_xml(styles: list[dict]) -> str:
    fonts = ['<font><sz val="10"/><name val="Meiryo UI"/><family val="2"/></font>']
    font_idx = {"": 0}
    fills = ['<fill><patternFill patternType="none"/></fill>', '<fill><patternFill patternType="gray125"/></fill>']
    fill_idx = {"": 0}
    borders = ['<border><left/><right/><top/><bottom/><diagonal/></border>',
               '<border><left style="thin"><color rgb="FFBFBFBF"/></left><right style="thin"><color rgb="FFBFBFBF"/></right>'
               '<top style="thin"><color rgb="FFBFBFBF"/></top><bottom style="thin"><color rgb="FFBFBFBF"/></bottom><diagonal/></border>']
    xfs = []
    for st in styles:
        fkey = f"{st.get('b', 0)}|{st.get('color', '')}|{st.get('sz', '')}"
        if fkey == "0||":
            fi = 0
        else:
            if fkey not in font_idx:
                font_idx[fkey] = len(fonts)
                parts = []
                if st.get("b"):
                    parts.append("<b/>")
                parts.append(f'<sz val="{st.get("sz", 10)}"/>')
                if st.get("color"):
                    parts.append(f'<color rgb="FF{st["color"]}"/>')
                parts.append('<name val="Meiryo UI"/><family val="2"/>')
                fonts.append("<font>" + "".join(parts) + "</font>")
            fi = font_idx[fkey]
        fill = st.get("fill") or ""
        if fill and fill not in fill_idx:
            fill_idx[fill] = len(fills)
            fills.append(f'<fill><patternFill patternType="solid"><fgColor rgb="FF{fill}"/><bgColor indexed="64"/></patternFill></fill>')
        fl = fill_idx.get(fill, 0) if fill else 0
        bi = 1 if st.get("border") else 0
        align = ""
        if st.get("h") or st.get("wrap") or st.get("v"):
            attrs = []
            if st.get("h"):
                attrs.append(f'horizontal="{st["h"]}"')
            attrs.append(f'vertical="{st.get("v", "center")}"')
            if st.get("wrap"):
                attrs.append('wrapText="1"')
            align = "<alignment " + " ".join(attrs) + "/>"
        xfs.append(
            f'<xf numFmtId="0" fontId="{fi}" fillId="{fl}" borderId="{bi}" xfId="0"'
            + (' applyFont="1"' if fi else "")
            + (' applyFill="1"' if fl else "")
            + (' applyBorder="1"' if bi else "")
            + (' applyAlignment="1">' + align + "</xf>" if align else "/>")
        )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<fonts count="{len(fonts)}">{"".join(fonts)}</fonts>'
        f'<fills count="{len(fills)}">{"".join(fills)}</fills>'
        f'<borders count="{len(borders)}">{"".join(borders)}</borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        f'<cellXfs count="{len(xfs)}">{"".join(xfs)}</cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        "</styleSheet>"
    )


def _cell_xml(row: int, col: int, value, style: int) -> str:
    r = ref(row, col)
    s = f' s="{style}"' if style else ""
    if value is None or value == "":
        return f'<c r="{r}"{s}/>' if style else ""
    if isinstance(value, dict) and "f" in value:
        formula = str(value["f"]).lstrip("=")
        return f'<c r="{r}"{s}><f>{escape(formula)}</f></c>'
    if isinstance(value, bool):
        return f'<c r="{r}"{s} t="b"><v>{1 if value else 0}</v></c>'
    if isinstance(value, (int, float)):
        return f'<c r="{r}"{s}><v>{value}</v></c>'
    text = escape(str(value))
    space = ' xml:space="preserve"' if text != text.strip() else ""
    return f'<c r="{r}"{s} t="inlineStr"><is><t{space}>{text}</t></is></c>'


def _sheet_xml(sheet: dict) -> str:
    rows: dict[int, list] = {}
    for row, col, value, style in sheet["cells"]:
        rows.setdefault(row, []).append((col, value, style))
    parts = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
             'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">']
    freeze = sheet.get("freeze")
    if freeze:
        fr, fc = freeze
        pane = []
        if fc > 1:
            pane.append(f'xSplit="{fc - 1}"')
        if fr > 1:
            pane.append(f'ySplit="{fr - 1}"')
        active = "bottomRight" if fr > 1 and fc > 1 else ("bottomLeft" if fr > 1 else "topRight")
        parts.append(
            '<sheetViews><sheetView workbookViewId="0" zoomScale="90">'
            f'<pane {" ".join(pane)} topLeftCell="{ref(fr, fc)}" activePane="{active}" state="frozen"/>'
            "</sheetView></sheetViews>"
        )
    parts.append('<sheetFormatPr defaultRowHeight="16"/>')
    widths = sheet.get("widths") or {}
    if widths:
        parts.append("<cols>")
        for col in sorted(widths, key=lambda x: int(x)):
            parts.append(f'<col min="{col}" max="{col}" width="{widths[col]}" customWidth="1"/>')
        parts.append("</cols>")
    parts.append("<sheetData>")
    for row in sorted(rows):
        cells = sorted(rows[row], key=lambda x: x[0])
        seen = set()
        xml = []
        for col, value, style in cells:
            if col in seen:
                continue
            seen.add(col)
            xml.append(_cell_xml(row, col, value, style))
        parts.append(f'<row r="{row}">' + "".join(xml) + "</row>")
    parts.append("</sheetData>")
    merges = sheet.get("merges") or []
    if merges:
        parts.append(f'<mergeCells count="{len(merges)}">')
        for r1, c1, r2, c2 in merges:
            parts.append(f'<mergeCell ref="{ref(r1, c1)}:{ref(r2, c2)}"/>')
        parts.append("</mergeCells>")
    parts.append('<pageMargins left="0.3" right="0.3" top="0.4" bottom="0.4" header="0.2" footer="0.2"/>')
    parts.append('<pageSetup paperSize="8" orientation="landscape" fitToWidth="1" fitToHeight="0"/>')
    parts.append("</worksheet>")
    return "".join(parts)


def write_spec(spec: dict) -> bytes:
    sheets = spec["sheets"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        ct = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
              '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
              '<Default Extension="xml" ContentType="application/xml"/>'
              '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
              '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>']
        for i in range(len(sheets)):
            ct.append(f'<Override PartName="/xl/worksheets/sheet{i + 1}.xml" '
                      'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
        ct.append("</Types>")
        zf.writestr("[Content_Types].xml", "".join(ct))
        zf.writestr("_rels/.rels",
                    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                    "</Relationships>")
        wb = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
              'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>']
        rels = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">']
        for i, sh in enumerate(sheets):
            state = ' state="hidden"' if sh.get("hidden") else ""
            wb.append(f'<sheet name="{escape(sh["name"])}" sheetId="{i + 1}"{state} r:id="rId{i + 1}"/>')
            rels.append(f'<Relationship Id="rId{i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i + 1}.xml"/>')
            zf.writestr(f"xl/worksheets/sheet{i + 1}.xml", _sheet_xml(sh))
        wb.append('</sheets><calcPr calcId="191029" fullCalcOnLoad="1"/></workbook>')
        rels.append(f'<Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>')
        rels.append("</Relationships>")
        zf.writestr("xl/workbook.xml", "".join(wb))
        zf.writestr("xl/_rels/workbook.xml.rels", "".join(rels))
        zf.writestr("xl/styles.xml", _styles_xml(spec["styles"]))
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 読み込み
# ---------------------------------------------------------------------------

_NS = re.compile(r"\{[^}]*\}")


def _strip(tag: str) -> str:
    return _NS.sub("", tag)


def _col_index(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n


def read_workbook(path_or_bytes) -> list[tuple[str, list[list]]]:
    """[(シート名, 行リスト)] を返す。行リストは 0 始まりの2次元配列（空セルは None）。"""
    import xml.etree.ElementTree as ET

    data = path_or_bytes
    if isinstance(path_or_bytes, str):
        with open(path_or_bytes, "rb") as fh:
            data = fh.read()
    if data[:4] == b"\xd0\xcf\x11\xe0":
        raise ValueError("古い .xls 形式は読めません。Excelで「名前を付けて保存」→ .xlsx か .csv にしてください。")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError("Excelファイル(.xlsx)として読めませんでした。") from exc
    names = set(zf.namelist())
    shared: list[str] = []
    if "xl/sharedStrings.xml" in names:
        root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
        for si in root:
            texts = [el.text or "" for el in si.iter() if _strip(el.tag) == "t"]
            shared.append("".join(texts))
    wb = ET.fromstring(zf.read("xl/workbook.xml"))
    rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    rels = {el.get("Id"): el.get("Target") for el in rels_root}
    result = []
    for el in wb.iter():
        if _strip(el.tag) != "sheet":
            continue
        rid = next((v for k, v in el.attrib.items() if k.endswith("}id")), None)
        target = rels.get(rid, "")
        target = target.lstrip("/")
        if not target.startswith("xl/"):
            target = "xl/" + target
        if target not in names:
            continue
        root = ET.fromstring(zf.read(target))
        cells: dict[tuple[int, int], object] = {}
        max_r = max_c = 0
        for c in root.iter():
            if _strip(c.tag) != "c":
                continue
            m = re.match(r"([A-Z]+)(\d+)", c.get("r", ""))
            if not m:
                continue
            col, row = _col_index(m.group(1)), int(m.group(2))
            t = c.get("t", "n")
            value = None
            v = next((x for x in c if _strip(x.tag) == "v"), None)
            if t == "inlineStr":
                value = "".join(x.text or "" for x in c.iter() if _strip(x.tag) == "t")
            elif v is not None and v.text is not None:
                if t == "s":
                    value = shared[int(v.text)]
                elif t in ("str", "e"):
                    value = v.text
                elif t == "b":
                    value = v.text == "1"
                else:
                    try:
                        num = float(v.text)
                        value = int(num) if num.is_integer() else num
                    except ValueError:
                        value = v.text
            if value is None or value == "":
                continue
            cells[(row, col)] = value
            max_r, max_c = max(max_r, row), max(max_c, col)
        grid = [[None] * max_c for _ in range(max_r)]
        for (r, c), value in cells.items():
            grid[r - 1][c - 1] = value
        result.append((el.get("name"), grid))
    return result


def read_csv(path: str) -> list[list]:
    import csv

    with open(path, "rb") as fh:
        raw = fh.read()
    for enc in ("utf-8-sig", "cp932", "utf-16"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("CSVの文字コードを判別できませんでした（UTF-8 か Shift_JIS で保存してください）。")
    head = text[:4000]
    delimiter = "\t" if head.count("\t") > head.count(",") else ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    out = []
    for row in rows:
        conv = []
        for cell in row:
            cell = cell.strip()
            if cell == "":
                conv.append(None)
                continue
            try:
                num = float(cell)
                conv.append(int(num) if num.is_integer() else num)
            except ValueError:
                conv.append(cell)
        out.append(conv)
    return out


def read_any(path: str) -> list[tuple[str, list[list]]]:
    lower = path.lower()
    if lower.endswith((".csv", ".tsv", ".txt")):
        import os

        return [(os.path.splitext(os.path.basename(path))[0], read_csv(path))]
    return read_workbook(path)
