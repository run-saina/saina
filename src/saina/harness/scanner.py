"""Deterministic, stdlib-only Workspace & Call-Stack Graph Scanner (`t = 0`, 0 LLM tokens).

Scans any workspace directory and extracts:
  1. Non-noise file inventory (path, size_bytes, ext, symbols)
  2. File-to-file dependency edges (`imports`, `includes`, `references`)
  3. Intra-workspace Python AST call-stack graph (`caller -> callee` + cross-file edges)
  4. Uncalled public symbols (external API surface)
"""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

IGNORE_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    ".venv",
    "venv",
    ".tox",
    "dist",
    "build",
    "target",
    ".next",
    ".cache",
}
IGNORE_EXTS = {".pyc", ".pyo", ".o", ".obj", ".so", ".dylib", ".a", ".class"}
TEXT_SCAN_EXTS = {
    ".py", ".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp",
    ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".go", ".rs", ".java", ".sh", ".bash", ".zsh",
    ".md", ".txt", ".rst", ".toml", ".yaml", ".yml", ".json", ".ini", ".cfg",
    ".sql", ".proto", ".mk", ".cmake",
}
TEXT_SCAN_NAMES = {"Makefile", "Dockerfile", "CMakeLists.txt", "Justfile"}

_C_INCLUDE_RE = re.compile(r'^\s*#\s*include\s+"([^"]+)"', re.M)
_JS_IMPORT_RE = re.compile(r'''(?:import\s+.*?\s+from\s+|require\s*\(\s*)['"]([^'"]+)['"]''')


def is_venv(folder: Path) -> bool:
    return (folder.name.startswith(".venv") or folder.name.endswith("-venv")) and (folder / "pyvenv.cfg").is_file()


def _walk_workspace(root: Path, exclude: Path | None = None) -> list[tuple[str, Path]]:
    out: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORE_DIRS and not d.startswith(".git") and d != ".saina-runs" and Path(dirpath) / d != exclude and not is_venv(Path(dirpath) / d))
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            if p.suffix.lower() in IGNORE_EXTS or p.is_symlink() or not p.is_file():
                continue
            try:
                rel = p.relative_to(root).as_posix()
            except ValueError:
                continue
            out.append((rel, p))
    return out


def _py_module_map(files: list[str]) -> dict[str, str]:
    """Map dotted Python module names (e.g. `pkg.mod`, `mod`) -> relative file path."""
    mod_map: dict[str, str] = {}
    for rel in files:
        if not rel.endswith(".py"):
            continue
        no_ext = rel[:-3]
        parts = no_ext.split("/")
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if not parts:
            continue
        mod_map[".".join(parts)] = rel
        if len(parts) > 1 and parts[0] == "src":
            mod_map[".".join(parts[1:])] = rel
    return mod_map


def _resolve_relative_import(src_rel: str, level: int, module: str | None, mod_map: dict[str, str]) -> str | None:
    parts = src_rel[:-3].split("/")
    pkg = parts[:-1]
    up = max(0, level - 1)
    base = pkg[: len(pkg) - up] if up <= len(pkg) else []
    target_parts = base + (module.split(".") if module else [])
    cand = ".".join(p for p in target_parts if p)
    return mod_map.get(cand)


def _scan_python_ast(
    rel: str,
    text: str,
    mod_map: dict[str, str],
) -> tuple[list[str], list[dict[str, str]], list[tuple[str, str]]]:
    symbols: list[str] = []
    file_links: list[dict[str, str]] = []
    raw_calls: list[tuple[str, str]] = []
    try:
        tree = ast.parse(text, filename=rel)
    except SyntaxError:
        return symbols, file_links, raw_calls

    seen_targets: set[str] = set()

    def add_imp(target_rel: str | None) -> None:
        if target_rel and target_rel != rel and target_rel not in seen_targets:
            seen_targets.add(target_rel)
            file_links.append({
                "from": rel,
                "to": target_rel,
                "relation": "imports",
                "source": "static_scan",
            })

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                for k in range(len(parts), 0, -1):
                    cand = ".".join(parts[:k])
                    if cand in mod_map:
                        add_imp(mod_map[cand])
                        break
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                add_imp(_resolve_relative_import(rel, node.level, node.module, mod_map))
                if not node.module:
                    for alias in node.names:
                        add_imp(_resolve_relative_import(rel, node.level, alias.name, mod_map))
            elif node.module:
                parts = node.module.split(".")
                matched = False
                for k in range(len(parts), 0, -1):
                    cand = ".".join(parts[:k])
                    if cand in mod_map:
                        add_imp(mod_map[cand])
                        matched = True
                        break
                if not matched:
                    for alias in node.names:
                        cand = f"{node.module}.{alias.name}"
                        if cand in mod_map:
                            add_imp(mod_map[cand])

    def collect_calls(fn_node: ast.AST, caller_qual: str) -> None:
        for sub in ast.walk(fn_node):
            if isinstance(sub, ast.Call):
                callee = ""
                if isinstance(sub.func, ast.Name):
                    callee = sub.func.id
                elif isinstance(sub.func, ast.Attribute):
                    callee = sub.func.attr
                if callee:
                    raw_calls.append((caller_qual, callee))

    for top in tree.body:
        if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols.append(top.name)
            collect_calls(top, f"{rel}:{top.name}")
        elif isinstance(top, ast.ClassDef):
            symbols.append(top.name)
            for item in top.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    symbols.append(f"{top.name}.{item.name}")
                    collect_calls(item, f"{rel}:{top.name}.{item.name}")

    return symbols, file_links, raw_calls


def _resolve_path_hint(src_rel: str, ref: str, all_files_set: set[str], by_basename: dict[str, list[str]]) -> str | None:
    ref_clean = ref.strip().lstrip("./")
    if ref_clean in all_files_set and ref_clean != src_rel:
        return ref_clean
    norm = os.path.normpath((Path(src_rel).parent / ref).as_posix()).replace("\\", "/")
    if norm in all_files_set and norm != src_rel:
        return norm
    for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", "/index.ts", "/index.js"):
        if norm + ext in all_files_set and norm + ext != src_rel:
            return norm + ext
    bn = Path(ref_clean).name
    cands = [f for f in by_basename.get(bn, []) if f != src_rel]
    if len(cands) == 1:
        return cands[0]
    return None


def blast_radius(changed: set[str], links: list[dict[str, Any]], *, include_changed: bool = False) -> list[str]:
    """Direct workspace dependents shared by the graph inspector and execution router."""
    impacted: set[str] = set()
    for link in links:
        src, dst, relation = link["from"], link["to"], link["relation"]
        if relation in ("imports", "includes", "depends_on", "derived_from", "references") and dst in changed:
            impacted.add(src)
        if relation in ("governs", "generates") and src in changed:
            impacted.add(dst)
    return sorted(impacted if include_changed else impacted - changed)


def scan_workspace(root: Path | str, *, max_file_bytes: int = 512_000, exclude: Path | None = None) -> dict[str, Any]:
    """Deterministically build file inventory, dependency links, and Python AST call-stack graph."""
    root_path = Path(root).expanduser().resolve()
    entries = _walk_workspace(root_path, exclude)
    rel_files = [rel for rel, _ in entries]
    all_files_set = set(rel_files)
    by_basename: dict[str, list[str]] = {}
    for rel in rel_files:
        by_basename.setdefault(Path(rel).name, []).append(rel)

    mod_map = _py_module_map(rel_files)
    files_info: dict[str, dict[str, Any]] = {}
    file_links: list[dict[str, str]] = []
    seen_links: set[tuple[str, str, str]] = set()
    all_raw_calls: list[tuple[str, str]] = []
    sym_index: dict[str, list[str]] = {}
    public_symbols: list[str] = []

    def add_link(src: str, dst: str, rel_kind: str) -> None:
        key = (src, dst, rel_kind)
        if src != dst and key not in seen_links:
            seen_links.add(key)
            file_links.append({"from": src, "to": dst, "relation": rel_kind, "source": "static_scan"})

    for rel, path in entries:
        try:
            sz = path.stat().st_size
        except OSError:
            sz = 0
        ext = path.suffix.lower()
        files_info[rel] = {
            "status": "uninspected",
            "size_bytes": sz,
            "ext": ext,
            "symbols": [],
            "read_receipt_ids": [],
            "write_receipt_ids": [],
            "fact_ids": [],
            "conflict_ids": [],
        }
        if sz > max_file_bytes or (ext not in TEXT_SCAN_EXTS and path.name not in TEXT_SCAN_NAMES):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        if ext == ".py":
            syms, imps, rcalls = _scan_python_ast(rel, text, mod_map)
            files_info[rel]["symbols"] = syms
            for lnk in imps:
                add_link(lnk["from"], lnk["to"], lnk["relation"])
            for s in syms:
                qual = f"{rel}:{s}"
                short = s.split(".")[-1]
                sym_index.setdefault(short, []).append(qual)
                if not short.startswith("_"):
                    public_symbols.append(qual)
            all_raw_calls.extend(rcalls)
        elif ext in (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp"):
            for m in _C_INCLUDE_RE.finditer(text):
                dst = _resolve_path_hint(rel, m.group(1), all_files_set, by_basename)
                if dst:
                    add_link(rel, dst, "includes")
        elif ext in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"):
            for m in _JS_IMPORT_RE.finditer(text):
                dst = _resolve_path_hint(rel, m.group(1), all_files_set, by_basename)
                if dst:
                    add_link(rel, dst, "imports")

        if len(rel_files) <= 200:
            for other in rel_files:
                if other == rel:
                    continue
                bn = Path(other).name
                if len(bn) >= 5 and bn != "__init__.py" and (other in text or bn in text):
                    if (rel, other, "imports") not in seen_links and (rel, other, "includes") not in seen_links:
                        add_link(rel, other, "references")

    call_edges: list[dict[str, str]] = []
    seen_calls: set[tuple[str, str]] = set()
    called_targets: set[str] = set()
    for caller_qual, callee_short in all_raw_calls:
        caller_file = caller_qual.split(":", 1)[0]
        cands = sym_index.get(callee_short) or []
        if not cands:
            continue
        imported_files = {link["to"] for link in file_links if link["from"] == caller_file and link["relation"] == "imports"}
        same_file = [c for c in cands if c.startswith(caller_file + ":")]
        imp_match = [c for c in cands if c.split(":", 1)[0] in imported_files]
        resolved = same_file or imp_match or (cands if len(cands) == 1 else [])
        for target_qual in resolved:
            if target_qual == caller_qual:
                continue
            called_targets.add(target_qual)
            key = (caller_qual, target_qual)
            if key not in seen_calls:
                seen_calls.add(key)
                call_edges.append({"caller": caller_qual, "callee": target_qual})

    uncalled_public = [s for s in public_symbols if s not in called_targets]
    return {
        "total_files": len(rel_files),
        "files": files_info,
        "file_links": file_links,
        "call_edges": call_edges,
        "uncalled_public_symbols": uncalled_public,
    }


def format_workspace_tree(workspace_graph: dict[str, Any], *, max_lines: int = 150) -> str:
    files = sorted((workspace_graph.get("files") or {}).keys())
    if not files:
        return "(empty workspace)"
    if len(files) <= max_lines:
        return "\n".join(files)
    shown = files[:max_lines]
    shown.append(f"... (+{len(files) - max_lines} more files; see workspace_graph.dir_summary)")
    return "\n".join(shown)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    root = Path(args[0]) if args else Path.cwd()
    print(json.dumps(scan_workspace(root), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
