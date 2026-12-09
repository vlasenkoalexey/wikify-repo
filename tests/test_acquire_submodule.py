"""Stage 0 acquire: `acquire: submodule` adds the source as a git submodule.

Pinning test for the submodule mode (config field + acquire.py branch). Uses a local
`file://` URL so it exercises the URL/submodule path without network access.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from wikify import acquire
from wikify.config import load_config


def _git(args, cwd):
    subprocess.run(["git", *args], cwd=str(cwd), check=True,
                   capture_output=True, text=True)


def _make_source_repo(path: Path) -> str:
    path.mkdir(parents=True)
    _git(["init", "-q"], path)
    _git(["config", "user.email", "t@t"], path)
    _git(["config", "user.name", "t"], path)
    (path / "mod.py").write_text("def f():\n    return 1\n")
    _git(["add", "-A"], path)
    _git(["commit", "-qm", "init"], path)
    return f"file://{path.resolve()}"


def test_config_parses_acquire_field(tmp_path):
    cfg = tmp_path / "s.md"
    cfg.write_text("---\nslug: s\nrepo: https://x/y\nacquire: submodule\n---\n## Concepts\n")
    assert load_config(cfg).acquire == "submodule"
    cfg.write_text("---\nslug: s\n---\n## Concepts\n")
    assert load_config(cfg).acquire is None  # default unset


def test_wiki_subdir_defaults_to_code_and_is_configurable(tmp_path):
    from wikify.cli import Paths

    p = Paths(tmp_path, "s")                     # default
    assert p.wiki_slug == tmp_path / "wiki" / "code" / "s"
    p.set_wiki_subdir("")                        # classic flat layout
    assert p.wiki_slug == tmp_path / "wiki" / "s"
    p.set_wiki_subdir("codebases")               # custom
    assert p.wiki_slug == tmp_path / "wiki" / "codebases" / "s"

    cfg = tmp_path / "s.md"
    cfg.write_text("---\nslug: s\n---\n## Concepts\n")
    assert load_config(cfg).wiki_subdir == "code"   # config default
    cfg.write_text('---\nslug: s\nwiki_subdir: ""\n---\n## Concepts\n')
    assert load_config(cfg).wiki_subdir == ""


def test_submodule_mode_adds_gitlink(tmp_path, monkeypatch):
    # git blocks the file:// transport for submodule clones by default (a CVE mitigation);
    # real https:// URLs are unaffected. Inject the override into every git subprocess.
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "protocol.file.allow")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "always")

    url = _make_source_repo(tmp_path / "src")
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    _git(["init", "-q"], wiki)
    _git(["config", "user.email", "t@t"], wiki)
    _git(["config", "user.name", "t"], wiki)

    acq = acquire.acquire(url, "s", wiki / "raw", mode="submodule")

    assert (wiki / ".gitmodules").exists()              # submodule registered
    assert (wiki / "raw/code/s/mod.py").exists()         # contents checked out
    # the gitlink is staged (a commit-type entry in the index for the submodule path)
    ls = subprocess.run(["git", "ls-files", "--stage", "raw/code/s"],
                        cwd=wiki, capture_output=True, text=True).stdout
    assert ls.startswith("160000"), ls                   # 160000 == gitlink mode
    assert acq.commit                                    # SHA recorded


def test_submodule_mode_is_default(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "protocol.file.allow")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "always")

    url = _make_source_repo(tmp_path / "src")
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    _git(["init", "-q"], wiki)
    _git(["config", "user.email", "t@t"], wiki)
    _git(["config", "user.name", "t"], wiki)
    acquire.acquire(url, "s", wiki / "raw")  # no mode -> submodule
    assert (wiki / ".gitmodules").exists()
    assert (wiki / "raw/code/s/mod.py").exists()


def test_clone_mode_still_available(tmp_path):
    url = _make_source_repo(tmp_path / "src")
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    _git(["init", "-q"], wiki)
    acquire.acquire(url, "s", wiki / "raw", mode="clone")
    assert not (wiki / ".gitmodules").exists()
    assert (wiki / "raw/code/s/mod.py").exists()
    assert (wiki / "raw/code/s/.git").is_dir()  # plain clone, not a gitlink file


def test_submodule_mode_converts_existing_plain_clone(tmp_path, monkeypatch):
    # A repo acquired before `acquire: submodule` was set (or before it became the
    # default) leaves a plain clone at raw/code/<slug>. Re-running acquire in
    # submodule mode must convert it in place rather than silently no-op.
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "protocol.file.allow")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "always")

    url = _make_source_repo(tmp_path / "src")
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    _git(["init", "-q"], wiki)
    _git(["config", "user.email", "t@t"], wiki)
    _git(["config", "user.name", "t"], wiki)

    acquire.acquire(url, "s", wiki / "raw", mode="clone")
    assert (wiki / "raw/code/s/.git").is_dir()          # plain clone first
    assert not (wiki / ".gitmodules").exists()

    acq = acquire.acquire(url, "s", wiki / "raw", mode="submodule")

    assert (wiki / ".gitmodules").exists()              # now a submodule
    assert (wiki / "raw/code/s/mod.py").exists()
    ls = subprocess.run(["git", "ls-files", "--stage", "raw/code/s"],
                        cwd=wiki, capture_output=True, text=True).stdout
    assert ls.startswith("160000"), ls                   # 160000 == gitlink mode
    assert acq.commit


def test_local_source_under_raw_code_makes_no_symlink(tmp_path):
    # Source already lives under raw/code/ (e.g. an existing submodule EasyDeL) — acquire must
    # use it in place, NOT create a redundant raw/code/<slug> (absolute) symlink.
    raw = tmp_path / "raw"
    (raw / "code" / "EasyDeL").mkdir(parents=True)
    _git(["init", "-q"], raw / "code" / "EasyDeL")
    (raw / "code" / "EasyDeL" / "f.txt").write_text("x")
    _git(["add", "-A"], raw / "code" / "EasyDeL")
    _git(["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "i"],
         raw / "code" / "EasyDeL")

    acq = acquire.acquire(str(raw / "code" / "EasyDeL"), "easydel", raw)  # local, lowercase slug
    assert not (raw / "code" / "easydel").exists()             # no redundant symlink created
    assert acq.repo_dir == (raw / "code" / "EasyDeL").resolve()


def test_local_source_outside_raw_code_makes_relative_symlink(tmp_path):
    ext = tmp_path / "elsewhere" / "myrepo"
    ext.mkdir(parents=True)
    _git(["init", "-q"], ext)
    (ext / "f.txt").write_text("x")
    _git(["add", "-A"], ext)
    _git(["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "i"], ext)

    raw = tmp_path / "raw"
    acquire.acquire(str(ext), "myrepo", raw)
    link = raw / "code" / "myrepo"
    assert link.is_symlink()
    import os
    assert not os.path.isabs(os.readlink(link))                # relative, portable


def test_raw_code_symlink_source_keeps_raw_code_path(tmp_path):
    """`repo: raw/code/<slug>` where raw/code/<slug> is a symlink to a sibling checkout: the
    repo_dir stays under raw/code, so catalog source links stay inside the wiki repo
    (maxlean, 2026-12-09: links had climbed out to the symlink target)."""
    ext = tmp_path / "elsewhere" / "myrepo"
    ext.mkdir(parents=True)
    _git(["init", "-q"], ext)
    (ext / "f.txt").write_text("x")
    _git(["add", "-A"], ext)
    _git(["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "i"], ext)
    raw = tmp_path / "raw"
    (raw / "code").mkdir(parents=True)
    (raw / "code" / "myrepo").symlink_to(ext, target_is_directory=True)   # absolute link
    acq = acquire.acquire(str(raw / "code" / "myrepo"), "myrepo", raw)
    assert acq.repo_dir == (raw / "code").resolve() / "myrepo"
    assert (acq.repo_dir / "f.txt").exists()


def test_clone_with_relative_raw_dir_no_nesting(tmp_path, monkeypatch):
    """Regression: with a RELATIVE raw_dir (the CLI's default `--root .`), the clone
    dest used to be resolved against cwd=raw/code twice → raw/code/raw/code/<slug>."""
    src = tmp_path / "srcrepo"
    src.mkdir()
    _git(["init", "-q"], src)
    (src / "f.txt").write_text("x")
    _git(["add", "-A"], src)
    _git(["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "i"], src)

    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.chdir(proj)
    acq = acquire.acquire(f"file://{src}", "myrepo", "raw", mode="clone")

    assert (proj / "raw" / "code" / "myrepo" / ".git").exists()
    assert not (proj / "raw" / "code" / "raw").exists()        # the old nested clone
    assert acq.repo_dir == (proj / "raw" / "code" / "myrepo").resolve()
