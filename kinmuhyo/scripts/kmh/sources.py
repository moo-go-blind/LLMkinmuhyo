"""前月の勤務表をいろいろな形式から「行×列の表」として読む。

- .xlsx / .xlsm           → 標準ライブラリで読む
- .csv / .tsv / .txt      → 区切り文字（, / タブ）と文字コード（UTF-8 / Shift_JIS）を自動判定
- .pdf（文字が入っているもの） → pdfplumber があれば表を抽出（Claude・ChatGPTのPython環境には通常入っている）
- .xls                    → xlrd があれば読む。なければ .xlsx / .csv への保存を案内
- 画像・スキャンPDF         → 自動では読まない。AIが画像を見てCSVに書き起こす（NeedsTranscription）
"""

from __future__ import annotations

import os
import re

from .xlsx import read_any

IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".heic", ".heif", ".tif", ".tiff")


class NeedsTranscription(ValueError):
    """AIによる書き起こしが必要なファイル。"""


def transcription_guide(path: str, why: str) -> str:
    return (
        f"{os.path.basename(path)} は{why}ため、スクリプトでは表として読めません。\n"
        "→ AIが画像を見て書き起こしてください（references/transcribe.md の手順）:\n"
        "  1. `prev-template --prev-month YYYY-MM` で書き起こし用CSVの見本を作る（日付・曜日入り）\n"
        "  2. `image-tiles ファイル` で拡大した部分画像を作り、1枚ずつ見て1人1行で「氏名,職種,記号…」を書く\n"
        "     （元の表の空欄は「空」、読めない所は「?」）。\n"
        "     元の表に「日勤数」などの集計行があれば、それも1行として書き写す（検算に使う）\n"
        "  3. `init --month 対象月 --from 書き起こし.csv --prev-month YYYY-MM --transcribed` で取り込み、\n"
        "     検算（集計行との突き合わせ・職員ごとの回数）で合わない所を画像で見直す"
    )


def _clean(cell):
    if cell is None:
        return None
    text = re.sub(r"\s+", " ", str(cell)).strip()
    if text == "":
        return None
    if re.fullmatch(r"-?\d+(\.\d+)?", text):
        num = float(text)
        return int(num) if num.is_integer() else num
    return text


def read_pdf(path: str) -> list[tuple[str, list[list]]]:
    try:
        import pdfplumber  # type: ignore
    except ImportError as exc:
        raise NeedsTranscription(transcription_guide(path, "PDFを読む部品（pdfplumber）がこの環境にない")) from exc
    from .importer import find_header

    tables: list[list[list]] = []
    chars = 0
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            chars += len(page.chars)
            found = page.extract_tables() or []
            # 罫線のない表は文字の並びから推定する
            if not any(len(t) >= 3 and len(t[0] or []) >= 8 for t in found):
                found = page.extract_tables({"vertical_strategy": "text", "horizontal_strategy": "text"}) or found
            for table in found:
                grid = [[_clean(c) for c in row] for row in table if row]
                if grid:
                    tables.append(grid)
    if chars < 20:
        raise NeedsTranscription(transcription_guide(path, "文字のないPDF（スキャン・写真）の"))
    if not tables:
        raise NeedsTranscription(transcription_guide(path, "PDFから表を見つけられなかった"))
    # ページをまたぐ表は、見出しのある表と列数が同じ表を縦につなげる
    out = []
    head_idx = next((i for i, t in enumerate(tables) if find_header(t)), None)
    if head_idx is None:
        raise NeedsTranscription(transcription_guide(
            path, "PDFの表が複数ページに分割されている・罫線がない等で日付の並びを読み取れなかった"))
    if head_idx is not None:
        width = max(len(r) for r in tables[head_idx])
        combined = [list(r) for r in tables[head_idx]]
        for t in tables[head_idx + 1:]:
            if max(len(r) for r in t) == width:
                combined += [list(r) for r in t]
        out.append(("PDF", combined))
    out += [(f"PDF表{i + 1}", t) for i, t in enumerate(tables)]
    return out


def read_xls(path: str) -> list[tuple[str, list[list]]]:
    try:
        import xlrd  # type: ignore
    except ImportError as exc:
        raise ValueError("古い .xls 形式は、この環境では読めません。Excelで「名前を付けて保存」→ .xlsx か .csv にしてください。") from exc
    book = xlrd.open_workbook(path)
    out = []
    for sheet in book.sheets():
        grid = [[_clean(sheet.cell_value(r, c)) for c in range(sheet.ncols)] for r in range(sheet.nrows)]
        out.append((sheet.name, grid))
    return out


def read_source(path: str) -> list[tuple[str, list[list]]]:
    if not os.path.exists(path):
        raise FileNotFoundError(f"ファイルがありません: {path}")
    lower = path.lower()
    if lower.endswith(IMAGE_EXT):
        raise NeedsTranscription(transcription_guide(path, "画像の"))
    if lower.endswith(".pdf"):
        return read_pdf(path)
    if lower.endswith(".xls"):
        return read_xls(path)
    if lower.endswith((".numbers", ".ods", ".docx", ".doc")):
        raise ValueError("この形式は直接読めません。表計算ソフトで .xlsx か .csv に保存してください（Googleスプレッドシートは「ダウンロード→CSV」）。")
    return read_any(path)


def image_tiles(path: str, out_dir: str, cols: int = 2, rows: int = 2, scale: float = 2.0) -> list[str]:
    """画像（またはスキャンPDF）を余白を除いて拡大し、少し重ねて分割する。

    AIが表を書き起こすとき、1枚の小さな画像より、拡大した部分画像を順に見るほうが読み間違いが減る。
    """
    try:
        from PIL import Image, ImageOps  # type: ignore
    except ImportError as exc:
        raise ValueError("画像を分割する部品（Pillow）がこの環境にありません。元の画像をそのまま見て書き起こしてください。") from exc
    images = []
    if path.lower().endswith(".pdf"):
        try:
            import pdfplumber  # type: ignore

            with pdfplumber.open(path) as pdf:
                for page in pdf.pages:
                    images.append(page.to_image(resolution=200).original.convert("RGB"))
        except Exception as exc:  # noqa: BLE001
            raise ValueError("PDFを画像に変換できませんでした。ページのスクリーンショットを送ってもらってください。") from exc
    else:
        im = Image.open(path)
        images.append(ImageOps.exif_transpose(im).convert("RGB"))
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(path))[0]
    paths = []
    for p_i, im in enumerate(images, 1):
        gray = ImageOps.invert(im.convert("L"))
        box = gray.point(lambda v: 255 if v > 40 else 0).getbbox()
        if box:
            pad = 10
            im = im.crop((max(0, box[0] - pad), max(0, box[1] - pad), min(im.width, box[2] + pad), min(im.height, box[3] + pad)))
        w, h = im.size
        tw, th = w / cols, h / rows
        ox, oy = tw * 0.06, th * 0.08  # 境目の行・列が切れないよう少し重ねる
        for r in range(rows):
            for c in range(cols):
                left, top = max(0, int(c * tw - ox)), max(0, int(r * th - oy))
                right, bottom = min(w, int((c + 1) * tw + ox)), min(h, int((r + 1) * th + oy))
                tile = im.crop((left, top, right, bottom))
                if scale != 1:
                    tile = tile.resize((int(tile.width * scale), int(tile.height * scale)), Image.LANCZOS)
                name = f"{stem}_p{p_i}_r{r + 1}c{c + 1}.png"
                full = os.path.join(out_dir, name)
                tile.save(full)
                paths.append(full)
    return paths
