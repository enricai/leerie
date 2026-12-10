"""The link step (DESIGN §6 *Link step*): how a consumer repository sees a
provider repository's unmerged change at N>1.

Pure: nothing here runs a command or writes the tree. Validation, a manifest
table detector, and one renderer per ecosystem that returns the environment,
out-of-tree files, post-install commands and Cargo patch for the caller to
apply.
Deliberately import-free of leerie.py so it is unit-testable on its own.
Every file it reads, it reads through the caller's `Reader`, and every file
it only needs to find, it asks the caller's `Exists` about without reading
it: leerie's never follows a link a repository holds (DESIGN §6 *Leerie
never reads through a link a repository holds*).
"""
from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

import tomllib

LINK_FIELDS = ("consumer_dir", "ecosystem", "package", "provider_repo",
               "provider_subdir")
SUPPORTED_ECOSYSTEMS = ("go", "cargo", "npm", "pnpm", "yarn", "uv", "pip")
UNSUPPORTED_ECOSYSTEMS = ("maven", "gradle", "yarn-pnp", "bazel")
ECOSYSTEMS = SUPPORTED_ECOSYSTEMS + UNSUPPORTED_ECOSYSTEMS
# The ecosystems whose link command installs the provider from a directory
# and may build there (a setuptools `build/` and `*.egg-info`, an npm
# `prepare` or `prepack`): the caller hands each a writable copy of the
# provider view to install from (`render_link`'s `install_from`), never the
# view, which stays read-only.
INSTALLED_FROM_COPY = ("npm", "pnpm", "yarn", "uv", "pip")

# Reads one file as text, raising OSError when it cannot (absent, reached
# through a link, over its limit): what every read here goes through.
Reader = Callable[[Path], str]
# The names in one directory, raising OSError when it cannot be listed.
Lister = Callable[[Path], list]
# Whether one path is a regular file, never reading it (a lockfile's size
# says nothing about which manager it names): False when it is absent, or
# reached through a link.
Exists = Callable[[Path], bool]

# The manifest each ecosystem declares a package and its dependencies in.
MANIFEST = {"npm": "package.json", "pnpm": "package.json",
            "yarn": "package.json", "uv": "pyproject.toml",
            "pip": "pyproject.toml", "cargo": "Cargo.toml", "go": "go.mod"}


def _text(read: Reader, path: Path) -> str:
    """`read(path)`, "" when it cannot be read."""
    try:
        return read(path)
    except OSError:
        return ""


@dataclass
class LinkRender:
    """What applying one link needs. `linked` False means unverified."""
    link: dict
    linked: bool
    env: dict[str, str] = field(default_factory=dict)
    # out-of-tree files: path -> content (paths are under `scratch`)
    files: dict[str, str] = field(default_factory=dict)
    # argv lists run in the consumer dir after the install, before gates
    commands: list[list[str]] = field(default_factory=list)
    # out-of-tree directories (under `scratch`) the caller empties, or
    # makes, before `commands` run: what they read holds only what this
    # application of the link put there.
    empty_dirs: list[str] = field(default_factory=list)
    # Cargo: (patch source key, crate, provider directory) for the Cargo
    # config the caller writes beneath the tree's home (`cargo_config`).
    cargo_patch: tuple[str, str, str] | None = None
    unverified: str = ""


def coupling_line(link: Mapping[str, Any], consumer_repo: str = "") -> str:
    pair = f"{link.get('provider_repo')}, {consumer_repo or 'consumer'}"
    return f"cross-repo package coupling unverified for {pair}"


def _safe_rel(p: Any) -> bool:
    if not isinstance(p, str):
        return False
    if p in ("", "."):
        return True
    if p.startswith("/") or "\\" in p or "\0" in p:
        return False
    return ".." not in Path(p).parts


def validate_links(raw: Any, aliases: Iterable[str] | None = None,
                   ) -> tuple[list[dict], list[str]]:
    """Return (valid links, error strings). `raw` may be a JSON string or a
    list. A link whose provider_repo is not in `aliases` (when given) is
    rejected. Duplicates are dropped."""
    errors: list[str] = []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as e:
            return [], [f"links is not valid JSON: {e}"]
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], ["links must be a list"]
    alias_set = set(aliases) if aliases is not None else None
    out: list[dict] = []
    seen: set[tuple] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            errors.append(f"links[{i}] is not an object")
            continue
        extra = set(item) - set(LINK_FIELDS)
        missing = [k for k in LINK_FIELDS if k not in item]
        if missing or extra:
            errors.append(f"links[{i}] fields: missing {sorted(missing)}, "
                          f"unexpected {sorted(extra)}")
            continue
        if any(not isinstance(item[k], str) for k in LINK_FIELDS):
            errors.append(f"links[{i}] fields must all be strings")
            continue
        if item["ecosystem"] not in ECOSYSTEMS:
            errors.append(f"links[{i}] ecosystem {item['ecosystem']!r} not "
                          f"one of {list(ECOSYSTEMS)}")
            continue
        if not item["package"].strip():
            errors.append(f"links[{i}] package is empty")
            continue
        # A package name lands in paths (`node_modules/<package>`): never
        # absolute, never `..`, never NUL.
        if not _safe_rel(item["package"]) or item["package"] == ".":
            errors.append(f"links[{i}] package {item['package']!r} is not "
                          "a package name")
            continue
        if not (_safe_rel(item["consumer_dir"])
                and _safe_rel(item["provider_subdir"])):
            errors.append(f"links[{i}] consumer_dir/provider_subdir must be "
                          "relative paths inside their repository")
            continue
        if alias_set is not None and item["provider_repo"] not in alias_set:
            errors.append(f"links[{i}] provider_repo "
                          f"{item['provider_repo']!r} is not a workspace alias")
            continue
        key = tuple(item[k] for k in LINK_FIELDS)
        if key in seen:
            continue
        seen.add(key)
        out.append({k: item[k] for k in LINK_FIELDS})
    return out, errors


# --- manifest table detector ------------------------------------------------

def _consumer_dependency_names(consumer_root: Path, ecosystem: str,
                               reader: Reader) -> set[str]:
    names: set[str] = set()

    def read(name: str) -> str:
        return _text(reader, consumer_root / name)

    if ecosystem in ("npm", "pnpm", "yarn"):
        try:
            pkg = json.loads(read("package.json") or "{}")
        except ValueError:
            pkg = {}
        if isinstance(pkg, dict):
            for sect in ("dependencies", "devDependencies",
                         "peerDependencies", "optionalDependencies"):
                d = pkg.get(sect)
                if isinstance(d, dict):
                    names.update(d)
    elif ecosystem in ("uv", "pip"):
        for line in read("requirements.txt").splitlines():
            m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", line)
            if m and not line.lstrip().startswith(("#", "-")):
                names.add(m.group(1))
        try:
            py = tomllib.loads(read("pyproject.toml"))
        except ValueError:
            py = {}
        deps = list((py.get("project") or {}).get("dependencies") or [])
        for grp in ((py.get("project") or {})
                    .get("optional-dependencies") or {}).values():
            deps += list(grp)
        for grp in (py.get("dependency-groups") or {}).values():
            deps += [d for d in grp if isinstance(d, str)]
        for d in deps:
            m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", str(d))
            if m:
                names.add(m.group(1))
    elif ecosystem == "go":
        for m in re.finditer(r"^\s*(?:require\s+)?([^\s()/]+\.[^\s()]+)\s+v\S+",
                             read("go.mod"), re.M):
            names.add(m.group(1))
    elif ecosystem == "cargo":
        try:
            ct = tomllib.loads(read("Cargo.toml"))
        except ValueError:
            ct = {}
        for sect in ("dependencies", "dev-dependencies",
                     "build-dependencies"):
            d = ct.get(sect)
            if isinstance(d, dict):
                names.update(d)
    return names


def _norm(name: str, ecosystem: str) -> str:
    if ecosystem in ("uv", "pip"):
        return re.sub(r"[-_.]+", "-", name).lower()
    return name


def published_packages(root: Path, ecosystem: str, *,
                       read: Reader) -> list[tuple[str, str]]:
    """[(subdir, package name)] the repository at `root` publishes in
    `ecosystem`, from its root manifest's own name."""
    text = _text(read, Path(root) / MANIFEST.get(ecosystem, ""))
    if not text or ecosystem not in MANIFEST:
        return []
    name = None
    try:
        if ecosystem in ("npm", "pnpm", "yarn"):
            d = json.loads(text)
            name = d.get("name") if isinstance(d, dict) else None
        elif ecosystem in ("uv", "pip"):
            name = (tomllib.loads(text).get("project") or {}).get("name")
        elif ecosystem == "cargo":
            name = (tomllib.loads(text).get("package") or {}).get("name")
        elif ecosystem == "go":
            m = re.search(r"^module\s+(\S+)", text, re.M)
            name = m.group(1) if m else None
    except ValueError:
        return []
    return [(".", name)] if isinstance(name, str) and name else []


# Ecosystems that share one manifest, told apart by the lockfile beside it:
# whichever lockfile the consumer's directory holds, else whichever the
# repository root holds; `DEFAULT_MANAGER` with neither.
LOCKFILES = {"package.json": (("pnpm", "pnpm-lock.yaml"), ("yarn", "yarn.lock"),
                              ("npm", "package-lock.json")),
             "pyproject.toml": (("uv", "uv.lock"),)}
DEFAULT_MANAGER = {"package.json": "npm", "pyproject.toml": "pip"}


def manager(root: Path, consumer_dir: str, manifest: str, *,
            exists: Exists) -> str:
    """The ecosystem whose manifest `manifest` at `consumer_dir` of the
    repository at `root` is: the one of `LOCKFILES[manifest]` whose
    lockfile lies beside the manifest, else at the repository root, else
    `DEFAULT_MANAGER`'s; for a manifest one ecosystem owns, that one."""
    choices = LOCKFILES.get(manifest)
    if not choices:
        return next(e for e, m in MANIFEST.items() if m == manifest)
    for d in dict.fromkeys((consumer_dir, ".")):
        for eco, lock in choices:
            if exists(Path(root) / d / lock):
                return eco
    return DEFAULT_MANAGER[manifest]


def consumer_dirs(root: Path, ecosystem: str, *, exists: Exists,
                  listdir: Lister) -> list[str]:
    """The directories of `root` holding `ecosystem`'s manifest, whose
    manager is `ecosystem` (`manager`): the root, else its immediate
    children (not hidden). One manifest is one ecosystem's, so a dependency
    is linked once."""
    name = MANIFEST.get(ecosystem)
    if not name:
        return []
    root = Path(root)

    def mine(d: str) -> bool:
        return (exists(root / d / name)
                and manager(root, d, name, exists=exists) == ecosystem)

    if exists(root / name):
        return ["."] if mine(".") else []
    try:
        children = listdir(root)
    except OSError:
        return []
    return sorted(c for c in children
                  if not str(c).startswith(".") and mine(str(c)))


def detect_links(consumer_root: Path, consumer_dir: str, ecosystem: str,
                 providers: Iterable[Mapping[str, str]], *,
                 read: Reader) -> list[dict]:
    """Manifest table: `providers` lists {repo, subdir, package} the
    workspace's provider repos publish; a link is emitted for each whose
    package the consumer's manifest at `consumer_dir` depends on."""
    if ecosystem not in SUPPORTED_ECOSYSTEMS:
        return []
    names = {_norm(n, ecosystem) for n in _consumer_dependency_names(
        Path(consumer_root) / consumer_dir, ecosystem, read)}
    links = []
    for p in providers:
        if _norm(p["package"], ecosystem) in names:
            links.append({"consumer_dir": consumer_dir, "ecosystem": ecosystem,
                          "package": p["package"],
                          "provider_repo": p["repo"],
                          "provider_subdir": p.get("subdir", ".")})
    return links


# --- renderers --------------------------------------------------------------

_GO_DIRECTIVE = re.compile(r"^go\s+(\d+(?:\.\d+){0,2})\s*$", re.M)


def _go_directive(module_dir: str, read: Reader) -> str:
    """The `go` directive of the module at `module_dir` ("" when none)."""
    m = _GO_DIRECTIVE.search(_text(read, Path(module_dir) / "go.mod"))
    return m.group(1) if m else ""


def go_work(dirs: Iterable[str], *, read: Reader) -> str:
    """A `go.work` using every module in `dirs`. Its `go` line is the highest
    `go` directive among them: Go refuses a workspace whose `go` is lower
    than a module's ("module ... requires go >= X, but go.work lists go
    Y"), and omits nothing it would accept."""
    dirs = list(dict.fromkeys(dirs))
    versions = [v for v in (_go_directive(d, read) for d in dirs) if v]
    head = (f"go {max(versions, key=lambda v: tuple(map(int, v.split('.'))))}"
            "\n\n" if versions else "")
    return head + "use (\n" + "".join(f"\t{d}\n" for d in dirs) + ")\n"


CRATES_IO_SOURCES = ("registry+https://github.com/rust-lang/crates.io-index",
                     "sparse+https://index.crates.io/")


def _toml(read: Reader, path: Path) -> dict:
    try:
        return tomllib.loads(_text(read, path))
    except ValueError:
        return {}


def _up_to(start: Path, top: Path) -> list[Path]:
    """`start` and each directory above it up to `top` (inclusive); just
    `start` when it does not lie beneath `top`."""
    if not start.is_relative_to(top):
        return [start]
    dirs = [start]
    while dirs[-1] != top:
        dirs.append(dirs[-1].parent)
    return dirs


def cargo_patch_source(consumer_dir: str, crate: str, *, repo_root: str,
                       read: Reader, exists: Exists) -> str:
    """The `[patch.<source>]` key a patch of `crate` must use for the
    consumer at `consumer_dir` of the repository at `repo_root`: the source
    its `Cargo.lock` resolved the crate from (`crates-io` for the crates.io
    index in either protocol, a git dependency's repository URL, another
    registry's index URL), else what its `Cargo.toml` declares (a `git`
    URL, a named `registry`; `workspace = true` read from its workspace's
    `[workspace.dependencies]`), else `crates-io`, Cargo's default. The
    lock is the nearest one from `consumer_dir` up to `repo_root` (a
    workspace's lies at its root), the workspace the nearest manifest on
    that way with a `[workspace]` table."""
    root = Path(consumer_dir)
    ups = _up_to(root, Path(repo_root))
    lock_at = next((d / "Cargo.lock" for d in ups
                    if exists(d / "Cargo.lock")), None)
    lock = _toml(read, lock_at) if lock_at is not None else {}
    for pkg in lock.get("package") or []:
        if pkg.get("name") != crate or not pkg.get("source"):
            continue
        src = str(pkg["source"])
        if src in CRATES_IO_SOURCES:
            return "crates-io"
        if src.startswith("git+"):
            return src[len("git+"):].split("?", 1)[0].split("#", 1)[0]
        return src[len("registry+"):] if src.startswith("registry+") else src
    manifest = _toml(read, root / "Cargo.toml")
    workspace: dict | None = None
    for sect in ("dependencies", "dev-dependencies", "build-dependencies"):
        dep = (manifest.get(sect) or {}).get(crate)
        if isinstance(dep, dict) and dep.get("workspace") is True:
            if workspace is None:
                workspace = next(
                    (w for w in (_toml(read, d / "Cargo.toml") for d in ups)
                     if isinstance(w.get("workspace"), dict)), {})
            dep = ((workspace.get("workspace") or {}).get("dependencies")
                   or {}).get(crate)
        if isinstance(dep, dict) and dep.get("git"):
            return str(dep["git"])
        if isinstance(dep, dict) and dep.get("registry"):
            return str(dep["registry"])
    return "crates-io"


def cargo_config(patches: Iterable[tuple[str, str, str]]) -> str:
    """The Cargo config text of `patches` ((source, crate, path) triples),
    one `[patch."<source>"]` table per source."""
    by_src: dict[str, list[tuple[str, str]]] = {}
    for src, crate, path in patches:
        by_src.setdefault(src, []).append((crate, path))
    out = []
    for src in sorted(by_src):
        out.append(f"[patch.{json.dumps(src)}]")
        out += [f"{json.dumps(c)} = {{ path = {json.dumps(p)} }}"
                for c, p in sorted(set(by_src[src]))]
        out.append("")
    return "\n".join(out)


def cargo_linked(metadata: str, crate: str, provider_dir: str) -> bool:
    """Whether `cargo metadata --format-version 1` output `metadata` shows
    `crate` resolved to the provider at `provider_dir` (a path package),
    so the gates build against it. A lock pinning another version of the
    crate keeps the registry's: the patch is then not taken."""
    try:
        packages = json.loads(metadata).get("packages") or []
    except (ValueError, AttributeError):
        return False
    root = Path(provider_dir).resolve()
    return any(p.get("name") == crate and p.get("source") is None
               and Path(str(p.get("manifest_path") or "")).resolve()
               .is_relative_to(root)
               for p in packages if isinstance(p, dict))


def render_link(link: Mapping[str, Any], consumer_view: str,
                provider_view: str, scratch: str,
                *, read: Reader, exists: Exists,
                consumer_repo: str = "",
                install_from: str | None = None) -> LinkRender:
    """Render one link. `consumer_view` / `provider_view` are the absolute
    committed views (provider at the run branch tip); `scratch` is an
    absolute directory outside both trees for out-of-tree files;
    `install_from` the writable copy of `provider_view` an
    `INSTALLED_FROM_COPY` ecosystem's command installs from (default the
    view itself). A Go link is rendered by `render_links`, which writes one
    `go.work` per consumer."""
    l = dict(link)
    eco = l["ecosystem"]
    if eco not in SUPPORTED_ECOSYSTEMS:
        return LinkRender(l, False, unverified=coupling_line(l, consumer_repo))
    cdir = str(Path(consumer_view) / l["consumer_dir"])
    pdir = str(Path(provider_view) / l["provider_subdir"])
    src = (str(Path(install_from) / l["provider_subdir"])
           if install_from is not None and eco in INSTALLED_FROM_COPY
           else pdir)
    r = LinkRender(l, True)
    pkg = l["package"]
    if eco == "go":
        wp = str(Path(scratch) / "go.work")
        r.files[wp] = go_work([cdir, pdir], read=read)
        r.env["GOWORK"] = wp
    elif eco == "cargo":
        r.cargo_patch = (cargo_patch_source(cdir, pkg,
                                            repo_root=consumer_view,
                                            read=read, exists=exists),
                         pkg, pdir)
    elif eco == "npm":
        r.commands.append(["npm", "install", "--no-save", "--install-links",
                           src])
    elif eco in ("pnpm", "yarn"):
        packdir = str(Path(scratch) / re.sub(r"[^A-Za-z0-9._-]", "_", pkg))
        target = str(Path(cdir) / "node_modules" / pkg)
        # Emptied first: the tarball's name carries the provider's version,
        # so one packed at an earlier version would be a second `*.tgz`.
        r.empty_dirs.append(packdir)
        r.commands.append(["npm", "pack", "--pack-destination", packdir, src])
        r.commands.append(["sh", "-c",
                           f"rm -rf {shlex.quote(target)} && mkdir -p "
                           f"{shlex.quote(target)} && tar -xzf "
                           f"{shlex.quote(packdir)}/*.tgz -C "
                           f"{shlex.quote(target)} --strip-components=1"])
    elif eco == "uv":
        r.commands.append(["uv", "pip", "install", "--no-deps", src])
        r.env["UV_NO_SYNC"] = "1"
    elif eco == "pip":
        r.commands.append(["pip", "install", "--no-deps", src])
    return r


def render_links(links: Iterable[Mapping[str, Any]], consumer_view: str,
                 provider_views: Mapping[str, str], scratch: str,
                 *, read: Reader, exists: Exists, consumer_repo: str = "",
                 install_from: Mapping[str, str] | None = None,
                 ) -> list[LinkRender]:
    """Render every link of one consumer; one not linked carries its
    unverified line (`LinkRender.unverified`). A provider with no view is
    unverified, never installed from a registry. `install_from`: each
    provider's writable copy (`render_link`)."""
    renders = []
    for link in links:
        pv = provider_views.get(link["provider_repo"])
        if pv is None:
            r = LinkRender(dict(link), False,
                           unverified=coupling_line(link, consumer_repo))
        else:
            r = render_link(link, consumer_view, pv, scratch, read=read,
                            exists=exists, consumer_repo=consumer_repo,
                            install_from=(install_from or {}).get(
                                link["provider_repo"]))
        renders.append(r)
    # GOWORK names one file, so every Go link of one consumer shares one
    # go.work using the consumer and every provider.
    go = [r for r in renders if r.linked and r.link["ecosystem"] == "go"]
    if len(go) > 1:
        dirs = [str(Path(consumer_view) / r.link["consumer_dir"]) for r in go]
        dirs += [str(Path(provider_views[r.link["provider_repo"]])
                     / r.link["provider_subdir"]) for r in go]
        body = go_work(dirs, read=read)
        for r in go:
            r.files = {k: body for k in r.files}
    return renders
