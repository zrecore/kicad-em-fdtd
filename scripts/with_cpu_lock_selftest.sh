#!/bin/sh
# Self-test of scripts/with_cpu_lock.sh on a private lock path (about half a minute; run by scripts/check.sh).
# tests/data/with_cpu_lock_v1.sh is the script before version 2 (commit 7e5ebb2), kept to prove that old and new
# copies share one queue safely: another project's CI runner installs a copy that is only updated by hand.
cd "$(dirname "$0")/.." || exit 1
W=$PWD/scripts/with_cpu_lock.sh
V1=$PWD/tests/data/with_cpu_lock_v1.sh
mkdir -p out
T=$(mktemp -d "$PWD/out/cpulock-test.XXXXXX") || exit 1
export EMFDTD_CPU_LOCK="$T/lock" # quoted: a /bin/sh that is an older dash splits an unquoted export argument at a space
unset EMFDTD_CPU_HELD EMFDTD_CPU_SLOTS EMFDTD_CPU_CORES
( sleep 150; echo "FAIL watchdog: the self-test hung" >&2; kill -TERM $$ ) </dev/null >/dev/null & WD=$!
# The watchdog's sleep is stopped too (after its parent, so the parent cannot print a false FAIL): left running, it
# would hold a caller's pipe open for 150 s.
trap 'ws=$(pgrep -P $WD 2>/dev/null); kill $WD 2>/dev/null; [ -z "$ws" ] || kill $ws 2>/dev/null; wait $WD 2>/dev/null; rm -rf "$T"' EXIT
fail() { echo "FAIL $*" >&2; exit 1; }
ok() { echo "ok   $*"; }
# A job body for the log: start marker, sleep $2 seconds, end marker.
job() { echo "sh -c 'echo S$1 >> $T/log; sleep $2; echo E$1 >> $T/log'"; }
flat() { tr '\n' ' ' < "$T/log"; }
# Line number of the first line of the log that equals $1.
at() { grep -n "^$1\$" "$T/log" | head -1 | cut -d: -f1; }
# Number of "queued" lines in the lock's own log.
nqueued() { grep -c ' queued ' "$EMFDTD_CPU_LOCK.log" 2>/dev/null || echo 0; }
# Start a job in the background: $1 is an environment prefix for env (may be empty), $2 the script, the rest its
# arguments. It returns once the job has queued: the new script's log says so (a fixed sleep lost the order on a
# loaded machine, where a wrapper takes about 0.15 s to queue); older copies write no log and get a fixed 0.6 s.
launch() {
  pre=$1
  scr=$2
  shift 2
  before=$(nqueued)
  eval "env $pre \"$scr\" $*" &
  last=$!
  if [ "$scr" = "$V1" ]; then sleep 0.6; return; fi
  n=0
  while [ "$(nqueued)" -le "$before" ] && [ "$n" -lt 100 ]; do
    sleep 0.05
    n=$((n + 1))
  done
  sleep 0.1 # past its first look at the queue
}

# 1. one slot: jobs never overlap and run in the order they asked
launch "" "$W" "$(job 1 0.6)"; p1=$last
launch "" "$W" "$(job 2 0.3)"; p2=$last
launch "" "$W" "$(job 3 0.3)"; p3=$last
wait $p1 $p2 $p3
[ "$(flat)" = "S1 E1 S2 E2 S3 E3 " ] || fail "one slot: order was $(flat)"
ok "one slot: mutual exclusion and first come, first served"

# 2. two slots (the older slot mode): two run together, the third waits for one of them
rm -f "$T/log"
launch EMFDTD_CPU_SLOTS=2 "$W" "$(job 1 1)"; p1=$last
launch EMFDTD_CPU_SLOTS=2 "$W" "$(job 2 1)"; p2=$last
launch EMFDTD_CPU_SLOTS=2 "$W" "$(job 3 0.1)"; p3=$last
wait $p1 $p2 $p3
first_e=$(grep -n '^E' "$T/log" | head -1 | cut -d: -f1)
[ "$first_e" = 3 ] || fail "two slots: expected two starts before the first end, log $(flat)"
ok "two slots: two jobs overlap, the third waits"

# 3. a dead owner's slot is taken over
mkdir "$EMFDTD_CPU_LOCK.0"
dead=999990
while kill -0 $dead 2>/dev/null; do dead=$((dead - 1)); done
echo $dead > "$EMFDTD_CPU_LOCK.0/pid"; echo "no such start" > "$EMFDTD_CPU_LOCK.0/lstart"
[ "$("$W" echo taken)" = taken ] || fail "stale slot was not taken over"
grep -q "stale-slot pid=[0-9]* slot=0 owner=$dead" "$EMFDTD_CPU_LOCK.log" || fail "the takeover is not in the log"
ok "a dead owner's slot is taken over, and the log says so"

# 4. nested wrappers run directly instead of deadlocking
[ "$("$W" sh -c "$W echo inner")" = inner ] || fail "nested call"
ok "a nested call inside a held lock runs directly"

# 5. the command's exit status comes back
"$W" sh -c 'exit 7'; [ $? -eq 7 ] || fail "exit status"
ok "the exit status is returned"

# 6. a killed wrapper frees its slot and stops its command
"$W" sleep 30 & pid=$!
sleep 0.8
kill -TERM $pid; wait $pid 2>/dev/null
sleep 0.3
[ ! -d "$EMFDTD_CPU_LOCK.0" ] || fail "slot still held after the wrapper was killed"
[ "$("$W" echo after)" = after ] || fail "the next job did not run after a kill"
ok "killing the wrapper releases the slot"

# 7. a holder in another time zone and language is alive to a waiter in this one (the bug of 2026-12-20: the start
#    time text differed, so the waiter took the live holder's lock)
rm -f "$T/log"
launch "TZ=Asia/Tokyo LC_ALL=C" "$W" "$(job 1 1.5)"; p1=$last
launch "TZ=America/New_York" "$W" "$(job 2 0.1)"; p2=$last
wait $p1 $p2
[ "$(flat)" = "S1 E1 S2 E2 " ] || fail "time zones: order was $(flat)"
ok "another time zone or language does not make a live holder look dead"

# 8. a waiter whose ticket was removed keeps its place (the ordering slip reproduced in out/parallel-20261220)
rm -f "$T/log"
launch "" "$W" "$(job A 2)"; pa=$last
launch "" "$W" "$(job B 0.1)"; pb=$last
launch "" "$W" "$(job C 0.1)"; pc=$last
tb=$(grep -l "echo SB" "$EMFDTD_CPU_LOCK.queue"/*/label 2>/dev/null)
[ -n "$tb" ] || fail "removed ticket: B's ticket was not found in the queue"
rm -rf "$(dirname "$tb")"
wait $pa $pb $pc
[ "$(flat)" = "SA EA SB EB SC EC " ] || fail "removed ticket: order was $(flat)"
grep -q "ticket-restored" "$EMFDTD_CPU_LOCK.log" || fail "the restored ticket is not in the log"
ok "a removed ticket is put back at its place"

# 9. old and new copies of the script exclude each other, both ways
for first in "$V1" "$W"; do
  if [ "$first" = "$W" ]; then second=$V1; else second=$W; fi
  rm -f "$T/log"
  launch "" "$first" "$(job 1 1.2)"; p1=$last
  launch "" "$second" "$(job 2 0.1)"; p2=$last
  wait $p1 $p2
  [ "$(flat)" = "S1 E1 S2 E2 " ] || fail "mixed versions ($(basename "$first") first): order was $(flat)"
done
ok "an older copy and this one share the queue safely, in both orders"

# 10. sharing: with a budget of 4, two 2-core jobs run together, a third waits; a job without -c waits for the group
rm -f "$T/log"
export EMFDTD_CPU_CORES=4
launch "" "$W" -c 2 "$(job 1 2)"; p1=$last
launch "" "$W" -c 2 "$(job 2 2)"; p2=$last
launch "" "$W" -c 2 "$(job 3 0.1)"; p3=$last
launch "" "$W" "$(job X 0.1)"; px=$last
wait $p1 $p2 $p3 $px
[ "$(at S2)" -lt "$(at E1)" ] || fail "sharing: the second 2-core job did not overlap the first, log $(flat)"
[ "$(at S3)" -gt "$(at E1)" ] || fail "sharing: the third 2-core job did not wait for room, log $(flat)"
[ "$(at SX)" -gt "$(at E3)" ] && [ "$(at SX)" -gt "$(at E2)" ] || fail "sharing: the whole-budget job overlapped, log $(flat)"
ok "jobs with -c share the budget; a job without -c waits for all of them"

# 11. a group outlives the member that founded it; an older copy waits for the whole group
rm -f "$T/log"
launch "" "$W" -c 1 "$(job 1 0.3)"; p1=$last
launch "" "$W" -c 1 "$(job 2 2.5)"; p2=$last
launch "" "$V1" "$(job O 0.1)"; po=$last
wait $p1 $p2 $po
[ "$(at SO)" -gt "$(at E2)" ] || fail "group: the older copy ran while a member still held the group, log $(flat)"
n=0
while [ -d "$EMFDTD_CPU_LOCK.0" ] && [ "$n" -lt 30 ]; do sleep 0.1; n=$((n + 1)); done
grep -q "group-ended" "$EMFDTD_CPU_LOCK.log" || fail "group: the end is not in the log"
ok "the group holds the lock until its last member leaves, then frees it"

# 12. the child learns how many cores it was granted; -c rejects nonsense
[ "$("$W" -c 3 sh -c 'echo $EMFDTD_CPU_CORES_GRANTED')" = 3 ] || fail "granted cores (-c 3)"
[ "$("$W" sh -c 'echo $EMFDTD_CPU_CORES_GRANTED')" = 4 ] || fail "granted cores (whole budget)"
"$W" -c x true 2>/dev/null && fail "-c x was accepted"
unset EMFDTD_CPU_CORES
ok "the child sees EMFDTD_CPU_CORES_GRANTED; a bad -c is refused"

# 14. an exclusive job waiting behind a sharer is not overtaken by the next sharer when the first one exits, and
#     ticket numbers never repeat (the bug of 2026-12-28: a granted job's exit removed a newer waiter's ticket 1)
export EMFDTD_CPU_CORES=4
rm -f "$T/log"
launch "" "$W" -c 1 "$(job A 1.5)"; pa=$last
launch "" "$W" "$(job B 0.1)"; pb=$last
# C queues the moment A has ended, as in the log of 2026-12-28 (22:42:38): with the old script A's exit removed B's
# ticket (same number) and C, finding no ticket ahead, joined the still-open group before B put its ticket back
n=0
while ! grep -q '^EA$' "$T/log" 2>/dev/null && [ "$n" -lt 200 ]; do sleep 0.02; n=$((n + 1)); done
eval "env \"$W\" -c 1 $(job C 0.1)" & pc=$!
wait $pa $pb $pc
[ "$(flat)" = "SA EA SB EB SC EC " ] || fail "a sharer overtook a waiting exclusive job: order was $(flat)"
nums=$(sed -n 's/.* queued .*ticket=\([0-9]*\).*/\1/p' "$EMFDTD_CPU_LOCK.log" | sed 's/^0*//')
prev=0
for n in $nums; do
  [ "$n" -gt "$prev" ] || fail "ticket numbers repeat or go backwards: $(echo $nums)"
  prev=$n
done
unset EMFDTD_CPU_CORES
n=0 # the group's keeper ends it about a second after its last member: wait, so the next check sees a free lock
while [ -d "$EMFDTD_CPU_LOCK.0" ] && [ "$n" -lt 50 ]; do sleep 0.1; n=$((n + 1)); done
ok "a waiting exclusive job keeps its turn after a sharer exits; ticket numbers never repeat"

# 15. a damaged ticket counter is ignored: text, an empty file, a number too wide for the ticket names (it would sort
#     ahead of older tickets), or no file at all; the queue still runs and the next ticket keeps the 10-digit width
for v in garbage "" 123456789012345; do
  printf '%s' "$v" > "$EMFDTD_CPU_LOCK.seq"
  [ "$("$W" echo ran)" = ran ] || fail "damaged counter '$v': the job did not run"
  t=$(sed -n 's/.* queued .*ticket=\([0-9]*\).*/\1/p' "$EMFDTD_CPU_LOCK.log" | tail -1)
  [ "${#t}" = 10 ] || fail "damaged counter '$v': ticket $t is not 10 digits"
done
unlink "$EMFDTD_CPU_LOCK.seq"
[ "$("$W" echo ran)" = ran ] || fail "missing counter: the job did not run"
ok "a damaged or missing ticket counter is ignored"

# 13. the log records every ticket, grant, release and exit; status prints something sensible
for e in queued granted released exited; do grep -q " $e " "$EMFDTD_CPU_LOCK.log" || fail "log has no '$e' line"; done
"$W" --status | grep -q "slot 0: free" || fail "status"
ok "the log records the events; status lists the lock"
echo "with_cpu_lock: ok"
