#!/usr/bin/env python3
"""ronbun-md の中間データ・状態管理用 JSON 検証・照合・レンダリングツール（Python 3.9+ 標準ライブラリのみ）。

用途:
  1. 念入りモード（references/multi-pass.md）の点検結果（audit_findings.json）と
     最終検証結果（verification_result.json）の検証・報告形式への変換。
  2. 査読対応（references/rebuttal-and-audit.md）の事実固定メモ（fact_sheet.json）と
     査読対応トラッカー（rebuttal_tracker.json）の検証・原稿との数値照合・Markdown 出力。

使い方:
  python structured_io.py validate-findings <findings.json>
  python structured_io.py render-findings <findings.json> [--status accepted]
  python structured_io.py validate-verification <verification.json>
  python structured_io.py validate-facts <fact_sheet.json>
  python structured_io.py check-facts <fact_sheet.json> <manuscript> [--json]
  python structured_io.py render-facts <fact_sheet.json>
  python structured_io.py validate-tracker <tracker.json>
  python structured_io.py render-tracker <tracker.json>
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

ALLOWED_CERTAINTY = {'high', 'medium'}
ALLOWED_FINDING_STATUS = {'pending', 'accepted', 'rejected', 'duplicate'}
ALLOWED_TRACKER_ACTIONS = {'採用', '反論', '回答書のみ', 'accept', 'rebut', 'response_only'}
INTERNAL_TERMS_RX = re.compile(
    r'\b(?:WARN|INFO)\b|サブエージェント|点検役|検証役|multi-pass|check_docx\.py|verify_citations\.py'
)


def force_utf8_stdio() -> None:
    if os.environ.get('PYTHONIOENCODING'):
        return
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')


def _normalize_ws(text: str) -> str:
    return re.sub(r'\s+', '', text)


def validate_findings(data: Any) -> list[str]:
    """念入りモード点検結果（audit_findings.json）の検証。"""
    errors: list[str] = []
    if not isinstance(data, dict) or not isinstance(data.get('findings'), list):
        return ['ルートは findings 配列を含む JSON オブジェクトである必要があります']
    seen_ids: set[str] = set()
    for i, item in enumerate(data['findings'], 1):
        if not isinstance(item, dict):
            errors.append(f'findings[{i}] はオブジェクトである必要があります')
            continue
        fid = str(item.get('id') or '').strip()
        if not fid:
            errors.append(f'findings[{i}] に id がありません')
        elif fid in seen_ids:
            errors.append(f'findings[{i}].id={fid!r} が重複しています')
        else:
            seen_ids.add(fid)
        for req in ('section', 'quote', 'issue', 'evidence'):
            if not str(item.get(req) or '').strip():
                errors.append(f'findings[{i}] に必須キー {req} がありません')
        cert = item.get('certainty', 'high')
        if cert not in ALLOWED_CERTAINTY:
            errors.append(f'findings[{i}].certainty={cert!r} は high / medium のみ許可されます')
        st = item.get('status', 'pending')
        if st not in ALLOWED_FINDING_STATUS:
            errors.append(f'findings[{i}].status={st!r} は {sorted(ALLOWED_FINDING_STATUS)} のみ許可されます')
        opts = item.get('options')
        if opts is not None and (not isinstance(opts, list) or not all(str(o).strip() for o in opts)):
            errors.append(f'findings[{i}].options は空でない文字列配列である必要があります')
        for fld in ('issue', 'evidence'):
            val = str(item.get(fld) or '')
            if INTERNAL_TERMS_RX.search(val):
                errors.append(f'findings[{i}].{fld} に内部用語が含まれています')
    return errors


def render_findings(data: dict[str, Any], target_status: str = 'accepted') -> str:
    """採用済み点検指摘を「選んでほしいこと」へ追加できる番号付き Markdown に整形する。"""
    items = [
        f for f in (data.get('findings') or [])
        if target_status == 'all' or f.get('status', 'pending') == target_status
    ]
    if not items:
        return ''
    lines: list[str] = []
    for i, f in enumerate(items, 1):
        sec = str(f.get('section', '')).strip()
        issue = str(f.get('issue', '')).strip()
        ev = str(f.get('evidence', '')).strip()
        opts = [str(o).strip() for o in (f.get('options') or []) if str(o).strip()]
        if not opts:
            opts = ['元データを確認して正しい記載に修正する', '現行の記載を維持する']
        opt_str = ' ／ '.join(f'({chr(65 + j)}) {o}' for j, o in enumerate(opts))
        lines.append(f'{i}. 【{sec}】{issue}（根拠: {ev}）: {opt_str}')
    return '\n'.join(lines) + '\n'


def validate_verification(data: Any) -> list[str]:
    """念入りモード最終検証結果（verification_result.json）の検証。"""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ['ルートは JSON オブジェクトである必要があります']
    if not isinstance(data.get('passed'), bool):
        errors.append('passed は真偽値（true / false）である必要があります')
    for key in ('silent_edits', 'fact_regressions', 'report_errors', 'missing_discrepancies'):
        val = data.get(key)
        if not isinstance(val, list):
            errors.append(f'{key} は配列である必要があります')
    if data.get('passed') is True:
        non_empty = [
            k for k in ('silent_edits', 'fact_regressions', 'report_errors')
            if isinstance(data.get(k), list) and len(data[k]) > 0
        ]
        if non_empty:
            errors.append(f'passed=true ですが問題項目が空ではありません: {", ".join(non_empty)}')
    return errors


def validate_facts(data: Any) -> list[str]:
    """査読対応の事実固定メモ（fact_sheet.json）の検証。"""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ['ルートは JSON オブジェクトである必要があります']
    if not str(data.get('patient_or_cohort') or '').strip():
        errors.append('patient_or_cohort が必要です')
    for list_key in ('timeline', 'key_numbers', 'abbreviations'):
        val = data.get(list_key)
        if val is not None and not isinstance(val, list):
            errors.append(f'{list_key} は配列である必要があります')
    for i, item in enumerate(data.get('key_numbers') or [], 1):
        if not isinstance(item, dict):
            errors.append(f'key_numbers[{i}] はオブジェクトである必要があります')
            continue
        if not str(item.get('label') or '').strip() or not str(item.get('value') or '').strip():
            errors.append(f'key_numbers[{i}] には label と value が必要です')
    for i, item in enumerate(data.get('abbreviations') or [], 1):
        if not isinstance(item, dict):
            errors.append(f'abbreviations[{i}] はオブジェクトである必要があります')
            continue
        if not str(item.get('abbr') or '').strip() or not str(item.get('full') or '').strip():
            errors.append(f'abbreviations[{i}] には abbr と full が必要です')
    return errors


def check_facts_against_manuscript(facts: dict[str, Any], manuscript_text: str) -> dict[str, Any]:
    """fact_sheet.json の主要数値・確定略語が改訂原稿から脱落していないか機械照合する。"""
    norm_body = _normalize_ws(manuscript_text)
    missing_numbers: list[dict[str, Any]] = []
    matched_numbers: list[str] = []
    for item in facts.get('key_numbers') or []:
        label = str(item.get('label', '')).strip()
        value = str(item.get('value', '')).strip()
        unit = str(item.get('unit') or '').strip()
        candidates = [_normalize_ws(f'{value}{unit}'), _normalize_ws(value)]
        if any(c and c in norm_body for c in candidates):
            matched_numbers.append(f'{label}: {value}{(" " + unit) if unit else ""}'.strip())
        else:
            missing_numbers.append({'label': label, 'value': value, 'unit': unit})

    missing_abbrs: list[dict[str, str]] = []
    for item in facts.get('abbreviations') or []:
        abbr = str(item.get('abbr', '')).strip()
        if abbr and abbr not in manuscript_text:
            missing_abbrs.append({'abbr': abbr, 'full': str(item.get('full', '')).strip()})

    return {
        'ok': not missing_numbers and not missing_abbrs,
        'checked_numbers': len(facts.get('key_numbers') or []),
        'matched_numbers': len(matched_numbers),
        'missing_numbers': missing_numbers,
        'missing_abbreviations': missing_abbrs,
    }


def render_facts(facts: dict[str, Any]) -> str:
    """fact_sheet.json を Markdown の Clinical Fact Sheet に変換する。"""
    lines = ['## Clinical Fact Sheet (正本)']
    lines.append(f"- 患者背景・対象: {facts.get('patient_or_cohort', '')}")
    tl = [str(x).strip() for x in (facts.get('timeline') or []) if str(x).strip()]
    if tl:
        lines.append(f"- 時系列: {' / '.join(tl)}")
    nums = []
    for item in facts.get('key_numbers') or []:
        lbl = str(item.get('label', '')).strip()
        val = str(item.get('value', '')).strip()
        unit = str(item.get('unit') or '').strip()
        note = str(item.get('note') or '').strip()
        s = f'{lbl} {val}' + (f' {unit}' if unit else '') + (f' ({note})' if note else '')
        nums.append(s.strip())
    if nums:
        lines.append(f"- 主要数値: {', '.join(nums)}")
    if facts.get('ethics_and_consent'):
        lines.append(f"- 倫理・同意: {facts['ethics_and_consent']}")
    abbrs = [
        f"{a.get('abbr', '')} = {a.get('full', '')}"
        for a in (facts.get('abbreviations') or [])
        if a.get('abbr') and a.get('full')
    ]
    if abbrs:
        lines.append(f"- 確定済み略語: {', '.join(abbrs)}")
    return '\n'.join(lines) + '\n'


def validate_tracker(data: Any) -> list[str]:
    """査読対応トラッカー（rebuttal_tracker.json）の検証。"""
    errors: list[str] = []
    if not isinstance(data, dict) or not isinstance(data.get('items'), list):
        return ['ルートは items 配列を含む JSON オブジェクトである必要があります']
    seen_ids: set[str] = set()
    for i, item in enumerate(data['items'], 1):
        if not isinstance(item, dict):
            errors.append(f'items[{i}] はオブジェクトである必要があります')
            continue
        tid = str(item.get('id') or '').strip()
        if not tid:
            errors.append(f'items[{i}] に id がありません')
        elif tid in seen_ids:
            errors.append(f'items[{i}].id={tid!r} が重複しています')
        else:
            seen_ids.add(tid)
        for req in ('reviewer', 'summary', 'action'):
            if not str(item.get(req) or '').strip():
                errors.append(f'items[{i}] に必須キー {req} がありません')
        act = str(item.get('action') or '').strip()
        if act and not any(act.startswith(a) for a in ALLOWED_TRACKER_ACTIONS):
            errors.append(f'items[{i}].action={act!r} は 採用/反論/回答書のみ のいずれかで始めてください')
    return errors


def render_tracker(data: dict[str, Any]) -> str:
    """rebuttal_tracker.json を Markdown の査読対応トラッカー表に変換する。"""
    lines = [
        '| ID | 査読者 | 指摘要約 | 対応方針 | 改訂箇所(頁・行) | 却下・維持した判断(再提案禁止) |',
        '| :--- | :--- | :--- | :--- | :--- | :--- |',
    ]
    for it in data.get('items') or []:
        row = [
            str(it.get('id', '')),
            str(it.get('reviewer', '')),
            str(it.get('summary', '')),
            str(it.get('action', '')),
            str(it.get('location') or '[要実測: Word PDF で確認]'),
            str(it.get('rejected_or_locked') or '—'),
        ]
        escaped = [c.replace('|', '\\|').replace('\n', ' ').strip() for c in row]
        lines.append('| ' + ' | '.join(escaped) + ' |')
    return '\n'.join(lines) + '\n'


def _load_manuscript_text(path: str) -> str:
    p = Path(path)
    if p.suffix.lower() == '.docx':
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import check_docx  # type: ignore
        paras, _ = check_docx.load_plain_paragraphs(str(p))
        return '\n'.join(paras)
    return p.read_text(encoding='utf-8')


def main(argv: list[str] | None = None) -> int:
    force_utf8_stdio()
    p = argparse.ArgumentParser(description='ronbun-md 構造化JSON検証・照合・レンダリングツール')
    sub = p.add_subparsers(dest='cmd', required=True)

    sp = sub.add_parser('validate-findings', help='念入りモード点検結果 JSON を検証')
    sp.add_argument('file')

    sp = sub.add_parser('render-findings', help='採用済み点検指摘を Markdown に整形')
    sp.add_argument('file')
    sp.add_argument('--status', default='accepted', choices=['accepted', 'pending', 'rejected', 'duplicate', 'all'])

    sp = sub.add_parser('validate-verification', help='念入りモード最終検証結果 JSON を検証')
    sp.add_argument('file')

    sp = sub.add_parser('validate-facts', help='事実固定メモ JSON を検証')
    sp.add_argument('file')

    sp = sub.add_parser('check-facts', help='事実固定メモの主要数値・略語を原稿と機械照合')
    sp.add_argument('fact_sheet')
    sp.add_argument('manuscript')
    sp.add_argument('--json', action='store_true')

    sp = sub.add_parser('render-facts', help='事実固定メモ JSON を Markdown に整形')
    sp.add_argument('file')

    sp = sub.add_parser('validate-tracker', help='査読対応トラッカー JSON を検証')
    sp.add_argument('file')

    sp = sub.add_parser('render-tracker', help='査読対応トラッカー JSON を Markdown 表に整形')
    sp.add_argument('file')

    args = p.parse_args(argv)

    if args.cmd == 'validate-findings':
        data = json.loads(Path(args.file).read_text(encoding='utf-8'))
        errs = validate_findings(data)
        print(json.dumps({'ok': not errs, 'count': len(data.get('findings') or []) if isinstance(data, dict) else 0, 'errors': errs}, ensure_ascii=False, indent=2))
        return 0 if not errs else 1

    if args.cmd == 'render-findings':
        data = json.loads(Path(args.file).read_text(encoding='utf-8'))
        errs = validate_findings(data)
        if errs:
            print(json.dumps({'ok': False, 'errors': errs}, ensure_ascii=False, indent=2), file=sys.stderr)
            return 1
        sys.stdout.write(render_findings(data, args.status))
        return 0

    if args.cmd == 'validate-verification':
        data = json.loads(Path(args.file).read_text(encoding='utf-8'))
        errs = validate_verification(data)
        print(json.dumps({'ok': not errs, 'errors': errs}, ensure_ascii=False, indent=2))
        return 0 if not errs else 1

    if args.cmd == 'validate-facts':
        data = json.loads(Path(args.file).read_text(encoding='utf-8'))
        errs = validate_facts(data)
        print(json.dumps({'ok': not errs, 'errors': errs}, ensure_ascii=False, indent=2))
        return 0 if not errs else 1

    if args.cmd == 'check-facts':
        facts = json.loads(Path(args.fact_sheet).read_text(encoding='utf-8'))
        errs = validate_facts(facts)
        if errs:
            print(json.dumps({'ok': False, 'errors': errs}, ensure_ascii=False, indent=2), file=sys.stderr)
            return 1
        res = check_facts_against_manuscript(facts, _load_manuscript_text(args.manuscript))
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"照合済み数値: {res['matched_numbers']}/{res['checked_numbers']}")
            for m in res['missing_numbers']:
                print(f"[要確認] 数値欠落: {m['label']} = {m['value']} {m['unit']}".strip())
            for a in res['missing_abbreviations']:
                print(f"[要確認] 略語欠落: {a['abbr']} ({a['full']})")
            if res['ok']:
                print('事実固定メモの主要数値・略語はすべて原稿に存在します。')
        return 0 if res['ok'] else 1

    if args.cmd == 'render-facts':
        facts = json.loads(Path(args.file).read_text(encoding='utf-8'))
        errs = validate_facts(facts)
        if errs:
            print(json.dumps({'ok': False, 'errors': errs}, ensure_ascii=False, indent=2), file=sys.stderr)
            return 1
        sys.stdout.write(render_facts(facts))
        return 0

    if args.cmd == 'validate-tracker':
        data = json.loads(Path(args.file).read_text(encoding='utf-8'))
        errs = validate_tracker(data)
        print(json.dumps({'ok': not errs, 'count': len(data.get('items') or []) if isinstance(data, dict) else 0, 'errors': errs}, ensure_ascii=False, indent=2))
        return 0 if not errs else 1

    if args.cmd == 'render-tracker':
        data = json.loads(Path(args.file).read_text(encoding='utf-8'))
        errs = validate_tracker(data)
        if errs:
            print(json.dumps({'ok': False, 'errors': errs}, ensure_ascii=False, indent=2), file=sys.stderr)
            return 1
        sys.stdout.write(render_tracker(data))
        return 0

    return 1


if __name__ == '__main__':
    sys.exit(main())
