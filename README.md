<p align="center"><img src="assets/logo.png" width="720" alt="LLM kinmuhyo（勤務表）ロゴ"></p>

# LLMkinmuhyo — AIに話しかけるだけで作る、看護師の勤務表

**「来月の勤務表つくって。前月のExcel入れとくから、真似して！」**
これだけで、病棟の勤務表のたたき台ができます。
Claude・ChatGPT・Google Antigravity など、普段使っているAIに追加する **AIスキル（SKILL.md）** です。追加料金や専用アプリは要りません。

![勤務表の画面](docs/images/schedule.png)

## こんな方に

- 毎月の勤務表づくりに何時間もかかっている師長・主任さん
- 「誰がリーダーできるか」「夜勤は何回まで」など、スタッフごとの条件を覚えきれない
- Excelの表は今のまま使い続けたい
- 専用の勤務表ソフトを導入する予算や手間はかけられない

## できること

| | |
|---|---|
| **前月の表を真似して作る** | Excel・CSV・PDF・写真/スクショから、スタッフと勤務パターン（夜勤回数、土日に入らない人、固定休、リーダーの印など）を読み取ります。 |
| **言葉で直せる** | 「青木さんの12日を休みに」「土日の日勤は7人でいい」「林さんと橋本さんは同じ夜勤にしない」。直した所は固定し、ほかは最小限だけ自動で調整します。 |
| **ルール違反は確認してくれる** | 勤務できない曜日、夜勤明けの翌日などに反する変更は、理由を説明して確認します。「無理やりでいい」と言えば強制もできます。 |
| **設定を一覧で見られる** | 全スタッフの条件を1つの表にまとめ、「要確認」の項目を色で知らせます。人数が多くても設定漏れに気づけます。 |
| **Excel・CSVで手直し** | ダウンロードしたExcelを直してアップロードすれば、その変更を読み込みます。画面上でクリックして直すこともできます。 |
| **人手不足を先に教える** | 「延べ529人日必要なのに470人日しかない」のように、成り立たない条件を数字で説明します。 |

![設定一覧](docs/images/settings.png)

## 使い方（会話の例）

```
あなた： 1月の勤務表つくって！このExcelに前月のシフトが入ってるから、勤務形態よみとって真似して
         （前月のExcelを添付）
AI    ： 1月のたたき台を作りました（25人）。ルール違反0件。
         確認したいこと：日勤リーダーができる人、新人さん、夜勤回数の目安
         📎 勤務表.html / 勤務表.xlsx / 勤務表.csv

あなた： リーダーは青木・石川・上田・江口・大野。橋本さんと林さんは新人。
         あと青木さんの14日は休みにして
AI    ： 反映しました。青木さん14日を「公」に固定し、ほかは変更なしで成立しています。

あなた： 松本さんを16日（土）に入れて
AI    ： 松本さんは「土日祝は勤務しない」設定です。それでも入れますか？

あなた： 今回だけ無理やりでいいよ
AI    ： 強制で入れました（赤い▲で表示）。そのぶん18日を休みに調整しています。
```

画面上で直したいときは「✎ 手で直す」でセルをクリックし、「チャット用にコピー」した文をAIに貼るだけです。

![画面で直す](docs/images/edit.png)

## 入れ方

> [!IMPORTANT]
> **Geminiアプリに入れる方は [kinmuhyo_gemini.zip](download/kinmuhyo_gemini.zip) を使ってください。**
> 普通の kinmuhyo.zip を入れると「SKILL.md が含まれていません」と出て追加できません。

1. 使うAIに合わせてzipをダウンロード（開いた画面の右上「⬇（Download raw file）」ボタン）

   | 使うAI | ダウンロードするzip |
   |---|---|
   | Claude・ChatGPT・そのほか | [**kinmuhyo.zip**](download/kinmuhyo.zip) |
   | **Geminiアプリ** | [**kinmuhyo_gemini.zip**](download/kinmuhyo_gemini.zip) |

   緑の「Code → Download ZIP」は使わないでください（中身が深いフォルダに入っていて、どのAIでも読めません）。
2. 使っているAIに追加する

| AI | 追加のしかた |
|---|---|
| Claude（claude.ai・デスクトップアプリ） | 設定 → 機能 → スキル → zipをアップロード（「コード実行とファイル作成」をオン） |
| ChatGPT | Skills → Create → Upload from your computer でzipをアップロード |
| Claude Code | `~/.claude/skills/kinmuhyo/` にフォルダを置く |
| Geminiアプリ（Mac・Web・スマホ） | スキルの画面で **kinmuhyo_gemini.zip** をアップロード |
| Google Antigravity | ワークスペースの `.agents/skills/kinmuhyo/`、または `~/.gemini/config/skills/kinmuhyo/` |
| Codex など SKILL.md 対応のAI | 各ツールのスキル用フォルダに `kinmuhyo/` を置く |

AI側で **Pythonを実行できること**（コード実行機能）が必要です。追加のライブラリは要りません。
メニューの名前や場所は各サービスの更新で変わることがあります。

## まず試してみる

実在しないサンプルデータを同梱しています。

- [`examples/sample_prev_2026-12.xlsx`](examples/sample_prev_2026-12.xlsx) … 架空の25人病棟の12月勤務表。AIに添付して「1月の勤務表つくって、これを真似して」と頼んでみてください。
- [`examples/sample_output_2027-01.html`](examples/sample_output_2027-01.html) … 出力されるHTMLの見本（ダウンロードしてブラウザで開けます）

## 読み込める前月の表

| 形式 | 読み方 |
|---|---|
| Excel（.xlsx）・CSV・TSV | そのまま自動で読み取り。表の形（タイトル行、No・氏名・職種の列、曜日の行、集計行）は自動で判定 |
| PDF（Excelから印刷したものなど） | 表を抜き出して読み取り |
| 写真・スクショ・スキャンPDF | AIが拡大した画像を見て書き起こし、「日勤数」などの集計行や夜勤→明けの並びで自動検算 |

「公」「夜L」「◎」など、病棟ごとの記号もそのまま使えます。

## しくみ — なぜ安く・正確に動くのか

AIに勤務表やHTMLを丸ごと書かせると、文字数（トークン）を大量に使い、人数の数え間違いも起きます。このスキルでは役割を分けています。

```mermaid
flowchart LR
  U["「12日を休みに」"] --> A["AI<br>言葉 → 小さな操作JSON"]
  A --> S["同梱スクリプト<br>数理最適化で勤務表を作成・調整"]
  S --> O["固定テンプレートの<br>HTML・Excel・CSV"]
  S --> R["数行の要約"] --> A
```

- 勤務表を作るのは最適化プログラムです。配置人数、連勤、公休数、夜勤→明け→休み、希望（絶対／できれば／可能なら）、夜勤・土日の公平さを同時に考えます。
- AIが読み書きするのは数行の要約と短い命令だけなので、25人×31日の表でもやり取りは小さく済みます。
- 2交代・3交代・混合、早出・遅出、有休・研修・半休、途中入職・退職、前月末からの連勤の引き継ぎに対応しています。

## よくある質問

**Q. 料金はかかりますか？**
A. このスキル自体は無料です。お使いのAIサービスの利用料金だけで動きます。

**Q. スタッフの名前をAIに渡しても大丈夫？**
A. 名前などの情報は、お使いのAIサービスに送られます。職場のルールと、AIサービスのデータの扱い（学習に使われない設定など）を確認してください。イニシャルや番号に置き換えても使えます。

**Q. そのまま使える勤務表になりますか？**
A. 作られるのは「たたき台」です。病棟ごとの細かい事情があるため、最終確認と調整は必ず人が行ってください。そのための手直しのしやすさを重視しています。

**Q. 別の日に続きをしたい**
A. 前回のHTMLかExcelをアップロードして「続きから」と伝えると、設定ごと引き継ぎます。

## 開発者向け

```bash
python3 -m unittest discover -s tests     # テスト（標準ライブラリのみ）
python3 build_zip.py                       # download/kinmuhyo.zip を作り直す（変更したら一緒にコミット）
python3 kinmuhyo/scripts/kinmuhyo.py --help
```

```
kinmuhyo/
├── SKILL.md                AIへの手順（短く保つ）
├── references/             必要なときだけAIが読む詳細（操作JSON一覧・書き起こし手順）
├── scripts/kinmuhyo.py     CLI
├── scripts/kmh/            取り込み・最適化・チェック・出力
└── assets/template.html    HTMLテンプレート（固定）
```

不具合や「うちの病棟の表が読めなかった」などは Issues へどうぞ（実在の個人情報は載せないでください）。

## ライセンス

[MIT License](LICENSE)

---

*LLMkinmuhyo is an Agent Skill (SKILL.md) for Claude, ChatGPT, Antigravity and other agents that builds Japanese hospital-ward nurse shift schedules. The agent only translates requests into small JSON operations; a bundled stdlib-only Python optimizer builds and repairs the schedule, and a fixed template renders HTML/Excel/CSV.*
