# #7572 live validation: same-conversation resume against a live owner

Claude Code 2.1.311, Linux. Each run used a fresh lab home minted by `bin/fm-lab-home.sh create`, a private tmux socket and a fresh unauthenticated `CLAUDE_CONFIG_DIR` (no credentials copied, no model turn).
The driver is `driver/live_resume_driver.py`, and the hook probe is `driver/probe.py`.
- SessionStart runs the real `bin/fm-lock.sh`.
- A Claude-fired UserPromptSubmit hook feeds a Stop-shaped payload to the real `bin/fm-turnend-guard.sh --claude` and `bin/fm-claude-stop-autoarm.sh` inside each resumed Claude process. An unauthenticated Claude never fires its own Stop event.
- Before the second session starts, the owner holds a seeded task lease and an auto-arm rewake.

| Check | base 46df1608 | head f5b456b8 |
|---|---|---|
| Owner acquires; sidecar records id + publisher + identity | acquires, id-only sidecar | PASS |
| Owner Stop: owned, no foreign diagnostic | PASS | PASS |
| Second session start refused (no remedy) | PASS | PASS |
| Second session Stop: foreign diagnostic, auto-arm inert | PASS | PASS |
| In-session `/resume <owner-id>` while owner lives | **accepted (rc 0); lock, lease, rewake moved to the second process** | refused + remedy, nothing moved |
| Resumed second Stop | **owned; auto-arm armed** | foreign + remedy, auto-arm inert |
| `claude --resume <owner-id>` new process | **accepted; lock, lease, rewake moved again** | refused + remedy, nothing moved |
| `--resume` process Stop | **owned; auto-arm rewake (rc 2)** | foreign + remedy, inert |
| `claude --continue` new process | **accepted; lock moved again** | refused + remedy, nothing moved |
| `--continue` process Stop | **owned** | foreign + remedy, inert |
| Owner `/clear` keeps ownership | **refused (owner lost its own lock)** | PASS |
| Orderly restart after owner exit acquires | PASS | PASS |

Synthetic suites, run from a HEAD copy outside the gate worktree with `NO_MISTAKES_GATE` unset:
- `tests/fm-turnend-foreign-owner-repro.py`: COMPLETE.
- `tests/fm-session-lock-ancestry.test.sh`: 35/35. The copy accepts the systemd user subreaper as the orphan reaper; see `05-ancestry-subreaper-adaptation.diff`.
- `tests/fm-claude-stop-autoarm.test.sh`: 63/63.

Upgrade boundary (`driver/upgrade_driver.py`, `07-live-upgrade-transcript.txt`): the owner started under base scripts and got an id-only sidecar. The home's `bin` was then switched to head while the owner kept running.
- A second process's `/resume <owner-id>` was refused with the remedy line, and nothing moved.
- That process's Stop was foreign with the remedy line, and its auto-arm stayed inert.
- The attached owner still owned through ancestry.
- The owner's next Stop upgraded the sidecar to id, publisher and identity, keeping its mtime and the lock.
- The resumed process stayed foreign afterwards. Result: 7/7.
