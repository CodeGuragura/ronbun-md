# ronbun-md

日本の医学論文（症例報告・原著・総説）の推敲、投稿規定チェック、参考文献の照合、査読対応を AI に手伝わせるためのプロンプト／スキル集です（英文誌は構成整理・AI臭除去・査読対応・文献整形に対応）。ChatGPT・Claude・Gemini のブラウザ画面でも、Claude Code などの CLI ツールでも使えます。

- **最短で試す**: [prompt-lite.md](https://raw.githubusercontent.com/CodeGuragura/ronbun-md/main/prompt-lite.md) をコピーして、普段のチャット冒頭に貼るだけ（5分・インストール不要）
- **ライセンス**: MIT（無料。AI サービス自体の利用料は各契約に準じます）

## できること

- **原稿の推敲**: 用語の誤用（予後と転帰、適応と適用など）、カルテ俗語（熱発、呼吸苦）、原稿内の表記ゆれ、AI 特有の回りくどい表現を直し、変更点を番号付きで一覧化します。元の文体や好みの表記は変えません。
- **原稿内の食い違い検出**: 要旨・本文・表・結語の数値や日数のズレ、計算の合わない割合を見つけ、勝手に書き換えずに選択肢で尋ねます。
- **投稿規定との照合**: 雑誌名を伝えると公式サイトの最新規定を確認し、字数・文献数・略語・様式を照合します。
- **参考文献の実在確認**: PubMed・Crossref・J-STAGE・JaLC（すべて無料・API キー不要）で書誌を照合し、指定様式に整えます。
- **査読対応と Word 変更履歴**: 査読コメントへの回答書作成・最小修正に対応します。CLI 環境では Word（`.docx`）を変更履歴付きで書き出せます。

## 使う前に必ず守ること

1. **個人情報は入力前に削除する**: 患者氏名・ID・生年月日・住所・受診日（日）・特定できる施設名は、AI に送る前に消してください。残っていた場合は出力時に伏せて知らせますが、その時点で AI サービス側へ送信済みになります。
2. **最終確認は著者が行う**: 専門用語の誤訂正や見落としは起こり得ます。文献が「照合済み」であっても、保証されるのは書誌の実在と正確さだけです。本文の主張を裏付けるかは必ず原典で確認してください。
3. **AI 利用の開示**: 多くの雑誌が開示を求めています。「投稿前の最終確認」を頼むと、投稿規定に沿った開示文の案を作成します。

## 3つの使い方

| 使い方 | 向いている人 | 必要な環境 | 目安 |
| :--- | :--- | :--- | :---: |
| **1. まず試す（コピペ）** | 初めて試す方・ソフトを入れられない病院 PC | ChatGPT / Claude / Gemini のブラウザ画面 | 5分 |
| **2. 登録して毎回使う** | 毎回コピペせず継続利用したい方 | 同上（機能により有料プラン） | 15分 |
| **3. 全機能を使う（CLI）** | 字数実測・文献自動照合・Word 変更履歴まで使いたい方 | Claude Code / Codex CLI / Gemini CLI / Cursor ＋ Python 3.9+ | 30分 |

迷ったら **1** から始めてください。**1** と **2** はインストール不要で、Python も要りません。

---

## 1. まず試す（コピーして貼るだけ）

1. [prompt-lite.md を開く](https://raw.githubusercontent.com/CodeGuragura/ronbun-md/main/prompt-lite.md)（テキストだけのページが開きます）。
2. 全文を選択してコピーします（Windows: `Ctrl+A` → `Ctrl+C` ／ Mac: `⌘+A` → `⌘+C`）。
3. ChatGPT・Claude・Gemini の新しいチャットに貼り付けて送信します。
4. 「準備完了です。メモや原稿を貼ってください」と返ったら、原稿と依頼内容を送ります。
   - 例: 「この症例報告の原稿を推敲してください。」
   - 例: 「○○学会雑誌に投稿予定です。推敲して投稿規定と照合してください。」
   - 例: 「AI が書いた下書きです。AI らしい表現と食い違いを確認してください。」
5. 修正後の原稿と、該当する報告だけが届きます。
   - **直した箇所**: 原稿に反映済みです。戻したい項目があれば「3 は戻して」と番号で伝えます。
   - **改稿案（承認待ち）**: 段落構成の変更や字数削減の案です。「1 を採用」と返したときだけ反映されます。
   - **選んでほしいこと**: 要旨と本文の食い違いなどです。「本文に合わせて」のように答えます。

上のリンクがうまく開けない場合は、ファイル一覧から `prompt-lite.md` を開き、右上の「Copy raw file」ボタンでコピーできます。

![ファイル一覧の prompt-lite.md をクリックする](docs/images/03-file-list.png)

![Copy raw file ボタンで全文をコピーする](docs/images/02-copy-raw-file.png)

> **見落としを減らすコツ**: 推敲の返答後に「点検」とだけ送ると、数値や節間の食い違いに絞って読み直します。さらに厳密に確かめるには、**別の新しいチャット**（できれば別サービスの AI）に [prompt-verify.md](https://raw.githubusercontent.com/CodeGuragura/ronbun-md/main/prompt-verify.md) と「元の原稿・推敲後の原稿・報告」を貼って照合してください。
>
> **この方法の限界**: ブラウザチャット単体では字数を正確に数えられず（概算表示）、文献データベースの自動照合も行えません。これらが必要な場合は **3** を使ってください。

---

## 2. 登録して毎回使う

### 2-A. Claude の「スキル」として登録する

1. このページ右上の緑色の「Code」→「Download ZIP」で保存し、`ronbun-md-main.zip` を展開します。

   ![緑の Code ボタンを押して Download ZIP を選ぶ](docs/images/01-download-zip.png)

2. 展開した `skills` フォルダ内の `ronbun-md` フォルダだけを ZIP に圧縮します。
   - Windows 11: 右クリック →「圧縮先」→「ZIP ファイル」
   - Windows 10: 右クリック →「送る」→「圧縮 (zip 形式) フォルダー」
   - Mac: 右クリック →「"ronbun-md" を圧縮」
3. Claude（claude.ai またはデスクトップアプリ）の設定で「コード実行（Code execution）」を有効にします。
4. 「カスタマイズ（Customize）」→「スキル（Skills）」→「＋」→「スキルをアップロード（Upload a skill）」で手順 2 の ZIP を登録し、有効化します（画面構成が変わった場合は [Claude 公式ヘルプ](https://support.claude.com/en/articles/12512180-use-skills-in-claude) を参照）。

以後は新しいチャットに原稿を添付して依頼するだけでスキルが動きます。

### 2-B. ChatGPT・Gemini・Claude の「プロジェクト / Gem / GPT」に登録する

1. 新しいプロジェクト（ChatGPT のプロジェクト・GPT、Gemini の Gem、Claude のプロジェクト）を作成します。
2. 「指示（カスタム指示）」欄に、[prompt-lite.md](https://raw.githubusercontent.com/CodeGuragura/ronbun-md/main/prompt-lite.md) の最初の `---` より下を貼り付けます。
3. 査読対応や文献様式整形も使う場合だけ、2-A 手順 1 で展開した `skills/ronbun-md/references/` の `rebuttal-and-audit.md` と `citation-styles.md` を「知識 / ファイル」へ追加します（日常の推敲のみなら不要。スクリプトは実行されません）。

---

## 3. 全機能を使う（Claude Code・Codex CLI・Gemini CLI・Cursor）

パソコン上のファイルを直接扱える AI ツールで使うと、次の 3 つがスクリプトで自動実行されます。

- 要旨・本文の字数、文献数、図表数の実測と投稿規定の上限判定
- PubMed・Crossref・J-STAGE・JaLC による参考文献の一括照合
- Word 原稿（`.docx`）の変更履歴付き書き出し（取り消し線が削除、下線が追加。Word の「校閲」タブで 1 件ずつ承諾・元に戻すができます）

![Word で開いた変更履歴つきの原稿](docs/images/04-word-tracked-changes.png)

### セットアップ手順

1. **Python 3.9 以上の確認**（標準ライブラリのみで動作、追加パッケージ不要）
   - **Windows**: PowerShell で `python --version` を実行。3.9 以上が出れば完了です。Microsoft Store が開いた場合は、そのまま「Python」の最新版を入手して PowerShell を開き直してください（管理者権限不要）。
   - **Mac**: ターミナルで `python3 --version` を実行。開発者ツールの案内が出たらインストールします。
   - うまく入らない場合は [python.org](https://www.python.org/downloads/) から導入します（Windows は最初の画面で「Add python.exe to PATH」にチェック）。
   - Python がなくても推敲自体は動きます（字数実測・自動照合・Word 変更履歴のみ未実行と報告されます）。

2. **スキルの配置**（どちらか一方）
   ```bash
   # 方法ア: コマンドで導入（Node.js が必要）
   npx skills add CodeGuragura/ronbun-md

   # 方法イ: ダウンロードしたフォルダから手動コピー
   cp -r skills/ronbun-md ~/.claude/skills/     # Claude Code
   cp -r skills/ronbun-md ~/.codex/skills/      # Codex CLI
   cp -r skills/ronbun-md ~/.gemini/skills/     # Gemini CLI
   ```

3. **実行例**（原稿のあるフォルダでツールを起動して依頼）
   - 「`manuscript.docx` を日本臨床外科学会雑誌に投稿予定です。推敲して Word の変更履歴付きで返してください。」
   - 「`refs.txt` の文献を照合し、和文誌の様式（著者 3 名まで）に整えてください。」

---

## 頼み方の例

| 目的 | 入力例 |
| :--- | :--- |
| 推敲する | この症例報告の原稿を推敲してください。 |
| 投稿規定と照合する | ○○誌に投稿予定です。推敲して投稿規定に合っているか確認してください。 |
| AI の下書きを整える | AI に書かせた下書きです。AI らしい表現と矛盾を直してください。 |
| メモから初稿を書く | このメモから和文誌向けの症例報告の初稿を書いてください。 |
| 査読に対応する | 査読コメントと原稿です。回答書を作り、指摘箇所だけ最小限に直してください。 |
| 文献を照合する | この文献リストが実在するか確認して様式を整えてください。 |
| 投稿前の最終点検 | 投稿前の最終確認をしてください。同意・倫理・統計表現も見てください。 |
| 見落としを減らす（CLI） | この原稿を念入りに推敲してください。 |
| 見落としを減らす（チャット） | 推敲の返答後に「点検」と送る。 |

投稿先が決まっている場合は、最初に雑誌名を伝えると公式サイトの最新規定を優先して照合します（検索できない環境では該当部分の貼付を求められます）。

---

## 推敲の基準（例と境界）

### 入出力の例（架空の症例）

入力:
> 50才男性。熱発と呼吸苦を認め、採血でCRPの著明な上昇(12.4mg/dl)を認めた。高度の貧血(Hb 5.2 g/dL)があり、術後合併症はなかった。

出力:
> 50歳男性。発熱と呼吸困難を認め、採血でCRPの上昇(12.4 mg/dL)を認めた。高度の貧血(Hb 5.2 g/dL)があり、術後合併症はなかった。
>
> **直した箇所**
> 1. 才 → 歳（用字の誤り）
> 2. 熱発 → 発熱、呼吸苦 → 呼吸困難（カルテ俗語）
> 3. 12.4mg/dl → 12.4 mg/dL（原稿内で g/dL と混在していたため統一）
> 4. 著明な上昇 → 上昇（数値が併記されている強調語）

「〜を認めた」という医師文体、重症度評価の「高度の貧血」、標準用語の「術後合併症」は著者の表現として残します。

### 3区分の線引き

| 区分 | 扱う内容 |
| :--- | :--- |
| **直して返す**（番号一覧付き） | 用語の誤用・カルテ俗語・誤字、原稿内で混在している表記の統一、未定義略語の正式名称補完、日まである患者日付の伏せ字、投稿規定の明示表記、読みにくい文の整理、AI の会話痕跡・定型表現・遠回しな説明の具体化 |
| **改稿案を示す**（承認待ち） | 段落の組み替え、字数上限に合わせた短縮案、一般論の後ろに埋もれた考察の核心を冒頭へ移す案（1件） |
| **選択肢で尋ねる**（書き換えない） | 要旨・本文・表・結語の食い違い、計算の合わない割合・合計、多義語（「胸苦」など）、根拠が原稿にない抽象文、考察の主張を支える出所不明の伝聞、引用番号と文献リストのズレ |
| **触らない** | すでに明快な文、医師文体／平易文体・一人称などの好み、原稿内で一貫している表記（`我々`、`mg/dl`、1桁全角数字など）。原稿にない解釈や「希少」「本邦初」の評価は足しません |

### Word 変更履歴（`redline`）と個人情報の扱い

- 文献管理ソフト（EndNote など）の引用、図、脚注、ブックマークを含む段落は破損防止のため自動編集せず、変更前後を別記して Word 上での手動反映を案内します。
- 伏せた氏名・施設名・日付は変更履歴（削除履歴）に残さず直接置換します。`--scrub` / `--scrub-file` で渡した語が書き出しファイル内に 1 か所でも残っていれば警告と終了コード 1 で止めます。

---

## よくある質問

**どの雑誌の投稿規定に対応していますか？**
雑誌別の規定は同梱していません。指定された雑誌の公式サイトから最新の規定をその場で確認し、確認できなかった項目は「未確認」と明記します。報告基準（CARE・STROBE・CONSORT など）も同様に公式チェックリストを参照します。

**直せていない課題や検証の限界はありますか？**
背景と検証履歴は [docs/design-notes.md](docs/design-notes.md)、既知の不具合と検証の限界は [docs/known-issues.md](docs/known-issues.md) に隠さず記録しています。ルールの本体は [skills/ronbun-md/references/editing-rules.md](skills/ronbun-md/references/editing-rules.md) です。

---

## スクリプトを直接使う（Python 3.9+・追加導入不要）

Windows は `python`、macOS / Linux は `python3` を使ってください。AI 連携や機械処理向けには `--json` オプションを付けて JSON 出力できます。

```bash
# 1. 表記誤り・混在・文字数・引用連番・個人情報疑いの検査（.docx / .md / .txt）
python skills/ronbun-md/scripts/check_docx.py lint manuscript.md --json
python skills/ronbun-md/scripts/check_docx.py lint draft.docx --strict

# 2. Word（.docx）の提出前監査（lint ＋ 赤字下線・変更履歴・ヘッダー/フッター/コメント）
python skills/ronbun-md/scripts/check_docx.py audit revised.docx --json

# 3. 投稿規定の上限照合（要旨のみの原稿は --abstract-only）
python skills/ronbun-md/scripts/check_docx.py limits manuscript.docx --abstract-max 400 --main-max 6000 --refs-max 15 --figures-max 6 --json

# 4. Word の変更履歴付き書き出し（伏せた個人情報があれば --scrub-file で残存検査）
python skills/ronbun-md/scripts/check_docx.py dump manuscript.docx --plain > revised.txt
python skills/ronbun-md/scripts/check_docx.py redline manuscript.docx revised.txt manuscript_redline.docx --scrub-file scrub.json

# 5. 改訂前後の差分検証（数値・DOI 変動抽出付き）・赤字下線の安全解除
python skills/ronbun-md/scripts/check_docx.py diff old.docx new.docx --json
python skills/ronbun-md/scripts/check_docx.py clean revised_marked.docx revised_clean.docx

# 6. PubMed / Crossref / J-STAGE / JaLC の書誌照合・整形（API キー不要）
python skills/ronbun-md/scripts/verify_citations.py lookup --pmid 33301246 --style vancouver --max-authors 6 --json
python skills/ronbun-md/scripts/verify_citations.py lookup --doi 10.1056/NEJMoa2035389 --style ama --json
python skills/ronbun-md/scripts/verify_citations.py batch refs.txt --style jp-vancouver --max-authors 3 --json

# 7. 念入り点検・査読管理用の中間 JSON 検証・原稿照合・Markdown 出力
python skills/ronbun-md/scripts/structured_io.py validate-findings audit_findings.json
python skills/ronbun-md/scripts/structured_io.py check-facts fact_sheet.json revised.docx --json
python skills/ronbun-md/scripts/structured_io.py render-tracker rebuttal_tracker.json
```

- `lint`: `[WARN]` は誤り・混在・個人情報疑い、`[INFO]` は雑誌や領域の流儀（原稿内で一貫していれば修正不要）。
- `verify_citations.py batch`: 1 行 1 件（PMID・DOI・標題・引用文字列いずれも可）。行内の PMID / DOI を検索より優先して照合し、結果を「照合済み」「候補・要確認」「該当なし」の 3 区分で返します。「候補・要確認」は近い論文が出ただけなので、PMID / DOI を調べて `lookup` で引き直してください。

## ディレクトリ構成

```text
.
├── README.md
├── CHANGELOG.md
├── LICENSE
├── CONTRIBUTING.md
├── prompt-lite.md                                # ブラウザAI向け1枚コピペ版
├── prompt-verify.md                              # 別チャットで照合する検証用プロンプト
├── skills/ronbun-md/
│   ├── SKILL.md                                  # スキル本体（不変条件・基本方針・手順・報告テンプレート）
│   ├── references/
│   │   ├── editing-rules.md                      # 推敲ルール集（A誤り／B表記統一／略語／C AI臭・遠回し／D確認）
│   │   ├── docx-and-limits.md                    # 投稿規定確認・最終照合・Word変更履歴・Python案内
│   │   ├── preference-cards.md                   # 既定値・確認カード・流派差・初稿執筆の作法
│   │   ├── citation-styles.md                    # 参考文献の照合手順・様式・報告形式
│   │   ├── multi-pass.md                         # 念入りモード（別文脈の整合点検・最終検証 JSON 連携）
│   │   └── rebuttal-and-audit.md                 # 査読回答書・事実固定メモ/トラッカー・統計チェック・投稿前監査
│   ├── profiles/
│   │   └── specialties/_template.md              # 診療科別モジュール雛形
│   └── scripts/
│       ├── check_docx.py                         # .docx/.md/.txt 点検・字数計測・差分・赤字解除・変更履歴
│       ├── verify_citations.py                   # PubMed/Crossref/J-STAGE/JaLC 書誌照合・整形
│       └── structured_io.py                      # 念入り点検・査読管理メモの JSON 検証・照合・整形
├── docs/
│   ├── design-notes.md                           # 設計の根拠・出典・検証履歴
│   ├── known-issues.md                           # 既知の課題と検証の限界
│   └── images/                                   # 手順説明用の画面キャプチャ
├── evals/                                        # 編集方針の検証見本・自動採点・CLI ランナー
├── tests/                                        # ユニットテスト
└── .github/
    ├── ISSUE_TEMPLATE/                           # プライバシー確認付き Issue フォーム
    └── workflows/test.yml                        # 自動テスト CI（Python 3.9 / 3.12、Linux / Windows / macOS）
```

## 改善への協力

用語誤用の追加、流派で分かれる論点、診療科別モジュール、スクリプト改善の提案は Issues または Pull Request で受け付けています。手順と注意点は [CONTRIBUTING.md](CONTRIBUTING.md) をご覧ください。
