---
name: kinmuhyo
description: 看護師・介護職の病棟勤務表（シフト表）を作る・直すスキル。前月のExcel/CSVから職員と勤務パターンを読み取り、数理最適化で翌月のたたき台を作成し、「ここを休みに」「土日の日勤は7人」など自然言語の修正を反映する。結果は見やすいHTML（勤務表・設定一覧・チェック結果）とExcel/CSVで出力し、手で直したExcelも読み戻せる。「勤務表つくって」「シフト表」「夜勤」「公休」「師長」「病棟のシフト」などで使う。Use for Japanese nurse/ward shift schedule (kinmuhyo) creation and edits.
---

# 勤務表スキル（kinmuhyo）

勤務表を**作るのはスクリプト（最適化ソルバー）**。あなた（LLM）の仕事は
①ユーザーの言葉を小さな「操作JSON」に変換する ②スクリプトを実行する ③結果を短く日本語で伝える、の3つだけ。

## 絶対に守ること（トークン節約と正確さのため）

- 勤務表・HTML・CSV・Excelの中身を**自分で書かない／チャットに貼らない**。必ずスクリプトで作り、出力ファイルを**リンク（添付）で渡す**。
- 状態ファイル `kinmuhyo_state.json` を直接編集しない。変更は必ず `edit`（操作JSON）か `restore`（Excel/CSV読み戻し）で。
- 出力の全文を読み直さない。スクリプトが表示する要約だけを使う。
- 返答は短く：何をしたか（1〜3行）／ルール違反・希望未達の要点／確認してほしいこと（あれば）／ファイル。

## 準備

```bash
K="python3 <このSKILL.mdがあるフォルダ>/scripts/kinmuhyo.py"   # Python 3.9+、追加ライブラリ不要
```
- 保存先は自動（Claude: `/mnt/user-data/outputs`、ChatGPT: `/mnt/data`、それ以外: `./kinmuhyo_output`）。変えるときは `$K --out DIR ...`。
- アップロードされたファイルは Claude なら `/mnt/user-data/uploads/`、ChatGPT なら `/mnt/data/` にある。

## 流れ

### 1. 新しい月を作る（前月の勤務表がある場合）
```bash
$K init --month 2027-01 --ward "3階東病棟" --from 前月.xlsx   # .csv .tsv .pdf も同じ
$K generate
```
- 前月の表の形式: **Excel(.xlsx)・CSV・TSV・文字が入ったPDF** はそのまま `--from` に渡す（自動で表を読む）。
  チャットに貼られた表は `.tsv` に保存して渡す。Googleスプレッドシートは CSV でダウンロードしてもらう。
- **画像（写真・スクショ）・スキャンPDF**、またはスクリプトが「AIが画像を見て書き起こしてください」と返したときは、
  `references/transcribe.md` を読み、`image-tiles` で拡大して書き起こしたCSVを `--transcribed` 付きで取り込む。
- 要約に「集計行と合わない日」「夜勤→明けの並びが崩れている所」が出たら読み間違いの可能性が高いので、その箇所を見直す。
- `init` の要約で「不明な記号」が出たら、記号の意味をユーザーに聞くか明らかなら推定して `--map 記号=種類` を付けて `init --force` し直す（種類: day early late long_day night post_night evening deep_night off paid_leave other_leave training meeting business_trip health_check am_leave pm_leave）。
- 表の形をうまく判定できないときだけ `$K inspect 前月.xlsx` で確認し、`--sheet / --header-row / --name-col / --prev-month` を指定する。
- 前月のExcelがない場合は `init --month ...` のあと `edit` の `staff_add` で職員を登録する（夜勤方式は `--shift two_shift|three_shift|mixed`）。
- **たたき台を先に作ってから**確認事項を聞く。前月から推定できない項目（リーダー可・新人・職種・夜勤回数など）は「要確認」として残るので、`$K show --unconfirmed` の要約をもとに**まとめて**質問する（1人ずつ聞かない）。答えをもらったら `edit`（`staff` / `confirm`）で反映。

### 2. 修正の依頼（「ここを直して」）
ユーザーの依頼を操作JSONの配列に変換し、**基本は `--regen` 付き**で実行する（変えた所を固定して、他のセルを最小限だけ自動調整）:
```bash
$K edit '[{"op":"cell","staff":"青木","date":"12","code":"休"},{"op":"cell","staff":"石川","date":"15-17","code":"日"}]' --regen
```
- 「他は触らないで」「そこだけ変えて」と言われたら `--regen` を付けない（違反は表示される）。
- 設定の変更（職員の条件・配置人数など）も同じ `edit --regen` で勤務表まで調整できる。全部作り直したいと言われたら `generate`、別案なら `generate --seed 2`。
- 何が自動で変わったか（「自動で調整した他のセル」）は必ず短く伝える。

### 3. ルールに反する変更（無理やり変更）
`edit` が「ルールに反します（force:true で強制できます）」と返したら、**理由を伝えて本当に変更するか確認**する。ユーザーが「それでもいい」「無理やりでいい」と言ったら同じ操作に `"force":true` を付けて実行する。強制したセルは赤い▲で表示され、違反は「注意」扱いになる。

### 4. 手で直したファイルを受け取ったとき
```bash
$K restore 直した.xlsx     # .csv / 以前のHTML も可。別チャットで続きをするときも同じ
```
読み戻した手修正は固定される。違反が出たら「他のセルを調整してよいか」聞いて `$K generate --keep`。

### 5. その他
- 設定の一覧を確認したい: `$K show`（職員個別は `--staff 名前`、全員は `--full`）。見やすい一覧はHTMLの「設定一覧」タブにあるので、それを案内する。
- 出し直し: `$K render` ／ チェックだけ: `$K check`

## 操作JSON（よく使うもの）

| 依頼の例 | 操作 |
|---|---|
| 青木さん12日を休みに | `{"op":"cell","staff":"青木","date":"12","code":"休"}` |
| 12〜15日を夜勤なしに（希望） | `{"op":"request","staff":"青木","date":"12-15","code":"!夜","level":"prefer"}` |
| 20日に有休 / 研修 | `{"op":"request","staff":"青木","date":"20","code":"有"}`（有休・研修などは自動で確定予定） |
| 10日は休み希望（できれば） | `{"op":"request","staff":"青木","date":"10","code":"休","level":"prefer"}` |
| 夜勤不可にする | `{"op":"staff","staff":"森","set":{"canDo":"-夜"}}` |
| 夜勤リーダーできる | `{"op":"staff","staff":["青木","石川"],"set":{"nightLeader":true}}` |
| 夜勤は月4〜5回 | `{"op":"staff","staff":"青木","set":{"limits":{"夜":[4,5]}}}` |
| 土日祝は勤務しない / 毎週水曜休み | `{"op":"staff","staff":"森","set":{"ngDays":"土日祝","offWeekdays":"水"}}` |
| 公休を11日に（個人 / 病棟全体） | `{"op":"staff","staff":"森","set":{"daysOff":11}}` / `{"op":"ward","set":{"defaultDaysOff":11}}` |
| 土日祝の日勤は7人 | `{"op":"staffing","days":"土日祝","band":"日勤","set":{"min":7}}` |
| 5日だけ日勤10人 | `{"op":"staffing","days":"5","band":"日勤","set":{"min":10}}` |
| AさんとBさんを同じ夜勤にしない | `{"op":"pair","staff":["A","B"]}` |
| 準夜の翌日に日勤を入れない | `{"op":"forbid","seq":["準","日"]}` |
| 職員を追加 / 削除 | `{"op":"staff_add","name":"新人 太郎","copyFrom":"林","newcomer":true}` / `{"op":"staff_remove","staff":"森"}` |
| 確認済みにする | `{"op":"confirm","staff":"all"}`（項目だけ: `"fields":["dayLeader"]`） |

- `staff` は姓だけ・「さん」付きでも可。複数人は配列、全員は `"all"`。
- `date` は `12` `1/12` `2027-01-12` `12-15` `3,5,7` `毎週水` `土日祝` `平日` `all`。
- `code` は勤務記号（記号はその病棟のもの。`$K show` の「使用中の記号」）。`休み/夜勤/日勤` などの言葉でも可。
- 全操作の詳細（勤務記号の追加・期間変更・前月末の勤務など）は `references/ops.md` を読む。

## 返答のテンプレート
```
1月の勤務表のたたき台を作りました（25人）。
・ルール違反 0件 / 希望どおりでない 1件（上田さん10日の休み希望→日勤）
・確認してほしい設定: 日勤リーダーができる人、新人、夜勤回数の目安（前月から推定）
📎 勤務表（HTML）/ Excel / CSV
```
人手不足の警告（⚠ 人手が足りない見込み）が出たら、その数字と対策の例をそのまま短く伝え、どれにするか聞く。

## フォーマット外の要望（どうしても必要なとき）
HTMLの見た目や列構成はテンプレート固定。ユーザーが**はっきり求めたときだけ**、出力済みHTML/Excelのコピーに小さな後加工（Pythonで該当部分だけ置換）をしてよい。その際「次に作り直すと元の形式に戻る」と伝える。勤務表の中身そのものは必ず `edit` で変える。
