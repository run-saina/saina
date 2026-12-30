# Saina Harness workspace

This is the private chat companion to the Python SDK in the parent checkout. It serves a bundled React app and an aiohttp API over a private Unix socket. Tailscale Serve supplies HTTPS and the signed-in user's login. It is a single-owner development tool.

## Use the workspace

- Start a session and pick the interface model and effort in the composer. Use Settings to configure the planner and the three worker roles. The initial role assignments are Claude Code for investigation, Codex for implementation and Antigravity for independent verification.
- Add an OpenAI-compatible endpoint in Settings. Provide an API base URL and model IDs, or use Discover. The server calls Chat Completions with optional Bearer authentication. Streaming is on by default. Disable it for endpoints that return only a final JSON reply. Credentials stay in the server configuration. The selected provider receives conversation and task content. Only use trusted endpoints.
- Drag a chat tab or a sidebar session to a pane edge to split it. Drop in the middle to group tabs. Double-click a divider to balance sizes.
- Use the folder icon or Ctrl Shift E for the left Explorer. Its tree and Changes view follow the active session. A preview opens in an editor pane. Relative file links in replies can jump to a line.
- Imported projects are separate copies from ~/Projects with a 512 MiB limit. The import dialog lists exclusions. Check the source for other secrets before working on it. Uploads are limited to 32 MiB per file. Changes stay in the session copy. The workspace never automatically applies changes to the source checkout.
- The interface classifies each request in its ordinary response. Chat streams directly. A bounded task runs one native worker. A dependent or multi-stage goal uses the graph. See [SDK routing](../docs/harness-routing.md) for the exact escalation criteria.
- When the harness activates, its graph opens within the initiating chat. Click the handoff to inspect the original receipt. Select Initial handoff in the turn picker to see the graph before planning. The planner summary is available in expanded progress. Graph steering is queued for the next planner turn.
- Workers opens traces and separate native terminals. A writable terminal must end before another task can edit the same session. Closing a terminal tab leaves the process running. End the terminal in its toolbar to stop it.
- A browser refresh reconnects to live replies. Restarting the backend interrupts active jobs and terminals. Check the workspace before restarting it.

## Build and verify

Run these commands from this directory on the Linux host. Python 3.12, Node.js 24, npm, Bubblewrap, and signed-in native CLIs are needed for the full deployment. The venv belongs to this workspace.

```sh
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
npm ci
npm run build
PYTHONPATH=.:../src .venv/bin/python -B -m unittest discover -s tests -v
```

The SDK source is imported directly from the sibling src directory. The browser bundle is served from dist. The unit tests use temporary session roots. They do not call paid providers.

## Private deployment

The user service template is in deploy/saina-workspace.service. Adjust the checkout and Node paths for a different host. Its optional environment file is ~/.config/saina-workspace/service.env. WORKSPACE_DATA controls session storage. WORKSPACE_CONFIG controls settings. The default settings directory is ~/.config/saina-workspace. Store access.json there with the fields `origin` (the exact HTTPS origin including port, without a trailing slash) and `login` (the owner's Tailscale login). Use private directories with mode 0700 and settings files with mode 0600. Keep storage outside the checkout.

Use Tailscale Serve with the owner's private Unix socket. Do not expose the application through a public listener or Funnel. Access checks depend on Tailscale supplying trusted identity headers. The server permits one login and validates the host, origin and mutation headers. The CLI processes have separate home directories, access to their own sign-in and the network, and a session-scoped workspace mount. Only run code and providers you trust.

```sh
install -Dm600 deploy/saina-workspace.service ~/.config/systemd/user/saina-workspace.service
systemctl --user daemon-reload
systemctl --user enable --now saina-workspace.service
tailscale serve --bg --https=8880 "unix:/run/user/$(id -u)/saina-workspace/web.sock"
systemctl --user status saina-workspace.service
```

Each session directory stores a files directory and per-message runs. For a graph task, inspect graph/state.json, graph/phase_snapshots, graph/packets, graph/receipts and graph/harness_telemetry.json. A bounded task that finishes directly has graph/single.json and no graph state. Public answer deltas are recorded in public.jsonl. Browser layout and drafts use local storage. Keep session directories private and outside the research wiki.
