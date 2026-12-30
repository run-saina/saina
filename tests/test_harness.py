"""Comprehensive unit and end-to-end tests for `saina.harness`."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
import subprocess
import urllib.request

import pytest

from saina.cli import main as saina_cli_main
from saina.harness import (
    ROOT_ID,
    GraphStore,
    Harness,
    LocalSnapshotManager,
    ModelResponse,
    Receipt,
    append_steer,
    compile_worker_packet,
    discover_sessions,
    export_html,
    scan_workspace,
    serve_store,
)


def _make_sample_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "repo"
    (ws / "pkg").mkdir(parents=True)
    (ws / "docs").mkdir(parents=True)
    (ws / ".git").mkdir(parents=True)
    (ws / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (ws / "docs" / "spec.md").write_text("See `pkg/core.py` and `pkg/api.py` for details.\n", encoding="utf-8")
    (ws / "pkg" / "__init__.py").write_text("from .api import compute\n", encoding="utf-8")
    (ws / "pkg" / "core.py").write_text(
        "def helper(x):\n    return x + 1\n\ndef unused_public(y):\n    return y * 2\n",
        encoding="utf-8",
    )
    (ws / "pkg" / "api.py").write_text(
        "from pkg.core import helper\n\ndef compute(x):\n    return helper(x)\n",
        encoding="utf-8",
    )
    return ws


def test_scan_workspace_builds_call_stack_and_links(tmp_path: Path) -> None:
    ws = _make_sample_workspace(tmp_path)
    wg = scan_workspace(ws)
    assert wg["total_files"] == 4
    assert ".git/config" not in wg["files"]
    assert "pkg/core.py" in wg["files"]
    assert "pkg/api.py" in wg["files"]

    links = {(l["from"], l["to"], l["relation"]) for l in wg["file_links"]}
    assert ("pkg/api.py", "pkg/core.py", "imports") in links
    assert ("docs/spec.md", "pkg/core.py", "references") in links

    calls = {(c["caller"], c["callee"]) for c in wg["call_edges"]}
    assert ("pkg/api.py:compute", "pkg/core.py:helper") in calls
    assert "pkg/core.py:unused_public" in wg["uncalled_public_symbols"]
    assert "pkg/core.py:helper" not in wg["uncalled_public_symbols"]


def test_graph_store_invariants_conflicts_and_steer(tmp_path: Path) -> None:
    ws = _make_sample_workspace(tmp_path)
    wg = scan_workspace(ws)
    store = GraphStore(tmp_path / "state", "Fix compute(x)", workspace_graph=wg)

    # Rooted tree invariant & ID collision safety
    res = store.apply_patch(
        {
            "add_conditions": [{"id": "c1", "text": "compute(2) == 3", "parent_id": "nonexistent_parent"}],
            "add_facts": [{"id": "c1", "statement": "colliding id must allocate fresh id", "parent_id": "c1"}],
            "add_conflicts": [
                {
                    "id": "x1",
                    "parent_id": "c1",
                    "kind": "spec_violation",
                    "spec_basis": "docs/spec.md",
                    "statement": "Off-by-one bug",
                    "pointers": ["pkg/core.py:1-2", "docs/spec.md:1"],
                },
                {
                    "id": "x2",
                    "parent_id": "c1",
                    "kind": "advisory",
                    "statement": "Style preference only",
                },
            ],
            "outcome": "run_frontier",
        }
    )
    assert res["ok"] is True
    assert store.conditions["c1"].parent_id == ROOT_ID
    assert "f1" in store.facts  # collision with c1 avoided
    state = store.to_dict()
    assert state["connectivity"]["orphan_nodes"] == 0
    assert any(l["relation"] == "conflicts_with" for l in state["workspace_graph"]["file_links"])

    # Cannot mark satisfied or finish without complete current-revision blind_verify receipt
    w_rec = store.add_receipt(
        Receipt(
            action_id="a1",
            worker_id="worker_01_a1",
            tool_scope="read_write",
            workspace_mutated=True,
            modified_files=["pkg/core.py"],
            code_diff="--- a/pkg/core.py\n+++ b/pkg/core.py\n@@ -1 +1 @@\n-x\n+x+1",
            tool_calls=2,
            summary="updated",
        )
    )
    blocked = store.apply_patch(
        {
            "update_conditions": [{"id": "c1", "status": "satisfied", "evidence_receipt_ids": [w_rec["id"]]}],
            "resolve_conflicts": [{"id": "x1", "resolution": "done", "evidence_receipt_ids": [w_rec["id"]]}],
            "outcome": "finish",
        }
    )
    assert blocked["effective_outcome"] == "blocked_finish"
    assert len(blocked["invariant_errors"]) >= 2

    # Blast radius detects pkg/api.py depends on modified pkg/core.py
    assert "pkg/api.py" in store.to_dict()["workspace_graph"]["coverage"]["blast_radius_files"]

    # Incomplete blind_verify is also rejected
    inc_rec = store.add_receipt(
        Receipt(
            action_id="a2",
            worker_id="worker_02_a2",
            tool_scope="blind_verify",
            complete=False,
            stop_reason="stopped_mid_tool",
            tool_calls=3,
            summary="incomplete",
        )
    )
    blocked2 = store.apply_patch(
        {
            "update_conditions": [{"id": "c1", "status": "satisfied", "evidence_receipt_ids": [inc_rec["id"]]}],
            "outcome": "finish",
        }
    )
    assert blocked2["effective_outcome"] == "blocked_finish"

    # Complete blind_verify with tool_calls >= 1 allows resolution + finish (advisory x2 does NOT block!)
    ok_rec = store.add_receipt(
        Receipt(
            action_id="a3",
            worker_id="worker_03_a3",
            tool_scope="blind_verify",
            complete=True,
            tool_calls=4,
            summary="all checks passed",
        )
    )
    done = store.apply_patch(
        {
            "update_conditions": [{"id": "c1", "status": "satisfied", "evidence_receipt_ids": [ok_rec["id"]]}],
            "resolve_conflicts": [{"id": "x1", "resolution": "verified", "evidence_receipt_ids": [ok_rec["id"]]}],
            "outcome": "finish",
        }
    )
    assert done["effective_outcome"] == "verified"
    assert store.goal_status == "verified"

    # Steer inbox consumption
    append_steer(tmp_path / "state", {"op": "add_condition", "text": "No global state"})
    assert store.consume_steer_inbox() == 1
    assert any(c.author == "human" and c.text == "No global state" for c in store.conditions.values())


def test_workspace_graph_rollup_above_150_files(tmp_path: Path) -> None:
    files = {f"dir_{i // 40}/f_{i}.py": {"status": "uninspected", "size_bytes": 10, "ext": ".py"} for i in range(170)}
    file_links = [
        {"from": f"dir_{i // 40}/f_{i}.py", "to": f"dir_{(i + 1) // 40}/f_{i + 1}.py", "relation": "imports", "source": "static_scan"}
        for i in range(169)
    ]
    call_edges = [{"caller": f"dir_{i // 40}/f_{i}.py:fn", "callee": f"dir_{(i + 1) // 40}/f_{i + 1}.py:fn"} for i in range(169)]
    wg = {"files": files, "file_links": file_links, "call_edges": call_edges, "uncalled_public_symbols": []}
    store = GraphStore(tmp_path / "state", "Large repo", workspace_graph=wg)

    view = store.to_dict()["workspace_graph"]
    assert view["mode"] == "rollup"
    assert view["files"] == {}
    assert view["file_links"] == []
    assert view["call_edges"] == []
    assert view["total_file_links_count"] == 169
    assert view["total_call_edges_count"] == 169

    # Touching one file brings ONLY its incident links/calls into view
    store.add_receipt(
        Receipt(action_id="a1", worker_id="worker_01", tool_scope="read_only", inspected_files=["dir_0/f_0.py"], tool_calls=1)
    )
    view2 = store.to_dict()["workspace_graph"]
    assert "dir_0/f_0.py" in view2["files"]
    assert len(view2["file_links"]) == 1
    assert len(view2["call_edges"]) == 1


def test_packet_compiler_rules_and_zero_leakage_and_no_silo_naming(tmp_path: Path) -> None:
    graph = {
        "goal_statement": "Make foo work.",
        "conditions": {"c1": {"id": "c1", "kind": "necessary", "status": "unknown", "parent_id": "g1", "text": "foo(1) == 2"}},
        "facts": {
            "f1": {"id": "f1", "type": "observed", "status": "active", "statement": "SECRET_FACT", "pointers": [], "receipt_ids": []},
            "h1": {"id": "h1", "type": "predicted", "status": "active", "confidence": 0.8, "statement": "SECRET_HYP", "falsifier": "test"},
        },
        "conflicts": {},
        "questions": {},
        "health_signals": {"blast_radius_files": ["pkg/api.py"]},
    }
    bv = compile_worker_packet(
        {"id": "a9", "title": "Verify", "instruction": "Verify all conditions", "tool_scope": "blind_verify"},
        graph,
        [],
        workspace_path=tmp_path,
        baseline_files=["pkg/core.py", "pkg/api.py"],
        worker_added_files=["tests/test_tmp.py"],
    )
    assert "SECRET_HYP" not in bv
    assert "SECRET_FACT" not in bv
    assert "PERTURBATION, MULTI-ENTITY & INPUT-PARAMETER VARIANT TESTING" in bv
    assert "ARTIFACT-LEVEL EXECUTABLE CHECKS" in bv
    assert "pkg/api.py" in bv

    ro = compile_worker_packet(
        {"id": "a1", "title": "Inspect", "instruction": "Inspect files", "tool_scope": "read_only"},
        graph,
        [],
    )
    assert "INPUT-SCHEMA & PARAMETER COVERAGE" in ro

    # Zero "silo" in Python SDK modules, and zero benchmark/task/domain/OS-tmp leakage across src/saina/harness/
    harness_dir = Path(__file__).resolve().parents[1] / "src" / "saina" / "harness"
    leakage_re = re.compile(
        r"session[-_]window|gc\.py|mvcc|lsm|sourcemap|flight[-_]dispatch|diaphragm|conveyance|IfcBuilding|CRAH|harbor"
        r"|basis-of-design|hard-gate|drawing/CAD|/tmp/intake_|\bRFI\b|addendum",
        re.I,
    )
    for py_file in sorted(harness_dir.glob("*.py")):
        text = py_file.read_text(encoding="utf-8")
        assert not re.search(r"\bsilo", text, re.I), f"Found forbidden 'silo' terminology in {py_file.name}"
        assert not leakage_re.search(text), f"Found benchmark/task leakage in {py_file.name}"


class _ScriptedModel:
    def __init__(self, patches: list[dict]) -> None:
        self._patches = list(patches)
        self.calls = 0

    async def complete_json(self, *, system_prompt: str, user_prompt: str, reasoning_effort: str = "low") -> ModelResponse:
        patch = self._patches[self.calls]
        self.calls += 1
        return ModelResponse(ok=True, patch=patch, cost_usd=0.001, input_tokens=500, output_tokens=150, elapsed_s=0.01)


class _ScriptedWorker:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def execute(
        self,
        *,
        action: dict,
        worker_id: str,
        packet: str,
        packet_path: Path,
        workspace: Path,
        use_continue: bool,
        known_baseline_files: list[str],
    ) -> Receipt:
        self.calls.append({"action_id": action["id"], "worker_id": worker_id, "scope": action["tool_scope"], "continue": use_continue})
        scope = action["tool_scope"]
        if scope == "read_only":
            if action["id"] == "a1":
                # Deliberately try to mutate workspace during read_only to verify auto-rollback!
                (workspace / "sneaky_temp.txt").write_text("should be rolled back", encoding="utf-8")
            return Receipt(
                action_id=action["id"],
                worker_id=worker_id,
                tool_scope="read_only",
                tool_calls=2,
                inspected_files=["pkg/core.py"] if action["id"] == "a1" else ["pkg/api.py"],
                summary=f"Inspected in {action['id']}",
                tool_receipts="[OK] cat pkg/core.py\nok",
                cost_usd=0.002,
                input_tokens=1000,
                cache_tokens=800,
                output_tokens=100,
                kv_cache_pct=80.0,
            )
        if scope == "read_write":
            (workspace / "pkg" / "core.py").write_text("def helper(x):\n    return x + 2\n", encoding="utf-8")
            return Receipt(
                action_id=action["id"],
                worker_id=worker_id,
                tool_scope="read_write",
                tool_calls=3,
                summary="Updated pkg/core.py",
                tool_receipts="[OK] edit pkg/core.py\nok",
                cost_usd=0.004,
                input_tokens=2000,
                cache_tokens=1800,
                output_tokens=200,
                kv_cache_pct=90.0,
            )
        return Receipt(
            action_id=action["id"],
            worker_id=worker_id,
            tool_scope="blind_verify",
            complete=True,
            tool_calls=4,
            summary="All conditions verified PASS",
            tool_receipts="[OK] pytest\n1 passed",
            cost_usd=0.003,
            input_tokens=1500,
            cache_tokens=1200,
            output_tokens=150,
            kv_cache_pct=80.0,
        )


def test_harness_end_to_end_export_http_and_cli(tmp_path: Path) -> None:
    ws = _make_sample_workspace(tmp_path)
    state_dir = tmp_path / "runs" / "run_01"

    patches = [
        # Turn 1: cold start with 2 parallel read_only probes
        {
            "rationale": "Extract condition and probe repo in parallel",
            "add_conditions": [{"id": "c1", "text": "helper(x) returns x + 2", "parent_id": "g1"}],
            "add_actions": [
                {"id": "a1", "parent_id": "c1", "title": "Probe core", "instruction": "Read pkg/core.py", "tool_scope": "read_only"},
                {"id": "a2", "parent_id": "c1", "title": "Probe api", "instruction": "Read pkg/api.py", "tool_scope": "read_only"},
            ],
            "outcome": "run_frontier",
        },
        # Turn 2: pool receipts, raise conflict, dispatch read_write
        {
            "rationale": "Found bug; schedule fix",
            "add_facts": [{"id": "f1", "parent_id": "a1", "statement": "helper returns x + 1", "pointers": ["pkg/core.py:2"], "receipt_ids": ["r1"]}],
            "add_conflicts": [
                {
                    "id": "x1",
                    "parent_id": "c1",
                    "kind": "spec_violation",
                    "spec_basis": "Goal requires x + 2",
                    "statement": "helper returns x + 1 instead of x + 2",
                    "pointers": ["pkg/core.py:2"],
                    "receipt_ids": ["r1"],
                }
            ],
            "add_actions": [
                {"id": "a3", "parent_id": "x1", "title": "Fix helper", "instruction": "Return x + 2", "tool_scope": "read_write"},
            ],
            "outcome": "run_frontier",
        },
        # Turn 3: dispatch blind_verify
        {
            "rationale": "Builder edited pkg/core.py; dispatch fresh blind_verify",
            "add_actions": [
                {"id": "a4", "parent_id": "c1", "title": "Blind verify", "instruction": "Verify helper(x) == x + 2", "tool_scope": "blind_verify", "thinking": "medium"},
            ],
            "outcome": "run_frontier",
        },
        # Turn 4: mark satisfied, resolve conflict, finish
        {
            "rationale": "Blind verify passed",
            "update_conditions": [{"id": "c1", "status": "satisfied", "evidence_receipt_ids": ["r4"]}],
            "resolve_conflicts": [{"id": "x1", "resolution": "Verified x + 2", "evidence_receipt_ids": ["r4"]}],
            "outcome": "finish",
        },
    ]

    model = _ScriptedModel(patches)
    worker = _ScriptedWorker()
    harness = Harness(model=model, worker=worker, workspace=ws, state_dir=state_dir)
    result = asyncio.run(harness.run("Update helper(x) to return x + 2"))

    assert result.goal_status == "verified"
    assert result.turns == 4
    assert result.write_revision == 1
    assert result.connectivity["orphan_nodes"] == 0
    assert result.mechanism_fidelity["parallel_frontiers_run"] == 1
    assert result.mechanism_fidelity["blind_verify_workers_complete"] == 1
    assert not (ws / "sneaky_temp.txt").exists()  # read_only auto-rollback enforced!
    assert "return x + 2" in (ws / "pkg" / "core.py").read_text(encoding="utf-8")
    assert (state_dir / "plan.md").is_file()
    assert (state_dir / "harness_telemetry.json").is_file()

    # Receipt r3 captured full unified diff
    r3 = json.loads((state_dir / "receipts" / "r3.json").read_text(encoding="utf-8"))
    assert "-    return x + 1" in r3["code_diff"]
    assert "+    return x + 2" in r3["code_diff"]

    # Visualizer discovery & single-file offline HTML export
    sessions = discover_sessions([tmp_path / "runs"])
    assert len(sessions) == 1
    assert sessions[0]["goal_status"] == "verified"

    trace_html = tmp_path / "trace.html"
    export_html(state_dir, trace_html)
    html_text = trace_html.read_text(encoding="utf-8")
    assert "window.__SAINA_STATIC_DATA__" in html_text
    assert "turn_04" in html_text

    # Optional thin HTTP store wrapper
    store = GraphStore(tmp_path / "http_state", "HTTP test")
    srv, url = serve_store(store, port=0, background=True)
    try:
        with urllib.request.urlopen(f"{url}/health", timeout=5) as resp:
            assert json.loads(resp.read().decode("utf-8"))["ok"] is True
    finally:
        srv.shutdown()
        srv.server_close()

    # CLI commands (`saina harness scan`, `export`, `steer`, `dataset`)
    assert saina_cli_main(["harness", "scan", str(ws), "--json"]) == 0
    assert saina_cli_main(["harness", "export", str(state_dir), "-o", str(tmp_path / "cli_trace.html")]) == 0
    assert (tmp_path / "cli_trace.html").is_file()
    assert saina_cli_main(["harness", "dataset", str(tmp_path / "runs"), "-o", str(tmp_path / "sft.jsonl")]) == 0
    sft_rows = [json.loads(ln) for ln in (tmp_path / "sft.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
    roles = {r["role"] for r in sft_rows}
    assert roles == {"planner", "read_only", "read_write", "blind_verify"}
    assert sum(1 for r in sft_rows if r["role"] == "planner") == 4
    assert saina_cli_main(["harness", "steer", str(state_dir), "--add-condition", "CLI steer test"]) == 0
    assert (state_dir / "steer.jsonl").is_file()


def test_openai_model_exponential_backoff_and_402_recovery(monkeypatch) -> None:
    import io
    import urllib.error
    import urllib.request
    from email.message import Message
    from saina.harness.models import OpenAICompatibleModel

    sleeps: list[float] = []
    seen_max_tokens: list[int | None] = []
    calls = {"n": 0}

    class _FakeResp:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def read(self) -> bytes:
            return self._body

    def fake_urlopen(req, timeout=0):
        calls["n"] += 1
        payload = json.loads(req.data.decode("utf-8"))
        seen_max_tokens.append(payload.get("max_tokens"))
        if calls["n"] == 1:
            hdrs = Message()
            raise urllib.error.HTTPError(
                req.full_url,
                402,
                "Payment Required",
                hdrs,
                io.BytesIO(b'{"message":"in_flight_budget_exhausted: Retry after in-flight requests settle"}'),
            )
        if calls["n"] == 2:
            hdrs = Message()
            hdrs["Retry-After"] = "25"
            raise urllib.error.HTTPError(
                req.full_url,
                429,
                "Too Many Requests",
                hdrs,
                io.BytesIO(b"rate limited"),
            )
        if calls["n"] == 3:
            hdrs = Message()
            raise urllib.error.HTTPError(
                req.full_url,
                503,
                "Service Unavailable",
                hdrs,
                io.BytesIO(b"upstream busy"),
            )
        body = json.dumps(
            {
                "choices": [{"message": {"content": '{"outcome": "finish"}'}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0001},
            }
        ).encode("utf-8")
        return _FakeResp(body)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    model = OpenAICompatibleModel(
        "deepseek/deepseek-v4.1-flash-1017",
        api_key="test-key",
        max_tokens=65536,
        max_attempts=5,
        base_backoff_s=2.0,
        max_backoff_s=60.0,
        jitter=False,
        sleep_fn=sleeps.append,
    )
    resp = asyncio.run(model.complete_json(system_prompt="sys", user_prompt="usr"))
    assert resp.ok is True
    assert resp.patch == {"outcome": "finish"}
    # Attempt 1: 402 transient -> floor 10s * 2^0 = 10s; Attempt 2: 429 w/ Retry-After=25 -> 25s; Attempt 3: 503 -> 2 * 2^2 = 8s
    assert sleeps == [10.0, 25.0, 8.0]
    assert seen_max_tokens == [65536, 16384, 16384, 16384]

    # Non-retryable 401 should fail immediately without sleeping
    sleeps.clear()

    def fake_401(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", Message(), io.BytesIO(b"bad key"))

    monkeypatch.setattr(urllib.request, "urlopen", fake_401)
    resp_401 = asyncio.run(model.complete_json(system_prompt="sys", user_prompt="usr"))
    assert resp_401.ok is False
    assert "401" in (resp_401.error or "")
    assert sleeps == []


def test_planner_prefix_immutability_and_gemini_native_cache_tokens(tmp_path: Path, monkeypatch) -> None:
    import io
    import urllib.error
    import urllib.request
    from email.message import Message
    from saina.harness import GeminiNativeModel, OpenAICompatibleModel, format_planner_input

    ws = _make_sample_workspace(tmp_path)
    wg = scan_workspace(ws)
    store = GraphStore(
        tmp_path / "cache_state",
        "Exact task specification text.",
        workspace_tree="pkg/core.py\npkg/api.py",
        workspace_graph=wg,
    )
    p1 = format_planner_input(store.get_state_payload(), extra_header="TIME LEFT: 350m")
    store.apply_patch({"add_conditions": [{"id": "c1", "text": "cond 1", "parent_id": "g1"}], "outcome": "run_frontier"})
    store.add_receipt(Receipt(action_id="a1", worker_id="w1", tool_scope="read_only", tool_calls=1, summary="done"))
    p2 = format_planner_input(store.get_state_payload(), extra_header="TIME LEFT: 312m")

    # Immutable prefix (TASK SPECIFICATION + INITIAL WORKSPACE TREE) must be byte-identical across turns
    marker = "\n\nCURRENT GRAPH TURN:"
    assert marker in p1 and marker in p2
    prefix1 = p1.split(marker, 1)[0]
    prefix2 = p2.split(marker, 1)[0]
    assert prefix1 == prefix2
    assert "Exact task specification text." in prefix1
    assert "pkg/core.py" in prefix1

    # GeminiNativeModel: native /v1beta endpoint, thinkingLevel (no thinkingBudget), cachedContentTokenCount + backoff
    sleeps: list[float] = []
    seen_reqs: list[tuple[str, dict]] = []
    calls = {"n": 0}

    class _FakeResp:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return self._body

    def fake_gemini_urlopen(req, timeout=0):
        calls["n"] += 1
        body = json.loads(req.data.decode("utf-8"))
        seen_reqs.append((req.full_url, body))
        if calls["n"] == 1:
            hdrs = Message()
            hdrs["Retry-After"] = "7"
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", hdrs, io.BytesIO(b"quota"))
        resp_obj = {
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {"text": "hidden thoughts", "thought": True},
                            {"text": '{"outcome": "run_frontier"}'},
                        ]
                    },
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 12000,
                "cachedContentTokenCount": 11400,
                "candidatesTokenCount": 120,
                "thoughtsTokenCount": 300,
            },
        }
        return _FakeResp(json.dumps(resp_obj).encode("utf-8"))

    monkeypatch.setattr(urllib.request, "urlopen", fake_gemini_urlopen)
    gmodel = GeminiNativeModel(
        "google-cloud/gemini-4-hydrogen",
        api_key="g-key",
        base_url="http://localhost:4000",
        jitter=False,
        sleep_fn=sleeps.append,
    )
    gresp = asyncio.run(gmodel.complete_json(system_prompt="sys", user_prompt="usr", reasoning_effort="xhigh"))
    assert gresp.ok is True
    assert gresp.patch == {"outcome": "run_frontier"}
    assert gresp.input_tokens == 12000
    assert gresp.cache_tokens == 11400
    assert gresp.output_tokens == 420
    assert sleeps == [10.0]
    url, payload = seen_reqs[-1]
    assert url == "http://localhost:4000/v1beta/models/gemini-4-hydrogen:generateContent"
    tc = payload["generationConfig"]["thinkingConfig"]
    assert tc == {"thinkingLevel": "XHIGH"}
    assert "thinkingBudget" not in tc

    # OpenAICompatibleModel: extracts cached_tokens and attaches ephemeral cache_control for Claude
    seen_oai: list[dict] = []

    def fake_oai_urlopen(req, timeout=0):
        seen_oai.append(json.loads(req.data.decode("utf-8")))
        resp_obj = {
            "choices": [{"message": {"content": '{"outcome": "finish"}'}, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": 5000,
                "completion_tokens": 100,
                "prompt_tokens_details": {"cached_tokens": 4500},
            },
        }
        return _FakeResp(json.dumps(resp_obj).encode("utf-8"))

    monkeypatch.setattr(urllib.request, "urlopen", fake_oai_urlopen)
    omodel = OpenAICompatibleModel("anthropic/claude-opus-5-5", api_key="k", jitter=False)
    oresp = asyncio.run(omodel.complete_json(system_prompt="static sys", user_prompt="usr"))
    assert oresp.ok is True
    assert oresp.cache_tokens == 4500
    assert seen_oai[0]["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}


def test_pi_worker_empty_summary_recovery_and_guard(tmp_path: Path) -> None:
    import stat
    from saina.harness import PiWorker

    def _make_fake_pi(script_path: Path, *, emit_text_on_continue: bool) -> None:
        script_path.write_text(
            "#!/usr/bin/env python3\n"
            "import json, pathlib, sys\n"
            "args = sys.argv[1:]\n"
            "sdir = pathlib.Path(args[args.index('--session-dir') + 1])\n"
            "sdir.mkdir(parents=True, exist_ok=True)\n"
            "sf = sdir / 'session.jsonl'\n"
            "is_cont = '--continue' in args\n"
            "if not is_cont:\n"
            "    ev1 = {'type': 'message', 'message': {'role': 'assistant', 'usage': {'input': 100, 'cacheRead': 0, 'output': 20}, 'content': [{'type': 'toolCall', 'id': 'tc1', 'name': 'bash', 'arguments': {'command': 'ls'}}]}}\n"
            "    ev2 = {'type': 'message', 'message': {'role': 'toolResult', 'toolCallId': 'tc1', 'toolName': 'bash', 'content': [{'type': 'text', 'text': 'ok'}]}}\n"
            "    ev3 = {'type': 'message', 'message': {'role': 'assistant', 'usage': {'input': 20, 'cacheRead': 100, 'output': 5}, 'content': []}}\n"
            "    with sf.open('a', encoding='utf-8') as fp:\n"
            "        for e in (ev1, ev2, ev3):\n"
            "            fp.write(json.dumps(e) + '\\n')\n"
            "    print(json.dumps(ev3))\n"
            "else:\n"
            f"    content = [{{'type': 'text', 'text': 'Recovered summary text'}}] if {emit_text_on_continue!r} else []\n"
            "    ev = {'type': 'message', 'message': {'role': 'assistant', 'usage': {'input': 10, 'cacheRead': 120, 'output': 15}, 'content': content}}\n"
            "    with sf.open('a', encoding='utf-8') as fp:\n"
            "        fp.write(json.dumps(ev) + '\\n')\n"
            "    print(json.dumps(ev))\n",
            encoding="utf-8",
        )
        script_path.chmod(script_path.stat().st_mode | stat.S_IEXEC)

    # Case 1: 1-shot continue nudge succeeds and recovers summary + sums token usage
    fake_ok = tmp_path / "fake_pi_ok.py"
    _make_fake_pi(fake_ok, emit_text_on_continue=True)
    w_ok = PiWorker(sessions_root=tmp_path / "sess_ok", pi_bin=str(fake_ok))
    r_ok = asyncio.run(
        w_ok.execute(
            action={"id": "a1", "tool_scope": "read_only", "thinking": "low"},
            worker_id="w1",
            packet="inspect",
            packet_path=tmp_path / "p1.md",
            workspace=tmp_path,
            use_continue=False,
            known_baseline_files=[],
        )
    )
    assert r_ok.complete is True
    assert r_ok.stop_reason == "completed"
    assert r_ok.summary == "Recovered summary text"
    assert r_ok.tool_calls == 1
    assert r_ok.input_tokens == 350
    assert r_ok.cache_tokens == 220

    # Case 2: nudge also emits no text while JSONL stdout is non-empty -> MUST mark empty_summary, complete=False
    fake_empty = tmp_path / "fake_pi_empty.py"
    _make_fake_pi(fake_empty, emit_text_on_continue=False)
    w_empty = PiWorker(sessions_root=tmp_path / "sess_empty", pi_bin=str(fake_empty))
    r_empty = asyncio.run(
        w_empty.execute(
            action={"id": "a2", "tool_scope": "read_only", "thinking": "low"},
            worker_id="w2",
            packet="inspect",
            packet_path=tmp_path / "p2.md",
            workspace=tmp_path,
            use_continue=False,
            known_baseline_files=[],
        )
    )
    assert r_empty.complete is False
    assert r_empty.stop_reason == "empty_summary"
    assert r_empty.summary == "(no assistant summary)"


def test_downgrade_conflict_guards(tmp_path: Path) -> None:
    store = GraphStore(tmp_path / "state", "Enforce spec strictly")
    store.apply_patch(
        {
            "add_conditions": [{"id": "c1", "text": "Output matches spec", "parent_id": "g1"}],
            "add_conflicts": [{"id": "x1", "parent_id": "c1", "kind": "spec_violation", "statement": "Speculative probe conflict"}],
            "outcome": "run_frontier",
        }
    )

    # 1. Cannot downgrade x1 on the SAME turn as finish()
    bv1 = store.add_receipt(
        Receipt(action_id="a1", worker_id="w1", tool_scope="blind_verify", complete=True, tool_calls=2, summary="c1 ok")
    )
    blk1 = store.apply_patch(
        {
            "update_conditions": [{"id": "c1", "status": "satisfied", "evidence_receipt_ids": [bv1["id"]]}],
            "downgrade_conflict_ids": ["x1"],
            "outcome": "finish",
        }
    )
    assert blk1["effective_outcome"] == "blocked_finish"
    assert store.conflicts["x1"].kind == "spec_violation"

    # 2. Cannot downgrade a conflict raised by a current-revision blind_verify receipt even on run_frontier
    store.apply_patch(
        {
            "add_conflicts": [
                {
                    "id": "x2",
                    "parent_id": "c1",
                    "kind": "spec_violation",
                    "statement": "Caught by blind_verify",
                    "receipt_ids": [bv1["id"]],
                }
            ],
            "outcome": "run_frontier",
        }
    )
    blk2 = store.apply_patch({"downgrade_conflict_ids": ["x2"], "outcome": "run_frontier"})
    assert blk2["ok"] is False
    assert store.conflicts["x2"].kind == "spec_violation"

    # 3. Downgrading a non-blind-verify conflict on a non-finish turn succeeds and is logged loudly
    ok_dg = store.apply_patch({"downgrade_conflict_ids": ["x1"], "outcome": "run_frontier"})
    assert ok_dg["ok"] is True
    assert store.conflicts["x1"].kind == "advisory"
    assert len(store.to_dict()["conflicts_downgraded_by_planner"]) == 1
