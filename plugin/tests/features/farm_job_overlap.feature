Feature: Two runs of the same job never overlap on one worker
  A run of a job can still be ending on a worker when the coordinator offers the same job to that worker again:
  an eGPU solve whose session dropped gets SIGTERM and up to checkpoint_wait_s to write its checkpoint and close
  the card, the worker reconnects after about a second, and its hello leaves the job out because it is still
  running, so the coordinator offers it afresh. Before 2026-12-29 the new run started at once: it emptied the job
  folder while the old solver was writing its checkpoint, the two solvers ran together, and the old run's cleanup
  then dropped the new run's entries (and, with nothing to keep, its folder), so a cancel could not stop it. A new
  run of a job now waits for the earlier run to end before it touches anything of the job, and a run's cleanup
  removes only what it still holds.

  Scenario: A job offered again while its earlier run on the eGPU is still ending waits for that run
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose eGPU solves take 4 seconds to stop
    When "alice" submits a long job pinned to the eGPU
    And the job's solver is running on the eGPU of "mac"
    And the coordinator drops the session of "mac"
    Then within 30 seconds the job's second run has started its solver, after the first one exited
    And the first run's checkpoint was written into its own folder, untouched
    And the job's folder on "mac" is there and the second run's solver is the worker's
    When "alice" cancels it
    Then within 15 seconds the second run's solver has stopped and the job is cancelled

  # The wait above means a later run never starts while an earlier one is ending; this scenario starts the later
  # run directly (as the session would, minus the wait), to check the cleanup's own rule.
  Scenario: A run's cleanup leaves alone what a later run of the same job holds
    Given a worker with a CPU slot whose run of a job ends slowly
    When a later run of the same job starts while the earlier run's cleanup waits for its solver, and that cleanup then ends
    Then the later run's folder, solver and task are still the worker's
    And a cancel of the job stops the later run's solver and ends its run

  # The runs below are started as the session starts them (_start_offer), their slow parts stood in.
  Scenario: A cancel that comes while a later run waits ends it once the earlier run has ended, without starting it
    Given a worker with a CPU slot whose first run of a job is ending, its solver slow to exit
    When the job is offered again
    And the coordinator cancels the job
    Then the later run waits without starting, having sent only its accept and its wait, and the earlier run is still in its cleanup
    When the earlier run's solver exits
    Then the later run says "stopped" with its own lease and never started
    And the worker holds nothing of the job any more

  Scenario: A later run whose session ends while it waits gives the job's task entry back to the earlier run
    Given a worker with a CPU slot whose first run of a job is ending, its solver slow to exit
    When the job is offered again
    And the later run's session ends
    Then the job's task entry names the earlier run again
    When the earlier run's solver exits
    Then the worker holds nothing of the job any more

  Scenario: A later run that has waited past its bound fails with retry and leaves the earlier run alone
    Given a worker with a CPU slot whose first run of a job is ending, its solver slow to exit
    And the worker waits at most 0.3 seconds for an earlier run
    When the job is offered again
    Then within 2 seconds the later run has failed with retry under its own lease without starting, and the earlier run still holds the job
    When the earlier run's solver exits
    Then the worker holds nothing of the job any more

  Scenario: A later run cancelled while it waits, then past its bound, says nothing that would free the device
    Given a worker with a CPU slot whose first run of a job is ending, its solver slow to exit
    And the worker waits at most 0.6 seconds for an earlier run
    When the job is offered again
    And the coordinator cancels the job
    Then within 2 seconds the later run has failed with retry under its own lease without starting, and the earlier run still holds the job
    And the later run never said "stopped"
    When the earlier run's solver exits
    Then the worker holds nothing of the job any more

  Scenario: A cancel that comes before a run's first step stops it before it touches anything
    Given a worker with a CPU slot and stand-ins for its slow parts
    When a job is offered and cancelled before its run's first step
    Then the run says "stopped" with its lease without fetching the input
    And the worker holds nothing of the job any more
