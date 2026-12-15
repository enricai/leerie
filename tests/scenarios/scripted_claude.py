"""A scripted stand-in for the `claude` CLI that leerie's real `claude_p` ->
`_invoke` spawns.

`install` writes a real executable over the stub `fake_claude_on_path` made.
Each call is answered from the script of its worker type (`schema_key`, read
off the `--json-schema` argv), in call order: the first `classifier` call
gets the classifier's first answer, the second its second, and every type
counts on its own. An `Answer` may also write files in the worker's cwd and
commit them, as an acting worker does.

The stand-in runs inside the worker's confinement, so it holds its script in
its own file (the only file of the test's the grant names). Its counters are
in the worker cache set of its run, which the grant lets it write. Each call it
reports as an event of its output stream (`CALL_EVENT`), so leerie records it
in the worker's transcript, which a run keeps; `calls` reads the transcripts
back as leerie does. It keeps no file of its own for them: a run's end removes
the cache set and the worker's own configuration directory (DESIGN §6 *No copy
of the credentials outlives its run's process*).

An unscripted worker, or one whose script is used up, answers with an error
result and is logged; `failures` lists those, since some of leerie's callers
read a failed worker as "no evidence" and carry on.

Single-repository runs only: a workspace run rewrites the schemas.
"""
from __future__ import annotations

import base64
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

import jsonschema

VERSION = "2.1.300 (Claude Code)"
STATE_DIRNAME = "scripted-claude"
CALL_EVENT = "scripted_call"


@dataclass(frozen=True)
class Answer:
    """One scripted worker call. `output` is the structured output; `files`
    (path relative to the worker's cwd -> content) are written first, then
    committed with every other change when `commit` is a message."""

    output: dict
    files: Mapping[str, str] = field(default_factory=dict)
    commit: str | None = None


def install(stub: Path, leerie, script: Mapping[str, Sequence[Answer | dict]]
            ) -> None:
    """Make `stub` answer from `script` (`schema_key` -> answers in call
    order; a bare dict is an `Answer` with that output). Raises on a key that
    is no worker type and on an output that does not match its schema."""
    answers: dict[str, list[dict]] = {}
    for key, entries in script.items():
        schema = leerie.SCHEMAS[key]
        # Not `jsonschema.validate`, nor `check_schema`: checking leerie's own
        # constant schemas costs seconds of CPU in every scenario run.
        validator = jsonschema.validators.validator_for(schema)(schema)
        answers[key] = []
        for entry in entries:
            answer = entry if isinstance(entry, Answer) else Answer(entry)
            validator.validate(answer.output)
            answers[key].append(asdict(answer))
    config = {
        "version": VERSION,
        "smoke_schema": leerie.SMOKE_SCHEMA,
        "schemas": {json.dumps(s, separators=(",", ":")): k
                    for k, s in leerie.SCHEMAS.items()},
        # Where each type's cache set lies beneath the run directory.
        "cache": {k: str(leerie._worker_cache_dir(Path("/run"), k)
                         .relative_to("/run"))
                  for k in leerie.SCHEMAS},
        "answers": answers,
    }
    blob = base64.b64encode(json.dumps(config).encode()).decode()
    stub.write_text(f"#!{sys.executable} -I\n"
                    f"BLOB = {blob!r}\n"
                    f"STATE_DIRNAME = {STATE_DIRNAME!r}\n"
                    f"CALL_EVENT = {CALL_EVENT!r}\n{_PROGRAM}")
    stub.chmod(0o755)


def calls(leerie, run_dir: Path) -> list[dict]:
    """Every call the stand-in answered in run `run_dir`, by any process that
    drove the run, oldest first: `key`, `n` (0-based, per key and process),
    `cwd`, `prompt`, `argv`, `error`."""
    found = [event
             for logs in leerie._every_logs_dir(run_dir)
             for side in (logs, logs / leerie.HELD_OUT_LOGS_DIRNAME)
             for _sid, transcript in leerie._worker_transcripts(side)
             for event in leerie._iter_transcript_events(transcript)
             if event.get("type") == CALL_EVENT]
    return sorted(found, key=lambda c: c["at"])


def failures(leerie, run_dir: Path) -> list[dict]:
    """The calls with no scripted answer, or whose edits failed."""
    return [c for c in calls(leerie, run_dir) if c["error"]]


_PROGRAM = r'''
import base64, fcntl, json, os, subprocess, sys, time
from pathlib import Path

CONFIG = json.loads(base64.b64decode(BLOB))


def emit(**event):
    print(json.dumps(event), flush=True)


def result(output, error=None):
    emit(type="result", subtype="error_during_execution" if error else
         "success", is_error=bool(error), result=error or "ok",
         num_turns=1, session_id="scripted", structured_output=output,
         total_cost_usd=0, usage={"input_tokens": 1, "output_tokens": 1})


def git(*args):
    cmd = ("git -c user.name=scripted -c user.email=scripted@example.invalid "
           + " ".join(args))
    # As the CLI runs a Bash-tool command: through the shell prefix.
    prefix = os.environ.get("CLAUDE_CODE_SHELL_PREFIX")
    argv = [prefix, cmd] if prefix else ["bash", "-c", cmd]
    r = subprocess.run(argv, capture_output=True, text=True, timeout=60,
                       stdin=subprocess.DEVNULL)
    if r.returncode:
        raise RuntimeError(f"{cmd}: {r.stdout}{r.stderr}")


def act(answer):
    for name, content in answer["files"].items():
        path = Path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    if answer["commit"] is not None:
        git("add", "-A")
        git("commit", "-q", "-m", "'" + answer["commit"].replace(
            "'", "'\\''") + "'")


def main(argv):
    if argv == ["--version"]:
        print(CONFIG["version"])
        return 0
    if "--json-schema" not in argv:
        # leerie's probe for the flag: silence says it is supported.
        if "--append-system-prompt-file" in argv:
            return 0
        print(f"scripted claude: unexpected argv {argv}", file=sys.stderr)
        return 2
    schema = argv[argv.index("--json-schema") + 1]
    if schema == CONFIG["smoke_schema"]:
        result({})
        return 0
    prompt = sys.stdin.read()
    key = CONFIG["schemas"].get(schema)
    if key is None:
        result(None, "scripted claude: the schema is no worker type's")
        return 1
    # <run-dir>/workers/<wid>/config
    run_dir = Path(os.environ["CLAUDE_CONFIG_DIR"]).parents[2]
    state = run_dir / CONFIG["cache"][key] / STATE_DIRNAME
    state.mkdir(parents=True, exist_ok=True)
    with open(state / (key + ".count"), "a+") as counter:
        fcntl.flock(counter, fcntl.LOCK_EX)
        counter.seek(0)
        n = int(counter.read() or 0)
        counter.seek(0)
        counter.truncate()
        counter.write(str(n + 1))
    script = CONFIG["answers"].get(key)
    error = output = None
    if script is None:
        error = f"scripted claude: unscripted worker {key!r}"
    elif n >= len(script):
        error = (f"scripted claude: the script of {key!r} is exhausted "
                 f"(call {n + 1} of {len(script)} scripted)")
    else:
        try:
            act(script[n])
            output = script[n]["output"]
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            error = f"scripted claude: {key!r} could not act: {e}"
    emit(type="system", subtype="init", session_id="scripted",
         model="scripted", tools=[])
    # Before the result, at which leerie stops reading the stream.
    emit(type=CALL_EVENT, at=time.time(), key=key, n=n, cwd=os.getcwd(),
         prompt=prompt, argv=argv, error=error)
    result(output, error)
    return 1 if error else 0


sys.exit(main(sys.argv[1:]))
'''
