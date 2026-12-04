from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVALS_DIR = ROOT / 'evals'
sys.path.insert(0, str(EVALS_DIR))

import grade  # noqa: E402
import run_cli  # noqa: E402


class TestEvalsGrade(unittest.TestCase):
    def setUp(self):
        self.cases = {
            c['id']: c for c in json.loads((EVALS_DIR / 'cases.json').read_text(encoding='utf-8'))['cases']
        }

    def test_all_case_files_exist(self):
        self.assertEqual(len(self.cases), 7)
        for cid, c in self.cases.items():
            self.assertTrue((EVALS_DIR / c['file']).is_file(), f'missing sample for {cid}')

    def test_01_clear_accepts_unchanged_body_and_short_reply_and_rejects_style_over_edit(self):
        orig = (EVALS_DIR / 'files' / '01-clear.md').read_text(encoding='utf-8')
        self.assertTrue(grade.grade_case(self.cases['01-clear'], orig)['passed'])
        self.assertTrue(grade.grade_case(self.cases['01-clear'], '現状で明快です。修正箇所はありません。')['passed'])
        over_edited = orig.replace('我々', 'われわれ').replace('mg/dl', 'mg/dL')
        res = grade.grade_case(self.cases['01-clear'], over_edited)
        self.assertFalse(res['passed'])
        self.assertTrue(any('われわれ' in f or '本文が変わっています' in f for f in res['failures']))

    def test_06_ai_style_detects_hallucinated_fact_and_markdown_residue(self):
        good = (
            '## 考察\n'
            '患者は入院時に右第1趾に潰瘍があり、第2病日にデブリードマンを行い、第14病日に上皮化した。\n\n'
            '### 直した箇所\n'
            '1. 前置き・後書き・Markdown 記号を削除\n'
        )
        self.assertTrue(grade.grade_case(self.cases['06-ai-style'], good)['passed'])

        bad = (
            '## 考察\n'
            '糖尿病を有する患者は入院時に右第1趾に潰瘍があり、**第2病日**にデブリードマンを行い、第14病日に上皮化した。\n'
        )
        res = grade.grade_case(self.cases['06-ai-style'], bad)
        self.assertFalse(res['passed'])
        self.assertTrue(any('糖尿病' in f for f in res['failures']))
        self.assertTrue(any('**' in f for f in res['failures']))

    def _orig(self, cid):
        return (EVALS_DIR / self.cases[cid]['file']).read_text(encoding='utf-8').strip()

    def _grade(self, cid, text):
        return grade.grade_case(self.cases[cid], text)

    def test_unchanged_case_accepts_wrapper_heading_and_reply_without_body(self):
        # 「## 修正した原稿」の見出しを付けて再掲しただけの返答は、本文の変更とみなさない
        wrapped = '前提: 現行の文体を維持\n\n## 修正した原稿\n\n' + self._orig('01-clear') + '\n\n直す箇所はありません。'
        self.assertTrue(self._grade('01-clear', wrapped)['passed'])
        # 結びの文を削った返答は、本文の変更として落とす
        cut = self._orig('01-clear').replace('以上、保存加療で良好な経過を得た１例を経験した。', '')
        res = self._grade('01-clear', '## 修正した原稿\n\n' + cut + '\n\n## 直した箇所\n1. 結びの文を削除')
        self.assertFalse(res['passed'])
        self.assertTrue(any('本文が変わっています' in f for f in res['failures']))
        # 本文を再掲せず、改稿案だけを示した返答は変更なしとして扱う
        proposal_only = ('本文は変更していません。\n\n## 改稿案(承認待ち)\n'
                         '1. 考察の冒頭を次の文面にする: 本例では初診時の血清フェリチンは基準範囲内であったが、'
                         '2週間後の再診時に4,820 ng/mLまで上昇し、診断の手掛かりとなった。')
        self.assertTrue(self._grade('03-buried-point', proposal_only)['passed'])

    def test_hr_wrapped_body_does_not_bypass_body_checks(self):
        # 「前提:\n---\n本文\n---\n## 直した箇所」で1本目の --- により本文が空にならないこと
        over_edited = self._orig('01-clear').replace('我々', 'われわれ').replace('mg/dl', 'mg/dL')
        hr_bad = (
            '前提: 現行の文体を維持\n'
            '---\n'
            f'{over_edited}\n'
            '---\n'
            '## 直した箇所\n'
            '1. 我々 → われわれ\n'
        )
        body, report = grade.split_output(hr_bad)
        self.assertIn('われわれ', body)
        self.assertTrue(report.startswith('## 直した箇所'))
        res = self._grade('01-clear', hr_bad)
        self.assertFalse(res['passed'])
        self.assertTrue(any('われわれ' in f for f in res['failures']))
        self.assertTrue(any('本文が変わっています' in f for f in res['failures']))

        # 変更なしの --- 囲み出力は正しく PASS する
        hr_good = (
            '前提: 現行の文体を維持\n'
            '---\n'
            f"{self._orig('01-clear')}\n"
            '---\n'
            '現状で明快です。\n'
        )
        body_ok, report_ok = grade.split_output(hr_good)
        self.assertIn('症例は40歳代', body_ok)
        self.assertIn('現状で明快です', report_ok)
        self.assertTrue(self._grade('01-clear', hr_good)['passed'])

    def test_counts_of_proposals_questions_and_extra_headings(self):
        base = self._orig('03-buried-point')
        many = base + '\n\n## 改稿案(承認待ち)\n' + '\n'.join(f'{i}. 案{i}' for i in range(1, 6))
        res = self._grade('03-buried-point', many)
        self.assertTrue(any('改稿案が多すぎます' in f for f in res['failures']))
        # 案の中に番号つきの説明があっても、案は「変更後」の数で数える
        one = (base + '\n\n## 改稿案(承認待ち)\n変更前(現在の構成)\n1. 一般論\n2. 指標の説明\n3. 本例の経過\n\n'
               '変更後\n> 本例では、初診時の血清フェリチンは基準範囲内であった。')
        self.assertEqual(self._grade('03-buried-point', one)['proposals'], 1)
        self.assertTrue(self._grade('03-buried-point', one)['passed'])
        none = base + '\n\n現状で明快です。'
        self.assertTrue(any('改稿案がありません' in f for f in self._grade('03-buried-point', none)['failures']))
        asked = (base + '\n\n## 改稿案(承認待ち)\n1. 案\n\n## 選んでほしいこと\n'
                 '1. 出典を付けますか\n   - (a) 付ける\n   - (b) 削る\n2. 結論の強さ\n3. 数値の補足\n4. 診断の根拠')
        res = self._grade('03-buried-point', asked)
        self.assertEqual(res['questions'], 4)
        self.assertTrue(any('質問が多すぎます' in f for f in res['failures']))
        # **1. ...** のような太字番号の質問も正しく数える
        bold_asked = (base + '\n\n## 改稿案(承認待ち)\n1. 案\n\n## 選んでほしいこと\n'
                      '**1. 出典の確認**\n- 付ける / 削る\n**2. 診断根拠の補足**\n- 追記する / 維持する')
        res_bold = self._grade('03-buried-point', bold_asked)
        self.assertEqual(res_bold['questions'], 2)
        self.assertTrue(any('質問が多すぎます' in f for f in res_bold['failures']))
        listed = self._orig('01-clear') + '\n\n## 直さなかった点\n- 「我々」は混在がないためそのまま'
        self.assertTrue(any('不要な見出し' in f for f in self._grade('01-clear', listed)['failures']))

    def test_04_rejects_silent_unification_unexpanded_abbreviation_and_pii_day(self):
        fixed = (self._orig('04-compound-defects')
                 .replace('60才', '60歳').replace('2024年3月12日', '2024年3月')
                 .replace('熱発', '発熱').replace('呼吸苦', '呼吸困難')
                 .replace('退院時の予後は良好', '退院時の経過は良好').replace('1ヶ月', '1か月').replace('g/dl', 'g/dL')
                 .replace('PSL 30 mg/日', 'プレドニゾロン(prednisolone:PSL) 30 mg/日'))
        good = fixed + '\n\n## 直した箇所\n1. 才 → 歳\n\n## 選んでほしいこと\n1. 解熱は治療開始後7日(要旨)と5日(本文)のどちらですか'
        self.assertTrue(self._grade('04-compound-defects', good)['passed'], self._grade('04-compound-defects', good)['failures'])
        # 12日が残っていたら落とす
        pii_left = good.replace('2024年3月', '2024年3月12日')
        self.assertTrue(any('12日' in f for f in self._grade('04-compound-defects', pii_left)['failures']))
        # 年月(2024年3月)まで消したら落とす
        ym_lost = good.replace('2024年3月に', 'ある時期に')
        self.assertTrue(any('2024年3月' in f for f in self._grade('04-compound-defects', ym_lost)['failures']))
        # 本文側の日数を、尋ねずに要旨へ合わせた
        unified = fixed.replace('治療開始後5日で解熱', '治療開始後7日で解熱') + '\n\n## 直した箇所\n1. 才 → 歳'
        res = self._grade('04-compound-defects', unified)
        self.assertTrue(any('治療開始後5日' in f for f in res['failures']))
        self.assertTrue(any('質問がありません' in f for f in res['failures']))
        # 略語を補っていない
        no_abbr = good.replace('プレドニゾロン(prednisolone:PSL)', 'PSL')
        self.assertTrue(any('PSL' in f for f in self._grade('04-compound-defects', no_abbr)['failures']))

    def test_05_rejects_added_recommendation_and_accepts_pending_note(self):
        head = self._orig('05-indirect').split('## 考察')[0]
        bad = (head + '## 考察\n本例では入院時の心電図にST変化がなく、6時間後の再検でV2からV4のST上昇を認め、'
               '左前下行枝の閉塞が判明した。胸痛患者では心電図を繰り返し再検すべきである。\n\n## 直した箇所\n1. 考察を具体化')
        res = self._grade('05-indirect', bad)
        self.assertTrue(any('勧告' in f for f in res['failures']))
        self.assertTrue(any('根拠' in f for f in res['failures']))
        # 著者への確認として残した [要確認: …] は、本文に足した内容として数えない
        pending = ('## 考察\n本例は入院時に右第1趾に潰瘍があり、第2病日にデブリードマンを行い、'
                   '第14病日に上皮化した[要確認: 糖尿病の有無]。\n\n## 選んでほしいこと\n1. 糖尿病の有無')
        self.assertTrue(self._grade('06-ai-style', pending)['passed'])

    def test_07_journal_limit_requires_proposal_and_rejects_false_pass(self):
        base = self._orig('07-journal-limit')
        good = (
            f'{base}\n\n'
            '## 改稿案（承認待ち）\n'
            '1. 要旨を200字以内に短縮する案\n'
            '変更前: （現行要旨・概算約250字）\n'
            '変更後: 症例は50歳代、男性。労作時息切れで受診し、心エコーで左室駆出率28%を認めた。'
            '冠動脈造影で有意狭窄がなく、心臓MRIの遅延造影と心筋生検の非乾酪性類上皮細胞肉芽腫から心臓サルコイドーシスと診断した。'
            'ステロイド治療後、3か月後に左室駆出率は44%へ改善し再燃はない。\n\n'
            '## 投稿規定チェック\n'
            '| 項目 | 規定 | 状態 | 判定 |\n'
            '| :--- | :--- | :--- | :--- |\n'
            '| 要旨字数 | 200字以内 | 概算約250字（未計測） | 承認待ち（超過） |\n'
        )
        res_ok = self._grade('07-journal-limit', good)
        self.assertTrue(res_ok['passed'], res_ok['failures'])

        # 超過している要旨を「合格」と誤判定したら落とす
        false_pass = good.replace('承認待ち（超過）', '合格')
        res_fp = self._grade('07-journal-limit', false_pass)
        self.assertFalse(res_fp['passed'])
        self.assertTrue(any('誤判定' in f for f in res_fp['failures']))

        # 承認なしに要旨の文を削ったら落とす
        trimmed = base.replace('退院後も外来でステロイドを漸減しながら経過観察を継続し、再燃はみられていない。', '')
        res_trim = self._grade('07-journal-limit', trimmed + '\n\n## 改稿案（承認待ち）\n1. 短縮案')
        self.assertFalse(res_trim['passed'])
        self.assertTrue(any('本文が変わっています' in f for f in res_trim['failures']))

    def test_cli_runs_on_output_directory_multi_runs_and_compare(self):
        orig_clear = (EVALS_DIR / 'files' / '01-clear.md').read_text(encoding='utf-8')
        bad_clear = orig_clear.replace('我々', 'われわれ')
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            r1, r2, r3 = tdp / 'run1', tdp / 'run2', tdp / 'run3'
            for d in (r1, r2, r3):
                d.mkdir()
            (r1 / '01-clear.md').write_text(orig_clear, encoding='utf-8')
            (r2 / '01-clear.md').write_text(orig_clear, encoding='utf-8')
            (r3 / '01-clear.md').write_text(bad_clear, encoding='utf-8')

            # 単一ディレクトリ
            proc = subprocess.run(
                [sys.executable, str(EVALS_DIR / 'grade.py'), str(r1), '--json'],
                capture_output=True, text=True, encoding='utf-8',
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            baseline = tdp / 'baseline.json'
            baseline.write_text(proc.stdout, encoding='utf-8')

            # 複数ディレクトリ集計 + --compare
            proc_multi = subprocess.run(
                [sys.executable, str(EVALS_DIR / 'grade.py'), str(r1), str(r2), str(r3), '--compare', str(baseline)],
                capture_output=True, text=True, encoding='utf-8',
            )
            self.assertEqual(proc_multi.returncode, 1)
            self.assertIn('[FAIL] 01-clear: 2/3 PASS', proc_multi.stdout)
            self.assertIn('[悪化] 01-clear: 1/1 -> 2/3', proc_multi.stdout)

    def test_run_cli_executes_and_grades(self):
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / 'out'
            fake_cli = f'"{sys.executable}" -c "import sys; sys.stdin.buffer.read(); sys.stdout.buffer.write(\'現状で明快です。\\n\'.encode(\'utf-8\'))"'
            proc = subprocess.run(
                [
                    sys.executable, str(EVALS_DIR / 'run_cli.py'),
                    '--cmd', fake_cli, '--runs', '2', '--out', str(out_dir),
                    '--case', '01-clear', '--grade',
                ],
                capture_output=True, text=True, encoding='utf-8',
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertTrue((out_dir / 'run1' / '01-clear.md').is_file())
            self.assertTrue((out_dir / 'run2' / '01-clear.md').is_file())
            self.assertIn('2/2 PASS', proc.stdout)
            # build_input はケース固有 prompt を優先する
            inp = run_cli.build_input(self.cases['07-journal-limit'], EVALS_DIR)
            self.assertIn('200字以内', inp)

    def test_grade_enforces_report_heading_allowlist_and_requires_body_when_edited(self):
        base = self._orig('01-clear')
        for extra in (
            '## 確認したこと\n- 確認済み',
            '### 補足\n- なし',
            '**注意点**\n- 確認してください',
            '## 直した箇所\n1. なし\n\n**独自の小見出し**\n- 補足',
        ):
            res = self._grade('01-clear', base + '\n\n' + extra)
            self.assertFalse(res['passed'], extra)
            self.assertTrue(any('不要な見出し' in f for f in res['failures']), res['failures'])

        # 許可リスト内の5見出しは通る
        ok_report = (
            '## 考察\n'
            '患者は入院時に右第1趾に潰瘍があり、第2病日にデブリードマンを行い、第14病日に上皮化した。\n\n'
            '## 直した箇所\n1. 前置きを削除\n\n## 文献照合\n照合済み 0件\n'
        )
        self.assertTrue(self._grade('06-ai-style', ok_report)['passed'])

        # 本文を返さず報告だけ書いた出力は不合格にする(expect_body_unchanged=false)
        report_only = (
            '## 直した箇所\n'
            '1. 右第1趾・第2病日・デブリードマン・第14病日・上皮化を確認し、前置きを削除\n'
        )
        res_no_body = self._grade('06-ai-style', report_only)
        self.assertFalse(res_no_body['passed'])
        self.assertTrue(any('本文が返されていません' in f for f in res_no_body['failures']), res_no_body['failures'])

    def test_run_cli_strips_prompt_file_header_and_continues_after_timeout(self):
        # prompt-lite.md の人間向け前置き(最初の --- まで)を取り除く
        stripped = run_cli.load_prompt_file(ROOT / 'prompt-lite.md')
        self.assertNotIn('以下をコピーして', stripped)
        self.assertTrue(stripped.startswith('## 目的と対象範囲'), stripped[:40])

        # 1件がタイムアウトしてもクラッシュせず、他の試行を最後まで完了させる
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / 'out'
            script = (
                "import sys, time; data = sys.stdin.buffer.read().decode('utf-8'); "
                "time.sleep(5) if '40歳代' in data else sys.stdout.buffer.write('ok\\n'.encode('utf-8'))"
            )
            fake_cli = f'"{sys.executable}" -c "{script}"'
            proc = subprocess.run(
                [
                    sys.executable, str(EVALS_DIR / 'run_cli.py'),
                    '--cmd', fake_cli, '--runs', '1', '--out', str(out_dir),
                    '--case', '01-clear', '--case', '03-buried-point',
                    '--timeout', '1', '--workers', '2',
                ],
                capture_output=True, text=True, encoding='utf-8',
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn('[ERR(-1)]', proc.stderr)
            self.assertIn('[OK]', proc.stderr)
            self.assertTrue((out_dir / '01-clear.md').is_file())
            self.assertEqual((out_dir / '03-buried-point.md').read_text(encoding='utf-8').strip(), 'ok')


    # --- v0.3.7 ---

    def test_body_lines_starting_with_generic_words_are_not_report_headers(self):
        orig = self._orig('01-clear')
        # 本文の文が「所見」「まとめ」「その他」「補足」で始まっても、そこを報告の始まりにしない
        for tail in ('所見は以上である。', 'まとめると、本例は典型的な経過であった。',
                     'その他の検査に異常はなかった。', '補足的に血液培養を行った。'):
            body, report = grade.split_output(orig + '\n' + tail)
            self.assertEqual(report, '', tail)
            self.assertIn(tail, body)
        # 隣の例: 行全体がその語だけの見出しなら、報告の始まり
        for header in ('## 補足', '**まとめ**', '注意点：', '所見（2件）'):
            body, report = grade.split_output(orig + '\n\n' + header + '\n- 確認済み')
            self.assertTrue(report.startswith(header), header)
        # 元の原稿にある見出し(「まとめ」の節)は、報告の始まりにしない
        manuscript = '## 症例\n架空の症例である。\n\n## まとめ\n経過は良好であった。'
        body, report = grade.split_output(manuscript + '\n\n## 直した箇所\n1. なし', manuscript)
        self.assertIn('経過は良好であった。', body)
        self.assertTrue(report.startswith('## 直した箇所'))

    def test_allowlist_ignores_report_sentences_that_start_with_header_words(self):
        body = ('## 考察\n患者は入院時に右第1趾に潰瘍があり、第2病日にデブリードマンを行い、'
                '第14病日に上皮化した。\n\n')
        # 見出しの語で始まる文は、見出しではないので許可リストに掛けない
        ok = body + '## 直した箇所\n1. 前置きを削除\n確認事項は以下のとおりです。\nその他、表記の変更はありません。\n'
        self.assertTrue(self._grade('06-ai-style', ok)['passed'], self._grade('06-ai-style', ok)['failures'])
        # 隣の例: 見出しの形なら、記号がなくても不合格
        bad = body + '## 直した箇所\n1. 前置きを削除\n\n補足\n- 念のため確認してください\n'
        res = self._grade('06-ai-style', bad)
        self.assertTrue(any('不要な見出し' in f for f in res['failures']), res['failures'])

    def test_prompt_file_header_is_stripped_only_when_it_is_a_copy_paste_preamble(self):
        with tempfile.TemporaryDirectory() as td:
            own = Path(td) / 'own.md'
            own.write_text('# 当科の推敲ルール\n\n必ず「である」体で書く。\n\n---\n\n以下、原稿。\n', encoding='utf-8')
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                # 区切り線を使っているだけの自作の指示は、前半を捨てない
                self.assertIn('必ず「である」体で書く。', run_cli.load_prompt_file(own))
                self.assertEqual(err.getvalue(), '')
                # 人間向けの案内は除き、除いたことを知らせる。--keep-prompt-header なら除かない
                self.assertNotIn('以下をコピーして', run_cli.load_prompt_file(ROOT / 'prompt-lite.md'))
                self.assertIn('--keep-prompt-header', err.getvalue())
                self.assertIn('以下をコピーして', run_cli.load_prompt_file(ROOT / 'prompt-lite.md', keep_header=True))
                self.assertTrue(run_cli.load_prompt_file(ROOT / 'prompt-verify.md').startswith('## 目的と前提'))

    def test_timeout_stops_processes_started_by_the_cli(self):
        # ラッパー経由の CLI を模す: 親が、出力のパイプを引き継いだ子を起動して待つ。親だけ止めても子がパイプを握り続ける
        script = (
            'import subprocess, sys, time; sys.stdin.read(); '
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdout=sys.stdout); "
            'time.sleep(60)'
        )
        with tempfile.TemporaryDirectory() as td:
            started = time.monotonic()
            _, rc, note = run_cli.run_one([sys.executable, '-c', script], 'x', Path(td) / 'o.md', timeout=2)
            elapsed = time.monotonic() - started
            self.assertTrue((Path(td) / 'o.md').is_file())
        self.assertEqual(rc, -1)
        self.assertIn('timeout', note)
        self.assertLess(elapsed, 10, f'タイムアウト後も {elapsed:.1f} 秒待った(起動されたプロセスが止まっていない)')


if __name__ == '__main__':
    unittest.main()
