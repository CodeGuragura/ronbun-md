import contextlib
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / 'skills' / 'ronbun-md' / 'scripts'
sys.path.insert(0, str(SCRIPTS_DIR))

import verify_citations as vc  # noqa: E402


SAMPLE_PUBMED_XML = b'''<?xml version="1.0" encoding="UTF-8"?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <PMID>33301246</PMID>
      <Article>
        <Journal>
          <JournalIssue>
            <Volume>383</Volume>
            <Issue>27</Issue>
            <PubDate><Year>2020</Year></PubDate>
          </JournalIssue>
          <Title>The New England journal of medicine</Title>
          <ISOAbbreviation>N Engl J Med</ISOAbbreviation>
        </Journal>
        <ArticleTitle>Safety and Efficacy of the BNT162b2 mRNA Covid-19 Vaccine.</ArticleTitle>
        <Pagination><MedlinePgn>2603-2615</MedlinePgn></Pagination>
        <ELocationID EIdType="doi">10.1056/NEJMoa2034577</ELocationID>
        <AuthorList>
          <Author><LastName>Polack</LastName><ForeName>Fernando P</ForeName><Initials>FP</Initials></Author>
          <Author><LastName>Thomas</LastName><ForeName>Stephen J</ForeName><Initials>SJ</Initials></Author>
          <Author><LastName>Kitchin</LastName><ForeName>Nicholas</ForeName><Initials>N</Initials></Author>
          <Author><LastName>Absalon</LastName><ForeName>Judith</ForeName><Initials>J</Initials></Author>
          <Author><LastName>Gurtman</LastName><ForeName>Alejandra</ForeName><Initials>A</Initials></Author>
          <Author><LastName>Lockhart</LastName><ForeName>Stephen</ForeName><Initials>S</Initials></Author>
          <Author><LastName>Perez</LastName><ForeName>John L</ForeName><Initials>JL</Initials></Author>
        </AuthorList>
        <Language>eng</Language>
      </Article>
      <MedlineJournalInfo>
        <MedlineTA>N Engl J Med</MedlineTA>
      </MedlineJournalInfo>
    </MedlineCitation>
  </PubmedArticle>
</PubmedArticleSet>
'''

SAMPLE_CROSSREF_JSON = {
    'message': {
        'DOI': '10.1001/jama.2025.0001',
        'title': ['Sample Randomized Trial of Clinical Care'],
        'container-title': ['Journal of the American Medical Association'],
        'short-container-title': ['JAMA'],
        'published-print': {'date-parts': [[2025, 4, 1]]},
        'volume': '333',
        'issue': '12',
        'page': '101-110',
        'author': [
            {'family': 'Sato', 'given': 'Ichiro'},
            {'family': 'Suzuki', 'given': 'Kenichi'},
        ],
    }
}

SAMPLE_JSTAGE_XML = '''<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/">
  <entry>
    <article_title><ja>稀な臨床経過を呈した1例</ja></article_title>
    <material_title><ja>日本臨床医学会雑誌</ja></material_title>
    <author>
      <ja><name>佐藤 一郎</name></ja>
      <ja><name>鈴木 健一</name></ja>
      <ja><name>高橋 花子</name></ja>
      <ja><name>田中 太郎</name></ja>
    </author>
    <volume>45</volume>
    <number>2</number>
    <startingPage>101</startingPage>
    <endingPage>106</endingPage>
    <pubyear>2026</pubyear>
    <prism:doi>10.1234/jmed.45.101</prism:doi>
    <article_link><ja>https://www.jstage.jst.go.jp/article/jmed/45/2/45_101/_article/-char/ja/</ja></article_link>
  </entry>
</feed>
'''.encode('utf-8')


# 該当なしのとき J-STAGE が実際に返す形(ERR_001 と中身が空の entry)
JSTAGE_NO_MATCH_XML = '''<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/">
  <result><status>ERR_001</status><message>ERR_001</message></result>
  <title>Articles</title>
  <entry><title/><link/><id/><updated/></entry>
</feed>
'''.encode('utf-8')


# JaLC(ジャパンリンクセンター)API の応答例: J-STAGE 掲載の和文誌は日本語の書誌をここから得る
SAMPLE_JALC_JSON = {
    'status': 'OK',
    'data': {
        'doi': '10.1234/jmed.45.101',
        'title_list': [
            {'lang': 'en', 'title': 'A case with a rare clinical course.'},
            {'title': '稀な臨床経過を呈した１例'},
        ],
        'creator_list': [
            {'sequence': '2', 'names': [{'lang': 'ja', 'last_name': '鈴木', 'first_name': '健一'}]},
            {'sequence': '1', 'names': [{'lang': 'en', 'last_name': 'Sato', 'first_name': 'Ichiro'},
                                        {'lang': 'ja', 'last_name': '佐藤', 'first_name': '一郎'}]},
        ],
        'publication_date': {'publication_year': '2026'},
        'journal_title_name_list': [
            {'journal_title_name': 'Journal of Japanese Clinical Medicine', 'type': 'full', 'lang': 'en'},
            {'journal_title_name': '日本臨床医学会雑誌', 'type': 'full', 'lang': 'ja'},
            {'journal_title_name': '日臨医誌', 'type': 'abbreviation', 'lang': 'ja'},
        ],
        'alternate_identifier_list': [{'alternate_identifier': '12345678', 'type': 'PMID'}],
        'volume': '45', 'issue': '2', 'first_page': '101', 'last_page': '106',
    },
}


class TestVerifyCitations(unittest.TestCase):
    def test_jalc_parse_prefers_japanese_metadata(self):
        rec = vc.parse_jalc_json(SAMPLE_JALC_JSON)
        self.assertEqual(rec.status, 'VERIFIED')
        self.assertEqual(rec.language, 'ja')
        self.assertEqual(rec.pmid, '12345678')
        self.assertEqual(
            vc.format_citation(rec, style='jp-vancouver', max_authors='3'),
            '佐藤一郎，鈴木健一：稀な臨床経過を呈した1例．日臨医誌 45：101-106，2026．',
        )
        self.assertEqual(vc.parse_jalc_json({'data': {}}).status, 'NOT_FOUND')

    def test_identifier_in_citation_line_is_used_and_cross_checked(self):
        calls = []

        def fake_pmid(pmid):
            calls.append(('pmid', pmid))
            return vc.parse_pubmed_article_xml(SAMPLE_PUBMED_XML)

        def fake_doi(doi):
            calls.append(('doi', doi))
            return vc.parse_pubmed_article_xml(SAMPLE_PUBMED_XML)

        def fail_search(query):
            raise AssertionError('識別子がある行で自由検索をしてはならない')

        with mock.patch.object(vc, 'fetch_pubmed_by_pmid', side_effect=fake_pmid), \
             mock.patch.object(vc, 'fetch_crossref_by_doi', side_effect=fake_doi), \
             mock.patch.object(vc, 'search_english', side_effect=fail_search):
            title = 'Safety and Efficacy of the BNT162b2 mRNA Covid-19 Vaccine'
            # 行内の PMID を使い、記載と一致すれば検証済み
            rec = vc.resolve_line(f'Polack FP, et al. {title}. N Engl J Med. 2020;383:2603-2615. PMID: 33301246')
            self.assertEqual(rec.status, 'VERIFIED')
            self.assertEqual(calls[-1], ('pmid', '33301246'))

            # 行内の DOI(末尾の句点は除く)を使う。副題が欠けている程度の違いなら、筆頭著者と年が合えば同じ文献とみなす
            rec = vc.resolve_line('Polack FP, et al. Safety and Efficacy of the BNT162b2 Covid-19 Vaccine: a trial. '
                                  'NEJM 2020. https://doi.org/10.1056/NEJMoa2034577.')
            self.assertEqual(rec.status, 'VERIFIED')
            self.assertEqual(calls[-1], ('doi', '10.1056/NEJMoa2034577'))

            # 標題が明らかに違えば、筆頭著者と年が合っていても照合済みにしない(同じ著者の同じ年の別論文がありうる)
            rec = vc.resolve_line('Polack FP, et al. Maternal immunization against respiratory syncytial virus. '
                                  'N Engl J Med 2020. doi:10.1056/NEJMoa2034577')
            self.assertEqual(rec.status, 'CANDIDATE')

            # 実在する別論文の DOI を付けた捏造引用は検証済みにしない
            rec = vc.resolve_line('Yamamoto T, et al. Tocilizumab in refractory Still disease: a cohort. Lancet. 2023;5:1-9. doi:10.1056/NEJMoa2034577')
            self.assertEqual(rec.status, 'CANDIDATE')
            self.assertIn('DOI 10.1056/NEJMoa2034577', rec.match_note)
            self.assertIn('lookup --pmid 33301246', vc.next_step_hint(rec))

            # 識別子だけの行は照合対象がないのでそのまま検証済み
            self.assertEqual(vc.resolve_line('doi:10.1056/NEJMoa2034577').status, 'VERIFIED')

    def test_retracted_publication_is_flagged(self):
        xml = SAMPLE_PUBMED_XML.replace(
            b'<Language>eng</Language>',
            b'<Language>eng</Language><PublicationTypeList><PublicationType>Journal Article</PublicationType>'
            b'<PublicationType>Retracted Publication</PublicationType></PublicationTypeList>')
        rec = vc.parse_pubmed_article_xml(xml)
        self.assertEqual(rec.status, 'VERIFIED')  # 書誌は実在する
        self.assertIn('撤回論文', rec.notices)
        self.assertTrue(vc.format_citation(rec, style='vancouver', max_authors='3').startswith('[注意: 撤回論文'))
        self.assertEqual(vc.parse_pubmed_article_xml(SAMPLE_PUBMED_XML).notices, [])

    def test_next_step_hint_points_to_identifier_lookup(self):
        ok = vc.parse_pubmed_article_xml(SAMPLE_PUBMED_XML)
        self.assertEqual(vc.next_step_hint(ok), '')
        missing = vc.CitationRecord(source='J-STAGE', status='NOT_FOUND', title='x', error='No J-STAGE match')
        self.assertIn('lookup --pmid / --doi', vc.next_step_hint(missing))

    def test_jstage_empty_entry_is_not_verified(self):
        rec = vc.parse_jstage_xml(JSTAGE_NO_MATCH_XML, query='捏造された文献')
        self.assertEqual(rec.status, 'NOT_FOUND')
        self.assertIn('[要一次原典確認]', vc.format_citation(rec, style='jp-vancouver', max_authors='3'))
        self.assertEqual(vc.parse_jstage_entries(JSTAGE_NO_MATCH_XML), [])

    def test_search_hit_is_verified_only_when_it_matches_the_input(self):
        rec = vc.parse_pubmed_article_xml(SAMPLE_PUBMED_XML)
        title = 'Safety and Efficacy of the BNT162b2 mRNA Covid-19 Vaccine'

        # 標題そのもの／正しい引用文字列 -> 一致
        self.assertTrue(vc.assess_match(title, rec)[0])
        full = f'Polack FP, Thomas SJ, Kitchin N, et al. {title}. N Engl J Med. 2020;383(27):2603-2615.'
        self.assertTrue(vc.assess_match(full, rec)[0])

        # キーワードだけ／年違い／筆頭著者違い -> 検証済みにしない
        ok, reason, _ = vc.assess_match('BNT162b2 vaccine', rec)
        self.assertFalse(ok)
        self.assertIn('標題', reason)
        ok, reason, _ = vc.assess_match(f'Polack FP, et al. {title}. Lancet. 2015;1:1-2.', rec)
        self.assertFalse(ok)
        self.assertIn('発行年', reason)
        ok, reason, _ = vc.assess_match(f'Smith J, et al. {title}. N Engl J Med. 2020;383:2603-2615.', rec)
        self.assertFalse(ok)
        self.assertIn('筆頭著者', reason)

        # 短い和文標題の1字違い(「7.成人発症Still病」と「成人発症Still病」)は別文献の可能性があり一致としない
        jp = vc.CitationRecord(source='J-STAGE', status=vc.VERIFIED, title='7.成人発症Still病', year='1999', language='ja')
        self.assertFalse(vc.assess_match('成人発症Still病', jp)[0])
        self.assertTrue(vc.assess_match('吉田正：7.成人発症Still病．日本内科学会雑誌 88：1929-1936，1999．', jp)[0])

    def test_pick_best_marks_unmatched_hit_as_candidate(self):
        rec = vc.parse_pubmed_article_xml(SAMPLE_PUBMED_XML)
        best = vc.pick_best('Still disease tocilizumab', [rec])
        self.assertEqual(best.status, 'CANDIDATE')
        out = vc.format_citation(best, style='vancouver', max_authors='3')
        self.assertTrue(out.startswith('[候補・要確認: '), out)
        self.assertIn('N1  - [候補・要確認', vc.format_citation(best, style='ris'))

        rec2 = vc.parse_pubmed_article_xml(SAMPLE_PUBMED_XML)
        self.assertEqual(vc.pick_best(rec2.title, [rec2]).status, 'VERIFIED')
        self.assertIsNone(vc.pick_best('anything', []))

    def test_title_ending_with_question_mark_has_no_double_punctuation(self):
        rec = vc.parse_crossref_json(SAMPLE_CROSSREF_JSON)
        rec.title = 'Is aspirin effective for primary prevention?'
        out = vc.format_citation(rec, style='vancouver', max_authors='6')
        self.assertIn('prevention? JAMA.', out)
        self.assertNotIn('?.', out)

    def test_title_is_extracted_between_authors_and_journal(self):
        vancouver = ('Polack FP, Thomas SJ, Kitchin N, et al. Safety and Efficacy of the BNT162b2 mRNA Covid-19 Vaccine. '
                     'N Engl J Med. 2020;383(27):2603-2615.')
        self.assertEqual(vc.english_title_guess(vancouver), 'Safety and Efficacy of the BNT162b2 mRNA Covid-19 Vaccine')
        # 標題にコロンと複数の文が含まれる和文誌型の英文引用
        jp_style = ('Kardaun SH, et al : Drug reaction with eosinophilia and systemic symptoms（DRESS）: an original '
                    'multisystem adverse drug reaction. Result from the prospective RegiSCAR study. '
                    'Br J Dermatol 169 : 1071―1080, 2013.')
        guess = vc.english_title_guess(jp_style)
        self.assertTrue(guess.startswith('Drug reaction with eosinophilia'), guess)
        self.assertTrue(guess.endswith('RegiSCAR study'), guess)
        self.assertNotIn('Kardaun', guess)
        self.assertNotIn('Br J Dermatol', guess)

    def test_matching_tolerates_small_differences_but_not_wrong_authors(self):
        rec = vc.CitationRecord(
            source='PubMed', status=vc.VERIFIED, year='2019',
            title='Drug-induced hypersensitivity syndrome (DiHS)/drug reaction with eosinophilia and systemic symptoms (DRESS): An update in 2019',
            authors=[vc.Author(family='Shiohara', given='Tetsuo', initials='T')],
        )
        # 標題の記号や略語の位置が少し違っても同じ文献とみなす
        ok, _, _ = vc.assess_match(
            'Shiohara T, Mizukawa Y : Drug-induced hypersensitivity syndrome（DiHS） /drug reaction with eosinophilia '
            'and systemic symptoms（DRESS）: An update in 2019. Allergol Int 68 : 301―308, 2019.', rec)
        self.assertTrue(ok)
        # 筆頭著者の綴りが違えば照合済みにしない(原稿側の誤記を見つけられる)
        ok, reason, _ = vc.assess_match(
            'Shinohara T, Muzykawa Y : Drug-induced hypersensitivity syndrome（DiHS） /drug reaction with eosinophilia '
            'and systemic symptoms（DRESS）: An update in 2019. Allergol Int 68 : 301―308, 2019.', rec)
        self.assertFalse(ok)
        self.assertIn('筆頭著者', reason)

    def test_name_variants_case_count_and_group_authors(self):
        jp = vc.CitationRecord(source='J-STAGE', status=vc.VERIFIED, year='2011', language='ja',
                               title='腸閉塞で発症した小腸腫瘍の1例',
                               authors=[vc.Author(family='野崎礼史', is_japanese=True)])
        # 異体字(﨑/崎)と「一例/１例」の違いでは不一致にしない
        self.assertTrue(vc.assess_match('野﨑礼史，淀縄　聡他：腸閉塞で発症した小腸腫瘍の一例．日臨外会誌　2011；72：1763', jp)[0])
        group = vc.CitationRecord(
            source='PubMed', status=vc.VERIFIED, year='2010',
            title='European Federation of Neurological Societies/Peripheral Nerve Society guideline on management of multifocal motor neuropathy',
            authors=[vc.Author(family='Joint Task Force of the EFNS and the PNS')],
        )
        # 団体著者の書誌は、入力の筆頭著者が個人名でも著者不一致にしない
        q = ('van Schaik IN, Léger J-M, Nobile-Orazio E, et al. European Federation of Neurological Societies/Peripheral Nerve '
             'Society guideline on management of multifocal motor neuropathy. J Peripher Nerv Syst 2010;15:295-301.')
        self.assertTrue(vc.assess_match(q, group)[0])

    def test_title_guess_and_jstage_queries(self):
        q = "Yamaguchi M, Ohta A, Tsunematsu T, et al: Preliminary criteria for classification of adult Still's disease. J Rheumatol 19: 424-430, 1992."
        self.assertEqual(vc.english_title_guess(q), "Preliminary criteria for classification of adult Still's disease")
        self.assertEqual(vc.english_title_guess('Still disease tocilizumab'), '')
        qs = vc.jstage_title_queries('吉田正：7.成人発症Still病．日本内科学会雑誌 88：1929-1936，1999．')
        self.assertIn('7.成人発症Still病', qs)

    def test_pubmed_parse_and_author_limits(self):
        rec = vc.parse_pubmed_article_xml(SAMPLE_PUBMED_XML)
        self.assertEqual(rec.status, 'VERIFIED')
        self.assertEqual(rec.pmid, '33301246')
        self.assertEqual(rec.doi, '10.1056/NEJMoa2034577')
        self.assertEqual(len(rec.authors), 7)

        # Vancouver 6名上限 -> 6名 + et al
        v6 = vc.format_citation(rec, style='vancouver', max_authors='6')
        self.assertIn('Lockhart S, et al.', v6)
        self.assertNotIn('Perez JL', v6)

        # AMA (7名以上は筆頭3名 + et al.)
        ama = vc.format_citation(rec, style='ama', max_authors='ama')
        self.assertTrue(ama.startswith('Polack FP, Thomas SJ, Kitchin N, et al.'))
        self.assertIn('*N Engl J Med*. 2020;383(27):2603-2615. doi:10.1056/NEJMoa2034577', ama)

        # RIS & BibTeX
        ris = vc.format_citation(rec, style='ris')
        self.assertIn('TY  - JOUR', ris)
        self.assertIn('DO  - 10.1056/NEJMoa2034577', ris)
        bib = vc.format_citation(rec, style='bibtex')
        self.assertIn('@article{polack2020,', bib)
        self.assertIn('doi = {10.1056/NEJMoa2034577}', bib)

    def test_ama_six_or_fewer_authors_lists_all(self):
        rec = vc.parse_crossref_json(SAMPLE_CROSSREF_JSON)
        self.assertEqual(rec.status, 'VERIFIED')
        ama = vc.format_citation(rec, style='ama')
        self.assertTrue(ama.startswith('Sato I, Suzuki K. Sample Randomized Trial'))
        self.assertNotIn('et al', ama)

        apa = vc.format_citation(rec, style='apa')
        self.assertIn('Sato, I., & Suzuki, K. (2025).', apa)
        self.assertIn('https://doi.org/10.1001/jama.2025.0001', apa)

    def test_jstage_parse_and_jp_vancouver_author_limit(self):
        rec = vc.parse_jstage_xml(SAMPLE_JSTAGE_XML)
        self.assertEqual(rec.status, 'VERIFIED')
        self.assertEqual(rec.language, 'ja')
        self.assertEqual(len(rec.authors), 4)

        jp3 = vc.format_citation(rec, style='jp-vancouver', max_authors='3')
        self.assertEqual(
            jp3,
            '佐藤一郎，鈴木健一，高橋花子，ほか：稀な臨床経過を呈した1例．日本臨床医学会雑誌 45：101-106，2026．',
        )

        jp1 = vc.format_citation(rec, style='jp-vancouver', max_authors='1')
        self.assertTrue(jp1.startswith('佐藤一郎，ほか：'))

        detailed = vc.format_citation(rec, style='detailed', max_authors='3')
        self.assertIn('照合済み', detailed)
        self.assertIn('DOI: https://doi.org/10.1234/jmed.45.101', detailed)

    def test_unverified_record_outputs_warning_marker(self):
        rec = vc.CitationRecord(source='PubMed', status='NOT_FOUND', pmid='999999999', error='Not found')
        out = vc.format_citation(rec, style='vancouver')
        self.assertIn('[要一次原典確認]', out)

    def test_normalize_preserves_japanese_dakuten_and_strips_latin_accents(self):
        # 日本語の濁点・半濁点は消さず区別する
        self.assertNotEqual(vc.normalize_for_match('がん'), vc.normalize_for_match('かん'))
        self.assertNotEqual(vc.normalize_for_match('だ'), vc.normalize_for_match('た'))
        self.assertNotEqual(vc.normalize_for_match('パーキンソン'), vc.normalize_for_match('ハーキンソン'))
        # 欧文のアクセント記号は吸収する
        self.assertEqual(vc.normalize_for_match('Léger'), 'leger')
        self.assertEqual(vc.normalize_for_match('Müller'), 'muller')
        # 濁点違いの短い和文標題は一致としない
        jp = vc.CitationRecord(source='J-STAGE', status=vc.VERIFIED, title='胃がんの術後経過', year='2024', language='ja')
        self.assertFalse(vc.assess_match('胃かんの術後経過', jp)[0])

    def test_leading_reference_numbers_are_stripped_before_title_extraction(self):
        base = 'Polack FP, Thomas SJ, Kitchin N, et al. Safety and Efficacy of the BNT162b2 mRNA Covid-19 Vaccine. N Engl J Med. 2020;383(27):2603-2615.'
        expected = 'Safety and Efficacy of the BNT162b2 mRNA Covid-19 Vaccine'
        for prefix in ('1. ', '12) ', '[3] ', '4）', '5． '):
            self.assertEqual(vc.english_title_guess(prefix + base), expected, f'failed for prefix {prefix!r}')

        # resolve_line でも先頭番号が外されて search_english へ渡る
        seen = []
        with mock.patch.object(vc, 'search_english', side_effect=lambda q: seen.append(q) or vc.CitationRecord('PubMed', vc.NOT_FOUND)):
            vc.resolve_line('1. ' + base)
            vc.resolve_line('[2] ' + base)
        self.assertEqual(seen, [base, base])

        # スペースなしの標題内番号「7.成人発症Still病」は削らない
        self.assertEqual(vc.strip_ref_number('7.成人発症Still病'), '7.成人発症Still病')

    def test_page_ranges_are_not_mistaken_for_publication_year(self):
        rec = vc.parse_pubmed_article_xml(SAMPLE_PUBMED_XML)  # year=2020
        title = 'Safety and Efficacy of the BNT162b2 mRNA Covid-19 Vaccine'
        # 年号記載なし・頁範囲が 1980-1985 でも発行年不一致にしない
        ok, reason, _ = vc.assess_match(f'Polack FP, et al. {title}. N Engl J Med. 383:1980-1985.', rec)
        self.assertTrue(ok, reason)
        # 誤った発行年(2015)は、頁範囲に 2019-2021 があっても不一致として弾く
        ok, reason, _ = vc.assess_match(f'Polack FP, et al. {title}. N Engl J Med. 2015;383:2019-2021.', rec)
        self.assertFalse(ok)
        self.assertIn('発行年', reason)

    def test_ref_number_forms_and_duplicate_bibtex_keys(self):
        # 全角数字・括弧つき・スペースなしで「著者：」が続く文献番号を除く
        self.assertEqual(vc.strip_ref_number('１．佐藤一郎：標題．誌名 1：1-2，2020．'), '佐藤一郎：標題．誌名 1：1-2，2020．')
        self.assertEqual(vc.strip_ref_number('（３）佐藤一郎：標題．'), '佐藤一郎：標題．')
        self.assertEqual(vc.strip_ref_number('(1) Sato I. Title.'), 'Sato I. Title.')
        # 識別子や、数字で始まる標題は削らない
        self.assertEqual(vc.strip_ref_number('10.1056/NEJMoa2035389'), '10.1056/NEJMoa2035389')
        self.assertEqual(vc.strip_ref_number('33301246'), '33301246')
        self.assertEqual(vc.strip_ref_number('1.5-Anhydroglucitol as a marker'), '1.5-Anhydroglucitol as a marker')
        # 筆頭著者と年が同じ英文文献のキーが重ならない
        used = {}
        keys = [vc.uniquify_bibtex_key(f'@article{{sato2026,\n  title = {{T{i}}}\n}}', used).splitlines()[0] for i in range(3)]
        self.assertEqual(keys, ['@article{sato2026,', '@article{sato2026b,', '@article{sato2026c,'])

    def test_japanese_bibtex_keys_are_unique(self):
        rec1 = vc.parse_jstage_xml(SAMPLE_JSTAGE_XML)
        rec2 = vc.CitationRecord(
            source='J-STAGE', status=vc.VERIFIED, title='別の臨床報告の1例', year='2026', language='ja',
            authors=[vc.Author(family='鈴木健一', is_japanese=True)], doi='10.1234/jmed.45.205',
        )
        rec3 = vc.CitationRecord(
            source='J-STAGE', status=vc.VERIFIED, title='DOIなしの和文文献', year='2026', language='ja',
            authors=[vc.Author(family='高橋花子', is_japanese=True)],
        )
        bib1 = vc.format_citation(rec1, style='bibtex', index=1)
        bib2 = vc.format_citation(rec2, style='bibtex', index=2)
        bib3 = vc.format_citation(rec3, style='bibtex', index=3)
        k1 = bib1.splitlines()[0]
        k2 = bib2.splitlines()[0]
        k3 = bib3.splitlines()[0]
        self.assertEqual(len({k1, k2, k3}), 3)
        self.assertNotIn('@article{ref2026,', bib1)
        self.assertNotIn('@article{ref2026,', bib2)
        self.assertIn('@article{ref2026_3,', bib3)

    def test_search_english_starts_with_title_field_when_title_extracted(self):
        query = ('Polack FP, Thomas SJ, Kitchin N, et al. Safety and Efficacy of the BNT162b2 mRNA Covid-19 Vaccine. '
                 'N Engl J Med. 2020;383(27):2603-2615.')
        rec = vc.parse_pubmed_article_xml(SAMPLE_PUBMED_XML)
        terms = []

        def fake_pm(term, match_against=None):
            terms.append(term)
            return rec

        with mock.patch.object(vc, 'search_pubmed', side_effect=fake_pm):
            res = vc.search_english(query)
        self.assertEqual(res.status, vc.VERIFIED)
        self.assertEqual(len(terms), 1)
        self.assertTrue(terms[0].endswith('[Title]'), terms[0])

    def test_http_get_retries_on_429_and_does_not_retry_on_404(self):
        self.assertRegex(vc.USER_AGENT, r'ronbun-md-citation-verifier/\d+\.\d+\.\d+')

        class FakeResp:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self):
                return b'ok'

        attempts = {'n': 0}

        def fake_open_429(req, timeout=None):
            attempts['n'] += 1
            if attempts['n'] == 1:
                raise urllib.error.HTTPError(req.full_url, 429, 'Too Many Requests', {}, io.BytesIO(b''))
            return FakeResp()

        with mock.patch.object(vc.urllib.request, 'urlopen', side_effect=fake_open_429), \
             mock.patch.object(vc.time, 'sleep'):
            self.assertEqual(vc.http_get('https://api.crossref.org/works/10.1001/test'), b'ok')
        self.assertEqual(attempts['n'], 2)

        attempts_404 = {'n': 0}

        def fake_open_404(req, timeout=None):
            attempts_404['n'] += 1
            raise urllib.error.HTTPError(req.full_url, 404, 'Not Found', {}, io.BytesIO(b''))

        with mock.patch.object(vc.urllib.request, 'urlopen', side_effect=fake_open_404), \
             mock.patch.object(vc.time, 'sleep'):
            with self.assertRaises(urllib.error.HTTPError):
                vc.http_get('https://api.crossref.org/works/10.1001/missing')
        self.assertEqual(attempts_404['n'], 1)

    def test_jstage_splits_japanese_surname_and_given_name_for_surname_only_citation(self):
        rec = vc.parse_jstage_xml(SAMPLE_JSTAGE_XML)
        self.assertEqual((rec.authors[0].family, rec.authors[0].given), ('佐藤', '一郎'))
        # 姓のみの和文引用(佐藤ら：標題…)でも筆頭著者一致になる
        ok, reason, _ = vc.assess_match('佐藤ら：稀な臨床経過を呈した1例．日本臨床医学会雑誌 45：101-106，2026．', rec)
        self.assertTrue(ok, reason)

    def test_crossref_jalc_fallback_ignores_jstage_url_in_references(self):
        en_with_jstage_ref = {
            'message': {
                **SAMPLE_CROSSREF_JSON['message'],
                'URL': 'https://jamanetwork.com/journals/jama/fullarticle/12345',
                'reference': [{'URL': 'https://www.jstage.jst.go.jp/article/jmed/45/2/45_101/_article'}],
            }
        }
        with mock.patch.object(vc, 'http_get', return_value=json.dumps(en_with_jstage_ref).encode('utf-8')), \
             mock.patch.object(vc, 'fetch_jalc_by_doi') as m_jalc:
            rec = vc.fetch_crossref_by_doi('10.1001/jama.2025.0001')
        self.assertEqual(rec.status, vc.VERIFIED)
        m_jalc.assert_not_called()

        # 論文自身の URL が J-STAGE なら JaLC を呼ぶ
        jstage_self = {
            'message': {
                **SAMPLE_CROSSREF_JSON['message'],
                'URL': 'https://www.jstage.jst.go.jp/article/jmed/45/2/45_101/_article',
            }
        }
        ja_rec = vc.parse_jalc_json(SAMPLE_JALC_JSON)
        with mock.patch.object(vc, 'http_get', return_value=json.dumps(jstage_self).encode('utf-8')), \
             mock.patch.object(vc, 'fetch_jalc_by_doi', return_value=ja_rec) as m_jalc2:
            rec2 = vc.fetch_crossref_by_doi('10.1234/jmed.45.101')
        self.assertEqual(rec2.language, 'ja')
        m_jalc2.assert_called_once_with('10.1234/jmed.45.101')

    def test_search_english_prioritizes_error_over_not_found(self):
        nf = vc.CitationRecord(source='PubMed', status=vc.NOT_FOUND, error='No PubMed match')
        err_cr = vc.CitationRecord(source='Crossref', status='ERROR', error='timeout')
        with mock.patch.object(vc, 'search_pubmed', return_value=nf), \
             mock.patch.object(vc, 'search_crossref', return_value=err_cr):
            self.assertEqual(vc.search_english('some query').status, 'ERROR')

        err_pm = vc.CitationRecord(source='PubMed', status='ERROR', error='timeout')
        nf_cr = vc.CitationRecord(source='Crossref', status=vc.NOT_FOUND, error='No Crossref match')
        with mock.patch.object(vc, 'search_pubmed', return_value=err_pm), \
             mock.patch.object(vc, 'search_crossref', return_value=nf_cr):
            self.assertEqual(vc.search_english('some query').status, 'ERROR')

    def test_apa_author_initials_without_given_name_preserves_all_initials(self):
        au = vc.Author(family='Polack', given='', initials='FP')
        self.assertEqual(au.apa(), 'Polack, F. P.')
        au2 = vc.Author(family='Polack', given='Fernando P', initials='FP')
        self.assertEqual(au2.apa(), 'Polack, F. P.')

    def test_detailed_style_retraction_notice_keeps_markdown_list_intact(self):
        xml = SAMPLE_PUBMED_XML.replace(
            b'<Language>eng</Language>',
            b'<Language>eng</Language><PublicationTypeList><PublicationType>Retracted Publication</PublicationType></PublicationTypeList>',
        )
        rec = vc.parse_pubmed_article_xml(xml)
        out = vc.format_citation(rec, style='detailed', max_authors='3')
        self.assertTrue(out.startswith('- **書誌**: '), out)
        result_line = next(ln for ln in out.splitlines() if '照合結果:' in ln)
        self.assertIn('[注意: 撤回論文', result_line)

    def test_fullwidth_pmid_is_normalized_to_ascii_digits(self):
        seen_urls = []

        def fake_get(url):
            seen_urls.append(url)
            return SAMPLE_PUBMED_XML

        with mock.patch.object(vc, 'http_get', side_effect=fake_get):
            rec1 = vc.resolve_line('PMID：３３３０１２４６')
            rec2 = vc.resolve_line('３３３０１２４６')
        self.assertEqual(rec1.status, vc.VERIFIED)
        self.assertEqual(rec2.status, vc.VERIFIED)
        self.assertTrue(all('id=33301246&' in u for u in seen_urls), seen_urls)
        # ASCII/NFKC 以外の数字(アラビア数字記号等)は拒否する
        self.assertEqual(vc.fetch_pubmed_by_pmid('٣٣٣٠١٢٤٦').status, 'ERROR')

    def test_search_jstage_keeps_candidate_when_later_query_errors(self):
        calls = {'n': 0}

        def fake_get(url):
            calls['n'] += 1
            if calls['n'] == 1:
                return SAMPLE_JSTAGE_XML
            raise urllib.error.URLError('network down')

        # 標題が微妙に異なり1件目が CANDIDATE になり、2件目のクエリで通信エラーが起きても CANDIDATE を捨てない
        with mock.patch.object(vc, 'http_get', side_effect=fake_get):
            rec = vc.search_jstage('佐藤一郎：全く別の標題の症例報告の1例．臨床誌 1：1-2，2020．')
        self.assertEqual(rec.status, vc.CANDIDATE)

    def test_cmd_batch_caches_duplicates_and_prints_progress_to_stderr(self):
        rec = vc.parse_pubmed_article_xml(SAMPLE_PUBMED_XML)
        with tempfile.TemporaryDirectory() as td:
            inp = Path(td) / 'refs.txt'
            inp.write_text('1. 33301246\n2. 33301246\n', encoding='utf-8')
            args = vc.build_parser().parse_args(['batch', str(inp), '--style', 'vancouver', '--json'])
            out_buf, err_buf = io.StringIO(), io.StringIO()
            with mock.patch.object(vc, 'resolve_line', return_value=rec) as m_res, \
                 contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                vc.cmd_batch(args)
        # 同一文献はキャッシュされて resolve_line が1回しか呼ばれない
        self.assertEqual(m_res.call_count, 1)
        # stderr に進捗が出力され、stdout の JSON は壊れない
        self.assertIn('[1/2]', err_buf.getvalue())
        self.assertIn('[2/2]', err_buf.getvalue())
        data = json.loads(out_buf.getvalue())
        self.assertEqual(data['verified'], 2)
        self.assertEqual(data['total'], 2)


class TestAiDraftReferences(unittest.TestCase):
    """AI の下書きに多い文献欄の形(Markdown のリンク、短い標題、補われた誤った頁・共著者)の回帰テスト。"""

    def _rec(self, **kw):
        base = dict(source='PubMed', status=vc.VERIFIED, title='Cholera', year='2022', volume='399', pages='1429-1440',
                    journal_abbrev='Lancet',
                    authors=[vc.Author(family='Kanungo', initials='S'), vc.Author(family='Azman', initials='AS'),
                             vc.Author(family='Ramamurthy', initials='T')])
        base.update(kw)
        return vc.CitationRecord(**base)

    def test_markdown_link_doi_is_extracted(self):
        line = '1. Sato I. A fictional review. Crit Care. 2014;18(3):224. doi:[10.1186/cc13897](https://doi.org/10.1186/cc13897).'
        s = vc.strip_markdown(vc.strip_ref_number(line))
        self.assertNotIn('](', s)
        self.assertEqual(vc.clean_doi(vc.DOI_IN_TEXT_RX.search(s).group(1)), '10.1186/cc13897')
        self.assertEqual(vc.strip_markdown('*Vibrio cholerae* bacteremia [PubMed](https://pubmed.ncbi.nlm.nih.gov/1/)'),
                         'Vibrio cholerae bacteremia PubMed https://pubmed.ncbi.nlm.nih.gov/1/')

    def test_clean_doi_keeps_balanced_parentheses(self):
        self.assertEqual(vc.clean_doi('10.1016/S0140-6736(22)00330-0'), '10.1016/S0140-6736(22)00330-0')
        self.assertEqual(vc.clean_doi('10.1016/S0140-6736(22)00330-0).'), '10.1016/S0140-6736(22)00330-0')
        self.assertEqual(vc.clean_doi('doi: 10.1186/cc13897).'), '10.1186/cc13897')

    def test_short_title_needs_year_author_and_volume_or_page(self):
        rec = self._rec()
        ok, _, _ = vc.assess_match('Kanungo S, Azman AS, Ramamurthy T, et al. Cholera. Lancet. 2022;399(10333):1429–1440.', rec)
        self.assertTrue(ok)
        for bad in (
            'Smith J, Doe A. Cholera. Lancet. 2022;399:1429-1440.',            # 筆頭著者が違う
            'Kanungo S, et al. Cholera. Lancet. 2015;385:100-110.',            # 年も巻・頁も違う
            'Kanungo S, et al. Cholera vaccines in Asia. Vaccine. 2022;40:1-9.',  # 標題が一節として一致しない
        ):
            ok, reason, _ = vc.assess_match(bad, self._rec())
            self.assertFalse(ok, bad)
            self.assertTrue(reason)

    def test_english_citation_parts(self):
        self.assertEqual(vc.english_citation_parts('1) Kanungo S, Azman AS. Cholera. Lancet. 2022;399:1429-1440.'),
                         ('Kanungo', 'Cholera', '2022'))
        self.assertEqual(vc.english_citation_parts('Cholera'), ('', '', ''))

    def test_input_differences_reports_wrong_pages_and_coauthors(self):
        rec = self._rec(title='Extremely poor post-discharge prognosis in a fictional cohort', year='2024', volume='39',
                        pages='837-845',
                        authors=[vc.Author(family='Honda', initials='Y'), vc.Author(family='Homma', initials='Y'),
                                 vc.Author(family='Nakamura', initials='M')])
        wrong = '8. Honda J, Nakamura S, Yoshiyama Y, et al. Extremely poor post-discharge prognosis in a fictional cohort. Dysphagia 2024; 39: 676-685.'
        diffs = vc.input_differences(wrong, rec)
        self.assertTrue(any(d.startswith('頁') for d in diffs))
        self.assertTrue(any(d.startswith('2人目の著者') for d in diffs))
        right = '8. Honda Y, Homma Y, Nakamura M, et al. Extremely poor post-discharge prognosis in a fictional cohort. Dysphagia 2024; 39: 837-45.'
        self.assertEqual(vc.input_differences(right, rec), [])
        self.assertEqual(vc.input_differences('PMID: 12345678', rec), [])
        rec.status = vc.CANDIDATE
        self.assertEqual(vc.input_differences(wrong, rec), [])

    def test_crossref_title_keeps_space_before_italic_tag(self):
        rec = vc.parse_crossref_json({'message': {'title': ['Extended serotyping scheme for<i>Vibrio cholerae</i>'],
                                                  'DOI': '10.0000/x'}})
        self.assertEqual(rec.title, 'Extended serotyping scheme for Vibrio cholerae')

    def test_short_japanese_citation_detects_mismatched_doi(self):
        wrong_rec = vc.parse_pubmed_article_xml(SAMPLE_PUBMED_XML)
        with mock.patch.object(vc, 'fetch_crossref_by_doi', return_value=wrong_rec):
            rec = vc.resolve_line('佐藤ら：胃癌の1例．2020．doi:10.1056/NEJMoa2034577')
        self.assertEqual(rec.status, vc.CANDIDATE)
        self.assertIn('一致しません', rec.match_note)

        # 一致する短い和文引用は VERIFIED のまま
        jp_rec = vc.CitationRecord(
            source='JaLC', status=vc.VERIFIED, title='胃癌の1例', year='2020', volume='10', pages='1-5',
            language='ja', authors=[vc.Author(family='佐藤', given='一郎', is_japanese=True)],
        )
        with mock.patch.object(vc, 'fetch_crossref_by_doi', return_value=jp_rec):
            ok_rec = vc.resolve_line('佐藤一郎：胃癌の1例．臨床誌 10：1-5，2020．doi:10.1234/test.1')
        self.assertEqual(ok_rec.status, vc.VERIFIED)

    def test_pmid_not_found_falls_back_to_doi_on_same_line(self):
        nf = vc.CitationRecord(source='PubMed', status=vc.NOT_FOUND, pmid='99999999', error='Not found')
        doi_rec = vc.parse_pubmed_article_xml(SAMPLE_PUBMED_XML)
        title = 'Safety and Efficacy of the BNT162b2 mRNA Covid-19 Vaccine'
        line = f'Polack FP, et al. {title}. N Engl J Med. 2020;383:2603-2615. PMID: 99999999 doi:10.1056/NEJMoa2034577'
        with mock.patch.object(vc, 'fetch_pubmed_by_pmid', return_value=nf) as m_pm, \
             mock.patch.object(vc, 'fetch_crossref_by_doi', return_value=doi_rec) as m_doi:
            rec = vc.resolve_line(line)
        self.assertEqual(rec.status, vc.VERIFIED)
        m_pm.assert_called_once_with('99999999')
        m_doi.assert_called_once_with('10.1056/NEJMoa2034577')

    def test_input_differences_finds_normalized_title_and_ignores_in_japanese_suffix(self):
        rec = self._rec(
            title='Drug-induced lung injury in elderly patients: a review',
            year='2024', volume='12', pages='100-108',
            authors=[vc.Author(family='Sato', initials='I'), vc.Author(family='Suzuki', initials='K')],
        )
        # ハイフン種別違い(– vs -)や1字誤記があっても標題位置を特定して共著者差分を拾う
        line = '1. Sato I, Tanaka H. Drug–indused lung injury in elderly patients: a review. J Med. 2024;12:200-208 (in Japanese).'
        diffs = vc.input_differences(line, rec)
        self.assertTrue(any(d.startswith('2人目の著者') for d in diffs), diffs)
        self.assertTrue(any(d.startswith('頁') for d in diffs), diffs)

    def test_pubmed_abstract_is_not_truncated_at_240_chars(self):
        long_abs = ('Background: ' + 'A' * 300 + ' Results: 42% improvement in outcome.').encode('utf-8')
        xml = SAMPLE_PUBMED_XML.replace(
            b'<Language>eng</Language>',
            b'<Abstract><AbstractText>' + long_abs + b'</AbstractText></Abstract><Language>eng</Language>',
        )
        rec = vc.parse_pubmed_article_xml(xml)
        self.assertGreater(len(rec.abstract_snippet), 300)
        self.assertIn('42% improvement', rec.abstract_snippet)


    # --- v0.3.7 ---

    def test_identifier_with_short_japanese_note_is_not_cross_checked_as_citation(self):
        def fresh(*_):
            return vc.parse_pubmed_article_xml(SAMPLE_PUBMED_XML)

        # 識別子に付記を添えただけの行は、付記を標題と取り違えて不一致にしない
        for line in ('PMID: 33301246（査読者指摘の文献）', 'PMID 33301246 ※要旨のみ確認', '査読者指摘の文献 PMID: 33301246'):
            with mock.patch.object(vc, 'fetch_pubmed_by_pmid', side_effect=fresh):
                self.assertEqual(vc.resolve_line(line).status, vc.VERIFIED, line)
        # 隣の例: 短くても書誌の形(区切り記号・発行年)をした和文引用は照合し、別論文の識別子を見つける
        with mock.patch.object(vc, 'fetch_pubmed_by_pmid', side_effect=fresh):
            rec = vc.resolve_line('佐藤ら：胃癌の1例．2020．PMID: 33301246')
        self.assertEqual(rec.status, vc.CANDIDATE)
        self.assertIn('一致しません', rec.match_note)

    def test_missing_pmid_is_reported_when_doi_fallback_verifies(self):
        nf = vc.CitationRecord(source='PubMed', status=vc.NOT_FOUND, pmid='99999999', error='Not found')
        title = 'Safety and Efficacy of the BNT162b2 mRNA Covid-19 Vaccine'
        line = f'Polack FP, et al. {title}. N Engl J Med. 2020;383:2603-2615. PMID: 99999999 doi:10.1056/NEJMoa2034577'
        with mock.patch.object(vc, 'fetch_pubmed_by_pmid', return_value=nf), \
             mock.patch.object(vc, 'fetch_crossref_by_doi', return_value=vc.parse_pubmed_article_xml(SAMPLE_PUBMED_XML)):
            rec = vc.resolve_line(line)
        self.assertEqual(rec.status, vc.VERIFIED)
        self.assertIn('PMID 99999999 は PubMed に見つかりません', rec.id_note)
        self.assertTrue(any('PMID 99999999' in d for d in vc.input_differences(line, rec)))
        # 隣の例: PMID で取得できた行には、識別子の注意を付けない
        with mock.patch.object(vc, 'fetch_pubmed_by_pmid', return_value=vc.parse_pubmed_article_xml(SAMPLE_PUBMED_XML)):
            ok = vc.resolve_line(line.replace('99999999', '33301246'))
        self.assertEqual(ok.id_note, '')
        self.assertEqual(vc.input_differences(line.replace('99999999', '33301246'), ok), [])

    def test_abstract_truncation_is_marked_and_batch_json_keeps_it_short(self):
        self.assertEqual(vc.truncate_abstract('短い抄録。', 240), '短い抄録。')
        cut = vc.truncate_abstract('A' * 5000, vc.ABSTRACT_MAX_CHARS)
        self.assertTrue(cut.startswith('A' * vc.ABSTRACT_MAX_CHARS))
        self.assertIn('以降省略', cut)
        self.assertIn('5000', cut)

        # batch --json は抄録の先頭だけを載せ、切ったことを書く(lookup --json は全文)
        rec = vc.parse_pubmed_article_xml(SAMPLE_PUBMED_XML)
        rec.abstract_snippet = 'Background. ' + 'B' * 1000 + ' Conclusions: no difference.'
        with tempfile.TemporaryDirectory() as td:
            inp = Path(td) / 'refs.txt'
            inp.write_text('1. 33301246\n', encoding='utf-8')
            args = vc.build_parser().parse_args(['batch', str(inp), '--json'])
            out_buf = io.StringIO()
            with mock.patch.object(vc, 'resolve_line', return_value=rec), \
                 contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(io.StringIO()):
                vc.cmd_batch(args)
        snippet = json.loads(out_buf.getvalue())['items'][0]['record']['abstract_snippet']
        self.assertLess(len(snippet), 400)
        self.assertIn('以降省略', snippet)
        self.assertIn('lookup --pmid', snippet)
        self.assertIn('Conclusions: no difference.', rec.abstract_snippet)  # 元の記録は切らない


if __name__ == '__main__':
    unittest.main()
