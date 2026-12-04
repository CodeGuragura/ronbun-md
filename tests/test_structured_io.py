import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'skills' / 'ronbun-md' / 'scripts'))
import structured_io as sio  # noqa: E402


class TestStructuredIO(unittest.TestCase):
    def test_validate_and_render_findings(self):
        payload = {
            'findings': [
                {
                    'id': 'F1',
                    'section': '表1 / 結果',
                    'quote': '身長 1.4±7.3 m',
                    'issue': '非自立群のSD 7.3 m が桁または単位の誤記疑い',
                    'evidence': '全体SD 0.0 m と両立しない',
                    'certainty': 'high',
                    'status': 'accepted',
                    'options': ['元データで再集計する', '単位を確認する'],
                },
                {
                    'id': 'F2',
                    'section': '考察',
                    'quote': '既報と一致',
                    'issue': '重複指摘',
                    'evidence': '報告済み',
                    'certainty': 'medium',
                    'status': 'duplicate',
                },
            ]
        }
        self.assertEqual(sio.validate_findings(payload), [])
        rendered = sio.render_findings(payload, 'accepted')
        self.assertIn('1. 【表1 / 結果】', rendered)
        self.assertIn('(A) 元データで再集計する ／ (B) 単位を確認する', rendered)
        self.assertNotIn('重複指摘', rendered)

        bad = {'findings': [{'id': 'F1', 'section': '表1', 'quote': 'a', 'issue': 'WARN あり', 'evidence': 'b', 'status': 'bad'}]}
        errs = sio.validate_findings(bad)
        self.assertTrue(any('内部用語' in e for e in errs))
        self.assertTrue(any('status' in e for e in errs))

    def test_validate_verification(self):
        ok = {
            'passed': True,
            'silent_edits': [],
            'fact_regressions': [],
            'report_errors': [],
            'missing_discrepancies': [],
        }
        self.assertEqual(sio.validate_verification(ok), [])

        inconsistent = dict(ok, silent_edits=[{'location': '症例', 'detail': '未報告の修正'}])
        errs = sio.validate_verification(inconsistent)
        self.assertTrue(any('passed=true' in e for e in errs))

    def test_facts_validation_check_and_render(self):
        facts = {
            'patient_or_cohort': '60歳代女性（匿名化済み）',
            'timeline': ['20XX年5月初診', '初診3日後入院'],
            'key_numbers': [
                {'label': 'Hb', 'value': '8.4', 'unit': 'g/dL'},
                {'label': 'Cr', 'value': '1.9', 'unit': 'mg/dL'},
            ],
            'ethics_and_consent': '文書同意取得済み',
            'abbreviations': [{'abbr': 'PSL', 'full': 'prednisolone'}],
        }
        self.assertEqual(sio.validate_facts(facts), [])
        md = sio.render_facts(facts)
        self.assertIn('## Clinical Fact Sheet (正本)', md)
        self.assertIn('Hb 8.4 g/dL', md)
        self.assertIn('PSL = prednisolone', md)

        ok_res = sio.check_facts_against_manuscript(facts, '血液検査でHb 8.4 g/dL、Cr 1.9 mg/dL。PSLを開始した。')
        self.assertTrue(ok_res['ok'])

        ng_res = sio.check_facts_against_manuscript(facts, '血液検査でHb 8.4 g/dL、Cr 2.5 mg/dL。')
        self.assertFalse(ng_res['ok'])
        self.assertEqual(len(ng_res['missing_numbers']), 1)
        self.assertEqual(ng_res['missing_numbers'][0]['label'], 'Cr')
        self.assertEqual(len(ng_res['missing_abbreviations']), 1)

    def test_tracker_validate_and_render_cli(self):
        tracker = {
            'items': [
                {
                    'id': 'R1-1',
                    'reviewer': 'Rev 1',
                    'summary': '鑑別疾患の追加',
                    'action': '採用(考察第2段落へ2文追記)',
                    'location': '[要実測: Word PDF で確認]',
                    'rejected_or_locked': '追加検査は未施行のため推測は書かない',
                }
            ]
        }
        self.assertEqual(sio.validate_tracker(tracker), [])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'tracker.json'
            p.write_text(json.dumps(tracker, ensure_ascii=False), encoding='utf-8')
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = sio.main(['render-tracker', str(p)])
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn('| R1-1 | Rev 1 | 鑑別疾患の追加 |', out)


if __name__ == '__main__':
    unittest.main()
