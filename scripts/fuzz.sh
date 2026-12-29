#!/bin/sh
# Random exploration of one fuzz target with libFuzzer (docs/fuzzing.md), by hand: never in check.sh or CI, whose
# replay of the committed corpus (the fuzz_replay ctest) stays deterministic. Needs the fuzz preset's build:
#   cmake --preset fuzz && cmake --build --preset fuzz
# Usage:
#   scripts/fuzz.sh TARGET SECONDS [LIBFUZZER ARGS...]   explore for SECONDS; new inputs go to out/fuzz/TARGET/corpus,
#                                                        crashes to out/fuzz/TARGET/crashes/, the stats to
#                                                        out/fuzz/TARGET/run-<time>.log
#   scripts/fuzz.sh --merge TARGET                       libFuzzer's set-cover merge of the working and committed
#                                                        corpus (out/fuzz/TARGET/merged-<time>/), then the replay corpus
#                                                        picked from it: every regress-* reproducer and at most
#                                                        FUZZ_PICK_MAX (40) inputs, greedy by coverage edges
#                                                        (scripts/fuzz_pick.py), in out/fuzz/TARGET/picked-<time>/
#                                                        (replacing fuzz/corpus/TARGET with it is a hand step)
#   scripts/fuzz.sh --seeds                              synthetic seeds from the program's own writers, in
#                                                        out/fuzz/seeds-<time>/<target>/ (fuzz_replay --write-seeds)
# Every run takes the CPU queue (2 cores) and the memory guard, and passes libFuzzer's limits: 2 GiB resident,
# 1 GiB in one allocation, 10 s per input. The queue budgets cores, not memory (CLAUDE.md), hence the limits.
set -eu
cd "$(dirname "$0")/.."
BIN_DIR=build/fuzz/fuzz
LIMITS="-rss_limit_mb=2048 -malloc_limit_mb=1024 -timeout=10"
STAMP=$(date +%Y%m%d-%H%M%S)

usage() {
  echo "usage: scripts/fuzz.sh TARGET SECONDS [LIBFUZZER ARGS...] | --merge TARGET | --seeds" >&2
  exit 2
}

# The target's libFuzzer binary, or a hint to build it.
binary() {
  [ -x "$BIN_DIR/fuzz_$1" ] || { echo "fuzz.sh: no $BIN_DIR/fuzz_$1 (cmake --preset fuzz && cmake --build --preset fuzz)" >&2; exit 2; }
  echo "$BIN_DIR/fuzz_$1"
}

[ $# -ge 1 ] || usage
case "$1" in
  --seeds)
    out="out/fuzz/seeds-$STAMP"
    "$BIN_DIR/fuzz_replay" --write-seeds "$out"
    echo "fuzz.sh: seeds in $out"
    exit 0
    ;;
  --merge)
    [ $# -eq 2 ] || usage
    target=$2
    bin=$(binary "$target")
    merged="out/fuzz/$target/merged-$STAMP"
    control="$PWD/out/fuzz/$target/merge-$STAMP.control"
    mkdir -p "$merged" "out/fuzz/$target/corpus" "out/fuzz/$target/scratch" "out/fuzz/$target/crashes"
    # set cover, so the control file lists every feature of each input (scripts/fuzz_pick.py needs that);
    # -use_counters=0 makes a feature one covered edge; a crash, timeout or OOM during the merge lands in
    # out/fuzz/TARGET/crashes/, never in the checkout's root (libFuzzer's default artifact folder is the cwd)
    # shellcheck disable=SC2086
    EMFDTD_FUZZ_SCRATCH="$PWD/out/fuzz/$target/scratch" scripts/with_cpu_lock.sh -c 2 -l "fuzz merge $target" \
      python3 -I scripts/guard.py --stop-only --label "fuzz merge $target" -- \
      "$bin" $LIMITS -set_cover_merge=1 -use_counters=0 -merge_control_file="$control" \
      -artifact_prefix="out/fuzz/$target/crashes/" "$merged" "out/fuzz/$target/corpus" "fuzz/corpus/$target"
    echo "fuzz.sh: libFuzzer's set-cover merge kept $(find "$merged" -type f | wc -l | tr -d ' ') inputs in $merged"
    # the replay corpus: every regress-* reproducer plus at most FUZZ_PICK_MAX (40) inputs, greedy by edges
    python3 -I scripts/fuzz_pick.py "$control" "out/fuzz/$target/picked-$STAMP" --max "${FUZZ_PICK_MAX:-40}"
    echo "fuzz.sh: candidates for fuzz/corpus/$target in out/fuzz/$target/picked-$STAMP"
    exit 0
    ;;
  --*) usage ;;
esac

[ $# -ge 2 ] || usage
target=$1
seconds=$2
shift 2
bin=$(binary "$target")
work="out/fuzz/$target"
mkdir -p "$work/corpus" "$work/crashes" "$work/scratch"
# the JSON readers get the dictionary of the formats' keys (fuzz/json.dict)
dict=""
case "$target" in snapshot | voxelize | settings | selection | fixed_lines) dict="-dict=fuzz/json.dict" ;; esac
log="$work/run-$STAMP.log"
echo "fuzz.sh: $target for $seconds s; log $log"
# $dict and $LIMITS are split on purpose (each holds whole options without spaces inside them)
# shellcheck disable=SC2086
EMFDTD_FUZZ_SCRATCH="$PWD/$work/scratch" scripts/with_cpu_lock.sh -c 2 -l "fuzz $target" \
  python3 -I scripts/guard.py --stop-only --label "fuzz $target" -- \
  "$bin" $LIMITS $dict -max_total_time="$seconds" -print_final_stats=1 -artifact_prefix="$work/crashes/" \
  "$@" "$work/corpus" "fuzz/corpus/$target" >"$log" 2>&1 && status=0 || status=$?
grep -E "^(stat::|#[0-9]+ +DONE|==[0-9]+==ERROR|SUMMARY|Done )" "$log" | tail -20 || true
echo "fuzz.sh: $target ended with status $status (0: no finding; crashes, if any, in $work/crashes/)"
exit "$status"
