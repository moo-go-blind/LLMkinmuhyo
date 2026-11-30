# 操作JSON 全カタログ

`$K edit '<JSON配列>' [--regen]`（長いときは `--file ops.json`）。
すべて検証してから一括反映。1つでもエラーがあれば何も変えずにエラー内容を返すので、直して再実行する。

## 共通の書き方

- `staff`: `"青木"` / `"青木さん"` / `"青木 花子"` / `["青木","石川"]` / `"all"` / `{"job":"care"}`（条件指定）
- `date`: `12` `1/12` `2027-01-12` `12-15` `12〜15` `1/30-2/2` `3,5,7` `毎週水` `毎週土日` `土日祝` `平日` `all`
- `code`: 病棟の勤務記号。`休み` `公休` `夜勤` `日勤` `明け` `有休` などの言葉も可。`!夜` は「夜以外」。

## 勤務表のセル

| op | 項目 | 説明 |
|---|---|---|
| `cell` | `staff, date, code, force?` | 直接その勤務にして**固定**。夜勤を入れると翌日以降の明け・休みも自動。ルール違反ならエラー（`force:true` で強制）。 |
| `unlock` | `staff, date` / `all:true` | 固定を外す（次の `generate --keep` で動かせるようになる） |

## 希望・確定予定

| op | 項目 | 説明 |
|---|---|---|
| `request` | `staff, date, code, level?, memo?` | level: `fixed`(確定予定) `absolute`(絶対) `prefer`(できれば) `possible`(可能なら)。有休・研修・出張・会議・健診・半休は省略時 `fixed`。それ以外の省略時は `prefer`。 |
| `request` | `staff, date, remove:true` | その日の希望・予定を削除 |

## 職員

| op | 項目 | 説明 |
|---|---|---|
| `staff` | `staff, set:{...}` | 職員設定の変更（下表）。変更した項目は「要確認」から外れる。 |
| `staff_add` | `name, copyFrom?, after?, ...項目` | 追加。`copyFrom` で他の職員の設定を複製。 |
| `staff_remove` | `staff` | 削除（希望・勤務表の行も消える） |
| `confirm` | `staff, fields?` / `ward:true` | 推定値を「確認済み」にする |
| `pair` | `staff:[A,B], scope?, remove?` | 同じ勤務に入れない組み合わせ。scope: `night`(既定・夜勤系のみ) / `all` |
| `prior` | `staff, codes` | 前月末の勤務（右端が前日、最大7日）。例 `"codes":"日日夜明"` |

`staff.set` の項目:

| 項目 | 値の例 | 意味 |
|---|---|---|
| `name` | `"青木 花子"` | 名前の変更 |
| `job` | `nurse` / `care`（看護師/介護職） | 職種 |
| `employment` | `full` / `part`（常勤/非常勤） | 雇用 |
| `newcomer` `dayLeader` `nightLeader` | `true/false` | 新人・日勤リーダー可・夜勤リーダー可。`leader:true` で両方 |
| `canDo` | `["日","夜"]` / `"+早,-夜"` / `"all"` | できる勤務（ソルバーが割り当てる勤務） |
| `ngDays` | `"土日祝"` / `["sat","sun","holiday"]` / `"平日"` | 勤務しない曜日 |
| `offWeekdays` | `"水"` / `"月金"` | 毎週の固定休 |
| `daysOff` | `11` / `null` | 公休数（null=病棟の標準） |
| `limits` | `{"夜":[4,5], "土日祝":[null,4], "早":2}` / `{"夜":null}` | 回数の下限・上限（nullで解除） |
| `maxConsecutive` | `4` / `null` | 個人の最大連勤 |
| `start` `end` | `"2027-01-15"` | 在籍期間（途中入職・退職） |
| `note` | `"育児短時間"` | メモ |

## 配置人数・病棟・期間

| op | 項目 | 説明 |
|---|---|---|
| `staffing` | `days, band \| code, set:{min,max,nurseMin,careMin,leaderMin,newcomerMax}`, `remove?` | days: `平日` `土日祝` `毎日` または日付（特定日だけ）。band: `日勤` `準夜` `夜勤`。code 指定で「早出は1人」など記号別人数。 |
| `ward` | `set:{name, maxConsecutiveWorkDays, nightAfterRest, defaultDaysOff, shiftSystem}` | 病棟全体のルール。`defaultDaysOff:null` で「土日祝の数」 |
| `period` | `set:{start,end}` / `set:{addHolidays:"1/4"}` / `removeHolidays` / `holidays` | 期間変更（勤務表は作り直し）・祝日扱いの追加/削除（年末年始など） |
| `forbid` | `seq:[前,後], remove?` | 禁止の並び（例: 準→日） |
| `code` | `symbol, set:{name,start,end,bands,count,work,enabled,cost,color,symbol}` | 勤務記号の変更（`enabled:true` で早出などを使う） |
| `code` | `symbol, add:{name, kind, ...}` | 記号の追加。kind は下記 |

勤務記号の kind: `day` `early` `late` `long_day` `night`(2交代夜勤) `post_night`(明け) `evening`(準夜) `deep_night`(深夜) `off`(公休) `paid_leave` `other_leave`(夏休・特休など) `training` `meeting` `business_trip` `health_check` `am_leave` `pm_leave` `absent`

- `count`: 配置人数への数え方（1人分=1、半日=0.5、研修で病棟にいない=0）
- `bands`: 数える時間帯 `["day"]` `["evening","night"]` など
- `cost`: ソルバーが使いたがらない度合い（早出・遅出は8。必要人数がある時だけ使われる）

## 前月Excelの取り込みオプション（init / import-prev）

対応形式: `.xlsx` `.xlsm` `.csv` `.tsv` `.txt`（UTF-8/Shift_JIS、カンマ/タブ自動判定）、文字の入った `.pdf`（pdfplumber がある環境）、`.xls`（xlrd がある環境）。
画像・スキャンPDFは `references/transcribe.md`（`prev-template` → `image-tiles` → 書き起こし → `--transcribed`）。

`--sheet 名前|番号` `--header-row 行` `--name-col 列番号(A=1)` `--prev-month YYYY-MM` `--map 記号=種類`（複数可、`--map 夏=other_leave --map ◇=日`）`--blank-unknown`（空欄を公休とみなさない）`--transcribed`（AIが書き起こしたCSV。空のセルを書き漏れとして報告し、職員ごとの回数を表示）`--append`（import-prev で既存職員を残す）

取り込み時の検算: 元の表に「日勤数」「夜勤数」などの集計行があれば日ごとに突き合わせる。夜勤→明けの並びが崩れている所も報告する。

推定するもの: 職員名・職種（職種列があれば）・できる勤務・夜勤回数（前月±1）・土日祝勤務しない人・毎週の固定休・公休数の個人差・リーダー（「夜L」などの印があれば）・最大連勤・明けの翌日休み・配置人数（前月の少ない日を基準）・前月末7日（月初の連勤・明け）。
推定したものは「要確認」になる。

## 生成オプション

`generate [--seconds 20] [--seed N] [--keep] [--reset]`
- `--keep`: 今の勤務表をなるべく保って調整（変更セル数が少なくなるよう最適化）
- `--seed`: 別案
- `--reset`: 手修正の固定をすべて外して作り直す
- 時間制限のある環境では `--seconds 8` などに短くしてよい（品質は少し下がる）

## 評価の優先順位（ソルバー）

1. 夜勤帯の人数 > 公休数 > 日勤帯の人数・リーダー・新人上限・勤務可否・禁止の並び・連勤・回数上下限（ここまで「ルール違反」）
2. 組み合わせNG > できれば希望 > 可能なら希望 > 夜勤・土日回数の公平 > 長い連休・飛び石勤務を避ける > 日ごとの人数の偏り
3. `--keep` 時は変更セル数
