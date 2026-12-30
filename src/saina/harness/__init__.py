"""`saina.harness` — Graph-backed epistemic harness SDK (in-process library, zero required dependencies).

Public API:
  - `Harness`, `Loop`, `GraphStore`
  - `ModelAdapter`, `OpenAICompatibleModel`, `ModelResponse`
  - `WorkerAdapter`, `PiWorker`, `LocalSnapshotManager`, `ManifestDiff`
  - `Receipt`, `RunResult`, `ConditionNode`, `FactNode`, `ConflictNode`, `QuestionNode`, `ActionNode`, `ROOT_ID`
  - `scan_workspace`, `format_workspace_tree`, `compile_worker_packet`
  - `serve_ui`, `export_html`, `discover_sessions`, `append_steer`
  - `serve_store` (optional thin HTTP wrapper for multi-process/cross-language workers)
"""

from .dataset import export_dataset, extract_run_examples
from .http import serve_store
from .loop import Harness, Loop
from .models import GeminiNativeModel, OpenAICompatibleModel, extract_json_object
from .packets import compile_worker_packet
from .planner import GRAPH_PLANNER_SYSTEM, compact_tool_index, format_planner_input, run_planner_turn
from .routing import Route, RoutingPolicy, SingleWorkerMonitor
from .scanner import format_workspace_tree, scan_workspace
from .store import GraphStore
from .types import (
    ROOT_ID,
    ActionNode,
    ConditionNode,
    ConflictNode,
    FactNode,
    ModelAdapter,
    ModelResponse,
    QuestionNode,
    Receipt,
    RunResult,
    WorkerAdapter,
)
from .ui import append_steer, discover_sessions, export_html, load_session_bundle, serve_ui
from .workers import LocalSnapshotManager, ManifestDiff, PiWorker, infer_inspected_files, parse_pi_session_jsonl

__all__ = [
    "ROOT_ID",
    "ActionNode",
    "ConditionNode",
    "ConflictNode",
    "FactNode",
    "GRAPH_PLANNER_SYSTEM",
    "GeminiNativeModel",
    "GraphStore",
    "Harness",
    "LocalSnapshotManager",
    "Loop",
    "ManifestDiff",
    "ModelAdapter",
    "ModelResponse",
    "OpenAICompatibleModel",
    "PiWorker",
    "QuestionNode",
    "Receipt",
    "Route",
    "RoutingPolicy",
    "RunResult",
    "SingleWorkerMonitor",
    "WorkerAdapter",
    "append_steer",
    "compact_tool_index",
    "compile_worker_packet",
    "discover_sessions",
    "export_dataset",
    "export_html",
    "extract_run_examples",
    "extract_json_object",
    "format_planner_input",
    "format_workspace_tree",
    "infer_inspected_files",
    "load_session_bundle",
    "parse_pi_session_jsonl",
    "run_planner_turn",
    "scan_workspace",
    "serve_store",
    "serve_ui",
]
