"""Regression tests for the public routing API and pre-planning handoff invariants."""

import asyncio
import json
from pathlib import Path
import subprocess
import sys
import tarfile

import pytest

from saina.harness import (
    GraphStore,
    Harness,
    Receipt,
    RoutingPolicy,
    SingleWorkerMonitor,
    format_planner_input,
)


@pytest.fixture()
def harness(tmp_path: Path) -> Harness:
    workspace = tmp_path / "files"
    workspace.mkdir()
    # Exercise the actual SDK dependency scanner and snapshot manager on SDK source.
    source = Path(__file__).parents[1] / "src/saina/harness"
    for name in ("types.py", "routing.py", "planner.py", "store.py", "__init__.py"):
        (workspace / name).write_bytes((source / name).read_bytes())
    # Zero planner turns lets these tests inspect the exact stateless planner input
    # before a model is called. No model or worker is fabricated.
    return Harness(model=None, worker=None, workspace=workspace, state_dir=tmp_path / "state", max_turns=0)


def test_routing_and_explicit_harness(harness: Harness) -> None:
    policy = RoutingPolicy()
    assert policy.route("Discuss", {"kind": "chat"}) == "chat"
    assert policy.route("Read", {"kind": "single_worker"}) == "single_worker"
    for override in (
        {"multi_step": True},
        {"independent_verification": True},
        {"routes": {"blind_verify": "agy"}},
    ):
        assert policy.route("Build", {"kind": "single_worker", **override}) == "harness"
    assert asyncio.run(harness.dispatch("Hello", {"kind": "chat"})) is None
    assert not harness.state_dir.exists()

    class Conversational(RoutingPolicy):
        def route(self, goal, context):
            return "chat"

    harness.routing_policy = Conversational()
    assert asyncio.run(harness.dispatch("Discuss", {})) is None
    assert asyncio.run(harness.run("Explicit graph")).turns == 0
    assert (harness.state_dir / "state.json").exists()


def test_handoff_receipt_and_rollback(harness: Harness) -> None:
    root = harness.workspace
    before = {p.name: p.read_bytes() for p in root.iterdir()}
    baseline = harness.prepare_baseline()
    original = baseline.snapshot_path("snap_001").read_bytes()
    (root / "routing.py").unlink()
    (root / "types.py").write_bytes(before["types.py"] + b"\n# note\n")
    (root / "notes.txt").write_text("Added file\n")
    cmd = [
        sys.executable,
        "-I",
        "-B",
        "-c",
        "from pathlib import Path; print(Path('types.py').read_text().splitlines()[-1])",
    ]
    observed = subprocess.check_output(cmd, cwd=root, text=True).strip()
    seed = Receipt(
        action_id="initial",
        worker_id="worker_01_initial",
        tool_scope="read_write",
        tool_calls=1,
        inspected_files=["types.py"],
        tool_receipts=f"[OK] {cmd}\n{observed}",
        summary="Changed SDK files.",
        cost_usd=0.2,
        escalation={"reason": "Cross-file edit", "findings": observed, "open_questions": ["Any dependents?"]},
    )
    result = asyncio.run(harness.escalate_from_receipt("Inspect SDK changes", seed, baseline))
    assert result.turns == 0 and result.write_revision == 1
    assert result.worker_cost_usd == 0.2 and result.mechanism_fidelity["workers_total"] == 1
    assert baseline.snapshot_path("snap_001").read_bytes() == original
    with tarfile.open(baseline.snapshot_path("snap_002")) as archive:
        assert archive.extractfile("types.py").read() == (root / "types.py").read_bytes()
    store = harness.store
    payload = store.get_state_payload()
    (receipt,) = payload["pending_receipts"]
    assert receipt["id"] == "r1" and receipt["status"] == "pending"
    assert receipt["deleted_files"] == ["routing.py"]
    assert receipt["added_files"] == ["notes.txt"]
    assert receipt["modified_files"] == receipt["inspected_files"] == ["types.py"]
    assert store.current_snapshot_id == "snap_002"
    assert store.actions["initial"].receipt_id == "r1"
    prompt = format_planner_input(payload)
    assert all(
        s in prompt
        for s in ("RECEIPT r1", "Cross-file edit", "Any dependents?", "+# note", "/dev/null", observed)
    )
    assert json.loads((result.state_dir / "phase_snapshots/turn_00.json").read_text())["turn"] == 0
    patch = store.apply_patch(
        {
            "add_conditions": [{"id": "c1", "text": "Changes work."}],
            "update_conditions": [{"id": "c1", "status": "satisfied", "evidence_receipt_ids": ["r1"]}],
            "outcome": "finish",
        }
    )
    assert patch["effective_outcome"] == "blocked_finish"
    assert store.get_receipt("r1")["status"] == "incorporated"
    assert store.get_state_payload()["pending_receipts"] == []
    baseline.rollback("snap_001")
    store.record_rollback("snap_001", baseline.diff("snap_001", "snap_001"))
    assert store.current_snapshot_id == "snap_001" and "notes.txt" not in store.workspace_files
    assert {p.name: p.read_bytes() for p in root.iterdir()} == before
    with pytest.raises(FileExistsError):
        asyncio.run(harness.escalate_from_receipt("Replay", seed, baseline))


def test_worker_request_tool(harness: Harness) -> None:
    baseline = harness.prepare_baseline()
    monitor = SingleWorkerMonitor(RoutingPolicy(), baseline, baseline.workspace_graph, False)
    subprocess.run(
        [
            sys.executable,
            "-I",
            str(monitor.tool),
            "--directory",
            str(monitor.inbox),
            "Spec contradiction",
            "Incompatible inputs",
            "Which version applies?",
        ],
        check=True,
    )
    monitor.record("escalate_to_graph", True)
    assert monitor.escalation == {
        "trigger": "worker_request",
        "reason": "Spec contradiction",
        "findings": "Incompatible inputs",
        "open_questions": ["Which version applies?"],
    }


def test_blast_radius(harness: Harness) -> None:
    baseline = harness.prepare_baseline()
    monitor = SingleWorkerMonitor(RoutingPolicy(), baseline, baseline.workspace_graph, True)
    root = harness.workspace
    (root / "notes.txt").write_text("Independent")
    (root / "other.md").write_text("Independent")
    monitor.record("write", True, False)
    assert not monitor.escalation
    with (root / "types.py").open("a") as out:
        out.write("\n# Change\n")
    monitor.record("write", True, False)
    assert monitor.escalation["trigger"] == "blast_radius"
    assert "store.py" in monitor.escalation["dependents"]


def test_post_edit_check(harness: Harness) -> None:
    (harness.workspace / "test_contract.py").write_text(
        "import unittest\nclass T(unittest.TestCase):\n def test_input(self): self.assertTrue(True)\n"
    )
    baseline = harness.prepare_baseline()
    monitor = SingleWorkerMonitor(RoutingPolicy(), baseline, baseline.workspace_graph, True)

    def check():
        run = subprocess.run(
            [sys.executable, "-I", "-B", "-m", "unittest", "discover", "-p", "test_contract.py"],
            cwd=harness.workspace,
            capture_output=True,
        )
        monitor.record("python -m unittest test_contract", run.returncode == 0)
        return run.returncode

    assert check() == 0
    assert not monitor.escalation
    (harness.workspace / "test_contract.py").write_text(
        "import unittest\nclass T(unittest.TestCase):\n def test_input(self): self.fail('invalid input')\n"
    )
    assert check() != 0
    assert monitor.escalation["trigger"] == "failed_check"


def test_retry_loop(harness: Harness) -> None:
    baseline = harness.prepare_baseline()
    retry = SingleWorkerMonitor(RoutingPolicy(), baseline, baseline.workspace_graph, False)
    retry.record("read missing", False)
    retry.record("read missing", True)
    retry.record("read missing", False)
    assert not retry.escalation
    retry.record("read missing", False)
    assert retry.escalation["trigger"] == "retry_loop"


def test_seed_cannot_forge_verification(harness: Harness) -> None:
    with pytest.raises(ValueError, match="verifier"):
        GraphStore(
            harness.state_dir,
            "Check",
            seed_receipts=[Receipt("action", "worker", "blind_verify", tool_calls=1)],
        )


def test_read_only_tool_result(harness: Harness) -> None:
    baseline = harness.prepare_baseline()
    monitor = SingleWorkerMonitor(RoutingPolicy(), baseline, baseline.workspace_graph, False)
    run = subprocess.run(
        [sys.executable, "-I", str(monitor.tool), "Spec contradiction", "Conflict", "Which spec?"],
        check=True, capture_output=True, text=True,
    )
    monitor.record("command_execution(cat report.txt)", True, output=run.stdout)
    assert not monitor.escalation
    monitor.record("command_execution(/opt/bin/escalate_to_graph ...)", True, output=run.stdout)
    assert monitor.escalation["findings"] == "Conflict"
    assert monitor.escalation["open_questions"] == ["Which spec?"]
    assert not (monitor.inbox / "request.json").exists()


def test_replacement_link_cannot_escape_handoff(harness: Harness, tmp_path: Path) -> None:
    baseline = harness.prepare_baseline()
    external = tmp_path / "external.py"
    external.write_text("unrelated content")
    replaced = harness.workspace / "types.py"
    replaced.unlink()
    replaced.symlink_to(external)
    assert "types.py" in baseline.changed_since_baseline()
    assert "unrelated content" not in baseline.code_diff("snap_001", ["types.py"])
