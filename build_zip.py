#!/usr/bin/env python3
"""kinmuhyo/ を各AIにアップロードできる zip にまとめる（download/ はリポジトリに含めて配布する）。

  python3 build_zip.py   →  download/kinmuhyo.zip
"""

import os
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "kinmuhyo")
DIST = os.path.join(HERE, "download")


def main() -> None:
    os.makedirs(DIST, exist_ok=True)
    out = os.path.join(DIST, "kinmuhyo.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(SRC):
            dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", "kinmuhyo_output"))
            for name in sorted(files):
                if name.endswith((".pyc", ".DS_Store")):
                    continue
                path = os.path.join(root, name)
                arc = os.path.join("kinmuhyo", os.path.relpath(path, SRC))
                zf.write(path, arc)
    print(out)


if __name__ == "__main__":
    main()
