# 勤務表スキル（kinmuhyo）

Claude・ChatGPT・Antigravity など、**Agent Skills（SKILL.md）に対応したAI**で使える看護師勤務表スキルです。
別途の課金（Jev等）は不要で、普段使っているAIの中で動きます。

## できること

- 「1月の勤務表つくって。このExcelに前月のシフトが入ってるから真似して」→ 前月の表から職員・勤務パターンを読み取り、ルールをすべて守る勤務表を作成（守れないときは作らずに、理由と「これを変えれば作れる」案を提示）
  - Excel・CSV・TSV（チャットに貼った表）・PDF はスクリプトが直接読み取り
  - 写真・スクショ・スキャンPDF は AI が拡大画像を見て書き起こし、スクリプトが「日勤数」などの集計行や夜勤→明けの並びで検算
- 「青木さんの12日を休みに」「土日の日勤は7人」「森さんは水曜固定休」→ 変更して、他のセルは最小限だけ自動調整
- ルールに反する変更は確認してから。「無理やりでいい」と言えば強制変更も可能
- 結果は **HTML**（勤務表／設定一覧／チェック結果）と **Excel・CSV** で出力
- HTML上でもセルを直せる。Excelで手直ししたファイルをアップロードすれば読み戻し
- 別のチャットでも、HTMLかExcelをアップロードすれば設定ごと続きから作業できる

## しくみ（トークン節約のため）

AIに勤務表やHTMLを丸ごと書かせると、トークンを大量に使い、間違いも増えます。このスキルでは:

| 役割 | 担当 |
|---|---|
| 言葉 →「操作JSON」（数十文字）に変換 | AI |
| 勤務表の作成・調整（数理最適化） | `scripts/`（Python＋scipy。必須ルールは絶対に破らない） |
| HTML・Excel・CSVの出力 | 固定テンプレート（`assets/template.html`）にデータを埋め込むだけ |

AIが読むのはスクリプトが出す数行の要約だけなので、25人×31日の勤務表でも1回のやり取りは小さく済みます。

## インストール

このフォルダ（`kinmuhyo/`）を zip にしたもの、またはフォルダそのものを各AIに追加します。
zip はリポジトリの [`download/kinmuhyo.zip`](https://github.com/moo-go-blind/LLMkinmuhyo/blob/main/download/kinmuhyo.zip) からダウンロードできます（ルートで `python3 build_zip.py` を実行すると作り直せます）。

| AI | 追加方法 |
|---|---|
| Claude（claude.ai / デスクトップ） | 設定 → 機能（Capabilities）→ スキル → zip をアップロード（「コード実行とファイル作成」をオン） |
| Claude Code | `~/.claude/skills/kinmuhyo/`（個人）または プロジェクトの `.claude/skills/kinmuhyo/` に置く |
| ChatGPT | Skills → Create → Upload from your computer で zip をアップロード |
| Codex（CLI） | `~/.codex/skills/kinmuhyo/` などスキル用フォルダに置く |
| Google Antigravity | ワークスペースの `.agents/skills/kinmuhyo/`、または全体用 `~/.gemini/config/skills/kinmuhyo/` |
| その他（SKILL.md対応のエージェント） | 各ツールのスキル用フォルダに置く |

必要なもの: AIが **Python 3.9以上を実行できる環境**（コード実行・ファイル作成機能）と **scipy**。
- Claude・ChatGPT のPython環境には scipy が普通入っています（なければAIが `pip install scipy` を試します）。
- Claude Code・Antigravity など自分のパソコンで使う場合は、場合によってはインストールが必要です: `python3 -m pip install scipy`
Geminiアプリ（Web・Mac・スマホ）はスキルの中でPythonを実行できないため使えません。
画面名やフォルダの場所は各サービスの更新で変わることがあります。

## 使い方の例

```
1月の勤務表つくって！このExcelにスタッフの名前と前月のシフト入ってるから、勤務形態よみとって真似してつくって！
（Excelを添付）
```
```
青木さんの12日と15日を休みにして。あと林さんと橋本さんは同じ夜勤にしないで
```
```
土日祝の日勤は7人でいいよ。リーダーできるのは青木・石川・上田・江口・大野
```
```
（手で直したExcelを添付）これ反映して、ルール違反があったら直して
```

## ファイル構成

```
kinmuhyo/
├── SKILL.md              AI向けの手順（短く保つ）
├── references/ops.md     操作JSONの全カタログ（必要なときだけAIが読む）
├── references/transcribe.md  画像・スキャンPDFの書き起こし手順
├── scripts/kinmuhyo.py   CLI
├── scripts/kmh/          エンジン（取り込み・最適化（exact.py）・チェック・出力）
└── assets/template.html  HTMLテンプレート（固定）
```

## 注意

- 実在の職員名を扱うときは、利用しているAIサービスのデータ取り扱い方針を確認してください。
- 作られる勤務表は、確定した必須ルールをすべて満たしています。前月から推定しただけの設定は、合わなくても表を作り「要確認」で示します。設定が正しいかは必ず人が確認してください。
