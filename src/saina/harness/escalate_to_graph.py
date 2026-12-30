#!/usr/bin/python3 -I
"""Signal the single worker's controller over its command result or a dedicated mailbox."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import tempfile


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Hand this task and its evidence to the Saina graph planner."
    )
    parser.add_argument("--directory", type=Path)
    parser.add_argument("reason")
    parser.add_argument("findings")
    parser.add_argument("open_questions", nargs="*")
    args = parser.parse_args()
    if not args.reason.strip():
        parser.error("Provide an escalation reason")
    payload = dict(reason=args.reason, findings=args.findings, open_questions=args.open_questions)
    if args.directory is None:
        # Native adapters receive the completed command result even in read-only sessions.
        print("SAINA_GRAPH_REQUEST " + json.dumps(payload))
        return
    with tempfile.NamedTemporaryFile(mode="w", dir=args.directory, delete=False, encoding="utf-8") as output:
        json.dump(payload, output)
    Path(output.name).replace(args.directory / "request.json")
    print("Graph handoff requested. Stop this worker now.")


if __name__ == "__main__":
    main()
