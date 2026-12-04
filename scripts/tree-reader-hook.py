#!/usr/bin/env python3
"""PreToolUse hook for a tree reader (`TREE_READER_TOOLS`: the satisfied probe
and the delivery judge), wired by `claude_p` through `--settings`
(`_tree_reader_hook_settings` in orchestrator/leerie.py; DESIGN §8 *A
base-tree reader has the verbs a reader reaches for*).

`cd <the worker's own cwd>` (`&&` or `;` after it, repeated) is stripped
from the front of a Bash command before the CLI matches it against the
allow list: the hook returns the stripped command as `updatedInput`.
Fails open on any error (the allow list still stands). Every decision is
appended to $CLAUDE_CONFIG_DIR/tree-reader-hook.ndjson (the worker's own
directory).

The measured hook (bench LB re-run 3, arm RO+) also held `git grep` to the
working tree, the index or HEAD; that is now the rule every base-tree
reader's git is held to, in the forbidden-command hook every reader carries
(`_base_tree_git_denial` in orchestrator/leerie.py; DESIGN §8 *A base-tree
reader's git names only the commits it is given*), so it is not here."""
import glob, json, os, re, shlex, sys


def _resolves_to(p: str, cwd: str) -> bool:
    p = p.strip()
    try:
        w = shlex.split(p)
    except ValueError:
        return False
    if len(w) != 1:
        return False
    hits = glob.glob(w[0]) if any(c in w[0] for c in '*?[') else [w[0]]
    return len(hits) == 1 and os.path.realpath(os.path.join(cwd, hits[0])) == os.path.realpath(cwd)


def strip_cd(cmd: str, cwd: str) -> str:
    out = cmd
    while True:
        m = re.match(r'\s*cd\s+((?:"[^"]*"|\'[^\']*\'|[^\s;&|])+)\s*(&&|;)\s*', out)
        if not m or not _resolves_to(m.group(1), cwd):
            return out
        out = out[m.end():]


def main() -> int:
    try:
        ev = json.load(sys.stdin)
        if ev.get('tool_name') != 'Bash':
            return 0
        ti = dict(ev.get('tool_input') or {})
        cmd = str(ti.get('command') or '')
        cwd = os.environ.get('CLAUDE_PROJECT_DIR') or ev.get('cwd') or os.getcwd()
        new = strip_cd(cmd, cwd)
        out = None
        if new != cmd:
            ti['command'] = new
            out = {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'updatedInput': ti}}
        logd = os.environ.get('CLAUDE_CONFIG_DIR')
        if logd and os.path.isdir(logd):
            with open(os.path.join(logd, 'tree-reader-hook.ndjson'), 'a') as f:
                f.write(json.dumps({'cmd': cmd[:400], 'new': new[:400] if new != cmd else None}) + '\n')
        if out:
            sys.stdout.write(json.dumps(out))
    except Exception:
        return 0
    return 0


if __name__ == '__main__':
    sys.exit(main())
