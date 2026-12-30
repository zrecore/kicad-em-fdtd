Feature: The farm protects a machine from memory pressure
  The operating system says how pressed its memory is (macOS: normal, warn, critical; Windows: low or not; the
  farm reads it in hostmem.py). A worker reports the level in its hello and heartbeats, and again as soon as it
  changes. At warn the worker takes no new job and its running jobs go on; at critical a job that writes
  checkpoints saves one and pauses, held on that worker until its level is normal again, and any other job is
  stopped and queued again. `emfdtd-farm guard` runs a local command under the same rule (the user's decision,
  2026-12-22, after this Mac's WindowServer was killed while heavy jobs ran; docs/farm.md "Memory pressure").

  Scenario: A worker at warn takes no new job and says why
    Given a worker with a GPU and 20 GiB of RAM available at memory pressure warn
    When a job is submitted
    Then the job is not offered and its reason names memory pressure warn on box

  Scenario: The job goes as soon as the worker reports normal pressure
    Given a worker with a GPU and 20 GiB of RAM available at memory pressure warn
    When a job is submitted
    And the worker's heartbeat says memory pressure normal
    Then the job is offered to the GPU

  Scenario: A worker that reports no pressure level is judged by its RAM alone
    Given a worker with a GPU and 20 GiB of RAM available that reports no pressure level
    When a job is submitted
    Then the job is offered to the GPU

  Scenario: A job paused for memory is held on its worker, not counted as a failed attempt, and resumes there
    Given a worker with a GPU and 20 GiB of RAM available at memory pressure normal
    When a job is submitted
    And the job is running on the worker
    And the worker pauses it at step 5000 for memory pressure
    Then the job is queued, held on box, its attempts are 0 and its reason names memory pressure
    When the worker's heartbeat says memory pressure critical
    Then the job is not offered
    When the worker's heartbeat says memory pressure normal
    Then the job is offered to the GPU to resume from step 5000

  Scenario: The guard leaves a command alone at normal pressure
    Given the guard reads memory pressure normal with 8 GiB available
    When the guard runs a command that exits with 7
    Then the guard returns 7 and printed no stop

  Scenario: The guard refuses to start a command at warn
    Given the guard reads memory pressure warn with 8 GiB available
    When the guard is asked to start a command
    Then the guard returns 3 without starting it, naming memory pressure warn

  Scenario: The guard refuses to start a command that asks for more memory than is available
    Given the guard reads memory pressure normal with 3 GiB available
    When the guard is asked to start a command that needs 4 GiB
    Then the guard returns 3 without starting it, naming 3.0 GiB available

  Scenario: The guard warns at warn and lets the command finish
    Given the guard reads memory pressure normal with 8 GiB available
    When the guard runs a command that sleeps while the level goes to warn
    Then the command finishes on its own and the guard printed a warning

  Scenario: The guard stops a command at critical pressure
    Given the guard reads memory pressure normal with 8 GiB available
    When the guard runs a command that sleeps while the level goes to critical
    Then the command was stopped by SIGTERM and the guard returns 76

  Scenario: A waiting guard starts the command once the level is normal again
    Given the guard reads memory pressure warn with 8 GiB available
    When a waiting guard is asked to start a command and the level goes to normal
    Then the guard returns 0 after starting it

  Scenario Outline: Parallel jobs are sized from the available memory
    Given the guard reads memory pressure normal with <avail> GiB available
    Then <jobs> jobs of 1.5 GiB fit with 2 GiB kept back and at most 8

    Examples:
      | avail | jobs |
      | 20    | 8    |
      | 10    | 5    |
      | 3     | 1    |

  Scenario: At critical a worker asks its checkpointing solver to stop and kills the other
    Given a worker running job A, which writes checkpoints, and job B, which does not
    When the worker's memory watch reports critical
    Then job A's stop file is written and the job will be reported paused for memory
    And job B's solver is killed and the job will be reported for a retry, naming memory pressure

  Scenario: Warn changes nothing on the worker but tells the coordinator at once
    Given a worker running job A, which writes checkpoints, and job B, which does not
    When the worker's memory watch reports warn
    Then no stop file is written, no solver is killed, and a heartbeat went out at once

  Scenario: A job stopped at critical without a checkpoint is queued again without costing an attempt
    Given a worker with a GPU and 20 GiB of RAM available at memory pressure normal
    When a job is submitted
    And the worker stops it twice for memory pressure without a checkpoint
    Then the job is queued, not failed, and its attempts are 0

  Scenario: A held job keeps its checkpoint while its worker is online and under pressure
    Given a worker with a GPU and 20 GiB of RAM available at memory pressure normal
    When a job is submitted
    And the job is running on the worker
    And the worker pauses it at step 5000 for memory pressure
    And the worker's heartbeat says memory pressure critical
    And the hold time passes while the worker keeps reporting critical
    Then the job is queued, held on box, its attempts are 0 and its reason names memory pressure
    When the worker's heartbeat says memory pressure normal
    Then the job is offered to the GPU to resume from step 5000

  Scenario: A coordinator restart after more than the hold time of pressure keeps the hold for the hold time
    Given a worker with a GPU and 20 GiB of RAM available at memory pressure normal
    When a job is submitted
    And the job is running on the worker
    And the worker pauses it at step 5000 for memory pressure
    And the worker's heartbeat says memory pressure critical
    And the hold time passes while the worker keeps reporting critical
    And the coordinator restarts and its first check runs before the worker reconnects
    Then the job is still held on box with its checkpoint at step 5000 just before the hold time passes again
    When the worker comes back at memory pressure normal with its checkpoint at step 5000
    Then the job is offered to the GPU to resume from step 5000

  Scenario: A memory event that carries several levels at once reports its highest level, once if it lasts
    Given the guard reads memory pressure critical with 8 GiB available
    When the macOS memory event arrives with the flags of warn and critical together
    Then the watch reports critical

  Scenario: A short critical that has ended before its event is handled is still acted on, then cleared
    Given the guard reads memory pressure normal with 8 GiB available
    When the macOS memory event arrives with the flags of warn and critical together
    Then the watch reports critical, then normal

  Scenario: A stopped watch passes nothing on, and a late event for its source does nothing
    Given a watch whose macOS source was armed and then stopped
    When a late event for that source arrives after a garbage collection
    Then the watch reports nothing

  Scenario: On macOS a level change whose event never arrives is passed on by the read behind the events
    Given a watch that last passed on normal
    When the level becomes critical with no event and the backstop reads it twice
    And the level becomes normal with no event and the backstop reads it
    Then the watch reports critical, then normal

  Scenario: A started macOS watch runs the read behind its events by itself
    Given a macOS watch started at memory pressure normal, reading the level every 0.05 s
    When the level becomes critical with no event
    Then the started watch reports critical within 2 s

  Scenario: The read behind the events does not repeat a level an event already passed on
    Given a watch that last passed on normal
    When the macOS memory event for warn arrives while the level is warn
    And the backstop reads the level
    Then the watch reports warn

  Scenario: No memory-pressure source is armed while EMFDTD_MEMORY_PRESSURE fixes the level
    Given this machine reports memory pressure normal
    When a watch is started
    Then it says the level is fixed and no source was armed

  Scenario: A worker whose normal event never arrives answers the next critical again
    Given a worker running job A, which writes checkpoints, and job B, which does not
    When the worker's memory watch reports critical
    And the worker's next heartbeat reads memory pressure normal
    And job A's stop file is removed
    And the worker's memory watch reports critical
    Then job A's stop file is written and the job will be reported paused for memory

  Scenario: A worker whose critical event never arrives acts on it at its next heartbeat
    Given a worker running job A, which writes checkpoints, and job B, which does not
    When the worker's next heartbeat reads memory pressure critical
    Then job A's stop file is written and the job will be reported paused for memory
    And job B's solver is killed and the job will be reported for a retry, naming memory pressure

  Scenario: A checkpointing solver that does not leave in time is killed and its job queued again, not cancelled
    Given a worker running job A, which writes checkpoints, and job B, which does not
    When the worker's memory watch reports critical
    And job A's solver has not left when its time is up
    Then job A's solver is killed and the job will be reported for a retry for memory

  Scenario: A solver that starts while the worker is at critical is stopped at once
    Given a worker running job A, which writes checkpoints, and job B, which does not
    When the worker's memory watch reports critical
    And job C's solver starts
    Then job C's solver is killed and the job will be reported for a retry for memory

  Scenario: The farm's lock refuses at warn before it asks for the turn
    Given this machine reports memory pressure warn
    When "lock cpu:mac --label x -- prog" is run
    Then it returns 3 without asking the coordinator for the turn

  Scenario: A job stopped for memory three times fails with a reason instead of going round for ever
    Given a worker with a GPU and 20 GiB of RAM available at memory pressure normal
    When a job is submitted
    And the worker stops it 3 times for memory pressure without a checkpoint
    Then the job failed and its reason says it was stopped 3 times at critical memory pressure on box

  Scenario: A dry run or a task stopped at critical is queued again, not left running
    Given a worker running job A, which writes checkpoints, and job B, which does not
    When the worker's memory watch reports critical
    Then every solver path reports job B's kill as a retry for memory
