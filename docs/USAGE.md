# A worked example: one Leerie run, end to end

## What this document is

A walkthrough. It follows a single Leerie run from invocation to merge so
you know what to expect on stdout and on disk at each phase. It is *not* a
reference — for the architecture and the reasons it works that way, see
[`docs/DESIGN.md`](DESIGN.md); for the full CLI-flag / env-var / worker-type
reference, see
[`docs/IMPLEMENTATION.md` §2½ *Configuration reference*](IMPLEMENTATION.md).
This document never restates either. For prerequisites and install, see
[README "Requirements"](../README.md#requirements) and
[`docs/INSTALL.md`](INSTALL.md).

## The example task

We will walk through one run on this concrete task:

> *"Add a `--dry-run` flag to the existing CLI tool that prints the plan
> without executing it, plus a regression test."*

It touches code and tests, has an obvious dependency (test imports the
flag), and fits in one or two waves — enough to exercise classify → plan
→ schedule → execute → finalize without noise.

## Step 1 — Invocation

From the root of the target repository:

```bash
export LEERIE_SOURCE_OF_TRUTH=codebase
leerie "Add a --dry-run flag to the CLI that prints the plan without executing it, plus a regression test"
```

Full flag/env-var reference: [`IMPLEMENTATION.md` §2½](IMPLEMENTATION.md).

Within the first few seconds you will see preflight output on stdout — git
identity check, working-tree-clean check, a live `claude -p` smoke test —
and leerie creates its run state directory outside the repo (default:
`$HOME/.leerie/<basename>/`). No `.leerie/` directory appears inside
your repo, so there is nothing to add to `.gitignore`.

## Step 2 — Classification and clarification

The classifier returns a category set; for our example you should expect
something like `["feat", "test"]` — a feature and a regression test. Along
with the categories the classifier surfaces *intent* questions — things it
genuinely cannot derive from the task or the codebase.

A realistic question for our task: *"Should `--dry-run` exit zero after
printing, or should it also validate the plan and exit non-zero if the
plan would have failed?"* That decision is not in the codebase; the
classifier asks (only surfaced when `--clarify` is passed — otherwise the
implementer makes a documented best-effort decision).

In an interactive terminal Leerie prompts you; you type answers, the run
continues. In a non-interactive context (CI, a plugin skill) Leerie
instead writes `<state-root>/pending-questions.json` and exits with
code 10 — not an error, a structured "need answers" signal. The plugin
skill at [`commands/leerie.md`](../commands/leerie.md) shows the
questions to the user, writes their answers to
`<state-root>/answers.json`, and resumes with
`resume --answers <state-root>/answers.json`.

## Step 3 — Planning and scheduling

One planner subprocess runs per category, in parallel. Each returns a list
of subtasks with id, domain prefix (`feat-`, `test-`, etc.), description,
and dependencies on other subtasks by id.

For our task expect roughly:

```
feat-add-dry-run-flag       (depends on: none)
test-dry-run-regression     (depends on: feat-add-dry-run-flag)
```

The scheduler merges plans across categories, builds a global dependency
DAG, topologically sorts it into waves, and persists the result. Our two
subtasks become two waves of one subtask each — the test cannot run until
the flag exists. The full rationale for the wave model is in
[`DESIGN.md`](DESIGN.md) §5.

The merged plan lives at `<state-root>/runs/<run-id>/plan.json`;
per-subtask spec files appear alongside it under `subtasks/<id>.json`;
the task document itself is written verbatim to `task.md` in the same
directory, which is what each spec's `_task_ref` points at.

## Step 4 — Wave execution

For each wave Leerie creates a per-subtask git worktree off the run
branch (`leerie/runs/<run-id>`), then spawns an implementer worker in
each worktree. Workers run concurrently, capped by `--max-parallel`
(default 5).

On stdout you'll see lines like (with a hypothetical `<run-id>` of
`feat-add-dry-run-flag-a3f7c2`):

```
[wave 1] implementer feat-add-dry-run-flag: start
[wave 1] implementer feat-add-dry-run-flag: ok (3 turns, 12.4s)
[wave 1] integrating feat-add-dry-run-flag into leerie/runs/feat-add-dry-run-flag-a3f7c2
[wave 1] validating leerie/runs/feat-add-dry-run-flag-a3f7c2
```

After every implementer commits in its worktree, the integrator merges
its branch into the run branch, and the post-work conformance phase
runs your project's detected build/lint/test commands as advisory
checks in a fresh checkout of the committed work (DESIGN §8 *Every
measurement reads the committed view*), never the worker's own tree —
surfacing residuals as warnings on the
subtask result, not gating the wave. The wave boundary itself only
runs a deterministic conflict-marker scan; whether the work landed is
the implementer's confidence-gate call. See [`DESIGN.md`](DESIGN.md) §6, §8, §9.

## Step 5 — Reviewing the run branch

Before phase 6 opens a PR proposing to merge into your working branch,
**review the run branch yourself**. This is what the
run-branch-as-integration-buffer (DESIGN §6) buys you:

```bash
git log leerie/runs/<run-id> --oneline
git diff main..leerie/runs/<run-id>
```

You will see one commit per subtask, with subtask id in the subject line.
If the diff looks wrong, this is where you intervene: re-run Leerie with
a refined task, hand-edit the run branch, or abandon with
`./scripts/cleanup.sh --run-id <run-id> --branches`.

## Step 6 — Finalization

Phase 6 verifies `leerie/runs/<run-id>` is non-empty, pushes it to
`origin`, and opens a PR via `gh pr create --base <working-branch>
--head leerie/runs/<run-id>`. Your working branch is **not** modified
locally — review and merge the PR on GitHub when you're satisfied. The
per-subtask branches `leerie/subtasks/<run-id>/*` never reach your
repository: they live in the run's own repository, only the run branch is
brought back, and they go with the run directory at `leerie prune` — they
were the mechanism for parallel implementer isolation and carry no
information that isn't already in the run branch's merge graph (each subtask is merged with `--no-ff`, so its
commits still appear as a named merge bubble in `git log leerie/runs/<run-id>
--graph`).

When you no longer need the run branch either (e.g., after the PR is
merged on GitHub):

```bash
./scripts/cleanup.sh --run-id <run-id> --branches
```

deletes the run branch and any remaining subtask branches. The per-run
state directory is kept as a smaller audit trail; `rm -rf` it manually
when you no longer need that either. For an audit cleanup across every
past run, use `--all-runs --branches`.

## What happens when something goes wrong

**A subtask reports `blocked`.** The implementer hit something it cannot
resolve (an external dependency, an ambiguous spec, a failing test it
cannot fix), and says why as a typed kind. A missing external resource
(a credential, a service, a step only a person can take) is settled
`accepted_external` — not merged, listed under "Needs human verification"
in the PR, and not making the run `unconverged` — but only after Leerie
checks the claim itself (the variable really is unset, the host really is
unreachable, and so on); a claim the check does not back is re-driven —
unless the container itself cannot check it (the probe cannot reach the
network to decide) on two blocked attempts in a row for the same claim,
with no completed attempt between them, when it settles
`unconverged` with a reason naming what could not be checked. A
resource kill at the container's limit is retried once in place, then
settles `unconverged`. A "nothing to change" claim is settled done only
when a sibling subtask already changed the files it planned to touch, its
verify commands (if any) pass, and a separate check finds its criteria met; a
"cannot reproduce" claim only when Leerie runs the subtask's verify commands
and they pass. If running those verify commands hits the container's limit,
either claim settles `unconverged`. Every other
blocker is re-driven with its blocker as the note,
from one re-drive budget per subtask (`subtask_redrive_rounds`, bounded
run-wide by `redrive_budget_sec`); once that budget is spent the subtask
settles `unconverged`, the wave's successful subtasks are integrated and
the run continues. The PR names every unconverged subtask and its reason;
the run ends `unconverged` (a draft PR when anything ships) when the tree
that ships fails any other check, when its branch is empty, or when final
delivery detection did not read the required items on the tree that ships. Pass `--stop-on-blocked` (or set
`LEERIE_STOP_ON_BLOCKED` / `stop_on_blocked` in `leerie.toml`) to halt
instead: the blocker reason lands in
`<state-root>/runs/<run-id>/state.json` and Leerie exits non-zero. You
read the blocker, fix the upstream issue (or `./leerie accept-blocked`),
then `./leerie resume`. See [`DESIGN.md`](DESIGN.md) §8 for the evidence-gated loop
logic that produces this signal.

**Your checkout changes during a run.** Leerie snapshots your real
checkout before planning and re-checks it after every phase and wave. If
it changed (a file you dropped in for the next task, an edit, or — during
planning — a pull or commit; while subtasks execute only file changes are
compared), Leerie logs a WARNING naming each change once — and again,
marked "changed again", if that path changes later — and keeps going:
nothing it commits or pushes is built from your working tree. If the
warning says a tracked file, HEAD or a branch changed and that wasn't
you, inspect it with `git status`. Pass `--stop-on-repo-change` (or set
`LEERIE_STOP_ON_REPO_CHANGE` / `stop_on_repo_change` in `leerie.toml`)
to halt instead, on file changes and on commits alike. Then remove the
change and `./leerie resume`, or, if the change is yours, resume without
the flag (`LEERIE_STOP_ON_REPO_CHANGE=0` overrides `leerie.toml`): with
the flag still set, the same change stops the run again. See
[`DESIGN.md`](DESIGN.md) §12 (L4).

**Integration fails.** The integrator can't merge a subtask branch into
the run branch — usually a conflict it cannot resolve behaviorally.
Leerie prints the diagnosis to stderr, aborts the in-progress merge so
the run branch stays clean, and exits non-zero. Pull up the conflicting
branches yourself, resolve, and resume.

**The run is interrupted.** Ctrl-C, system reboot, budget-cap hit. Run
`./leerie resume` from the same directory; finished waves are not
re-run. The full state schema is documented in
[`IMPLEMENTATION.md`](IMPLEMENTATION.md) §8.

**The worker session's credential expires mid-run.** A container can't
refresh a copied subscription OAuth token, so a run started with only an
interactive login can outlive it — you'll see "Failed to authenticate:
OAuth session expired" on stderr. Leerie does worktree-only cleanup,
state and branches survive, and it exits non-zero without touching
finalize. Re-authenticate (`claude /login`, or better, a `claude
setup-token`) and run `./leerie resume`. See [`DESIGN.md`](DESIGN.md) §6
*Credential strategy* for why the container can't self-heal this.

## Walking away from a remote run (`--runtime fly`)

Remote runs are designed to outlive your local terminal. The
orchestrator runs detached inside the Fly Machine; your local terminal
only watches the log stream.

| You did | Leerie did | Verb to come back |
|---|---|---|
| `leerie "task" --runtime fly` | provisioned a Fly Machine, started the orchestrator detached, opened a tail of its log | — (you're attached) |
| pressed Ctrl-C / closed your laptop / lost WiFi | tail broke; orchestrator on the machine keeps running | `leerie resume <run-id>` |
| `leerie stop <run-id>` | stopped the machine cleanly; filesystem preserved on Fly volume | `leerie resume <run-id> --runtime fly` |
| `leerie kill <run-id>` | destroyed the machine; run is over | start a new run |

`leerie resume` is a single smart-router verb: it wakes a paused machine,
attaches to a still-alive orchestrator, or relaunches against an
alive-but-orphaned machine, automatically. Pass `--shell` to drop into a
bash shell at `/work` instead of tailing. On Ctrl-C you'll see a banner
with the reattach/pause/destroy commands — copy the run id from it if you
need to.

> **In-flight detached runs** won't show up in `leerie list` until
> classification completes (~1 min), because `state.json` lives on the
> Fly Machine until `leerie finalize` streams it back. The detach banner
> printed on Ctrl-C is the canonical source of the run-id during that
> window.

The first `--runtime fly` invocation auto-installs `flyctl`, auto-creates
the Fly app, and builds the leerie image on Fly's remote builder (no host
Docker daemon required, ~3-5 min the first time, cached after). See
[`docs/INSTALL.md`](INSTALL.md) for the `--local-build` opt-in.

## Tuning for your workflow

The full inventory of CLI flags, environment variables, `leerie.toml`
keys, and worker types is in
[`docs/IMPLEMENTATION.md` §2½ *Configuration reference*](IMPLEMENTATION.md).
One thing worth calling out because it changes what you'll see in this
walkthrough: commit `.leerie/config.toml` (`leerie config --init`) so
every worker skips re-discovering your build/lint/test commands. See
[`IMPLEMENTATION.md` §0 "`config`"](IMPLEMENTATION.md).

## Working across several repositories

Inside one git repository you need none of this. For a task that spans
repositories, name each one; all are writable peers, and each subtask
changes exactly one of them.

```bash
# Name them on the command line, from any directory:
leerie --repo ../api --repo web=../web-app "task"

# Or write a manifest once, in a directory outside every repository:
leerie workspace init ./api ./web-app   # writes leerie-workspace.toml and trusts it
leerie "task"
leerie workspace                        # show the repositories and where they came from
```

A repository's alias is the one you write (`web=...`), else one derived
from its directory name. Edit `leerie-workspace.toml` to change aliases or
set a repository's `pr_base`, then read it over and run
`leerie workspace trust`: a new or changed manifest is refused until you
do. It must also be yours and sit outside every git work tree.

**Which repositories are used**, first match wins (sources are never
merged):

1. `--repo` flags. The current directory is included only if named
   (`--repo .`).
2. A trusted `leerie-workspace.toml` in the current directory or an
   ancestor, up to `$HOME`.
3. The git repository you are in.

With none of these, Leerie stops and tells you how to name one. Every verb
resolves the set the same way, so run `resume`, `list` or `finalize` with
the same flags or from under the same manifest.

**Not yet available with more than one repository:**

- `leerie chain`, `--runtime fly` or `ec2`, and `re-seed` stop with an
  error. So does `leerie config`; pick one repository with `--repo`.
- Measurement: Leerie provisions nothing and runs none of your build, lint,
  test or setup commands, the steps after the last wave that judge the
  whole change are skipped, and no repository is linked to another. A run
  that produces commits ends `unconverged`, never `done`.
- Delivery: nothing is pushed and no PR is opened. Each changed
  repository's run branch is brought back into its checkout for you to
  review and push.
- Repository configuration does not set run-level options or the image: use
  flags and environment variables; the run uses the base image.

The exact behaviour is specified in
[`IMPLEMENTATION.md` §0.5 *Workspace model*](IMPLEMENTATION.md#workspace-model-stages-1-and-2),
including [what is skipped with more than one repository](IMPLEMENTATION.md#stage-2-the-boundary-at-n1)
and the staged roadmap.

## Submitting and tracking a chain

A *chain* is a sequence of waves; each wave is a set of Leerie runs that
execute in parallel against the same target repository. Wave N+1 only
starts when every run in wave N reaches a terminal status.

**Write one prompt file per task** (plain text or Markdown, exactly as
you'd pass to `leerie "..."`), then submit:

```bash
leerie chain \
  --wave prompts/01-scaffold-api.md,prompts/02-scaffold-worker.md \
  --wave prompts/03-integration.md
```

Two scaffolds run in parallel as wave 0; the integration job runs in wave
1 once both finish. **Monitor and manage** with the ID-dispatched verbs —
pass the chain's UUID and they operate on every run in the chain:

```bash
leerie status <chain-id>      # per-run snapshot
leerie attach <chain-id>      # poll until every run reaches a terminal state
leerie kill <chain-id>        # destroy every chain run's machine
```

Full chain mechanics (per-job lifecycle, synth-merge, idempotency,
resume-after-conflict, the complete verb list) are in
[`IMPLEMENTATION.md` "Chain verbs"](IMPLEMENTATION.md).

## Reclaiming disk: `leerie prune`

The one automatic reap is narrow: every run's preflight deletes the
`worktrees/` of each other run in the repo that is not live and has been
idle for 7 days (`WORKTREE_REAP_IDLE_DAYS`). Its state, logs and branches
stay, so it can still resume — resume rebuilds the worktrees from the
branches (uncommitted edits are lost). Everything else waits for you;
leerie's own preflight refuses to start a run on low disk headroom and
tells you to prune by hand: `leerie prune` (dry-run, default) /
`leerie prune --apply`. It removes terminal run directories, the worktrees
of idle resumable runs, repo-map cache entries, and orphaned subtask
branches — only ever on positive evidence a piece is safe to delete. Full
mechanics in [`IMPLEMENTATION.md`](IMPLEMENTATION.md).
