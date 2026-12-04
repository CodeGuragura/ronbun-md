# 査読対応・統計チェック・模擬査読・投稿前チェック

査読対応（Rebuttal）、原著・観察研究の統計監査、模擬査読（悪魔の代弁者）、投稿前チェック時に読む。下の `<skill>` は `SKILL.md` があるディレクトリを指す。

## 1. 先祖返り・却下案再提案を防ぐ2つの管理メモ（JSON 正本推奨）

複数回の改訂では AI が以前の表現へ戻したり、著者が却下した提案を再提示しやすい。査読対応時は次の2つのメモを維持する。Python が使える環境では JSON ファイル（`fact_sheet.json` / `rebuttal_tracker.json`）を正本として管理すると、改訂後原稿からの数値・略語の脱落を `structured_io.py` で機械照合でき、Markdown への整形も自動化できる（チャット環境では下の Markdown 形式をそのまま使う）。

### A. 事実固定メモ（Clinical Fact Sheet）
要約・本文・表・図説明・回答書の唯一の正本。

- **JSON 正本（推奨・CLI/エージェント環境）**:
```json
{
  "patient_or_cohort": "60歳代女性（匿名化済み）",
  "timeline": ["20XX年X月初診", "初診3日前(発症)", "初診2日後(治療開始)", "初診14日後(退院)"],
  "key_numbers": [
    {"label": "Hb", "value": "8.4", "unit": "g/dL"},
    {"label": "Cr", "value": "1.9", "unit": "mg/dL"}
  ],
  "ethics_and_consent": "文書同意取得済み（画像掲載含む）",
  "abbreviations": [
    {"abbr": "PSL", "full": "prednisolone"}
  ]
}
```
```bash
python <skill>/scripts/structured_io.py check-facts fact_sheet.json <改訂原稿> --json
python <skill>/scripts/structured_io.py render-facts fact_sheet.json
```

- **Markdown 形式（チャット環境・提示用）**:
```markdown
## Clinical Fact Sheet (正本)
- 患者背景: [年代・性別、匿名化済み]
- 時系列: 20XX年X月初診 / 初診○日前(発症) / 初診○日後(治療開始) / 初診○日後(退院)
- 主要数値(単位・測定条件含む): [例: Hb 8.4 g/dL, Cr 1.9 mg/dL, n=120]
- 倫理・同意: [文書同意(画像掲載含む) / 倫理委員会承認番号: XXXX]
- 確定済み略語: [略語 = フルスペル]
```

### B. 査読対応トラッカー（Reviewer Response Tracker）

- **JSON 正本（推奨・CLI/エージェント環境）**:
```json
{
  "items": [
    {
      "id": "R1-1",
      "reviewer": "Rev 1",
      "summary": "鑑別疾患の追加",
      "action": "採用(考察第2段落へ2文追記)",
      "location": "[要実測: Word PDF で確認]",
      "rejected_or_locked": "追加検査は未施行のため推測は書かない"
    }
  ]
}
```
```bash
python <skill>/scripts/structured_io.py render-tracker rebuttal_tracker.json
```

- **Markdown 形式（チャット環境・提示用）**:
```markdown
| ID | 査読者 | 指摘要約 | 対応方針(採用/反論/回答書のみ) | 改訂箇所(頁・行) | 却下・維持した判断(再提案禁止) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| R1-1 | Rev 1 | 鑑別疾患の追加 | 採用(考察第2段落へ2文追記) | [要実測: Word PDF で確認] | 追加検査は未施行のため推測は書かない |
```

## 2. Point-by-Point Rebuttal（査読回答書）テンプレート

原則: **1指摘＝1ブロック**、**Minimal Diff（指摘箇所への最小修正）**、**感情的反論を避けデータと原典で応答**。頁・行番号は AI 側で推測せず `[要実測: Word書き出しPDFで確認]` を既定とし、修正箇所の強調は Word へ貼っても生タグが残らない `**太字**`（または「下線赤字箇所: `…`」）で示す。

### 和文誌テンプレート
```markdown
### 査読者1への回答

**コメント1**
> （査読コメント原文をそのまま引用）

**回答**
ご指摘ありがとうございます。[結論を1文で述べる: ご指摘に従い〇〇を追記いたしました／〇〇の理由により現行の記載を維持し、背景を下記にご説明いたします]。

[簡潔な医学的根拠・説明。未読文献を読了したかのように書かない]

**修正箇所**: 本文 [要実測: Word書き出しPDFで確認]（該当節: ○○）
- 修正前: 「……」
- 修正後: 「……**追記・修正部分**……」（※提出時は投稿規定に従い赤字下線等に整形）
```

### 英文誌テンプレート
```markdown
### Response to Reviewer 1

**Comment 1**
> [Paste original reviewer comment verbatim]

**Response**
We thank the reviewer for this insightful comment. [State the action clearly in one sentence: We have revised the manuscript to... / We respectfully retained the original phrasing because...]

[Provide concise, evidence-based justification.]

**Location of revision**: [To be measured on Microsoft Word exported PDF], Section [Methods/Results/Discussion].
- **Before**: "..."
- **After**: "...**revised text**..."
```

## 3. 模擬査読（悪魔の代弁者）ルーブリック

執筆した会話とは別の新しい会話で行うと見落としが減る。次の5観点で指摘する。

1. **臨床・科学的妥当性（Major）**: 有力な鑑別・交絡因子の抜け、陰性所見・未施行検査理由・測定条件の不足、限界を超えた因果断定・Spin
2. **方法論・EQUATOR 準拠（Major）**: 研究種別に合う公式チェックリストをその場で確認、統計手法・効果量・95%CI・P値提示・Table 1 の扱い
3. **論理構造（段落逆アウトライン）**: 各段落の主張を1行要約し、論理の飛び・重複・序論の問いと結論のズレを検証
4. **4点横断整合と引用健全性（Minor〜Major）**: 要約・本文・表・図説明の数値・単位・経過・略語の一致、引用の偏り・未照合・未読断定の有無
5. **倫理・匿名化・投稿規定（Mandatory）**: 間接的な個人特定リスク、同意範囲、倫理承認番号・適応外使用手続きの不備

出力形式: **Major Comments / Minor Comments / 段落逆アウトライン / 採択確度を上げる最優先3手**。

## 4. 原著・観察研究の統計チェック観点（書き換えず確認・選択肢で尋ねる）

- 観察研究での因果表現（「低下させる」「予防する」→「関連する」が適切）
- 主要評価項目が非有意なのに、副次項目や群内前後比較を結論の中心にしている（spin）
- 「有意差なし」を「差がない」「効果がない」と記載、P=0.06 等を「有意傾向」と記載、事後検出力の記載
- RCT のベースライン表に P値がある（CONSORT では非推奨のため確認）
- P値のみで効果量と95%CI がない、割合に分子／分母がない
- 平均 ± SD と中央値 [IQR] の使い分け、ばらつきに SE を使っている
- 原著・観察研究・システマティックレビューで Limitation の段落がない

## 5. 投稿前チェックのときだけ見る項目

日常の推敲では持ち出さない。「投稿前に確認してほしい」「監査してほしい」と頼まれたとき、または投稿直前だと分かっているときに見る。

- **報告基準**: 研究種別に合う基準（CARE、SCARE、STROBE、CONSORT 2025、PRISMA 2020、STARD、TRIPOD+AI）の公式チェックリストを EQUATOR Network でその場で確認して照合する（記憶で並べない）
- **匿名化**: 個人特定情報に加え、希少疾患×年代×地域×具体的年月の組み合わせで特定できないか（日付は「20XX年X月に初診」「初診6日後」等が無難。投稿規定を優先）
- **同意・倫理**: 症例報告の同意文（掲載・画像の範囲、取得方法）、観察研究の倫理審査承認番号とオプトアウト、適応外使用の院内手続き、利益相反（実態は著者に確認し AI が断定しない）
- **引用文献の抄録照合**: 主要な引用について、本文が文献に言わせている数値や結論の向きを抄録（`verify_citations.py lookup --pmid <PMID> --json` や公式ページ）と照らし、食い違いがあれば書き換えず著者に確認する（抄録にない内容は誤りと断定しない）
- **AI 利用の開示**: 投稿直前の最終確認・カバーレター作成時のみ、投稿規定に合わせて1〜2文を提案する（使用ツール名・バージョン・用途は著者が実態に合わせて記入）
  - **和文誌用（例）**: 本論文の執筆補助（日本語推敲・構成整理・書誌書式整形）の一部に生成AI（[ツール名・モデル名]）を使用した。AIの出力はすべて著者が検証・編集しており、論文内容の正確性および完全性の最終責任は著者が負う。
  - **英文誌用（例）**: During the preparation of this manuscript, the authors used [Tool/Model name] solely for language editing, structural refinement, and reference formatting. After using this tool, the authors thoroughly reviewed, verified, and edited the content and take full responsibility for the integrity and accuracy of the publication.

### Word(.docx) の提出前監査・差分・赤字解除コマンド
```bash
python <skill>/scripts/check_docx.py audit <原稿.docx> [--blind] --json
python <skill>/scripts/check_docx.py diff <旧> <新> --json
python <skill>/scripts/check_docx.py clean <入力.docx> <出力.docx>
```

## 6. 報告の書き方（査読対応・投稿前チェック）

査読対応や投稿前チェックを頼まれたときは、推敲用の見出しの代わりに次の4見出しで報告する（模擬査読はセクション3の形式に従う。該当のない項目は省略）。

- **スクリプト確認（数字）**: `audit`/`diff`/`clean` の実測・警告件数（未実行なら未実行と明記）
- **読んで確認（範囲）**: 確認した節・報告基準・統計観点の範囲
- **修正した箇所**: 改訂した箇所の要約
- **著者の確認事項**: 同意・倫理・統計表現・未確定事項など著者の判断が要る点
