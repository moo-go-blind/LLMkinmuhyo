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
| `pair` | `staff:[A,B], scope?, remove?` | 同じ時間帯に入れない組み合わせ（なるべく避ける）。scope: `night`(既定・準夜帯/夜勤帯) / `all`(日勤帯も。記号が違っても同じ時間帯ならNG) |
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

推定するもの: 職員名・職種（職種列があれば）・できる勤務・夜勤回数（前月の回数を今月の日数で換算して±1）・土日祝勤務しない人・毎週の固定休・公休数の個人差・リーダー（「夜L」などの印があれば）・リーダー必須か（前月に毎日リーダーがいた帯だけ必須）・最大連勤・明けの翌日休み・配置人数（前月の少ない日を基準）・前月末7日（月初の連勤・明け）。
配置人数（日勤）は、前月どおりだと来月に働ける延べ人数（全体・看護師）を超えるときだけ、平日・土日祝を同じ割合で下げる（夜勤は下げない）。要約に「前月どおりの人数…と推定しました」と「作る前にユーザーに確認すること（2点）」が出る。
月の途中から/途中までしか記号がない人（途中入職・退職）はその期間だけで推定し、1か月ずっと休暇（産休など）の人は今月も同じ休暇を確定予定にする（要約に ⚠ で出る）。
推定したものは「要確認」になる。

## 表示・ファイル

- `view --staff 青木[,石川]` / `view --date 15`（`15-17`・`毎週土` も可）: チャットで答える用の短い表示（ファイルは作らない）
- 出力は HTML・Excel・CSV を毎回作るが、渡すのは HTML だけ（Excel・CSV は頼まれたとき）。出力末尾の「ユーザーへの案内」を添える
- 全コマンド共通 `--open`（または環境変数 `KINMUHYO_OPEN=1`）: 作ったHTMLをブラウザで開く。ユーザーのパソコンで動くAI用。画面のないLinuxでは開かない

## 生成オプション

`generate [--seconds 40] [--seed N] [--keep] [--reset]`
- 数理計画（scipy の HiGHS）で解く。**必須ルールをすべて満たす表だけ**を出す。満たせなければ表を作らず終了コード3で
  「原因の目安」「いちばん近い案でも破るルール」「試算（これを変えれば作れる・操作JSONつき）」を返す（HTMLのチェック結果にも表示）。
- `--keep`: 今の勤務表をなるべく保って調整（変更セル数が少なくなるよう最適化）
- `--seed 2` など: 同じ条件で別の並びの案
- `--reset`: 手修正の固定をすべて外して作り直す
- `--seconds`: 計算時間の上限（既定40秒）。上限に達しても見つかった表はルールを満たしている（希望などが最適とは限らない）。「時間内に見つけられませんでした」なら延ばす
- `edit ... --regen` も同じ。作れない変更は反映しない（勤務表・設定とも元のまま）

## 必須ルールと「なるべく」

1. 必須（破らない）: 配置人数（上限・下限）・看護師/介護職/リーダーの最低人数・新人の上限・公休数・回数の上下限・最大連勤・禁止の並び・夜勤→明け→休み・勤務できない日/勤務・確定予定・絶対希望・固定したセル
   - ただしユーザーが `force:true` で強制したセルは「注意」扱い
   - リーダー可の人が1人も設定されていない帯は、リーダー人数の条件を使わない（設定すると必ず守る）
   - **前月から推定しただけ（要確認のまま）の設定**: 配置人数（病棟の要確認に staffing）・標準公休数（defaultDaysOff）・最大連勤（maxConsecutiveWorkDays）・
     職員ごとの公休数/回数の上下限（職員の要確認に daysOff/limits）。全部守れればそのまま、守れなければこれらだけ大きな罰つきで外し、
     外した所を [要確認]（level=estimate）として出す。夜勤系の人数不足は重く、不足は日ごとに散らす。`edit` で設定するか `confirm` すると以後は必須
2. なるべく（目的関数）: 組み合わせNG > できれば希望 > 可能なら希望 > 夜勤・土日回数の公平 > 長い連休・飛び石勤務を避ける > 日ごとの人数の偏り
3. `--keep` 時は変更セル数も少なく
