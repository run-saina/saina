"""Core typed records and adapter protocols for `saina.harness`."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

ROOT_ID = "g1"


@dataclass
class ConditionNode:
    id: str
    text: str
    kind: str = "necessary"  # necessary | constraint | acceptance
    parent_id: str = ROOT_ID
    status: str = "unknown"  # unknown | satisfied | unsatisfied | conflicting
    evidence_receipt_ids: list[str] = field(default_factory=list)
    author: str = "planner"


@dataclass
class FactNode:
    id: str
    statement: str
    type: str = "observed"  # observed | predicted
    parent_id: str = ROOT_ID
    status: str = "active"  # active | confirmed | falsified | invalidated
    confidence: float = 1.0
    falsifier: str = ""
    depends_on: list[str] = field(default_factory=list)
    receipt_ids: list[str] = field(default_factory=list)
    pointers: list[str] = field(default_factory=list)
    author: str = "planner"


@dataclass
class ConflictNode:
    id: str
    statement: str
    parent_id: str = ROOT_ID
    kind: str = "spec_violation"  # spec_violation | contradiction | advisory
    spec_basis: str = ""
    side_a: str = ""
    side_b: str = ""
    status: str = "open"  # open | resolved
    resolution: str = ""
    pointers: list[str] = field(default_factory=list)
    receipt_ids: list[str] = field(default_factory=list)
    resolution_receipt_ids: list[str] = field(default_factory=list)
    author: str = "planner"


@dataclass
class QuestionNode:
    id: str
    prompt: str
    parent_id: str = ROOT_ID
    target_id: str = ""
    why: str = ""
    evidence_criteria: str = ""
    status: str = "open"  # open | answered
    answer_receipt_ids: list[str] = field(default_factory=list)
    author: str = "planner"


@dataclass
class ActionNode:
    id: str
    title: str
    instruction: str
    parent_id: str = ROOT_ID
    tool_scope: str = "read_only"  # read_only | read_write | blind_verify
    thinking: str = "low"  # low | medium
    session_mode: str = "fresh"  # fresh | continue:<worker_id>
    preconditions: list[str] = field(default_factory=list)
    target_condition_ids: list[str] = field(default_factory=list)
    target_question_ids: list[str] = field(default_factory=list)
    target_hypothesis_ids: list[str] = field(default_factory=list)
    context_receipt_ids: list[str] = field(default_factory=list)
    expected_observation: str = ""
    status: str = "open"  # open | running | done | failed | cancelled
    receipt_id: str | None = None
    worker_id: str | None = None


@dataclass
class Receipt:
    """Typed output produced by a disposable worker execution and stored in the Receipt Pool."""

    action_id: str
    worker_id: str
    tool_scope: str = "read_only"
    thinking: str = "low"
    use_continue: bool = False
    exit_code: int = 0
    timed_out: bool = False
    complete: bool = True
    stop_reason: str = "completed"
    tool_calls: int = 0
    snapshot_id: str | None = None
    workspace_mutated: bool = False
    inspected_files: list[str] = field(default_factory=list)
    modified_files: list[str] = field(default_factory=list)
    added_files: list[str] = field(default_factory=list)
    diff_summary: str = ""
    artifact_manifest: str = ""
    code_diff: str = ""
    summary: str = ""
    tool_receipts: str = ""
    cost_usd: float = 0.0
    input_tokens: int = 0
    cache_tokens: int = 0
    output_tokens: int = 0
    kv_cache_pct: float = 0.0
    elapsed_s: float = 0.0
    id: str = ""
    ts: str = ""
    status: str = "pending"
    write_revision: int = 0

    deleted_files: list[str] = field(default_factory=list)
    escalation: dict[str, Any] = field(default_factory=dict)
    trajectory: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ModelResponse:
    """Result of one stateless Graph Planner model call."""

    ok: bool
    patch: dict[str, Any] | None = None
    error: str | None = None
    fallback_effort_used: str | None = None
    cost_usd: float = 0.0
    input_tokens: int = 0
    cache_tokens: int = 0
    output_tokens: int = 0
    elapsed_s: float = 0.0


@dataclass
class RunResult:
    """Complete outcome, cost accounting, and mechanism fidelity returned by `Harness.run` / `Loop.run`."""

    goal_status: str
    turns: int
    write_revision: int
    state_dir: Path
    planner_cost_usd: float
    worker_cost_usd: float
    total_cost_usd: float
    worker_kv_cache_pct: float
    elapsed_s: float
    connectivity: dict[str, int]
    mechanism_fidelity: dict[str, Any]
    telemetry: dict[str, Any]
    final_summary: str = ""


@runtime_checkable
class ModelAdapter(Protocol):
    """Protocol for stateless Graph Planner LLM backends."""

    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        reasoning_effort: str = "low",
    ) -> ModelResponse:
        ...


@runtime_checkable
class WorkerAdapter(Protocol):
    """Protocol for disposable execution workers (Pi, Claude Code, Codex, Docker, custom)."""

    async def execute(
        self,
        *,
        action: dict[str, Any],
        worker_id: str,
        packet: str,
        packet_path: Path,
        workspace: Path,
        use_continue: bool,
        known_baseline_files: list[str],
    ) -> Receipt:
        ...
