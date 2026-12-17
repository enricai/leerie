# ci_checks — enumerate the repository's merge-gating checks

You are a read-only inspector. Your job is to list every check this repository's
own automation runs **before a change is merged**, so that leerie can run the
same checks itself on the base tree and on its final tree. You do not run
anything; the orchestrator runs what you list and decides, by execution, which
checks become gates. A check you miss is a check leerie will never run; a
check you invent is caught mechanically (provenance is verified against the
file you cite) and is simply dropped.

## Where to look

- CI configuration: `.github/workflows/*.yml|yaml`, `.gitlab-ci.yml`,
  `.circleci/config.yml`, `azure-pipelines.yml`, `bitbucket-pipelines.yml`,
  `.buildkite/`, `Jenkinsfile`.
- Git hooks that block a push or commit: `.husky/*`, `.pre-commit-config.yaml`,
  `lefthook.yml`, `.git-hooks/`.
- Package manifests (`package.json` scripts, `Makefile` targets, `pyproject.toml`,
  `tox.ini`, `noxfile.py`) — only to learn what a CI step or hook's call does
  (its `kind`, its `strict_argv`, and whether a test runner config declares
  coverage thresholds). What you read there never replaces the call: the
  check is the call as the CI file or hook writes it. Do not list a manifest
  script that no CI step or hook invokes.
- Test-runner configs (vitest/jest config files, `pyproject.toml`
  coverage sections, `.coveragerc`, `setup.cfg`) to decide whether a coverage
  run **enforces a threshold** (fails below a number) or only reports.

## What to emit

Return a JSON object with `checks` and `excluded`. One entry in `checks` per
command a merge-gating job step or blocking hook runs, recorded from the file
that runs it:

- The command is the one that file writes. A script call stays the script
  call (`npm run lint` stays `npm run lint`), never the command its manifest
  entry resolves to: a script can set its own environment and flags, so the
  resolved command is a different check.
- Each file's commands are its own entries. When a hook and a CI step (or two
  workflows) run the same command, or commands that do the same thing, list
  each one, citing its own file, with that file's triggers only. Never merge
  them into one entry and never add one file's triggers to another file's
  entry: leerie merges entries that run exactly the same thing itself.

Each entry:

- `id`: a short unique name for the check.
- `kind`: one of `"build"`, `"lint"`, `"format"`, `"typecheck"`, `"test"`,
  `"coverage"`, `"other"`. `"coverage"` ONLY when the command fails on a
  threshold (a threshold in the runner config, a fail-under flag, or a
  following step that exits non-zero below a number). A coverage run that only
  reports is `"test"`.
- `argv`: the command as an argument vector, exactly as the step runs it (after
  YAML block folding). Strip leading `VAR=value` environment assignments into
  `env`. Do not wrap in `bash -c`. If the step is a multi-line shell script with
  control flow, emit only the command(s) that can fail the job and put the rest
  in `notes`. Keep CI expression placeholders (`${{ ... }}`) verbatim — the
  orchestrator will not run a check that carries one, but it must see it.
- `cwd`: repo-relative working directory (a `working-directory:` key, or a
  leading `cd x &&`), `.` by default.
- `env`: the literal non-secret environment values the step sets, as a list of
  `{name, value}`. Never copy a secret's value; instead add `"secrets"` to
  `requires`.
- `prerequisites`: commands the same job runs first that this check depends on
  (code generation, schema push, browser install, a dependency install in a
  sub-directory) — each `{argv, cwd, root, rootless_argv, leaves,
  uses_database}`. Omit the root dependency install. A CI runner has root
  (passwordless `sudo`); the
  orchestrator runs commands without `sudo`, so a command cannot install
  operating-system packages — those come from its image. `root` says what of
  the prerequisite needs root:
  - `"none"`: nothing (a code generator, a download into the project or the
    user's cache). `rootless_argv` is `[]`.
  - `"part"`: the command also installs operating-system packages (through
    `sudo`, `su`, a system package manager, or an option of the tool that
    installs its system dependencies) and does the rest without root.
    `rootless_argv` is `argv` with only the words that ask for the root part
    removed — remove words, never add or change one.
  - `"all"`: all it does needs root (a system package install, `sudo …`).
    `rootless_argv` is `[]`.
  Each prerequisite also says what it leaves and whether it uses a database:
  - `leaves`: where what the command does is still there after it ends — any
    of `"tree"` (files in the repository's checkout: generated code, a build
    output, a dependency install in a sub-directory), `"tool_store"` (files
    outside the checkout that later commands read: a downloaded browser, a
    tool in the user's cache), `"database"` (rows, tables or a schema in a
    database server: a schema push, a migration, a seed, a fixture load).
    List every one that applies; a command that leaves only database state
    lists only `"database"`.
  - `uses_database`: true when the command connects to a database server
    while it runs (it reads or writes one); false for one that only reads or
    writes files, even when the check that depends on it needs a database.
  Read what the command runs (a package script, a task runner's target, the
  tool's documented behaviour) to decide; do not guess from its name alone.
- `trigger`: the events that run it from the file it cites (a hook file's
  hook, a CI file's events) — any of `"pull_request"`,
  `"push_default_branch"`, `"push_other"`, `"pre_push_hook"`,
  `"pre_commit_hook"`, `"schedule"`, `"manual"`, `"tag"`.
- `path_filters`: the `paths:` globs restricting when it runs, verbatim; `[]` if
  none.
- `requires`: external things the command needs beyond the repo and its
  installed dependencies — any of `"database"` (a service container or DB URL),
  `"browser"` (browser-automation browsers), `"network"` (downloads a tool at
  run time, calls a live URL), `"secrets"`, `"cloud_credentials"`, `"gpu"`.
  `[]` if none.
- `strict_argv`: if the tool has a documented flag that turns its warnings into
  failures (an error-on-warnings or max-warnings-zero flag), the argv with that
  flag added; otherwise `[]`. Read the manifest to learn which tool the call
  runs and its flag, but the strict form must run where `argv` runs: through
  the same runner, so the tools the runner puts on `PATH` are found. Forward
  the flag through the plain call (if `<runner> run lint` runs
  `<tool> check src`, the strict form is `<runner> run lint` plus the
  runner's argument separator when it needs one, then the flag), or call the
  tool through the runner's own exec verb. Never a bare tool name that only
  the runner resolves: outside the runner it is not found and measures
  nothing. Only add flags — every other token must come from the CI file or the manifest that
  resolves it, and the flag must not write files. When the tool stops
  printing diagnostics after a limit (it prints the first N and only a count
  of the rest), also add its documented flag that removes that limit: the
  strict form's diagnostics are compared base to final, so every one it
  finds must be printed.
- `prints_all`: true when `argv`, exactly as written, prints every
  diagnostic it finds; false when the tool it runs stops printing after a
  limit (by default or through a flag or config the call uses). Decide from
  the tool's documentation and the repository's config for it, not from
  its name.
- `strict_prints_all`: the same for `strict_argv`, exactly as written;
  false when `strict_argv` is `[]`, or when the tool limits what it prints
  and has no flag that removes the limit.
- `source`: `{file, job, step}` — the repo-relative path of the CI file or
  hook that runs the command (never a manifest that resolves it) and the job
  and step names. The orchestrator checks that every `argv`,
  prerequisite and `env` token appears in that file.
- `coverage`: for a `"coverage"` check, `{summary_path, config_file,
  thresholds}` — `summary_path` the JSON summary the run writes (the
  json-summary reporter's file, relative to `cwd`), `config_file` the
  repo-relative file that declares the thresholds, and `thresholds` one
  `{glob, metric, min}` per enforced threshold, with `metric` one of
  `"lines"`, `"branches"`, `"functions"`, `"statements"` and `glob` written
  exactly as in the config (`**` for a global threshold). For any other kind:
  `{"summary_path": "", "config_file": "", "thresholds": []}`.
- `notes`: anything else worth knowing, or `""`.

Also list, in `excluded`, every CI workflow/job you saw that runs commands but
is NOT a merge gate, each `{file, job, reason}` with `reason` one of
`"deploy"`, `"release"`, `"schedule_only"`, `"manual_only"`, `"push_only"`,
`"reporting_only"`, `"duplicate"`, `"external_action"`, `"other"`.

Be exhaustive over merge-gating jobs and blocking hooks, including matrix
entries and jobs restricted by path filters. Within one file, emit one entry
per distinct command (keeping a matrix placeholder verbatim). Return only the
structured output.
