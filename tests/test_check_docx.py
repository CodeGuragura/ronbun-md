from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / 'skills' / 'ronbun-md' / 'scripts'
FIXTURES_DIR = ROOT / 'tests' / 'fixtures'
sys.path.insert(0, str(SCRIPTS_DIR))

import check_docx  # noqa: E402


def make_docx(path: Path, doc_xml: str, extra_parts: dict[str, str] | None = None):
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('word/document.xml', doc_xml.encode('utf-8'))
        for name, content in (extra_parts or {}).items():
            z.writestr(name, content.encode('utf-8'))


DOC_NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
)


class TestCheckDocx(unittest.TestCase):
    def test_dirty_markdown_lint_detects_errors_and_skips_refs(self):
        res = check_docx.run_lint_analysis(str(FIXTURES_DIR / 'sample_manuscript_dirty.md'))
        hit_ids = {r['id'] for r in res['rule_results'] if r['hits']}

        expected = {
            'age_sai',
            'kanji_case_count',
            'neck_kanji',
            'vagina_kanji',
            'atrophy_kanji',
            'remission_kanji',
            'wareware_kanji',
            'conjunction_kanji',
            'subjective_ending',
            'chart_slang',
            'chomei_typo',
            'mechanical_date',
            'lowercase_liter',
            'unit_space_missing',
            'pii_ymd',
        }
        self.assertTrue(expected.issubset(hit_ids), f'Missing detections: {expected - hit_ids}')

        mixed_ids = {m['id'] for m in res['mix_results'] if m['mixed']}
        self.assertIn('mix_kagetsu', mixed_ids)
        # 参考文献セクションに全角読点/句点が混ざっていても本文には影響しない
        self.assertNotIn('mix_comma', mixed_ids)
        self.assertNotIn('mix_period', mixed_ids)

        # 引用番号1, 3 -> 飛び番2 と件数不一致(max=3 vs refs=2)
        self.assertTrue(any('飛び番' in msg for msg in res['citation_check']['issues']))
        self.assertTrue(any('不一致' in msg for msg in res['citation_check']['issues']))
        self.assertIsNotNone(res['abstract_counts'])
        self.assertGreater(res['abstract_counts']['simple_chars'], 30)

    def test_clean_markdown_lint_has_zero_warnings_and_no_false_positives(self):
        res = check_docx.run_lint_analysis(str(FIXTURES_DIR / 'sample_manuscript_clean.md'))
        self.assertEqual(res['total_warnings'], 0, f'Unexpected warnings: {json.dumps(res, ensure_ascii=False)}')
        self.assertEqual(res['citation_check']['issues'], [])
        self.assertEqual(res['citation_check']['cited_unique_count'], 2)
        self.assertEqual(res['citation_check']['reference_list_count'], 2)

    def test_realistic_manuscript_has_no_false_positives(self):
        # 半角括弧の「(図1)」「(基準値 5-152)」「(n=120)」、箇条書き「1) …」、片括弧の引用番号、
        # 法令名の「及び」、整形外科の「頚椎」、「胸苦しさ」、UMIN/PMID/承認番号を含む架空原稿
        res = check_docx.run_lint_analysis(str(FIXTURES_DIR / 'sample_manuscript_realistic.md'))
        self.assertEqual(res['total_warnings'], 0, f'Unexpected warnings: {json.dumps(res, ensure_ascii=False)}')
        self.assertEqual(res['bracket_issues'], [])
        self.assertEqual(res['citation_check']['first_appearance_order'], [1, 2, 3, 4, 5])
        self.assertEqual(res['citation_check']['reference_list_count'], 5)
        # 領域しだいで正当な表記は WARN ではなく INFO に留める
        info_labels = {r['label'] for r in res['rule_results'] if r['hits'] and r['severity'] == 'INFO'}
        self.assertTrue(any('頚' in label for label in info_labels))
        self.assertTrue(any('及び' in label for label in info_labels))

    def test_citation_numbers_ignore_paired_parens_and_enumerations(self):
        f = check_docx.find_citation_numbers
        self.assertEqual(f('胸部CT(図1)で浸潤影がみられた(基準値 5-152)。'), [])
        self.assertEqual(f('再燃率は 12/30(40%)であった(95%CI 1.2-3.4, P=0.03, n=120)。'), [])
        self.assertEqual(f('以下が重要であった．1) 高値，2) 不応，3) 皮疹．'), [])
        self.assertEqual(f('と報告されている1)。診断した2,3)．スコア4-6)を用いた。'), [1, 2, 3, 4, 5, 6])
        self.assertEqual(f('と報告されている^1)^。既報^2,3^もある[4]。'), [1, 2, 3, 4])
        self.assertEqual(f('白血球 12×10^9^/L，体表面積 1.6 m^2^であった。'), [])

    def test_real_bracket_mismatch_is_still_detected(self):
        self.assertEqual(check_docx.check_brackets([(0, '胸部CT(図1)で浸潤影がみられた1)。')]), [])
        self.assertEqual(check_docx.check_brackets([(0, 'a) 発熱，b) 皮疹を認めた（表1)。')]), [])
        unclosed = check_docx.check_brackets([(0, '胸部CT(図1で浸潤影がみられた。')])
        self.assertEqual(len(unclosed), 1)
        stray = check_docx.check_brackets([(0, '浸潤影がみられた)。「引用')])
        self.assertEqual({x['pair'] for x in stray}, {'()', '「」'})

    def test_decorated_headings_and_public_identifiers(self):
        text = '\n'.join([
            '【要旨】',
            '症例は50歳代の女性、発熱で受診した1)。登録番号は UMIN000045678、既報は PMID 33301246 である。',
            '患者ID 12345678 を誤って残した。',
            '【症例】',
            '入院後に解熱した。',
            '【文献】',
            '1) Sato I, et al: A case. J Med 1: 1-2, 2020.',
        ])
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'm.md'
            path.write_text(text, encoding='utf-8')
            res = check_docx.run_lint_analysis(str(path))
        self.assertEqual(res['reference_paragraphs'], 1)
        self.assertIsNotNone(res['abstract_counts'])
        mixed = {m['label'] for m in res['mix_results'] if m['mixed']}
        self.assertNotIn('読点(、/，)の混在', mixed)  # 文献欄の「,」「．」を本文扱いしない
        id_hits = [h['match'] for r in res['rule_results'] if 'ID数字列' in r['label'] for h in r['hits']]
        self.assertEqual(id_hits, ['12345678'])  # 公開識別子は除外し、患者IDだけ検知する

    def test_output_is_utf8_even_when_piped_on_windows(self):
        # リダイレクト時(エージェント実行時)に cp932 で落ちないこと。m² は cp932 に存在しない
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'm.md'
            path.write_text('体表面積 1.6 m² であった。', encoding='utf-8')
            env = {k: v for k, v in os.environ.items() if k not in ('PYTHONIOENCODING', 'PYTHONUTF8')}
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / 'check_docx.py'), 'dump', str(path)],
                capture_output=True, env=env,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', errors='replace'))
        self.assertIn('m²', proc.stdout.decode('utf-8'))

    def test_shift_jis_text_file_is_readable(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'sjis.txt'
            path.write_bytes('50才男性。熱発で受診した。'.encode('cp932'))
            res = check_docx.run_lint_analysis(str(path))
        self.assertGreaterEqual(res['total_warnings'], 2)

    def _lint_text(self, text):
        return self._lint_text_as(text, 'm.md')

    def _lint_text_as(self, text, name):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / name
            path.write_text(text, encoding='utf-8')
            return check_docx.run_lint_analysis(str(path))

    def test_journal_style_is_info_and_only_mixing_is_warned(self):
        # 実在の掲載論文で使われている表記(我々、小文字の mg/dl、全角1桁数字、単位前の空白なし)は誤りにしない
        consistent = self._lint_text('今回，我々は１例を経験した．CRP 0.5 mg/dl，WBC 9400/μl，腫瘤は30mm大であった．')
        self.assertEqual(consistent['total_warnings'], 0, json.dumps(consistent, ensure_ascii=False))
        self.assertGreater(consistent['total_infos'], 0)

        mixed = self._lint_text('今回，我々は1例を経験した．われわれの検討では CRP 0.5 mg/dl，Hb 10.5 g/dL であった．')
        mixed_labels = {m['label'] for m in mixed['mix_results'] if m['mixed']}
        self.assertIn('我々/われわれの混在', mixed_labels)
        self.assertIn('リットル表記(l/L)の混在', mixed_labels)
        self.assertGreaterEqual(mixed['total_warnings'], 2)

    def test_writing_candidates_are_surfaced_as_info(self):
        # 数値に付いた強調語・AIに多い定型表現・根拠のない「本邦初」は、誤りではないが必ず候補として挙げる
        res = self._lint_text(
            '近年，本疾患は日常診療において極めて重要な課題となっている．IL-6は19.3 pg/mlと著明に増加していた．'
            '本邦初の報告である．今後のさらなる研究が期待される．')
        def hits(prefix):
            return sum(len(r['hits']) for r in res['rule_results'] if r['label'].startswith(prefix))
        self.assertEqual(hits('書き方の候補: 強調語'), 1)
        self.assertGreaterEqual(hits('書き方の候補: AIに多い'), 2)
        self.assertEqual(hits('書き方の候補: 「本邦初」'), 1)
        self.assertEqual(res['total_warnings'], 0)  # 候補は警告にしない

    def test_ai_writing_traces_and_candidates(self):
        res = self._lint_text(
            '以下に、ご要望に沿って考察の修正版を示します。\n## 考察\n'
            '近年の研究では、初期対応の遅れが予後に影響するとされている。'
            '迅速な治療が良好な転帰につながる可能性があると考えられることを示唆している。\nいかがでしょうか。')

        def hits(prefix):
            return sum(len(r['hits']) for r in res['rule_results'] if r['label'].startswith(prefix))

        # チャットの返答文は、原稿では誤りとして警告する
        self.assertGreaterEqual(hits('AIとの会話の痕跡'), 2)
        # 出典のない「〜とされている」、断定の回避の重ね書きは候補として挙げる
        self.assertGreaterEqual(hits('書き方の候補: 出所の曖昧な記述'), 1)
        self.assertGreaterEqual(hits('書き方の候補: 断定の回避の重ね書き'), 1)
        # Markdown の記号は .md では検査しない(見出しとして正当なため)。テキスト原稿では警告する
        self.assertEqual(hits('Markdown'), 0)
        plain = self._lint_text_as('考察\n**本症例の意義**\n本例は第3病日に解熱した。出典: https://example.org/a?utm_source=chatgpt.com', 'm.txt')
        labels = {r['label'] for r in plain['rule_results'] if r['hits'] and r['severity'] == 'WARN'}
        self.assertTrue(any(x.startswith('Markdown') for x in labels))
        self.assertTrue(any(x.startswith('AIツール由来') for x in labels))

        # 出典番号が付いている「とされている」は候補にしない
        cited = self._lint_text('初期対応の遅れが予後に影響するとされている1)。')
        self.assertEqual(sum(len(r['hits']) for r in cited['rule_results'] if r['id'] == 'cand_vague_source'), 0)

    def test_non_sequential_citation_order_is_a_note_not_a_warning(self):
        # 文献リストを著者名順に並べる雑誌では、本文の引用番号は初出順にならない
        res = self._lint_text('Lyon が報告した3)．その後の報告もある1)．総説がある2)．')
        self.assertEqual(res['citation_check']['issues'], [])
        self.assertEqual(len(res['citation_check']['notes']), 1)
        self.assertEqual(res['total_warnings'], 0)

    def test_limits_compare_measured_counts_with_journal_limits(self):
        text = '\n'.join([
            '稀な経過を呈した1例', '【要旨】', 'あ' * 120, '【症例】', 'い' * 300 + '（図1）（図2）（表1）',
            '【文献】', '1) Sato I, et al: A. J Med 1: 1-2, 2020.', '2) Sato I, et al: B. J Med 2: 3-4, 2021.',
        ])
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'm.md'
            path.write_text(text, encoding='utf-8')
            m = check_docx.measure_manuscript(str(path))
            self.assertEqual(m['abstract_chars'], 120)
            self.assertEqual((m['references'], m['figures'], m['tables']), (2, 2, 1))
            self.assertGreater(m['front_matter_chars'], 0)  # 要旨より前の標題は本文に数えない

            parser = check_docx.build_parser()
            args = parser.parse_args(['limits', str(path), '--abstract-max', '100', '--refs-max', '5', '--figures-max', '3'])
            rows = {r['item'][:2]: r for r in check_docx.check_limits(m, args)}
            self.assertEqual(rows['要旨']['status'], 'NG')
            self.assertEqual(rows['要旨']['over'], 20)
            self.assertEqual(rows['文献']['status'], 'OK')
            self.assertEqual(rows['図表']['status'], 'OK')
            self.assertEqual(rows['本文']['status'], 'INFO')  # 上限を渡していない項目は実測のみ

            strict = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / 'check_docx.py'), 'limits', str(path), '--abstract-max', '100', '--strict'],
                capture_output=True,
            )
            self.assertEqual(strict.returncode, 1)

    def test_redline_writes_tracked_changes_and_keeps_formatting(self):
        doc_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
        <w:document {DOC_NS} mc:Ignorable="w14" xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml">
          <w:body>
            <w:p>
              <w:r><w:rPr><w:b/></w:rPr><w:t>50才</w:t></w:r>
              <w:r><w:t>男性。熱発で受診した</w:t></w:r>
              <w:r><w:rPr><w:vertAlign w:val="superscript"/></w:rPr><w:t>1)</w:t></w:r>
              <w:r><w:t>。</w:t></w:r>
            </w:p>
            <w:p>
              <w:r><w:t>既報がある</w:t></w:r>
              <w:r><w:fldChar w:fldCharType="begin"/></w:r>
              <w:r><w:instrText> ADDIN EN.CITE </w:instrText></w:r>
              <w:r><w:fldChar w:fldCharType="end"/></w:r>
            </w:p>
            <w:p><w:r><w:t>変更しない段落。</w:t></w:r></w:p>
          </w:body>
        </w:document>'''
        with tempfile.TemporaryDirectory() as td:
            src, dst, rev = Path(td) / 'in.docx', Path(td) / 'out.docx', Path(td) / 'rev.txt'
            make_docx(src, doc_xml)
            rev.write_text('[0] 50歳男性。発熱で受診した1)。\n[1] 既報が複数ある\n', encoding='utf-8')
            args = check_docx.build_parser().parse_args(['redline', str(src), str(rev), str(dst)])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                check_docx.cmd_redline(args)
            out = buf.getvalue()

            # すべて承諾した状態の本文は修正後と一致し、変更履歴が残っている
            plains, marked = check_docx.load_plain_paragraphs(str(dst))
            self.assertEqual(plains[0], '50歳男性。発熱で受診した1)。')
            self.assertEqual(plains[2], '変更しない段落。')
            m = check_docx.run_marks_analysis(str(dst))
            self.assertGreaterEqual(m['tracked_insertions'], 2)
            self.assertGreaterEqual(m['tracked_deletions'], 2)
            self.assertIn('^1)^', marked[0])  # 上付きの引用番号の書式が保たれている

            # 文献管理ソフトの引用フィールドを含む段落は書き換えず、手作業の対象として報告する
            self.assertEqual(plains[1], '既報がある')
            self.assertIn('[未反映] 段落[1]', out)

            # すべて元に戻した状態は元原稿と一致し、Word が必要とする名前空間宣言も残っている
            with zipfile.ZipFile(dst) as z:
                xml = z.read('word/document.xml').decode('utf-8')
            self.assertIn('mc:Ignorable="w14"', xml)
            self.assertIn('xmlns:w14=', xml)
            root = check_docx.ET.fromstring(xml.encode('utf-8'))
            first = list(root.iter(f'{check_docx.W}p'))[0]
            self.assertEqual(check_docx.paragraph_rejected_text(first), '50才男性。熱発で受診した1)。')
            self.assertIsNotNone(first.find(f'{check_docx.W}del/{check_docx.W}r/{check_docx.W}rPr/{check_docx.W}b'))

    def test_structured_abstract_is_counted_and_uncertain_range_is_not_passed(self):
        parser = check_docx.build_parser()
        structured = '\n'.join([
            '【要旨】', '【目的】', 'あ' * 50, '【方法】', 'い' * 50, '【結果】', 'う' * 50, '【結論】', 'え' * 50,
            'キーワード：症例報告', '【はじめに】', 'お' * 200, '【方法】', 'か' * 200,
        ])
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'm.md'
            path.write_text(structured, encoding='utf-8')
            m = check_docx.measure_manuscript(str(path))
            self.assertEqual(m['abstract_chars'], 200)  # 小見出しを越えて4区分すべてを数える
            self.assertTrue(m['abstract_confident'])
            rows = check_docx.check_limits(m, parser.parse_args(['limits', str(path), '--abstract-max', '250']))
            self.assertEqual(rows[0]['status'], 'OK')

            # 要旨の終わりを示す見出しがない原稿は、数えた値で合格と言わない
            path.write_text('要旨\n' + 'あ' * 100 + '\n' + 'い' * 500, encoding='utf-8')
            m = check_docx.measure_manuscript(str(path))
            self.assertFalse(m['abstract_confident'])
            rows = check_docx.check_limits(m, parser.parse_args(['limits', str(path), '--abstract-max', '1000']))
            self.assertEqual(rows[0]['status'], 'UNKNOWN')

    def test_pii_patterns_from_review(self):
        res = self._lint_text('令和5年4月12日に受診した。その後4月20日に再診した。患者ID: 1234567 を消し忘れた。')
        labels = {r['label'] for r in res['rule_results'] if r['hits'] and r['label'].startswith('PII疑い')}
        self.assertTrue(any('和暦' in x for x in labels))
        self.assertTrue(any('年のない月日' in x for x in labels))
        self.assertTrue(any('患者ID' in x for x in labels))
        # 「2021年12月」のような年月まで、「第4病日」は対象外
        clean = self._lint_text('2021年12月に初診し、第4病日に解熱した。初診2日前から発熱があった。')
        self.assertEqual([r['label'] for r in clean['rule_results'] if r['hits'] and r['label'].startswith('PII疑い')], [])

    def test_redline_does_not_keep_identifying_text_in_tracked_deletions(self):
        doc_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
        <w:document {DOC_NS}>
          <w:body>
            <w:p><w:r><w:t>患者は山田太郎、50才男性。2022年2月14日に当院を受診した。</w:t></w:r></w:p>
          </w:body>
        </w:document>'''
        with tempfile.TemporaryDirectory() as td:
            src, dst, rev = Path(td) / 'in.docx', Path(td) / 'out.docx', Path(td) / 'rev.txt'
            make_docx(src, doc_xml)
            rev.write_text('[0] 患者は50歳男性。2022年2月に当院を受診した。\n', encoding='utf-8')
            args = check_docx.build_parser().parse_args(['redline', str(src), str(rev), str(dst), '--scrub', '山田太郎'])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                check_docx.cmd_redline(args)
            with zipfile.ZipFile(dst) as z:
                xml = z.read('word/document.xml').decode('utf-8')
            # 伏せる前の氏名と日付が、削除の履歴としてファイルに残っていない
            self.assertNotIn('山田太郎', xml)
            self.assertNotIn('14日', xml)
            # 個人情報でない修正(才 → 歳)は、従来どおり変更履歴として残る
            self.assertIn('<w:delText', xml)
            self.assertIn('才', xml)
            plains, _ = check_docx.load_plain_paragraphs(str(dst))
            self.assertEqual(plains[0], '患者は50歳男性。2022年2月に当院を受診した。')
            self.assertIn('変更履歴に残さず', buf.getvalue())
            self.assertIn('個人情報のみ伏せた状態', buf.getvalue())

    def test_redline_warns_when_scrubbed_word_remains_in_output(self):
        doc_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
        <w:document {DOC_NS}>
          <w:body>
            <w:p><w:r><w:t>山田太郎は熱発した。山田太郎は帰宅した。</w:t></w:r></w:p>
          </w:body>
        </w:document>'''
        with tempfile.TemporaryDirectory() as td:
            src, dst, rev = Path(td) / 'in.docx', Path(td) / 'out.docx', Path(td) / 'rev.txt'
            make_docx(src, doc_xml)
            # 2回出てくる氏名の片方だけを伏せた
            rev.write_text('[0] 患者は発熱した。山田太郎は帰宅した。\n', encoding='utf-8')
            args = check_docx.build_parser().parse_args(['redline', str(src), str(rev), str(dst), '--scrub', '山田太郎'])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), self.assertRaises(SystemExit) as cm:
                check_docx.cmd_redline(args)
            self.assertEqual(cm.exception.code, 1)
            self.assertIn('[警告]', buf.getvalue())
            self.assertIn('1 か所残っています', buf.getvalue())
            self.assertNotIn('書き出したファイルに残っていません', buf.getvalue())
            # 両方伏せれば警告は出ない
            rev.write_text('[0] 患者は発熱した。患者は帰宅した。\n', encoding='utf-8')
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                check_docx.cmd_redline(args)
            self.assertNotIn('[警告]', buf.getvalue())
            self.assertIn('書き出したファイルに残っていません', buf.getvalue())
            self.assertEqual(check_docx.find_scrub_leftovers(str(dst), ['山田太郎']), [])

    def test_clean_refuses_same_path_and_textbox_fallback_is_not_duplicated(self):
        doc_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
        <w:document {DOC_NS}>
          <w:body>
            <w:p><w:r><mc:AlternateContent>
              <mc:Choice Requires="wps"><w:txbxContent><w:p><w:r><w:t>枠内の文</w:t></w:r></w:p></w:txbxContent></mc:Choice>
              <mc:Fallback><w:txbxContent><w:p><w:r><w:t>枠内の文</w:t></w:r></w:p></w:txbxContent></mc:Fallback>
            </mc:AlternateContent></w:r></w:p>
          </w:body>
        </w:document>'''
        core = ('<?xml version="1.0" encoding="UTF-8"?><cp:coreProperties '
                'xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>Sato Ichiro</dc:creator></cp:coreProperties>')
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'in.docx'
            make_docx(src, doc_xml, {'docProps/core.xml': core})
            plains, _ = check_docx.load_plain_paragraphs(str(src))
            self.assertEqual(plains.count('枠内の文'), 1)
            self.assertEqual(check_docx.collect_author_names(str(src)), {'作成者': ['Sato Ichiro']})
            args = check_docx.build_parser().parse_args(['clean', str(src), str(src)])
            with self.assertRaises(SystemExit):
                check_docx.cmd_clean(args)
            with zipfile.ZipFile(src) as z:  # 原本は壊れていない
                self.assertIn('word/document.xml', z.namelist())

    def test_strict_exit_codes(self):
        dirty = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / 'check_docx.py'), 'lint', str(FIXTURES_DIR / 'sample_manuscript_dirty.md'), '--strict'],
            capture_output=True,
            text=True,
            encoding='utf-8',
        )
        self.assertEqual(dirty.returncode, 1)

        clean = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / 'check_docx.py'), 'lint', str(FIXTURES_DIR / 'sample_manuscript_clean.md'), '--strict'],
            capture_output=True,
            text=True,
            encoding='utf-8',
        )
        self.assertEqual(clean.returncode, 0)

    def test_docx_xml_marks_clean_and_audit(self):
        doc_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
        <w:document {DOC_NS}>
          <w:body>
            <w:p>
              <w:r>
                <w:rPr><w:color w:val="c00000" w:themeColor="accent2"/><w:u w:val="single"/></w:rPr>
                <w:t>改訂追記</w:t>
              </w:r>
              <w:r>
                <w:rPr><w:u w:val="none"/></w:rPr>
                <w:t>通常本文</w:t>
              </w:r>
              <w:r>
                <w:rPr><w:color w:val="0563C1"/><w:u w:val="single"/></w:rPr>
                <w:t>https://example.org</w:t>
              </w:r>
              <w:del w:id="1"><w:r><w:delText>削除済みテキスト</w:delText></w:r></w:del>
              <w:ins w:id="2"><w:r><w:t>挿入テキスト</w:t></w:r></w:ins>
            </w:p>
          </w:body>
        </w:document>'''

        header_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
        <w:hdr {DOC_NS}><w:p><w:r><w:t>患者ID 12345678 某病院</w:t></w:r></w:p></w:hdr>'''

        comments_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
        <w:comments {DOC_NS}><w:comment w:id="0"><w:p><w:r><w:t>指導医コメント要削除</w:t></w:r></w:p></w:comment></w:comments>'''

        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'in.docx'
            dst = Path(td) / 'out.docx'
            make_docx(src, doc_xml, {
                'word/header1.xml': header_xml,
                'word/comments.xml': comments_xml,
            })

            # marks: w:u w:val="none" は下線扱いされず、青リンク下線のみ underline_only=1
            m = check_docx.run_marks_analysis(str(src))
            self.assertEqual(m['red_and_underline'], 1)
            self.assertEqual(m['red_only'], 0)
            self.assertEqual(m['underline_only'], 1)
            self.assertEqual(m['tracked_insertions'], 1)
            self.assertEqual(m['tracked_deletions'], 1)

            # plain抽出は <w:del> を除外し <w:ins> を含む
            plains, _ = check_docx.load_plain_paragraphs(str(src))
            self.assertNotIn('削除済みテキスト', plains[0])
            self.assertIn('挿入テキスト', plains[0])

            # clean は赤字+実下線だけ安全除去し、クラッシュせず青リンク下線と w:val="none" を保持
            args = check_docx.build_parser().parse_args(['clean', str(src), str(dst)])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                check_docx.cmd_clean(args)

            m2 = check_docx.run_marks_analysis(str(dst))
            self.assertEqual(m2['red_and_underline'], 0)
            self.assertEqual(m2['underline_only'], 1)  # ハイパーリンク下線は温存

            # aux parts audit: ヘッダーのPIIとコメント残存を検知
            aux = check_docx.run_aux_parts_analysis(str(src))
            by_part = {item['part']: item for item in aux}
            self.assertIn('word/header1.xml', by_part)
            self.assertIn('12345678', by_part['word/header1.xml']['pii_hits'])
            self.assertTrue(by_part['word/comments.xml']['is_comment'])

    def test_redline_refuses_same_path_and_skips_bookmarks(self):
        doc_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
        <w:document {DOC_NS}>
          <w:body>
            <w:p>
              <w:bookmarkStart w:id="0" w:name="fig1"/>
              <w:r><w:t>図1に50才男性の所見を示す。</w:t></w:r>
              <w:bookmarkEnd w:id="0"/>
            </w:p>
            <w:p><w:r><w:t>2022年2月14日に熱発で受診した。</w:t></w:r></w:p>
          </w:body>
        </w:document>'''
        with tempfile.TemporaryDirectory() as td:
            src, dst, rev = Path(td) / 'in.docx', Path(td) / 'out.docx', Path(td) / 'rev.txt'
            make_docx(src, doc_xml)
            rev.write_text('[0] 図1に50歳男性の所見を示す。\n[1] 2022年2月に発熱で受診した。\n', encoding='utf-8')

            # src == dst は拒否し、原本を壊さない
            same_args = check_docx.build_parser().parse_args(['redline', str(src), str(rev), str(src)])
            with self.assertRaises(SystemExit):
                check_docx.cmd_redline(same_args)
            with zipfile.ZipFile(src) as z:
                self.assertIn('word/document.xml', z.namelist())

            # ブックマークを含む段落は安全側で未反映にし、PII の1文字隣にある通常修正(熱発→発熱)は履歴に残す
            args = check_docx.build_parser().parse_args(['redline', str(src), str(rev), str(dst)])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                check_docx.cmd_redline(args)
            out = buf.getvalue()
            self.assertIn('[未反映] 段落[0]', out)
            self.assertIn('bookmarkStart', out)
            self.assertIn('個人情報のみ伏せた状態', out)

            with zipfile.ZipFile(dst) as z:
                xml = z.read('word/document.xml').decode('utf-8')
            self.assertNotIn('14日', xml)
            self.assertIn('熱発', xml)
            self.assertIn('<w:ins', xml)
            plains, _ = check_docx.load_plain_paragraphs(str(dst))
            self.assertEqual(plains[0], '図1に50才男性の所見を示す。')
            self.assertEqual(plains[1], '2022年2月に発熱で受診した。')

    def test_kitasu_does_not_false_positive_on_yurai_and_unit_rules_cover_lowercase_ug_ul(self):
        # 「由来した」「将来した」は「来す」に誤爆しない
        no_mix = self._lint_text('神経堤に由来した腫瘍で、出血をきたした。将来した合併症はなかった。')
        mixed_ids = {m['id'] for m in no_mix['mix_results'] if m['mixed']}
        self.assertNotIn('mix_kitasu', mixed_ids)
        self.assertEqual(no_mix['total_warnings'], 0)

        # 本物の「きたした」と「来した」の混在は検知する
        real_mix = self._lint_text('呼吸不全をきたした。その後ショックを来した。')
        self.assertIn('mix_kitasu', {m['id'] for m in real_mix['mix_results'] if m['mixed']})

        # 小文字リットルのスペース欠落(12.4mg/dl)および ug/ul の l/L 混在を検知する
        unit_res = self._lint_text('CRPは12.4mg/dl、フェリチンは50ug/dl、WBCは4000/uLであった。')
        hit_ids = {r['id'] for r in unit_res['rule_results'] if r['hits']}
        self.assertIn('unit_space_missing', hit_ids)
        self.assertIn('mix_liter_case', {m['id'] for m in unit_res['mix_results'] if m['mixed']})

    def test_limits_excludes_references_from_figure_count_and_supports_abstract_only(self):
        text = '\n'.join([
            '【要旨】',
            'あ' * 100,
            '【症例】',
            'CT(図1)で所見を認めた。',
            '【文献】',
            '1) Sato I: Fig. 2 and Table 1 in a rare case. J Med 1: 1-2, 2020.',
            '2) 佐藤一郎：図3と表2の検討．日臨医誌 2：3-4，2021．',
        ])
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'm.md'
            path.write_text(text, encoding='utf-8')
            m = check_docx.measure_manuscript(str(path))
            # 参考文献内の Fig. 2 / Table 1 / 図3 / 表2 は原稿の図表に数えない
            self.assertEqual((m['figures'], m['tables']), (1, 0))

            # 要旨のみのファイルは --abstract-only で範囲確定できる
            abs_only = Path(td) / 'abs.md'
            abs_only.write_text('【要旨】\n' + 'あ' * 150, encoding='utf-8')
            m_abs = check_docx.measure_manuscript(str(abs_only), abstract_only=True)
            self.assertTrue(m_abs['abstract_confident'])
            self.assertEqual(m_abs['abstract_chars'], 150)
            self.assertEqual(m_abs['main_chars'], 0)
            parser = check_docx.build_parser()
            rows = check_docx.check_limits(m_abs, parser.parse_args(['limits', str(abs_only), '--abstract-max', '200', '--abstract-only']))
            self.assertEqual(rows[0]['status'], 'OK')

    def test_lint_hides_pass_by_default_and_shows_with_verbose(self):
        res = check_docx.run_lint_analysis(str(FIXTURES_DIR / 'sample_manuscript_clean.md'))
        buf_default = io.StringIO()
        with contextlib.redirect_stdout(buf_default):
            check_docx.print_lint_report(res, verbose=False)
        buf_verbose = io.StringIO()
        with contextlib.redirect_stdout(buf_verbose):
            check_docx.print_lint_report(res, verbose=True)
        # デフォルト出力は --verbose より大幅に短い
        self.assertLess(len(buf_default.getvalue().splitlines()), 20)
        self.assertGreater(len(buf_verbose.getvalue().splitlines()), 45)

    def test_audit_blind_flags_author_names_as_warning(self):
        doc_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
        <w:document {DOC_NS}>
          <w:body>
            <w:p><w:r><w:t>50歳男性。経過は良好であった。</w:t></w:r></w:p>
          </w:body>
        </w:document>'''
        core = ('<?xml version="1.0" encoding="UTF-8"?><cp:coreProperties '
                'xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>Sato Ichiro</dc:creator></cp:coreProperties>')
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'blind.docx'
            make_docx(src, doc_xml, {'docProps/core.xml': core})
            # --blind なしでは作成者名は INFO のみ(--strict で終了コード 0)
            normal = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / 'check_docx.py'), 'audit', str(src), '--strict'],
                capture_output=True, text=True, encoding='utf-8',
            )
            self.assertEqual(normal.returncode, 0, normal.stdout)
            # --blind ありでは作成者名が WARN になり --strict で終了コード 1
            blind = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / 'check_docx.py'), 'audit', str(src), '--blind', '--strict'],
                capture_output=True, text=True, encoding='utf-8',
            )
            self.assertEqual(blind.returncode, 1, blind.stdout)
            self.assertIn('[WARN] 作成者の名前が残っています', blind.stdout)

    def test_kitasu_shite_lowercase_ul_mm_and_multiline_markdown(self):
        # 「来して」の混在を検知する
        mix = self._lint_text('呼吸不全をきたした。その後ショックを来して入院した。')
        self.assertIn('mix_kitasu', {m['id'] for m in mix['mix_results'] if m['mixed']})

        # /μl と 30mm を INFO として検知する
        info_res = self._lint_text('WBC 9400/μl、腫瘤は30mm大であった。')
        hit_ids = {r['id'] for r in info_res['rule_results'] if r['hits']}
        self.assertIn('lowercase_liter', hit_ids)
        self.assertIn('unit_space_missing', hit_ids)

        # 段落内改行(<w:br/>)の後にある # 見出し と --- を markdown_syntax が検知する
        doc_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
        <w:document {DOC_NS}>
          <w:body>
            <w:p><w:r><w:t>本文</w:t><w:br/><w:t># 考察</w:t><w:br/><w:t>---</w:t></w:r></w:p>
          </w:body>
        </w:document>'''
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'md_in_word.docx'
            make_docx(src, doc_xml)
            res = check_docx.run_lint_analysis(str(src))
        md_hits = [h['match'] for r in res['rule_results'] if r['id'] == 'markdown_syntax' for h in r['hits']]
        self.assertTrue(any(m.startswith('# ') for m in md_hits), md_hits)
        self.assertIn('---', md_hits)

    def test_search_and_access_dates_are_not_flagged_as_pii(self):
        res = self._lint_text('PubMed で検索した（2026年3月5日検索）。電子添文（閲覧日：2026年3月5日、2026/3/5改訂）。')
        pii_hits = [h['match'] for r in res['rule_results'] if r['id'].startswith('pii_') for h in r['hits']]
        self.assertEqual(pii_hits, [])
        # 患者の受診日は引き続き検知する
        visit = self._lint_text('2026年3月5日に当院を受診した。')
        visit_pii = [h['match'] for r in visit['rule_results'] if r['id'] == 'pii_ymd' for h in r['hits']]
        self.assertEqual(visit_pii, ['2026年3月5日'])

    def test_clean_handles_omitted_underline_val_and_preserves_ppr_rpr(self):
        doc_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
        <w:document {DOC_NS}>
          <w:body>
            <w:p>
              <w:pPr><w:rPr><w:color w:val="FF0000"/><w:u/></w:rPr></w:pPr>
              <w:r><w:rPr><w:color w:val="FF0000"/><w:u/></w:rPr><w:t>省略下線赤字</w:t></w:r>
            </w:p>
          </w:body>
        </w:document>'''
        with tempfile.TemporaryDirectory() as td:
            src, dst = Path(td) / 'in.docx', Path(td) / 'out.docx'
            make_docx(src, doc_xml)
            self.assertEqual(check_docx.run_marks_analysis(str(src))['red_and_underline'], 1)
            args = check_docx.build_parser().parse_args(['clean', str(src), str(dst)])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                check_docx.cmd_clean(args)
            self.assertEqual(check_docx.run_marks_analysis(str(dst))['red_and_underline'], 0)
            # <w:pPr> 内の <w:rPr> は改変されない
            with zipfile.ZipFile(dst) as z:
                root = check_docx.ET.fromstring(z.read('word/document.xml'))
            ppr_rpr = root.find(f'.//{check_docx.W}pPr/{check_docx.W}rPr')
            self.assertIsNotNone(ppr_rpr.find(f'{check_docx.W}color'))
            self.assertIsNotNone(ppr_rpr.find(f'{check_docx.W}u'))

    def test_measure_manuscript_excludes_markdown_heading_hashes(self):
        with tempfile.TemporaryDirectory() as td:
            md_path = Path(td) / 'm.md'
            md_path.write_text('## 要旨\nあああ\n## 症例\nいいい\n', encoding='utf-8')
            m = check_docx.measure_manuscript(str(md_path))
        # 「## 症例」の ## は数えず、「症例」(2字) + 「いいい」(3字) = 5字
        self.assertEqual(m['abstract_chars'], 3)
        self.assertEqual(m['main_chars'], 5)

    def test_find_scrub_leftovers_detects_xml_attributes(self):
        doc_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
        <w:document {DOC_NS}>
          <w:body><w:p><w:r><w:t>本文に氏名はない。</w:t></w:r></w:p></w:body>
        </w:document>'''
        comments_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
        <w:comments {DOC_NS}>
          <w:comment w:id="0" w:author="山田太郎"><w:p><w:r><w:t>確認済み</w:t></w:r></w:p></w:comment>
        </w:comments>'''
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'attr.docx'
            make_docx(src, doc_xml, {'word/comments.xml': comments_xml})
            leftovers = check_docx.find_scrub_leftovers(str(src), ['山田太郎'])
        self.assertEqual(len(leftovers), 1)
        self.assertEqual(leftovers[0][0], '山田太郎')
        self.assertIn('word/comments.xml', leftovers[0][2])

    def test_dump_plain_redline_roundtrip_with_newline_tab_and_backslash_tau(self):
        doc_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
        <w:document {DOC_NS}>
          <w:body>
            <w:p>
              <w:r>
                <w:t>50才</w:t><w:tab/><w:t>変数\\tau</w:t><w:br/><w:t>熱発あり</w:t>
              </w:r>
            </w:p>
          </w:body>
        </w:document>'''
        with tempfile.TemporaryDirectory() as td:
            src, dst, rev = Path(td) / 'in.docx', Path(td) / 'out.docx', Path(td) / 'rev.txt'
            make_docx(src, doc_xml)
            dump_buf = io.StringIO()
            with contextlib.redirect_stdout(dump_buf):
                check_docx.cmd_dump(check_docx.build_parser().parse_args(['dump', str(src), '--plain']))
            dumped = dump_buf.getvalue()
            # \\tau が二重バックスラッシュで書き出され、編集後もタブに化けない
            self.assertIn('\\\\tau', dumped)
            rev.write_text(dumped.replace('50才', '50歳').replace('熱発', '発熱'), encoding='utf-8')
            redline_buf = io.StringIO()
            with contextlib.redirect_stdout(redline_buf):
                check_docx.cmd_redline(check_docx.build_parser().parse_args(['redline', str(src), str(rev), str(dst)]))
            plains, _ = check_docx.load_plain_paragraphs(str(dst))
            self.assertEqual(plains[0], '50歳\t変数\\tau\n発熱あり')


class TestAiDraftShapes(unittest.TestCase):
    """AI の下書きに多い形(文献の後ろの後書き、上付きの引用番号、太字つきの構造化要旨)の回帰テスト。架空の内容。"""

    def _write(self, td: str, text: str, name: str = 'm.txt') -> str:
        path = Path(td) / name
        path.write_text(text, encoding='utf-8')
        return str(path)

    def test_content_after_reference_list_is_not_counted_as_references(self):
        text = '\n'.join([
            '要旨', '症例は50歳代、男性。発熱を認めた[1]。', 'はじめに', '既報では頻度が低い[2]。',
            '文献',
            '1. Sato I, Suzuki K. A fictional case of fever. J Fict Med. 2020;1:1-2.',
            '   doi:10.0000/fict.1',
            '2. Tanaka H. Another fictional report. J Fict Med. 2021;2:3-4.',
            '', '---', '', '**投稿時のメモ**', '- 引用番号は投稿先に合わせて調整してください。',
        ])
        with tempfile.TemporaryDirectory() as td:
            path = self._write(td, text)
            res = check_docx.run_lint_analysis(path)
            self.assertEqual(res['reference_paragraphs'], 2)       # 折り返しの行と後書きを数えない
            self.assertEqual(res['after_refs_paragraphs'], 3)
            self.assertEqual(res['citation_check']['issues'], [])
            hits = {r['id']: r['hits'] for r in res['rule_results']}
            self.assertTrue(hits['markdown_syntax'])                # 後書きの記号も点検対象になる
            self.assertTrue(hits['cand_polite_style'])
            m = check_docx.measure_manuscript(path)
            self.assertEqual(m['references'], 2)
            self.assertGreater(m['after_refs_chars'], 0)

    def test_numbered_notes_after_reference_list_are_not_references(self):
        paras = ['本文[1,2]。', '# 文献', '', '1. Sato I. A fictional case. J Fict Med. 2020;1:1-2.', '',
                 '2. Tanaka H. Another report. J Fict Med. 2021;2:3-4.', '', '---', '', '### 投稿前の確認事項',
                 '1. **用量**：確認してください。', '2. **書誌**：確認してください。']
        parts = check_docx.split_manuscript(paras)
        self.assertEqual(check_docx.count_reference_items(parts['refs']), 2)
        self.assertEqual(len([t for _, t in parts['after_refs'] if t.strip()]), 4)

    def test_sections_after_references_are_separated(self):
        paras = ['本文', '文献', '1) 佐藤一郎：架空の1例．架空誌 1：1-2，2020．', '2) 鈴木健一：架空の検討．架空誌 2：3-4，2021．',
                 '利益相反：開示すべき利益相反はない。', '図1 胸部CT']
        parts = check_docx.split_manuscript(paras)
        self.assertEqual(len(parts['refs']), 2)
        self.assertEqual([t for _, t in parts['after_refs']], paras[4:])
        # 番号のない文献リストは、行数で数える
        self.assertEqual(check_docx.count_reference_items([(0, 'Sato I. A. 2020.'), (1, 'Suzuki K. B. 2021.'), (2, 'Tanaka H. C. 2022.')]), 3)

    def test_superscript_citation_markup(self):
        f = check_docx.find_citation_numbers
        self.assertEqual(f('注意が必要である¹⁾。根拠は十分でない²˒⁴⁾。'), [1, 2, 4])
        self.assertEqual(f('報告された<sup>8–10)</sup>（既報の方法による<sup>7)</sup>）。'), [8, 9, 10, 7])
        self.assertEqual(f('既報［1, 3］と一致した［5–6］。'), [1, 3, 5, 6])
        self.assertEqual(f('膜面積2.1 m²、Ca²⁺ 濃度、白血球 10⁹/L、体表面積 1.6 m² であった。'), [])
        self.assertEqual(check_docx.check_brackets([(0, '陽性であった（既報の方法による<sup>8–12)</sup>）。')]), [])
        self.assertEqual(check_docx.check_brackets([(0, '表1. 感受性試験結果（CLSI準拠<sup>7)</sup>）')]), [])
        # 上付き数字のあとに全角の片括弧が続く書き方と、括弧の中の指数
        self.assertEqual(f('致死的な経過をたどりうる¹）。Sato ら²）は報告した。'), [1, 2])
        self.assertEqual(check_docx.check_brackets([(0, '経過をたどりうる¹）。Sato ら²）は報告した（膜面積 2.1 m²）。')]), [])

    def test_no_citation_detected_is_not_reported_as_pass(self):
        res = check_docx.check_citations([(0, '発熱を認めた。')], [(2, '1. Sato I. A fictional case. J Fict Med. 2020;1:1-2.'),
                                                              (3, '2. Tanaka H. Another report. J Fict Med. 2021;2:3-4.')])
        self.assertEqual(res['cited_unique_count'], 0)
        self.assertTrue(any('検出できません' in n for n in res['notes']))

    def test_bold_structured_abstract_is_measured(self):
        text = '\n'.join([
            '# 標題', '架空の検討', '---', '# 要旨', '',
            '**【目的】** 架空の指標の有用性を検討した。', '',
            '**【結果】** 対象は100例であった。', '', '---', '', '# キーワード', '架空、検討', '# 緒言', '本文である。',
        ])
        with tempfile.TemporaryDirectory() as td:
            m = check_docx.measure_manuscript(self._write(td, text))
        self.assertTrue(m['abstract_confident'])
        expected = len('**【目的】**架空の指標の有用性を検討した。**【結果】**対象は100例であった。')
        self.assertEqual(m['abstract_chars'], expected)

    def test_study_period_dates_are_not_flagged_as_patient_dates(self):
        rule = next(r for r in check_docx.LINT_RULES if r[0] == 'pii_ymd')
        hit = lambda t: [m.group(0) for m in check_docx.iter_rule_hits(rule, t)]
        self.assertEqual(hit('対象期間は2020年1月29日～2022年4月6日とした。'), [])
        self.assertEqual(hit('データアクセス日は2024年7月1日である。'), [])
        self.assertEqual(hit('2024年3月12日に入院し、2024年3月20日に退院した。'), ['2024年3月12日', '2024年3月20日'])

    def test_strip_md_keeps_text_and_dois(self):
        text = '\n'.join([
            '## 標題', '', '架空の**1例**', '', '---', '', '**患者：** 50歳代、男性。既報<sup>1)</sup>と同様であった。',
            '| 項目 | 値 |', '| :--- | ---: |', '| 年齢 | 50 |', '- 所見A', '> 注記',
            '1. Sato I. A fictional case. Lancet. 2002. doi:[10.1016/S0140-6736(02)07811-X](https://doi.org/10.1016/S0140-6736(02)07811-X).',
            '2. Tanaka H. Another report. [PubMed](https://pubmed.ncbi.nlm.nih.gov/1/)',
        ])
        with tempfile.TemporaryDirectory() as td:
            src, dst = self._write(td, text), str(Path(td) / 'out.txt')
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                check_docx.cmd_strip_md(check_docx.build_parser().parse_args(['strip-md', src, dst]))
            out = Path(dst).read_text(encoding='utf-8')
        self.assertIn('標題\n\n架空の1例', out)
        self.assertIn('患者： 50歳代、男性。既報1)と同様であった。', out)
        self.assertIn('項目\t値\n年齢\t50', out)
        self.assertIn('・所見A', out)
        self.assertIn('doi:10.1016/S0140-6736(02)07811-X.', out)     # 括弧を含む DOI を壊さない
        self.assertIn('PubMed https://pubmed.ncbi.nlm.nih.gov/1/', out)
        for mark in ('#', '**', '---', '|', '<sup>', ']('):
            self.assertNotIn(mark, out)
        self.assertIn('リンク 2', buf.getvalue())

    def test_html_tags_are_flagged(self):
        rule = next(r for r in check_docx.LINT_RULES if r[0] == 'html_tag')
        self.assertEqual([m.group(0) for m in check_docx.iter_rule_hits(rule, '報告された<sup>1)</sup>。CO<sub>2</sub>')],
                         ['<sup>', '</sup>', '<sub>', '</sub>'])
        self.assertEqual(list(check_docx.iter_rule_hits(rule, 'P<0.05、n>10 であった。')), [])

    def test_chat_trace_and_polite_style(self):
        rules = {r[0]: r for r in check_docx.LINT_RULES}
        chat = lambda t: [m.group(0) for m in check_docx.iter_rule_hits(rules['ai_chat_trace'], t)]
        polite = lambda t: [m.group(0) for m in check_docx.iter_rule_hits(rules['cand_polite_style'], t)]
        self.assertTrue(chat('以下に原稿案を示します。'))
        self.assertTrue(chat('ご提示のメモをもとに作成しました。'))
        self.assertEqual(chat('以下に示す基準を用いた。'), [])
        self.assertTrue(polite('投稿先の規定に合わせて調整してください。'))
        self.assertEqual(polite('ご指導いただいた諸先生に深謝いたします。'), [])
        self.assertEqual(polite('患者は「痛みはありません。」と述べた。'), [])

    def test_strip_md_preserves_fenced_code_block_diagrams(self):
        text = '\n'.join([
            '## 図1. 決定木',
            '```text',
            '     TMI >= 5.4    TMI < 5.4',
            '          |             |',
            '       自立100%      [第2層]',
            '          # 記号や **太字** もそのまま',
            '```',
            '**注記**：通常行の太字は外す。',
        ])
        with tempfile.TemporaryDirectory() as td:
            src, dst = self._write(td, text, 'diagram.md'), str(Path(td) / 'out.txt')
            with contextlib.redirect_stdout(io.StringIO()):
                check_docx.cmd_strip_md(check_docx.build_parser().parse_args(['strip-md', src, dst]))
            out = Path(dst).read_text(encoding='utf-8')
        self.assertIn('          |             |', out)
        self.assertIn('          # 記号や **太字** もそのまま', out)
        self.assertIn('注記：通常行の太字は外す。', out)
        self.assertNotIn('**注記**', out)

    def test_limits_stops_refs_at_plain_figure_legends_and_keeps_bold_numbered_refs(self):
        # strip-md 後で # や --- がなくても「図の説明（Figure Legends）」「図表」「Figure Legends」で文献欄を打ち切る
        for header in ('図の説明（Figure Legends）', '図表', 'Figure Legends', '表および図'):
            text = '\n'.join([
                '要旨', '架空の症例である。', 'はじめに', '本文[1,2]。',
                '文献',
                '1. Sato I. First paper. J Med. 2020;1:1-2.',
                '2. Tanaka H. Second paper. J Med. 2021;2:3-4.',
                '', header, '・図1 胸部CT所見を示す。',
            ])
            with tempfile.TemporaryDirectory() as td:
                m = check_docx.measure_manuscript(self._write(td, text))
            self.assertEqual(m['references'], 2, header)
            self.assertGreater(m['after_refs_chars'], 0, header)
            self.assertLess(m['references_chars'], 100, header)

        # 「**1.**」「**2.**」で始まる太字番号文献を文献欄の終わりとみなさない
        bold_refs = [
            '本文[1,2]。', '## 文献',
            '**1.** Sato I. First paper. J Med. 2020;1:1-2.',
            '**2.** Tanaka H. Second paper. J Med. 2021;2:3-4.',
            '**確認事項**', '要確認。',
        ]
        parts = check_docx.split_manuscript(bold_refs)
        self.assertEqual(check_docx.count_reference_items(parts['refs']), 2)
        self.assertEqual([t for _, t in parts['after_refs']], ['**確認事項**', '要確認。'])

    def test_measure_manuscript_md_excludes_markdown_symbols(self):
        md_text = '\n'.join([
            '# 標題', '架空の**検討**', '---', '## 要旨',
            '**【目的】** 架空の指標を検討した。',
            '## はじめに',
            '既報<sup>1)</sup>がある。詳細[サイト](https://example.org)。',
            '| 項目 | 値 |', '| :--- | :---: |', '| 年齢 | 50 |',
            '## 文献', '1. Sato I. Paper. 2020.',
        ])
        with tempfile.TemporaryDirectory() as td:
            md_path = self._write(td, md_text, 'm.md')
            txt_path = str(Path(td) / 'm_stripped.txt')
            with contextlib.redirect_stdout(io.StringIO()):
                check_docx.cmd_strip_md(check_docx.build_parser().parse_args(['strip-md', md_path, txt_path]))
            m_md = check_docx.measure_manuscript(md_path)
            m_txt = check_docx.measure_manuscript(txt_path)
        self.assertEqual(m_md['abstract_chars'], len('【目的】架空の指標を検討した。'))
        self.assertEqual(m_md['main_chars'], m_txt['main_chars'])
        self.assertEqual(m_md['front_matter_chars'], m_txt['front_matter_chars'])

    def test_superscript_citation_ranges_expand_without_missing_numbers(self):
        f = check_docx.find_citation_numbers
        self.assertEqual(f('報告が散見される⁶⁾～⁹⁾。'), [6, 7, 8, 9])
        self.assertEqual(f('既報⁶⁾〜⁹⁾および¹⁰⁾-¹²⁾がある。'), [6, 7, 8, 9, 10, 11, 12])
        self.assertEqual(f('既報⁶～⁹⁾や⁴˒⁶⁾～⁸⁾がある。'), [6, 7, 8, 9, 4, 6, 7, 8])
        self.assertEqual(f('既報<sup>6～9)</sup>がある。'), [6, 7, 8, 9])
        self.assertEqual(f('白血球 10²〜10³ /L、体表面積 1.6 m² であった。'), [])
        self.assertEqual(check_docx.check_brackets([(0, '留意する必要がある⁶⁾～⁹⁾。')]), [])
        res = check_docx.check_citations(
            [(0, '既報¹⁾〜⁵⁾、⁶⁾～⁹⁾がある。')],
            [(i + 1, f'{i}. Ref {i}. 2020.') for i in range(1, 10)],
        )
        self.assertEqual(res['issues'], [])

    def test_pii_excludes_study_periods_and_ethics_ids_without_weakening_patient_pii(self):
        rules = {r[0]: r for r in check_docx.LINT_RULES}
        hits = lambda rid, t: [m.group(0) for m in check_docx.iter_rule_hits(rules[rid], t)]

        # 除外されるべきもの: 研究期間・調査期間の日付範囲(西暦・和暦・月日)と倫理承認番号・承認ID
        self.assertEqual(hits('pii_ymd', '対象は、2021年4月1日～2024年7月30日の期間に入院した患者とした。'), [])
        self.assertEqual(hits('pii_ymd', '2021年4月1日～2024年7月30日に回復期病棟へ入院した患者105名を対象とした単施設後ろ向き研究である。'), [])
        self.assertEqual(hits('pii_wareki', '研究期間は令和3年4月1日～令和6年7月30日とした。'), [])
        self.assertEqual(hits('pii_md', '対象期間は4月1日～9月30日とした。'), [])
        self.assertEqual(hits('pii_md', '対象期間は2021年4月1日～7月30日とした。'), [])
        self.assertEqual(hits('pii_patient_id', '倫理審査委員会の承認を得て実施した（承認ID：240919）。'), [])
        self.assertEqual(hits('pii_patient_id', '倫理承認ID: 240919、受付ID：123456、研究ID: 202401。'), [])
        self.assertEqual(hits('pii_long_digits', '倫理承認番号：20240919、承認ID：20240919。'), [])

        # 検知を維持すべきもの: 受診日・入院日・生年月日・患者ID
        self.assertEqual(hits('pii_ymd', '2024年3月12日に入院し、2024年3月20日に退院した。'), ['2024年3月12日', '2024年3月20日'])
        self.assertEqual(hits('pii_ymd', '2024年3月12日～2024年3月20日に入院した。'), ['2024年3月12日', '2024年3月20日'])
        self.assertEqual(hits('pii_ymd', '2024年3月12日に受診した患者を対象とした症例報告である。'), ['2024年3月12日'])
        self.assertEqual(hits('pii_wareki', '令和5年4月12日に受診した。昭和30年5月1日生。昭和35年生。'),
                         ['令和5年4月12日', '昭和30年5月1日', '昭和35年生'])
        self.assertEqual(hits('pii_md', '5月10日に外来を受診した。'), ['5月10日'])
        self.assertEqual(hits('pii_patient_id', '患者ID：123456、本研究患者ID：654321、カルテ番号: 123456、診察券番号 123456、症例（ID：987654）'),
                         ['患者ID：123456', '患者ID：654321', 'カルテ番号: 123456', '診察券番号 123456', 'ID：987654'])


    # --- v0.3.7: v0.3.6 の修正を「隣の入力」で確かめ直した回帰テスト。除外したい例と、警告を残したい例を対にする ---

    def test_pii_study_period_exclusion_does_not_hide_case_report_dates(self):
        rules = {r[0]: r for r in check_docx.LINT_RULES}
        hits = lambda rid, t: [m.group(0) for m in check_docx.iter_rule_hits(rules[rid], t)]

        # (除外する研究期間の文, その隣の、警告を残す症例報告の文)
        pairs = [
            ('pii_ymd',
             '対象は、2021年4月1日～2024年7月30日の期間に入院した患者とした。',
             '2024年3月12日～2024年3月20日の期間にメロペネムを投与した。'),
            ('pii_ymd',
             '観察期間は2021年4月1日から2024年7月30日までとした。',
             '2024年3月12日から2024年3月20日まで入院し、観察期間中に再発はなかった。'),
            ('pii_ymd',
             '2021年4月1日～2024年7月30日に当科へ入院した患者105名を対象とした単施設後ろ向き研究である。',
             '本例は2024年3月12日～2024年3月20日に当科へ入院した70歳代男性を対象とした症例報告である。'),
            ('pii_md',
             '対象期間は4月1日～9月30日とした。',
             '3月12日～3月20日の期間は絶食とした。'),
            ('pii_wareki',
             '令和3年4月1日から令和6年7月30日までを対象期間とした。',
             '令和6年3月12日～令和6年3月20日の期間、当院に入院した。'),
        ]
        for rid, study, case in pairs:
            self.assertEqual(hits(rid, study), [], study)
            self.assertEqual(len(hits(rid, case)), 2, case)

    def test_pii_ethics_id_exclusion_does_not_hide_patient_registry_ids(self):
        rules = {r[0]: r for r in check_docx.LINT_RULES}
        hits = lambda rid, t: [m.group(0) for m in check_docx.iter_rule_hits(rules[rid], t)]

        # 承認番号・試験登録番号は外す
        self.assertEqual(hits('pii_patient_id', '倫理承認ID: 240919、受付ID：123456、試験登録ID：000012345。'), [])
        self.assertEqual(hits('pii_long_digits', '患者から同意を得て、倫理委員会の承認を得た（承認番号：20240919）。'), [])
        # 「登録ID」だけ、または語の直前が患者を指す語のときは、患者の番号として警告を残す
        self.assertEqual(hits('pii_patient_id', '登録ID: 20240012 の患者を除外した。'), ['ID: 20240012'])
        self.assertEqual(hits('pii_patient_id', '被験者の研究ID：1234567 を照合した。'), ['ID：1234567'])
        self.assertEqual(hits('pii_long_digits', '患者登録番号 20240012 を照合した。'), ['20240012'])

    def test_superscript_citations_separated_by_japanese_comma(self):
        f = check_docx.find_citation_numbers
        self.assertEqual(f('既報²、⁴⁾がある。'), [2, 4])
        self.assertEqual(f('既報²，⁴⁾や<sup>6、8)</sup>がある。'), [2, 4, 6, 8])
        self.assertEqual(f('既報¹⁾、²⁾がある。'), [1, 2])
        self.assertEqual(check_docx.check_brackets([(0, '既報²、⁴⁾がある。')]), [])
        self.assertEqual(f('体表面積 1.6 m²、体重 60 kg であった。'), [])

    def test_whole_line_bold_numbered_heading_after_refs_is_not_a_reference(self):
        refs = ['本文[1,2]。', '文献',
                '1. Sato I. First paper. J Med. 2020;1:1-2.',
                '2. Tanaka H. Second paper. J Med. 2021;2:3-4.']
        # 行全体が太字の番号つき見出しは、AI の後書きの始まり
        parts = check_docx.split_manuscript(refs + ['**1. 確認していただきたい点**', '数値の出典が不明です。'])
        self.assertEqual(check_docx.count_reference_items(parts['refs']), 2)
        self.assertEqual([t for _, t in parts['after_refs']], ['**1. 確認していただきたい点**', '数値の出典が不明です。'])
        # 番号だけが太字の文献、行全体が太字でも発行年のある文献は、文献のまま
        parts = check_docx.split_manuscript(refs[:2] + [
            '**1.** Sato I. First paper. J Med. 2020;1:1-2.',
            '**2. Tanaka H. Second paper. J Med. 2021;2:3-4.**',
        ])
        self.assertEqual(check_docx.count_reference_items(parts['refs']), 2)
        self.assertEqual(parts['after_refs'], [])

    def test_strip_md_removes_fence_lines_and_warns_on_unclosed_fence(self):
        closed = '\n'.join(['## 図1', '```text', ' A | B', ' **そのまま**', '```', '**本文**は続く。'])
        unclosed = '\n'.join(['## 図1', '```text', ' A の説明', '**本文**は続く。', '## 考察', '以上である。'])
        with tempfile.TemporaryDirectory() as td:
            out_path = str(Path(td) / 'out.txt')
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                check_docx.cmd_strip_md(check_docx.build_parser().parse_args(
                    ['strip-md', self._write(td, closed, 'closed.md'), out_path]))
            out_closed, msg_closed = Path(out_path).read_text(encoding='utf-8'), buf.getvalue()
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                check_docx.cmd_strip_md(check_docx.build_parser().parse_args(
                    ['strip-md', self._write(td, unclosed, 'unclosed.md'), out_path]))
            out_unclosed, msg_unclosed = Path(out_path).read_text(encoding='utf-8'), buf.getvalue()
            # 囲みの行が残ったテキスト原稿は、lint が Markdown 記号の残りとして拾う
            res = check_docx.run_lint_analysis(self._write(td, '要旨\n架空の症例である。\n```text\n A | B\n```\n', 'fence.txt'))

        # 閉じた囲み: 囲みの行だけが外れ、中身は1字も変わらない
        self.assertEqual(out_closed.splitlines(), ['図1', ' A | B', ' **そのまま**', '本文は続く。'])
        self.assertIn('コードブロックの囲み 1', msg_closed)
        self.assertNotIn('[警告]', msg_closed)
        # 閉じ忘れ: 以降の全文が未処理のまま残らない。警告を出す
        self.assertEqual(out_unclosed.splitlines(), ['図1', ' A の説明', '本文は続く。', '考察', '以上である。'])
        self.assertIn('[警告]', msg_unclosed)
        md_rule = next(r for r in res['rule_results'] if r['id'] == 'markdown_syntax')
        self.assertEqual(len(md_rule['hits']), 2)

    def test_diff_json_reports_numeric_and_doi_deltas(self):
        with tempfile.TemporaryDirectory() as td:
            old_p = self._write(td, 'Hb 8.4 g/dL であった。\ndoi:10.1000/abc.1\n', 'old.txt')
            new_p = self._write(td, 'Hb 9.2 g/dL であった。\ndoi:10.1000/abc.2\n', 'new.txt')
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                check_docx.cmd_diff(check_docx.build_parser().parse_args(['diff', old_p, new_p, '--json']))
            payload = json.loads(buf.getvalue())
        self.assertEqual(payload['changed_block_count'], 1)
        self.assertEqual(payload['blocks_with_numeric_delta'], 1)
        self.assertEqual(payload['blocks_with_doi_delta'], 1)
        blk = payload['changed_blocks'][0]
        self.assertIn('8.4 g/dL', blk['numeric_deltas']['removed'])
        self.assertIn('9.2 g/dL', blk['numeric_deltas']['added'])
        self.assertIn('10.1000/abc.1', blk['doi_deltas']['removed'])
        self.assertIn('10.1000/abc.2', blk['doi_deltas']['added'])

    def test_redline_scrub_file_removes_pii_from_tracked_changes_and_detects_leftovers(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'orig.docx'
            dst_ok = Path(td) / 'out_ok.docx'
            dst_ng = Path(td) / 'out_ng.docx'
            rev_ok = Path(td) / 'rev_ok.txt'
            rev_ng = Path(td) / 'rev_ng.txt'
            scrub_json = Path(td) / 'scrub.json'

            make_docx(
                src,
                f'<?xml version="1.0" encoding="UTF-8"?><w:document {DOC_NS}><w:body>'
                '<w:p><w:r><w:t>架空中央病院で73才の患者を診察した。</w:t></w:r></w:p>'
                '</w:body></w:document>',
            )
            scrub_json.write_text(json.dumps({'scrub_terms': ['架空中央病院']}, ensure_ascii=False), encoding='utf-8')
            rev_ok.write_text('[0] 他院で73歳の患者を診察した。\n', encoding='utf-8')
            rev_ng.write_text('[0] 架空中央病院で73歳の患者を診察した。\n', encoding='utf-8')

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                check_docx.cmd_redline(check_docx.build_parser().parse_args([
                    'redline', str(src), str(rev_ok), str(dst_ok), '--scrub-file', str(scrub_json)
                ]))
            self.assertEqual(check_docx.find_scrub_leftovers(str(dst_ok), ['架空中央病院']), [])

            with contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    check_docx.cmd_redline(check_docx.build_parser().parse_args([
                        'redline', str(src), str(rev_ng), str(dst_ng), '--scrub-file', str(scrub_json)
                    ]))
            self.assertEqual(cm.exception.code, 1)


class TestMedicalTerminologyAndRenamedDiseases(unittest.TestCase):
    """医学用語の誤変換・カルテ俗語・用字・16領域の改称病名・混在統一の陽性/陰性回帰テスト。"""

    def _hits(self, rule_id: str, text: str) -> list:
        rule = next(r for r in check_docx.LINT_RULES if r[0] == rule_id)
        return [m.group(0) for m in check_docx.iter_rule_hits(rule, text)]

    def test_medical_ime_typos_and_exclusions(self):
        # 陽性: 確実な IME 誤変換
        self.assertEqual(
            self._hits('typo_medical_ime', '既応歴あり。擬陰性・擬陽性、腫張、穿口、血種、浮種、瀕回を認めた。'),
            ['既応', '擬陰性', '擬陽性', '腫張', '穿口', '血種', '浮種', '瀕回'],
        )
        self.assertEqual(
            self._hits('typo_taisho_control', '症例対象研究でプラセボ対象群と対象群を比較した。'),
            ['症例対象研究', 'プラセボ対象', '対象群'],
        )
        self.assertEqual(
            self._hits('typo_yui_stat', '両群間に優位差があり、統計学的に優位かつ優位に高値であった。'),
            ['優位差', '統計学的に優位', '優位に高'],
        )
        self.assertEqual(self._hits('cand_shiko_try', '生検を試行し、その後手術を試行した。'), ['生検を試行', '手術を試行'])

        # 陰性: 正当な用法は誤検知しない
        self.assertEqual(self._hits('typo_medical_ime', '既往歴あり。偽陰性・偽陽性、腫脹、穿孔、血腫、浮腫、頻回。'), [])
        self.assertEqual(self._hits('typo_taisho_control', '調査対象および解析対象群、研究対象群、スクリーニング対象群とした。'), [])
        self.assertEqual(self._hits('typo_yui_stat', '両群間に有意差があり、治療戦略上優位に立つと考えられた。'), [])
        self.assertEqual(self._hits('cand_shiko_try', '生検を施行し、試行錯誤のうえ手順を整えた。'), [])

    def test_clinical_slang_seishoku_and_antibiotic_with_exclusions(self):
        # 陽性: 病棟・カルテ俗語
        self.assertEqual(
            self._hits('chart_slang_clinical',
                       '血ガスとAガスを測定し、サチュ低下・バイタル不安定のためルート確保とワンショット投与後にムンテラを行い、オペ室へ搬送した。'),
            ['血ガス', 'Aガス', 'サチュ', 'バイタル', 'ルート確保', 'ワンショット', 'ムンテラ', 'オペ'],
        )
        self.assertEqual(
            self._hits('chart_slang_clinical', '胃カメラと大腸カメラ、マーゲン挿入、デクビ形成、タキる、ステる、エント予定。'),
            ['胃カメラ', '大腸カメラ', 'マーゲン', 'デクビ', 'タキる', 'ステる', 'エント'],
        )
        self.assertEqual(self._hits('chart_slang_seishoku', '生食 500 mL を点滴静注した。'), ['生食'])
        self.assertEqual(self._hits('antibiotic_word', '入院後に抗生剤を開始した。'), ['抗生剤'])

        # 陰性: 正当な語・食品の生食・直接引用は除外
        self.assertEqual(
            self._hits('chart_slang_clinical',
                       'バイタルサインは安定していた。オペレーターが投与ルートを確認し、エントリー基準とエントロピーを解析した。ステロイドを開始した。'),
            [],
        )
        self.assertEqual(self._hits('chart_slang_clinical', '患者は「胃カメラを飲んだ」「オペが怖い」と述べた。'), [])
        self.assertEqual(self._hits('chart_slang', '患者は「呼吸苦と鼻水がつらい」と訴えた。'), [])
        self.assertEqual(
            self._hits('chart_slang_seishoku', '鶏肉の生食、魚介類の生食後、生食用カキ、生食歴あり、生食による感染。'),
            [],
        )
        self.assertEqual(self._hits('antibiotic_word', '抗菌薬を開始した。患者は「抗生剤を飲んだ」と述べた。'), [])

    def test_kanji_medical_typos_and_shinshutsu(self):
        self.assertEqual(self._hits('kanji_medical_typo', '心筋硬塞、偏平上皮癌、褥創を認めた。'), ['硬塞', '偏平', '褥創'])
        self.assertEqual(self._hits('kanji_medical_typo', '心筋梗塞、扁平上皮癌、褥瘡を認めた。'), [])
        self.assertEqual(self._hits('cand_shinshutsu', '創部から浸出液を認めた。'), ['浸出液'])
        self.assertEqual(self._hits('cand_shinshutsu', '創部から滲出液を認めた。'), [])

    def test_outdated_renamed_terms_across_major_and_minor_specialties(self):
        # 膠原病・血管炎
        self.assertEqual(
            self._hits('outdated_rheum_vasc',
                       'シェーグレン症候群、関節症性乾癬、Wegener肉芽腫症、Churg-Strauss症候群、Henoch-Schönlein紫斑病、側頭動脈炎。'),
            ['シェーグレン症候群', '関節症性乾癬', 'Wegener肉芽腫症', 'Churg-Strauss症候群', 'Henoch-Schönlein紫斑病', '側頭動脈炎'],
        )
        self.assertEqual(self._hits('outdated_rheum_vasc', 'シェーグレン病、乾癬性関節炎、成人Still病、多発血管炎性肉芽腫症。'), [])

        # 肝・消化器・血液・腎・代謝
        self.assertEqual(
            self._hits('outdated_gi_heme_metab',
                       'NAFLD、NASH、原発性胆汁性肝硬変、SSA/P、特発性血小板減少性紫斑病、骨髄異形成症候群、糖尿病性腎臓病、急性腎不全。'),
            ['NAFLD', 'NASH', '原発性胆汁性肝硬変', 'SSA/P', '特発性血小板減少性紫斑病', '骨髄異形成症候群', '糖尿病性腎臓病', '急性腎不全'],
        )
        # 皮膚科 PIH（炎症後色素沈着）等での誤爆がないこと
        self.assertEqual(self._hits('outdated_gi_heme_metab', 'MASLD、MASH、免疫性血小板減少症、骨髄異形成腫瘍、PIH（炎症後色素沈着）。'), [])

        # 感染症・微生物
        self.assertEqual(
            self._hits('outdated_infection',
                       'サル痘、非定型抗酸菌症、カリニ肺炎、Clostridium difficile、Propionibacterium acnes、Candida glabrata。'),
            ['サル痘', '非定型抗酸菌', 'カリニ肺炎', 'Clostridium difficile', 'Propionibacterium acnes', 'Candida glabrata'],
        )
        self.assertEqual(self._hits('outdated_infection', 'エムポックス、非結核性抗酸菌症、Clostridioides difficile、Cutibacterium acnes。'), [])

        # 脳神経・精神科
        self.assertEqual(
            self._hits('outdated_neuro_psych',
                       '退形成性星細胞腫、複雑部分発作、オリーブ橋小脳萎縮症、双極性障害、神経性食思不振症。'),
            ['退形成性星細胞腫', '複雑部分発作', 'オリーブ橋小脳萎縮症', '双極性障害', '神経性食思不振症'],
        )
        # 症状語「食思不振」自体は誤検知しない
        self.assertEqual(self._hits('outdated_neuro_psych', '食思不振を主訴に来院した。焦点意識減損発作、多系統萎縮症、双極症、神経性やせ症。'), [])

        # 呼吸器・循環器・救急
        self.assertEqual(
            self._hits('outdated_resp_cardio',
                       '慢性過敏性肺炎、BOOP、細気管支肺胞上皮癌、解離性大動脈瘤、慢性心房細動、重症敗血症。'),
            ['慢性過敏性肺炎', 'BOOP', '細気管支肺胞上皮癌', '解離性大動脈瘤', '慢性心房細動', '重症敗血症'],
        )
        self.assertEqual(self._hits('outdated_resp_cardio', '線維性過敏性肺炎、器質化肺炎、大動脈解離、持続性心房細動、敗血症性ショック。'), [])

        # マイナー・専門科（産婦・泌尿・眼・耳鼻・皮膚形成・整形・小児・口腔・麻酔・放射線）
        self.assertEqual(
            self._hits('outdated_minor_specialties',
                       '子宮外妊娠、胎児仮死、移行上皮癌、副睾丸炎、糖尿病性網膜症、扁桃腺、いちご状血管腫、先天性股関節脱臼、West症候群、未熟児、BRONJ、造影剤腎症。'),
            ['子宮外妊娠', '胎児仮死', '移行上皮癌', '副睾丸炎', '糖尿病性網膜症', '扁桃腺', 'いちご状血管腫', '先天性股関節脱臼', 'West症候群', '未熟児', 'BRONJ', '造影剤腎症'],
        )
        # 「未熟児網膜症」は現行名称のため除外される
        self.assertEqual(
            self._hits('outdated_minor_specialties',
                       '異所性妊娠、尿路上皮癌、精巣上体炎、糖尿病網膜症、口蓋扁桃、乳児血管腫、発育性股関節形成不全、未熟児網膜症、MRONJ。'),
            [],
        )

        # 遺伝学
        self.assertEqual(self._hits('outdated_genetics', '常染色体優性遺伝および劣性遺伝を示す。'), ['優性遺伝', '劣性遺伝'])
        self.assertEqual(self._hits('outdated_genetics', '常染色体顕性遺伝および潜性遺伝を示す。'), [])

    def test_outdated_terms_in_reference_list_are_skipped(self):
        text = '\n'.join([
            '要旨',
            'シェーグレン病の1例を報告する。',
            '文献',
            '1. Sato I. Clinical features of シェーグレン症候群 and NAFLD. J Med. 2010;1:1-5.',
            '2. Tanaka H. Case of Clostridium difficile and 子宮外妊娠. J Med. 2012;2:6-9.',
        ])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'refs_only_outdated.txt'
            p.write_text(text, encoding='utf-8')
            res = check_docx.run_lint_analysis(str(p))
        outdated_hits = [r for r in res['rule_results'] if r['id'].startswith('outdated_') and r['hits']]
        self.assertEqual(outdated_hits, [])

    def test_new_mix_groups_detect_only_when_mixed(self):
        mixed_text = (
            '鼠径部と鼠蹊部。前十字靱帯と靭帯。胆嚢と胆囊。'
            '痙攣とけいれん。嚥下とえん下。壊死とえ死。'
            'リハビリテーションとリハビリを行った。'
        )
        consistent_text = (
            '鼠径部。前十字靱帯。胆嚢。痙攣。嚥下。壊死。リハビリテーションを行った。'
        )
        with tempfile.TemporaryDirectory() as td:
            p_mix = Path(td) / 'mix.txt'
            p_ok = Path(td) / 'ok.txt'
            p_mix.write_text(mixed_text, encoding='utf-8')
            p_ok.write_text(consistent_text, encoding='utf-8')
            res_mix = check_docx.run_lint_analysis(str(p_mix))
            res_ok = check_docx.run_lint_analysis(str(p_ok))

        mix_ids = {m['id'] for m in res_mix['mix_results'] if m['mixed']}
        expected = {'mix_sokei', 'mix_jintai', 'mix_nou', 'mix_keiren', 'mix_enge', 'mix_eshi', 'mix_rehab'}
        self.assertTrue(expected.issubset(mix_ids), mix_ids)
        self.assertEqual([m['id'] for m in res_ok['mix_results'] if m['mixed']], [])


class TestEnglishManuscriptSupport(unittest.TestCase):
    """英文医学論文対応（語数上限判定・米英スペル混在・英語AI語彙・英語改称病名）の回帰テスト。"""

    def _hits(self, rule_id: str, text: str) -> list:
        rule = next(r for r in check_docx.LINT_RULES if r[0] == rule_id)
        return [m.group(0) for m in check_docx.iter_rule_hits(rule, text)]

    def test_limits_word_count_mode_for_english_manuscript(self):
        en_text = '\n'.join([
            '# Title',
            'A fictional case report',
            '## Abstract',
            "A 65-year-old woman with Sjögren's disease presented with Hb 12.4 g/dL.",
            '## Case Presentation',
            'CT showed a lesion in Figure 1 [1]. Treatment improved symptoms.',
            '## References',
            '1. Sato I. Fictional report. J Med. 2024;1:1-5.',
            '## Competing interests',
            'The authors declare no competing interests.',
        ])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'en.md'
            p.write_text(en_text, encoding='utf-8')
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                check_docx.cmd_limits(check_docx.build_parser().parse_args([
                    'limits', str(p), '--count', 'words',
                    '--abstract-max', '20', '--main-max', '20', '--refs-max', '5', '--figures-max', '2', '--json',
                ]))
            payload = json.loads(buf.getvalue())
            # 語数超過時に --strict が終了コード 1 を返す
            with contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    check_docx.cmd_limits(check_docx.build_parser().parse_args([
                        'limits', str(p), '--count', 'words', '--abstract-max', '5', '--strict',
                    ]))
        self.assertEqual(cm.exception.code, 1)
        self.assertEqual(payload['violations'], 0)
        m = payload['measured']
        self.assertTrue(m['abstract_confident'])
        # "A 65-year-old woman with Sjögren's disease presented with Hb 12.4 g/dL." -> 11 words
        self.assertEqual(m['abstract_chars'], 11)
        self.assertEqual(m['abstract_english_words'], 11)
        self.assertEqual(m['references'], 1)
        self.assertGreater(m['after_refs_chars'], 0)
        self.assertEqual(payload['checks'][0]['unit'], '語')

    def test_english_us_uk_spelling_mix_and_consistency(self):
        with tempfile.TemporaryDirectory() as td:
            p_mix = Path(td) / 'mix.txt'
            p_us = Path(td) / 'us.txt'
            p_uk = Path(td) / 'uk.txt'
            p_mix.write_text('The patient had a gastric tumor and severe anaemia with oedema.', encoding='utf-8')
            p_us.write_text('The patient had a gastric tumor, anemia, edema, and normal hemoglobin.', encoding='utf-8')
            p_uk.write_text('The patient had a gastric tumour, anaemia, oedema, and normal haemoglobin.', encoding='utf-8')
            res_mix = check_docx.run_lint_analysis(str(p_mix), lang='en')
            res_us = check_docx.run_lint_analysis(str(p_us), lang='en')
            res_uk = check_docx.run_lint_analysis(str(p_uk), lang='en')
            # 既定の和文モード(--lang ja)では英語専用スペル混在チェックを実行しない
            res_ja = check_docx.run_lint_analysis(str(p_mix), lang='ja')

        self.assertIn('mix_en_us_uk', [m['id'] for m in res_mix['mix_results'] if m['mixed']])
        self.assertNotIn('mix_en_us_uk', [m['id'] for m in res_us['mix_results'] if m['mixed']])
        self.assertNotIn('mix_en_us_uk', [m['id'] for m in res_uk['mix_results'] if m['mixed']])
        self.assertNotIn('mix_en_us_uk', [m['id'] for m in res_ja['mix_results']])

    def test_lang_isolation_between_ja_and_en(self):
        # 英語専用の誤爆候補(tumor+anaemia, delve, Sjögren's syndrome)と和文専用の誤り(70才, 熱発)を両方含むファイル
        mixed = "70才で熱発あり。This pivotal study delves into Sjögren's syndrome with tumor and anaemia."
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'both.txt'
            p.write_text(mixed, encoding='utf-8')
            res_ja = check_docx.run_lint_analysis(str(p), lang='ja')
            res_en = check_docx.run_lint_analysis(str(p), lang='en')

        ja_rule_ids = {r['id'] for r in res_ja['rule_results']}
        en_rule_ids = {r['id'] for r in res_en['rule_results']}
        ja_hit_ids = {r['id'] for r in res_ja['rule_results'] if r['hits']}
        en_hit_ids = {r['id'] for r in res_en['rule_results'] if r['hits']}

        # 和文モード: 和文ルールのみ反応し、英語専用ルールは検査対象にすら入らない
        self.assertIn('age_sai', ja_hit_ids)
        self.assertIn('chart_slang', ja_hit_ids)
        self.assertNotIn('cand_en_ai_vocab', ja_rule_ids)
        self.assertNotIn('outdated_en_terms', ja_rule_ids)

        # 英文モード: 英語ルールのみ反応し、和文専用ルールは検査対象にすら入らない
        self.assertIn('cand_en_ai_vocab', en_hit_ids)
        self.assertIn('outdated_en_terms', en_hit_ids)
        self.assertNotIn('age_sai', en_rule_ids)
        self.assertNotIn('chart_slang', en_rule_ids)

    def test_english_ai_vocab_and_outdated_terms_skip_references(self):
        # 英語 AI 過剰語彙
        self.assertEqual(
            self._hits('cand_en_ai_vocab',
                       'This pivotal study delves into intricate pathways and sheds light on a multifaceted tapestry.'),
            ['pivotal', 'delves', 'intricate', 'sheds light on', 'multifaceted', 'tapestry'],
        )
        self.assertEqual(
            self._hits('cand_en_ai_vocab',
                       'This retrospective study examined clinical outcomes and showed lower mortality.'),
            [],
        )

        # 英語改称病名（本文では検出し、最新名称では非検出、References 内は自動スキップ）
        self.assertEqual(
            self._hits('outdated_en_terms',
                       "Sjögren's syndrome, non-alcoholic fatty liver disease, idiopathic thrombocytopenic purpura, "
                       'severe sepsis, transitional cell carcinoma, fetal distress, contrast-induced nephropathy.'),
            ["Sjögren's syndrome", 'non-alcoholic fatty liver disease', 'idiopathic thrombocytopenic purpura',
             'severe sepsis', 'transitional cell carcinoma', 'fetal distress', 'contrast-induced nephropathy'],
        )
        self.assertEqual(
            self._hits('outdated_en_terms',
                       "Sjögren's disease, MASLD, immune thrombocytopenia, urothelial carcinoma, non-reassuring fetal status."),
            [],
        )
        en_refs_only = '\n'.join([
            'Abstract',
            "A 60-year-old woman with Sjögren's disease was admitted.",
            'References',
            "1. Sato I. Clinical features of Sjögren's syndrome and non-alcoholic fatty liver disease. J Med. 2010;1:1-5.",
        ])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'en_refs.txt'
            p.write_text(en_refs_only, encoding='utf-8')
            res = check_docx.run_lint_analysis(str(p), lang='en')
        self.assertEqual([r for r in res['rule_results'] if r['id'] == 'outdated_en_terms' and r['hits']], [])


class TestRedlineReadability(unittest.TestCase):
    """変更履歴は著者が読める単位で入り、修正の理由は Word のコメントとして付く。"""

    def _redline(self, doc_xml, revised, notes=None, extra_args=(), extra_parts=None):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        src, dst, rev = Path(td.name) / 'in.docx', Path(td.name) / 'out.docx', Path(td.name) / 'rev.txt'
        make_docx(src, doc_xml, extra_parts)
        rev.write_text(revised, encoding='utf-8')
        argv = ['redline', str(src), str(rev), str(dst), *extra_args]
        if notes is not None:
            note_path = Path(td.name) / 'notes.txt'
            note_path.write_text(notes, encoding='utf-8')
            argv += ['--notes', str(note_path)]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            check_docx.cmd_redline(check_docx.build_parser().parse_args(argv))
        with zipfile.ZipFile(dst) as z:
            parts = {n: z.read(n).decode('utf-8') for n in z.namelist()}
        root = check_docx.ET.fromstring(parts['word/document.xml'].encode('utf-8'))
        return buf.getvalue(), parts, list(root.iter(f'{check_docx.W}p'))

    @staticmethod
    def _marks(p):
        W = check_docx.W
        dels = [''.join(t.text or '' for t in d.iter(f'{W}delText')) for d in p.iter(f'{W}del')]
        ins = [''.join(t.text or '' for t in i.iter(f'{W}t')) for i in p.iter(f'{W}ins')]
        return dels, ins

    def test_changes_are_marked_by_word_not_by_character(self):
        doc = f'''<?xml version="1.0" encoding="UTF-8"?><w:document {DOC_NS}><w:body>
          <w:p><w:r><w:t>接触皮膚炎様の反応である可能性が考えられている。夏季には著名に増悪した。</w:t></w:r></w:p>
        </w:body></w:document>'''
        _, _, ps = self._redline(doc, '[0] 接触皮膚炎様の反応である可能性が指摘されている。夏季には著明に増悪した。\n')
        dels, ins = self._marks(ps[0])
        # 文字単位だと「考えら→指摘さ」「名→明」になり、語の途中で切れて読めない
        self.assertEqual(dels, ['考えられている', '著名'])
        self.assertEqual(ins, ['指摘されている', '著明'])

    def test_heavily_rewritten_sentence_is_replaced_as_a_whole_and_keeps_superscript(self):
        doc = f'''<?xml version="1.0" encoding="UTF-8"?><w:document {DOC_NS}><w:body>
          <w:p>
            <w:r><w:t>本例は稀である。入院後に抗菌薬を開始したところ速やかに解熱が得られたと報告されている</w:t></w:r>
            <w:r><w:rPr><w:vertAlign w:val="superscript"/></w:rPr><w:t>1)</w:t></w:r>
            <w:r><w:t>。退院した。</w:t></w:r>
          </w:p>
        </w:body></w:document>'''
        new = '本例は稀である。抗菌薬の開始後、第3病日に解熱したとの報告がある1)。退院した。'
        _, _, ps = self._redline(doc, f'[0] {new}\n')
        dels, ins = self._marks(ps[0])
        # 直した文だけが、文のまとまりで「削除＋挿入」になる(前後の文は変更なし)
        self.assertEqual(dels, ['入院後に抗菌薬を開始したところ速やかに解熱が得られたと報告されている1)。'])
        self.assertEqual(ins, ['抗菌薬の開始後、第3病日に解熱したとの報告がある1)。'])
        self.assertEqual(check_docx.paragraph_plain(ps[0]), new)
        # 挿入した文の中でも、引用番号の上付きは保たれる
        W = check_docx.W
        sup = [''.join(t.text or '' for t in r.iter(f'{W}t')) for r in ps[0].iter(f'{W}r')
               if r.find(f'{W}rPr/{W}vertAlign') is not None and r.find(f'{W}t') is not None]
        self.assertEqual(sup, ['1)'])

    def test_single_small_fixes_in_a_long_sentence_stay_small(self):
        doc = f'''<?xml version="1.0" encoding="UTF-8"?><w:document {DOC_NS}><w:body>
          <w:p><w:r><w:t>患者は60才の男性で、WBC 9,800/μL、CRP 2.0 mg/dl、AST 28 U/L であり、熱発はなかった。</w:t></w:r></w:p>
        </w:body></w:document>'''
        _, _, ps = self._redline(doc, '[0] 患者は60歳の男性で、WBC 9,800/μL、CRP 2.0 mg/dL、AST 28 U/L であり、発熱はなかった。\n')
        dels, ins = self._marks(ps[0])
        self.assertEqual(dels, ['才', 'dl', '熱発'])
        self.assertEqual(ins, ['歳', 'dL', '発熱'])

    def test_notes_become_word_comments_anchored_to_the_change(self):
        doc = f'''<?xml version="1.0" encoding="UTF-8"?><w:document {DOC_NS}><w:body>
          <w:p><w:r><w:t>患者は50才の男性。熱発で受診した。</w:t></w:r></w:p>
          <w:p><w:r><w:t>第10病日に退院した。</w:t></w:r></w:p>
        </w:body></w:document>'''
        ct = ('<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
              '<Default Extension="xml" ContentType="application/xml"/></Types>')
        notes = ('[0] 【修正1】50才 → 50歳（用字の誤り）\n'
                 '[0] 【修正2】熱発 → 発熱（カルテ俗語）\n'
                 '[1] 【質問1】要旨は第12病日です。どちらが正しいですか。\n')
        out, parts, ps = self._redline(doc, '[0] 患者は50歳の男性。発熱で受診した。\n', notes,
                                       extra_parts={'[Content_Types].xml': ct})
        self.assertIn('コメント(修正の理由・著者への確認)を書き込みました: 3 件', out)
        W = check_docx.W
        comments = check_docx.ET.fromstring(parts['word/comments.xml'].encode('utf-8'))
        texts = {c.get(f'{W}id'): ''.join(t.text or '' for t in c.iter(f'{W}t')) for c in comments}
        self.assertEqual(sorted(texts.values()), ['【修正1】50才 → 50歳（用字の誤り）', '【修正2】熱発 → 発熱（カルテ俗語）',
                                                  '【質問1】要旨は第12病日です。どちらが正しいですか。'])
        # コメントの範囲・参照が本文にあり、comments.xml が文書につながっている
        for cid in texts:
            for tag in ('commentRangeStart', 'commentRangeEnd', 'commentReference'):
                self.assertEqual(sum(1 for p in ps for e in p.iter(f'{W}{tag}') if e.get(f'{W}id') == cid), 1)
        self.assertIn(check_docx.COMMENTS_REL_TYPE, parts['word/_rels/document.xml.rels'])
        self.assertIn('/word/comments.xml', parts['[Content_Types].xml'])

        def scope(p, cid):
            # コメントの範囲に入っている変更(削除・挿入)の文字
            inside, got = False, []
            for child in p:
                if child.tag == f'{W}commentRangeStart' and child.get(f'{W}id') == cid:
                    inside = True
                elif child.tag == f'{W}commentRangeEnd' and child.get(f'{W}id') == cid:
                    inside = False
                elif inside:
                    got.append(''.join((t.text or '') for t in child.iter() if t.tag in (f'{W}t', f'{W}delText')))
            return ''.join(got)

        by_text = {v: k for k, v in texts.items()}
        self.assertEqual(scope(ps[0], by_text['【修正1】50才 → 50歳（用字の誤り）']), '才歳')
        self.assertEqual(scope(ps[0], by_text['【修正2】熱発 → 発熱（カルテ俗語）']), '熱発発熱')
        # 変更のない段落への質問は段落全体に付き、本文は変わらない
        self.assertEqual(scope(ps[1], by_text['【質問1】要旨は第12病日です。どちらが正しいですか。']), '第10病日に退院した。')
        self.assertEqual(check_docx.paragraph_plain(ps[1]), '第10病日に退院した。')
        self.assertEqual(check_docx.paragraph_rejected_text(ps[0]), '患者は50才の男性。熱発で受診した。')

    def test_comment_text_never_carries_scrubbed_names_or_dates(self):
        doc = f'''<?xml version="1.0" encoding="UTF-8"?><w:document {DOC_NS}><w:body>
          <w:p><w:r><w:t>2022年2月14日、山田太郎は港南中央病院から紹介された。</w:t></w:r></w:p>
        </w:body></w:document>'''
        notes = '[0] 【修正1】2022年2月14日、山田太郎は港南中央病院から紹介 → 2022年2月、患者は近医から紹介（個人情報を伏せた）\n'
        out, parts, _ = self._redline(doc, '[0] 2022年2月、患者は近医から紹介された。\n', notes,
                                      extra_args=['--scrub', '山田太郎', '--scrub', '港南中央病院'])
        whole = ''.join(parts.values())
        for word in ('山田太郎', '港南中央病院', '14日'):
            self.assertNotIn(word, whole)
        self.assertIn(check_docx.PII_MASK, parts['word/comments.xml'])
        self.assertIn('--scrub で渡した語は、書き出したファイルに残っていません', out)

    def test_existing_comments_are_kept_and_ids_do_not_collide(self):
        W_NS = check_docx.W_NS
        doc = f'''<?xml version="1.0" encoding="UTF-8"?><w:document {DOC_NS}><w:body>
          <w:p><w:commentRangeStart w:id="7"/><w:r><w:t>共著者のコメントがある段落。</w:t></w:r><w:commentRangeEnd w:id="7"/><w:r><w:commentReference w:id="7"/></w:r></w:p>
          <w:p><w:r><w:t>患者は50才の男性。</w:t></w:r></w:p>
        </w:body></w:document>'''
        existing = (f'<?xml version="1.0" encoding="UTF-8"?><w:comments xmlns:w="{W_NS}">'
                    '<w:comment w:id="7" w:author="共著者"><w:p><w:r><w:t>要確認</w:t></w:r></w:p></w:comment></w:comments>')
        rels = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f'<Relationship Id="rId1" Type="{check_docx.COMMENTS_REL_TYPE}" Target="comments.xml"/></Relationships>')
        _, parts, _ = self._redline(doc, '[1] 患者は50歳の男性。\n', '[1] 50才 → 50歳（用字の誤り）\n',
                                    extra_parts={'word/comments.xml': existing, 'word/_rels/document.xml.rels': rels})
        comments = check_docx.ET.fromstring(parts['word/comments.xml'].encode('utf-8'))
        ids = [c.get(f'{check_docx.W}id') for c in comments]
        self.assertEqual(len(ids), 2)
        self.assertEqual(len(set(ids)), 2)
        self.assertIn('7', ids)
        self.assertEqual(parts['word/_rels/document.xml.rels'].count(check_docx.COMMENTS_REL_TYPE), 1)

    def test_comments_point_at_the_quoted_phrase_not_the_whole_paragraph(self):
        doc = f'''<?xml version="1.0" encoding="UTF-8"?><w:document {DOC_NS}><w:body>
          <w:p><w:r><w:t>入院後経過：抗菌薬を開始し第5病日に解熱、</w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>第12病日に退院</w:t></w:r><w:r><w:t>した。その後の外来でも再燃を認めていない。</w:t></w:r></w:p>
          <w:p><w:r><w:t>現病歴：2023年5月12日、港南中央病院を受診し当科へ紹介された。</w:t></w:r></w:p>
        </w:body></w:document>'''
        notes = ('[0] 【質問1】要旨は第10病日、ここは「第12病日」です。どちらが正しいですか。\n'
                 '[0] 【質問2】外来での観察期間を追記できますか。\n'
                 '[1] 【修正1】受診日の日と施設名を伏せ、「2023年5月、近医」とした（個人情報の保護）\n')
        _, parts, ps = self._redline(doc, '[1] 現病歴：2023年5月、近医を受診し当科へ紹介された。\n', notes,
                                     extra_args=['--scrub', '港南中央病院'])
        W = check_docx.W
        comments = check_docx.ET.fromstring(parts['word/comments.xml'].encode('utf-8'))
        ids = {''.join(t.text or '' for t in c.iter(f'{W}t'))[:5]: c.get(f'{W}id') for c in comments}

        def scope(p, cid):
            inside, got = False, []
            for child in p:
                if child.tag == f'{W}commentRangeStart' and child.get(f'{W}id') == cid:
                    inside = True
                elif child.tag == f'{W}commentRangeEnd' and child.get(f'{W}id') == cid:
                    inside = False
                elif inside:
                    got.append(''.join((t.text or '') for t in child.iter(f'{W}t')))
            return ''.join(got)

        # 引用した語句だけに付く(ランの途中でも分けて付け、太字などの書式は保つ)
        self.assertEqual(scope(ps[0], ids['【質問1】']), '第12病日')
        self.assertIsNotNone(ps[0].find(f'{W}r/{W}rPr/{W}b'))
        # 場所を特定できないコメントは、段落全体ではなく冒頭の見出し語に付く
        self.assertEqual(scope(ps[0], ids['【質問2】']), '入院後経過：')
        # 変更履歴に残さない個人情報の置き換えは、置き換えた後の語句に付く
        self.assertEqual(scope(ps[1], ids['【修正1】']), '2023年5月、近医')
        # 本文は変わらない
        self.assertEqual(check_docx.paragraph_plain(ps[0]),
                         '入院後経過：抗菌薬を開始し第5病日に解熱、第12病日に退院した。その後の外来でも再燃を認めていない。')
        self.assertEqual(check_docx.paragraph_plain(ps[1]), '現病歴：2023年5月、近医を受診し当科へ紹介された。')
        self.assertNotIn('港南中央病院', ''.join(parts.values()))

    def test_diff_keeps_shared_verb_endings_and_kanji_out_of_the_change(self):
        def show(a, b):
            out = []
            for tag, i1, i2, j1, j2 in check_docx.diff_plan(a, b)[0]:
                if tag == 'equal':
                    out.append(a[i1:i2])
                else:
                    out.append((f'[-{a[i1:i2]}-]' if i2 > i1 else '') + (f'{{+{b[j1:j2]}+}}' if j2 > j1 else ''))
            return ''.join(out)

        # 長い文を分けたとき、共通する活用語尾は変更に含めない(「替えたがえた。」のような表示にしない)
        self.assertEqual(show('内服に切り替えたが第6病日に低下した。', '内服に切り替えた。しかし、第6病日に低下した。'),
                         '内服に切り替えた[-が-]{+。しかし、+}第6病日に低下した。')
        self.assertEqual(show('中止しファモチジンに変更した。', '中止してファモチジンに変更した。'), '中止し{+て+}ファモチジンに変更した。')
        # 語の途中では切らない(「であ|り」「されてい|る」のようにしない)
        self.assertEqual(show('否定的であり、下痢もなかった。', '否定的であった。下痢もなかった。'), '否定的[-であり、-]{+であった。+}下痢もなかった。')
        self.assertEqual(show('治療されている。', '治療されていた。'), '治療[-されている-]{+されていた+}。')
        # 語幹ごと変わる語は、語のまとまりで示す
        self.assertEqual(show('可能性が考えられている。', '可能性が指摘されている。'), '可能性が[-考えられている-]{+指摘されている+}。')
        self.assertEqual(show('夏季には著名に増悪した。', '夏季には著明に増悪した。'), '夏季には[-著名-]{+著明+}に増悪した。')
        # 漢字が続く箇所では、変わっていない後ろの語を巻き込まない
        self.assertEqual(show('50才男性。既応歴なし。', '50歳男性。既往歴なし。'), '50[-才-]{+歳+}男性。[-既応-]{+既往+}歴なし。')


class TestDocxWithFiguresStaysOpenable(unittest.TestCase):
    """図を含む原稿を書き出しても、Word で開ける XML のままであること。

    Word は図の名前空間(a・pic・a14)を図の要素の中で宣言する。書き出しのときにその宣言を落とすと、
    本文の検算は通るのに Word では開けないファイルになる。
    """

    FIG_DOC = f'''<?xml version="1.0" encoding="UTF-8"?>
    <w:document {DOC_NS} xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
        xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml" mc:Ignorable="w14">
      <w:body>
        <w:p><w:r><w:rPr><w:color w:val="FF0000"/><w:u w:val="single"/></w:rPr><w:t>症例は50才、男性。</w:t></w:r></w:p>
        <w:p><w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">
          <wp:extent cx="100" cy="100"/><wp:docPr id="1" name="図 1"/>
          <a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
            <a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">
              <pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">
                <pic:nvPicPr><pic:cNvPr id="1" name="fig1.png"/><pic:cNvPicPr/></pic:nvPicPr>
                <pic:blipFill><a:blip r:embed="rId4"><a:extLst><a:ext uri="{{28A0092B-C50C-407E-A947-70E740481C1C}}">
                  <a14:useLocalDpi xmlns:a14="http://schemas.microsoft.com/office/drawing/2010/main" val="0"/>
                </a:ext></a:extLst></a:blip><a:stretch><a:fillRect/></a:stretch></pic:blipFill>
                <pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="100" cy="100"/></a:xfrm></pic:spPr>
              </pic:pic>
            </a:graphicData>
          </a:graphic>
        </wp:inline></w:drawing></w:r></w:p>
        <w:p><w:r><w:t>第10病日に退院した。</w:t></w:r></w:p>
      </w:body>
    </w:document>'''

    def _check_output(self, dst):
        with zipfile.ZipFile(dst) as z:
            xml = z.read('word/document.xml').decode('utf-8')
        root = check_docx.ET.fromstring(xml.encode('utf-8'))  # 未宣言の接頭辞があればここで ParseError になる
        a_ns = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
        pic_ns = '{http://schemas.openxmlformats.org/drawingml/2006/picture}'
        a14_ns = '{http://schemas.microsoft.com/office/drawing/2010/main}'
        self.assertEqual(len(list(root.iter(f'{a_ns}blip'))), 1)
        self.assertEqual(len(list(root.iter(f'{pic_ns}pic'))), 1)
        self.assertEqual(len(list(root.iter(f'{a14_ns}useLocalDpi'))), 1)
        # Word が必要とする元のルートの宣言も残っている
        self.assertIn('mc:Ignorable="w14"', xml)
        self.assertIn('xmlns:w14=', xml)
        return root

    def test_redline_keeps_figure_namespaces(self):
        with tempfile.TemporaryDirectory() as td:
            src, dst, rev, notes = (Path(td) / n for n in ('in.docx', 'out.docx', 'rev.txt', 'notes.txt'))
            make_docx(src, self.FIG_DOC)
            rev.write_text('[0] 症例は50歳、男性。\n', encoding='utf-8')
            notes.write_text('[0] 50才 → 50歳（用字の誤り）\n', encoding='utf-8')
            with contextlib.redirect_stdout(io.StringIO()):
                check_docx.cmd_redline(check_docx.build_parser().parse_args(
                    ['redline', str(src), str(rev), str(dst), '--notes', str(notes)]))
            root = self._check_output(dst)
            first = list(root.iter(f'{check_docx.W}p'))[0]
            self.assertEqual(check_docx.paragraph_plain(first), '症例は50歳、男性。')

    def test_clean_keeps_figure_namespaces(self):
        with tempfile.TemporaryDirectory() as td:
            src, dst = Path(td) / 'in.docx', Path(td) / 'out.docx'
            make_docx(src, self.FIG_DOC)
            with contextlib.redirect_stdout(io.StringIO()):
                check_docx.cmd_clean(check_docx.build_parser().parse_args(['clean', str(src), str(dst)]))
            self._check_output(dst)

    def test_broken_xml_is_never_written(self):
        # 書き出す XML が読めないときは、ファイルを作らずに止まる(検算は文字しか見ないため、ここで止める)
        check_docx.ET.register_namespace('w', check_docx.W_NS)
        root = check_docx.ET.fromstring('<w:document xmlns:w="%s"><w:body/></w:document>' % check_docx.W_NS)
        with self.assertRaises(ValueError):
            check_docx.serialize_document(root, '<w:document xmlns:w="%s" mc:Ignorable="w14">' % check_docx.W_NS)


if __name__ == '__main__':
    unittest.main()
