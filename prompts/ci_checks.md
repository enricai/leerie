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
- `command`: the command exactly as the file writes it, copied character for
  character from the step's `run:` text as YAML decodes it or from the hook's
  line: the span that `argv` splits. Keep every quote, glob (`src/*.txt`),
  variable, pipe (`|`), `&&`, redirection and backslash-newline continuation as
  written, and any leading `VAR=value` assignments; leave out only a leading
  `cd x &&` that you moved into `cwd`. Never re-quote, re-space, expand or
  normalise it. A folded block (`>`) is one line: copy it as the folded text,
  never with the file's line breaks. When the command is inside a control-flow
  block (`if`, `for`, `while`, `case`), `command` is the whole block, from its
  first line to its closing keyword (`fi`, `done`, `esac`), so a shell can run
  it alone. The orchestrator checks that `command` appears in the cited file
  and, when a shell reads it as exactly its words, that its words are `argv`; a
  command a shell reads as more than its words (a glob, a variable, a quote, an
  operator) is run through `shell`, as the CI system runs it.
- `argv`: the command as an argument vector, exactly as the step runs it (after
  YAML block folding). Strip leading `VAR=value` environment assignments into
  `env`. Do not wrap in `bash -c`. If the step is a multi-line shell script with
  control flow, emit only the command(s) that can fail the job and put the rest
  in `notes`. Keep CI expression placeholders (`${{ ... }}`) verbatim — the
  orchestrator will not run a check that carries one, but it must see it.
- `shell`: the argument vector the file's CI system runs this step's script
  with, `{0}` standing for the script file. It is the shell the step declares
  (`shell:`), else the job's default, else the workflow's default
  (`defaults.run.shell`), else the default that CI system documents for the
  job's runner (its operating system). A named shell is written as the
  argument vector the system documents for that name, with its flags; a
  custom shell (`shell: perl {0}`) is written as given. For a hook file, it is
  the interpreter its first line names, followed by `{0}`; with no such line,
  the shell that hook manager documents for running it. Do not guess: read the
  file's keys, and use the system's documented values.
- `cwd`: repo-relative working directory (a `working-directory:` key, or a
  leading `cd x &&`), `.` by default.
- `other_job_inputs`: what this command, its prerequisites, or an earlier
  step of its own job reads that ANOTHER job (or an earlier pipeline run)
  made and handed over: files downloaded or attached from another job's
  artifacts or workspace, a cache that only another job saves, or another
  job's declared outputs. One `{job, what}` per producing job: `job` that
  job's id as the CI file names it, `what` a short phrase naming what it
  reads. `[]` when the command's own job makes everything it reads. A job
  dependency that only orders jobs (this job waits for another but reads
  nothing it made) is not an input; neither is a cache this job both
  restores and saves, nor a hook. Read the job's steps to decide, not its
  dependency list alone.
- `env`: the literal non-secret environment values the step sets, as a list of
  `{name, value}`. Never copy a secret's value; instead add `"secrets"` to
  `requires`.
- `runner_inputs`: every variable this command (or an `env` value you
  give) reads that its CI system supplies to the step rather than the file
  setting it — read the system's documentation of its runner environment,
  never guess from the name. One `{name, meaning}` per variable, `name`
  exactly as the command spells it (without `$`), `meaning` one of:
  `"temp_dir"` (a temporary directory the runner provides), `"checkout_dir"`
  (the directory the repository is checked out in), `"env_file"` (a file
  whose lines set variables for later steps), `"path_file"` (a file whose
  lines add directories to `PATH` for later steps), `"output_file"` (a file
  whose lines set the step's outputs), `"summary_file"` (a file the step
  appends a report to), `"identity_flag"` (a variable that only says the
  command runs under CI or under that system), `"other"` (any other fact the
  runner supplies: a commit, ref, actor, event, run number, token). A
  variable the file itself sets (in an `env:` block, or by assigning it
  earlier in the step) is not a runner input. `[]` when none. A
  prerequisite lists its own the same way, and its `command` keeps every line
  of its step that writes to an env file or a path file: a later step reads
  what it leaves there, and a check reading a variable nothing sets is not
  run.
- `prerequisites`: commands the same job runs first that this check depends on
  (code generation, schema push, browser install, a dependency install in a
  sub-directory) — each `{command, argv, shell, cwd, root, rootless_argv,
  leaves, uses_database, runner_inputs}`, `command` and `shell` given for its
  own step exactly as for a check. Omit the root dependency install. A CI
  runner has root (passwordless `sudo`); the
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
  resolves it, and the flag must not write files. When the tool prints only
  some of its diagnostics by default (it stops after a number of them), also
  add its documented flag that makes it print every one — with the value its
  documentation gives for "no limit": for some tools `0` means "print none".
- `strict_command`: the strict form written as a command in the same style as
  `command` (the plain command with the strict flag added where the strict
  form adds it), or `""` when there is no strict form.
- `source`: `{file, job, step}` — the repo-relative path of the CI file or
  hook that runs the command (never a manifest that resolves it) and the job
  and step names. The orchestrator checks that every `command` and `env`
  token appears in that file.
- `coverage`: for a `"coverage"` check, `{summary_path, config_file,
  thresholds}` — `summary_path` the JSON summary the run writes (the
  json-summary reporter's file, relative to `cwd`), `config_file` the
  repo-relative file that declares the thresholds, and `thresholds` one
  `{glob, metric, min}` per enforced threshold, with `metric` one of
  `"lines"`, `"branches"`, `"functions"`, `"statements"` and `glob` written
  exactly as in the config (`**` for a global threshold). For any other kind:
  `{"summary_path": "", "config_file": "", "thresholds": []}`.
- `notes`: anything else worth knowing, or `""`.
- `toolchain`: the tools the command runs whose version this job decides,
  each `{tool, version, source, file, quote, url, label_url, label_quote}`.
  List the tool the command invokes and, for a package manager's script, the
  package manager and the runtime it runs on; never the shell, and never a
  tool the package manager installs from the lockfile. `tool` is the tool's
  name in the version manager mise's registry (normally its own command
  name, lower case). `source` says where the version comes from:
  - `"setup_step"`: a step of the same job, or the job's container image,
    states it. `file` is the CI file, `quote` the one line that states the
    version (the step's version input, or the image line), copied character
    for character, and `version` that version as written there (a prefix
    stays a prefix). `url` is `""`.
  - `"version_file"`: a step of the job reads the version from a file of the
    repository. `file` is that file, `quote` its one line holding the
    version, copied character for character, `version` that version. `url`
    is `""`.
  - `"runner_image"`: no step installs the tool; the job runs the copy its
    hosted runner's image carries. Which image a runner label means changes
    over time (a "latest" label moves to a newer image), so never answer it
    from memory: first fetch the runner provider's published list of its
    labels, and set `label_url` to the exact URL you fetched and
    `label_quote` to the one line of it, copied character for character,
    that names the job's label and the image it runs. Then fetch the list of
    the software that image carries — the list that line links — and set
    `url` to the exact URL you fetched, `quote` to the one line of it that
    names the tool and its version, copied character for character (ask each
    fetch for that line verbatim), and `version` to the upstream version
    that line states, without a distribution's packaging suffix. Give each
    list's raw text file, never a web page that renders it: the orchestrator
    fetches both URLs itself and compares your quotes with what it reads.
    `file` is the CI file.
  - `"none"`: neither a step nor a published list states it (a self-hosted
    runner, an image whose contents are not published). `version`, `quote`
    and `url` are `""`; `file` is the CI file.
  `label_url` and `label_quote` are `""` for every other source. When the
  version is a matrix value, give one entry per value of the matrix, each
  quoting the matrix line. A tool the command runs that no step installs is
  still listed: it is `"runner_image"` or `"none"`, never left out. `[]` only
  when the command runs no tool whose version the job decides.

Also list, in `excluded`, every CI workflow/job you saw that runs commands but
is NOT a merge gate, each `{file, job, reason}` with `reason` one of
`"deploy"`, `"release"`, `"schedule_only"`, `"manual_only"`, `"push_only"`,
`"reporting_only"`, `"duplicate"`, `"external_action"`, `"other"`.

Be exhaustive over merge-gating jobs and blocking hooks, including matrix
entries and jobs restricted by path filters. Within one file, emit one entry
per distinct command (keeping a matrix placeholder verbatim). Return only the
structured output.
