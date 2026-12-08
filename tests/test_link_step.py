"""Tests for orchestrator/link_step.py: link validation, the manifest table
detector, and one renderer per ecosystem (DESIGN §6 *Link step*)."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parent.parent / "orchestrator" / "link_step.py"
_spec = importlib.util.spec_from_file_location("link_step_under_test", _PATH)
ls = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = ls
_spec.loader.exec_module(ls)

CV, PV, SCR = "/views/web", "/views/api", "/scratch"


def RD(path):
    """A plain reader: the link step reads only through the one it is
    handed (leerie's never follows a link)."""
    return Path(path).read_text()


def EX(path):
    """A plain presence test: the link step finds a file only through the
    one it is handed (leerie's never reads it, nor follows a link)."""
    return Path(path).is_file()


def mk(eco, package="pkg", cdir=".", psub="."):
    return {"consumer_dir": cdir, "ecosystem": eco, "package": package,
            "provider_repo": "api", "provider_subdir": psub}


# --- validation -------------------------------------------------------------

def test_validate_accepts_list_and_json_string():
    link = mk("npm", "@a/b")
    assert ls.validate_links([link]) == ([link], [])
    assert ls.validate_links(json.dumps([link])) == ([link], [])


def test_validate_none_is_empty():
    assert ls.validate_links(None) == ([], [])


def test_validate_bad_json_and_non_list():
    assert ls.validate_links("{not json")[1]
    assert ls.validate_links({"a": 1}) == ([], ["links must be a list"])


def test_validate_drops_duplicates():
    link = mk("go", "example.com/x")
    out, errs = ls.validate_links([link, dict(link)])
    assert out == [link] and errs == []


@pytest.mark.parametrize("bad", [
    "not-an-object",
    {"ecosystem": "go"},                                # missing fields
    {**mk("go"), "extra": "x"},                         # unexpected field
    {**mk("go"), "package": 3},                         # non-string
    mk("go", package="  "),                             # empty package
    mk("go", cdir="/abs"),                              # absolute
    mk("go", psub="../escape"),                         # traversal
    mk("go", cdir="a\\b"),                              # backslash
    mk("npm", package="../escape"),                     # package traversal
    mk("npm", package="/abs"),                          # absolute package
    mk("npm", package="a\0b"),                          # NUL in package
    mk("npm", package="."),                             # no package name
    mk("cobol"),                                        # unknown ecosystem
])
def test_validate_rejects_invalid(bad):
    out, errs = ls.validate_links([bad])
    assert out == [] and len(errs) == 1


def test_validate_rejects_unknown_provider_alias():
    out, errs = ls.validate_links([mk("npm")], aliases=["other"])
    assert out == [] and "not a workspace alias" in errs[0]
    assert ls.validate_links([mk("npm")], aliases=["api"])[0]


def test_unsupported_ecosystems_are_valid_links():
    for eco in ("maven", "gradle", "yarn-pnp", "bazel"):
        assert ls.validate_links([mk(eco)])[1] == []


# --- detector ---------------------------------------------------------------

def test_detect_npm(tmp_path):
    (tmp_path / "package.json").write_text(
        json.dumps({"devDependencies": {"@a/b": "1"}}))
    prov = [{"repo": "api", "subdir": "pkg", "package": "@a/b"},
            {"repo": "api", "subdir": "x", "package": "other"}]
    assert ls.detect_links(tmp_path, ".", "npm", prov, read=RD) == [
        mk("npm", "@a/b", ".", "pkg")]


def test_detect_pip_normalises_names(tmp_path):
    (tmp_path / "requirements.txt").write_text("# c\nMy_Pkg==1.0\n")
    prov = [{"repo": "api", "package": "my-pkg"}]
    out = ls.detect_links(tmp_path, ".", "pip", prov, read=RD)
    assert [l["package"] for l in out] == ["my-pkg"]


@pytest.mark.parametrize("eco,name,text,want", [
    ("npm", "package.json", '{"name": "@a/b"}', "@a/b"),
    ("pip", "pyproject.toml", '[project]\nname = "my-pkg"\n', "my-pkg"),
    ("cargo", "Cargo.toml", '[package]\nname = "serde_x"\n', "serde_x"),
    ("go", "go.mod", "module example.com/x\n\ngo 1.22\n", "example.com/x"),
])
def test_published_packages_from_the_root_manifest(tmp_path, eco, name,
                                                   text, want):
    (tmp_path / name).write_text(text)
    assert ls.published_packages(tmp_path, eco, read=RD) == [(".", want)]
    assert ls.published_packages(tmp_path / "none", eco, read=RD) == []


def test_consumer_dirs_root_else_children(tmp_path):
    for d in ("web", "api", ".hidden"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "package.json").write_text("{}")
    (tmp_path / "docs").mkdir()

    def listdir(d):
        return [c.name for c in Path(d).iterdir()]

    assert ls.consumer_dirs(tmp_path, "npm", exists=EX,
                            listdir=listdir) == ["api", "web"]
    # One manifest is one ecosystem's: its lockfile says which.
    (tmp_path / "web" / "pnpm-lock.yaml").write_text("")
    assert ls.consumer_dirs(tmp_path, "npm", exists=EX,
                            listdir=listdir) == ["api"]
    assert ls.consumer_dirs(tmp_path, "pnpm", exists=EX,
                            listdir=listdir) == ["web"]
    assert ls.consumer_dirs(tmp_path, "yarn", exists=EX,
                            listdir=listdir) == []
    (tmp_path / "package.json").write_text("{}")
    assert ls.consumer_dirs(tmp_path, "npm", exists=EX,
                            listdir=listdir) == ["."]
    assert ls.consumer_dirs(tmp_path, "maven", exists=EX,
                            listdir=listdir) == []


@pytest.mark.parametrize("locks,manifest,want", [
    ({}, "package.json", "npm"),
    ({"pnpm-lock.yaml": "."}, "package.json", "pnpm"),
    ({"yarn.lock": "svc"}, "package.json", "yarn"),
    ({"yarn.lock": "other"}, "package.json", "npm"),
    ({"uv.lock": "."}, "pyproject.toml", "uv"),
    ({}, "pyproject.toml", "pip"),
    ({}, "Cargo.toml", "cargo"),
    ({}, "go.mod", "go"),
    # The lockfile beside the manifest wins over the root's, whichever
    # ecosystem either names.
    ({"pnpm-lock.yaml": ".", "yarn.lock": "svc"}, "package.json", "yarn"),
    ({"pnpm-lock.yaml": ".", "package-lock.json": "svc"}, "package.json",
     "npm"),
    ({"yarn.lock": ".", "package-lock.json": "other"}, "package.json",
     "yarn"),
])
def test_manager_is_the_lockfile_beside_the_manifest(tmp_path, locks,
                                                     manifest, want):
    # The lockfile in the consumer's directory (`svc`) or the repository
    # root counts; one in an unrelated directory does not.
    for lock, d in locks.items():
        (tmp_path / d).mkdir(exist_ok=True)
        (tmp_path / d / lock).write_text("")
    assert ls.manager(tmp_path, "svc", manifest, exists=EX) == want


def test_every_read_goes_through_the_reader(tmp_path):
    # A reader that refuses (as leerie's refuses a link) leaves nothing
    # read: no package, no consumer, no link, the default patch source.
    (tmp_path / "package.json").write_text(
        '{"name": "p", "dependencies": {"@a/b": "1"}}')
    (tmp_path / "Cargo.lock").write_text(
        '[[package]]\nname = "c"\nsource = "git+https://g.example/c"\n')

    def refuse(path):
        raise OSError("refused")

    prov = [{"repo": "api", "package": "@a/b"}]
    assert ls.published_packages(tmp_path, "npm", read=refuse) == []
    assert ls.consumer_dirs(tmp_path, "npm", exists=lambda p: False,
                            listdir=lambda d: ["."]) == []
    assert ls.detect_links(tmp_path, ".", "npm", prov, read=refuse) == []
    assert ls.cargo_patch_source(str(tmp_path), "c", repo_root=str(tmp_path),
                                 read=refuse, exists=EX) == "crates-io"
    assert ls.detect_links(tmp_path, ".", "npm", prov, read=RD) != []


def test_detect_go_and_unsupported(tmp_path):
    (tmp_path / "go.mod").write_text(
        "module m\n\nrequire example.com/x v1.0.0\n")
    prov = [{"repo": "api", "package": "example.com/x"}]
    assert len(ls.detect_links(tmp_path, ".", "go", prov, read=RD)) == 1
    assert ls.detect_links(tmp_path, ".", "maven", prov, read=RD) == []


# --- renderers: one per ecosystem ------------------------------------------

def test_render_go():
    r = ls.render_link(mk("go", "example.com/x"), CV, PV, SCR, read=RD, exists=EX)
    wp = f"{SCR}/go.work"
    assert r.linked and r.env == {"GOWORK": wp}
    assert CV in r.files[wp] and PV in r.files[wp]
    assert r.commands == [] and r.cargo_patch is None


def test_render_go_multiple_share_one_work_file():
    links = [mk("go", "a.com/x", psub="x"), mk("go", "a.com/y", psub="y")]
    renders = ls.render_links(links, CV, {"api": PV}, SCR, read=RD, exists=EX)
    assert all(r.linked for r in renders)
    bodies = {b for r in renders for b in r.files.values()}
    assert len(bodies) == 1
    body = bodies.pop()
    assert f"{PV}/x" in body and f"{PV}/y" in body and CV in body


def test_render_cargo():
    # No Cargo.lock / Cargo.toml in the consumer: crates.io, Cargo's default.
    r = ls.render_link(mk("cargo", "serde_x", psub="crate"), CV, PV, SCR, read=RD, exists=EX)
    assert r.linked and r.commands == [] and r.env == {}
    assert r.cargo_patch == ("crates-io", "serde_x", f"{PV}/crate")


def test_render_npm():
    # A directory install of the provider's view, no tarball in between.
    r = ls.render_link(mk("npm", "@a/b"), CV, PV, SCR, read=RD, exists=EX)
    assert r.linked and r.env == {}
    assert r.commands == [["npm", "install", "--no-save", "--install-links",
                           PV]]


def _gomod(d, directive):
    d.mkdir(parents=True, exist_ok=True)
    (d / "go.mod").write_text(f"module x\n\ngo {directive}\n")
    return str(d)


def test_go_work_uses_the_highest_go_directive(tmp_path):
    a = _gomod(tmp_path / "a", "1.21")
    b = _gomod(tmp_path / "b", "1.9")
    c = _gomod(tmp_path / "c", "1.22.3")
    body = ls.go_work([a, b, c, a], read=RD)
    assert body == f"go 1.22.3\n\nuse (\n\t{a}\n\t{b}\n\t{c}\n)\n"


def test_go_work_without_directives_has_no_go_line(tmp_path):
    (tmp_path / "a").mkdir()
    assert ls.go_work([str(tmp_path / "a")], read=RD) == f"use (\n\t{tmp_path}/a\n)\n"


@pytest.mark.parametrize("source,key", [
    ("registry+https://github.com/rust-lang/crates.io-index", "crates-io"),
    ("sparse+https://index.crates.io/", "crates-io"),
    ("git+https://git.example/x.git?branch=main#abc123",
     "https://git.example/x.git"),
    ("registry+https://reg.example/index", "https://reg.example/index"),
])
def test_cargo_patch_source_follows_the_lock(tmp_path, source, key):
    (tmp_path / "Cargo.lock").write_text(
        'version = 3\n\n[[package]]\nname = "other"\nversion = "1.0.0"\n'
        'source = "git+https://wrong.example/o.git"\n\n'
        f'[[package]]\nname = "serde_x"\nversion = "1.0.0"\n'
        f'source = "{source}"\n')
    assert ls.cargo_patch_source(str(tmp_path), "serde_x", repo_root=str(tmp_path),
                                 read=RD, exists=EX) == key


def test_cargo_patch_source_falls_back_to_the_manifest(tmp_path):
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "c"\nversion = "0.1.0"\n\n[dependencies]\n'
        'serde_x = { git = "https://git.example/s.git" }\n'
        '[dev-dependencies]\nmine = { version = "1", registry = "corp" }\n')
    def src(crate):
        return ls.cargo_patch_source(str(tmp_path), crate,
                                     repo_root=str(tmp_path), read=RD,
                                     exists=EX)

    assert src("serde_x") == "https://git.example/s.git"
    assert src("mine") == "corp"
    assert src("absent") == "crates-io"


def _cargo_workspace(root, lock_source=None):
    """A Cargo workspace at `root` whose member `crates/app` takes
    `serde_x` from the workspace's `[workspace.dependencies]` (a git
    dependency); its one `Cargo.lock` at the workspace root."""
    (root / "Cargo.toml").write_text(
        '[workspace]\nmembers = ["crates/app"]\n\n'
        '[workspace.dependencies]\n'
        'serde_x = { git = "https://git.example/ws.git" }\n')
    app = root / "crates" / "app"
    app.mkdir(parents=True, exist_ok=True)
    (app / "Cargo.toml").write_text(
        '[package]\nname = "app"\nversion = "0.1.0"\n\n[dependencies]\n'
        'serde_x = { workspace = true }\n')
    if lock_source:
        (root / "Cargo.lock").write_text(
            f'[[package]]\nname = "serde_x"\nversion = "1.0.0"\n'
            f'source = "{lock_source}"\n')
    return app


def test_a_workspace_members_patch_source_is_the_workspaces(tmp_path):
    # Nothing in the member's own directory says where serde_x comes from:
    # the lock at the workspace root does, else the workspace's manifest.
    app = _cargo_workspace(tmp_path)
    link = mk("cargo", "serde_x", cdir="crates/app")
    r = ls.render_link(link, str(tmp_path), PV, SCR, read=RD, exists=EX)
    assert r.cargo_patch[0] == "https://git.example/ws.git"
    _cargo_workspace(tmp_path, "registry+https://reg.example/index")
    r = ls.render_link(link, str(tmp_path), PV, SCR, read=RD, exists=EX)
    assert r.cargo_patch[0] == "https://reg.example/index"
    # The walk stops at the repository root: a lock above it is not read.
    assert ls.cargo_patch_source(str(app), "serde_x", repo_root=str(app),
                                 read=RD, exists=EX) == "crates-io"


def test_cargo_config_groups_patches_by_source():
    text = ls.cargo_config([("crates-io", "b", "/p/b"),
                            ("https://git.example/s.git", "s", "/p/s"),
                            ("crates-io", "a", "/p/a"),
                            ("crates-io", "a", "/p/a")])
    assert text == ('[patch."crates-io"]\n"a" = { path = "/p/a" }\n'
                    '"b" = { path = "/p/b" }\n\n'
                    '[patch."https://git.example/s.git"]\n'
                    '"s" = { path = "/p/s" }\n')


def test_cargo_linked_reads_the_resolved_path_package(tmp_path):
    prov = tmp_path / "prov"
    (prov / "crate").mkdir(parents=True)
    path_pkg = {"name": "serde_x", "source": None,
                "manifest_path": str(prov / "crate" / "Cargo.toml")}
    reg_pkg = {"name": "serde_x", "manifest_path": "/reg/Cargo.toml",
               "source": "registry+https://github.com/rust-lang/"
                         "crates.io-index"}
    other = {"name": "serde_x", "source": None,
             "manifest_path": str(tmp_path / "elsewhere" / "Cargo.toml")}

    def meta(*p):
        return json.dumps({"packages": list(p)})

    assert ls.cargo_linked(meta(reg_pkg, path_pkg), "serde_x", str(prov))
    # The lock kept the registry's version: the patch was not taken.
    assert not ls.cargo_linked(meta(reg_pkg), "serde_x", str(prov))
    # A path package of that name outside the provider is not the link.
    assert not ls.cargo_linked(meta(other), "serde_x", str(prov))
    assert not ls.cargo_linked("not json", "serde_x", str(prov))


@pytest.mark.parametrize("eco", ["pnpm", "yarn"])
def test_render_pnpm_yarn_replace_node_modules(eco):
    r = ls.render_link(mk(eco, "lib"), CV, PV, SCR, read=RD, exists=EX)
    packdir = f"{SCR}/lib"
    # The pack directory is the caller's to empty first, never a command's.
    assert r.empty_dirs == [packdir]
    assert r.linked and r.commands[0] == ["npm", "pack", "--pack-destination",
                                          packdir, PV]
    assert f"{CV}/node_modules/lib" in r.commands[-1][-1]
    assert "tar -xzf" in r.commands[-1][-1]


def test_render_uv():
    r = ls.render_link(mk("uv"), CV, PV, SCR, read=RD, exists=EX)
    assert r.commands == [["uv", "pip", "install", "--no-deps", PV]]
    assert r.env == {"UV_NO_SYNC": "1"}


def test_render_pip():
    r = ls.render_link(mk("pip", psub="sub"), CV, PV, SCR, read=RD, exists=EX)
    assert r.commands == [["pip", "install", "--no-deps", f"{PV}/sub"]]
    assert r.env == {}


COPY = "/measure/link-src/api"


@pytest.mark.parametrize("eco", ["npm", "pnpm", "yarn", "uv", "pip"])
def test_an_install_from_a_directory_reads_the_writable_copy(eco):
    # The command may build where it installs from: it is handed the copy,
    # never the read-only view.
    r = ls.render_link(mk(eco, "lib", psub="sub"), CV, PV, SCR, read=RD,
                       exists=EX, install_from=COPY)
    srcs = [a for c in r.commands for a in c
            if a.startswith((PV, COPY))]
    assert srcs == [f"{COPY}/sub"]


@pytest.mark.parametrize("eco", ["go", "cargo"])
def test_a_link_that_only_reads_the_provider_reads_its_view(eco):
    r = ls.render_link(mk(eco, "lib", psub="sub"), CV, PV, SCR, read=RD,
                       exists=EX, install_from=COPY)
    text = json.dumps([r.files, r.cargo_patch, r.commands])
    assert f"{PV}/sub" in text and COPY not in text


def test_render_links_hands_each_provider_its_copy():
    renders = ls.render_links([mk("pip")], CV, {"api": PV}, SCR, read=RD,
                              exists=EX, install_from={"api": COPY})
    assert renders[0].commands == [["pip", "install", "--no-deps", COPY]]


def test_render_consumer_dir_is_joined():
    r = ls.render_link(mk("pip", cdir="svc"), CV, PV, SCR, read=RD, exists=EX)
    assert r.linked  # pip ignores consumer_dir; go uses it:
    g = ls.render_link(mk("go", cdir="svc"), CV, PV, SCR, read=RD, exists=EX)
    assert f"{CV}/svc" in next(iter(g.files.values()))


# --- unlinkable / unsupported ----------------------------------------------

@pytest.mark.parametrize("eco", ["maven", "gradle", "yarn-pnp", "bazel"])
def test_render_unsupported_is_unverified(eco):
    r = ls.render_link(mk(eco), CV, PV, SCR, consumer_repo="web", read=RD, exists=EX)
    assert not r.linked
    assert r.unverified == "cross-repo package coupling unverified for api, web"
    assert not (r.env or r.files or r.commands or r.cargo_patch)


def test_missing_provider_view_is_unverified_not_registry():
    renders = ls.render_links([mk("npm")], CV, {}, SCR,
                              consumer_repo="web", read=RD, exists=EX)
    assert not renders[0].linked and not renders[0].commands
    assert [r.unverified for r in renders] == [
        "cross-repo package coupling unverified for api, web"]
