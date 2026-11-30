#!/usr/bin/env bash
# Live driver: real bin/fm-procevent-when.sh + bin/fm-procevent.sh against disposable lab homes.
set -u
umask 022
WT=$1 SCR=$2
export FM_PROCEVENT_CLAIM_ROOT="$SCR/claims"
BASE="$SCR/base"; mkdir -p "$BASE"
git -C "$WT" archive d03dcbc150dd7d68194e542953747d211ec0e51d bin | tar -x -C "$BASE"
"$WT/bin/fm-lab-home.sh" create "$SCR/lab" >/dev/null || exit 1
"$WT/bin/fm-lab-home.sh" create "$SCR/lab-base" >/dev/null || exit 1
FAILS=0
H= BIN=
pe()   { FM_HOME="$H" "$BIN/fm-procevent.sh" "$@"; }
when() { FM_HOME="$H" "$BIN/fm-procevent-when.sh" "$@"; }
show() { printf '$ fm-procevent-when.sh %s\n' "$*"; when "$@" 2>&1; local rc=$?; printf '[exit %s]\n' "$rc"; return "$rc"; }
check() { if eval "$1"; then printf '  CHECK ok: %s\n' "$2"; else printf '  CHECK FAILED: %s\n' "$2"; FAILS=$((FAILS+1)); fi; }
wait_file() { for _ in $(seq 1 200); do [ -e "$1" ] && return 0; sleep 0.1; done; return 1; }
wait_unreg() { for _ in $(seq 1 200); do [ ! -e "$H/state/procevent/$1.source" ] && return 0; sleep 0.1; done; return 1; }
count() { [ -e "$1" ] && grep -c . "$1" || echo 0; }
records() { printf '  state/when: %s\n' "$(cd "$H/state/when" 2>/dev/null && ls -1 | grep -v '^\.' | grep "^$1\." | tr '\n' ' ')"; }
res() { printf '%s/state/procevent-inbox/%s.%s.result' "$H" "$1" "$2"; }
# fire_and_handle <name> <seq>: wait for outcome <seq>, its unregistration, then handle it.
fire_and_handle() {
  wait_file "$(res "when-$1" "$2")" || { echo "  no outcome $2 for when-$1"; FAILS=$((FAILS+1)); return 1; }
  printf '  outcome %s classify: %s\n' "$2" "$(when classify "$(res "when-$1" "$2")")"
  wait_unreg "when-$1" || { echo "  when-$1 stayed registered"; FAILS=$((FAILS+1)); return 1; }
  pe handled "when-$1" "$2"
}

COND="$SCR/cond.sh"; printf '#!/usr/bin/env bash\n[ -e "$1" ]\n' > "$COND"; chmod +x "$COND"
ACT="$SCR/act.sh"
cat > "$ACT" <<'SH'
#!/usr/bin/env bash
echo invoked >> "$1"
[ -n "${3-}" ] && sleep "$3"
echo "action ran against $1"
exit "${2:-0}"
SH
chmod +x "$ACT"
TRIG="$SCR/trigger"; : > "$TRIG"

echo "=== S1 base d03dcbc1: fired+handled watch, then arm same name (reproduce issue #8880) ==="
H="$SCR/lab-base" BIN="$BASE/bin"
show arm s1 --interval 0.1 --stable 1 --condition "$COND" "$TRIG" --action "$ACT" "$SCR/base-s1.log" >/dev/null
pe reconcile >/dev/null; fire_and_handle s1 1
records when-s1
show arm s1 --interval 0.1 --stable 1 --condition "$COND" "$TRIG" --action "$ACT" "$SCR/base-s1.log"; rc=$?
check '[ "$rc" -ne 0 ]' "base refuses the re-arm (the reported failure)"
FM_HOME="$H" "$BIN/fm-procevent.sh" sweep-home >/dev/null 2>&1

echo; echo "=== S2 target: fired+handled watch arms again in one command and fires once more ==="
H="$SCR/lab" BIN="$WT/bin"
show arm s2 --interval 0.1 --stable 1 --condition "$COND" "$TRIG" --action "$ACT" "$SCR/s2.log"
pe reconcile >/dev/null; fire_and_handle s2 1
records when-s2
show arm s2 --interval 0.1 --stable 1 --condition "$COND" "$TRIG" --action "$ACT" "$SCR/s2.log"; rc=$?
check '[ "$rc" -eq 0 ]' "arm of the finished name succeeds with no retire"
records when-s2
pe reconcile >/dev/null
wait_file "$(res when-s2 2)"; printf '  outcome 2 classify: %s\n' "$(when classify "$(res when-s2 2)")"
check '[ "$(count "$SCR/s2.log")" -eq 2 ]' "the re-armed watch fired the action exactly once more (2 total)"

echo; echo "=== S3 adversarial: fired watch whose outcome 2 is captured but NOT handled is refused ==="
wait_unreg when-s2
show arm s2 --interval 0.1 --stable 1 --condition "$COND" "$TRIG" --action "$ACT" "$SCR/s2.log"; rc=$?
check '[ "$rc" -ne 0 ]' "arm refused while an outcome is unhandled"
check '[ -e "$H/state/when/when-s2.spec" ] && [ -e "$H/state/when/when-s2.fired" ]' "refused arm keeps spec and fired marker"
pe handled when-s2 2 >/dev/null

echo; echo "=== S4 action-failed outcome (fired marker left) -> handled -> arm clears it ==="
show arm s4 --interval 0.1 --stable 1 --condition true --action "$ACT" "$SCR/s4.log" 3 >/dev/null
pe reconcile >/dev/null; wait_file "$(res when-s4 1)"; wait_unreg when-s4
records when-s4
check '[ -e "$H/state/when/when-s4.fired" ]' "an action-failed outcome leaves a fired marker (SKILL claim)"
fire_and_handle s4 1
show arm s4 --interval 0.1 --stable 1 --condition true --action "$ACT" "$SCR/s4.log"; rc=$?
check '[ "$rc" -eq 0 ]' "arm of a handled action-failed watch succeeds"
pe reconcile >/dev/null; wait_file "$(res when-s4 2)"
printf '  outcome 2 classify: %s\n' "$(when classify "$(res when-s4 2)")"
check '[ "$(count "$SCR/s4.log")" -eq 2 ]' "re-armed watch ran the action once more"
fire_and_handle s4 2 >/dev/null

echo; echo "=== S5 ambiguous: runner killed after claiming the fire, restart reports ambiguous, handled -> arm clears ==="
show arm s5 --interval 0.1 --stable 1 --condition true --action "$ACT" "$SCR/s5.log" 0 3 >/dev/null
pe reconcile >/dev/null
wait_file "$H/state/when/when-s5.fired"; wait_file "$SCR/s5.log"
pkill -9 -f "$WT/bin/fm-procevent-when.sh run when-s5" ; sleep 0.5
pkill -9 -f "$WT/bin/fm-procevent.sh start when-s5" ; sleep 0.5
printf '  registered after kill: %s\n' "$([ -e "$H/state/procevent/when-s5.source" ] && echo yes || echo no)"
for _ in $(seq 1 50); do pe reconcile >/dev/null 2>&1; [ -e "$(res when-s5 1)" ] && break; sleep 0.2; done
wait_file "$(res when-s5 1)"
cls=$(when classify "$(res when-s5 1)"); printf '  outcome 1 classify: %s\n' "$cls"
check '[ "$cls" = ambiguous ]' "restart after a claimed fire reports ambiguous"
sleep 3.5
check '[ "$(count "$SCR/s5.log")" -eq 1 ]' "the action was never run a second time"
fire_and_handle s5 1 >/dev/null
show arm s5 --interval 0.1 --stable 1 --condition true --action "$ACT" "$SCR/s5.log"; rc=$?
check '[ "$rc" -eq 0 ]' "arm of a handled ambiguous watch succeeds"
pe reconcile >/dev/null; wait_file "$(res when-s5 2)"; fire_and_handle s5 2 >/dev/null
check '[ "$(count "$SCR/s5.log")" -eq 2 ]' "re-armed watch ran the action once more"

echo; echo "=== S6 adversarial: never-fired (deadline expired, never-true) handled watch still needs retire ==="
show arm s6 --interval 0.1 --deadline 1 --condition false --action "$ACT" "$SCR/s6.log" >/dev/null
pe reconcile >/dev/null; fire_and_handle s6 1
records when-s6
show arm s6 --interval 0.1 --condition false --action "$ACT" "$SCR/s6.log"; rc=$?
check '[ "$rc" -ne 0 ]' "never-fired handled watch is refused"
show retire s6
show arm s6 --interval 0.1 --condition false --action "$ACT" "$SCR/s6.log"; rc=$?
check '[ "$rc" -eq 0 ]' "after retire the name arms"
show retire s6 >/dev/null

echo; echo "=== S7 adversarial: fired watch still registered (action running) is refused ==="
show arm s7 --interval 0.1 --stable 1 --condition true --action "$ACT" "$SCR/s7.log" 0 4 >/dev/null
pe reconcile >/dev/null; wait_file "$H/state/when/when-s7.fired"; wait_file "$SCR/s7.log"
records when-s7
printf '  registered: %s\n' "$([ -e "$H/state/procevent/when-s7.source" ] && echo yes || echo no)"
show arm s7 --interval 0.1 --stable 1 --condition true --action "$ACT" "$SCR/s7.log"; rc=$?
check '[ "$rc" -ne 0 ]' "arm refused while the fired watch is still registered"
check '[ -e "$H/state/when/when-s7.spec" ]' "refused arm keeps the spec"
fire_and_handle s7 1 >/dev/null

echo; echo "=== S8 adversarial: fire claimed, registration dropped before capture (generic retire mid-action) ==="
show arm s8 --interval 0.1 --stable 1 --condition true --action "$ACT" "$SCR/s8.log" 0 4 >/dev/null
pe reconcile >/dev/null; wait_file "$H/state/when/when-s8.fired"; wait_file "$SCR/s8.log"
pe retire when-s8; sleep 0.5
records when-s8
printf '  results: %s\n' "$(ls "$H/state/procevent-inbox/" | grep -c '^when-s8\..*\.result$')"
show arm s8 --interval 0.1 --stable 1 --condition true --action "$ACT" "$SCR/s8.log"; rc=$?
check '[ "$rc" -ne 0 ]' "arm refused for a fire whose outcome was never captured"
check '[ -e "$H/state/when/when-s8.fired" ]' "refused arm keeps the fired marker"
show retire s8

echo; echo "=== S9 adversarial: concurrent arms of a finished watch, 5 rounds (source lock) ==="
show arm s9 --interval 0.1 --stable 1 --condition true --action "$ACT" "$SCR/s9.log" >/dev/null
pe reconcile >/dev/null; fire_and_handle s9 1 >/dev/null
for round in 1 2 3 4 5; do
  for side in a b; do
    ( when arm s9 --interval 0.1 --stable 1 --condition true --action "$ACT" "$SCR/s9.log" \
        >"$SCR/s9-$side.out" 2>"$SCR/s9-$side.err"; echo $? > "$SCR/s9-$side.rc" ) &
  done
  wait
  ra=$(cat "$SCR/s9-a.rc") rb=$(cat "$SCR/s9-b.rc")
  printf '  round %s: rc a=%s b=%s | loser: %s\n' "$round" "$ra" "$rb" "$(cat "$SCR/s9-a.err" "$SCR/s9-b.err" | head -1)"
  check '[ $((ra + rb)) -eq 1 ]' "round $round: exactly one concurrent arm succeeds"
  seq=$((round + 1))
  pe reconcile >/dev/null; fire_and_handle s9 "$seq" >/dev/null
  check '[ "$(count "$SCR/s9.log")" -eq "$seq" ]' "round $round: exactly one fire per round ($seq total)"
done

echo; echo "=== S10 finished watch + unavailable action: arm dies without clearing the records ==="
show arm s10 --interval 0.1 --stable 1 --condition true --action "$ACT" "$SCR/s10.log" >/dev/null
pe reconcile >/dev/null; fire_and_handle s10 1 >/dev/null
show arm s10 --interval 0.1 --stable 1 --condition true --action "$SCR/no-such-action"; rc=$?
check '[ "$rc" -ne 0 ]' "arm with an unavailable action fails"
check '[ -e "$H/state/when/when-s10.spec" ] && [ -e "$H/state/when/when-s10.trust" ] && [ -e "$H/state/when/when-s10.fired" ]' "spec, trust and fired marker are untouched"
show arm s10 --interval 0.1 --stable 1 --condition false --action "$ACT" "$SCR/s10.log"; rc=$?
check '[ "$rc" -eq 0 ]' "a later valid arm still clears and arms"
show retire s10 >/dev/null

echo; echo "=== teardown ==="
for hh in "$SCR/lab" "$SCR/lab-base"; do FM_HOME="$hh" FM_STATE_OVERRIDE="$hh/state" "$WT/bin/fm-procevent.sh" sweep-home >/dev/null 2>&1; done
sleep 1
printf 'leftover runner processes: %s\n' "$(pgrep -fc "$WT/bin/fm-procevent|$BASE/bin/fm-procevent|$SCR/act.sh" || true)"
echo "TOTAL FAILED CHECKS: $FAILS"
