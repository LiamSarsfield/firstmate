"""Hook probe run by real Claude Code inside the lab home.

SessionStart: runs the real bin/fm-lock.sh (what fm-session-start.sh does).
UserPromptSubmit with a prompt starting STOPCHECK: feeds a Claude-shaped Stop
payload to the real bin/fm-turnend-guard.sh --claude and, unless the prompt says
noarm, bin/fm-claude-stop-autoarm.sh, from inside the same Claude process tree.
"""
import json, os, subprocess, sys, hashlib
from pathlib import Path

p = json.load(sys.stdin)
home = Path(os.environ["FM_HOME"])
state = home / "state"
out = home.parent / "probe"
out.mkdir(exist_ok=True)

def snap():
    files = {}
    for f in sorted(state.iterdir()):
        if f.is_file() and not f.name.endswith((".json",)):
            files[f.name] = hashlib.sha256(f.read_bytes()).hexdigest()[:12]
    def text(name):
        try:
            return (state / name).read_text()
        except FileNotFoundError:
            return None
    return {"lock": text(".lock"), "lock_session": text(".lock-session"),
            "lease": text(".lease-demo"), "epoch": text(".claude-autoarm-epoch"), "hashes": files}

def ancestry():
    rows, pid = [], os.getpid()
    while pid > 1 and len(rows) < 12:
        r = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True)
        if not r.stdout.strip():
            break
        ppid, comm = r.stdout.split(None, 1)
        rows.append(f"{pid}:{comm.strip()}")
        pid = int(ppid)
    return rows

ev = p.get("hook_event_name", "unknown")
rec = {"event": ev, "source": p.get("source"), "payload_session_id": p.get("session_id"),
       "env_session_id": os.environ.get("CLAUDE_CODE_SESSION_ID"), "claude_pid": os.environ.get("CLAUDE_PID"),
       "ancestry": ancestry(), "before": snap()}
tag = None
if ev == "SessionStart":
    r = subprocess.run(["bash", str(home / "bin/fm-lock.sh")], capture_output=True, text=True, timeout=60)
    rec["fm_lock"] = {"rc": r.returncode, "stdout": r.stdout, "stderr": r.stderr}
    tag = f"{rec['claude_pid']}-{p.get('source')}"
elif ev == "UserPromptSubmit" and str(p.get("prompt", "")).startswith("STOPCHECK"):
    words = p["prompt"].split()
    tag = f"stop-{words[1]}"
    stop = json.dumps({"session_id": p.get("session_id"), "transcript_path": p.get("transcript_path"),
                       "cwd": p.get("cwd"), "hook_event_name": "Stop", "stop_hook_active": False})
    g = subprocess.run(["timeout", "25", str(home / "bin/fm-turnend-guard.sh"), "--claude"],
                       input=stop, capture_output=True, text=True)
    rec["guard"] = {"rc": g.returncode, "stdout": g.stdout, "stderr": g.stderr}
    o = subprocess.run(["bash", "-c", '. "$1/bin/fm-session-lock-lib.sh" && fm_session_lock_owned_by_self "$1/state"', "_", str(home)],
                       capture_output=True, text=True)
    rec["owned_by_self"] = o.returncode == 0
    if "noarm" not in words:
        a = subprocess.run(["timeout", "15", str(home / "bin/fm-claude-stop-autoarm.sh")],
                           input=stop, capture_output=True, text=True)
        rec["autoarm"] = {"rc": a.returncode, "stdout": a.stdout, "stderr": a.stderr[-2000:]}
if tag:
    rec["after"] = snap()
    tmp = out / f".{tag}.tmp"
    tmp.write_text(json.dumps(rec, indent=1))
    tmp.rename(out / f"{tag}.json")
