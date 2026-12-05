# スクリプト単体実行・ファイル構成（開発者・CLI 利用者向け）

同梱の Python スクリプトは AI を通さずに単体でも実行できます。Python 3.9 以降の標準ライブラリのみで動作するため、追加パッケージのインストールは不要です（macOS / Linux では `python3` を使用してください）。

## コマンド一覧

機械処理や AI との連携では `--json` を付けると JSON 形式で出力できます。

```bash
# 1. 表記誤り・混在・文字数・引用連番・個人情報疑いの検査（.docx / .md / .txt）
#    --lang ja が既定（英語専用ルールを実行しない）。英文原稿は --lang en を指定
python skills/ronbun-md/scripts/check_docx.py lint manuscript.md --lang ja --json
python skills/ronbun-md/scripts/check_docx.py lint manuscript_en.docx --lang en --json
python skills/ronbun-md/scripts/check_docx.py lint draft.docx --strict

# 2. Word（.docx）の提出前監査（lint + 赤字下線・変更履歴・ヘッダー/フッター/コメント）
python skills/ronbun-md/scripts/check_docx.py audit revised.docx --lang ja --json

# 3. 投稿規定の上限照合（要旨のみは --abstract-only、英文誌の語数上限は --count words）
python skills/ronbun-md/scripts/check_docx.py limits manuscript.docx --abstract-max 400 --main-max 6000 --refs-max 15 --figures-max 6 --json
python skills/ronbun-md/scripts/check_docx.py limits manuscript_en.docx --count words --abstract-max 250 --main-max 3000 --refs-max 30 --figures-max 6 --json

# 4. Word の変更履歴付き書き出し（伏せた個人情報があれば --scrub-file で残存検査）
python skills/ronbun-md/scripts/check_docx.py dump manuscript.docx --plain > revised.txt
python skills/ronbun-md/scripts/check_docx.py redline manuscript.docx revised.txt manuscript_redline.docx --scrub-file scrub.json

# 5. 改訂前後の差分検証（数値・DOI 変動抽出付き）・赤字下線の解除
python skills/ronbun-md/scripts/check_docx.py diff old.docx new.docx --json
python skills/ronbun-md/scripts/check_docx.py clean revised_marked.docx revised_clean.docx

# 6. PubMed / Crossref / J-STAGE / JaLC での書誌照合・整形（無料・API キー不要）
python skills/ronbun-md/scripts/verify_citations.py lookup --pmid 33301246 --style vancouver --max-authors 6 --json
python skills/ronbun-md/scripts/verify_citations.py lookup --doi 10.1056/NEJMoa2035389 --style ama --json
python skills/ronbun-md/scripts/verify_citations.py batch refs.txt --style jp-vancouver --max-authors 3 --json

# 7. 念入りモード点検結果・査読管理メモの JSON 検証・原稿照合・Markdown 出力
python skills/ronbun-md/scripts/structured_io.py validate-findings audit_findings.json
python skills/ronbun-md/scripts/structured_io.py check-facts fact_sheet.json revised.docx --json
python skills/ronbun-md/scripts/structured_io.py render-tracker rebuttal_tracker.json
```

### 出力の見方

- `check_docx.py lint`: `[WARN]` は誤り・原稿内の混在・個人情報疑い、`[INFO]` は雑誌や領域の流儀に属する表記（原稿内で一貫していれば修正不要）。
- `verify_citations.py batch`: 1 行 1 件（PMID・DOI・標題・引用文字列いずれも可）を受け取り、行内に PMID や DOI があれば検索より優先して照合します。結果は「照合済み」「候補・要確認」「該当なし」の 3 区分です。「候補・要確認」は近い論文が見つかっただけの状態なので、PMID か DOI を調べて `lookup` で引き直してください。

## ファイル構成

```text
.
├── README.md
├── CHANGELOG.md
├── LICENSE
├── CONTRIBUTING.md
├── prompt-lite.md                          # ブラウザAI向け1枚コピペ版
├── prompt-verify.md                        # 別チャットで照合する検証用プロンプト
├── skills/ronbun-md/
│   ├── SKILL.md                            # スキル本体（安全条件・基本方針・手順・報告形式）
│   ├── references/
│   │   ├── editing-rules.md                # 推敲ルール集（和文: 誤り・表記統一・略語・AI臭・確認点）
│   │   ├── editing-rules-en.md             # 英文医学論文向け推敲ルール集（語法・時制・米英表記・AI臭）
│   │   ├── renamed-terms.md                # 16領域の改称病名・菌名・分類・遺伝学用語対照表
│   │   ├── docx-and-limits.md              # 投稿規定確認・上限照合・Word変更履歴・Python案内
│   │   ├── preference-cards.md             # 既定値・流派差・初稿執筆時の作法
│   │   ├── citation-styles.md              # 参考文献の照合手順・様式
│   │   ├── multi-pass.md                   # 念入りモード（別文脈での整合点検・最終検証）
│   │   └── rebuttal-and-audit.md           # 査読回答書・管理メモ・統計チェック・投稿前監査
│   ├── profiles/specialties/_template.md   # 診療科別モジュールの雛形
│   └── scripts/
│       ├── check_docx.py                   # 原稿点検・字数計測・差分・赤字解除・Word変更履歴
│       ├── verify_citations.py             # 公式DB書誌照合・整形
│       └── structured_io.py                # 念入り点検・査読管理メモの JSON 検証・照合・整形
├── docs/
│   ├── cli-and-scripts.md                  # 本ファイル（スクリプト単体実行・ファイル構成）
│   ├── design-notes.md                     # 設計の根拠・出典・検証履歴
│   ├── known-issues.md                     # 既知の課題と検証の限界
│   └── images/                             # 手順説明用の画面キャプチャ
├── evals/                                  # 編集方針の検証見本・自動採点・CLI ランナー
├── tests/                                  # 自動テスト
└── .github/
    ├── ISSUE_TEMPLATE/                     # プライバシー確認付き Issue フォーム
    └── workflows/test.yml                  # CI（Python 3.9 / 3.12、Linux / Windows / macOS）
```
