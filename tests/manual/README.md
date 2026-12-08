# Stage 3 end-to-end runbook (manual)

These runs need the installed product, a model and network access, so no automated
test executes them. Stage 3 covers measurement: per-repo provision, the link step,
the union image and the workspace epoch. **PRs belong to stage 4**: in every run
below, expect gates and outcomes, not linked PRs. Use `--no-push` throughout.

Conventions: build each fixture in a scratch directory (`mkdir -p $SCRATCH && cd $SCRATCH`),
`git init` each repo with one commit on `main`. Inspect results under the run's directory in
the state root, `$HOME/.leerie/<name>/runs/<run-id>/` (`run.json`, per-repo gate output,
provision output). `<name>` is the workspace manifest's `name`, else the sorted aliases
joined with `+` (`api+web` for run 1, `app+lib` for run 2), else, for one repository, its
basename (run 3).

## Run 1: npm pair (`api` provider, `web` consumer)

Fixture. `web` depends on `api` **by name**: the link step matches a consumer's dependency
to a provider by package name. Its version spec must resolve inside `web`'s own committed
view, where nothing outside the tree exists, so `file:../api` would not; here it is a
committed copy of `api` under `vendor/`, which the link replaces with api's view.

```bash
mkdir api web
cd api && git init -b main && npm init -y >/dev/null \
  && npm pkg set name=api \
  && printf 'exports.getUser = (id) => ({ id });\n' > index.js \
  && git add -A && git commit -qm init && cd ..
cd web && git init -b main && npm init -y >/dev/null \
  && mkdir -p vendor/api && cp ../api/package.json ../api/index.js vendor/api/ \
  && npm pkg set scripts.test="node check.js" dependencies.api="file:vendor/api" \
  && printf 'const {getUser,fetchUser}=require("api");\nconst f=fetchUser||getUser;\nif(!f(1))process.exit(1);\n' > check.js \
  && npm install && git add -A && git commit -qm init && cd ..
```

Command: `leerie --repo api --repo web --no-push "rename getUser to fetchUser"`

Expect:
- Provision runs per repo; `web`'s provision output lists a `links` entry
  `{consumer_dir: ".", ecosystem: npm, package: api, provider_repo: api, provider_subdir: "."}`
  (`consumer_dir` is the directory of `web` holding the manifest: `.` at its root).
- Cross-repo subtasks (api change, then web change).
- The link is applied after every install by installing api's committed view directory
  (`npm install --no-save --install-links <api view>`; no tarball), so `web`'s gates pass
  through the link against api's unmerged change. `web`'s `package.json` and lockfile are
  untouched by the link.
- The workspace epoch advances as the provider commits; web's gates record the epoch.
- No PRs are opened (stage 4).

## Run 2: Go pair

Fixture: two modules, `lib` (`module example.com/lib`, `func GetUser`) and `app`
(`module example.com/app`, `require example.com/lib v0.0.0`, calling `lib.GetUser`, with a
test). Each has `go.mod`, one commit on `main`.

Command: `leerie --repo lib --repo app --no-push "rename GetUser to FetchUser"`

Expect:
- A Go link (a `go.work`/replace-style overlay supplied outside the tree) in provision output.
- `app`'s `go test ./...` gate passes against lib's unmerged change; `app/go.mod` is
  not modified.
- No PRs (stage 4).

## Run 3: plain single repo (N=1 regression guard)

Fixture: any small repo with one commit and a test command.

Command: `leerie --no-push "fix the login timeout bug and add a regression test"`

Expect:
- Behaviour identical to before stage 3: no `links`, no workspace epoch fields beyond
  the single repo, no union-image changes visible to the run.
- Gates and held-out acceptance run in the one repo's view; `run.json` shows one repo.
- The run completes as it did on stage 2.

## Recording results

For each run note the run id, the `links` provision output, and the gate results for the
consumer. A consumer gate that fails only because the link was not applied is a stage 3 bug.
