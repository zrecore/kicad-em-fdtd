Feature: The worker keeps the solver's whole output of a failed or unusual run on its own disk
  A job's reason carries only about 200 characters of the solver's last lines, and the job's folder (with its
  run.log) is removed after a failure. On 2027-01-01 that hid why an eGPU would not open: the reason kept "No
  interface for NV:0 is available ... FileNotFoun", while the real error, a GSP "Timeout waiting for RPC
  response" and the card leaving the bus, was earlier in the output. Now every failed or unusual solve (an exit
  status other than 0 or 75 that the worker did not cause, a card guard report, a card lost while open, the
  TinyGPU helper's close marker) leaves the last part of the solver's output (256 KiB unless the agent setting
  failed_log_kb says otherwise) in the worker's work folder, failed-runs/<job>.log, readable by the worker's user
  only; only the newest 50 such files are kept (failed_log_keep). The file stays on the worker: it may name the
  card, and it is never returned with results. The job's reason, and a stand-down record, name it.
  Everything runs the stub solver; no card is opened.

  Scenario: An eGPU that would not open leaves the solver's whole output on the worker, and the reason names it
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job whose solver prints 40 KB of notes and a GSP timeout before the card will not open
    Then within 15 seconds the job has gone back to the queue with a reason naming its failed-run file
    And the worker's failed-run file of the job holds the GSP timeout and the solver's last line
    And the failed-run file is readable by the worker's user only and lies outside the job's folder
    And the worker's status names the failed-run file

  Scenario: A run that finishes cleanly leaves no failed-run file
    Given a farm with a coordinator
    And a client "alice"
    And a worker "w1" offering "stub gpu a"
    When "alice" submits a plain job
    Then the job finishes within 20 seconds on any device
    And the worker "w1" has no failed-run files

  Scenario: Only the last part of a long output is kept, and a second failure of the job is added after the first
    Given a worker whose failed-run files keep the last 4 KB of output
    When a run of a job fails after printing 2000 numbered lines
    And a second run of the job fails after printing the line "second failure"
    Then the job's failed-run file holds two runs, each with its exit status
    And the first run's part holds its last line but not its first, and at most 4 KB of its output
    And the second run's part holds "second failure"

  Scenario: Only the newest failed-run files are kept
    Given a worker whose failed-run files are at most 3
    And a file of another kind in the failed-run folder
    When runs of 5 different jobs fail one after the other
    Then only the failed-run files of the newest 3 jobs remain
    And the file of another kind is still there

  Scenario: The limits are agent settings with defaults
    Then an agent configuration without the failed-run settings keeps 256 KB of output in at most 50 files
    And an agent configuration with failed_log_kb 64 and failed_log_keep 10 is accepted and reaches the worker
    And an agent configuration with failed_log_kb 0, or failed_log_keep "many", is refused
