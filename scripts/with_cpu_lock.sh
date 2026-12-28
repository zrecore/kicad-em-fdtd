#!/bin/sh
# Run a command while holding the machine's CPU queue, so heavy CPU jobs (sanitizer builds, the slow test suite,
# long CPU solves, anything whose timing matters) take turns instead of piling onto the same cores.
# The GPU has its own lock (with_gpu_lock.sh); this one is for the CPU and is independent of it.
#
#   scripts/with_cpu_lock.sh [-c CORES] [-n SLOTS] [-p NICE] [-l LABEL] COMMAND [ARGS...]
#   scripts/with_cpu_lock.sh --status
#
# Protocol: a fair ticket queue in $LOCK.queue (first come, first served: only the oldest live ticket may take the
# lock) and a holder directory $LOCK.0 with the owner's pid and start time. A dead owner (pid gone or reused) is
# taken over. The command runs at NICE (default 10) and its exit status is returned. A command started from inside
# a held lock (EMFDTD_CPU_HELD is set) runs directly, so nested wrappers cannot deadlock.
#
# -c CORES (version 2): the job uses at most CORES cores, and jobs that say so share the lock while their cores add up
# to no more than the budget (EMFDTD_CPU_CORES, default this machine's performance cores). Two 3-thread solves on
# this Mac gave 804 Mcells/s each side by side against 1493 for one 7-thread solve (out/parallel-20261220/NOTES.md),
# so sharing pays. A job without -c takes the whole budget, exactly as before. Sharers hold $LOCK.0 as a group: a
# small keeper process owns it (its pid is what older copies of this script check) until the last member leaves, and
# each member has $LOCK.0/members/PID. The child sees EMFDTD_CPU_CORES_GRANTED.
#
# Liveness (version 2): a start-time stamp written with LC_ALL=C TZ=UTC ("stamp"), because `ps -o lstart` text
# depends on the caller's time zone and language, and a caller with another one saw every live holder as dead
# (reproduced 2026-12-20). The local-format "lstart" file is still written for older copies (another project's CI runner
# installs one), and is read when "stamp" is missing. A failed or empty ps reply, or a pid still running this script,
# counts as alive: wrongly waiting a second is harmless, wrongly taking a live holder's lock is not.
# Every ticket, grant, release and cleanup is appended to $LOCK.log (kept under about 1 MB).
#
# Environment: EMFDTD_CPU_LOCK (path prefix, default /tmp/emfdtd_cpu.lock: a lock must live where every process of
# the machine sees it), EMFDTD_CPU_SLOTS (default 1; more than 1 is the older slot mode, without -c),
# EMFDTD_CPU_NICE (default 10), EMFDTD_CPU_CORES (the sharing budget).
LOCK=${EMFDTD_CPU_LOCK:-/tmp/emfdtd_cpu.lock}
QUEUE=$LOCK.queue
ADMIT=$LOCK.admit
LOG=$LOCK.log
SLOTS=${EMFDTD_CPU_SLOTS:-1}
NICE=${EMFDTD_CPU_NICE:-10}
LABEL=
CORES=

# The performance cores of this machine (Apple silicon: perflevel0; elsewhere every online core).
default_budget() {
  n=$(sysctl -n hw.perflevel0.physicalcpu 2>/dev/null) || n=
  [ -n "$n" ] || n=$(getconf _NPROCESSORS_ONLN 2>/dev/null) || n=
  echo "${n:-1}"
}
BUDGET=${EMFDTD_CPU_CORES:-$(default_budget)}

# Start time of pid $1 in a canonical form that does not depend on the caller's time zone or language.
stamp_of() { LC_ALL=C TZ=UTC ps -o lstart= -p "$1" 2>/dev/null | sed 's/^ *//;s/ *$//'; }
# Start time of pid $1 as version 1 wrote it (the caller's own locale and time zone, trailing blanks kept).
legacy_of() { ps -o lstart= -p "$1" 2>/dev/null | sed 's/^ *//'; }
# True when pid $1 is a process running this script (its own command line names it).
is_wrapper() { ps -o command= -p "$1" 2>/dev/null | grep -q with_cpu_lock; }
# True when pid $1 exists (kill -0 can fail on another user's process, so ps is asked too).
pid_exists() { kill -0 "$1" 2>/dev/null || ps -p "$1" >/dev/null 2>&1; }

# Record the calling shell (pid $1, default $$) as the owner of directory $2, with label $3.
mark() {
  echo "$1" > "$2/pid"
  stamp_of "$1" > "$2/stamp"
  legacy_of "$1" > "$2/lstart"
  echo "$3" > "$2/label"
}

# True when the owner recorded in directory $1 is still the process that wrote it. A directory whose pid is not
# written yet is alive (its owner is between mkdir and mark) unless that has lasted over a minute.
alive_dir() {
  [ -d "$1" ] || return 1
  pid=$(cat "$1/pid" 2>/dev/null)
  if [ -z "$pid" ]; then
    [ -n "$(find "$1" -maxdepth 0 -mmin +1 2>/dev/null)" ] && return 1
    return 0
  fi
  pid_exists "$pid" || return 1
  if [ -f "$1/stamp" ]; then
    s=$(stamp_of "$pid")
    [ -z "$s" ] || [ "$s" = "$(cat "$1/stamp" 2>/dev/null)" ] && return 0
  elif [ -f "$1/lstart" ]; then
    s=$(legacy_of "$pid")
    [ -z "$s" ] || [ "$s" = "$(cat "$1/lstart" 2>/dev/null)" ] && return 0
  else
    return 0
  fi
  is_wrapper "$pid"
}
# True when directory $1's owner is dead on two looks 0.2 s apart (a transient ps failure never deletes a live one).
dead_dir() { ! alive_dir "$1" && sleep 0.2 && ! alive_dir "$1"; }

# Append one event line to the log; the log is rotated to $LOG.1 past 1 MB.
log() {
  if [ -f "$LOG" ] && [ "$(wc -c < "$LOG" 2>/dev/null || echo 0)" -gt 1048576 ]; then mv -f "$LOG" "$LOG.1"; fi
  printf '%s %s pid=%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" "$$" "$2" >> "$LOG" 2>/dev/null
}

# A group's member directories whose owner is alive; dead ones are removed (and logged) on the way.
live_members() {
  for m in $(ls "$LOCK.0/members" 2>/dev/null); do
    if dead_dir "$LOCK.0/members/$m"; then
      rm -rf "${LOCK:?}.0/members/$m"
      log stale-member "member=$m"
    else
      echo "$m"
    fi
  done
}
# True when $LOCK.0 is a sharing group that still has a live keeper or a live member.
group_alive() {
  [ -f "$LOCK.0/group" ] || return 1
  alive_dir "$LOCK.0" && return 0
  [ -n "$(live_members)" ]
}

# The admission mutex: only one process at a time founds, joins, ends or clears a group.
take_admit() {
  while ! mkdir "$ADMIT" 2>/dev/null; do
    if dead_dir "$ADMIT"; then rm -rf "$ADMIT"; log stale-admit ""; continue; fi
    sleep 0.1
  done
  mark $$ "$ADMIT" admit
}
drop_admit() { rm -rf "$ADMIT"; }

status() {
  echo "budget: $BUDGET cores (EMFDTD_CPU_CORES)"
  i=0
  while [ "$i" -lt "$SLOTS" ]; do
    d=$LOCK.$i
    if [ "$i" -eq 0 ] && [ -f "$d/group" ]; then
      echo "slot 0: shared (budget $(cat "$d/budget" 2>/dev/null)):"
      for m in $(ls "$d/members" 2>/dev/null); do
        if alive_dir "$d/members/$m"; then
          echo "  pid $m, $(cat "$d/members/$m/cores" 2>/dev/null) cores: $(cat "$d/members/$m/label" 2>/dev/null)"
        fi
      done
    elif [ -d "$d" ]; then
      pid=$(cat "$d/pid" 2>/dev/null)
      if alive_dir "$d"; then echo "slot $i: held by pid $pid: $(cat "$d/label" 2>/dev/null)"
      else echo "slot $i: stale (pid ${pid:-?} gone)"; fi
    else
      echo "slot $i: free"
    fi
    i=$((i + 1))
  done
  n=0
  for t in $(ls "$QUEUE" 2>/dev/null); do
    if alive_dir "$QUEUE/$t"; then
      n=$((n + 1))
      echo "queued $n: pid $(cat "$QUEUE/$t/pid" 2>/dev/null): $(cat "$QUEUE/$t/label" 2>/dev/null)"
    fi
  done
  [ "$n" -gt 0 ] || echo "queue empty"
}

while [ $# -gt 0 ]; do
  case "$1" in
    -c) CORES=$2; shift 2 ;;
    -n) SLOTS=$2; shift 2 ;;
    -p) NICE=$2; shift 2 ;;
    -l) LABEL=$2; shift 2 ;;
    --status) status; exit 0 ;;
    --) shift; break ;;
    -*) echo "with_cpu_lock: unknown option $1" >&2; exit 2 ;;
    *) break ;;
  esac
done
[ $# -gt 0 ] || {
  echo "usage: with_cpu_lock.sh [-c CORES] [-n SLOTS] [-p NICE] [-l LABEL] COMMAND [ARGS...] | --status" >&2
  exit 2
}
if [ -n "${EMFDTD_CPU_HELD:-}" ]; then exec "$@"; fi
[ -n "$LABEL" ] || LABEL="$*"
case "$CORES" in
  '') ;;
  *[!0-9]* | 0) echo "with_cpu_lock: -c needs a whole number of cores of at least 1" >&2; exit 2 ;;
  *) [ "$SLOTS" -le 1 ] || { echo "with_cpu_lock: -c and more than one slot do not mix" >&2; exit 2; } ;;
esac
SHARE=0
if [ -n "$CORES" ] && [ "$CORES" -lt "$BUDGET" ]; then SHARE=1; else CORES=$BUDGET; fi

mkdir -p "$QUEUE" 2>/dev/null
# Ticket numbers never repeat (version 3): the next number is past both the newest ticket in the queue and the last
# number handed out ($LOCK.seq), so an empty queue does not restart at 1. Before this, a job granted ticket 1 removed
# "its" ticket path again when it exited, by then a newer waiter's ticket 1, and the next sharer overtook that waiter
# (reproduced 2026-12-28: an exclusive check.sh step waited behind sharers for 27 minutes).
seq=$(ls "$QUEUE" 2>/dev/null | tail -1 | sed 's/^0*//')
last=$(sed 's/^0*//' "$LOCK.seq" 2>/dev/null)
# a damaged counter is ignored (the queue's own newest ticket still applies): names are compared as text, so a number
# of 10 or more digits would print wider than %010d and sort ahead of older tickets
case "$last" in '' | *[!0-9]* | ??????????*) last=0 ;; esac
[ "$last" -gt "${seq:-0}" ] && seq=$last
seq=$((${seq:-0} + 1))
while :; do
  TICKET=$QUEUE/$(printf %010d "$seq")
  mkdir "$TICKET" 2>/dev/null && break
  seq=$((seq + 1))
done
echo "$seq" > "$LOCK.seq" 2>/dev/null || true
mark $$ "$TICKET" "$LABEL"
log queued "ticket=${TICKET##*/} cores=$CORES label=$LABEL"
SLOT=
MEMBER=
child=
cleanup() {
  [ -z "$SLOT" ] || rm -rf "$SLOT"
  [ -z "$MEMBER" ] || rm -rf "$MEMBER"
  [ -z "$SLOT$MEMBER" ] || log released "label=$LABEL"
  [ -z "$TICKET" ] || rm -rf "$TICKET" # empty once granted: the path may by then be someone else's ticket
  SLOT= MEMBER=
}
trap 'cleanup' EXIT
trap '[ -z "$child" ] || kill -TERM "$child" 2>/dev/null; cleanup; exit 130' INT TERM

# Keeper of a sharing group: owns $LOCK.0 (older copies of this script check its pid) until no member is alive,
# then removes the group. It ignores the signals a terminal sends its process group, so a Ctrl-C to one member does
# not leave the others running under a lock that looks free.
keeper() {
  trap - EXIT
  trap '' INT HUP TERM
  while :; do
    sleep 1
    [ -n "$(live_members)" ] && continue
    take_admit
    if [ -z "$(live_members)" ]; then
      rm -rf "$LOCK.0"
      log group-ended ""
      drop_admit
      exit 0
    fi
    drop_admit
  done
}

# Join (or found) the sharing group; returns 1 when it has no room yet. Called with the admission mutex held.
join_group() {
  if mkdir "$LOCK.0" 2>/dev/null; then
    echo "$BUDGET" > "$LOCK.0/budget"
    : > "$LOCK.0/group"
    mkdir "$LOCK.0/members"
    keeper </dev/null >/dev/null 2>&1 &
    mark $! "$LOCK.0" "shared group (with_cpu_lock -c)"
    log group-founded "keeper=$! budget=$BUDGET"
  elif [ -f "$LOCK.0/group" ]; then
    group_alive || return 1 # an ended group that its keeper has not removed yet: wait for it
    budget=$(cat "$LOCK.0/budget" 2>/dev/null)
    used=0
    for m in $(live_members); do used=$((used + $(cat "$LOCK.0/members/$m/cores" 2>/dev/null || echo 0))); done
    [ $((used + CORES)) -le "${budget:-$BUDGET}" ] || return 1
  else
    return 1
  fi
  MEMBER=$LOCK.0/members/$$
  mkdir "$MEMBER"
  echo "$CORES" > "$MEMBER/cores"
  mark $$ "$MEMBER" "$LABEL"
  return 0
}

# One attempt to take the lock, clearing a dead owner's; returns 0 when it is ours.
try_lock() {
  if [ "$SHARE" -eq 1 ]; then
    take_admit
    join_group
    if [ -z "$MEMBER" ] && [ -d "$LOCK.0" ]; then # no room: clear the holder only if it is dead
      if [ -f "$LOCK.0/group" ]; then
        if ! group_alive; then rm -rf "$LOCK.0"; log stale-group ""; fi
      elif dead_dir "$LOCK.0"; then
        log stale-slot "slot=0 owner=$(cat "$LOCK.0/pid" 2>/dev/null)"
        rm -rf "$LOCK.0"
      fi
    fi
    drop_admit
    [ -n "$MEMBER" ]
    return
  fi
  i=0
  while [ "$i" -lt "$SLOTS" ]; do
    if mkdir "$LOCK.$i" 2>/dev/null; then SLOT=$LOCK.$i; return 0; fi
    if [ "$i" -eq 0 ] && [ -f "$LOCK.0/group" ]; then
      take_admit
      if ! group_alive; then rm -rf "$LOCK.0"; log stale-group ""; drop_admit; continue; fi
      drop_admit
    elif dead_dir "$LOCK.$i"; then
      log stale-slot "slot=$i owner=$(cat "$LOCK.$i/pid" 2>/dev/null)"
      rm -rf "${LOCK:?}.$i"
      continue
    fi
    i=$((i + 1))
  done
  return 1
}

# Wait for our turn and take the lock. Every pass puts our ticket back if someone removed it (a false cleanup) and
# counts the live tickets ahead again, so a job never takes the lock while an older ticket waits: checking the queue
# only once, before waiting for a busy lock, let a younger job overtake a waiter whose ticket had been removed.
told=0
while :; do
  if [ ! -d "$TICKET" ]; then
    mkdir "$TICKET" 2>/dev/null && mark $$ "$TICKET" "$LABEL"
    log ticket-restored "ticket=${TICKET##*/}"
  fi
  ahead=0
  for t in $(ls "$QUEUE" 2>/dev/null); do
    [ "$QUEUE/$t" = "$TICKET" ] && break
    if dead_dir "$QUEUE/$t"; then
      log stale-ticket "ticket=$t owner=$(cat "$QUEUE/$t/pid" 2>/dev/null)"
      rm -rf "${QUEUE:?}/$t"
      continue
    fi
    ahead=$((ahead + 1))
  done
  if [ "$ahead" -eq 0 ]; then
    try_lock && break
    [ "$told" -eq 0 ] && echo "with_cpu_lock: the CPU lock is busy; waiting" >&2
  else
    [ "$told" -eq 0 ] && echo "with_cpu_lock: $ahead job(s) ahead in the queue" >&2
  fi
  told=1
  sleep 1
done
[ -z "$SLOT" ] || mark $$ "$SLOT" "$LABEL"
log granted "${SLOT:+slot=${SLOT##*.}}${MEMBER:+shared} cores=$CORES label=$LABEL"
rm -rf "$TICKET" # the next in line may now look for the lock
TICKET= # and never remove that path again: a newer waiter may hold a ticket of the same name

EMFDTD_CPU_HELD=1 EMFDTD_CPU_CORES_GRANTED=$CORES nice -n "$NICE" "$@" &
child=$!
wait "$child"
rc=$?
child=
log exited "rc=$rc label=$LABEL"
exit "$rc"
