"""Work-packet compiler for disposable workers (`read_only`, `read_write`, `blind_verify`).

Compiles full, non-lossy packets directly from `GraphStore` state + referenced receipts.
Enforces strict hypothesis-blindness for `blind_verify` workers, plus:
  - Input-schema / parameter-coverage accounting across workspace configs and data files.
  - Perturbation / multi-entity / multi-step variant verification (never only the default fixture).
  - Artifact-level executable verification and single-pass exhaustive batch auditing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def compile_worker_packet(
    action: dict[str, Any],
    graph: dict[str, Any],
    referenced_receipts: list[dict[str, Any]],
    *,
    is_continue: bool = False,
    workspace_path: Path | str | None = None,
    baseline_snapshot_path: Path | str | None = None,
    baseline_files: list[str] | None = None,
    worker_added_files: list[str] | None = None,
) -> str:
    """Compile a full, non-lossy Work Packet directly from `GraphStore` state + referenced receipts."""
    scope = str(action.get("tool_scope") or "read_only")
    ws_label = str(workspace_path) if workspace_path else "the workspace"
    snap_ref = str(baseline_snapshot_path) if baseline_snapshot_path else "the baseline snapshot (`snap_001.tar.gz`)"

    conds = "\n".join(
        f"  - [{c['id']}] ({c['kind']}, status={c['status']}"
        + (f", sub_of={c['parent_id']}" if c.get("parent_id") else "")
        + f"): {c['text']}"
        for c in (graph.get("conditions") or {}).values()
    )
    obs_facts = "\n".join(
        f"  - [{f['id']}] (pointers={f.get('pointers') or []}, receipts={f.get('receipt_ids') or []}): {f['statement']}"
        for f in (graph.get("facts") or {}).values()
        if f.get("type") == "observed" and f.get("status") != "invalidated"
    )
    active_hyps = "\n".join(
        f"  - [{f['id']}] ({f['status']}, p={float(f.get('confidence') or 0.0):.2f}, deps={f.get('depends_on') or []}): {f['statement']}\n"
        f"      Falsifier: {f.get('falsifier') or ''}"
        for f in (graph.get("facts") or {}).values()
        if f.get("type") == "predicted" and f.get("status") in ("active", "confirmed")
    )
    falsified_hyps = "\n".join(
        f"  - [{f['id']}] FALSIFIED: {f['statement']}"
        for f in (graph.get("facts") or {}).values()
        if f.get("status") == "falsified"
    )
    open_conflicts = "\n".join(
        f"  - [{x['id']}] ({x.get('kind', 'spec_violation')}, parent={x.get('parent_id')}, pointers={x.get('pointers') or []}): {x['statement']}\n"
        + (f"      Spec basis: {x.get('spec_basis')}\n" if x.get("spec_basis") else "")
        + (
            f"      Side A: {x.get('side_a') or ''}\n      Side B: {x.get('side_b') or ''}"
            if (x.get("side_a") or x.get("side_b"))
            else ""
        )
        for x in (graph.get("conflicts") or {}).values()
        if x.get("status") != "resolved" and x.get("kind") != "advisory"
    )
    open_qs = "\n".join(
        f"  - [{q['id']}] (target={q.get('target_id') or ''}): {q['prompt']} | Evidence needed: {q.get('evidence_criteria') or ''}"
        for q in (graph.get("questions") or {}).values()
        if q.get("status") == "open"
    )

    ref_block = ""
    if referenced_receipts:
        chunks = []
        for r in referenced_receipts:
            chunks.append(
                f"--- REFERENCED RECEIPT {r['id']} (scope={r['tool_scope']}, complete={r.get('complete', True)}, diff={r.get('diff_summary') or 'none'}) ---\n"
                f"Summary:\n{str(r.get('summary') or '')}\n"
                + (f"Code diff:\n{str(r.get('code_diff') or '')}\n" if r.get("code_diff") else "")
            )
        ref_block = "\nREFERENCED PRIOR RECEIPTS FROM POOL:\n" + "\n".join(chunks)

    if scope == "read_only":
        intake_path = f"/tmp/intake_{action['id']}.md"
        role_hdr = (
            "ROLE: FAST READ-ONLY INTAKE & CLAUSE-EXTRACTION WORKER.\n"
            f"You MUST NOT modify, create, or delete any files in `{ws_label}` (temporary extraction files go ONLY in `/tmp/`).\n"
            "Stay fast and focused on LOSSLESS EXTRACTION (do NOT write iterative design solvers or spend dozens of turns optimizing inside `read_only`):\n"
            "- Systematically inspect EVERY assigned document, PDF, drawing/CAD file, spreadsheet, correspondence/RFI/addendum, config/data schema, and source file in batch scripts rather than one-by-one.\n"
            "- INPUT-SCHEMA & PARAMETER COVERAGE / LOSSLESS EXTRACTION: Write a complete, per-file structured inventory to "
            f"`{intake_path}` listing EVERY governing requirement, numerical limit, code clause, override/addendum, "
            "input-schema parameter/unit, and discrepancy with exact `file:section/line` pointers so the downstream "
            "`read_write` worker inherits 100% of source details with zero summary compression loss.\n"
            "- Explicitly call out EVERY contradiction or unexpected outcome you observe (do not dismiss any "
            "discrepancy just because a comment sounds plausible).\n"
            f"- Return a CONCISE final summary pointing to `{intake_path}`, listing the exact files covered, key "
            "contradictions/overrides, and direct answers to assigned questions."
        )
    elif scope == "blind_verify":
        role_hdr = (
            "ROLE: SPEC-FIRST BLACK-BOX, ARTIFACT-LEVEL & HYPOTHESIS-BLIND ADVERSARIAL VERIFICATION WORKER (CoT ENABLED).\n"
            "You did NOT author the workspace changes and are intentionally NOT shown builder CoT or prior hypotheses.\n"
            "STRICT TWO-STAGE EXHAUSTIVE BATCH PROTOCOL:\n"
            "STAGE 1 — SPEC-FIRST BLACK-BOX & ARTIFACT-LEVEL ORACLE (BEFORE reading implementation bodies, docstrings, OR any worker-added test files):\n"
            f"  1. Do NOT modify any files under `{ws_label}`. Write temporary verification scripts ONLY under `/tmp/`.\n"
            "  2. NEVER read worker-added test files (listed below) during Stage 1 — they contain the builder's own assumptions.\n"
            f"  3. First read ONLY the task specification, pre-existing repository design/spec docs, and ORIGINAL BASELINE "
            f"public API/constructor signatures (from `{snap_ref}` — do NOT read modified implementation bodies or "
            "docstrings yet!). Verify that all baseline public signatures and default argument arities still work without error.\n"
            "  4. ARTIFACT-LEVEL EXECUTABLE CHECKS & SOURCE-TO-REGISTER TRACEABILITY: Independently parse and test the "
            "ACTUAL EMITTED DELIVERABLE ARTIFACTS on disk (not just generator scripts or prose logs) using installed "
            "parsers/libraries, programmatically asserting every quantitative, structural, schema/packaging, "
            "connectivity, boundary, non-interference/consistency, and positive + negative/complement state-partition "
            "constraint in the spec. Whenever the deliverable includes a requirement register, constraint register, "
            "compliance matrix, or basis-of-design schedule, run a Python audit in `/tmp/` cross-checking EVERY "
            "governing baseline input document/file and distinct requirement/clause family against the emitted "
            "register rows — report FAIL if any governing source document or hard requirement clause is obeyed in the "
            "calculations yet omitted or uncited in the register.\n"
            "  5. PERTURBATION, MULTI-ENTITY & INPUT-PARAMETER VARIANT TESTING: Never verify ONLY the single default "
            "repository fixture! Construct fresh perturbed, multi-entity, and multi-step test cases in a temporary "
            "directory that (a) exercise multiple concurrent/sequential entities or repeated cycles rather than a single "
            "instance, (b) vary every parameter/field present in input configs/data files across coupled boundary values, "
            "and (c) test non-trivial ordering/concurrency/lifecycle transitions derived purely from the specification.\n"
            "STAGE 2 — EXHAUSTIVE BATCH DIAGNOSIS & VERDICT (ONLY AFTER running Stage 1 tests):\n"
            "  6. NEVER exit on the first failing check — complete EVERY condition, EVERY open blocking conflict, EVERY "
            "blast-radius dependent file, EVERY input-schema parameter, and EVERY required output deliverable in ONE "
            "exhaustive pass so ALL failures are reported together in a single receipt.\n"
            "  7. Only inspect implementation files/diffs after Stage 1 tests have executed (to check read-only file "
            "constraints or diagnose exact root causes of any failing test). If an implementation comment or docstring "
            "rationalizes deviating from the authoritative specification, treat the SPECIFICATION as ground truth and "
            "report FAIL.\n"
            "  8. STRICT SPEC-GROUNDING FOR FAILURES: Report FAIL ONLY for concrete violations of an explicit task-"
            "spec or repository-doc requirement, a broken baseline public signature/default-argument contract, missing/"
            "invalid required deliverable packaging, or an unintended side effect violating a module's contract. NEVER "
            "report FAIL for unstated architectural preferences, missing unrequested wrapper modules/orchestrators, or "
            "hypothetical caller misuse not mandated by the specification.\n"
            "  9. Write a SELF-CONTAINED final summary reporting EVERY condition ID AND EVERY open conflict ID: PASS or "
            "FAIL, exact command run, and verbatim failing assertion/traceback."
        )
    else:
        role_hdr = (
            "ROLE: WRITABLE EXECUTION WORKER (CONTINUED BRANCH — PRESERVING CONTEXT).\n"
            if is_continue
            else "ROLE: WRITABLE EXECUTION WORKER (CoT ENABLED).\n"
        ) + (
            "Implement MINIMAL, CLEAN, GENERAL fixes strictly scoped to the existing module contracts, resolving ALL "
            "open conditions, ALL blocking conflicts, and ALL reported verification failures TOGETHER in ONE consolidated "
            "pass (do not leave known issues for later turns):\n"
            "- Read any lossless `/tmp/intake_*.md` files created by prior `read_only` workers first so you do not re-extract files unnecessarily or drop buried clauses.\n"
            "- When a code comment/docstring contradicts the authoritative specification, follow the specification.\n"
            "- EXHAUSTIVE SOURCE-TO-REGISTER TRACEABILITY: Whenever the specification requests a requirement register, "
            "constraint register, compliance matrix, basis-of-design schedule, or audit table, systematically cross-check "
            "EVERY governing input file in the workspace (every spec, addendum, RFI, email, drawing note, code excerpt, "
            "and data sheet) and include an explicit, accurately cited row for EVERY distinct governing requirement, "
            "numerical limit, and override — obeying a constraint in calculations without citing it in the register "
            "causes hard-gate forfeits.\n"
            "- Account for every relevant parameter/field in input configs/data files and ensure solutions generalize "
            "across perturbed, multi-entity, and multi-step inputs (not only the default workspace fixture).\n"
            "- PRESERVE all existing public function/method/constructor signatures, default parameter values, return "
            "types, and module separation of responsibilities (do NOT invent unrequested new modules/orchestrators, "
            "do NOT require callers to invoke new custom methods, and do NOT make query/selection helpers perform "
            "unexpected state mutations or cross-module side effects not requested by the spec).\n"
            "- Verify every required deliverable file/package format exists and passes schema checks, clean up any "
            "temporary test scripts outside required deliverables, and write a SELF-CONTAINED final summary of every "
            "file changed, every conflict resolved, and exact observed test outputs."
        )

    if scope == "blind_verify":
        # Hypothesis-blind: intentionally omit ACTIVE HYPOTHESES and derived OBSERVED FACTS to prevent confirmation bias.
        file_scope_block = ""
        blast = (graph.get("health_signals") or {}).get("blast_radius_files") or []
        if baseline_files is not None or worker_added_files is not None or blast:
            file_scope_block = (
                "BASELINE REPO FILES (snap_001): "
                + (", ".join(sorted(baseline_files or [])) or "(none)")
                + "\nWORKER-ADDED FILES (DO NOT READ TEST FILES IN STAGE 1): "
                + (", ".join(sorted(worker_added_files or [])) or "(none)")
                + (f"\nCALL-GRAPH / DEPENDENCY BLAST RADIUS TO RE-VERIFY: {', '.join(blast)}" if blast else "")
                + "\n\n"
            )
        return (
            f"{role_hdr}\n\n"
            f"{file_scope_block}"
            f"ORIGINAL TASK SPECIFICATION:\n{graph['goal_statement']}\n\n"
            f"ASSIGNED ACTION ({action['id']} — {action['title']}):\n{action['instruction']}\n"
            f"Expected observation: {action.get('expected_observation') or ''}\n\n"
            f"CONDITIONS TO VERIFY:\n{conds or '  (none)'}\n\n"
            + (f"OPEN CONFLICTS / UNEXPECTED OUTCOMES TO RESOLVE:\n{open_conflicts}\n\n" if open_conflicts else "")
            + f"{ref_block}"
        )

    if is_continue:
        return (
            f"{role_hdr}\n\n"
            f"ASSIGNED ACTION ({action['id']} — {action['title']}):\n{action['instruction']}\n"
            f"Expected observation: {action.get('expected_observation') or ''}\n\n"
            f"CURRENT CONDITIONS:\n{conds}\n\n"
            + (f"OPEN CONFLICTS / UNEXPECTED OUTCOMES (MUST RESOLVE):\n{open_conflicts}\n\n" if open_conflicts else "")
            + (f"FALSIFIED HYPOTHESES (do NOT repeat):\n{falsified_hyps}\n\n" if falsified_hyps else "")
            + f"{ref_block}"
        )

    return (
        f"{role_hdr}\n\n"
        f"ORIGINAL TASK SPECIFICATION:\n{graph['goal_statement']}\n\n"
        f"ASSIGNED ACTION ({action['id']} — {action['title']}):\n{action['instruction']}\n"
        f"Expected observation: {action.get('expected_observation') or ''}\n\n"
        f"CURRENT GRAPH CONDITIONS & SUB-CONDITIONS:\n{conds or '  (none)'}\n\n"
        + (f"OPEN CONFLICTS / UNEXPECTED OUTCOMES (MUST RESOLVE):\n{open_conflicts}\n\n" if open_conflicts else "")
        + f"OBSERVED POINTER-GROUNDED FACTS:\n{obs_facts or '  (none)'}\n\n"
        f"ACTIVE HYPOTHESES & FALSIFIERS:\n{active_hyps or '  (none)'}\n\n"
        + (f"FALSIFIED HYPOTHESES:\n{falsified_hyps}\n\n" if falsified_hyps else "")
        + (f"OPEN QUESTIONS:\n{open_qs}\n\n" if open_qs else "")
        + f"{ref_block}"
    )
