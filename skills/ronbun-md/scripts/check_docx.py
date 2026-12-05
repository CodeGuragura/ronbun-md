#!/usr/bin/env python3
"""医学論文原稿(.docx / .md / .txt)の決定論的機械点検ツール(Python 3.9+ 標準ライブラリのみ)。

使い方:
  python check_docx.py dump <file>                       段落ごとの本文出力(.docxは赤字下線・上付き・ハイライト可視化)
  python check_docx.py diff <old> <new> [--json]         段落単位の本文差分(最小修正・数値/DOI変動の検証用)
  python check_docx.py grep <file> <regex> [--all-parts] 本文全体(ラン跨ぎ連結)からの正規表現検索
  python check_docx.py lint <file> [--lang ja|en] [--strict] [--json] [--verbose]
                                                         標準表記違反・表記ゆれ混在・文字数・引用連番・PII検知(.docx/.md/.txt対応)
  python check_docx.py audit <docx> [--lang ja|en] [--blind] [--strict] [--json] [--verbose]
                                                         lint + 赤字下線/変更履歴 + ヘッダー/フッター/脚注/コメントの一括監査
  python check_docx.py clean <in.docx> <out.docx>        赤字＋実下線のみ安全に解除した完成版を出力
  python check_docx.py limits <file> [--abstract-max N] [--main-max N] [--total-max N] [--refs-max N]
                              [--figures-max N] [--figure-equiv N] [--count simple|half|words] [--abstract-only] [--strict]
                                                         投稿規定の上限(字数・文献数・図表数)との照合
  python check_docx.py dump <docx> --plain > rev.txt     修正用のテキスト(各行「[段落番号] 本文」)を書き出す
  python check_docx.py redline <orig.docx> <rev.txt> <out.docx> [--scrub 語] [--scrub-file scrub.json]
                                                         修正を Word の変更履歴として書き出す(Word で承諾/元に戻す)
"""
from __future__ import annotations  # Python 3.9 で `float | int` 型注釈を使うため

import argparse
import copy
import datetime
import difflib
import io
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

W_NS = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
MC_NS = 'http://schemas.openxmlformats.org/markup-compatibility/2006'
W = f'{{{W_NS}}}'
AUX_PART_RX = re.compile(r'word/(?:header\d+|footer\d+|footnotes|endnotes|comments)\.xml')

# 8〜10桁の数字列のうち、患者IDではなく公開識別子・承認番号とみなせるもの(直前の文脈で判定)
ID_SKIP_BEFORE_RX = re.compile(
    r'(?:PMID|PMCID|PMC|UMIN|NCT|jRCT[a-z]?|ISRCTN|ChiCTR|ACTRN|doi|10\.\d{4,9}/\S*|https?://\S*'
    r'|(?:(?:倫理(?:審査|委員会)?|研究)?(?:承認|受付|課題|登録|許可|整理)(?:番号|ID|No\.?)))[:：\s\-第]*$',
    re.IGNORECASE,
)
# 「承認ID：240919」「倫理承認ID：240919」など、患者IDではない汎用「ID:」の直前文脈。
# 「登録ID」だけでは外さない(レジストリの患者登録IDがあるため。「試験登録ID」「研究登録ID」は外す)
ETHICS_ID_SKIP_BEFORE_RX = re.compile(
    r'(?:倫理(?:審査|委員会)?|承認|受付|課題|(?:試験|研究)登録|許可|整理|研究|試験|審査|PMID|PMCID|UMIN|NCT|jRCT)\s*$',
    re.IGNORECASE,
)
# 除外の語の直前が患者を指す語なら、承認番号ではなく患者の番号とみなして除外しない(「患者登録番号」「被験者の研究ID」)
PATIENT_LABEL_BEFORE_RX = re.compile(r'(?:患者|症例|被験者|対象者|参加者)(?:の|用)?\s*$')
ID_RULE_IDS = {'pii_patient_id', 'pii_long_digits'}
# 検索日・閲覧日・改訂日など、患者の受診日ではない日付の直前・直後・文脈
DATE_SKIP_BEFORE_RX = re.compile(
    r'(?:(?:閲覧|検索|改訂|公開|発表|承認|確認|参照|更新|アクセス|抽出|固定)日?'
    r'|(?:対象|研究|調査|登録|観察|追跡|組入れ?|解析|実施|収集)期間)[はをが:：\s]*$'
)
# 日付の直後。「の期間に投与した」のような修飾語のない「期間」は症例報告の経過にも出るので、ここでは外さない
DATE_SKIP_AFTER_RX = re.compile(
    r'\s*(?:に?(?:閲覧|検索|改訂|公開|発表|承認)'
    r'|(?:まで)?(?:の|を)?(?:対象|研究|調査|登録|観察|追跡|組入れ?|解析|実施|収集)期間)'
)
# 日付範囲を含む文が、研究の対象者の集め方を述べているとみなす手がかり(日付が範囲のときだけ使う)。
# 「観察期間中に再発はなかった」のように、同じ文に「〜期間」の語があるだけでは手がかりにしない
STUDY_PERIOD_SENTENCE_RX = re.compile(
    r'(?:対象は|を対象と(?:した|する|し)|(?:解析|調査|研究)対象'
    r'|(?:後ろ向き|前向き)に|連続(?:した)?\s*\d*\s*(?:症例|例)'
    r'|(?:後ろ向き|前向き|観察|横断|介入|臨床|コホート|多施設|単施設)研究)'
)
# 同じ文にこれがあれば1人の患者の経過(症例報告)なので、上の手がかりがあっても研究期間とみなさない
CASE_SENTENCE_RX = re.compile(
    r'症例報告|本例|本症例|自験例|本患者|(?<!\d)1\s*例'
    r'|\d+\s*歳代?(?:前半|後半)?[の、,\s]*(?:男性|女性|男児|女児)'
)
# 「2020年1月29日～2022年4月6日」の後ろ側の日付は、前側と同じ扱いにする
DATE_RANGE_JOIN_RX = re.compile(r'\s*(?:[〜～~\-−–―]|から)\s*')
ANY_DATE_RX = re.compile(
    r'(?:(?:19|20)\d{2}年\d{1,2}月\d{1,2}日|(?:19|20)\d{2}/\d{1,2}/\d{1,2}'
    r'|(?:明治|大正|昭和|平成|令和)\s*(?:元|\d{1,2})\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日'
    r'|(?<![年\d])\d{1,2}月\d{1,2}日)'
)
DATE_RULE_IDS = {'pii_ymd', 'pii_wareki', 'pii_md'}

# 用字用語・書式の検知ルール
# 各要素: (ルールID, ラベル, 重大度, 検出パターン[, 直前文脈がこれに一致したら除外するパターン])
# WARN は雑誌を問わず誤りとみなせるもの。INFO は雑誌・領域の流儀で決まる表記で、原稿内で一貫していれば
# 問題ない(--strict の対象外)。実在の掲載論文で「我々」、小文字の mg/dl、1桁の全角数字、単位前の空白なしが
# そのまま使われていることを確認したため、これらは INFO とし、混在だけを MIX_GROUPS で WARN にする。
LINT_RULES = [
    ('age_sai', '年齢の俗用「才」->「歳」', 'WARN', re.compile(r'[0-9０-９]+才')),
    ('kanji_case_count', '症例数の漢数字「一例/一症例」->「1例/1症例」', 'INFO', re.compile(r'(?<![同単唯])一症?例(?!として|を挙|に過|にすぎ)')),
    ('neck_kanji', '表外漢字「頚」->「頸」(整形外科・脊椎領域など学会用語集が「頚」の場合は対象外)', 'INFO', re.compile(r'頚')),
    ('vagina_kanji', '表外漢字「膣」->「腟」', 'WARN', re.compile(r'膣')),
    ('atrophy_kanji', '代用字「委縮」->「萎縮」', 'WARN', re.compile(r'委縮')),
    ('remission_kanji', '表記「緩解」->公的標準「寛解」(領域指定時除く)', 'INFO', re.compile(r'緩解')),
    ('age_rei', '誤表記「年令」->「年齢」', 'WARN', re.compile(r'年令')),
    ('sufficient_kanji', '用字「充分」->「十分」', 'INFO', re.compile(r'充分')),
    ('minimal_kanji', '用字「最少限」->「最小限」', 'WARN', re.compile(r'最少限')),
    ('wareware_kanji', '漢字代名詞「我々」->「われわれ」', 'INFO', re.compile(r'我々')),
    ('conjunction_kanji', '漢字接続詞「及び/並びに/若しくは」->ひらがな(法令名・引用は対象外)', 'INFO', re.compile(r'及び|並びに|若しくは')),
    ('subjective_ending', '主観語尾「と思われる」->「と考えられる/示唆される」', 'INFO', re.compile(r'と思われ(?:る|た)')),
    ('chart_slang', 'カルテ俗語(呼吸苦/熱発/胸苦/鼻水)', 'WARN', re.compile(r'呼吸苦|熱発|胸苦(?!し)|鼻水'), re.compile(r'「[^」]*$')),
    ('chart_slang_clinical', 'カルテ俗語・院内略語(血ガス/サチュ/単独バイタル/ムンテラ/単独オペ/ルート確保/胃・大腸カメラ/デクビ/マーゲン/タキる/ステる/単独エント/ワンショット)', 'WARN',
     re.compile(r'血ガス|(?<![A-Za-z])[AV]ガス|サチュ(?:レーション)?|(?<![ァ-ヴー])バイタル(?!サイン)|ムンテラ'
                r'|(?<![ァ-ヴー])オペ(?!ー|ラ|レ|リ|ロ|ン)|ルート(?:確保|を[と取])|(?:胃|大腸)カメラ'
                r'|(?<![ァ-ヴー])デクビ|マーゲン|(?<![ァ-ヴー])タキ(?:っ|る|り)|(?<![ァ-ヴー])ステ(?:っ|る)|(?<![ァ-ヴー])エント(?!リー|リ|ロ|ラ)|ワンショット'),
     re.compile(r'「[^」]*$')),
    ('chart_slang_seishoku', 'カルテ略語「生食」->「生理食塩液/生理食塩水」(食品の生食文脈は除外)', 'WARN',
     re.compile(r'生食(?!用|した|する|後|歴|による|により|で(?:感染|発症|食中毒))'),
     re.compile(r'(?:魚|貝|肉|鶏|豚|牛|馬|レバー|牡蠣|カキ|刺身|卵|野菜|海鮮|海産|食品|食材|生魚|鮮魚)[^。．\n]{0,8}$|「[^」]*$')),
    ('chomei_typo', '誤変換候補「著名」->「著明」(定量値なら削除)', 'WARN', re.compile(r'著名')),
    ('typo_medical_ime', '医学用語の誤変換(既応→既往/擬陰性・擬陽性→偽/腫張→腫脹/穿口→穿孔/血種→血腫/浮種→浮腫/瀕回→頻回)', 'WARN',
     re.compile(r'既応|擬(?:陰|陽)性|腫張|穿口|血種|浮種|瀕回')),
    ('typo_taisho_control', '誤変換「対象群/症例対象研究/プラセボ対象」->「対照」', 'WARN',
     re.compile(r'症例対象研究|プラセボ対象|対象群'),
     re.compile(r'(?:治療|解析|調査|研究|検討|評価|投与|観察|測定|検査|手術|スクリーニング)$')),
    ('typo_yui_stat', '誤変換「優位差/統計学的に優位」->「有意」', 'WARN',
     re.compile(r'優位差|統計学?的に優位|優位に(?:高|低|多|少|増|減|長|短)')),
    ('antibiotic_word', '用語「抗生剤」->論文標準「抗菌薬」(天然由来抗生物質を歴史的に指す場合を除く)', 'WARN',
     re.compile(r'抗生剤'), re.compile(r'「[^」]*$')),
    ('cand_shiko_try', '誤変換候補「手術/検査等を試行」->通常は「施行」(試験的実施を除く)', 'INFO',
     re.compile(r'(?:手術|検査|生検|穿刺|処置)を試行')),
    ('kanji_medical_typo', '用字の誤り(硬塞→梗塞/偏平→扁平/褥創→褥瘡)', 'WARN',
     re.compile(r'硬塞|偏平|褥創')),
    ('cand_shinshutsu', '用字確認「浸出液」->創傷・胸水等の exudate は「滲出液」', 'INFO',
     re.compile(r'浸出液')),
    ('mechanical_date', '機械的日付記号「X日/X±○日/第X病日」->自然な日本語経過', 'INFO', re.compile(r'(?<![A-Za-z])X[＋+\-−]\d+日|(?<![A-Za-z])X日|第X病?日')),
    ('fullwidth_alnum', '全角英数字の混入->半角へ統一', 'INFO', re.compile(r'[０-９Ａ-Ｚａ-ｚ]+')),
    ('lowercase_liter', '小文字リットル表記(ml/dl/mg/dl等)->大文字L', 'INFO', re.compile(r'(?:(?<![A-Za-z])(?:mg|g|mmol|mEq|IU|U|pg|ng|μg|ug)/[mdμu]?l(?![A-Za-z])|/[μu]l(?![A-Za-z])|\d+(?:\.\d+)?\s*(?:ml|dl|μl|ul)(?![A-Za-z]))')),
    ('unit_space_missing', '数値と単位のスペース欠落', 'INFO', re.compile(r'\d(?:(?:mg|g)/d[lL]|(?:mmol|mEq|IU|U)/[lL]|(?:m|d|μ|u)[lL]|mg|μg|ug|kg|cm|mmHg|mm|bpm|Hz|ms)(?![A-Za-z])')),
    ('percent_space', '%・℃・°の直前の不要スペース', 'INFO', re.compile(r'\d\s+(?:%|℃|°)')),
    ('cand_intensifier', '書き方の候補: 強調語(数値を示しているなら不要。重症度分類や画像・病理の程度表現は可)', 'INFO',
     re.compile(r'(?:著明|著し|劇的|顕著|飛躍的)(?:に|な|く|い)')),
    ('cand_ai_cliche', '書き方の候補: AIに多い定型表現(文脈を見て直す)', 'INFO',
     re.compile(r'近年[，、][^。．]{0,40}(?:課題|注目)|さらなる(?:研究|検討|症例の蓄積)が(?:期待|望まれ)|浮き彫り|深く掘り下げ'
                r'|極めて重要|包括的かつ|多角的な視点|示唆に富む|重要なことに|注目すべきことに|単なる[^。．]{1,20}ではなく'
                r'|重要性を示(?:して|唆)|重要な示唆|課題は残る|として機能|という役割を果た|というよりむしろ|まとめると|結論として')),
    ('cand_vague_source', '書き方の候補: 出所の曖昧な記述(出典を付けられるか)', 'INFO',
     re.compile(r'(?:とされている|と言われている|と報告されている|ことが知られている|近年の研究では)(?![^。．]{0,12}\d{1,3}[\)）\]])')),
    ('cand_double_hedge', '書き方の候補: 断定の回避の重ね書き(推論の強さは1つの表現で)', 'INFO',
     re.compile(r'可能性(?:が|も)(?:ある|否定できない)と(?:考え|思わ)|かもしれないと(?:考え|思)|可能性があると考えられることを')),
    ('ai_chat_trace', 'AIとの会話の痕跡(原稿から削る)', 'WARN',
     re.compile(r'以下に[^。．]{0,12}(?:修正|改訂|推敲)(?:版|後|した)|ご要望(?:に沿|どおり)|ご希望(?:に沿|どおり)|承知(?:しました|いたしました)'
                r'|いかがでしょうか|お役に立てば|があればお知らせください|ご依頼(?:いただ|の)|お申し付けください|以上となります|以下のとおり(?:整え|修正|作成)|Certainly[!,]|I hope this helps|Here is (?:the|a) (?:revised|rewritten)'
                r'|[Aa]s an AI language model|my last knowledge update|知識のカットオフ'
                r'|以下に[^。．]{0,12}(?:原稿案|草稿|論文案|全文)|ご提示(?:の|いただいた)(?:メモ|症例|内容|情報|原稿|資料)'
                r'|ファイル(?:に|として)は?保存し|(?:こと|調整|短縮|作成|対応)もできます|必要(?:であれば|なら)[^。．]{0,40}(?:できます|します)[。．]')),
    ('cand_polite_style', '書き方の候補: 敬体(です・ます調)の文。AI の前置き・後書きの残りか、文体の混在(謝辞・発言の引用は対象外)', 'INFO',
     re.compile(r'(?:ください|しました|します|できます|ています|となります|ありません|おすすめします)[。．]'), re.compile(r'謝|「[^」]*$')),
    ('ai_tracking_url', 'AIツール由来の文字列(出典の内容を原典で確認)', 'WARN',
     re.compile(r'utm_source=(?:openai|chatgpt\.com|copilot\.com)|referrer=grok\.com|oaicite|contentReference')),
    ('placeholder', '埋めていない仮置き', 'WARN', re.compile(r'\[(?:著者名|要出典|出典|タイトル|ここに[^\]]*)\]|INSERT_[A-Z_]+|PASTE_[A-Z_]+_HERE|XXXX')),
    ('markdown_syntax', 'Markdown の記号の残り(Word・テキスト原稿のみ検査)', 'WARN', re.compile(r'\*\*[^*\n]{1,60}\*\*|^#{1,6} \S|^-{3,}$|^\s*(?:`{3,}|~{3,})', re.MULTILINE)),
    ('html_tag', 'HTML タグの残り(<sup>・<sub>・<br> など。上付き・下付きは Word の書式で付ける)', 'WARN',
     re.compile(r'</?(?:sup|sub|br|b|i|u|em|strong|span|p|div)\b[^<>\n]{0,40}>', re.IGNORECASE)),
    ('cand_indirect', '書き方の候補: 中身を言わない言い回し(具体的に何を指すかを書けるか)', 'INFO',
     re.compile(r'適切な(?:対応|時期|判断|治療|管理|検査)|必要な(?:検査|対応|治療)を|状況に応じ|必要に応じ|こうした(?:症例|場合|点)'
                r'|注意すべき点|見えてくる|が求められる|重要となる|と同じように|のような(?:視点|観点)')),
    ('cand_first_report', '書き方の候補: 「本邦初」「世界初」(検索データベース・検索式・検索日を示せる場合に限る)', 'INFO',
     re.compile(r'本邦初|世界初|本邦で初めて|世界で初めて')),
    ('outdated_rheum_vasc', '改称病名の確認候補(膠原病・血管炎: シェーグレン病/乾癬性関節炎/GPA/EGPA/IgA血管炎/高安動脈炎/巨細胞性動脈炎/抗GBM病/JIA/RA 等。書き換えず著者に確認)', 'INFO',
     re.compile(r'シェーグレン症候群|関節症性乾癬|(?:Wegener|ウェゲナー|ヴェゲナ)肉芽腫症'
                r'|(?:Churg[\-\s]*Strauss|チャーグ[・\-\s]*ストラウス)症候群|アレルギー性肉芽腫性血管炎'
                r'|(?:Henoch[\-\s]*Sch[oö]nlein|ヘノッホ[・\-\s]*シェーンライン|シェーンライン[・\-\s]*ヘノッホ)紫斑病'
                r'|大動脈炎症候群|側頭動脈炎|(?:Goodpasture|グッドパスチャー)症候群|若年性関節リウマチ|慢性関節リウマチ')),
    ('outdated_gi_heme_metab', '改称病名の確認候補(肝・消化器・血液・腎・代謝: MASLD/MASH・原発性胆汁性胆管炎・SSL・免疫性血小板減少症・骨髄異形成腫瘍・糖尿病関連腎臓病・AKI・脂質異常症・1/2型糖尿病 等。診断基準変更に注意し著者に確認)', 'INFO',
     re.compile(r'(?<![A-Za-z])(?:NAFLD|NASH|SSA/P|IDDM|NIDDM)(?![A-Za-z])'
                r'|非アルコール性脂肪(?:性肝疾患|肝炎)|原発性胆汁性肝硬変|特発性血小板減少性紫斑病'
                r'|骨髄異形成症候群|高脂血症|糖尿病性腎臓病|急性腎不全')),
    ('outdated_infection', '改称病名・菌名の確認候補(エムポックス/非結核性抗酸菌症/ニューモシスチス肺炎/Clostridioides/Cutibacterium/Klebsiella aerogenes/Nakaseomyces/Pichia/Candidozyma/Mammaliicoccus 等。著者に確認)', 'INFO',
     re.compile(r'サル痘|非定型抗酸菌|カリニ肺炎|Clostridium\s+difficile|クロストリジウム[・\s]*ディフィシル'
                r'|Propionibacterium\s+acnes|Enterobacter\s+aerogenes|Pneumocystis\s+carinii'
                r'|Candida\s+(?:glabrata|krusei|auris)|Staphylococcus\s+sciuri')),
    ('outdated_neuro_psych', '改称病名・発作分類の確認候補(脳腫瘍WHO第5版/ILAE焦点発作/MSA/ハンチントン病/DSM-5-TR「〜症」/神経性やせ症 等。著者に確認)', 'INFO',
     re.compile(r'退形成性(?:星細胞腫|乏突起膠腫)|二次性膠芽腫|(?:単純|複雑)?部分発作|二次性全般化発作'
                r'|オリーブ橋小脳萎縮症|線条体黒質変性症|(?:Shy[\-\s]*Drager|シャイ[・\-\s]*ドレーガー)症候群|ハンチントン舞踏病'
                r'|双極性障害|躁うつ病|自閉症?スペクトラム障害|アスペルガー症候群|注意欠如[・\s]*多動性障害'
                r'|全般性不安障害|心的外傷後ストレス障害|神経性(?:食思|食欲)不振症|知的能力障害|精神分裂病|痴呆')),
    ('outdated_resp_cardio', '改称病名の確認候補(非線維性・線維性過敏性肺炎/器質化肺炎/AIS・MIA/不整脈原性心筋症/大動脈解離/持続性・永続性心房細動/Sepsis-3/ARDS 等。著者に確認)', 'INFO',
     re.compile(r'(?:急性|慢性)過敏性肺炎|(?<![A-Za-z])BOOP(?![A-Za-z])|細気管支肺胞上皮癌'
                r'|催不整脈性右室心筋症|解離性大動脈瘤|慢性心房細動|重症敗血症|成人呼吸窮迫症候群')),
    ('outdated_minor_specialties', '改称病名の確認候補(産婦人科/泌尿器/眼科/耳鼻科/皮膚・形成/整形/小児/歯科口腔/麻酔・放射線: 異所性妊娠・胎児機能不全・早発卵巣不全・尿路上皮癌・精巣上体炎・DSD・色覚異常・糖尿病網膜症・扁桃・前庭神経鞘腫・ISSVA・DDH・CRPS・CPPD・IESS・AHT・MRONJ・PND・CA-AKI 等。著者に確認)', 'INFO',
     re.compile(r'妊娠中毒症|子宮外妊娠|胎児仮死|早発閉経|移行上皮癌|副睾丸炎|(?<!副)睾丸|性分化異常症|半陰陽|インポテンツ'
                r'|色盲|色弱|糖尿病性網膜症|老人性(?:白内障|難聴|色素斑|乾皮症)|扁桃腺|聴神経腫瘍'
                r'|(?:(?:いちご|イチゴ)状|単純性|海綿状)血管腫|先天性股関節脱臼|反射性交感神経性ジストロフィー|カウザルギー|偽痛風'
                r'|(?:West|ウェスト)症候群|点頭てんかん|未熟児(?!網膜症)|クレチン症|揺さぶられ症候群'
                r'|(?<![A-Za-z])(?:BRONJ|POCD)(?![A-Za-z])|ビスホスホネート関連顎骨壊死|術後認知機能障害|造影剤腎症')),
    ('outdated_genetics', '改称用語の確認候補「優性遺伝/劣性遺伝」->日本医学会推奨「顕性遺伝/潜性遺伝」(移行期併記は投稿誌方針を確認)', 'INFO',
     re.compile(r'(?:優性|劣性)遺伝')),
    ('cand_en_ai_vocab', '書き方の候補(英文): AI生成文に多い装飾的語彙(Kobak et al. 2025 等。簡潔な臨床英語へ置換を検討)', 'INFO',
     re.compile(
         r'\b(?:delv(?:e|es|ed|ing)|tapestr(?:y|ies)|pivotal|underscore(?:s|d)?|underscoring'
         r'|multifaceted|intricate|intricacies|nuanced|groundbreaking|paradigm\s+shift|game[\-\s]chang(?:er|ing)'
         r'|shed(?:s|ding)?\s+light\s+on|pave(?:s|d)?\s+the\s+way\s+for|in\s+the\s+realm\s+of'
         r'|stands?\s+as\s+a\s+testament|a\s+myriad\s+of'
         r'|foster(?:s|ed|ing)?\s+(?:a\s+)?(?:deeper|better)\s+understanding)\b',
         re.IGNORECASE,
     )),
    ('outdated_en_terms', '改称病名の確認候補(英文: Sjögren\'s disease/MASLD・MASH/PBC/ITP/MDS/GPA・EGPA・IgAV/mpox/WHO CNS5/ILAE/Sepsis-3/urothelial carcinoma/HDP/NRFS/POI/DDH/CRPS/IESS/MRONJ/CA-AKI 等。書き換えず著者に確認)', 'INFO',
     re.compile(
         r'\b(?:Sj[oö]gren(?:\'s|’s)?\s+syndrome|Wegener(?:\'s|’s)?\s+granulomatosis'
         r'|Churg[\-\s]Strauss\s+syndrome|Henoch[\-\s]Sch[oö]nlein\s+purpura|Goodpasture(?:\'s|’s)?\s+syndrome'
         r'|non[\-\s]?alcoholic\s+(?:fatty\s+liver\s+disease|steatohepatitis)|primary\s+biliary\s+cirrhosis'
         r'|idiopathic\s+thrombocytopenic\s+purpura|myelodysplastic\s+syndromes?|monkeypox'
         r'|anaplastic\s+(?:astrocytoma|oligodendroglioma)|secondary\s+glioblastoma'
         r'|(?:simple|complex)\s+partial\s+seizures?|secondarily\s+generalized\s+seizures?'
         r'|severe\s+sepsis|bronchioloalveolar\s+carcinoma|transitional\s+cell\s+carcinoma'
         r'|pregnancy[\-\s]induced\s+hypertension|fetal\s+distress|premature\s+ovarian\s+failure'
         r'|congenital\s+dislocation\s+of\s+the\s+hip|reflex\s+sympathetic\s+dystrophy|West\s+syndrome'
         r'|bisphosphonate[\-\s]related\s+osteonecrosis\s+of\s+the\s+jaw|contrast[\-\s]induced\s+nephropathy)\b',
         re.IGNORECASE,
     )),
    ('pii_ymd', 'PII疑い: 具体的生年月日・年月日(4桁西暦+月日)', 'WARN',
     re.compile(r'(?:(?:19|20)\d{2}年\d{1,2}月\d{1,2}日|(?:19|20)\d{2}/\d{1,2}/\d{1,2})(?!\s*に?(?:閲覧|検索|改訂|公開|発表|承認))'),
     DATE_SKIP_BEFORE_RX),
    ('pii_wareki', 'PII疑い: 和暦の年月日・生年', 'WARN', re.compile(
        r'(?:明治|大正|昭和|平成|令和)\s*(?:元|\d{1,2})\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日'
        r'|(?:明治|大正|昭和|平成|令和)\s*(?:元|\d{1,2})\s*年(?:\s*\d{1,2}\s*月)?(?:\s*\d{1,2}\s*日)?\s*生'),
     DATE_SKIP_BEFORE_RX),
    ('pii_md', 'PII疑い: 年のない月日(日まで特定できる日付)', 'WARN', re.compile(r'(?<![年\d])\d{1,2}月\d{1,2}日'),
     DATE_SKIP_BEFORE_RX),
    ('pii_patient_id', 'PII疑い: 患者ID・カルテ番号らしき番号', 'WARN',
     re.compile(r'(?:患者\s*ID|患者番号|カルテ\s*(?:番号|ID|No\.?)|診察券番号|(?<![A-Za-z])ID\s*[:：])\s*[:：]?\s*[A-Za-z]{0,3}\d{4,10}'),
     ETHICS_ID_SKIP_BEFORE_RX),
    ('pii_phone', 'PII疑い: 電話番号', 'WARN', re.compile(r'(?<!\d)0\d{1,4}-\d{1,4}-\d{3,4}(?!\d)')),
    ('pii_long_digits', 'PII疑い: 8〜10桁のID数字列(PMID・試験登録番号・DOI・承認番号は除外)', 'WARN',
     re.compile(r'(?<![\d.])\d{8,10}(?![\d.])'), ID_SKIP_BEFORE_RX),
]

# 1論文内(本文)での表記ゆれ混在チェック(2種類以上出現で警告)
MIX_GROUPS = [
    ('mix_kagetsu', 'か月表記の混在(推奨: か月)', 'WARN', [('か月', r'か月'), ('ヶ月', r'ヶ月'), ('ヵ月', r'ヵ月'), ('カ月', r'カ月')]),
    ('mix_protein', '蛋白表記の混在(臨床推奨: 蛋白)', 'INFO', [('蛋白', r'蛋白'), ('タンパク', r'タンパク'), ('たんぱく', r'たんぱく')]),
    ('mix_discussion', '考察/考按の混在(推奨: 考察)', 'WARN', [('考察', r'考察'), ('考按', r'考按')]),
    ('mix_remission', '寛解/緩解の混在(推奨: 寛解)', 'WARN', [('寛解', r'寛解'), ('緩解', r'緩解')]),
    ('mix_efficacy', '奏効/奏功の混在(推奨: 奏効)', 'WARN', [('奏効', r'奏効'), ('奏功', r'奏功')]),
    ('mix_sensory', '感覚鈍麻/感覚低下の混在(推奨: 感覚鈍麻)', 'WARN', [('感覚鈍麻', r'感覚鈍麻'), ('感覚低下', r'感覚低下')]),
    ('mix_reflex', '腱反射減弱/腱反射低下の混在(推奨: 腱反射減弱)', 'WARN', [('腱反射減弱', r'腱反射減弱'), ('腱反射低下', r'腱反射低下')]),
    ('mix_monitor', 'モニター長音の混在', 'WARN', [('モニター', r'モニター'), ('モニタ(長音なし)', r'モニタ(?!ー)')]),
    ('mix_computer', 'コンピュータ長音の混在', 'WARN', [('コンピューター', r'コンピューター'), ('コンピュータ(長音なし)', r'コンピュータ(?!ー)')]),
    ('mix_lysosome', 'ライソソーム/リソゾームの混在', 'WARN', [('ライソソーム', r'ライソソーム'), ('リソゾーム', r'リソゾーム')]),
    ('mix_wareware', '我々/われわれの混在', 'WARN', [('我々', r'我々'), ('われわれ', r'われわれ')]),
    ('mix_kitasu', 'きたす/来すの混在', 'WARN', [('きたす', r'きた(?:す|し|さ)'), ('来す', r'(?<![由将本在外往到伝古飛渡出招再])来(?:す|し|さ)')]),
    ('mix_liter_case', 'リットル表記(l/L)の混在', 'WARN', [
        ('小文字 l', r'(?:mg|g|mmol|mEq|IU|U|pg|ng|μg|ug)/[mdμu]?l(?![A-Za-z])|/[μu]l(?![A-Za-z])|\d\s*(?:ml|dl|μl|ul)(?![A-Za-z])'),
        ('大文字 L', r'(?:mg|g|mmol|mEq|IU|U|pg|ng|μg|ug)/[mdμu]?L(?![A-Za-z])|/[μu]L(?![A-Za-z])|\d\s*(?:mL|dL|μL|uL)(?![A-Za-z])'),
    ]),
    ('mix_comma', '読点(、/，)の混在', 'WARN', [('、', r'、'), ('，', r'，')]),
    ('mix_period', '句点(。/．)の混在', 'WARN', [('。', r'。'), ('．', r'．')]),
    ('mix_sokei', '鼠径/鼠蹊の混在(日本医学会推奨: 鼠径)', 'WARN', [('鼠径', r'鼠径'), ('鼠蹊', r'鼠蹊')]),
    ('mix_jintai', '靱帯/靭帯の混在(日本医学会正字: 靱帯)', 'WARN', [('靱帯', r'靱帯'), ('靭帯', r'靭帯')]),
    ('mix_nou', '嚢/囊の異体字混在', 'WARN', [('嚢', r'嚢'), ('囊', r'囊')]),
    ('mix_keiren', '痙攣/けいれんの混在', 'WARN', [('痙攣', r'痙攣'), ('けいれん', r'けいれん')]),
    ('mix_enge', '嚥下/えん下の混在', 'WARN', [('嚥下', r'嚥下'), ('えん下', r'えん下')]),
    ('mix_eshi', '壊死/え死の混在', 'WARN', [('壊死', r'壊死'), ('え死', r'え死')]),
    ('mix_rehab', 'リハビリ/リハビリテーションの混在(推奨: リハビリテーション)', 'WARN', [('リハビリテーション', r'リハビリテーション'), ('リハビリ(略称)', r'リハビリ(?!テーション)')]),
    ('mix_en_us_uk', '英文の米語(US)/英語(UK)スペル混在(投稿誌の基準へ統一)', 'WARN', [
        ('米語(US)', r'(?i)\b(?:tumors?|anemi(?:a|c)|edem(?:a|atous)|hemorrhag(?:e|es|ic)|pediatrics?|etiolog(?:y|ies|ic|ical)|esophag(?:us|eal)|diarrhe(?:a|al)|leukemi(?:a|as|c)|fet(?:al|us|uses)|analyz(?:e|ed|es|ing)|hematolog(?:y|ic|ical)|gynecolog(?:y|ic|ical)|orthopedics?|anesthesi(?:a|ology)|hemoglobin|cesarean|ischemi(?:a|c)|dyspnea)\b'),
        ('英語(UK)', r'(?i)\b(?:tumours?|anaemi(?:a|c)|oedem(?:a|atous)|haemorrhag(?:e|es|ic)|paediatrics?|aetiolog(?:y|ies|ic|ical)|oesophag(?:us|eal)|diarrhoe(?:a|al)|leukaemi(?:a|as|c)|foet(?:al|us|uses)|analys(?:e|ed|es|ing)|haematolog(?:y|ic|ical)|gynaecolog(?:y|ic|ical)|orthopaedics?|anaesthesi(?:a|ology)|haemoglobin|caesarean|ischaemi(?:a|c)|dyspnoea)\b'),
    ]),
]

# 言語別ルール分離: --lang ja(既定) では英語専用ルールを走らせず、--lang en では和文専用ルールを走らせない
EN_ONLY_RULE_IDS = {'cand_en_ai_vocab', 'outdated_en_terms'}
COMMON_RULE_IDS = {
    'lowercase_liter', 'unit_space_missing', 'percent_space',
    'ai_chat_trace', 'ai_tracking_url', 'placeholder', 'markdown_syntax', 'html_tag',
    'outdated_infection', 'outdated_gi_heme_metab', 'outdated_resp_cardio', 'outdated_minor_specialties',
    'pii_ymd', 'pii_patient_id', 'pii_phone', 'pii_long_digits',
}
EN_ONLY_MIX_IDS = {'mix_en_us_uk'}
COMMON_MIX_IDS = {'mix_liter_case'}


def rule_applies(rule_id: str, lang: str) -> bool:
    if lang == 'en':
        return rule_id in EN_ONLY_RULE_IDS or rule_id in COMMON_RULE_IDS
    return rule_id not in EN_ONLY_RULE_IDS


def mix_applies(mix_id: str, lang: str) -> bool:
    if lang == 'en':
        return mix_id in EN_ONLY_MIX_IDS or mix_id in COMMON_MIX_IDS
    return mix_id not in EN_ONLY_MIX_IDS

# 見出し判定: 「# 文献」「【文献】」「**References**」「1. はじめに」「要旨：」などの装飾・番号を外して照合する
HEADING_DECOR_RX = re.compile(r'^[\s#*_＊【\[［〔〈■●◆□◇]+|[\s*_＊】\]］〕〉:：]+$')
HEADING_NUMBER_RX = re.compile(r'^[0-9０-９IVXⅠ-Ⅹ]{1,4}[.．、]\s*')
REF_NAMES_RX = re.compile(
    r'(?:参考文献|文\s*献|引用文献|参考文献一覧|引用・参考文献|References?|Bibliography|Literature\s+Cited)',
    re.IGNORECASE,
)
ABSTRACT_NAMES_RX = re.compile(r'(?:要\s*旨|要\s*約|抄\s*録|和文要旨|和文抄録|Abstract|Summary)', re.IGNORECASE)
SECTION_NAMES_RX = re.compile(
    r'(?:はじめに|緒言|序論|背景|目的|対象と方法|方法|症例提示|症例|結果|考察|結語|結論|おわりに|謝辞|利益相反'
    r'|キーワード|Key\s*words?|Introduction|Background|Methods|Case(?:\s+(?:Report|Presentation))?|Results'
    r'|Discussion|Conclusions?|Acknowledge?ments?)(?!\w)',
    re.IGNORECASE,
)


# 文献リスト1件の行頭(「1.」「1)」「[1]」「(1)」「1 著者…」)
REF_ITEM_RX = re.compile(
    r'^\s*(?:[\[\(（［]\s*[0-9０-９]{1,3}\s*[\]\)）］]|[0-9０-９]{1,3}\s*[\)）.．、]|[0-9０-９]{1,3}\s+(?=\S))'
)
HRULE_RX = re.compile(r'^\s*(?:-{3,}|\*{3,}|_{3,}|={3,}|―{3,}|─{3,})\s*$')
# 文献リストの後ろに置かれる記載(謝辞・利益相反・図の説明など)と、AI の後書きの始まり
AFTER_REFS_LINE_RX = re.compile(
    r'^[\s#*_＊【\[［〔〈■●◆□◇>・]*(?:(?:謝辞|利益相反|COI|著者貢献|著者の貢献|資金|研究資金|付記'
    r'|図の説明|図説明|図表の説明|図表|図表一覧|図および表|表および図|表の説明'
    r'|Figure\s+legends?|Legends?|Figures?\s+and\s+Tables?|Tables?\s+and\s+Figures?'
    r'|Acknowledge?ments?|Conflicts?\s+of\s+interest|Competing\s+interests?|Funding|Author\s+contributions?'
    r'|Ethics(?:\s+statement)?|Consent|Data\s+availability|Abbreviations)'
    r'(?:\s*[（(][^）)\n]{1,40}[）)])?'
    r'[\s*_＊】\]］〕〉]*(?:[:：]|$)|(?:図|表|写真|Fig(?:ure)?\.?|Table)\s*[0-9０-９])',
    re.IGNORECASE,
)
MD_STRONG_RX = re.compile(r'\*\*|__')
# 行全体が1つの太字(「**1. 確認していただきたい点**」)。番号だけが太字の文献「**1.** Sato I. …」とは区別する
BOLD_WHOLE_LINE_RX = re.compile(r'^(?:\*\*|__)[^*_\n]+(?:\*\*|__)\s*[:：]?$')
YEAR_IN_LINE_RX = re.compile(r'(?<!\d)(?:19|20)\d{2}(?!\d)')


def is_numbered_ref_line(line: str) -> bool:
    """番号つきの文献行か。行全体が太字で発行年のない番号つきの行は、AI の後書きの見出しとみなす。"""
    t = line.strip()
    if not REF_ITEM_RX.match(MD_STRONG_RX.sub('', t)):
        return False
    return not (BOLD_WHOLE_LINE_RX.match(t) and not YEAR_IN_LINE_RX.search(t))


def is_after_refs_boundary(line: str) -> bool:
    """文献リストの後ろで、文献ではない記載が始まる行か。"""
    t = line.strip()
    if is_numbered_ref_line(t):
        return False
    return bool(
        HRULE_RX.match(t) or t.startswith(('#', '【', '■', '>', '※', '**', '__'))
        or AFTER_REFS_LINE_RX.match(t)
    )


def split_reference_zone(zone: list[tuple[int, str]]) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """文献見出しより後ろを (文献リスト, その後ろの記載) に分ける。

    番号つきの文献リストでは、最後の番号つき項目より後ろで、区切り線・見出し・謝辞・図の説明・太字の注記などが
    始まった行から先を「後ろの記載」とする(番号のない行は直前の文献の折り返しとみなす)。番号のないリストでは、
    文献が1件以上あったあとの同様の行から先を分ける。
    """
    items = [k for k, (_, t) in enumerate(zone) if t.strip()]
    numbered = [k for k in items if is_numbered_ref_line(zone[k][1])]
    # 後ろの記載にも「1. …」と番号が付くこと(AI の確認事項の列挙)があるため、最後の番号つき行ではなく、
    # 最初の文献の次の行から区切りを探す
    first = numbered[0] if len(numbered) >= 2 else (items[0] if items else len(zone))
    start_scan = first + 1
    for k in range(start_scan, len(zone)):
        if zone[k][1].strip() and is_after_refs_boundary(zone[k][1]):
            return zone[:k], zone[k:]
    return zone, []


def count_reference_items(refs: list[tuple[int, str]]) -> int:
    """文献の件数。番号つきのリストは番号つきの行だけを数え、折り返しの行は数えない。"""
    items = [t for _, t in refs if t.strip()]
    numbered = [t for t in items if is_numbered_ref_line(t)]
    return len(numbered) if len(numbered) >= 2 else len(items)


def heading_core(line: str) -> str:
    """見出し行から Markdown 記号・括弧装飾・章番号・末尾コロンを取り除いた中身を返す。"""
    core = HEADING_DECOR_RX.sub('', line)
    return HEADING_NUMBER_RX.sub('', core).strip()


def is_ref_heading(line: str) -> bool:
    return bool(REF_NAMES_RX.fullmatch(heading_core(line)))


def is_abstract_heading(line: str) -> bool:
    return bool(ABSTRACT_NAMES_RX.fullmatch(heading_core(line)))


def is_section_heading(line: str) -> bool:
    s = line.strip()
    return s.startswith(('#', '【', '［', '〔', '■', '●', '◆')) or bool(SECTION_NAMES_RX.match(heading_core(s)))


def is_red_hex(val: str) -> bool:
    """赤系16進カラーコード(FF0000, C00000 等)を判定する。"""
    v = (val or '').strip().lstrip('#').upper()
    if len(v) != 6 or not re.fullmatch(r'[0-9A-F]{6}', v):
        return False
    r, g, b = int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)
    return r >= 0xB0 and g <= 0x33 and b <= 0x33


def run_props(r_elem: ET.Element) -> tuple[bool, bool, bool, bool]:
    """<w:r> の書式 (is_red, has_real_underline, has_highlight, is_superscript) を返す。"""
    rpr = r_elem.find(f'{W}rPr')
    if rpr is None:
        return False, False, False, False

    color_el = rpr.find(f'{W}color')
    is_red = is_red_hex(color_el.attrib.get(f'{W}val', '')) if color_el is not None else False

    u_el = rpr.find(f'{W}u')
    has_ul = False
    if u_el is not None:
        u_val = u_el.attrib.get(f'{W}val', 'single').lower()
        has_ul = u_val != 'none'

    has_hl = rpr.find(f'{W}highlight') is not None
    va_el = rpr.find(f'{W}vertAlign')
    is_sup = va_el is not None and va_el.attrib.get(f'{W}val', '').lower() == 'superscript'
    return is_red, has_ul, has_hl, is_sup


def extract_run_text(r_elem: ET.Element) -> str:
    """単一 <w:r> からテキスト(tab/br/cr/noBreakHyphen含む)を抽出する。"""
    parts = []
    for child in r_elem:
        tag = child.tag
        if tag == f'{W}t':
            if child.text:
                parts.append(child.text)
        elif tag == f'{W}tab':
            parts.append('\t')
        elif tag in (f'{W}br', f'{W}cr'):
            parts.append('\n')
        elif tag == f'{W}noBreakHyphen':
            parts.append('-')
        elif tag == f'{W}softHyphen':
            parts.append('')
    return ''.join(parts)


def iter_direct_runs(elem: ET.Element):
    """段落直下の <w:r> を走査する(<w:del>・テキストボックス・Fallback内は除外)。"""
    for child in elem:
        tag = child.tag
        if tag == f'{W}r':
            yield child
        elif tag in (f'{W}hyperlink', f'{W}ins', f'{W}smartTag', f'{W}sdt', f'{W}sdtContent', f'{W}fldSimple'):
            yield from iter_direct_runs(child)
        elif tag == f'{{{MC_NS}}}AlternateContent':
            choice = child.find(f'{{{MC_NS}}}Choice')
            if choice is not None:
                yield from iter_direct_runs(choice)
        # <w:del>, <w:txbxContent>, <w:drawing>, <w:pict>, <w:pPr> はスキップ


def paragraph_plain(p_elem: ET.Element) -> str:
    return ''.join(extract_run_text(r) for r in iter_direct_runs(p_elem))


def paragraph_marked(p_elem: ET.Element) -> str:
    out = []
    for r in iter_direct_runs(p_elem):
        t = extract_run_text(r)
        if not t:
            continue
        is_red, has_ul, has_hl, is_sup = run_props(r)
        if is_red and has_ul:
            t = f'[[{t}]]'
        if has_hl:
            t = f'[HL:{t}]'
        if is_sup:
            t = f'^{t}^'
        out.append(t)
    return ''.join(out).replace(']][[', '').replace('^^', '')


def iter_paragraphs(elem: ET.Element):
    """<w:p> を文書順にたどる。mc:Fallback の中はテキストボックスの重複なので降りない。"""
    for child in elem:
        if child.tag == f'{{{MC_NS}}}Fallback':
            continue
        if child.tag == f'{W}p':
            yield child
        yield from iter_paragraphs(child)


def body_paragraphs(root: ET.Element) -> list[ET.Element]:
    body = root.find(f'{W}body')
    return list(iter_paragraphs(body if body is not None else root))


def load_xml_paragraphs(xml_bytes: bytes) -> list[ET.Element]:
    return body_paragraphs(ET.fromstring(xml_bytes))


def is_docx(path: str) -> bool:
    return Path(path).suffix.lower() == '.docx'


def read_docx_parts(path: str) -> dict[str, bytes]:
    parts = {}
    with zipfile.ZipFile(path, 'r') as z:
        for name in z.namelist():
            if name == 'word/document.xml' or AUX_PART_RX.fullmatch(name):
                parts[name] = z.read(name)
    return parts


def load_plain_paragraphs(path: str) -> tuple[list[str], list[str]]:
    """ファイル(.docx / .md / .txt)から (plain段落リスト, marked段落リスト) を返す。"""
    if is_docx(path):
        with zipfile.ZipFile(path, 'r') as z:
            xml_bytes = z.read('word/document.xml')
        p_elems = load_xml_paragraphs(xml_bytes)
        return [paragraph_plain(p) for p in p_elems], [paragraph_marked(p) for p in p_elems]
    lines = read_text_auto(path).splitlines()
    return lines, lines


def read_text_auto(path: str) -> str:
    """UTF-8(BOM可)を優先し、だめなら Shift_JIS(cp932) として読む。"""
    data = Path(path).read_bytes()
    for enc in ('utf-8-sig', 'cp932'):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode('utf-8', errors='replace')


ABSTRACT_SUBHEAD_RX = re.compile(
    r'(?:目的|背景|背景と目的|方法|対象|対象と方法|結果|結論|考察|Background|Objectives?|Purpose|Aims?|Methods?|Results?|Conclusions?)',
    re.IGNORECASE,
)
ABSTRACT_END_RX = re.compile(
    r'(?:キーワード|Key\s*words?|索引用語|はじめに|緒言|序論|序文|Introduction|症例提示|症例|本文)(?!\w)',
    re.IGNORECASE,
)
INLINE_SUBHEAD_RX = re.compile(r'^[【\[［〔■●◆]?\s*' + ABSTRACT_SUBHEAD_RX.pattern + r'\s*[】\]］〕:：]\s*\S', re.IGNORECASE)


def extract_abstract(body: list[tuple[int, str]]) -> tuple[list[tuple[int, str]], bool]:
    """要旨の段落と、範囲を確定できたかどうかを返す。

    「目的・方法・結果・結論」の小見出しを持つ構造化要旨は、小見出しを越えて要旨として数える。
    要旨の終わり(キーワード、本文の最初の見出し、同じ小見出しの2回目)が見つからなければ、範囲は不確か。
    """
    abstract, seen_sub, in_abs = [], set(), False
    for idx, t in body:
        s = t.strip()
        if not s:
            continue
        if not in_abs:
            in_abs = is_abstract_heading(s)
            continue
        if HRULE_RX.match(s):                             # 区切り線は数えない
            continue
        s = MD_STRONG_RX.sub('', s).strip()               # 「**【目的】** 本研究は…」の太字記号を外して判定する
        core = heading_core(s)
        if INLINE_SUBHEAD_RX.match(s):                    # 「【目的】本研究は…」は要旨の本文
            abstract.append((idx, t))
        elif ABSTRACT_SUBHEAD_RX.fullmatch(core):         # 小見出しだけの行
            if core.lower() in seen_sub:                  # 2回目は本文の見出し
                return abstract, True
            seen_sub.add(core.lower())
        elif ABSTRACT_END_RX.match(core) and (len(core) <= 14 or re.match(r'(?:キーワード|Key\s*words?|索引用語)', core, re.I)):
            return abstract, True
        elif is_section_heading(s):
            return abstract, True
        else:
            abstract.append((idx, t))
    return abstract, False


def split_manuscript(paras: list[str]) -> dict:
    """段落を 本文・参考文献・文献より後ろの記載・要旨 に分ける(すべて元の段落番号付き)。"""
    ref_start = None
    for i, t in enumerate(paras):
        if is_ref_heading(t):
            ref_start = i
            break
    if ref_start is None:
        body = list(enumerate(paras))
        refs, after_refs = [], []
    else:
        body = list(enumerate(paras[:ref_start]))
        refs, after_refs = split_reference_zone(list(enumerate(paras[ref_start + 1:], start=ref_start + 1)))
    abstract, abstract_confident = extract_abstract(body)
    return {'body': body, 'refs': refs, 'after_refs': after_refs,
            'abstract': abstract, 'abstract_confident': abstract_confident}


def split_sections(paras: list[str]) -> tuple[list[tuple[int, str]], list[tuple[int, str]], list[tuple[int, str]], bool]:
    """段落を (本文, 参考文献, 要旨, 要旨範囲確定フラグ) に分離する。文献より後ろの記載はどれにも含めない。"""
    m = split_manuscript(paras)
    return m['body'], m['refs'], m['abstract'], m['abstract_confident']


def count_chars(text: str) -> dict[str, float | int]:
    """単純文字数(空白改行除く)・半角0.5換算文字数・英単語数を実測する。"""
    compact = re.sub(r'\s+', '', text)
    simple = len(compact)
    half_ascii = sum(1 for ch in compact if ord(ch) < 128)
    full_equiv = (simple - half_ascii) + half_ascii * 0.5
    # 英文の語数: ハイフン・アポストロフィ・スラッシュ結合語(65-year-old, Sjögren's, g/dL 等)を1語とし、
    # 和文文字に密着する数字(50歳代, 1例 等)は英単語に数えない
    en_words = 0
    for m in re.finditer(r"[A-Za-zÀ-ÖØ-öø-ÿ0-9]+(?:['’.\-/][A-Za-zÀ-ÖØ-öø-ÿ0-9]+)*", text):
        tok = m.group(0)
        if not re.search(r'[A-Za-zÀ-ÖØ-öø-ÿ]', tok):
            prev_ch = text[m.start() - 1] if m.start() > 0 else ''
            next_ch = text[m.end()] if m.end() < len(text) else ''
            if re.match(r'[\u3040-\u30ff\u4e00-\u9fff]', prev_ch) or re.match(r'[\u3040-\u30ff\u4e00-\u9fff]', next_ch):
                continue
        en_words += 1
    return {
        'simple_chars': simple,
        'half_width_equiv': round(full_equiv, 1),
        'english_words': en_words,
    }


PAREN_OPENERS, PAREN_CLOSERS = '(（', ')）'
NUM_SPEC_TAIL_RX = re.compile(r'(?<![\d.])(\d+(?:\s*[,，、\-–−〜～~]\s*\d+)*)$')
ENUM_LETTER_TAIL_RX = re.compile(r'(?:^|[\s\u3000。．，、,.;:；：])[A-Za-zア-ンⅰ-ⅹ]$')
# 番号の直前がこれらなら引用ではなく箇条書き「1) …，2) …」とみなす
ENUM_PRECEDING = set(' \t\u3000。．，、,.;:；：・')
SUP_CITATION_RX = re.compile(r'\^(\d+(?:[,，、\-–−〜～~]\s*\d+)*)\^')
SQUARE_CITATION_RX = re.compile(r'[\[［](\d+(?:[,，、\-–−〜～~]\s*\d+)*)[\]］]')
# 上付き数字の直前が数字・単位なら指数(10^9^/L, m^2^)であり引用ではない
SUP_EXPONENT_BEFORE_RX = re.compile(r'(?:\d|(?<![A-Za-z])(?:m|cm|mm|km|μm|nm|s|L))$')


# 区切りは「,」と「-」にそろえる(連続を拾う側と、引用番号として読む側で受け付ける文字を食い違わせない)
UNI_SUP_TABLE = str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹˒，、⁻‐–−〜～~', '0123456789,,,-------')
HTML_SUP_TABLE = str.maketrans('，、‐–−〜～~', ',,------')
UNI_SUP_RUN_RX = re.compile(r'(?<![⁺⁻])⁽?([⁰¹²³⁴⁵⁶⁷⁸⁹]+(?:[˒,，、⁻\-–−‐〜～~][⁰¹²³⁴⁵⁶⁷⁸⁹]+)*)(⁾|[)）])?(?![⁺⁻])')
HTML_SUP_RX = re.compile(r'<sup>\s*[\(（\[]?\s*(\d+(?:\s*[,，、\-–−‐〜～~]\s*\d+)*)\s*[\)）\]]?\s*</sup>', re.IGNORECASE)
SUP_RANGE_JOIN_RX = re.compile(r'\^(\d+(?:[,，\-–−]\d+)*)\^\s*[〜～~\-–−‐]\s*\^(\d+)\^')


def normalize_sup_markup(text: str) -> str:
    """Unicode の上付き数字「²⁾」「²˒⁴⁾」「⁶⁾～⁹⁾」と HTML の「<sup>8–12)</sup>」を、上付きの目印「^8-12^」にそろえる。

    AI の出力に多い書き方で、そのままでは引用番号として拾えず、片括弧が括弧の対応漏れに見える。
    指数(m²、10⁹)かどうかは、目印に直したあと直前の文字で判定する。
    """
    def uni(m: 're.Match') -> str:
        close = m.group(2) or ''
        if close != '⁾' and SUP_EXPONENT_BEFORE_RX.search(m.string[:m.start()]):
            return m.group(0)  # 「m²」「10⁹」は指数。後ろの閉じ括弧も本来の括弧として残す
        return '^' + m.group(1).translate(UNI_SUP_TABLE) + '^'
    s = UNI_SUP_RUN_RX.sub(uni, text)
    s = HTML_SUP_RX.sub(lambda m: '^' + re.sub(r'\s+', '', m.group(1)).translate(HTML_SUP_TABLE) + '^', s)
    return SUP_RANGE_JOIN_RX.sub(r'^\1-\2^', s)


def scan_parens(text: str) -> tuple[int, list[int]]:
    """丸括弧(全角・半角の混在可)を走査し、(閉じられていない開き括弧の数, 対応する開きのない閉じ括弧の位置) を返す。"""
    depth = 0
    orphans = []
    for i, ch in enumerate(text):
        if ch in PAREN_OPENERS:
            depth += 1
        elif ch in PAREN_CLOSERS:
            if depth > 0:
                depth -= 1
            else:
                orphans.append(i)
    return depth, orphans


def trailing_number_spec(text: str, close_pos: int):
    """閉じ括弧の直前が「1」「2,3」「4-6」のような番号なら (番号文字列, 開始位置) を返す(小数 5.2 は対象外)。"""
    m = NUM_SPEC_TAIL_RX.search(text[:close_pos])
    return (m.group(1), m.start(1)) if m else None


def check_brackets(paras: list[tuple[int, str]]) -> list[dict]:
    """段落単位の括弧対応漏れを検知する。

    丸括弧は対応関係を追って判定し、和文の引用番号「…された1)。」や箇条書き「1) …」「a) …」の
    片括弧は対応漏れに数えない。全角と半角の組み合わせ「(…）」も対応しているとみなす。
    """
    findings = []
    for idx, t in paras:
        t = normalize_sup_markup(t)
        unclosed, orphans = scan_parens(t)
        stray = [
            pos for pos in orphans
            if trailing_number_spec(t, pos) is None and not ENUM_LETTER_TAIL_RX.search(t[:pos])
        ]
        if unclosed or stray:
            n_open = sum(t.count(ch) for ch in PAREN_OPENERS)
            findings.append({
                'paragraph': idx,
                'pair': '()',
                'open': n_open,
                'close': n_open - unclosed + len(stray),
                'snippet': t[:60],
            })
        for op, cl in [('[', ']'), ('「', '」'), ('『', '』')]:
            c_op, c_cl = t.count(op), t.count(cl)
            if c_op != c_cl:
                findings.append({
                    'paragraph': idx,
                    'pair': f'{op}{cl}',
                    'open': c_op,
                    'close': c_cl,
                    'snippet': t[:60],
                })
    return findings


def expand_num_spec(spec: str) -> list[int]:
    nums = []
    for part in re.split(r'[,，、]\s*', spec.strip()):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r'(\d+)\s*[-–−〜～~]\s*(\d+)', part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a <= b <= a + 50:
                nums.extend(range(a, b + 1))
        elif part.isdigit():
            nums.append(int(part))
    return nums


def find_citation_numbers(line: str) -> list[int]:
    """1行から引用番号を出現順に取り出す。

    対象: 上付き ^1^ / ^1)^、角括弧 [1] [1-3]、片括弧 「…された1)。」。
    「(図1)」「(基準値 5-152)」「(n=120)」のように開き括弧と対になる閉じ括弧、
    箇条書きの「1) …」、指数(10^9^/L)は引用として数えない。
    """
    s = normalize_sup_markup(line.replace('[[', '').replace(']]', ''))  # 赤字下線マーカーを除去
    found = []  # (位置, 番号文字列)
    for m in SUP_CITATION_RX.finditer(s):
        if not SUP_EXPONENT_BEFORE_RX.search(s[:m.start()]):
            found.append((m.start(), m.group(1)))
    for m in SQUARE_CITATION_RX.finditer(s):
        if m.start() > 0:  # 行頭の [1] は箇条書き
            found.append((m.start(), m.group(1)))
    _, orphans = scan_parens(s)
    for pos in orphans:
        spec = trailing_number_spec(s, pos)
        if spec is None:
            continue
        text, start = spec
        if start == 0 or s[start - 1] in ENUM_PRECEDING:
            continue
        found.append((start, text))

    nums = []
    for _, text in sorted(found):
        nums.extend(n for n in expand_num_spec(text) if 1 <= n <= 300)
    return nums


def check_citations(body_marked: list[tuple[int, str]], refs: list[tuple[int, str]]) -> dict:
    """本文中のバンクーバー番号の初出順・連番と、参考文献件数との整合を検証する。"""
    cited_order = []
    seen = set()
    for _, line in body_marked:
        for n in find_citation_numbers(line.strip()):
            if n not in seen:
                seen.add(n)
                cited_order.append(n)

    ref_count = count_reference_items(refs)

    issues = []
    notes = []  # 雑誌の方式しだいで正当なもの(警告に数えない)
    if cited_order:
        max_n = max(cited_order)
        expected = list(range(1, max_n + 1))
        missing = sorted(set(expected) - set(cited_order))
        if missing:
            shown = ', '.join(str(n) for n in missing[:10])
            more = f' ほか{len(missing) - 10}件' if len(missing) > 10 else ''
            issues.append(f'本文引用番号の飛び番: [{shown}]{more}')
        if cited_order != expected and not missing:
            notes.append('引用番号が初出順ではありません(文献リストを著者名順に並べる雑誌では問題なし)')
        if ref_count > 0 and ref_count != max_n:
            issues.append(f'本文最大引用番号({max_n})と参考文献リスト件数({ref_count})が不一致')
    elif ref_count > 0:
        notes.append(f'本文から引用番号を検出できませんでした(文献 {ref_count} 件)。著者名・年方式でなければ、引用番号の書き方を確認してください(引用番号の整合は未確認)')
    return {
        'cited_unique_count': len(cited_order),
        'first_appearance_order': cited_order[:30],
        'reference_list_count': ref_count,
        'issues': issues,
        'notes': notes,
    }


def _is_non_patient_date(text: str, start: int, end: int) -> bool:
    """研究期間・調査期間・検索日など、患者個人の受診日ではない日付か判定する。"""
    if text[start:end].endswith('生') or text[end:end + 1] == '生':
        return False
    range_start, range_end, is_range = start, end, False
    # 直前に別の日付と範囲記号(～・から等)が続いていれば、その範囲の先頭から判定する
    win_start = max(0, start - 30)
    prev_matches = list(ANY_DATE_RX.finditer(text, win_start, start))
    if prev_matches and DATE_RANGE_JOIN_RX.fullmatch(text[prev_matches[-1].end():start]):
        range_start = prev_matches[-1].start()
        is_range = True
    else:
        join_m = DATE_RANGE_JOIN_RX.match(text, end)
        if join_m:
            next_m = ANY_DATE_RX.match(text, join_m.end())
            if next_m:
                range_end = next_m.end()
                is_range = True
    if DATE_SKIP_BEFORE_RX.search(text[max(0, range_start - 60):range_start]):
        return True
    if DATE_SKIP_AFTER_RX.match(text[range_end:range_end + 30]):
        return True
    if is_range:
        sent_start = max(text.rfind('。', 0, range_start), text.rfind('．', 0, range_start), text.rfind('\n', 0, range_start)) + 1
        sent_ends = [p for p in (text.find('。', range_end), text.find('．', range_end), text.find('\n', range_end)) if p >= 0]
        sent_end = min(sent_ends) if sent_ends else len(text)
        sentence = text[sent_start:sent_end]
        if STUDY_PERIOD_SENTENCE_RX.search(sentence) and not CASE_SENTENCE_RX.search(sentence):
            return True
    return False


def iter_rule_hits(rule: tuple, text: str):
    """LINT_RULES の1ルールを text に適用し、除外文脈に当たらない一致だけを返す。"""
    rule_id = rule[0]
    rx = rule[3]
    skip_before = rule[4] if len(rule) > 4 else None
    is_date_rule = rule_id in DATE_RULE_IDS
    for m in rx.finditer(text):
        if is_date_rule:
            if _is_non_patient_date(text, m.start(), m.end()):
                continue
        elif skip_before is not None:
            if rule_id == 'pii_patient_id' and m.group(0).startswith(('患者', 'カルテ', '診察券')):
                yield m
                continue
            ctx = text[max(0, m.start() - 60):m.start()]
            sm = skip_before.search(ctx)
            if sm and not (rule_id in ID_RULE_IDS and PATIENT_LABEL_BEFORE_RX.search(ctx[:sm.start()])):
                continue
        yield m


def load_docx_bundle(path: str) -> dict:
    """1回の ZIP 展開と document.xml パースで audit に必要な全パーツを読み込む。"""
    parts: dict[str, bytes] = {}
    core_xml = None
    with zipfile.ZipFile(path, 'r') as z:
        for name in z.namelist():
            if name == 'word/document.xml' or AUX_PART_RX.fullmatch(name):
                parts[name] = z.read(name)
            elif name == 'docProps/core.xml':
                core_xml = z.read(name)
    doc_root = ET.fromstring(parts['word/document.xml'])
    return {'parts': parts, 'doc_root': doc_root, 'core_xml': core_xml}


def run_lint_analysis(path: str, doc_root: ET.Element | None = None, lang: str = 'ja') -> dict:
    if doc_root is not None:
        p_elems = body_paragraphs(doc_root)
        plain_paras = [paragraph_plain(p) for p in p_elems]
        marked_paras = [paragraph_marked(p) for p in p_elems]
    else:
        plain_paras, marked_paras = load_plain_paragraphs(path)
    parts = split_manuscript(plain_paras)
    body, refs, abstract, after_refs = parts['body'], parts['refs'], parts['abstract'], parts['after_refs']
    body_marked = [(idx, marked_paras[idx]) for idx, _ in body]
    body_text = '\n'.join(t for _, t in body)
    checked = body + after_refs  # 文献より後ろ(謝辞・図の説明・AI の後書き)も表記と個人情報は点検する
    abs_text = '\n'.join(t for _, t in abstract)

    rule_results = []
    warn_count = 0
    info_count = 0

    is_markdown = str(path).lower().endswith('.md')
    for rule in LINT_RULES:
        rule_id, label, severity = rule[0], rule[1], rule[2]
        if not rule_applies(rule_id, lang):
            continue
        hits = []
        for idx, t in ([] if (rule_id == 'markdown_syntax' and is_markdown) else checked):
            for m in iter_rule_hits(rule, t):
                hits.append({
                    'paragraph': idx,
                    'match': m.group(0),
                    'context': t[max(0, m.start() - 12):m.end() + 12],
                })
        if hits:
            if severity == 'WARN':
                warn_count += len(hits)
            else:
                info_count += len(hits)
        rule_results.append({'id': rule_id, 'label': label, 'severity': severity, 'hits': hits})

    mix_results = []
    for mix_id, label, severity, variants in MIX_GROUPS:
        if not mix_applies(mix_id, lang):
            continue
        found = {}
        for vlabel, pat in variants:
            cnt = len(re.findall(pat, body_text))
            if cnt > 0:
                found[vlabel] = cnt
        is_mixed = len(found) >= 2
        if is_mixed:
            if severity == 'WARN':
                warn_count += 1
            else:
                info_count += 1
        mix_results.append({'id': mix_id, 'label': label, 'severity': severity, 'mixed': is_mixed, 'counts': found})

    bracket_issues = check_brackets(checked)
    warn_count += len(bracket_issues)

    citation_check = check_citations(body_marked, refs)
    warn_count += len(citation_check['issues'])
    info_count += len(citation_check['notes'])

    return {
        'file': path,
        'lang': lang,
        'body_paragraphs': len(body),
        'reference_paragraphs': count_reference_items(refs),
        'after_refs_paragraphs': len([t for _, t in after_refs if t.strip()]),
        'body_counts': count_chars(body_text),
        'abstract_counts': count_chars(abs_text) if abs_text.strip() else None,
        'rule_results': rule_results,
        'mix_results': mix_results,
        'bracket_issues': bracket_issues,
        'citation_check': citation_check,
        'total_warnings': warn_count,
        'total_infos': info_count,
    }


def run_marks_analysis(path: str, doc_root: ET.Element | None = None) -> dict:
    if doc_root is None:
        with zipfile.ZipFile(path, 'r') as z:
            xml_bytes = z.read('word/document.xml')
        root = ET.fromstring(xml_bytes)
    else:
        root = doc_root
    p_elems = body_paragraphs(root)

    both = red_only = ul_only = 0
    marked_items = []
    for i, p in enumerate(p_elems):
        buf = []
        for r in iter_direct_runs(p):
            t = extract_run_text(r)
            if not t:
                continue
            red, ul, _, _ = run_props(r)
            both += int(red and ul)
            red_only += int(red and not ul)
            ul_only += int(ul and not red)
            if red and ul:
                buf.append(t)
            elif buf:
                marked_items.append({'paragraph': i, 'text': ''.join(buf)})
                buf.clear()
        if buf:
            marked_items.append({'paragraph': i, 'text': ''.join(buf)})

    ins_count = sum(1 for _ in root.iter(f'{W}ins'))
    del_count = sum(1 for _ in root.iter(f'{W}del'))
    return {
        'red_and_underline': both,
        'red_only': red_only,
        'underline_only': ul_only,
        'tracked_insertions': ins_count,
        'tracked_deletions': del_count,
        'items': marked_items,
    }


def run_aux_parts_analysis(path: str, parts: dict[str, bytes] | None = None) -> list[dict]:
    """ヘッダー・フッター・脚注・文末脚注・コメントの残存テキストとPII疑いを監査する。"""
    parts = read_docx_parts(path) if parts is None else parts
    findings = []
    pii_rules = [rule for rule in LINT_RULES if rule[0].startswith('pii_')]

    for name, data in sorted(parts.items()):
        if name == 'word/document.xml':
            continue
        p_elems = load_xml_paragraphs(data)
        texts = [paragraph_plain(p).strip() for p in p_elems if paragraph_plain(p).strip()]
        if not texts:
            continue
        joined = ' / '.join(texts)
        pii_hits = []
        for rule in pii_rules:
            pii_hits.extend(m.group(0) for m in iter_rule_hits(rule, joined))
        findings.append({
            'part': name,
            'entries': len(texts),
            'sample': joined[:120],
            'pii_hits': pii_hits,
            'is_comment': name == 'word/comments.xml',
        })
    return findings


def collect_author_names(
    path: str,
    doc_root: ET.Element | None = None,
    comments_xml: bytes | None = None,
    core_xml: bytes | None = None,
    preloaded: bool = False,
) -> dict[str, list[str]]:
    """文書プロパティの作成者・最終更新者と、コメント・変更履歴の記入者名を集める(盲検査読では削除が必要)。"""
    found: dict[str, list[str]] = {}
    if not preloaded:
        with zipfile.ZipFile(path, 'r') as z:
            names = z.namelist()
            if 'docProps/core.xml' in names:
                core_xml = z.read('docProps/core.xml')
            if 'word/document.xml' in names and doc_root is None:
                doc_root = ET.fromstring(z.read('word/document.xml'))
            if 'word/comments.xml' in names:
                comments_xml = z.read('word/comments.xml')
    if core_xml:
        root = ET.fromstring(core_xml)
        for el in root.iter():
            tag = el.tag.split('}')[-1]
            if tag in ('creator', 'lastModifiedBy') and (el.text or '').strip():
                found.setdefault({'creator': '作成者', 'lastModifiedBy': '最終更新者'}[tag], []).append(el.text.strip())
    for root, label in (
        (doc_root, '変更履歴の記入者'),
        (ET.fromstring(comments_xml) if comments_xml else None, 'コメントの記入者'),
    ):
        if root is not None:
            authors = sorted({v for el in root.iter() for k, v in el.attrib.items() if k == f'{W}author' and v})
            if authors:
                found[label] = authors
    return found


def cmd_dump(args):
    plain_paras, marked_paras = load_plain_paragraphs(args.file)
    if getattr(args, 'plain', False):
        # redline に渡す修正用テキスト。書式マーカーを付けず、\・改行・タブをエスケープする
        for i, s in enumerate(plain_paras):
            if s.strip():
                escaped = s.replace('\\', '\\\\').replace('\n', '\\n').replace('\t', '\\t')
                print(f'[{i}] {escaped}')
        return
    for i, s in enumerate(marked_paras):
        if s.strip():
            print(f'[{i}] {s}')


DIFF_NUM_RX = re.compile(r'(?<![A-Za-z0-9])\d+(?:[.,]\d+)?(?:\s*(?:%|℃|mg/d[Ll]|g/d[Ll]|ng/m[Ll]|U/[Ll]|mEq/[Ll]|mmHg|mm|cm|m|kg|mg|μg|ug|日|週|か月|カ月|ヶ月|年|歳|例|名))?')
DIFF_DOI_RX = re.compile(r'10\.\d{4,9}/[^\s,;)\]}>」』、。]+')


def compute_diff_report(old_path: str, new_path: str) -> dict:
    a, _ = load_plain_paragraphs(old_path)
    b, _ = load_plain_paragraphs(new_path)
    blocks = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == 'equal':
            continue
        o, w = '\n'.join(a[i1:i2]), '\n'.join(b[j1:j2])
        segments = []
        for t, x1, x2, y1, y2 in difflib.SequenceMatcher(None, o, w, autojunk=False).get_opcodes():
            if t != 'equal':
                segments.append({
                    'op': t,
                    'old': o[x1:x2],
                    'new': w[y1:y2],
                    'context': o[max(0, x1 - 10):x1],
                })
        old_nums, new_nums = set(DIFF_NUM_RX.findall(o)), set(DIFF_NUM_RX.findall(w))
        old_dois, new_dois = set(DIFF_DOI_RX.findall(o)), set(DIFF_DOI_RX.findall(w))
        blocks.append({
            'tag': tag,
            'old_range': [i1, i2],
            'new_range': [j1, j2],
            'segments': segments,
            'numeric_deltas': {
                'removed': sorted(old_nums - new_nums),
                'added': sorted(new_nums - old_nums),
            },
            'doi_deltas': {
                'removed': sorted(old_dois - new_dois),
                'added': sorted(new_dois - old_dois),
            },
        })
    return {
        'paragraphs_old': len(a),
        'paragraphs_new': len(b),
        'changed_block_count': len(blocks),
        'blocks_with_numeric_delta': sum(
            1 for blk in blocks if blk['numeric_deltas']['removed'] or blk['numeric_deltas']['added']
        ),
        'blocks_with_doi_delta': sum(
            1 for blk in blocks if blk['doi_deltas']['removed'] or blk['doi_deltas']['added']
        ),
        'changed_blocks': blocks,
    }


def cmd_diff(args):
    report = compute_diff_report(args.old, args.new)
    if getattr(args, 'json', False):
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    print(f"paragraphs: {report['paragraphs_old']} -> {report['paragraphs_new']}")
    for blk in report['changed_blocks']:
        i1, i2 = blk['old_range']
        j1, j2 = blk['new_range']
        print(f"===== {blk['tag']}: old[{i1}:{i2}] new[{j1}:{j2}]")
        for seg in blk['segments']:
            ctx = seg['context'].replace('\n', '\\n')
            old_seg = seg['old'].replace('\n', '\\n')
            new_seg = seg['new'].replace('\n', '\\n')
            print(f"  {seg['op']}: \"{old_seg}\" -> \"{new_seg}\" (after: {ctx})")
    print(f"--- changed_blocks: {report['changed_block_count']}")


def cmd_grep(args):
    rx = re.compile(args.regex)
    n = 0
    if is_docx(args.file) and args.all_parts:
        for name, data in sorted(read_docx_parts(args.file).items()):
            for i, p in enumerate(load_xml_paragraphs(data)):
                t = paragraph_plain(p)
                for m in rx.finditer(t):
                    n += 1
                    print(f'[{name}:{i}] ...{t[max(0, m.start() - 12):m.end() + 12]}...')
    else:
        paras, _ = load_plain_paragraphs(args.file)
        for i, t in enumerate(paras):
            for m in rx.finditer(t):
                n += 1
                print(f'[{i}] ...{t[max(0, m.start() - 12):m.end() + 12]}...')
    print(f'--- matches: {n}')


def print_lint_report(res: dict, verbose: bool = False):
    bc = res['body_counts']
    print('=== [0] 文字数・基本情報(本文・文献分離済み) ===')
    print(
        f"本文段落: {res['body_paragraphs']} / 文献項目: {res['reference_paragraphs']} / "
        f"文献より前の文字数(標題・要旨を含む): 単純{bc['simple_chars']}字 (半角0.5換算 {bc['half_width_equiv']}字 / 英単語 {bc['english_words']}語)"
    )
    print('本文だけの字数(要旨・文献を除く)は limits で数える。投稿規定との照合や著者への報告には limits の値を使う')
    if res['abstract_counts']:
        ac = res['abstract_counts']
        print(
            f"要旨文字数: 単純{ac['simple_chars']}字 (半角0.5換算 {ac['half_width_equiv']}字 / 英単語 {ac['english_words']}語)"
        )
    if res.get('after_refs_paragraphs'):
        print(f"文献より後ろの記載: {res['after_refs_paragraphs']}段落 (謝辞・図の説明・原稿外の記載など。文献には数えず、下の表記・個人情報の点検には含める)")

    print('\n=== [1] 標準表記・用字用語・書式・PIIチェック(本文) ===')
    hit_rules = 0
    for r in res['rule_results']:
        if r['hits']:
            hit_rules += 1
            print(f"[{r['severity']}] {r['label']} ({len(r['hits'])}件)")
            for h in r['hits'][:5 if r['severity'] == 'WARN' else 2]:
                print(f"   段落[{h['paragraph']}]: ...{h['context']}...")
        elif verbose:
            print(f"[PASS] {r['label']}")
    if not verbose and hit_rules == 0:
        print(f"[PASS] 該当なし ({len(res['rule_results'])}項目検査)")

    print('\n=== [2] 論文内の表記ゆれ混在チェック(本文) ===')
    mixed_groups = 0
    for m in res['mix_results']:
        if m['mixed']:
            mixed_groups += 1
            detail = ' / '.join(f'{k}:{v}件' for k, v in m['counts'].items())
            print(f"[{m['severity']}] {m['label']} -> {detail}")
        elif verbose:
            detail = ', '.join(f'{k}:{v}件' for k, v in m['counts'].items()) or '該当語なし'
            print(f"[PASS] {m['label']} ({detail})")
    if not verbose and mixed_groups == 0:
        print(f"[PASS] 表記ゆれ混在なし ({len(res['mix_results'])}項目検査)")

    print('\n=== [3] 括弧対応・引用番号整合チェック ===')
    if res['bracket_issues']:
        for bi in res['bracket_issues'][:5]:
            print(f"[WARN] 括弧不一致 段落[{bi['paragraph']}] {bi['pair']} (開:{bi['open']} / 閉:{bi['close']})")
    else:
        print('[PASS] 括弧の対応漏れなし')

    cc = res['citation_check']
    for note in cc['notes']:
        print(f'[INFO] {note}')
    if cc['issues']:
        for ci in cc['issues']:
            print(f'[WARN] {ci}')
    elif cc['cited_unique_count'] or not cc['reference_list_count']:
        print(
            f"[PASS] 引用番号チェック (本文引用ユニーク数:{cc['cited_unique_count']} / 参考文献項目数:{cc['reference_list_count']})"
        )

    print(f"\n--- total_warnings: {res['total_warnings']} / total_infos: {res['total_infos']}")
    print('凡例: WARN は誤りか原稿内の混在。INFO は雑誌・領域の流儀で決まる表記で、原稿内で一貫していれば直す必要はありません。')


def cmd_lint(args):
    res = run_lint_analysis(args.file, lang=getattr(args, 'lang', 'ja'))
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print_lint_report(res, verbose=args.verbose)
    if args.strict and res['total_warnings'] > 0:
        sys.exit(1)


def cmd_audit(args):
    bundle = load_docx_bundle(args.docx)
    doc_root = bundle['doc_root']
    parts = bundle['parts']
    lint_res = run_lint_analysis(args.docx, doc_root=doc_root, lang=getattr(args, 'lang', 'ja'))
    marks_res = run_marks_analysis(args.docx, doc_root=doc_root)
    aux_res = run_aux_parts_analysis(args.docx, parts=parts)

    aux_warnings = 0
    for part in aux_res:
        if part['is_comment']:
            aux_warnings += 1
        aux_warnings += len(part['pii_hits'])
    if marks_res['red_only'] > 0:
        aux_warnings += marks_res['red_only']
    if marks_res['tracked_insertions'] > 0 or marks_res['tracked_deletions'] > 0:
        aux_warnings += 1

    author_names = collect_author_names(
        args.docx,
        doc_root=doc_root,
        comments_xml=parts.get('word/comments.xml'),
        core_xml=bundle['core_xml'],
        preloaded=True,
    )
    if args.blind:
        aux_warnings += len(author_names)
    total_warnings = lint_res['total_warnings'] + aux_warnings
    combined = {
        'author_names': author_names,
        'lint': lint_res,
        'marks': marks_res,
        'aux_parts': aux_res,
        'total_warnings': total_warnings,
    }
    if args.json:
        print(json.dumps(combined, ensure_ascii=False, indent=2))
    else:
        print_lint_report(lint_res, verbose=args.verbose)
        print('\n=== [4] .docx 書式・変更履歴監査 ===')
        print(
            f"赤字+下線: {marks_res['red_and_underline']} / 赤のみ: {marks_res['red_only']} / "
            f"下線のみ: {marks_res['underline_only']} / 変更履歴(挿入:{marks_res['tracked_insertions']}, 削除:{marks_res['tracked_deletions']})"
        )
        if marks_res['tracked_insertions'] or marks_res['tracked_deletions']:
            print('[WARN] 未承認のWord変更履歴(Track Changes)が残存しています')
        print('\n=== [5] 補助XMLパーツ監査(ヘッダー/フッター/脚注/コメント) ===')
        if not aux_res:
            print('[PASS] 補助パーツにテキスト・コメント残存なし')
        for part in aux_res:
            tag = 'WARN' if (part['is_comment'] or part['pii_hits']) else 'INFO'
            note = ' [コメント残存!]' if part['is_comment'] else ''
            pii_note = f" [PII疑い: {part['pii_hits']}]" if part['pii_hits'] else ''
            print(f"[{tag}] {part['part']} ({part['entries']}件){note}{pii_note}: {part['sample']}")
        for label, names in author_names.items():
            print(f"[{'WARN' if args.blind else 'INFO'}] {label}の名前が残っています: {', '.join(names)}"
                  + ('' if args.blind else ' (盲検査読の雑誌では削除が必要。--blind で警告として数える)'))
        print(f'\n=== AUDIT total_warnings: {total_warnings} ===')

    if args.strict and total_warnings > 0:
        sys.exit(1)


def _register_xml_namespaces(xml_bytes: bytes):
    for _, (prefix, uri) in ET.iterparse(io.BytesIO(xml_bytes), events=['start-ns']):
        if prefix and not re.fullmatch(r'ns\d+', prefix):
            ET.register_namespace(prefix, uri)


def clean_document_xml(xml_bytes: bytes, clear_all_red: bool) -> tuple[bytes, dict[str, int]]:
    """<w:r> 直下の <w:rPr> だけを対象に赤字＋実下線(または全赤字)を安全に解除する(<w:pPr> 内には触れない)。"""
    _register_xml_namespaces(xml_bytes)
    root = ET.fromstring(xml_bytes)
    stats = {'cleared_both': 0, 'cleared_red_only': 0}
    for r in root.iter(f'{W}r'):
        rpr = r.find(f'{W}rPr')
        if rpr is None:
            continue
        color_el = rpr.find(f'{W}color')
        u_el = rpr.find(f'{W}u')
        has_red = bool(color_el is not None and is_red_hex(color_el.attrib.get(f'{W}val', '')))
        has_real_ul = bool(u_el is not None and u_el.attrib.get(f'{W}val', 'single').lower() != 'none')
        if has_red and has_real_ul:
            stats['cleared_both'] += 1
            rpr.remove(color_el)
            rpr.remove(u_el)
        elif clear_all_red and has_red:
            stats['cleared_red_only'] += 1
            rpr.remove(color_el)
    return serialize_document(root, xml_bytes.decode('utf-8')), stats


MD_LINK_STRIP_RX = re.compile(r'\[([^\[\]\n]+)\]\((https?://[^\s()]*(?:\([^\s()]*\)[^\s()]*)*)\)')
MD_EMPH_STRIP_RX = re.compile(r'(?<![A-Za-z0-9*])(\*{1,3})(?=\S)([^*\n]+?)(?<=\S)\1(?![A-Za-z0-9*])')
MD_TABLE_SEP_RX = re.compile(r'^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$')
MD_CODE_FENCE_RX = re.compile(r'^\s*(`{3,}|~{3,})')
HTML_INLINE_TAG_RX = re.compile(r'</?(?:sup|sub|b|i|u|em|strong|span)\b[^<>\n]{0,40}>', re.IGNORECASE)


def strip_markdown_line(line: str, counts: dict) -> str | None:
    """1行から Markdown 記号を外す。行ごと消す場合(区切り線)は None を返す。

    リンク「[表示](URL)」は、表示が URL か DOI ならそれだけを、そうでなければ「表示 URL」を残す。DOI に括弧が
    含まれていても壊さない(正規表現の手書き置換で DOI の末尾が重複する事故を防ぐための専用処理)。
    """
    def bump(key: str, n: int = 1):
        if n:
            counts[key] = counts.get(key, 0) + n

    if HRULE_RX.match(line):
        bump('区切り線')
        return None
    s = line
    m = re.match(r'^(\s*)#{1,6}\s+', s)
    if m:
        s, _ = m.group(1) + s[m.end():], bump('見出しの #')
    m = re.match(r'^(\s*)>\s?', s)
    if m:
        s, _ = m.group(1) + s[m.end():], bump('引用の >')

    def link(mm: 're.Match') -> str:
        label, url = mm.group(1).strip(), mm.group(2).strip()
        bump('リンク')
        return label if re.match(r'(?:https?://|doi:|10\.\d{4,9}/)', label, re.I) else f'{label} {url}'
    s = MD_LINK_STRIP_RX.sub(link, s)
    s, n = MD_EMPH_STRIP_RX.subn(r'\2', s)
    bump('強調の *', n)
    s, n = re.subn(r'(?<![\w`])`([^`\n]+)`(?![\w`])', r'\1', s)
    bump('コードの `', n)
    s, n = HTML_INLINE_TAG_RX.subn('', s)
    bump('HTML タグ', n)
    if s.count('|') >= 2 and s.strip().startswith('|'):
        cells = [c.strip() for c in s.strip().strip('|').split('|')]
        s = '\t'.join(cells)
        bump('表の行')
    m = re.match(r'^(\s*)[-*+]\s+(?=\S)', s)
    if m:
        s, _ = m.group(1) + '・' + s[m.end():], bump('箇条書きの記号')
    return s.rstrip()


def strip_markdown_lines(lines: list[str], counts: dict | None = None) -> list[str]:
    """複数行から Markdown 記号を外す。コードブロック(``` / ~~~)は囲みの行だけを外し、中身は一切変えない。

    閉じる行のない囲みは、コードブロックとして扱わない(それより後ろの全文が未処理のまま残るのを防ぐ)。
    開始の行だけを外して続きを通常の行として処理し、counts の「閉じていないコードブロック」に数える。
    """
    c = counts if counts is not None else {}

    def bump(key: str):
        c[key] = c.get(key, 0) + 1

    out: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        fm = MD_CODE_FENCE_RX.match(line)
        if fm:
            close_rx = re.compile(rf'^\s*{re.escape(fm.group(1)[0])}{{{len(fm.group(1))},}}\s*$')
            end = next((k for k in range(i + 1, n) if close_rx.match(lines[k])), None)
            if end is None:
                bump('閉じていないコードブロック')
            else:
                out.extend(lines[i + 1:end])
                bump('コードブロックの囲み')
                i = end
            i += 1
            continue
        i += 1
        if '|' in line and MD_TABLE_SEP_RX.match(line):
            bump('表の罫線行')
            continue  # 表の見出し行とデータ行のあいだに空行を入れない
        t = strip_markdown_line(line, c)
        if t is None:
            if out and out[-1] != '':
                out.append('')
            continue
        if t == '' and out and out[-1] == '':
            continue
        out.append(t)
    return out


def cmd_strip_md(args):
    """テキスト原稿(.txt/.md)に残った Markdown 記号を外して別ファイルに書き出す。本文の文字は変えない。"""
    if is_docx(args.input):
        sys.exit('strip-md は .txt / .md 用です。.docx は dump --plain で書き出し、redline で反映してください。')
    if Path(args.input).resolve() == Path(args.output).resolve():
        sys.exit('入力と同じパスには書き出せません。')
    counts: dict[str, int] = {}
    out = strip_markdown_lines(read_text_auto(args.input).splitlines(), counts)
    Path(args.output).write_text('\n'.join(out).strip('\n') + '\n', encoding='utf-8')
    unclosed = counts.pop('閉じていないコードブロック', 0)
    if counts:
        print('外した記号: ' + ' / '.join(f'{k} {v}' for k, v in counts.items()))
    elif not unclosed:
        print('Markdown 記号は見つかりませんでした。')
    if unclosed:
        print(f'[警告] 閉じる行のないコードブロックの開始(``` / ~~~)が {unclosed} 箇所あります。'
              '囲みとして扱わず、続きの行からも記号を外しました。図や表の桁がずれていないか確かめてください。')
    print(f'書き出し: {args.output} (原稿でない文=AI の前置き・後書きは削っていません。読んで判断してください)')


def cmd_clean(args):
    if Path(args.src).resolve() == Path(args.dst).resolve():
        sys.exit('入力と同じパスには書き出せません(原本が壊れます)。別の出力ファイル名を指定してください。')
    # 出力ファイルを作る前に本文を組み立てる(壊れた XML になる場合は、ファイルを書かずに止める)
    with zipfile.ZipFile(args.src, 'r') as zin:
        try:
            doc_bytes, stats = clean_document_xml(zin.read('word/document.xml'), args.all_red)
        except ValueError as e:
            sys.exit(f'{e}。出力を中止します。')
    with zipfile.ZipFile(args.src, 'r') as zin, zipfile.ZipFile(args.dst, 'w', zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = doc_bytes if info.filename == 'word/document.xml' else zin.read(info.filename)
            zout.writestr(info, data, zipfile.ZIP_DEFLATED)
    print(
        f"cleared_red_underline_runs: {stats['cleared_both']} "
        f"/ cleared_red_only_runs: {stats['cleared_red_only']}"
    )
    print(f'wrote: {args.dst}')


# ---------------------------------------------------------------------------
# 投稿規定の上限チェック(字数・文献数・図表数)
# ---------------------------------------------------------------------------
FIGURE_RX = re.compile(r'(?:図|写真|Fig(?:ure)?\.?)\s*([0-9０-９]+)', re.IGNORECASE)
TABLE_RX = re.compile(r'(?:表|Table)\s*([0-9０-９]+)', re.IGNORECASE)


def measure_manuscript(path: str, count_mode: str = 'simple', abstract_only: bool = False) -> dict:
    """原稿の要旨・本文・文献・図表を実測する。

    本文は、要旨と文献リストを除いた部分。要旨の見出しより前(標題・著者・所属)は front_matter として別に数える。
    count_mode: 'simple' は空白を除く全文字を1字、'half' は半角文字を0.5字、'words' は英単語数として数える。
    abstract_only: True のとき要旨のみのファイルとして扱い、終端見出しがなくても範囲確定とする。
    """
    plain, _ = load_plain_paragraphs(path)
    parts = split_manuscript(plain)
    body, refs, abstract, abstract_confident = parts['body'], parts['refs'], parts['abstract'], parts['abstract_confident']
    key = {'simple': 'simple_chars', 'half': 'half_width_equiv', 'words': 'english_words'}[count_mode]
    is_md = str(path).lower().endswith('.md')

    def _text(paras) -> str:
        texts = [t for _, t in paras]
        if is_md:
            texts = strip_markdown_lines(texts)
        return '\n'.join(texts)

    def count(paras) -> float:
        return count_chars(_text(paras))[key]

    abs_heading = next((i for i, t in body if is_abstract_heading(t)), None)
    if abstract_only:
        if abs_heading is None:
            abstract = [(i, t) for i, t in body if t.strip() and not ABSTRACT_SUBHEAD_RX.fullmatch(heading_core(t.strip()))]
        abstract_confident = bool(abstract)

    abstract_idx = {i for i, _ in abstract}
    front = [(i, t) for i, t in body if abs_heading is not None and i < abs_heading]
    front_idx = {i for i, _ in front}
    main = [] if abstract_only else [
        (i, t) for i, t in body if i not in abstract_idx and i not in front_idx and i != abs_heading
    ]
    body_text = '\n'.join(t for _, t in body)
    norm = lambda xs: {x.translate(str.maketrans('０１２３４５６７８９', '0123456789')) for x in xs}
    figures, tables = norm(FIGURE_RX.findall(body_text)), norm(TABLE_RX.findall(body_text))
    ref_items = [(i, t) for i, t in refs if t.strip()]
    return {
        'count_mode': count_mode,
        'abstract_found': bool(abstract),
        'abstract_confident': bool(abstract) and abstract_confident,
        'abstract_chars': count(abstract),
        'abstract_english_words': count_chars(_text(abstract))['english_words'],
        'main_chars': count(main),
        'main_english_words': count_chars(_text(main))['english_words'],
        'front_matter_chars': count(front),
        'references_chars': count(ref_items),
        'references': count_reference_items(refs),
        'after_refs_chars': count([(i, t) for i, t in parts['after_refs'] if t.strip() and not HRULE_RX.match(t)]),
        'figures': len(figures),
        'tables': len(tables),
    }


def check_limits(m: dict, args) -> list[dict]:
    """実測値を投稿規定の上限と照合する。上限の指定がない項目は実測値だけを返す。"""
    fig_total = m['figures'] + m['tables']
    total = m['main_chars'] + m['references_chars'] + fig_total * (args.figure_equiv or 0)
    unit = {'simple': '字', 'half': '字(半角0.5字換算)', 'words': '語'}[m['count_mode']]
    equiv_unit = '語' if m['count_mode'] == 'words' else '字'
    rows = [
        ('要旨', m['abstract_chars'], args.abstract_max, unit),
        ('本文(要旨・文献を除く)', m['main_chars'], args.main_max, unit),
        ('合計(本文＋文献' + (f'＋図表1点{args.figure_equiv}{equiv_unit}換算' if args.figure_equiv else '') + ')', total, args.total_max, unit),
        ('文献', m['references'], args.refs_max, '件'),
        ('図表(図' + str(m['figures']) + '・表' + str(m['tables']) + ')', fig_total, args.figures_max, '点'),
    ]
    out = []
    for label, value, limit, u in rows:
        status = 'INFO' if limit is None else ('OK' if value <= limit else 'NG')
        if label == '要旨' and limit is not None and not m.get('abstract_confident'):
            status = 'UNKNOWN'  # 要旨の範囲を確定できないときは、数えた値で合格と言わない
        out.append({'item': label, 'value': value, 'limit': limit, 'unit': u, 'status': status,
                    'over': (value - limit) if (limit is not None and value > limit) else 0})
    return out


def cmd_limits(args):
    m = measure_manuscript(args.file, args.count, abstract_only=args.abstract_only)
    rows = check_limits(m, args)
    ng = [r for r in rows if r['status'] in ('NG', 'UNKNOWN')]
    if args.json:
        print(json.dumps({'measured': m, 'checks': rows, 'violations': len(ng)}, ensure_ascii=False, indent=2))
    else:
        mode_desc = {
            'simple': '空白を除く全文字を1字',
            'half': '半角文字を0.5字、それ以外を1字(空白を除く)',
            'words': '英単語数(ハイフン・アポストロフィ・スラッシュ結合語は1語)',
        }[m['count_mode']]
        unit_short = '語' if m['count_mode'] == 'words' else '字'
        print('数え方: ' + mode_desc)
        for r in rows:
            v = f"{r['value']:g}{r['unit']}"
            if r['status'] == 'UNKNOWN':
                print(f"[??] {r['item']}: 未確認。要旨の範囲を確定できません(見出し「要旨」の有無と、要旨の後の見出しを確認。参考値 {v})")
            elif r['status'] == 'INFO':
                print(f"[--] {r['item']}: {v} (上限の指定なし)")
            elif r['status'] == 'OK':
                print(f"[OK] {r['item']}: {v} / 上限 {r['limit']:g}")
            else:
                print(f"[NG] {r['item']}: {v} / 上限 {r['limit']:g} ({r['over']:g} 超過)")
        if m['abstract_found'] and not m['abstract_confident'] and args.abstract_max is None:
            print(f'[??] 要旨の終わりを確定できないため、要旨の{unit_short}数は参考値です')
        if m.get('after_refs_chars'):
            print(f"[--] 文献より後ろ(謝辞・図の説明・原稿外の記載など) {m['after_refs_chars']:g}{unit_short} は本文・文献に含めていません")
        if m['front_matter_chars']:
            print(f"[--] 要旨より前(標題・著者など) {m['front_matter_chars']:g}{unit_short} は本文に含めていません")
        print(f'--- violations: {len(ng)}')
    if args.strict and ng:
        sys.exit(1)


# ---------------------------------------------------------------------------
# Word の変更履歴として修正を書き出す(redline)
# ---------------------------------------------------------------------------
XML_SPACE = '{http://www.w3.org/XML/1998/namespace}space'
SIMPLE_P_CHILDREN = {f'{W}pPr', f'{W}r', f'{W}proofErr'}
SIMPLE_R_CHILDREN = {f'{W}rPr', f'{W}t', f'{W}tab', f'{W}br', f'{W}lastRenderedPageBreak'}


def paragraph_is_simple(p: ET.Element) -> tuple[bool, str]:
    """本文と書式だけでできた段落か。フィールド(文献管理ソフトの引用)・図・脚注・既存の変更履歴などを含む段落は
    組み替えると壊れるので、変更履歴の書き込み対象から外す。"""
    for child in p:
        if child.tag not in SIMPLE_P_CHILDREN:
            return False, child.tag.split('}')[-1]
        if child.tag == f'{W}r':
            for g in child:
                if g.tag not in SIMPLE_R_CHILDREN:
                    return False, g.tag.split('}')[-1]
                if g.tag == f'{W}br' and g.attrib.get(f'{W}type'):
                    return False, 'br(page/column)'
    return True, ''


# 差分を取る単位(語のまとまり)。文字単位だと「考えら→指摘さ」のように語の途中で切れ、元の文も直した文も読めなくなる
DIFF_TOKEN_RX = re.compile(
    r"[A-Za-z][A-Za-z0-9'’\-]*"                # 英単語
    r'|\d+(?:[.,]\d+)*'                         # 数値
    r'|[一-鿿㐀-䶿々〇]+'        # 漢字の連なり
    r'|[ぁ-ゖゝゞ]+'            # ひらがなの連なり
    r'|[ァ-ヺー-ヾ]+'           # カタカナの連なり
    r'|\s+'
    r'|.',
    re.DOTALL,
)
SENTENCE_END_CHARS = '。．！？!?\n'
# 1文の中で直した箇所が複数あり、その合計がこの割合以上なら、文をまるごと「削除＋挿入」にする
SENTENCE_REWRITE_RATIO = 0.4


def _is_sentence_end(text: str, k: int) -> bool:
    ch = text[k]
    if ch in SENTENCE_END_CHARS:
        return True
    # 英文のピリオドは、後ろが空白か文末のときだけ文の終わりとみなす(2.0 や e.g. の途中で切らない)
    return ch == '.' and (k + 1 == len(text) or text[k + 1].isspace())


def diff_plan(a: str, b: str) -> tuple[list[tuple], list]:
    """a→b の差分を、著者が読める単位にまとめて返す。

    戻り値は (opcodes, origin)。opcodes は文字位置の (tag, i1, i2, j1, j2)(tag は equal / replace)。
    origin[j] は、b の j 文字目が a のどの文字から来たか(変更された文字は None)で、挿入側の書式の引き継ぎに使う。

    - 差分は語のまとまり(漢字・かな・英単語・数値)で取る。
    - 1字だけ一致して細切れになる箇所はつなぐ(文の終わりはまたがない)。
    - 1文の中で複数箇所を直し、その量が多いときは、文をまるごと置き換える(元の文が取り消し線で1つにまとまって読める)。
    """
    ta, tb = DIFF_TOKEN_RX.findall(a), DIFF_TOKEN_RX.findall(b)
    oa, ob = [0], [0]
    for t in ta:
        oa.append(oa[-1] + len(t))
    for t in tb:
        ob.append(ob[-1] + len(t))
    raw = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ta, tb, autojunk=False).get_opcodes():
        i1, i2, j1, j2 = oa[i1], oa[i2], ob[j1], ob[j2]
        if tag != 'equal':
            # 変更の先頭で共通しているひらがな(「替えたが→替えた。しかし、」の「えた」)は変更に含めない。
            # 語幹ごと変わる場合(「考えられている→指摘されている」)は先頭が漢字なので、語のまとまりのまま残る
            k = 0
            while (i1 + k < i2 and j1 + k < j2 and a[i1 + k] == b[j1 + k] and 'ぁ' <= a[i1 + k] <= 'ゖ'):
                k += 1

            def mid_word(pos_a: int, pos_b: int) -> bool:
                # 両側とも続きがひらがななら、語の途中(「であ|り」「であ|った」)なので、そこでは切らない
                return (pos_a < i2 and 'ぁ' <= a[pos_a] <= 'ゖ'
                        and pos_b < j2 and 'ぁ' <= b[pos_b] <= 'ゖ')

            while k and mid_word(i1 + k, j1 + k):
                k -= 1
            if k:
                if raw and raw[-1][0] == 'equal':
                    _, p1, _, q1, _ = raw[-1]
                    raw[-1] = ('equal', p1, i1 + k, q1, j1 + k)
                else:
                    raw.append(('equal', i1, i1 + k, j1, j1 + k))
                i1, j1 = i1 + k, j1 + k
            # 変更の末尾で共通している漢字(「才男性→歳男性」の「男性」)も変更に含めない
            s = 0
            while (i2 - s > i1 and j2 - s > j1 and a[i2 - s - 1] == b[j2 - s - 1]
                   and '一' <= a[i2 - s - 1] <= '鿿'):
                s += 1
            if i1 < i2 - s or j1 < j2 - s:
                raw.append((tag, i1, i2 - s, j1, j2 - s))
            if s:
                raw.append(('equal', i2 - s, i2, j2 - s, j2))
            continue
        if raw and raw[-1][0] == 'equal':
            _, p1, _, q1, _ = raw[-1]
            raw[-1] = ('equal', p1, i2, q1, j2)
            continue
        raw.append((tag, i1, i2, j1, j2))
    origin: list = [None] * len(b)
    for tag, i1, i2, j1, j2 in raw:
        if tag == 'equal':
            for k in range(j2 - j1):
                origin[j1 + k] = i1 + k

    # 1) 短い一致をはさんだ変更をつなぐ
    merged: list[tuple] = []
    for n, (tag, i1, i2, j1, j2) in enumerate(raw):
        short_equal = (tag == 'equal' and (i2 - i1) < 2 and 0 < n < len(raw) - 1
                       and not any(_is_sentence_end(a, k) for k in range(i1, i2)))
        if tag != 'equal' or short_equal:
            if merged and merged[-1][0] != 'equal':
                _, p1, _, q1, _ = merged[-1]
                merged[-1] = ('replace', p1, i2, q1, j2)
            else:
                merged.append(('replace', i1, i2, j1, j2))
        else:
            merged.append((tag, i1, i2, j1, j2))

    # 2) 一致している部分にある文の終わりで区切り、文ごとのまとまり(ブロック)にする
    pieces: list[tuple] = []
    for tag, i1, i2, j1, j2 in merged:
        if tag != 'equal':
            pieces.append((tag, i1, i2, j1, j2, False))
            continue
        start = i1
        for k in range(i1, i2):
            if _is_sentence_end(a, k):
                pieces.append(('equal', start, k + 1, j1 + (start - i1), j1 + (k + 1 - i1), True))
                start = k + 1
        if start < i2:
            pieces.append(('equal', start, i2, j1 + (start - i1), j2, False))

    out: list[tuple] = []
    block: list[tuple] = []

    def flush():
        if not block:
            return
        changes = [p for p in block if p[0] != 'equal']
        changed = sum((p[2] - p[1]) + (p[4] - p[3]) for p in changes)
        total = (block[-1][2] - block[0][1]) + (block[-1][4] - block[0][3])
        if len(changes) >= 2 and total and changed / total >= SENTENCE_REWRITE_RATIO:
            out.append(('replace', block[0][1], block[-1][2], block[0][3], block[-1][4]))
        else:
            for tag, i1, i2, j1, j2, _ in block:
                if out and out[-1][0] == 'equal' and tag == 'equal':
                    _, p1, _, q1, _ = out[-1]
                    out[-1] = ('equal', p1, i2, q1, j2)
                else:
                    out.append((tag, i1, i2, j1, j2))
        block.clear()

    for piece in pieces:
        block.append(piece)
        if piece[5]:
            flush()
    flush()
    return out, origin


def merged_opcodes(a: str, b: str) -> list[tuple]:
    """a→b の差分を、読みやすい単位にまとめた opcodes(`diff_plan` の前半)。"""
    return diff_plan(a, b)[0]


def _make_run(src_run, text: str, deleted: bool) -> ET.Element:
    r = ET.Element(f'{W}r')
    if src_run is not None:
        rpr = src_run.find(f'{W}rPr')
        if rpr is not None:
            r.append(copy.deepcopy(rpr))
    for piece in re.split(r'(\t|\n)', text):
        if piece == '\t':
            ET.SubElement(r, f'{W}tab')
        elif piece == '\n':
            ET.SubElement(r, f'{W}br')
        elif piece:
            t = ET.SubElement(r, f'{W}delText' if deleted else f'{W}t')
            t.text = piece
            t.set(XML_SPACE, 'preserve')
    return r


def _runs_for(chars: list[tuple], runs: list, deleted: bool) -> list[ET.Element]:
    """(文字, 元ランの番号または None) の列を、元ランの書式を保ったランに組み直す。"""
    out, buf, cur = [], '', None
    has_buf = False
    for ch, k in chars:
        if has_buf and k != cur:
            out.append(_make_run(runs[cur] if cur is not None else None, buf, deleted))
            buf = ''
        cur = k
        buf += ch
        has_buf = True
    if has_buf:
        out.append(_make_run(runs[cur] if cur is not None else None, buf, deleted))
    return out


def pii_spans(text: str, scrub: list[str]) -> list[tuple[int, int]]:
    """個人情報に当たる範囲(機械検知できるものと、--scrub で渡された文字列)。"""
    spans = []
    for rule in LINT_RULES:
        if rule[0].startswith('pii_'):
            spans.extend((m.start(), m.end()) for m in iter_rule_hits(rule, text))
    for word in scrub or []:
        if word:
            spans.extend((m.start(), m.end()) for m in re.finditer(re.escape(word), text))
    return spans


def _scrub_pii_stage(
    chars: list[tuple[str, int | None]],
    old_text: str,
    new_text: str,
    protected: list[tuple[int, int]],
) -> tuple[list[tuple[str, int | None]], int]:
    """第1段階: PII スパンに重なる生の差分だけを先に直接置換した中間テキストを作る。"""
    if not protected:
        return chars, 0
    scrubbed: list[tuple[str, int | None]] = []
    touched_spans: set[int] = set()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old_text, new_text, autojunk=False).get_opcodes():
        if tag == 'equal':
            scrubbed.extend(chars[i1:i2])
            continue
        overlapping = [idx for idx, (a, b) in enumerate(protected) if a < i2 and i1 < b]
        if overlapping:
            touched_spans.update(overlapping)
            if j2 > j1:
                if chars and i1 > 0:
                    src_idx = chars[i1 - 1][1]
                elif chars and i1 < len(chars):
                    src_idx = chars[i1][1]
                else:
                    src_idx = chars[0][1] if chars else None
                scrubbed.extend((ch, src_idx) for ch in new_text[j1:j2])
        else:
            scrubbed.extend(chars[i1:i2])
    return scrubbed, len(touched_spans)


def rewrite_paragraph_tracked(p: ET.Element, new_text: str, ids, author: str, date: str,
                              scrub: list[str] = None) -> tuple[int, int, int, str]:
    """単純な段落 p の本文を new_text にし、差分を <w:ins>/<w:del> として残す。

    個人情報を消す変更は変更履歴にしない(<w:del> に残すと、伏せる前の氏名や日付をファイルから復元できてしまう)。
    第1段階で PII スパンだけを先に直接置換し、第2段階で通常修正の差分を取ることで、
    通常修正の変更履歴と PII の抹消を分離する。
    (挿入数, 削除数, 履歴に残さなかった数, 「すべて元に戻す」としたときの本文) を返す。
    """
    runs = [c for c in p if c.tag == f'{W}r']
    chars: list[tuple[str, int | None]] = []
    for k, r in enumerate(runs):
        chars.extend((ch, k) for ch in extract_run_text(r))
    old_text = ''.join(ch for ch, _ in chars)

    protected = pii_spans(old_text, scrub)
    base_chars, n_untracked = _scrub_pii_stage(chars, old_text, new_text, protected)
    base_text = ''.join(ch for ch, _ in base_chars)

    new_children = [c for c in p if c.tag == f'{W}pPr']
    n_ins = n_del = 0
    opcodes, origin = diff_plan(base_text, new_text)
    chunks: list[dict] = []
    for tag, i1, i2, j1, j2 in opcodes:
        if tag == 'equal':
            new_children.extend(_runs_for(base_chars[i1:i2], runs, deleted=False))
            continue
        chunk = {'old': (i1, i2), 'new': (j1, j2), 'elems': []}
        if i2 > i1:
            d = ET.Element(f'{W}del', {f'{W}id': str(next(ids)), f'{W}author': author, f'{W}date': date})
            d.extend(_runs_for(base_chars[i1:i2], runs, deleted=True))
            new_children.append(d)
            chunk['elems'].append(d)
            n_del += 1
        if j2 > j1:
            # 挿入する文字の書式: 元の文から変わっていない文字は元のランの書式(上付きの引用番号など)を保ち、
            # 新しく入った文字は直前の文字(なければ挿入位置の文字)の書式を引き継ぐ
            fallback = None
            if base_chars:
                fallback = base_chars[i1 - 1][1] if i1 > 0 else base_chars[min(i1, len(base_chars) - 1)][1]
            ins_chars = []
            for j in range(j1, j2):
                k = origin[j]
                run_idx = base_chars[k][1] if k is not None else fallback
                ins_chars.append((new_text[j], run_idx))
                if k is not None:
                    fallback = run_idx
            ins = ET.Element(f'{W}ins', {f'{W}id': str(next(ids)), f'{W}author': author, f'{W}date': date})
            ins.extend(_runs_for(ins_chars, runs, deleted=False))
            new_children.append(ins)
            chunk['elems'].append(ins)
            n_ins += 1
        chunks.append(chunk)
    for c in list(p):
        p.remove(c)
    p.extend(new_children)
    return n_ins, n_del, n_untracked, base_text, chunks


NOTE_ARROW_RX = re.compile(r'^(?:【[^】]*】|\[[^\]]*\])?\s*(?P<old>.+?)\s*(?:→|⇒|->|=>)\s*(?P<new>.+?)\s*$', re.DOTALL)
NOTE_REASON_TAIL_RX = re.compile(r'\s*[（(][^（()）]*[)）]\s*$')
NOTE_NO_TEXT = {'削除', '削除した', '削る', 'removed', 'deleted', 'delete'}


def _note_snippet(s: str) -> str:
    """コメントの「変更前」「変更後」から、本文と照らすための文字列を取り出す(引用符・省略記号・末尾の理由を外す)。"""
    s = NOTE_REASON_TAIL_RX.sub('', s.strip())
    s = s.strip('「」『』"“”\'`')
    for sep in ('…', '...', '〜', '～'):
        if sep in s:
            s = s.split(sep)[0]
    return s.strip()


NOTE_QUOTE_RX = re.compile(r'「([^「」]{2,})」')
NOTE_HEAD_MAX = 12  # 場所を特定できないコメントを付ける、段落冒頭の長さ(段落全体に色を付けると読みにくい)


def note_anchor(note: str, base_text: str, new_text: str, chunks: list[dict], visible: str) -> tuple[str, object]:
    """コメントを段落のどこに付けるかを決める。('chunks', [変更箇所の番号]) か ('span', (開始, 終了)) を返す。

    1. 「変更前 → 変更後（理由）」の形なら、その語句に当たる変更箇所。
    2. 変更履歴に残らない置き換え(個人情報の伏せ字)なら、置き換え後の語句。
    3. 文面が「」で引用している語句が段落にあれば、その語句(著者への質問など)。
    4. 「変更前 → 変更後」の形で場所が見つからなければ、段落内のすべての変更箇所。
    5. どれでもなければ段落の冒頭(span は現在の本文 visible の文字位置)。
    """
    first_line = note.splitlines()[0] if note else ''
    m = NOTE_ARROW_RX.match(first_line)
    if m:
        cands = [(_note_snippet(m.group('old')), base_text, 'old'), (_note_snippet(m.group('new')), new_text, 'new')]
        # 長いほうから探す(「AD」のような短い語は、別の語の一部に当たりやすい)
        for snippet, text, key in sorted(cands, key=lambda c: -len(c[0])):
            if len(snippet) < 1 or snippet in NOTE_NO_TEXT:
                continue
            pos = text.find(snippet)
            if pos < 0:
                continue
            lo, hi = pos, pos + len(snippet)
            hit = [n for n, c in enumerate(chunks)
                   if (c[key][0] < hi and lo < c[key][1]) or (c[key][0] == c[key][1] and lo <= c[key][0] <= hi)]
            if hit:
                return 'chunks', hit
        new_snippet = _note_snippet(m.group('new'))
        if len(new_snippet) >= 2 and new_snippet not in NOTE_NO_TEXT and new_snippet in visible:
            pos = visible.find(new_snippet)
            return 'span', (pos, pos + len(new_snippet))
    for q in NOTE_QUOTE_RX.findall(note):
        q = q.split('…')[0].split('...')[0].strip()
        if len(q) >= 2 and q in visible:
            pos = visible.find(q)
            return 'span', (pos, pos + len(q))
    if m and chunks:
        return 'chunks', list(range(len(chunks)))
    head = re.match(r'^[^：:。．\n]{1,' + str(NOTE_HEAD_MAX) + r'}[：:]', visible)
    return 'span', (0, head.end() if head else min(len(visible), NOTE_HEAD_MAX))


def _child_visible_text(child: ET.Element) -> str:
    """段落直下の要素が、現在の本文(すべて承諾した状態)として持つ文字。"""
    if child.tag == f'{W}r':
        return extract_run_text(child)
    if child.tag in (f'{W}del', f'{W}pPr'):
        return ''
    return ''.join(extract_run_text(r) for r in iter_direct_runs(child))


def split_paragraph_at(p: ET.Element, offset: int) -> int:
    """現在の本文の offset 文字目の直前で段落直下の要素を分け、その位置の子要素番号を返す。

    位置が単純なランの途中ならランを2つに割る。変更履歴などの途中なら、その要素の後ろに寄せる。
    """
    pos = 0
    children = list(p)
    for n, child in enumerate(children):
        text = _child_visible_text(child)
        if offset <= pos:
            if child.tag == f'{W}pPr':
                continue
            return n
        if offset < pos + len(text):
            simple = child.tag == f'{W}r' and all(g.tag in SIMPLE_R_CHILDREN for g in child)
            if not simple:
                return n + 1
            k = offset - pos
            left, right = _make_run(child, text[:k], deleted=False), _make_run(child, text[k:], deleted=False)
            p.remove(child)
            p.insert(n, right)
            p.insert(n, left)
            return n + 1
        pos += len(text)
    return len(children)


def attach_comments(p: ET.Element, notes: list[str], chunks: list[dict], base_text: str, new_text: str,
                    ids) -> list[tuple[int, str]]:
    """段落 p にコメントの範囲と参照を置く。(コメント番号, 文面) の一覧を返す。

    コメントが指す変更箇所か語句に付ける。場所を特定できないコメントは段落の冒頭に付ける(`note_anchor`)。
    """
    out = []
    for note in notes:
        cid = next(ids)
        kind, where = note_anchor(note, base_text, new_text, chunks, paragraph_plain(p))
        start = ET.Element(f'{W}commentRangeStart', {f'{W}id': str(cid)})
        end = ET.Element(f'{W}commentRangeEnd', {f'{W}id': str(cid)})
        ref = ET.Element(f'{W}r')
        ET.SubElement(ref, f'{W}commentReference', {f'{W}id': str(cid)})
        if kind == 'chunks':
            elems = [e for n in where for e in chunks[n]['elems']]
            children = list(p)
            first, last = children.index(elems[0]), children.index(elems[-1]) + 1
        else:
            lo, hi = where
            # 先に開始位置で分ける(終了位置はその後ろなので、開始位置の番号は変わらない)
            first = split_paragraph_at(p, lo)
            last = max(first, split_paragraph_at(p, hi))
        p.insert(last, end)
        p.insert(last + 1, ref)
        p.insert(first, start)
        out.append((cid, note))
    return out


def parse_indexed_notes(path: str) -> dict[int, list[str]]:
    """コメント用のテキスト(各行「[段落番号] 文面」)を読む。同じ段落に複数行あれば、その数だけコメントになる。"""
    out: dict[int, list[str]] = {}
    unescape = {'\\': '\\', 'n': '\n', 't': '\t'}
    for line in read_text_auto(path).splitlines():
        m = re.match(r'^\[(\d+)\] ?(.*)$', line)
        if m and m.group(2).strip():
            text = re.sub(r'\\([\\nt])', lambda x: unescape[x.group(1)], m.group(2)).strip()
            out.setdefault(int(m.group(1)), []).append(text)
    return out


COMMENTS_CONTENT_TYPE = 'application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml'
COMMENTS_REL_TYPE = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments'
PII_MASK = '〔伏せた語〕'


def mask_pii(text: str, scrub: list[str]) -> tuple[str, int]:
    """コメントの文面から個人情報(機械検知できるものと --scrub の語)を伏せる。伏せた数も返す。"""
    spans = sorted(pii_spans(text, scrub))
    if not spans:
        return text, 0
    out, pos, n = [], 0, 0
    for a, b in spans:
        if a < pos:
            continue
        out.append(text[pos:a])
        out.append(PII_MASK)
        pos, n = b, n + 1
    out.append(text[pos:])
    return ''.join(out), n


def build_comment_parts(parts: dict[str, bytes], comments: list[tuple[int, str]], author: str, date: str) -> dict[str, bytes]:
    """コメントを書いた comments.xml と、それを文書につなぐ関係・Content_Types を作る(変更・追加するパーツだけ返す)。"""
    from xml.sax.saxutils import escape, quoteattr

    out: dict[str, bytes] = {}
    rels_name = 'word/_rels/document.xml.rels'
    rels = parts.get(rels_name, b'').decode('utf-8')
    target = 'comments.xml'
    m = re.search(r'<Relationship\b[^>]*Type="' + re.escape(COMMENTS_REL_TYPE) + r'"[^>]*>', rels)
    if m:
        t = re.search(r'Target="([^"]+)"', m.group(0))
        if t:
            target = t.group(1)
    else:
        used = {int(x) for x in re.findall(r'Id="rId(\d+)"', rels)}
        rel = f'<Relationship Id="rId{max(used, default=0) + 1}" Type="{COMMENTS_REL_TYPE}" Target="comments.xml"/>'
        if '</Relationships>' in rels:
            rels = rels.replace('</Relationships>', rel + '</Relationships>')
        else:
            rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    + rel + '</Relationships>')
        out[rels_name] = rels.encode('utf-8')
    part_name = target.lstrip('/') if target.startswith('/') else 'word/' + target

    existing = parts.get(part_name, b'').decode('utf-8')
    prefix = 'w'
    root_m = re.search(r'<(?:(\w+):)?comments\b[^>]*?(/?)>', existing)
    if root_m:
        prefix = root_m.group(1) or ''
    q = (prefix + ':') if prefix else ''
    items = []
    for cid, text in comments:
        paras = ''.join(
            f'<{q}p><{q}r><{q}t xml:space="preserve">{escape(line)}</{q}t></{q}r></{q}p>'
            for line in (text.split('\n') or [''])
        )
        items.append(f'<{q}comment {q}id="{cid}" {q}author={quoteattr(author)} {q}date="{date}" {q}initials="AI">{paras}</{q}comment>')
    body = ''.join(items)
    if root_m and root_m.group(2) == '/':
        open_tag = root_m.group(0)[:-2] + '>'
        existing = existing.replace(root_m.group(0), f'{open_tag}{body}</{q}comments>', 1)
    elif root_m:
        existing = existing.replace(f'</{q}comments>', f'{body}</{q}comments>', 1)
    else:
        existing = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    f'<w:comments xmlns:w="{W_NS}">{body}</w:comments>')
    out[part_name] = existing.encode('utf-8')

    ct = parts.get('[Content_Types].xml', b'').decode('utf-8')
    if ct and f'PartName="/{part_name}"' not in ct and '</Types>' in ct:
        ct = ct.replace('</Types>', f'<Override PartName="/{part_name}" ContentType="{COMMENTS_CONTENT_TYPE}"/></Types>')
        out['[Content_Types].xml'] = ct.encode('utf-8')
    return out


def paragraph_rejected_text(p: ET.Element) -> str:
    """変更履歴をすべて「元に戻す」としたときの段落本文(<w:del> の文字を含め、<w:ins> を除く)。"""
    parts = []
    for child in p:
        if child.tag == f'{W}r':
            parts.append(extract_run_text(child))
        elif child.tag == f'{W}del':
            for r in child.iter(f'{W}r'):
                for g in r:
                    if g.tag == f'{W}delText':
                        parts.append(g.text or '')
                    elif g.tag == f'{W}tab':
                        parts.append('\t')
                    elif g.tag == f'{W}br':
                        parts.append('\n')
    return ''.join(parts)


def parse_indexed_text(path: str) -> dict[int, str]:
    """`dump --plain` 形式(各行が「[段落番号] 本文」)の修正後テキストを読む。書かれていない段落は変更なし。"""
    out = {}
    unescape = {'\\': '\\', 'n': '\n', 't': '\t'}
    for line in read_text_auto(path).splitlines():
        m = re.match(r'^\[(\d+)\] ?(.*)$', line)
        if m:
            out[int(m.group(1))] = re.sub(r'\\([\\nt])', lambda x: unescape[x.group(1)], m.group(2))
    return out


def serialize_document(root: ET.Element, original_xml: str) -> bytes:
    """ElementTree は未使用の名前空間宣言を落とすが、Word は mc:Ignorable が参照する宣言がないと開けない。
    そのためルート要素の開始タグは元の文字列を使う。

    一方で ElementTree は、図の要素の中で宣言されていた名前空間(a・pic・a14 など)をルート要素へ移して書き出す。
    元のルートにはその宣言がないので、ElementTree がルートに置いた宣言のうち元のルートにないものを足す
    (足さないと接頭辞が未宣言になり、Word で開けないファイルになる)。
    書き出す前に XML として読めることを確かめ、読めなければ ValueError を送出する。
    """
    body = ET.tostring(root, encoding='unicode')
    orig_root = re.search(r'<w:document\b[^>]*>', original_xml)
    new_root = re.search(r'<w:document\b[^>]*>', body)
    if orig_root and new_root:
        ns_rx = re.compile(r'\sxmlns:([\w.\-]+)=(["\'])(.*?)\2', re.DOTALL)
        tag = orig_root.group(0)
        declared = {m.group(1): m.group(3) for m in ns_rx.finditer(tag)}
        extra = []
        for m in ns_rx.finditer(new_root.group(0)):
            prefix, uri = m.group(1), m.group(3)
            if prefix not in declared:
                extra.append(f' xmlns:{prefix}="{uri}"')
            elif declared[prefix] != uri:
                # 同じ接頭辞が本文では別の名前空間を指している場合は、本文(書き出した内容)に合わせる
                tag = re.sub(r'(\sxmlns:' + re.escape(prefix) + r'=)(["\']).*?\2',
                             lambda x, uri=uri: f'{x.group(1)}"{uri}"', tag, count=1, flags=re.DOTALL)
        if extra:
            tag = tag[:-1].rstrip() + ''.join(extra) + '>'
        body = body[:new_root.start()] + tag + body[new_root.end():]
    data = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + body).encode('utf-8')
    try:
        ET.fromstring(data)
    except ET.ParseError as e:
        raise ValueError(f'書き出す document.xml が XML として読めません({e})') from e
    return data


def find_scrub_leftovers(docx_path: str, words: list[str]) -> list[tuple[str, int, list[str]]]:
    """書き出した .docx の全 XML パーツから、--scrub で渡された語の残りを探す。

    変更履歴の削除部分・ヘッダー・フッター・脚注・コメント・文書プロパティも対象にする。
    (語, 残っている数, 見つかったパーツ名) の一覧を返す。
    """
    words = [w for w in dict.fromkeys(words or []) if w]
    if not words:
        return []
    texts = {}
    with zipfile.ZipFile(docx_path, 'r') as z:
        for name in z.namelist():
            if not name.endswith('.xml'):
                continue
            try:
                root = ET.fromstring(z.read(name))
                attr_text = '\n'.join(v for el in root.iter() for v in el.attrib.values())
                texts[name] = ''.join(root.itertext()) + ('\n' + attr_text if attr_text else '')
            except ET.ParseError:
                continue
    out = []
    for w in words:
        hits = {name: t.count(w) for name, t in texts.items() if w in t}
        if hits:
            out.append((w, sum(hits.values()), sorted(hits)))
    return out


def load_scrub_terms(cli_terms: list[str], scrub_file: str | None) -> list[str]:
    """CLI の --scrub と --scrub-file (JSON 配列または {"scrub_terms": [...]}) を統合して返す。"""
    words: list[str] = []
    if scrub_file:
        raw = json.loads(Path(scrub_file).read_text(encoding='utf-8'))
        if isinstance(raw, list):
            items = raw
        elif isinstance(raw, dict) and isinstance(raw.get('scrub_terms'), list):
            items = raw['scrub_terms']
        else:
            sys.exit('--scrub-file は文字列の JSON 配列、または {"scrub_terms": [...]} 形式にしてください。')
        for x in items:
            s = str(x).strip()
            if s and s not in words:
                words.append(s)
    for x in cli_terms or []:
        s = str(x).strip()
        if s and s not in words:
            words.append(s)
    return words


def cmd_redline(args):
    if Path(args.src).resolve() == Path(args.dst).resolve():
        sys.exit('入力と同じパスには書き出せません(原本が壊れます)。別の出力ファイル名を指定してください。')
    scrub_words = load_scrub_terms(args.scrub, getattr(args, 'scrub_file', None))
    revised = parse_indexed_text(args.revised)
    if not revised:
        sys.exit('修正後テキストに「[段落番号] 本文」の行がありません。`dump --plain` の出力を編集して渡してください。')
    notes = parse_indexed_notes(args.notes) if getattr(args, 'notes', None) else {}
    with zipfile.ZipFile(args.src, 'r') as z:
        xml_bytes = z.read('word/document.xml')
        aux_parts = {name: z.read(name) for name in z.namelist()
                     if name in ('[Content_Types].xml', 'word/_rels/document.xml.rels') or name.endswith('comments.xml')}
    _register_xml_namespaces(xml_bytes)
    root = ET.fromstring(xml_bytes)
    p_elems = body_paragraphs(root)

    used_ids = [int(v) for el in root.iter() for k, v in el.attrib.items() if k == f'{W}id' and v.isdigit()]
    for name, data in aux_parts.items():
        if name.endswith('comments.xml'):
            used_ids.extend(int(v) for v in re.findall(r'\bid="(\d+)"', data.decode('utf-8', 'replace')))
    ids = iter(range(max(used_ids, default=0) + 1, 10 ** 9))
    date = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    changed = n_ins = n_del = n_untracked = n_masked = 0
    skipped, errors = [], []
    comments: list[tuple[int, str]] = []

    def add_comments(idx, p, chunks, base_text, new_text):
        nonlocal n_masked
        texts = []
        for note in notes.pop(idx, []):
            masked, n = mask_pii(note, scrub_words)
            n_masked += n
            texts.append(masked)
        if texts:
            before = paragraph_plain(p)
            comments.extend(attach_comments(p, texts, chunks, base_text, new_text, ids))
            if paragraph_plain(p) != before:
                sys.exit(f'[{idx}] コメントの書き込みで本文が変わりました。出力を中止します。')

    for idx, new_text in sorted(revised.items()):
        if idx >= len(p_elems):
            errors.append(f'[{idx}] 段落番号が原稿の範囲外です(原稿は 0〜{len(p_elems) - 1})')
            continue
        p = p_elems[idx]
        old_text = paragraph_plain(p)
        if old_text == new_text:
            continue
        simple, why = paragraph_is_simple(p)
        if not simple:
            skipped.append({'paragraph': idx, 'reason': why, 'old': old_text, 'new': new_text})
            continue
        a, d, u, expected_rejected, chunks = rewrite_paragraph_tracked(p, new_text, ids, args.author, date, scrub_words)
        # 検算: すべて承諾すれば修正後、すべて元に戻せば元原稿(個人情報だけは伏せた状態)と一致すること
        if paragraph_plain(p) != new_text or paragraph_rejected_text(p) != expected_rejected:
            sys.exit(f'[{idx}] 変更履歴の検算に失敗しました。出力を中止します。')
        add_comments(idx, p, chunks, expected_rejected, new_text)
        changed += 1
        n_ins += a
        n_del += d
        n_untracked += u
    # 本文を書き換えなかった段落へのコメント(著者への質問や、手作業で反映してもらう箇所)は段落全体に付ける
    for idx in sorted(notes):
        if idx >= len(p_elems):
            errors.append(f'[{idx}] コメントの段落番号が原稿の範囲外です(原稿は 0〜{len(p_elems) - 1})')
            continue
        add_comments(idx, p_elems[idx], [], '', '')
    overrides = build_comment_parts(aux_parts, comments, args.author, date) if comments else {}
    # 出力ファイルを作る前に、書き出す XML がすべて読めることを確かめる
    # (本文の検算は文字だけを比べるので、XML が壊れていても通ってしまう。壊れたファイルは Word で開けない)
    try:
        doc_bytes = serialize_document(root, xml_bytes.decode('utf-8'))
        for name, data in overrides.items():
            try:
                ET.fromstring(data)
            except ET.ParseError as e:
                raise ValueError(f'書き出す {name} が XML として読めません({e})') from e
    except ValueError as e:
        sys.exit(f'{e}。出力を中止します。')

    with zipfile.ZipFile(args.src, 'r') as zin, zipfile.ZipFile(args.dst, 'w', zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == 'word/document.xml':
                data = doc_bytes
            elif info.filename in overrides:
                data = overrides.pop(info.filename)
            zout.writestr(info, data, zipfile.ZIP_DEFLATED)
        for name, data in overrides.items():
            zout.writestr(name, data, zipfile.ZIP_DEFLATED)

    print(f'変更履歴を書き込んだ段落: {changed} (挿入 {n_ins} / 削除 {n_del})')
    if comments:
        print(f'コメント(修正の理由・著者への確認)を書き込みました: {len(comments)} 件')
        if n_masked:
            print(f'コメントの文面にあった個人情報 {n_masked} か所は「{PII_MASK}」に置き換えました')
    elif getattr(args, 'notes', None):
        print('コメント: 0 件(--notes のファイルに「[段落番号] 文面」の行がありません)')
    if n_untracked:
        print('検算: すべて承諾 → 修正後テキストと一致 / すべて元に戻す → 元原稿(個人情報のみ伏せた状態)と一致')
        print(f'個人情報に当たる {n_untracked} か所は、変更履歴に残さず直接置き換えました(置き換えた箇所の元の文字は、削除の履歴にも残っていません)')
    else:
        print('検算: すべて承諾 → 修正後テキストと一致 / すべて元に戻す → 元原稿と一致')
    for s in skipped:
        print(f"[未反映] 段落[{s['paragraph']}] は {s['reason']} を含むため書き換えていません。Word 上で手作業で反映してください:")
        print(f"   変更前: {s['old'][:80]}")
        print(f"   変更後: {s['new'][:80]}")
    for e in errors:
        print(f'[エラー] {e}')
    print(f'wrote: {args.dst}')
    leftovers = find_scrub_leftovers(args.dst, scrub_words)
    for word, count, parts in leftovers:
        print(f'[警告] --scrub で渡した「{word}」が、書き出したファイルに {count} か所残っています({", ".join(parts)})。'
              '修正後テキストで伏せ忘れた箇所か、本文以外(ヘッダー・コメント・文書プロパティなど)にあります。伏せてからやり直してください。')
    if scrub_words and not leftovers:
        print('--scrub で渡した語は、書き出したファイルに残っていません')
    if leftovers or (args.strict and (skipped or errors)):
        sys.exit(1)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description='医学論文原稿(.docx / .md / .txt)の機械点検ツール')
    sub = p.add_subparsers(dest='command', required=True)

    sp = sub.add_parser('dump', help='段落ごとの本文出力')
    sp.add_argument('file')
    sp.add_argument('--plain', action='store_true', help='書式マーカーなしで出力(redline に渡す修正用テキスト)')
    sp.set_defaults(func=cmd_dump)

    sp = sub.add_parser('diff', help='段落単位の本文差分')
    sp.add_argument('old')
    sp.add_argument('new')
    sp.add_argument('--json', action='store_true', help='JSON形式で出力(数値・DOI変動の抽出付き)')
    sp.set_defaults(func=cmd_diff)

    sp = sub.add_parser('grep', help='正規表現検索')
    sp.add_argument('file')
    sp.add_argument('regex')
    sp.add_argument('--all-parts', action='store_true', help='ヘッダー・フッター・脚注・コメントも検索(.docx)')
    sp.set_defaults(func=cmd_grep)

    sp = sub.add_parser('lint', help='表記違反・表記ゆれ・文字数・引用連番・PII検知(.docx/.md/.txt)')
    sp.add_argument('file')
    sp.add_argument('--lang', choices=['ja', 'en'], default='ja',
                    help='原稿の言語: ja=和文(既定・英語専用ルールを実行しない) / en=英文(和文専用ルールを実行しない)')
    sp.add_argument('--strict', action='store_true', help='警告が1件以上あれば終了コード1を返す')
    sp.add_argument('--json', action='store_true', help='JSON形式で出力')
    sp.add_argument('--verbose', '-v', action='store_true', help='問題のない項目の [PASS] 行もすべて表示する')
    sp.set_defaults(func=cmd_lint)

    sp = sub.add_parser('audit', help='.docxの総合監査(lint + 赤字下線/変更履歴 + 補助XMLパーツ + 作成者名)')
    sp.add_argument('docx')
    sp.add_argument('--lang', choices=['ja', 'en'], default='ja',
                    help='原稿の言語: ja=和文(既定) / en=英文')
    sp.add_argument('--blind', action='store_true', help='盲検査読用: 作成者名・記入者名の残存を警告として数える')
    sp.add_argument('--strict', action='store_true', help='警告が1件以上あれば終了コード1を返す')
    sp.add_argument('--json', action='store_true', help='JSON形式で出力')
    sp.add_argument('--verbose', '-v', action='store_true', help='問題のない項目の [PASS] 行もすべて表示する')
    sp.set_defaults(func=cmd_audit)

    sp = sub.add_parser('clean', help='赤字＋実下線のみ安全に解除した完成版.docxを出力')
    sp.add_argument('src')
    sp.add_argument('dst')
    sp.add_argument('--all-red', action='store_true', help='下線なしの赤字ランも解除する')
    sp.set_defaults(func=cmd_clean)

    sp = sub.add_parser('strip-md', help='テキスト原稿に残った Markdown 記号(#・**・リンク・表の罫線)を外して書き出す')
    sp.add_argument('input')
    sp.add_argument('output')
    sp.set_defaults(func=cmd_strip_md)

    sp = sub.add_parser('limits', help='投稿規定の上限(字数・文献数・図表数)との照合')
    sp.add_argument('file')
    sp.add_argument('--abstract-max', type=float, help='要旨の字数上限')
    sp.add_argument('--main-max', type=float, help='本文(要旨・文献を除く)の字数上限')
    sp.add_argument('--total-max', type=float, help='本文＋文献(＋図表換算)の字数上限')
    sp.add_argument('--refs-max', type=int, help='文献数の上限')
    sp.add_argument('--figures-max', type=int, help='図表の合計点数の上限')
    sp.add_argument('--figure-equiv', type=int, help='図表1点を何字に換算するか(合計の計算に使う)')
    sp.add_argument('--count', choices=['simple', 'half', 'words'], default='simple',
                    help='字数・語数の数え方: simple=全文字を1字 / half=半角文字を0.5字 / words=英単語数')
    sp.add_argument('--abstract-only', action='store_true', help='要旨のみの原稿として数える(終端見出しなしでも範囲確定)')
    sp.add_argument('--strict', action='store_true', help='上限超過が1件でもあれば終了コード1を返す')
    sp.add_argument('--json', action='store_true', help='JSON形式で出力')
    sp.set_defaults(func=cmd_limits)

    sp = sub.add_parser('redline', help='修正を Word の変更履歴(承諾/元に戻すができる形)として書き出す')
    sp.add_argument('src', help='元の .docx')
    sp.add_argument('revised', help='修正後テキスト(`dump --plain` の出力を編集したもの。変更した段落だけでよい)')
    sp.add_argument('dst', help='出力する .docx')
    sp.add_argument('--author', default='ronbun-md', help='変更履歴に記録する校閲者名')
    sp.add_argument('--notes', metavar='TXT',
                    help='Word のコメントとして付ける文面(各行「[段落番号] 文面」。修正の理由は「変更前 → 変更後（理由）」の形で'
                         '書くと、その変更箇所に付く。それ以外は文面が「」で引用した語句、なければ段落の冒頭に付く)')
    sp.add_argument('--scrub', action='append', default=[], metavar='文字列',
                    help='個人情報として伏せた元の文字列(氏名・施設名など)。これを含む変更は変更履歴に残さない。複数指定可')
    sp.add_argument('--scrub-file', metavar='JSON',
                    help='伏せた個人情報の JSON ファイル(文字列配列または {"scrub_terms": [...]})。--scrub と併用可')
    sp.add_argument('--strict', action='store_true', help='未反映の段落があれば終了コード1を返す')
    sp.set_defaults(func=cmd_redline)

    return p


def force_utf8_stdio():
    """Windows でパイプ/リダイレクト時に cp932 で落ちる・文字化けするのを防ぐ(PYTHONIOENCODING 指定時は尊重)。"""
    if os.environ.get('PYTHONIOENCODING'):
        return
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')


def main(argv=None):
    force_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == '__main__':
    main()
