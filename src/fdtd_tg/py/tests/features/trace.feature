Feature: An opt-in synced trace of the helper's phases, for finding where a host froze

  A freeze of the whole Mac leaves no log behind: the helper's stderr dies with it. With EMFDTD_TINYGPU_TRACE=FILE
  the helper appends one JSON line per phase to FILE and makes each durable before going on (fcntl F_FULLFSYNC on
  macOS, os.fsync elsewhere), so the last line on disk after a reboot names the last phase reached. Lines go
  immediately before the card open, the first kernel submission and the unload, so a freeze falls between two
  synced lines. Each line has the milliseconds since the helper started (monotonic) and, with guard_card_access on,
  the guard's counters. Phase lines only, never one per request (tinygpu_helper/trace.py, docs/tinygpu.md
  "Tracing a freeze").

  Scenario: Nothing is written when the variable is unset
    Given EMFDTD_TINYGPU_TRACE is unset
    When the helper starts its trace and passes three phases
    Then no trace file was created and no sync was made

  Scenario: Each phase line is appended in order and synced before the next one is written
    Given EMFDTD_TINYGPU_TRACE names a file in the scenario's folder
    When the helper starts its trace and passes three phases
    And the helper's trace finishes at exit
    Then the file holds the lines start, a, b, c and exit, in that order, each a JSON object
    And each line was synced as soon as it was written
    And the milliseconds since start never go down and the start line names the helper's pid

  Scenario: Every line has the local wall-clock time next to ms
    Given EMFDTD_TINYGPU_TRACE names a file in the scenario's folder
    When the helper starts its trace and passes three phases
    Then every line has a local ISO wall-clock time with its UTC offset

  Scenario: A long run writes a progress line about every 5 seconds of wall time, with the step count
    Given EMFDTD_TINYGPU_TRACE names a file in the scenario's folder, on a clock each STEP moves by 2 seconds
    When a helper serves a run of eight STEPs and emfdtd sends QUIT
    Then the trace's phases after start are first_submit, first_launch, first_result, progress, progress and quit
    And the progress lines count 3 and 6 steps

  Scenario: The sync is F_FULLFSYNC where the system has it, and os.fsync where it does not
    Given EMFDTD_TINYGPU_TRACE names a file in the scenario's folder
    Then a full sync of that file uses F_FULLFSYNC when fcntl has it, and os.fsync when it does not

  Scenario: With guard_card_access on, every line carries the guard's counters, and the exit adds them on their own
    Given EMFDTD_TINYGPU_TRACE names a file in the scenario's folder
    And a card-access guard that has passed 7 requests and added 3 checks
    When the helper starts its trace and passes three phases
    And the helper's trace finishes at exit
    Then every line carries the guard's counters
    And the line before exit is guard_stats with 7 requests and 3 checks

  Scenario: A run writes a line before its first kernel submission, after it, after its first result, and at QUIT
    Given EMFDTD_TINYGPU_TRACE names a file in the scenario's folder
    When a helper serves a run of two STEPs and emfdtd sends QUIT
    Then the trace's phases after start are first_submit, first_launch, first_result and quit
    And first_submit was synced before the device was asked to run anything

  Scenario: A device error during a run still writes its line
    Given EMFDTD_TINYGPU_TRACE names a file in the scenario's folder
    When a helper serves a run whose first STEP fails on the card with "Device fault detected"
    Then the trace's phases after start are first_submit and device_error
    And the device_error line names the request and "Device fault detected"

  Scenario: A client that closes the pipe writes eof
    Given EMFDTD_TINYGPU_TRACE names a file in the scenario's folder
    When a helper's request pipe is closed with no request
    Then the trace's phases after start are eof

  Scenario: A trace file that cannot be written does not stop the helper, and says so once
    Given EMFDTD_TINYGPU_TRACE names a file whose writes fail
    When the helper starts its trace and passes three phases
    Then the helper went on, and said once on stderr that the trace could not be written
