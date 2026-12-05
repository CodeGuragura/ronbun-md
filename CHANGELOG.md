# Changelog

## Unreleased

- **返すファイルの保存先を明記**: 推敲した原稿・変更履歴つき `.docx`・整えた文献リストは、元の原稿と同じフォルダに `<元の名前>_revised.*` で保存し、返答の最後にフルパスを示す（AI ツールの一時フォルダに完成品が置かれることがあったため）。伏せた語を書いた `scrub.json` は一時フォルダに置き、使い終えたら削除する。

- **略語の定義は未定義のものだけ補う**: 著者が書いた定義は書き換えず、繰り返さず、1回しか出ない略語でも削らない。補ったあと、節ごとに最初の出現に定義が1つだけあることを確かめる。報告では補った略語を1件にまとめて並べる（略語と正式名称の組はすべて載せる）。要旨で定義済みの略語を本文の初出でも定義したときは、その動作を報告に書き添える。

## v0.4.0 (2026-12-05)

- **医学用語・カルテ俗語・改称病名の拡充**
  - 全 16 領域の改称病名・菌名・分類・遺伝学用語（シェーグレン病、MASLD/MASH、免疫性血小板減少症、WHO/ILAE/DSM-5-TR、各専門科の改称病名、顕性/潜性遺伝など）を対照表（`references/renamed-terms.md`）と `check_docx.py lint` の確認候補（`INFO`・参考文献欄除外）に追加。
  - 頻出の誤変換・病棟略語・用字誤り・表記ゆれ混在チェックを拡充。
- **英文医学論文への対応（和文と分離）**
  - 英文向け推敲ルール `references/editing-rules-en.md` を追加。
  - `check_docx.py lint` / `audit` に `--lang ja|en`（既定 `ja`）を追加し、和文モードで英語専用ルールが動かないよう分離。`--lang en` で米英スペル混在・英語 AI 過剰語彙・英語改称病名を検査。
  - `check_docx.py limits` に `--count words`（語数上限判定）を追加。
- **スクリプト・JSON 連携の強化**
  - 念入り点検・査読管理メモの JSON 検証・原稿照合ツール `structured_io.py` を追加。
  - `check_docx.py diff --json`（数値・DOI 変動抽出）と `redline --scrub-file`（伏せた個人情報の残存検査）を追加。
- **ドキュメント・運用整理**
  - `README.md` を全面改訂し、CLI リファレンスを `docs/cli-and-scripts.md` へ分離。
  - `docs/known-issues.md` と GitHub Issue テンプレートを簡素化し、不要ファイル（`docs/design-notes.md`、未使用の `profiles/specialties/_template.md`）を削除。

## v0.3.7 (2026-12-04)

- `check_docx.py`: 研究期間・倫理承認番号の個人情報除外判定を精緻化（症例報告の入院日・投与日の検知を維持）。上付き引用番号と文献欄の境界判定、`strip-md` のコードブロック保護を修正。
- `verify_citations.py`: PMID 未登録時の DOI フォールバック照合、入力との相違表示（発行年・開始頁・共著者）、抄録長の上限管理を追加。

## v0.3.0 – v0.3.6 (2026-12-04)

- 推敲方針を「直す／改稿案を示す／選択肢で尋ねる」の 3 区分に整理し、雑誌や領域で一貫している表記を無理に変えない設計へ刷新。
- `check_docx.py` に投稿規定の上限照合（`limits`）、Word 変更履歴つき書き出し（`redline`）、Markdown 記号除去（`strip-md`）を追加。
- 念入りモード（`references/multi-pass.md`）と別チャット検証用 `prompt-verify.md`、自動テスト・評価基盤を追加。

## v0.1.0 – v0.2.1 (2026-12-03 – 2026-12-04)

- 初回公開。和文医学論文向けのスキル本体（`SKILL.md`）・1 枚コピペ版（`prompt-lite.md`）・査読対応テンプレートを整備。
- `check_docx.py`（表記・混在・引用連番・個人情報検知・`.docx` 監査）および `verify_citations.py`（PubMed / Crossref / J-STAGE / JaLC 照合と各書式整形）を実装。
