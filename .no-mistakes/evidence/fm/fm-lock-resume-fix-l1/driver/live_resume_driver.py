"""Drive real Claude Code processes through the #7572 same-conversation collision.

Usage: python3 live_resume_driver.py <bin-dir-under-test> <worktree> <label> <out.json>

Isolated: fresh lab home minted by bin/fm-lab-home.sh, private tmux socket under
$LAB/tmux, fresh unauthenticated CLAUDE_CONFIG_DIR (no credentials copied, no
model turn). Bash mode persists the owner's conversation.
"""
import json, os, shlex, shutil, subprocess, sys, tempfile, time
from pathlib import Path

bin_dir, worktree, label, out_path = sys.argv[1:5]
probe_src = Path(__file__).resolve().parent / "probe.py"
lab = Path(tempfile.mkdtemp(prefix="fm-lab.", dir="/tmp"))
home = lab / "home"
cfg = lab / "claude-config"
probe_dir = lab / "probe"
tmux_dir = lab / "tmux"
tmux_dir.mkdir()
log = {"label": label, "bin": bin_dir, "steps": []}
claude_pids = set()
windows = []

def tmux(*args):
    return subprocess.check_output(["tmux", "-L", "fm-lab", *args], text=True,
                                   env={**os.environ, "TMUX_TMPDIR": str(tmux_dir)})

def wait(fn, what, tries=300):
    for _ in range(tries):
        r = fn()
        if r:
            return r
        time.sleep(0.1)
    raise RuntimeError(f"timeout: {what}")

def record(tag):
    f = probe_dir / f"{tag}.json"
    return json.loads(f.read_text()) if f.exists() else None

def send(win, text):
    tmux("send-keys", "-t", win, "-l", text)
    tmux("send-keys", "-t", win, "Enter")

def capture(win):
    return tmux("capture-pane", "-p", "-t", win)

def launch(win, extra):
    cmd = ["env", "-i", *(f"{k}={v}" for k, v in env.items()), "claude", "--model", "haiku",
           "--setting-sources", "project", "--settings", str(lab / "settings.json"), "--strict-mcp-config", *extra]
    pid = tmux("new-session", "-d", "-x", "160", "-y", "45", "-P", "-F", "#{pane_pid}", "-s", win,
               "-c", str(home), "exec " + shlex.join(cmd))
    claude_pids.add(int(pid))
    windows.append(win)
    return int(pid)

def start_record(pid, source):
    return wait(lambda: record(f"{pid}-{source}"), f"{pid} SessionStart {source}")

def step(name, expect_ok, observed, detail):
    log["steps"].append({"name": name, "ok": bool(expect_ok), "observed": observed, "detail": detail})
    print(("PASS " if expect_ok else "FAIL ") + name + " :: " + observed, flush=True)

REMEDY = "If this is a second process resuming the owner conversation, exit it; otherwise restart the main session."
FOREIGN = "OWNED BY ANOTHER LIVE SESSION"

try:
    subprocess.run([f"{worktree}/bin/fm-lab-home.sh", "create", str(home)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-q", str(home)], check=True)
    (home / "AGENTS.md").write_text("Lab fixture for the session-lock resume check. Do not run tools.\n")
    (home / "CLAUDE.md").write_text("Lab fixture for the session-lock resume check. Do not run tools.\n")
    (home / "bin").symlink_to(bin_dir, target_is_directory=True)
    (home / "state/task.meta").write_text("project=synthetic\n")
    (home / "state/home-summary.json").write_text("{}\n")
    cfg.mkdir()
    (cfg / ".claude.json").write_text(json.dumps({"hasCompletedOnboarding": True, "theme": "dark",
        "projects": {str(home): {"hasTrustDialogAccepted": True}}}))
    hook = {"type": "command", "command": f"python3 {shlex.quote(str(probe_src))}", "timeout": 120}
    (lab / "settings.json").write_text(json.dumps({"hooks": {
        "SessionStart": [{"hooks": [hook]}], "UserPromptSubmit": [{"hooks": [hook]}]}}))
    env = {k: os.environ[k] for k in ("HOME", "PATH") if k in os.environ}
    env.update(TERM="xterm-256color", CLAUDE_CONFIG_DIR=str(cfg), DISABLE_AUTOUPDATER="1",
               FM_HOME=str(home), FM_ROOT_OVERRIDE=str(home), FM_STATE_OVERRIDE=str(home / "state"),
               FM_CONFIG_OVERRIDE=str(home / "config"), FM_DATA_OVERRIDE=str(home / "data"),
               FM_PROJECTS_OVERRIDE=str(home / "projects"), FM_POLL="1", FM_HEARTBEAT="999999",
               FM_HOME_SUMMARY_INTERVAL="999999", FM_CHECK_INTERVAL="999999",
               FM_CLAUDE_AUTOARM_SYNC_WAIT_MS="0")
    log["claude_version"] = subprocess.check_output(["claude", "--version"], text=True).strip()
    print("harness:", log["claude_version"], "bin:", bin_dir, flush=True)

    # 1. owner acquires
    owner_pid = launch("owner", [])
    owner = start_record(owner_pid, "startup")
    claude_pids.add(int(owner["claude_pid"]))
    oid = owner["env_session_id"]
    sidecar = (owner["after"]["lock_session"] or "").splitlines()
    step("owner SessionStart acquires the lock and records id+publisher+identity",
         owner["fm_lock"]["rc"] == 0 and owner["after"]["lock"].strip() == owner["claude_pid"]
         and sidecar[:2] == [oid, owner["claude_pid"]] and len(sidecar) == 3 and sidecar[2],
         f"rc={owner['fm_lock']['rc']} lock={owner['after']['lock'].strip()} sidecar={sidecar}",
         owner)
    # Seed a task lease and a rewake bound to the owner, plus a stale beat so supervision is needed.
    st = home / "state"
    (st / ".lease-demo").write_text(f"main\t{owner['claude_pid']}\t100\n")
    (st / ".claude-autoarm-epoch").write_text(
        f"epoch=7 owner_pid=1 outcome=rewake updated_at=1 session_pid={owner['claude_pid']} recovery_generation=g1\nidentity-1\n")
    beat = st / ".last-watcher-beat"; beat.touch(); os.utime(beat, (1, 1))
    guarded = {n: (st / n).read_bytes() for n in (".lock", ".lock-session", ".lease-demo", ".claude-autoarm-epoch")}
    def unchanged():
        return all((st / n).read_bytes() == b for n, b in guarded.items())
    def diff():
        return {n: (st / n).read_text() for n, b in guarded.items() if (st / n).read_bytes() != b}

    send("owner", "! printf LOCK_RESUME_PROBE")
    wait(lambda: list((cfg / "projects").glob(f"*/{oid}.jsonl")), "owner conversation persisted")

    # 2. owner's own Stop guard (positive control; no auto-arm so no watcher is spawned)
    send("owner", "STOPCHECK owner noarm")
    o = wait(lambda: record("stop-owner"), "owner stopcheck")
    step("owner Stop guard treats the owner as owner (no foreign-owner diagnostic)",
         FOREIGN not in o["guard"]["stdout"] and o["owned_by_self"] and unchanged(),
         f"owned_by_self={o['owned_by_self']} guard rc={o['guard']['rc']} foreign={'yes' if FOREIGN in o['guard']['stdout'] else 'no'}", o)

    # 3. second session starts in the same home: refused, no remedy (different id)
    second_pid = launch("second", [])
    s0 = wait(lambda: next((json.loads(f.read_text()) for f in probe_dir.glob("*-startup.json")
                            if json.loads(f.read_text())["claude_pid"] != owner["claude_pid"]), None), "second start")
    claude_pids.add(int(s0["claude_pid"]))
    step("second session start is refused (different id, no remedy line)",
         s0["fm_lock"]["rc"] == 1 and REMEDY not in s0["fm_lock"]["stderr"] and unchanged(),
         f"rc={s0['fm_lock']['rc']} stderr={s0['fm_lock']['stderr'].strip()!r}", s0)
    send("second", "STOPCHECK second-pre")
    sp = wait(lambda: record("stop-second-pre"), "second pre stopcheck")
    step("second session Stop (different id): foreign diagnostic without remedy, auto-arm inert",
         sp["guard"]["rc"] == 0 and FOREIGN in sp["guard"]["stdout"] and REMEDY not in sp["guard"]["stdout"]
         and sp["autoarm"]["rc"] == 0 and not sp['owned_by_self'] and unchanged(),
         f"owned_by_self={sp['owned_by_self']} guard rc={sp['guard']['rc']} autoarm rc={sp['autoarm']['rc']} unchanged={unchanged()}", sp)

    # 4. in-session /resume into the live owner's conversation
    send("second", f"/resume {oid}")
    rs = wait(lambda: record(f"{s0['claude_pid']}-resume"), "second resume")
    os.kill(int(owner["claude_pid"]), 0)
    step("in-session /resume <owner-id> while owner lives: lock refused with remedy, nothing moved",
         rs["env_session_id"] == oid and rs["fm_lock"]["rc"] == 1 and REMEDY in rs["fm_lock"]["stderr"] and unchanged(),
         f"id_matches_owner={rs['env_session_id'] == oid} rc={rs['fm_lock']['rc']} stderr={rs['fm_lock']['stderr'].strip()!r} changed={diff()}", rs)
    log["pane_second_after_resume"] = capture("second")
    send("second", "STOPCHECK second-resumed")
    sr = wait(lambda: record("stop-second-resumed"), "second resumed stopcheck")
    step("resumed second Stop: foreign diagnostic + remedy, auto-arm inert, lock/lease/rewake unchanged",
         sr["env_session_id"] == oid and sr["guard"]["rc"] == 0 and FOREIGN in sr["guard"]["stdout"]
         and REMEDY in sr["guard"]["stdout"] and sr["autoarm"]["rc"] == 0 and not sr['owned_by_self'] and unchanged(),
         f"owned_by_self={sr['owned_by_self']} hook_env_id_matches_owner={sr['env_session_id'] == oid} guard rc={sr['guard']['rc']} foreign={FOREIGN in sr['guard']['stdout']} remedy={REMEDY in sr['guard']['stdout']} autoarm rc={sr['autoarm']['rc']} changed={diff()}", sr)

    # 5. new process: claude --resume <owner-id>
    third_pid = launch("third", ["--resume", oid])
    t = wait(lambda: next((json.loads(f.read_text()) for f in probe_dir.glob("*.json")
                           if f.name[0].isdigit() and json.loads(f.read_text())["claude_pid"] not in
                           (owner["claude_pid"], s0["claude_pid"])), None), "third start")
    claude_pids.add(int(t["claude_pid"]))
    step("new process `claude --resume <owner-id>` while owner lives: refused with remedy, nothing moved",
         t["env_session_id"] == oid and t["fm_lock"]["rc"] == 1 and REMEDY in t["fm_lock"]["stderr"] and unchanged(),
         f"source={t['source']} id_matches_owner={t['env_session_id'] == oid} rc={t['fm_lock']['rc']} changed={diff()}", t)
    send("third", "STOPCHECK third")
    ts = wait(lambda: record("stop-third"), "third stopcheck")
    step("`--resume` process Stop: foreign diagnostic + remedy, auto-arm inert",
         FOREIGN in ts["guard"]["stdout"] and REMEDY in ts["guard"]["stdout"] and ts["guard"]["rc"] == 0
         and ts["autoarm"]["rc"] == 0 and not ts['owned_by_self'] and unchanged(),
         f"owned_by_self={ts['owned_by_self']} guard rc={ts['guard']['rc']} autoarm rc={ts['autoarm']['rc']} changed={diff()}", ts)

    # 6. new process: claude --continue
    fourth_pid = launch("fourth", ["--continue"])
    known = {owner["claude_pid"], s0["claude_pid"], t["claude_pid"]}
    c = wait(lambda: next((json.loads(f.read_text()) for f in probe_dir.glob("*.json")
                           if f.name[0].isdigit() and json.loads(f.read_text())["claude_pid"] not in known), None), "fourth start")
    claude_pids.add(int(c["claude_pid"]))
    step("new process `claude --continue` into the owner conversation: refused with remedy, nothing moved",
         c["env_session_id"] == oid and c["fm_lock"]["rc"] == 1 and REMEDY in c["fm_lock"]["stderr"] and unchanged(),
         f"source={c['source']} id_matches_owner={c['env_session_id'] == oid} rc={c['fm_lock']['rc']} changed={diff()}", c)
    send("fourth", "STOPCHECK fourth")
    cs = wait(lambda: record("stop-fourth"), "fourth stopcheck")
    step("`--continue` process Stop: foreign diagnostic + remedy, auto-arm inert",
         FOREIGN in cs["guard"]["stdout"] and REMEDY in cs["guard"]["stdout"] and cs["guard"]["rc"] == 0
         and cs["autoarm"]["rc"] == 0 and not cs['owned_by_self'] and unchanged(),
         f"owned_by_self={cs['owned_by_self']} guard rc={cs['guard']['rc']} autoarm rc={cs['autoarm']['rc']} changed={diff()}", cs)

    # 7. owner /clear keeps ownership (same process re-key)
    send("owner", "/clear")
    cl = wait(lambda: record(f"{owner['claude_pid']}-clear"), "owner clear")
    cl_side = (cl["after"]["lock_session"] or "").splitlines()
    step("owner /clear keeps ownership: rc 0, lock pid unchanged, sidecar re-keyed to the new id",
         cl["fm_lock"]["rc"] == 0 and cl["env_session_id"] != oid and cl["after"]["lock"].strip() == owner["claude_pid"]
         and cl_side[:1] == [cl["env_session_id"]],
         f"rc={cl['fm_lock']['rc']} new_id={cl['env_session_id'] != oid} lock={cl['after']['lock'].strip()} sidecar_id_is_new={cl_side[:1] == [cl['env_session_id']]}", cl)

    # 8. orderly restart: after the owner exits, a restarted session acquires
    tmux("kill-session", "-t", "owner")
    def gone(pid):
        r = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
        return not r.stdout.strip() or r.stdout.strip().startswith("Z")
    wait(lambda: gone(owner["claude_pid"]), "owner exit")
    known.add(c["claude_pid"])
    fifth_pid = launch("fifth", ["--resume", oid])
    f5 = wait(lambda: next((json.loads(f.read_text()) for f in probe_dir.glob("*.json")
                            if f.name[0].isdigit() and json.loads(f.read_text())["claude_pid"] not in known), None), "fifth start")
    claude_pids.add(int(f5["claude_pid"]))
    step("after the owner exits, an orderly restart (`claude --resume <id>`) acquires the lock",
         f5["fm_lock"]["rc"] == 0 and f5["after"]["lock"].strip() == f5["claude_pid"],
         f"rc={f5['fm_lock']['rc']} lock={f5['after']['lock'].strip()} restart_pid={f5['claude_pid']}", f5)
except Exception as exc:
    log["error"] = repr(exc)
    print("ERROR", repr(exc), flush=True)
finally:
    try:
        tmux("kill-server")
    except Exception:
        pass
    def gone(pid):
        r = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
        return not r.stdout.strip() or r.stdout.strip().startswith("Z")
    for pid in claude_pids:
        try:
            wait(lambda: gone(pid), f"claude {pid} exit")
        except RuntimeError as e:
            print("cleanup:", e, flush=True)
    subprocess.run(["pkill", "-f", str(lab)], capture_output=True)
    time.sleep(0.5)
    log["probe_files"] = sorted(p.name for p in probe_dir.glob("*.json")) if probe_dir.exists() else []
    Path(out_path).write_text(json.dumps(log, indent=1))
    shutil.rmtree(lab, ignore_errors=True)
    print("lab removed:", not lab.exists(), flush=True)
failed = [s["name"] for s in log["steps"] if not s["ok"]]
print("SUMMARY", label, f"{len(log['steps']) - len(failed)}/{len(log['steps'])} checks passed", "error=" + log.get("error", "none"), flush=True)
sys.exit(1 if failed or "error" in log else 0)
