# 英文医学論文の推敲ルール（English Manuscript Editing Rules）

英文誌向けの原稿（症例報告・原著・総説・英文抄録）を推敲するときに読む。**投稿規定・AMA Manual of Style / ICMJE / 各学会用語集は本ファイルの全ルールより優先する。** 事実・所見・診断・因果の強さを保ち、区分1（直して返す）／区分2（改稿案）／区分3（選択肢で尋ねる）の枠組みと許可5見出しは `SKILL.md` と同じ基準を用いる。

## A. 誤り・不自然な医学英語（区分1：直して返す）

### A-1. 医学英語の誤用・日本人著者に多い表現
- **patient vs case**: 患者が人として受診・入院・治療されるときは `patient`（`the patient presented with ...`）。`case` は症例報告・事例そのもの（`we report a case of ...`）。
- **died vs expired / passed away**: 論文では `died` を使う（`expired`・`passed away` は避ける）。
- **significant**: 統計学的有意差のある場面に限定する。統計以外の大きさ・程度には `marked`, `substantial`, `clinically meaningful` 等を使う。
- **因果・断定の強さ**: 観察研究や症例報告で `proved` / `confirmed` を過度に用いていないか確認し、根拠の広さを超える場合は著者の主張を変えない範囲で調整するか区分3で尋ねる。
- **疫学・臨床語の取り違え**: `effect`（名詞）／`affect`（動詞）、`incidence`（新規発症率）／`prevalence`（有病率）、`mortality rate`（集団分母）／`case fatality rate`（患者分母）、`adverse event`（因果不問）／`adverse drug reaction`（因果あり）、`complication`（続発）／`comorbidity`（併存）、`prognosis`（見通し）／`clinical course`・`outcome`（結果・経過）。
- **頻出の語法誤り**:
  - `65-years-old` → `65-year-old`、`the patient's age was 65 years old` → `a 65-year-old man/woman`
  - `almost patients` → `most patients`、`in our hospital` → `at our hospital / institution`
  - `according to CT` → `CT showed / revealed`
  - 文頭の算用数字（`12 patients ...` → `Twelve patients ...` または語順調整。ただし単位付き記号や表は除く）

### A-2. IMRaD の時制・態（明らかな不整合のみ直す）
- **Introduction**: 確立された事実・現在の課題は現在形（`remains`, `is associated with`）、個別の先行研究は過去形（`Sato et al. reported`）。
- **Methods / Case Presentation / Results**: 実施した手順と得られた所見は過去形（`was admitted`, `showed`, `were analyzed`）。図表を指す文は現在形（`Table 1 summarizes`, `Figure 2 shows`）。
- **Discussion**: 自らの結果は過去形、解釈や一般的知見は現在形（`Our findings suggest`）。
- **態と簡潔さ**: 冗長な名詞化・受動態の連続（`An evaluation was performed of ...` → `We evaluated ...`）は明快な能動態へ整える。すでに簡潔な受動態は無理に書き換えない。

### A-3. 配慮表現（AMA Manual of Style 11th ed. / ICMJE）
- 疾患で人を呼ぶ表現（`diabetics`, `schizophrenics`）は person-first 表現（`patients with diabetes` 等）へ整える。
- `complained of` は現代の医学英語では否定的ニュアンスを避け `reported` / `presented with` が推奨される（原稿全体で一貫して意図されている場合は無理に変えず、文脈上不自然な箇所のみ整える）。患者発言の直接引用は維持する。

## B. 表記の統一（原稿内で混在しているときだけ揃える）

一貫していれば触らない。投稿規定が明示していれば規定優先。

- **米語（US）vs 英語（UK）スペル**: `tumor/tumour`, `anemia/anaemia`, `edema/oedema`, `hemorrhage/haemorrhage`, `pediatric/paediatric`, `etiology/aetiology`, `esophagus/oesophagus`, `diarrhea/diarrhoea`, `leukemia/leukaemia`, `fetal/foetal`, `analyze/analyse`, `hematology/haematology`, `gynecology/gynaecology`, `orthopedic/orthopaedic`, `anesthesia/anaesthesia`, `hemoglobin/haemoglobin`, `cesarean/caesarean`, `ischemia/ischaemia`, `dyspnea/dyspnoea`（`check_docx.py lint` の `mix_en_us_uk` で自動検出）。
- **P 値・数値・単位**: `P` / `p`、先頭ゼロ（`P = .04` [AMA] vs `p = 0.04` [ICMJE/Lancet]）は投稿規定または原稿内多数派に統一。数値と単位の間は半角空白（`50 mg`, `12.4 g/dL`）、`%` の前は空白なし（`45%`）。
- **略語**: 定義のないまま使われている略語だけを、Abstract と Main Text それぞれの初出時に `full name (abbreviation)` で1回定義する（その節で1回しか出ない未定義の略語は、略語を作らず full name のみにする）。著者が書いた定義は書き換えず、繰り返さず、1回しか出ない略語でも削らない。Abstract で定義済みの略語を Main Text の初出でもう一度定義したときは、報告の一覧のその項目に、Abstract と Main Text で別々に定義していること（投稿規定で不要なら戻すこと）を1回書き添える。広く通用する語（`CT`, `MRI`, `DNA`, `RNA`, `PCR`, `WHO`, `HIV`）や検査・単位記号は展開不要。

## C. 英文 AI 生成文に多い問題（区分1：冗長・曖昧なときだけ直す）

- **過剰な装飾語彙**（*Kobak et al., Sci Adv 2025* 等、`check_docx.py lint` の `cand_en_ai_vocab` で候補抽出）: `delve`, `underscore`, `pivotal`, `tapestry`, `intricate`, `multifaceted`, `nuanced`, `groundbreaking`, `paradigm shift`, `game-changer`, `shed light on`, `pave the way for`, `in the realm of`, `stands as a testament`, `a myriad of` → 平易で具体的な医学表現（`examine`, `show`, `support`, `complex`, `many`）へ置換する。
- **中身のない定型導入・結び**: `In recent years, ... has garnered significant attention`、`Further studies are warranted to elucidate ...`（具体的に何の研究・課題かを言わない文）は削るか原稿内の事実で具体化する。
- **推量の重ね書き**: `may potentially suggest the possibility that` → `may suggest` のように強さを1表現に絞る。
- **会話の痕跡**: `Certainly!`, `Here is the revised ...`, `I hope this helps`, `As an AI language model` は誤りとして削る。

## D. 著者にしか決められないこと（区分3：書き換えず選択肢で尋ねる）

- **原稿内の不整合**: Abstract / Main Text / Tables / Figure Legends 間の数値・単位・期間・診断・結論の強さの食い違い、計算の合わない割合や合計。
- **改称された英語病名・菌名・分類**（`check_docx.py lint` の `outdated_en_terms` / `outdated_infection`、詳細 `references/renamed-terms.md`）: `Sjögren's syndrome` → `Sjögren's disease`, `NAFLD/NASH` → `MASLD/MASH`, `primary biliary cirrhosis` → `primary biliary cholangitis`, `idiopathic thrombocytopenic purpura` → `immune thrombocytopenia`, `myelodysplastic syndrome` → `myelodysplastic neoplasms`, `Wegener's/Churg-Strauss/Henoch-Schönlein`, `monkeypox` → `mpox`, `Clostridium difficile` → `Clostridioides difficile`, WHO CNS5, ILAE focal seizures, `severe sepsis`（Sepsis-3 廃止）, `bronchioloalveolar carcinoma`, `transitional cell carcinoma` → `urothelial carcinoma`, `pregnancy-induced hypertension` → `hypertensive disorders of pregnancy`, `fetal distress` → `non-reassuring fetal status`, `BRONJ` → `MRONJ`, `contrast-induced nephropathy` → `CA-AKI` 等。診断基準変更や過去診断引用があり得るため書き換えず更新要否を尋ねる（References の原題は対象外）。
- **初報告の主張（`first case in the world` 等）**: 検索データベース・検索式・検索日の有無。

## スクリプト点検・語数上限の自動照合

英文原稿の点検では必ず `--lang en` を指定する（和文専用ルールを除外し、米英スペル混在・英語 AI 語彙・英語改称病名を有効化する）。上限確認には `--count words` を使う（`Abstract` / `Main` の語数、文献数、図表数を実測）。

```bash
python <skill>/scripts/check_docx.py lint <原稿> --lang en --json
python <skill>/scripts/check_docx.py limits <原稿> --count words --abstract-max 250 --main-max 3000 --refs-max 30 --figures-max 6 --json
```
