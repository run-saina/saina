# Routing a conversation turn

The interface owns the conversation and asks its selected model for an intent alongside the public reply. Pass that intent to `Harness.dispatch`. The default `RoutingPolicy` uses the supplied fields, so selecting a route does not require another inference call.

| Interface decision | Execution | Return value |
| --- | --- | --- |
| `kind="chat"` | The interface answers directly | `None` |
| `kind="single_worker"` | One bounded action with promotion enabled | `Receipt` or `RunResult` |
| `kind="harness"` | Full graph and planner loop | `RunResult` |

Set `read_only=False` only for authorized edits. The default is read-only for a single worker. For execution tasks, `multi_step=True`, `independent_verification=True`, an explicit verifier assignment, or multiple role assignments select the full harness. Unknown tasks default to the full harness. Override `RoutingPolicy.route(goal, context)` and pass `routing_policy=` to change this decision. Explicit `Harness.run` and `Loop.run` still start the full loop.

```python
from saina.harness import Harness, Receipt, RoutingPolicy

harness = Harness(model=planner, worker=worker, workspace=workspace,
                  state_dir=unique_run_directory, routing_policy=RoutingPolicy())
result = await harness.dispatch(goal, decision)
if result is None:
    answer = decision["message"]
elif isinstance(result, Receipt):
    answer = result.summary  # Check result.complete before claiming success.
else:
    answer = result.final_summary  # Check result.goal_status before claiming verification.
```

## Promotion

Use one fresh state directory per task and one writer at a time. Before execution, the SDK captures the dependency graph and `snap_001`. The worker can invoke `escalate_to_graph` with its reason, findings, and open questions. The SDK also promotes on a failed recognized check after an edit, changes with known dependents, or repeated failures of the same operation. The retry threshold defaults to two. Successful execution of that operation resets its counter. Static analysis covers the relations recorded by the workspace scanner. It cannot see every runtime dependency.

A live adapter implements `execute_single(monitor, **kwargs)` in addition to `execute`. Report completed operations with `monitor.record(label, ok, executable, output)`. Use `monitor.escalate_to_graph(reason, findings, open_questions)` for direct requests. Stop at a safe tool boundary when `monitor.escalation` becomes nonempty and return a receipt with all evidence. The workspace CLI adapters expose the shell helper in their private environments. Receipt-only adapters are evaluated at completion using the final diff, structured escalation request, and SDK command index. Their logs alone cannot establish exact edit timing. Adapters are responsible for enforcing permissions and workspace isolation.

An external caller can also capture the baseline and hand off its own worker's receipt.

```python
baseline = harness.prepare_baseline()
# Run the bounded worker in the same workspace and collect its Receipt.
result = await harness.escalate_from_receipt(goal, seed_receipt, baseline)
```

The controller captures `snap_002`, links the original action to pending receipt `r1`, and records the pre-planner graph in `phase_snapshots/turn_00.json`. The first planner input includes the handoff and evidence. Subsequent snapshots start at `snap_003`. The original archive remains available for rollback. Both snapshots follow the SDK's regular-file and ignored-directory rules. A seed receipt cannot satisfy the independent verification gate.

Run `python -m pytest tests/test_harness.py tests/test_harness_routing.py` with the SDK source on `PYTHONPATH`.
