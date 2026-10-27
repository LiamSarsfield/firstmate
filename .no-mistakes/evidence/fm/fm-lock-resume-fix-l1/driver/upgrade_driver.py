"""Upgrade boundary: owner started under the OLD scripts (id-only sidecar), home switched to NEW scripts,
then a second process resumes the owner conversation. Based on live_resume_driver.py.

Usage: python3 upgrade_driver.py <old-bin> <worktree> <label> <out.json> <new-bin>

Isolated: fresh lab home minted by bin/fm-lab-home.sh, private tmux socket under
$LAB/tmux, fresh unauthenticated CLAUDE_CONFIG_DIR (no credentials copied, no
model turn). Bash mode persists the owner's conversation.
"""
import json, os, shlex, shutil, subprocess, sys, tempfile, time
from pathlib import Path

bin_dir, worktree, label, out_path, new_bin = sys.argv[1:6]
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


    owner_pid = launch("owner", [])
    owner = start_record(owner_pid, "startup")
    claude_pids.add(int(owner["claude_pid"]))
    oid = owner["env_session_id"]
    side0 = (owner["after"]["lock_session"] or "").splitlines()
    step("owner acquires under the OLD scripts with a legacy id-only sidecar",
         owner["fm_lock"]["rc"] == 0 and side0 == [oid], f"rc={owner['fm_lock']['rc']} sidecar={side0}", owner)
    st = home / "state"
    (st / ".lease-demo").write_text(f"main\t{owner['claude_pid']}\t100\n")
    (st / ".claude-autoarm-epoch").write_text(
        f"epoch=7 owner_pid=1 outcome=rewake updated_at=1 session_pid={owner['claude_pid']} recovery_generation=g1\nidentity-1\n")
    beat = st / ".last-watcher-beat"; beat.touch(); os.utime(beat, (1, 1))
    send("owner", "! printf LOCK_RESUME_PROBE")
    wait(lambda: list((cfg / "projects").glob(f"*/{oid}.jsonl")), "owner conversation persisted")
    # Upgrade in place while the owner keeps running.
    tmp_link = home / "bin.new"
    tmp_link.symlink_to(new_bin, target_is_directory=True)
    os.replace(tmp_link, home / "bin")
    log["upgraded_bin_to"] = os.readlink(home / "bin")
    sidecar_mtime = (st / ".lock-session").stat().st_mtime_ns
    guarded = {n: (st / n).read_bytes() for n in (".lock", ".lock-session", ".lease-demo", ".claude-autoarm-epoch")}
    def unchanged():
        return all((st / n).read_bytes() == b for n, b in guarded.items())
    def diff():
        return {n: (st / n).read_text() for n, b in guarded.items() if (st / n).read_bytes() != b}

    second_pid = launch("second", [])
    s0 = wait(lambda: next((json.loads(f.read_text()) for f in probe_dir.glob("*-startup.json")
                            if json.loads(f.read_text())["claude_pid"] != owner["claude_pid"]), None), "second start")
    claude_pids.add(int(s0["claude_pid"]))
    step("after upgrade, a second session start is refused", s0["fm_lock"]["rc"] == 1 and unchanged(),
         f"rc={s0['fm_lock']['rc']}", s0)
    send("second", f"/resume {oid}")
    rs = wait(lambda: record(f"{s0['claude_pid']}-resume"), "second resume")
    os.kill(int(owner["claude_pid"]), 0)
    step("after upgrade, /resume <owner-id> over the legacy id-only sidecar is refused with remedy; nothing moved",
         rs["env_session_id"] == oid and rs["fm_lock"]["rc"] == 1 and REMEDY in rs["fm_lock"]["stderr"] and unchanged(),
         f"rc={rs['fm_lock']['rc']} stderr={rs['fm_lock']['stderr'].strip()!r} changed={diff()}", rs)
    send("second", "STOPCHECK second-resumed")
    sr = wait(lambda: record("stop-second-resumed"), "second resumed stopcheck")
    step("after upgrade, the resumed second Stop is foreign + remedy and auto-arm stays inert",
         not sr["owned_by_self"] and FOREIGN in sr["guard"]["stdout"] and REMEDY in sr["guard"]["stdout"]
         and sr["autoarm"]["rc"] == 0 and unchanged(),
         f"owned_by_self={sr['owned_by_self']} guard rc={sr['guard']['rc']} autoarm rc={sr['autoarm']['rc']} changed={diff()}", sr)
    send("owner", "STOPCHECK owner-noarm noarm")
    on = wait(lambda: record("stop-owner-noarm"), "owner noarm stopcheck")
    step("the attached owner still owns through ancestry after the upgrade (no foreign diagnostic)",
         on["owned_by_self"] and FOREIGN not in on["guard"]["stdout"] and unchanged(),
         f"owned_by_self={on['owned_by_self']} guard rc={on['guard']['rc']}", on)
    send("owner", "STOPCHECK owner-arm")
    oa = wait(lambda: record("stop-owner-arm"), "owner arm stopcheck")
    side1 = (st / ".lock-session").read_text().splitlines()
    step("the owner's next Stop upgrades the sidecar to id+publisher+identity, keeps its mtime and the lock",
         side1[:2] == [oid, owner["claude_pid"]] and len(side1) == 3 and side1[2]
         and (st / ".lock-session").stat().st_mtime_ns == sidecar_mtime
         and (st / ".lock").read_bytes() == guarded[".lock"],
         f"sidecar_lines={len(side1)} publisher={side1[1] if len(side1) > 1 else None} mtime_kept={(st / '.lock-session').stat().st_mtime_ns == sidecar_mtime} autoarm rc={oa['autoarm']['rc']}", oa)
    send("second", "STOPCHECK second-after-upgrade")
    s2 = wait(lambda: record("stop-second-after-upgrade"), "second after-upgrade stopcheck")
    step("after the sidecar upgrade, the resumed second process is still foreign + remedy",
         not s2["owned_by_self"] and FOREIGN in s2["guard"]["stdout"] and REMEDY in s2["guard"]["stdout"]
         and (st / ".lock").read_bytes() == guarded[".lock"],
         f"owned_by_self={s2['owned_by_self']} guard rc={s2['guard']['rc']} autoarm rc={s2['autoarm']['rc']}", s2)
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
