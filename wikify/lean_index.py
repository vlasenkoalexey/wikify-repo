"""Lean 4 indexer: Lake's ``.ilean`` files → a SCIP index (no LSP, no extra toolchain).

There is no SCIP indexer for Lean. There doesn't need to be one: every ``lake build`` writes, per
module, an ``.ilean`` JSON file (the data the Lean language server answers go-to-definition and
find-references from). It carries exactly what the graph needs:

* ``decls``: ``name -> [full range (4), selection range (4)]``, 0-based lines. The full range spans
  the whole declaration *including its doc comment and attributes*; the selection range is the
  name. These become a Definition occurrence (selection) with an enclosing range (full).
* ``references``: ``{"c": {"m": <module>, "n": <name>}} -> {definition, usages}``. Each usage is
  ``[sl, sc, el, ec(, <enclosing decl>)]``. These become reference occurrences;
  ``build_graph`` turns a reference inside a definition's enclosing range into an edge, as for
  every other language.

Only references to constants declared in this package's own modules are emitted (Init / Lean /
Std / Mathlib constants are external and have no home here). The declaration kind
(``def``/``theorem``/``structure``/...) is read from the source line, the doc comment from the text
between the start of the full range and the name, and a short signature (name up to ``:=`` /
``where`` / ``|``) is stored as a fenced block so the catalog shows it.

Monikers: ``scip-lean lake <package> 0 <descriptors>`` where the dotted Lean name becomes
namespace descriptors (``MaxLean/Pallas/``), a structure/inductive/class prefix becomes a type
descriptor (``Kernel#``), and the last component is a term (``bwdError.``).

The ``.ilean`` files must be current: when any is missing or older than its source and ``lake`` is
on PATH, ``lake build`` runs first (announced). A build failure is not fatal; the index is built
from whatever ``.ilean`` files exist, and stale ones are reported.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from . import scip_pb2

_DEF = scip_pb2.SymbolRole.Definition
_K = scip_pb2.SymbolInformation.Kind

# Declaration keyword → (SCIP kind, is a type namespace for its fields/constructors).
_KEYWORDS: dict[str, tuple[int, bool]] = {
    "def": (_K.Function, False),
    "abbrev": (_K.TypeAlias, False),
    "theorem": (_K.Theorem, False),
    "lemma": (_K.Lemma, False),
    "axiom": (_K.Axiom, False),
    "opaque": (_K.Constant, False),
    "instance": (_K.Instance, False),
    "example": (_K.Function, False),
    "structure": (_K.Struct, True),
    "class": (_K.TypeClass, True),
    "inductive": (_K.Enum, True),
    "macro": (_K.Macro, False),
    "syntax": (_K.Macro, False),
    "elab": (_K.Macro, False),
    "macro_rules": (_K.Macro, False),
    "initialize": (_K.Constant, False),
    "builtin_initialize": (_K.Constant, False),
}
_MODIFIERS = {"private", "protected", "public", "noncomputable", "partial", "unsafe",
              "nonrec", "scoped", "local", "meta"}
_SIMPLE_NAME = re.compile(r"^[A-Za-z0-9_+\-$]+$")
_DOC = re.compile(r"/--(.*?)-/", re.S)
_PRIVATE = re.compile(r"^_private\.(?:[^.]+\.)*?0\.")   # _private.<Module>.0.<Name>


def _clean(name: str) -> str:
    """Strip Lean's private-name mangling: ``_private.maxlean.Foo.0.Bar.baz`` → ``Bar.baz``."""
    return _PRIVATE.sub("", name)


def _esc(part: str) -> str:
    part = part.replace("«", "").replace("»", "")
    return part if _SIMPLE_NAME.match(part) else "`" + part.replace("`", "``") + "`"


def ilean_files(repo: Path) -> list[Path]:
    """The root package's ``.ilean`` files (dependencies under ``.lake/packages`` excluded)."""
    base = repo / ".lake" / "build" / "lib" / "lean"
    return sorted(base.rglob("*.ilean")) if base.is_dir() else []


def _source_for(repo: Path, module: str) -> Path | None:
    rel = Path(*module.split(".")).with_suffix(".lean")
    for root in (repo, repo / "src"):
        if (root / rel).is_file():
            return root / rel
    return None


def lean_sources(repo: Path) -> list[Path]:
    skip = {".lake", ".git", "third_party", "build"}
    return [p for p in repo.rglob("*.lean")
            if not any(part in skip for part in p.relative_to(repo).parts)]


def _stale(repo: Path) -> list[str]:
    """Modules whose ``.ilean`` is missing or older than the source."""
    have = {}
    for f in ilean_files(repo):
        have[f.relative_to(repo / ".lake/build/lib/lean").with_suffix("").as_posix()] = f
    out = []
    for src in lean_sources(repo):
        key = src.relative_to(repo).with_suffix("").as_posix()
        il = have.get(key)
        if il is None or il.stat().st_mtime < src.stat().st_mtime:
            out.append(key)
    return out


def ensure_built(repo: Path, echo=print) -> None:
    stale = _stale(repo)
    if not stale:
        return
    if not shutil.which("lake"):
        echo(f"  lean: {len(stale)} module(s) have no current .ilean and `lake` is not on PATH; "
             f"indexing what exists (install elan, run `lake build`, re-run prepare)")
        return
    echo(f"  lean: {len(stale)} module(s) out of date; running `lake build` ...")
    proc = subprocess.run(["lake", "build"], cwd=str(repo), capture_output=True, text=True)
    if proc.returncode != 0:
        echo(f"  lean: `lake build` failed (rc={proc.returncode}); indexing existing .ilean files"
             f"\n{proc.stdout[-1500:]}{proc.stderr[-1500:]}")
    left = _stale(repo)
    if left:
        echo(f"  lean: still stale/missing after build: {', '.join(left[:8])}"
             + (" ..." if len(left) > 8 else ""))


def _decl_kind(lines: list[str], full: list[int], sel: list[int]) -> int:
    """Kind from the first keyword between the full range start and the name."""
    text = "\n".join(lines[full[0]: sel[0] + 1])
    if sel[0] < len(lines):
        # cut at the name so a keyword inside a doc comment after it never counts
        text = "\n".join(lines[full[0]: sel[0]] + [lines[sel[0]][: sel[1]]])
    text = _DOC.sub(" ", text)
    text = re.sub(r"@\[[^\]]*\]", " ", text)
    for tok in re.findall(r"[A-Za-z_]+", text):
        if tok in _MODIFIERS:
            continue
        if tok in _KEYWORDS:
            return _KEYWORDS[tok][0]
    return _K.Function  # constructors, fields, auto-generated names: callable terms


def _doc(lines: list[str], full: list[int], sel: list[int]) -> str:
    text = "\n".join(lines[full[0]: sel[0] + 1])
    m = _DOC.search(text)
    if not m:
        return ""
    body = m.group(1).strip()
    return re.sub(r"\n\s*", "\n", body)


def _signature(lines: list[str], full: list[int], sel: list[int]) -> str:
    """The declaration header from the keyword to ``:=`` / ``where`` / ``|`` (≤ 6 lines)."""
    start = sel[0]
    # back up to the keyword line if the name sits on a later line than its keyword
    while start > full[0] and not re.search(r"\b(" + "|".join(_KEYWORDS) + r")\b", lines[start]):
        start -= 1
    out = []
    for ln in lines[start: min(start + 6, full[2] + 1)]:
        cut = re.split(r":=|\bwhere\b|^\s*\|", ln, maxsplit=1)
        out.append(cut[0].rstrip())
        if len(cut) > 1:
            break
    sig = "\n".join(x for x in out if x.strip())
    sig = re.sub(r"^(\s*@\[[^\]]*\]\s*)+", "", sig)
    return sig.strip()


def _package_name(repo: Path, modules: set[str]) -> str:
    """Lake package name (lakefile.toml ``name =`` / lakefile.lean ``package``), else the most
    common root module."""
    toml, lean = repo / "lakefile.toml", repo / "lakefile.lean"
    if toml.is_file():
        m = re.search(r'^name\s*=\s*"([^"]+)"', toml.read_text(errors="replace"), re.M)
        if m:
            return m.group(1)
    if lean.is_file():
        m = re.search(r'^package\s+«?([\w.\-]+)»?', lean.read_text(errors="replace"), re.M)
        if m:
            return m.group(1)
    roots = [m.split(".")[0] for m in modules]
    return max(set(roots), key=roots.count) if roots else "lean"


def build_index(repo: str | Path, package: str | None = None) -> "scip_pb2.Index":
    repo = Path(repo)
    data = []
    for f in ilean_files(repo):
        try:
            d = json.loads(f.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        src = _source_for(repo, d.get("module", ""))
        if src is not None:
            data.append((d, src))
    own_modules = {d["module"] for d, _ in data}
    package = package or _package_name(repo, own_modules)

    # Pass 1: every declaration's kind (type-ness decides how its children's monikers read).
    texts: dict[str, list[str]] = {}
    kinds: dict[str, int] = {}
    defined_in: dict[str, set[str]] = {}
    for d, src in data:
        lines = src.read_text(errors="replace").splitlines()
        texts[d["module"]] = lines
        for name, rng in d.get("decls", {}).items():
            if len(rng) >= 8:
                kinds[_clean(name)] = _decl_kind(lines, rng[0:4], rng[4:8])
                defined_in.setdefault(_clean(name), set()).add(d["module"])
    type_names = {n for n, k in kinds.items() if k in (_K.Struct, _K.TypeClass, _K.Enum)}

    def moniker(name: str, module: str) -> str:
        """A Lean name is unique only per environment: private names (mangled with their
        module) and names two separate roots both define (each executable's top-level
        ``main``) are qualified with a leading module namespace descriptor. Namespace
        descriptors never enter the catalog anchor, so the anchor stays the plain name."""
        clean = _clean(name)
        parts = clean.split(".")
        desc = []
        if name.startswith("_private.") or len(defined_in.get(clean, ())) > 1:
            desc.append(_esc(module) + "/")
        for i, p in enumerate(parts[:-1]):
            prefix = ".".join(parts[: i + 1])
            desc.append(_esc(p) + ("#" if prefix in type_names else "/"))
        last = parts[-1]
        desc.append(_esc(last) + ("#" if clean in type_names else "."))
        return f"scip-lean lake {package} 0 " + "".join(desc)

    index = scip_pb2.Index()
    index.metadata.tool_info.name = "wikify-lean-ilean"
    index.metadata.project_root = repo.resolve().as_uri()
    for d, src in data:
        mod = d["module"]
        lines = texts[mod]
        doc = index.documents.add()
        doc.relative_path = src.relative_to(repo).as_posix()
        doc.language = "lean"
        for name, rng in d.get("decls", {}).items():
            if len(rng) < 8:
                continue
            full, sel = rng[0:4], rng[4:8]
            m = moniker(name, mod)
            occ = doc.occurrences.add()
            occ.range.extend(sel)
            occ.symbol = m
            occ.symbol_roles = _DEF
            occ.enclosing_range.extend(full)
            si = doc.symbols.add()
            si.symbol = m
            si.kind = kinds.get(_clean(name), _K.Function)
            si.display_name = _clean(name).split(".")[-1]
            sig = _signature(lines, full, sel)
            if sig:
                si.documentation.append(f"```lean\n{sig}\n```")
            dc = _doc(lines, full, sel)
            if dc:
                si.documentation.append(dc)
        for key, ref in d.get("references", {}).items():
            try:
                k = json.loads(key)
            except json.JSONDecodeError:
                continue
            c = k.get("c")
            if not c or c.get("m") not in own_modules:
                continue
            # the defining module: the key's ``m`` (the module that declares the constant)
            m = moniker(c["n"], c["m"])
            for u in ref.get("usages", []):
                if len(u) < 4:
                    continue
                occ = doc.occurrences.add()
                occ.range.extend(u[0:4])
                occ.symbol = m
    return index


def run_lean_index(project_dir: str | Path, output_path: str | Path, echo=print) -> Path:
    repo = Path(project_dir)
    ensure_built(repo, echo=echo)
    if not ilean_files(repo):
        raise RuntimeError("no .ilean files under .lake/build/lib/lean (run `lake build`)")
    index = build_index(repo)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(index.SerializeToString())
    return out
