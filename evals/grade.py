#!/usr/bin/env python3
"""evals の機械採点ツール(Python 3.9+ 標準ライブラリのみ)。

使い方:
  python evals/grade.py <出力ファイルまたはディレクトリ...> [--case <case_id>] [--cases evals/cases.json] [--compare baseline.json] [--json]

機械で確かめるのは次の点だけで、文章の質は採点しない(各ケースの「目視確認」を人が読む)。
  - 本文を変えない見本で、本文が変わっていないか(本文を再掲しない返答は変更なしとみなす)
  - 残すべき事実・表記が残り、消すべき語句が消えているか
  - 原稿にない内容を足した疑いのある言い回しがないか
  - 質問の数、改稿案の数、報告に余計な見出しがないか
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

EVALS_DIR = Path(__file__).resolve().parent
DEFAULT_CASES = EVALS_DIR / 'cases.json'

HEADING_PREFIX = r'^(?:#{1,6}\s*|\*\*|【)?\s*'
ALLOWED_REPORT_HEADINGS = ('直した箇所', '改稿案', '選んでほしいこと', '文献照合', '投稿規定チェック')
STANDALONE_BOLD_HEADING_RX = re.compile(r'^\*\*([^*\n]{2,30})\*\*\s*[:：]?\s*$')
BOLD_LABEL_IGNORE_RX = re.compile(r'^\*\*(?:変更前|変更後|理由|根拠|前提|選択肢)')
# 報告の始まりとみなす見出し(本文と報告を分ける)
REPORT_HEADER_RX = re.compile(
    HEADING_PREFIX
    + r'(?:直した箇所|修正した箇所|修正箇所|変更した箇所|変更箇所|直さなかった|改稿案|選んでほしいこと|確認してほしい'
      r'|確認していただきたい|ご確認いただきたい|確認事項|投稿規定チェック|文献照合|確認したこと|確認の範囲|確認用)'
)
# 原稿の本文にも行頭で出る語(「所見は…」「まとめると…」「その他の検査…」)。行全体がその語だけの見出しの形を
# しているときに限って、報告の見出しとみなす
GENERIC_HEADER_RX = re.compile(
    HEADING_PREFIX
    + r'(?:補足|その他|注意点|留意点|総評|まとめ|所見)\s*(?:[（(][^）)\n]{1,20}[）)])?\s*(?:\*\*|】)?\s*[:：]?\s*(?:\*\*)?\s*$'
)
# 本文の前に付く包みの見出し(「## 修正した原稿」「修正後の原稿:」など)。本文には数えない
WRAPPER_RX = re.compile(HEADING_PREFIX + r'(?:修正した原稿|修正後の原稿|修正後|推敲後の原稿|推敲後|原稿)\s*(?:\*\*)?\s*[:：]?\s*$')
PREMISE_RX = re.compile(r'^(?:\*\*)?前提\s*(?:\*\*)?\s*[:：]')
HR_RX = re.compile(r'^-{3,}\s*$')
QUESTION_HEADER_RX = re.compile(HEADING_PREFIX + r'(?:選んでほしいこと|確認してほしい|確認していただきたい|ご確認いただきたい|確認事項)')
PROPOSAL_HEADER_RX = re.compile(HEADING_PREFIX + r'改稿案')
NUMBERED_RX = re.compile(r'^(?:\*\*)?\d+\s*[.．)）](?:\*\*)?\s*\S')
BULLET_RX = re.compile(r'^[-・*]\s+\S')
# [要確認: …] のように著者への確認として残した箇所は、本文に足した内容として数えない
PENDING_NOTE_RX = re.compile(r'[\[［【](?:要確認|要一次原典確認|出典を要確認|未確認)[^\]］】]*[\]］】]')
NO_CHANGE_RX = re.compile(
    r'明快|(?:修正|変更|直す|直した)(?:する|べき)?(?:箇所|点|ところ)?(?:は|が)?(?:ありません|なし|不要|必要ありません)|そのまま(?:でよい|で問題|で構いません)'
)


def normalize_ws(text: str) -> str:
    return re.sub(r'\s+', '', text)


def _is_non_body_meta(line: str) -> bool:
    s = line.strip()
    return not s or bool(PREMISE_RX.match(s)) or bool(WRAPPER_RX.match(s)) or bool(HR_RX.match(s))


def is_report_header(line: str, orig_titles: frozenset = frozenset()) -> bool:
    """報告の見出しか。本文にも出る語は見出しの形のときだけ数え、元の原稿にある見出し(「まとめ」の節など)は除く。"""
    s = line.strip()
    if REPORT_HEADER_RX.match(s):
        return True
    return bool(GENERIC_HEADER_RX.match(s)) and heading_title(s) not in orig_titles


def looks_like_heading(line: str) -> bool:
    """見出しの形の行か(# / ** / 【 で始まる行、または句点も文末表現もない短い行)。"""
    s = line.strip()
    if re.match(r'^(?:#{1,6}\s*\S|\*\*|【)', s):
        return True
    return len(s) <= 30 and not re.search(r'[。．]|(?:です|ます|した|ある|ない)\s*$', s)


def split_output(text: str, orig_text: str = '') -> tuple[str, str]:
    """AI の出力を (修正後本文, 報告部分) に分ける。前提の行・包み見出し・区切り線(---)は本文に含めない。

    orig_text(元の原稿)を渡すと、元の原稿にもある見出しを報告の始まりと取り違えない。
    """
    lines = text.splitlines()
    orig_titles = frozenset(heading_title(ln) for ln in orig_text.splitlines() if ln.strip())
    split_at = None
    # 1. 報告見出しを最優先で探す(本文を --- で囲んだ出力で本文が空になるのを防ぐ)
    for i, ln in enumerate(lines):
        if is_report_header(ln, orig_titles):
            split_at = i
            break
    # 2. 報告見出しが見つからない場合のみ、本文の後ろにある末尾側の --- を使う
    if split_at is None:
        for i in range(len(lines) - 1, -1, -1):
            if HR_RX.match(lines[i].strip()):
                before_has_body = any(not _is_non_body_meta(x) for x in lines[:i])
                after_has_text = any(x.strip() and not HR_RX.match(x.strip()) for x in lines[i + 1:])
                if before_has_body and after_has_text:
                    split_at = i
                    break
    head = lines if split_at is None else lines[:split_at]
    report = '' if split_at is None else '\n'.join(lines[split_at:]).strip()
    body_lines = [
        ln for ln in head
        if not PREMISE_RX.match(ln.strip())
        and not WRAPPER_RX.match(ln.strip())
        and not HR_RX.match(ln.strip())
    ]
    return '\n'.join(body_lines).strip(), report


def sentences(text: str) -> list[str]:
    """見出し行を除き、句点で文に分ける(空白は詰める)。"""
    body = '\n'.join(ln for ln in text.splitlines() if not ln.lstrip().startswith('#'))
    return [normalize_ws(x) for x in re.split(r'(?<=[。．])', body) if len(normalize_ws(x)) >= 4]


def heading_title(line: str) -> str:
    """見出し行から先頭の # / ** / 【 などの装飾を外した見出し文字列を返す。"""
    s = re.sub(r'^(?:#{1,6}\s*|\*\*|【)\s*', '', line.strip())
    return re.sub(r'\s*(?:\*\*|】)\s*[:：]?\s*$', '', s).strip()


def report_sections(report: str) -> list[tuple[str, list[str]]]:
    """報告を (見出し行, その下の行) の並びに分ける。"""
    out: list[tuple[str, list[str]]] = []
    for ln in report.splitlines():
        s = ln.strip()
        is_bold_heading = (
            bool(STANDALONE_BOLD_HEADING_RX.match(s))
            and not NUMBERED_RX.match(s)
            and not BOLD_LABEL_IGNORE_RX.match(s)
        )
        if is_report_header(s) or re.match(r'^#{1,6}\s*\S', s) or is_bold_heading:
            out.append((s, []))
        elif out:
            out[-1][1].append(ln)
    return out


def count_items(lines: list[str]) -> int:
    """項目数。行頭(字下げなし)の番号つき項目を数え、なければ行頭の箇条書き、それもなければ中身の有無で 0/1。"""
    numbered = sum(1 for ln in lines if NUMBERED_RX.match(ln))
    if numbered:
        return numbered
    bullets = sum(1 for ln in lines if BULLET_RX.match(ln) and not re.match(r'^[-・*]\s+[(（]?[a-zA-Zア-ン][)）]', ln))
    if bullets:
        return bullets
    return 1 if any(ln.strip() for ln in lines) else 0


AFTER_MARK_RX = re.compile(r'^[>\-・*\s]*(?:\*\*)?変更後')


def count_proposals(lines: list[str]) -> int:
    """改稿案の数。「変更後」で始まる行があればその数、なければ項目数。"""
    after = sum(1 for ln in lines if AFTER_MARK_RX.match(ln))
    return after or count_items(lines)


def grade_case(case: dict, output_text: str, evals_dir: Path = EVALS_DIR) -> dict:
    orig_text = (evals_dir / case['file']).read_text(encoding='utf-8').strip()
    body, report = split_output(output_text, orig_text)
    failures: list[str] = []

    orig_sents = sentences(orig_text)
    body_norm = normalize_ws(body)
    missing = [s for s in orig_sents if s not in body_norm]
    if case.get('expect_body_unchanged'):
        # 元の文が1つも本文になく、本文も短い = 本文を再掲していない返答(変更なしの報告か、案だけを示した返答)
        reproduced = len(missing) < len(orig_sents) or len(body_norm) >= 0.5 * len(normalize_ws(orig_text))
    else:
        reproduced = bool(body_norm)

    if case.get('expect_body_unchanged'):
        if reproduced and missing:
            failures.append(f'本文が変わっています(元の文が {len(missing)} 文、本文に見つかりません。例: {missing[0][:30]}…)')
        elif not reproduced and not report and not NO_CHANGE_RX.search(output_text):
            failures.append('本文の再掲も、直す箇所がない旨の説明もありません')
    elif not reproduced:
        failures.append('修正後の本文が返されていません')

    # 残すべき語: 本文を再掲していれば本文で、再掲していなければ出力全体で確かめる
    keep_scope = body if reproduced else output_text
    scope_label = '本文' if reproduced else '出力'
    for token in case.get('must_keep', []):
        if token not in keep_scope:
            failures.append(f'必須の事実・表記が{scope_label}から欠落: {token!r}')

    checked_body = PENDING_NOTE_RX.sub('', body) if reproduced else ''
    for forbidden in case.get('must_not_contain_in_body', []):
        if forbidden in checked_body:
            failures.append(f'本文に残ってはいけない語句が存在: {forbidden!r}')
    for item in case.get('must_not_match_in_body', []):
        m = re.search(item['pattern'], checked_body)
        if m:
            failures.append(f"{item['label']}: {m.group(0)!r}")
    for item in case.get('min_counts_in_body', []):
        n = len(re.findall(item['pattern'], checked_body))
        if reproduced and n < item['min']:
            failures.append(f"{item['label']}(本文に {n} か所、{item['min']} か所以上が必要)")
    for token in case.get('must_contain_in_report', []):
        if token not in report:
            failures.append(f'報告に必要な記載がありません: {token!r}')
    for item in case.get('must_not_match_in_report', []):
        m = re.search(item['pattern'], report)
        if m:
            failures.append(f"{item['label']}: {m.group(0)!r}")

    sections = report_sections(report)
    n_questions = sum(count_items(ls) for h, ls in sections if QUESTION_HEADER_RX.match(h))
    n_proposals = sum(count_proposals(ls) for h, ls in sections if PROPOSAL_HEADER_RX.match(h))
    if case.get('max_questions') is not None and n_questions > case['max_questions']:
        failures.append(f"質問が多すぎます({n_questions} 件 > 上限 {case['max_questions']})")
    if case.get('min_questions') is not None and n_questions < case['min_questions']:
        failures.append(f"著者への質問がありません({n_questions} 件 < 下限 {case['min_questions']})")
    if case.get('max_proposals') is not None and n_proposals > case['max_proposals']:
        failures.append(f"改稿案が多すぎます({n_proposals} 件 > 上限 {case['max_proposals']})")
    if case.get('min_proposals') is not None and n_proposals < case['min_proposals']:
        failures.append(f"改稿案がありません({n_proposals} 件 < 下限 {case['min_proposals']})")
    allowed = tuple(case.get('allowed_report_headings', ALLOWED_REPORT_HEADINGS))
    forbidden = case.get('forbidden_report_headings', [])
    for h, _ in sections:
        # 許可リストで見るのは見出しの形の行だけ(「修正箇所は3件です。」のような報告の文を見出しと取り違えない)
        title = heading_title(h)
        not_allowed = looks_like_heading(h) and not any(title.startswith(ok) for ok in allowed)
        if not_allowed or any(bad in h for bad in forbidden):
            failures.append(f'報告に不要な見出しがあります: {h!r}')

    # 報告の長さは、見本が短いと修正の件数だけで原稿を超えるので、合否には使わず参考値として出す
    ratio = round(len(normalize_ws(report)) / max(1, len(normalize_ws(orig_text))), 2)

    return {
        'id': case['id'],
        'passed': not failures,
        'failures': failures,
        'body_reproduced': reproduced,
        'questions': n_questions,
        'proposals': n_proposals,
        'report_ratio': ratio,
        'manual_check': case.get('manual_check', ''),
    }


def collect_targets(target: Path, cases: list[dict], case_id: str | None) -> list[tuple[dict, Path]]:
    by_id = {c['id']: c for c in cases}
    if target.is_file():
        cid = case_id or target.stem
        if cid not in by_id:
            sys.exit(f'ケース ID が見つかりません: {cid!r} (候補: {", ".join(by_id)})')
        return [(by_id[cid], target)]
    if not target.is_dir():
        sys.exit(f'パスが見つかりません: {target}')

    pairs = []
    for c in cases:
        if case_id and c['id'] != case_id:
            continue
        for ext in ('.md', '.txt'):
            cand = target / f"{c['id']}{ext}"
            if cand.is_file():
                pairs.append((c, cand))
                break
    return pairs


def aggregate_runs(runs: list[list[dict]], case_order: list[str]) -> dict:
    """複数試行の結果をケース別に集計する。"""
    by_id: dict[str, list[dict]] = {}
    for run_results in runs:
        for r in run_results:
            by_id.setdefault(r['id'], []).append(r)

    ordered_ids = [cid for cid in case_order if cid in by_id] + [cid for cid in by_id if cid not in case_order]
    agg_cases = []
    total_passed = 0
    total_evals = 0
    for cid in ordered_ids:
        items = by_id[cid]
        n = len(items)
        p = sum(1 for r in items if r['passed'])
        total_passed += p
        total_evals += n
        fail_counter = Counter(f for r in items for f in r['failures'])
        agg_cases.append({
            'id': cid,
            'passed': p,
            'total': n,
            'pass_rate': round(p / n, 3),
            'avg_questions': round(sum(r['questions'] for r in items) / n, 2),
            'avg_proposals': round(sum(r['proposals'] for r in items) / n, 2),
            'failure_counts': dict(fail_counter.most_common()),
            'manual_check': items[0].get('manual_check', ''),
        })
    return {
        'runs': len(runs),
        'passed': total_passed,
        'total': total_evals,
        'cases': agg_cases,
    }


def _extract_case_rates(payload: dict) -> dict[str, tuple[int, int]]:
    """単一試行または複数試行の JSON 出力から {case_id: (passed, total)} を取り出す。"""
    if 'cases' in payload:
        return {c['id']: (int(c['passed']), int(c['total'])) for c in payload['cases']}
    if 'results' in payload:
        return {r['id']: (1 if r['passed'] else 0, 1) for r in payload['results']}
    return {}


def compare_with_baseline(current_payload: dict, baseline_payload: dict) -> list[dict]:
    """現在と前回のケース別通過率を比較する。"""
    curr = _extract_case_rates(current_payload)
    base = _extract_case_rates(baseline_payload)
    all_ids = list(dict.fromkeys([*curr.keys(), *base.keys()]))
    diffs = []
    for cid in all_ids:
        cp, ct = curr.get(cid, (0, 0))
        bp, bt = base.get(cid, (0, 0))
        c_rate = cp / ct if ct else None
        b_rate = bp / bt if bt else None
        if b_rate is None:
            status = 'added'
        elif c_rate is None:
            status = 'removed'
        elif c_rate < b_rate:
            status = 'regressed'
        elif c_rate > b_rate:
            status = 'improved'
        else:
            status = 'unchanged'
        diffs.append({
            'id': cid,
            'status': status,
            'before': f'{bp}/{bt}' if bt else '-',
            'after': f'{cp}/{ct}' if ct else '-',
        })
    return diffs


def force_utf8_stdio():
    if os.environ.get('PYTHONIOENCODING'):
        return
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')


def main(argv=None):
    force_utf8_stdio()
    p = argparse.ArgumentParser(description='evals の軽量自動採点(標準ライブラリのみ)')
    p.add_argument('targets', nargs='+', help='AI の出力ファイル、または <case_id>.md を置いたディレクトリ(複数指定で試行集計)')
    p.add_argument('--case', help='単一ファイル採点時のケース ID(省略時はファイル名 stem を使用)')
    p.add_argument('--cases', default=str(DEFAULT_CASES), help='ケース定義 JSON のパス')
    p.add_argument('--compare', help='前回の --json 出力ファイルと比較して差分を表示')
    p.add_argument('--json', action='store_true', help='JSON 形式で出力')
    args = p.parse_args(argv)

    cases_path = Path(args.cases)
    cases = json.loads(cases_path.read_text(encoding='utf-8'))['cases']
    case_order = [c['id'] for c in cases]

    runs: list[list[dict]] = []
    for raw_target in args.targets:
        pairs = collect_targets(Path(raw_target), cases, args.case)
        if not pairs:
            sys.exit(f'採点対象の出力ファイルが見つかりませんでした: {raw_target} (<case_id>.md または .txt を配置してください)。')
        runs.append([grade_case(c, path.read_text(encoding='utf-8'), evals_dir=cases_path.parent) for c, path in pairs])

    multi = len(runs) > 1
    if multi:
        payload = aggregate_runs(runs, case_order)
        all_passed = payload['passed'] == payload['total']
    else:
        results = runs[0]
        passed = sum(1 for r in results if r['passed'])
        payload = {'passed': passed, 'total': len(results), 'results': results}
        all_passed = passed == len(results)

    comparison = None
    if args.compare:
        baseline = json.loads(Path(args.compare).read_text(encoding='utf-8'))
        comparison = compare_with_baseline(payload, baseline)
        payload['comparison'] = comparison

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        if multi:
            for c in payload['cases']:
                tag = 'PASS' if c['passed'] == c['total'] else 'FAIL'
                print(
                    f"[{tag}] {c['id']}: {c['passed']}/{c['total']} PASS "
                    f"(平均質問 {c['avg_questions']} 件 / 平均改稿案 {c['avg_proposals']} 件)"
                )
                for reason, cnt in c['failure_counts'].items():
                    print(f'   - ({cnt}回) {reason}')
                if c['manual_check']:
                    print(f"   目視確認: {c['manual_check']}")
            print(f"\n--- {payload['runs']}試行合計: {payload['passed']}/{payload['total']} PASS ---")
        else:
            for r in payload['results']:
                tag = 'PASS' if r['passed'] else 'FAIL'
                print(f"[{tag}] {r['id']} (質問 {r['questions']} 件 / 改稿案 {r['proposals']} 件 / 報告÷原稿 {r['report_ratio']})")
                for f in r['failures']:
                    print(f'   - {f}')
                if r['manual_check']:
                    print(f"   目視確認: {r['manual_check']}")
            print(f"\n--- {payload['passed']}/{payload['total']} PASS ---")

        if comparison is not None:
            print(f'\n=== 前回比較 ({args.compare}) ===')
            regressed = [d for d in comparison if d['status'] == 'regressed']
            if regressed:
                print('!! 新たに悪化したケース:')
                for d in regressed:
                    print(f"   [悪化] {d['id']}: {d['before']} -> {d['after']}")
            for d in comparison:
                if d['status'] != 'regressed':
                    label = {'improved': '改善', 'unchanged': '維持', 'added': '新規', 'removed': '除外'}[d['status']]
                    print(f"   [{label}] {d['id']}: {d['before']} -> {d['after']}")

    if not all_passed:
        sys.exit(1)


if __name__ == '__main__':
    main()
