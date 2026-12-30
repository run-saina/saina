# Saina Harness workspace

This is the private chat companion to the Python SDK in the parent checkout. It serves a bundled React app and an aiohttp API over a private Unix socket. Tailscale Serve supplies HTTPS and the signed-in user's login. It is a single-owner development tool.

## Use the workspace

- Click **+** or **New tab** to choose **Chat** or **Terminal**. Chat creates a fresh session. Terminal opens interactive Bash in the current folder without starting a model or harness. A shell opened during a task stays read-only. Close a tab to detach and use **+ → Session terminals** to reconnect. Use **End** to stop a shell.
- Regular chat answers directly or uses a single worker for files and commands. Enable **Deep work** in the composer for multi-step planning and independent verification. This preference stays with the chat. Conversations and clarifying questions can still receive direct answers. Queued messages keep the active mode. With Deep work off, escalation signals remain in the worker receipt and do not launch a graph.
- Start a session and pick the interface model and effort in the composer. Use Settings to configure the planner and the three worker roles. The initial role assignments are Claude Code for investigation, Codex for implementation and Antigravity for independent verification.
- Add an OpenAI-compatible endpoint in Settings. Provide an API base URL and model IDs, or use Discover. The server calls Chat Completions with optional Bearer authentication. Streaming is on by default. Disable it for endpoints that return only a final JSON reply. Credentials stay in the server configuration. The selected provider receives conversation and task content. Only use trusted endpoints.
- Drag a chat tab or a sidebar session to a pane edge to split it. Drop in the middle to group tabs. Double-click a divider to balance sizes.
- Use the folder icon or Ctrl Shift E for the left Explorer. Its tree and Changes view follow the active session. Drag a file into chat to add its relative path to the composer. Remove it with the × on the chip. Queued messages pass references to the next step. Click a file for an editor preview. Relative file links in replies can jump to a line.
- Use the folder below the composer, the Explorer title, or **Session settings → Working directory** to choose access for each chat. End active terminals and finish running tasks first. Changing the folder preserves chat history. It detaches files from the current draft.
- **Trusted host** lets native workers and terminals read your home and use installed tools, existing logins and network services. Select **Open folder** for in-place edits. **Use host with session files** keeps writes in the chat's own folder and still allows host discovery. Uploads go directly into the active directory. Read-only filesystem mounts do not restrict remote API side effects. Only use trusted tools, providers and projects.
- **Isolated** returns to the chat's separate folder and private home. Import requires an empty session folder and is available after the first message. Earlier chat history remains available to the interface.
- Imported projects are separate copies from ~/Projects with a 512 MiB limit. The import dialog lists exclusions. Check the source for other secrets before working on it. Uploads are limited to 32 MiB per file. Changes stay in the session copy. The workspace never automatically applies changes to the source checkout.
- The interface classifies each request in its ordinary response. Chat streams directly. A bounded task runs one native worker. A dependent or multi-stage goal uses the graph. See [SDK routing](../docs/harness-routing.md) for the exact escalation criteria.
- When the harness activates, its graph opens within the initiating chat. Click the handoff to inspect the original receipt. Select Initial handoff in the step picker to see the original graph. Open progress to see a summary.
- Send text during a task to queue a follow-up. The next graph step reads queued messages in order and includes them in subsequent worker instructions. If there is no next graph step, the messages start a follow-up in the same chat using the same model settings. Stopping a run or a failed run leaves undelivered messages available to restore. File uploads require an idle workspace.
- Select **View diff** beside **Copy** under a response to inspect its saved changes. Choose a file in the left tree to see its patch on the right. Use **Expand review** for more space or **Changed files** to show the tree in a narrow pane. Each revision compares the workspace with the start of that task.
- Graph and Workers share a resizable panel inside each chat. Choose Workers on a message to inspect that run, then select a worker for live activity or its work packet. Single-worker tasks open Workers automatically. Native terminals open separately. Chat and Deep work can run alongside a writable terminal. A warning appears above the composer when one is open in the same folder or an overlapping project, even if its tab is closed. Avoid concurrent edits. Rollback checks for changes since the last snapshot, but can undo terminal edits already captured by a task snapshot.
- A browser refresh reconnects to live replies. Restarting the backend interrupts active jobs and terminals. Check the workspace before restarting it.

## Shared browser

Open **Browser** beside Graph and Workers. Type an HTTP or HTTPS address, or ask Saina to open a website in chat. A chat owns its tabs, popup windows and control state. Closing the panel detaches the viewer. **End browser** closes only those tabs.

**Website logins are shared across all chats.** Chromium keeps cookies, local storage and other site data under `WORKSPACE_DATA/browser-profile`, outside the project and worker mounts. Every chat's browser automation can use those signed-in sites. A site can still expire a session, require a fresh login or store a token only in an individual tab. Use the shield button to clear saved data globally. This closes all browser tabs and requires all running tasks to finish first.

Choose **Take control** to pause that chat’s browser automation. Enter credentials directly on the site, then choose **Return control** or **Give control**. Workers see page contents when they have control. Their browser commands and results can appear in activity and receipts. Keep secrets out of chat and worker commands. The browser runs on the workspace host, so localhost and network reachability refer to that machine.

Native workers use `/run/saina/bin/saina-browser help` to list commands and `handoff` to request user input. The service mounts a private command channel into the run and relays screenshots and manual input over the authenticated browser WebSocket. It does not expose a remote debugging port.

## Build and verify

Run these commands from this directory on the Linux host. Python 3.12, Node.js 24, npm, Bubblewrap, and signed-in native CLIs are needed for the full deployment. The venv belongs to this workspace.

```sh
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python -m playwright install chromium
npm ci
npm run build
PYTHONPATH=.:../src .venv/bin/python -B -m unittest discover -s tests -v
```

The SDK source is imported directly from the sibling src directory. The browser bundle is served from dist. The unit tests use temporary session roots. They do not call paid providers.

## Private deployment

The user service template is in deploy/saina-workspace.service. Adjust the checkout and Node paths for a different host. Its optional environment file is ~/.config/saina-workspace/service.env. WORKSPACE_DATA controls session storage. WORKSPACE_CONFIG controls settings. The default settings directory is ~/.config/saina-workspace. Store access.json there with the fields `origin` (the exact HTTPS origin including port, without a trailing slash) and `login` (the owner's Tailscale login). Use private directories with mode 0700 and settings files with mode 0600. Keep storage outside the checkout.

Set the workspace password before starting the service. From this directory, use the same WORKSPACE_CONFIG as the service and run `PYTHONPATH=.:../src .venv/bin/python -B -m server.auth`. The prompt saves a salted scrypt hash in password.json. To change the password, rerun the command and restart the service when jobs and terminals are idle. A restart also signs everyone out. Sign-in requires the owner's Tailscale account and the workspace password. Sessions last up to 12 hours. Use Sign out in the left toolbar to end a session early.

Use Tailscale Serve with the owner's private Unix socket. Do not expose the application through a public listener or Funnel. Access checks depend on Tailscale supplying trusted identity headers. The server permits one login and validates the host, origin and mutation headers. The interface and planner stay isolated. Native workers and terminals receive the access selected in each chat.

### Trusted host configuration

The service owner enables live directories by saving a private `host.json` beside `access.json`. Omit it to disable trusted access. The following configuration makes new chats trusted by default. Existing chats keep their selected mode.

```json
{"enabled": true, "default": true, "roots": ["~/Projects", "~/kaggle", "/mnt/4tb"]}
```

Roots limit directory selection for edits. Trusted workers can read across the host regardless of the selected folder. They inherit the service environment and PATH with local tool directories, use a private CLI history and temporary storage, and have the service data and configuration masked. An interactive shell's temporary exports are not automatically available. Do not paste credentials into chat.

Only the selected directory is mounted for project writes. Harness snapshots and rollback cover regular project files, with the usual SDK exclusions for version control, dependencies, build output and caches. Snapshots may contain local secrets. Keep the data directory private. Saina blocks overlapping jobs across chats. Avoid simultaneous edits in external tools because a live rollback can affect them. Rollback stops if the project has drifted since the latest snapshot. It cannot undo network operations or edits outside the snapshot.

```sh
install -Dm600 deploy/saina-workspace.service ~/.config/systemd/user/saina-workspace.service
systemctl --user daemon-reload
systemctl --user enable --now saina-workspace.service
tailscale serve --bg --https=8880 "unix:/run/user/$(id -u)/saina-workspace/web.sock"
systemctl --user status saina-workspace.service
```

Each session directory stores a files directory and per-message runs. For a graph task, inspect graph/state.json, graph/phase_snapshots, graph/packets, graph/receipts and graph/harness_telemetry.json. A bounded task that finishes directly has graph/single.json and no graph state. The single-worker reporter gets the full summary, file lists, change summary, and command outcomes. Each command result references a tool call by its one-based position in the trajectory's command events. Command success alone does not establish independent verification. Native reporters can inspect the complete receipt at `/work/single.json` through a read-only file mount. OpenAI-compatible endpoints get a server-side reference only and cannot open local files. Raw tool output, trajectories, and patches stay out of the reporting prompt.

Public answer deltas are recorded in public.jsonl. Browser layout and drafts use local storage. Keep session directories private and outside the research wiki.
