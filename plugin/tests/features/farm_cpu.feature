Feature: A worker may offer its CPU as one more slot; CPU jobs and GPU jobs never cross

  # Routing: one predicate (the job asks for the CPU <-> the device is the CPU slot), everywhere devices are walked.

  Scenario: A CPU job goes only to a CPU slot
    Given a scheduler with a worker "mac" offering one GPU and a CPU slot
    When "client:alice" submits a CPU job and its input arrives
    And offers are made
    Then the job runs on the CPU slot of "mac"

  Scenario: A GPU job never goes to a CPU slot, even when the CPU slot is the only idle device
    Given a scheduler with a worker "mac" offering one GPU and a CPU slot
    When "client:alice" submits 2 GPU jobs and their inputs arrive
    And offers are made
    Then 1 job runs on the GPU of "mac" and 1 job is queued
    And the CPU slot of "mac" is idle

  Scenario: A pin by worker name does not cross backends
    Given a scheduler with a worker "mac" offering one GPU and a CPU slot
    When "client:alice" submits 2 GPU jobs pinned to "mac" and their inputs arrive
    And "client:alice" submits a CPU job pinned to "mac" and its input arrives
    And offers are made
    Then 1 job runs on the GPU of "mac" and 1 job is queued
    And the CPU job runs on the CPU slot of "mac"

  Scenario: A CPU job waits with a clear reason when no worker offers a CPU slot
    Given a scheduler with a worker "win" offering one GPU and no CPU slot
    When "client:alice" submits a CPU job and its input arrives
    And offers are made
    Then the job is queued with a reason saying "no online worker offers a CPU slot"

  Scenario: A dry-run job never goes to a GPU
    Given a scheduler with a worker "win" offering one GPU and no CPU slot
    When "client:alice" submits a dry-run job and its input arrives
    And offers are made
    Then the job is queued with a reason saying "no online worker offers a CPU slot"

  Scenario: An unmeasured CPU slot is not judged at a GPU's speed
    Given a scheduler with a worker "mac" offering a GPU at 1000 Mcells/s and a CPU slot never measured
    And "mac" allows jobs of at most 10 minutes
    When "client:alice" submits a CPU job of 1e12 cell-steps and its input arrives
    And offers are made
    Then the job runs on the CPU slot of "mac"

  Scenario: An unmeasured GPU is not judged at a CPU slot's speed
    Given a scheduler with a worker "mac" offering only a CPU slot at 1 Mcells/s
    And the worker "pc" offers a GPU never measured
    And "pc" allows jobs of at most 10 minutes
    When "client:alice" submits a GPU job of 1e11 cell-steps and its input arrives
    And offers are made
    Then the job runs on the GPU of "pc"

  Scenario: A GPU gate's time cap does not shorten the CPU slot's ceiling
    Given a scheduler with a worker "mac" offering a GPU at 1000 Mcells/s and a CPU slot at 10 Mcells/s
    And "mac" allows GPU jobs of at most 10 minutes and CPU jobs of at most 120
    When "client:alice" submits a CPU job of 3e10 cell-steps and its input arrives
    And offers are made
    Then the job runs on the CPU slot of "mac"

  Scenario: The coordinator keeps a CPU slot and drops a malformed device id
    Then the coordinator's device cleaning keeps the uuid "cpu" with its queue allowance and drops "cpux"

  Scenario: The CPU slot is guarded by the farm lock cpu:WORKER, never by the worker's plain GPU gate
    Then the gate for the CPU slot of "win-egpu" is the farm lock "cpu:win-egpu" even with a plain gate for "win-egpu"
    And a gate keyed "win-egpu:cpu" wins for the CPU slot and never guards a GPU

  # The job record and the command line

  Scenario: A CPU job's command line asks for the CPU and names no GPU
    Then a CPU job's command line has --cpu, the project folder and the checkpoint flags, and no --gpu or --device

  Scenario: A dry-run job's command line is a CPU dry run with a worker-chosen edges file
    Then a dry-run job's command line has --cpu --dry-run --json, the edges file inside the job folder, and no checkpoint, --gpu or --device

  Scenario: A GPU job's record and command line are what they were before CPU jobs existed
    Then the spec submit builds for a GPU job, the spec a worker gets and the command line equal the recorded ones

  Scenario: Inconsistent CPU job records are refused
    Then a dry run without the CPU, edges without a dry run, field data with a dry run and a GPU job on the CPU slot are refused

  Scenario: submit --cpu and --dry-run build the job record
    Then submit with --cpu marks the job for the CPU, --dry-run implies it, and --mesh-edges needs --dry-run

  # End to end, with a coordinator, a worker and the stub solver

  Scenario: A CPU job never uses the GPU lock command, and is queued on the CPU's own lock command
    Given a farm with a coordinator
    And a client "alice"
    And a worker "box" with a GPU lock command and a CPU slot with its own lock command
    When "alice" submits a CPU job
    Then the job finishes on the CPU slot
    And the GPU lock command was never used and the CPU lock command wrapped the solve once

  Scenario: A worker that takes its GPU turn from the coordinator runs a CPU job under the farm lock cpu:WORKER
    Given a farm with a coordinator
    And a client "alice"
    And the coordinator holds the turn for the worker "box"
    And a worker "box" that relies on the coordinator's turn and offers a CPU slot
    When "alice" submits a CPU job
    Then the job finishes on the CPU slot
    And the GPU gate's hold command never ran and the farm lock "cpu:box" was held for the job

  Scenario: Waiting in the machine's CPU queue does not count against the job's ceiling
    Given a farm with a coordinator
    And a client "alice"
    And a worker "box" with a 0.04 minute ceiling whose CPU lock command waits 4 seconds
    When "alice" submits a CPU job
    Then the job finishes on the CPU slot

  Scenario: A CPU queue command that fails before the solver starts is named in the job's reason
    Given a farm with a coordinator
    And a client "alice"
    And a worker "box" whose CPU lock command prints "no such slot" and exits with 4
    When "alice" submits a CPU job
    Then the job fails saying the CPU queue command exited with 4 before the solver started, with "no such slot"

  Scenario: A CPU job pauses at the ceiling and resumes on the CPU slot
    Given a farm with a coordinator
    And a client "alice"
    And a worker "box" with a 0.04 minute ceiling and a CPU slot
    When "alice" submits a CPU job that needs two runs
    Then the job is paused at a checkpoint on the CPU slot
    When "alice" resumes it
    Then the job finishes on the CPU slot
    And the summary says the CPU run was resumed at the checkpoint step

  Scenario: A worker runs a GPU job and a CPU job at the same time and its status file lists both
    Given a farm with a coordinator
    And a client "alice"
    And a worker "box" offering one GPU and a CPU slot
    When "alice" submits a slow GPU job and a slow CPU job
    Then both jobs run at the same time on "box", one on the GPU and one on the CPU slot
    And the worker's status file lists both jobs with their devices

  Scenario: A dry-run job returns the solver's JSON, even one long line, its notes and the edges file
    Given a farm with a coordinator
    And a client "alice"
    And a worker "box" offering one GPU and a CPU slot
    When "alice" submits a dry-run job with mesh edges whose JSON is one line of 300 kB
    Then the job finishes on the CPU slot
    And the results hold dry_run.json, run.log with the notes and mesh.edges

  Scenario: A worker that stops politely during a CPU job is not offered it back, and it resumes on the CPU slot
    Given a farm with a coordinator
    And a client "alice"
    And a worker "box" offering one GPU and a CPU slot
    When "alice" submits a CPU job that runs for a few seconds and writes checkpoints
    And the job has written its first checkpoint
    And the worker "box" stops politely
    Then the job waits for "box" with its checkpoint and its attempts unchanged
    When the worker "box" connects again with its CPU slot
    Then the job finishes on the CPU slot
    And the summary says the CPU run was resumed at the checkpoint step

  Scenario: An old worker that offers no CPU slot is never offered a CPU job or a dry run
    Given a farm with a coordinator
    And a client "alice"
    And a worker "old" offering one GPU and no CPU slot
    When "alice" submits a CPU job
    And "alice" submits a dry-run job with mesh edges
    Then both jobs stay queued saying "no online worker offers a CPU slot" and "old" ran nothing

  Scenario: A stopping worker says its CPU slot is out too, so a paused CPU job is not offered back to it
    Then a worker with a CPU slot marks the GPU and the CPU slot unavailable when it stops

  # The worker's settings

  Scenario: The agent's settings carry the CPU slot and the agent window keeps it when it saves
    Then the agent accepts cpu_slot with a cpu_lock_command, refuses a cpu_lock_command without cpu_slot, and leaves both out when the slot is off
    And the agent window's settings round-trip cpu_slot and cpu_lock_command

  Scenario: The owner's CPU thread count goes with the CPU slot, reaches the solver as --threads, and survives a window save
    Then the agent accepts cpu_threads 3 with the CPU slot, drops it for auto, and refuses 0, "3", true or a count without the slot
    And a CPU job's command line ends with --threads 3 when cpu_threads is 3, and has no --threads when it is unset or on a GPU
    And the agent window's settings round-trip cpu_threads
