#!/usr/bin/env python3
"""非対話 CLI ツールで evals の見本を複数回実行し、保存・採点する薄いランナー(標準ライブラリのみ)。

使い方:
  python evals/run_cli.py --cmd "claude -p" --runs 3 --out tmp_eval/
  python evals/run_cli.py --cmd "codex exec -" --runs 3 --out tmp_eval/ --prompt-file prompt-lite.md --grade
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

EVALS_DIR = Path(__file__).resolve().parent
DEFAULT_CASES = EVALS_DIR / 'cases.json'
DEFAULT_PROMPT = 'この原稿を推敲してください。'


def split_cmd(cmd_str: str) -> list[str]:
    if os.name == 'nt':
        parts = shlex.split(cmd_str, posix=False)
        return [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in ('"', "'") else p for p in parts]
    return shlex.split(cmd_str)


# 人間向けの案内とみなす手がかり(prompt-lite.md・prompt-verify.md の冒頭「…をコピーして…貼り付けて」)
PROMPT_PREAMBLE_RX = re.compile(r'コピー|貼り付け|貼って|copy|paste', re.IGNORECASE)


def load_prompt_file(path: Path, keep_header: bool = False) -> str:
    """--prompt-file を読み込む。冒頭が人間向けの案内のときだけ、最初の --- までを除いて返す。

    除くのは、最初の --- より前に「コピー」「貼り付け」などの案内の語がある場合に限る。区切り線を使っているだけの
    指示ファイル(利用者が自分で書いたルールなど)は、前半を黙って捨てないようにそのまま渡す。除いたときは標準エラーに
    知らせる。keep_header=True なら何も除かない。
    """
    text = path.read_text(encoding='utf-8')
    if keep_header:
        return text
    lines = text.splitlines()
    if lines and not lines[0].strip().startswith('---'):
        for i, ln in enumerate(lines[:15]):
            if ln.strip() == '---':
                if PROMPT_PREAMBLE_RX.search('\n'.join(lines[:i])):
                    print(f'[prompt-file] {path.name} の冒頭 {i + 1} 行(人間向けの案内)を除いて渡します'
                          '(除かない場合は --keep-prompt-header)', file=sys.stderr)
                    return '\n'.join(lines[i + 1:]).lstrip('\r\n')
                break
    return text


def build_input(case: dict, evals_dir: Path, system_prefix: str = '') -> str:
    sample = (evals_dir / case['file']).read_text(encoding='utf-8').strip()
    request = case.get('prompt') or DEFAULT_PROMPT
    parts = [p for p in (system_prefix.strip(), request, sample) if p]
    return '\n\n'.join(parts) + '\n'


def force_utf8_stdio():
    if os.environ.get('PYTHONIOENCODING'):
        return
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')


def kill_process_tree(proc: subprocess.Popen) -> None:
    """子プロセスを、そこから起動されたプロセスごと止める。

    .cmd や npm のラッパー経由で起動した CLI は、直接の子(cmd.exe など)だけを止めても本体が残り、
    出力のパイプを握ったままになるので、タイムアウトしても待ちが終わらない。
    """
    if os.name == 'nt':
        subprocess.run(['taskkill', '/F', '/T', '/PID', str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def run_one(cmd: list[str], stdin_text: str, out_path: Path, timeout: int) -> tuple[Path, int, str]:
    env = os.environ.copy()
    env.setdefault('PYTHONIOENCODING', 'utf-8')
    env.setdefault('PYTHONUTF8', '1')
    # POSIX では子を独立したプロセスグループに入れ、タイムアウト時にグループごと止められるようにする
    group_kwargs = {} if os.name == 'nt' else {'start_new_session': True}
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding='utf-8',
        errors='replace',
        env=env,
        **group_kwargs,
    )
    try:
        out, err = proc.communicate(stdin_text, timeout=timeout)
        rc, note = proc.returncode, err.strip()
    except subprocess.TimeoutExpired:
        kill_process_tree(proc)
        try:
            out, _ = proc.communicate(timeout=10)  # 止めるまでに出ていた分を回収する
        except subprocess.TimeoutExpired:
            out = ''
        rc, note = -1, f'timeout after {timeout}s'
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(out or '', encoding='utf-8')
    return out_path, rc, note


def main(argv=None):
    force_utf8_stdio()
    p = argparse.ArgumentParser(description='非対話 CLI で evals を並列実行・保存する薄いランナー')
    p.add_argument('--cmd', required=True, help='標準入力からプロンプトを受け取る CLI コマンド(例: "claude -p")')
    p.add_argument('--out', required=True, help='出力先ディレクトリ')
    p.add_argument('--runs', type=int, default=1, help='試行回数(2以上なら run1, run2, ... を作成)')
    p.add_argument('--cases', default=str(DEFAULT_CASES), help='ケース定義 JSON のパス')
    p.add_argument('--case', action='append', default=[], help='特定のケース ID だけ実行(複数指定可)')
    p.add_argument('--prompt-file', help='先頭に連結する指示ファイル(例: prompt-lite.md)。冒頭が人間向けの案内なら最初の --- までを除く')
    p.add_argument('--keep-prompt-header', action='store_true', help='--prompt-file の冒頭を除かず、ファイル全体を渡す')
    p.add_argument('--workers', type=int, default=3, help='並列実行数')
    p.add_argument('--timeout', type=int, default=180, help='1実行あたりのタイムアウト秒数')
    p.add_argument('--grade', action='store_true', help='完了後に grade.py で自動採点する')
    args = p.parse_args(argv)

    cases_path = Path(args.cases)
    cases = json.loads(cases_path.read_text(encoding='utf-8'))['cases']
    if args.case:
        wanted = set(args.case)
        cases = [c for c in cases if c['id'] in wanted]
        if not cases:
            sys.exit(f'指定されたケース ID が見つかりません: {", ".join(args.case)}')

    prefix = load_prompt_file(Path(args.prompt_file), args.keep_prompt_header) if args.prompt_file else ''
    cmd = split_cmd(args.cmd)
    out_root = Path(args.out)
    run_dirs = [out_root] if args.runs == 1 else [out_root / f'run{i}' for i in range(1, args.runs + 1)]

    jobs = [
        (build_input(c, cases_path.parent, prefix), rd / f"{c['id']}.md")
        for rd in run_dirs
        for c in cases
    ]

    errors = 0
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futs = [ex.submit(run_one, cmd, text, path, args.timeout) for text, path in jobs]
        for fut in as_completed(futs):
            path, rc, err = fut.result()
            status = 'OK' if rc == 0 else f'ERR({rc})'
            print(f'[{status}] {path}', file=sys.stderr)
            if rc != 0:
                errors += 1
                if err:
                    print(f'   {err[:200]}', file=sys.stderr)

    if args.grade:
        grade_cmd = [sys.executable, str(EVALS_DIR / 'grade.py'), *[str(d) for d in run_dirs], '--cases', str(cases_path)]
        rc = subprocess.run(grade_cmd).returncode
        if rc != 0:
            sys.exit(rc)
    elif errors:
        sys.exit(1)


if __name__ == '__main__':
    main()
