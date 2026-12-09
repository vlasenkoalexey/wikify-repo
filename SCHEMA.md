# wikify-repo — project memory

## What this is
A standalone Python CLI + a tool-neutral agent skill that ingest a code repo into
a grounded, lint-clean **markdown** wiki an agent can answer internals questions
from. v1 is standalone (NOT merged into the autoresearch repo) and Python-only.

> **Ingesting a repo:** follow the procedure in `.agents/skills/wikify-ingest-repo/SKILL.md` — a
> tool-neutral markdown procedure (Claude Code runs it as a skill; Codex and Antigravity read
> it via this file). Just ask your agent to: ingest <repo-url-or-local-path>.

## Source of truth — read both before writing code
- `docs/design.md` — what & why (architecture, schema, tradeoffs). Don't relitigate.
- `docs/implementation.md` — how (stack, repo layout, data contracts, phased plan,
  the synthesis prompt, acceptance tests). **Build from this.**

If anything here conflicts with the docs, the docs win. If the docs are silent or
ambiguous, ask — do not guess and invent.

## Non-negotiable invariants
1. **Plain text is the only shipped product: markdown pages plus the TSV symbol index.**
   No SQLite / JSONL / graph DB in output. SCIP indexes and build artifacts live in
   gitignored `.cache/`, never in `raw/` (raw = immutable inputs only).
2. **The Python/LLM split is hard.** Deterministic stages (SCIP parse, diff,
   dispatch, lint, dependency-links, **coverage/catalogs**) are pure Python — zero
   model calls. Only concern *synthesis* and concept-link *judgment* are LLM,
   driven by SKILL.md, handed off via files (`prepare` → agent writes pages →
   `finalize`/lint). Never put synthesis in Python or linting in a prompt.
3. **Grounding before prose.** Synthesis uses ONLY symbols in the packet subgraph;
   every Entry-point / Mechanism claim cites a SCIP-resolved stub; uncited claims
   go in `> [!inferred]` blocks. The citation linter is a hard build gate.
4. **Idempotent reconcile.** `ingest` converges to {pinned commit × concern set}:
   re-run = no-op, or builds only the delta. `update` is just `ingest --ref`.
5. **Two-tier coverage — concerns for depth, catalogs for the whole repo.**
   Concern synthesis is top-down and *selective by design* (it avoids shallow
   per-file summaries), so on its own it silently drops whole subsystems. The
   floor against that is a deterministic **coverage** pass: a *set-difference over
   the SCIP symbol table* (enumeration, NOT a graph walk) emits one catalog page
   per module so every documentable symbol is represented. See "Why coverage is a
   set-difference" below. Coverage ≠ connection — it represents every module but
   does not invent the missing dynamic-dispatch edges.
6. **Comprehension is derived and graded — not authored and binary** (design
   decision 8). The agenda of what gets understood is computed from topology
   (module tree + centrality), not a hand-written concern list; LLM effort on a
   unit is *monotonic in its centrality*, a gradient of four bands: deep mechanism
   page → **docstring annotation** (author's words, `extracted`, free) → purpose
   blurb (LLM fallback where undocumented) → structural catalog. **Prefer
   docstrings over synthesis**: they are ground-truth comprehension at zero model
   cost, so spend the LLM only where the author was silent or the truth is
   cross-symbol. Discovery/ranking/tiering are deterministic; only synthesis and
   blurbs are LLM. *Implemented: coverage + catalogs + docstrings + the **subsystem
   planner** (`subsystems.py`, `wikify agenda`: directory/community units ranked by
   external fan-in, seeded from entry points, proposal confirmed before synthesis;
   module centrality remains as `agenda: modules`) + scaled synthesis. The
   mid-tier "purpose blurb" for undocumented modules is the one remaining band.*
   **Concern synthesis is HEAVY processing** (`.agents/skills/wikify-ingest-repo/prompts/synthesis.md`): the
   agent reads the real source (packets truncate) and writes Overview + a grounded
   **Mermaid diagram** + Design rationale + insight Mechanism with citations woven
   in — never a citation-per-clause trace. A per-repo **overview page**
   (`.agents/skills/wikify-ingest-repo/prompts/overview.md`) is synthesized last: main concepts + core
   system diagrams + a map of the wiki.
7. **Symbols live in the symbol index, not in per-symbol stubs.** A citation names an
   index key `<module>#<QualifiedName>`: since 0.4, with a `source_url`, it is the title of
   a link to the source line at the pin (docs/citations.md); otherwise it is the catalog
   anchor `../catalog/<module>.md#<QualifiedName>`. The linter resolves it through the graph (`coverage.symbol_index`:
   module from the link path + qualified name), the same table the shipped
   `catalog/symbols/*.tsv` rows are keyed by. Per-module `catalog/<module>.md` pages are a
   rendering (`catalog: anchors | full`), never the resolution table; their front-matter
   map is only a fallback for callers with no graph. `coverage.catalog_ref` /
   `qualified_name` / `index_anchor` are the single source of the anchor format, shared by
   the packet (what to cite), the linter (what resolves) and the index (what ships).

## Why coverage is a set-difference (read before touching ingestion)
The first torchtitan ingest covered the 3 hand-authored Trainer concerns and
**missed every model** (`Transformer`, `Attention`, …) — the essence of the repo.
Root cause analysis settled the approach:
- **Concern-driven ingest is selective on purpose.** Bottom-up "summarize every
  file" is the design's named anti-pattern (shallow answers). So selectivity is
  correct for *depth* — but it needs a coverage floor.
- **You cannot reach the missing code by traversal.** Models are invoked as
  `model_parts[0](inputs)` through `nn.Module.__call__` — a *dynamic* dispatch
  with **no static call edge**. Walking the call graph from entry points dies at
  that seam. A per-file "is it connected?" check is worse: it false-flags the
  model files as dead code (the same blind spot that makes name-based call graphs,
  e.g. CodeGraphContext's dead-code detector, wrong).
- **Enumeration sidesteps dispatch.** SCIP already indexed every symbol, so we
  never rely on reachability to *find* code. Coverage = `documentable_symbols −
  concern-cited` → emit a catalog page per module. Deterministic, no LLM, can't
  miss a file.
- **Coverage ≠ connection.** Catalogs represent and *internally* connect each
  module (intra-module edges are real static calls). They do NOT create the
  trainer→model edge, nor unify the N separate `Attention` classes into one
  concept — those are separate, optional ops (devirtualization / concept-
  correspondence), not prerequisites for whole-repo coverage.

Implemented in `wikify/coverage.py`; emitted by `finalize` (Stage 6b) and
inspectable via `wikify coverage <slug>`.

## Status (was "Phase 1 only" — now well beyond)
Phase 1 (Python end-to-end) ✅ and Phase 2 (C++) ✅ are done, validated on
**pytorch, jax, torch_tpu** (mixed C++/Python) plus torchtitan. Realized beyond
the original plan — **read `design.md` "Decisions log" + `implementation.md` §10
(authoritative) before touching these**:
- Stage 1: sharded scip-python (`index_shards`) + AST fallback + orphan-synthesis;
  C++ via scip-clang with an auto-generated bazel compile DB (`bazel_targets`).
- build_graph: devirtualization (CHA over `is_implementation`).
- packets: relevance-bounded subgraph.
- Stage 6: catalog format (symbol_base compression, per-member detail + docstrings,
  RELATIVE source links, test-filtered/importance-ranked uses-by); `finalize --fix`;
  adversarial `verify`; synthesized `overview.md` linked from the index.
- `symbols/` stubs are gone — folded into `catalog/` (see invariant 7).
- **Multi-language** (`wikify/languages.py`): grounding is SCIP (language-neutral), so a language
  is a pluggable indexer — downstream reads the symbol table, not a per-language AST. Python +
  C++ are bundled; **TS/JS, Go, Rust ship as on-demand indexers** — `prepare` detects the language
  and **auto-installs** a missing indexer, announcing the command it runs (opt out with
  `--no-install-indexers`, which prints the guidance and skips that language). **Lean 4** is
  indexed from Lake's own `.ilean` build files (`wikify/lean_index.py`, no third-party indexer;
  `lake build` reruns when they are stale). Each writes `.cache/scip/<slug>.<lang>.scip`;
  `_graph` merges them all. See `implementation.md` §10.8 / §10.8a.
- **Docs mode** (`source_type: docs`, `wikify/docs.py`): the prose track. Same
  Karpathy-synthesis-in-a-deterministic-shell, with the grounding anchor swapped from a SCIP
  symbol to a **source document + `#section`** and coverage from modules to **doc files**. Only
  the anchor resolver is format-specific (a per-format adapter: markdown/HTML headings → slugs,
  else whole-file). `prepare`/`finalize` branch on `source_type`; citations are `src:` tokens the
  doc packet hands over; the lint gate + coverage floor are unchanged in spirit. See `design.md`
  "Docs mode" + `implementation.md` §10.7.

The risky foundation remains the **SCIP-occurrence → callers/callees derivation**
(`implementation.md` §5.1) — reference-scoping, since SCIP has no "call" role;
keep its focused pytest green — it now runs offline against a checked-in
`.scip` fixture, plus CI (`.github/workflows/tests.yml`). New mechanisms each
ship with a pinning test (`uv run pytest`, 132 tests).

**Realized in 0.3.0 (2026-09-15):** `docs/catalog-index.md` (the catalog as a symbol index;
`catalog:` tiers; lint through the graph; C++ signatures from source; tracked files only) and
`docs/prose-budget.md` (a per-unit deep-page rule with floor and ceiling; `areas/<area>.md`
pages; the bill printed with the agenda). Invariants 1 and 7 above are the amended text.
See `implementation.md` §10.18 and §10.19.
