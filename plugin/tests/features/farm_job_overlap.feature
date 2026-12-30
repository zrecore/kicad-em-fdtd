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

  # The wait above (and the take-over guard behind it) means a later run never starts while an earlier one is
  # ending; this scenario starts the later run directly, past both, to check the cleanup's own rule.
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
    When the earlier run's task is cancelled again, as at the end of the next session
    Then the earlier run is still in its cleanup and still holds the job
    When the earlier run's solver exits
    Then the worker holds nothing of the job any more

  Scenario: A later run that has waited past its bound fails with retry and leaves the earlier run alone
    Given a worker with a CPU slot whose first run of a job is ending, its solver slow to exit
    And the worker waits at most 0.3 seconds for an earlier run
    When the job is offered again
    Then within 4 seconds the later run has failed with retry under its own lease without starting, and the earlier run still holds the job
    When the earlier run's solver exits
    Then the worker holds nothing of the job any more

  Scenario: A later run cancelled while it waits, then past its bound, says nothing that would free the device
    Given a worker with a CPU slot whose first run of a job is ending, its solver slow to exit
    And the worker waits at most 2.0 seconds for an earlier run
    When the job is offered again
    And the coordinator cancels the job
    Then within 4 seconds the later run has failed with retry under its own lease without starting, and the earlier run still holds the job
    And the later run never said "stopped"
    When the earlier run's solver exits
    Then the worker holds nothing of the job any more

  Scenario: A cancel that comes before a run's first step stops it before it touches anything
    Given a worker with a CPU slot and stand-ins for its slow parts
    When a job is offered and cancelled before its run's first step
    Then the run says "stopped" with its lease without fetching the input
    And the worker holds nothing of the job any more

  Scenario: A later run that was waiting when the worker began to stop does not start
    Given a worker with a CPU slot whose first run of a job is ending, its solver slow to exit
    When the job is offered again
    And the worker begins to stop
    And the earlier run's solver exits
    Then the later run ended without starting, with a retry under its own lease
    And the worker holds nothing of the job any more

  # A run's cleanup is cancelled a second time while it waits for its solver: two quick session ends, two
  # coordinator restarts (docs/lessons.md 41), or a later run that handed the job's task entry back.
  Scenario: A second session end while the earlier run's cleanup waits does not let the next run start beside its solver
    Given a worker with a CPU slot whose first run of a job is ending, its solver slow to exit
    When the earlier run's task is cancelled again, as at the end of the next session
    And the job is offered again
    Then the later run waits without starting, having sent only its accept and its wait, and the earlier run is still in its cleanup
    When the earlier run's solver exits, and the later run reaches its solve
    And the coordinator cancels the job
    Then within 5 seconds the later run has ended
    And the worker holds nothing of the job any more

  Scenario: A second session end while a run's cleanup waits still lets that cleanup finish
    Given a worker with a CPU slot whose first run of a job is ending, its solver slow to exit
    When the earlier run's task is cancelled again, as at the end of the next session
    Then the earlier run is still in its cleanup and still holds the job
    When the earlier run's solver exits
    Then the worker holds nothing of the job any more

  Scenario: A cancel that reaches a run during its cleanup does not stop the next run of the job later
    Given a worker with an eGPU whose first run of a job is ending within its session, its solver slow to exit
    And the worker's checkpoint grace is 0.3 seconds
    When the coordinator cancels the job
    And the earlier run's solver exits
    And the job is offered again
    Then the later run reaches its solve and is still solving 1 second later

  # A solver that outlives SIGKILL (stuck in the kernel, as on a wedged card: docs/hazards.md H1) keeps its job
  # and its folder held, and keeps its device out, until it exits.
  Scenario: A job offered again while its earlier run's solver outlives SIGKILL waits for it, then fails with retry
    Given killed solvers get 0.2 seconds to exit
    And a worker with a CPU slot whose first run of a job is ending, its solver slow to exit
    And the worker waits at most 1.0 seconds for an earlier run
    When the job is offered again
    Then within 4 seconds the later run has failed with retry under its own lease without starting, and the earlier run's solver and folder are still the job's
    When the earlier run's solver exits
    Then the worker holds nothing of the job any more

  Scenario: A GPU whose solver outlives SIGKILL after its session ended is reported not ok and refuses another job until the solver exits
    Given killed solvers get 0.2 seconds to exit
    And a worker with a GPU whose first run of a job is ending, its solver slow to exit
    When the earlier run's cleanup gives up on its solver
    Then the GPU is reported not ok, and the earlier run's solver and folder are still the job's
    And a hello now sends the GPU not ok
    When another job is offered for a GPU
    Then that job is refused with retry before it starts, naming the process that would not exit, after a heartbeat saying the device is not ok
    When the earlier run's solver exits
    Then the worker holds nothing of the job any more
    And the GPU is reported ok again

  Scenario: A GPU whose solver outlives SIGKILL within its session is reported not ok and refuses another job until the solver exits
    Given killed solvers get 0.2 seconds to exit
    And a worker with a GPU whose first run of a job is ending within its session, its solver slow to exit
    When the earlier run's cleanup gives up on its solver
    Then the GPU is reported not ok, and the earlier run's solver and folder are still the job's
    And a hello now sends the GPU not ok
    When another job is offered for a GPU
    Then that job is refused with retry before it starts, naming the process that would not exit, after a heartbeat saying the device is not ok
    When the earlier run's solver exits
    Then the worker holds nothing of the job any more
    And the GPU is reported ok again

  Scenario: An eGPU whose solver outlives SIGKILL after its session ended is stood down until a person re-enables it, the reason naming the process
    Given killed solvers get 0.2 seconds to exit
    And a worker with an eGPU whose first run of a job is ending, its solver slow to exit
    When the earlier run's cleanup gives up on its solver
    Then the eGPU is stood down, the reason naming the solver's process
    And the eGPU is reported not ok, and the earlier run's solver and folder are still the job's
    When another job is offered for an eGPU
    Then that job is refused with retry before it starts, naming the process that would not exit, after a heartbeat saying the device is not ok
    When the earlier run's solver exits
    Then the worker holds nothing of the job any more
    And the eGPU is still stood down

  Scenario: An eGPU whose solver outlives SIGKILL within its session is stood down until a person re-enables it, the reason naming the process
    Given killed solvers get 0.2 seconds to exit
    And a worker with an eGPU whose first run of a job is ending within its session, its solver slow to exit
    When the earlier run's cleanup gives up on its solver
    Then the eGPU is stood down, the reason naming the solver's process
    And the eGPU is reported not ok, and the earlier run's solver and folder are still the job's
    When the earlier run's solver exits
    Then the worker holds nothing of the job any more
    And the eGPU is still stood down

  # The take-over guard also covers leftovers that no path should leave.
  Scenario: A job still held by a run that has ended counts as not free
    Given a worker with a CPU slot and stand-ins for its slow parts
    And the job is held by a run that has already ended
    When the job is offered again
    Then within 4 seconds the later run has failed with retry under its own lease without starting

  Scenario: A process of the job left alive with nobody holding it counts as an earlier run not ended
    Given a worker with a CPU slot and stand-ins for its slow parts
    And a live process of the job is left with nobody holding it
    And the worker waits at most 0.5 seconds for an earlier run
    When the job is offered again
    Then within 4 seconds the later run has failed with retry under its own lease without starting

  Scenario: A gentle stop's kill timer that fires while a later run waits stops the earlier run, not the later one
    Given a worker with an eGPU whose first run of a job is ending within its session, its solver slow to exit
    And the worker's checkpoint grace is 0.3 seconds
    When the coordinator cancels the job
    And the job is offered again
    Then 1 second later the later run is still waiting and the earlier run is still in its cleanup
    When the earlier run's solver exits, and the later run reaches its solve
    And the coordinator cancels the job
    Then within 5 seconds the later run has ended
    And the worker holds nothing of the job any more

  Scenario: A cancel of a job whose solver outlives SIGKILL says "stopped" only once the solver has exited
    Given killed solvers get 0.2 seconds to exit
    And a worker with a GPU whose first run of a job is ending within its session, its solver slow to exit
    When the coordinator cancels the job
    And the earlier run's cleanup gives up on its solver
    Then the earlier run has not said "stopped"
    When the earlier run's solver exits
    Then the earlier run says "stopped" with its own lease
    And the worker holds nothing of the job any more

  Scenario: A GPU whose stuck solver exits while the worker is stopping stays out
    Given killed solvers get 0.2 seconds to exit
    And a worker with a GPU whose first run of a job is ending, its solver slow to exit
    When the earlier run's cleanup gives up on its solver
    And the worker begins to stop
    And the earlier run's solver exits
    Then the worker holds nothing of the job any more
    And the GPU is still out

  # The reap window (the review of PR #32): a session's end cancels a run, whose cleanup then waits up to 10 s (plus
  # an eGPU's grace) for its solver to exit before that process is declared stuck. A reconnect inside that wait
  # must not offer the device as ok: the coordinator places jobs right after a hello. Nor may the heartbeats that
  # follow. Once the cleanup is over, the device is offered again.
  Scenario Outline: A reconnect while a dropped run's cleanup still waits for its solver sends that run's device not ok until the cleanup ends
    Given a worker with <what> whose first run of a job is ending, its solver slow to exit
    Then a hello now sends the <name> not ok
    And a heartbeat now sends the <name> not ok
    When the earlier run's solver exits
    Then the worker holds nothing of the job any more
    And the <name> is reported ok again
    And a hello now offers the <name> as ok

    Examples:
      | what    | name |
      | a GPU   | GPU  |
      | an eGPU | eGPU |

  # The run's cleanup starts only once its solve has unwound, and procs.pump holds the cancel until the solver's
  # output closes: an eGPU solver given SIGTERM is still writing its checkpoint and closing the card, seconds
  # after the session ended. The device is kept out from the session's end, not from the cleanup's start (the
  # review of 1c024da: a hello 1 s after the end said ok).
  Scenario Outline: A reconnect while a dropped run's solve is still unwinding sends that run's device not ok
    Given a worker with <what> whose run's solve takes 2 seconds to unwind after a cancel
    When the session ends as the worker ends it
    Then a hello while the solve unwinds sends the <name> not ok
    When the run has ended
    Then the <name> is reported ok again
    And a hello now offers the <name> as ok

    Examples:
      | what    | name |
      | a GPU   | GPU  |
      | an eGPU | eGPU |
