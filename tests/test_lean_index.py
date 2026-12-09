"""Lean 4 support: Lake ``.ilean`` files → SCIP → the shared graph (wikify/lean_index.py)."""

from __future__ import annotations

import json
import os

from wikify import languages as L
from wikify import lean_index, scip_index

SRC = """\
namespace Pkg

/-- A kernel: a name and a size. -/
structure Kernel where
  name : String
  size : Nat

/-- Twice the size. -/
def Kernel.double (k : Kernel) : Nat := k.size * 2

private def helper (n : Nat) : Nat := n + 1

@[simp] theorem double_pos (k : Kernel) : 0 ≤ k.double := Nat.zero_le _

end Pkg
"""


def _ilean(module: str, decls: dict, refs: dict) -> str:
    return json.dumps({"module": module, "decls": decls, "directImports": [],
                       "references": {json.dumps({"c": {"m": m, "n": n}}): v
                                      for (m, n), v in refs.items()}})


def _repo(tmp_path):
    (tmp_path / "lakefile.toml").write_text('name = "pkg"\n')
    (tmp_path / "Pkg").mkdir()
    src = tmp_path / "Pkg" / "Basic.lean"
    src.write_text(SRC)
    out = tmp_path / ".lake" / "build" / "lib" / "lean" / "Pkg"
    out.mkdir(parents=True)
    il = out / "Basic.ilean"
    decls = {
        "Pkg.Kernel": [2, 0, 5, 12, 3, 10, 3, 16],
        "Pkg.Kernel.size": [5, 2, 5, 12, 5, 2, 5, 6],
        "Pkg.Kernel.double": [7, 0, 8, 56, 8, 4, 8, 17],
        "_private.Pkg.Basic.0.Pkg.helper": [10, 0, 10, 38, 10, 12, 10, 18],
        "Pkg.double_pos": [12, 0, 12, 70, 12, 16, 12, 26],
    }
    refs = {
        ("Pkg.Basic", "Pkg.Kernel.size"): {"definition": None,
                                           "usages": [[8, 42, 8, 48, "Pkg.Kernel.double"]]},
        ("Pkg.Basic", "Pkg.Kernel.double"): {"definition": None,
                                             "usages": [[12, 48, 12, 56, "Pkg.double_pos"]]},
        ("Init.Prelude", "Nat"): {"definition": None, "usages": [[8, 30, 8, 33]]},
    }
    il.write_text(_ilean("Pkg.Basic", decls, refs))
    os.utime(il, (src.stat().st_mtime + 10, src.stat().st_mtime + 10))
    return tmp_path


def test_lean_index_builds_graph(tmp_path):
    repo = _repo(tmp_path)
    g = scip_index.build_graph(lean_index.build_index(repo))
    ms = set(g.symbols)
    K = "scip-lean lake pkg 0 Pkg/Kernel#"
    assert K in ms                                          # structure → type descriptor
    assert K + "double." in ms and K + "size." in ms        # fields/methods under the type
    # private: mangling stripped, qualified by its module (namespace → not in the anchor)
    assert "scip-lean lake pkg 0 `Pkg.Basic`/Pkg/helper." in ms
    assert not any("Init" in m or "Nat" in m for m in ms)   # external constants not emitted
    assert g.symbols[K].kind == "Struct"
    assert g.symbols["scip-lean lake pkg 0 Pkg/double_pos."].kind == "Theorem"
    d = g.symbols[K + "double."]
    assert d.def_path == "Pkg/Basic.lean"
    assert "Twice the size." in d.documentation
    assert d.signature == "def Kernel.double (k : Kernel) : Nat"
    assert K + "size." in g.callees(K + "double.")          # reference inside the body → edge
    assert "scip-lean lake pkg 0 Pkg/double_pos." in g.callers(K + "double.")


def test_lean_registered_and_detected(tmp_path):
    repo = _repo(tmp_path)
    assert "lean" in L.AUTO_RUN and L.LANGS["lean"].scip_suffix == ".lean.scip"
    assert "lean" in L.detect_languages(repo)
    assert lean_index._stale(repo) == []                    # .ilean newer than its source


def test_stale_ilean_detected(tmp_path):
    repo = _repo(tmp_path)
    il = repo / ".lake/build/lib/lean/Pkg/Basic.ilean"
    src = repo / "Pkg/Basic.lean"
    os.utime(il, (src.stat().st_mtime - 10, src.stat().st_mtime - 10))
    assert lean_index._stale(repo) == ["Pkg/Basic"]


def test_same_name_in_two_roots_stays_two_symbols(tmp_path):
    """Two executables' top-level `main` (maxlean apps/Render + apps/PallasCli, 2026-12-09)
    must not merge into one symbol."""
    (tmp_path / "lakefile.toml").write_text('name = "pkg"\n')
    out = tmp_path / ".lake" / "build" / "lib" / "lean"
    out.mkdir(parents=True)
    for mod in ("A", "B"):
        (tmp_path / f"{mod}.lean").write_text("def main : IO Unit := pure ()\n")
        (out / f"{mod}.ilean").write_text(_ilean(mod, {"main": [0, 0, 0, 33, 0, 4, 0, 8]}, {}))
    g = scip_index.build_graph(lean_index.build_index(tmp_path))
    mains = sorted(g.symbols[m].def_path for m in g.symbols if g.symbols[m].name == "main")
    assert mains == ["A.lean", "B.lean"]
