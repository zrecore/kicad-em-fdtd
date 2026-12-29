Feature: The farm bounds what peers and jobs can make it hold: members, memory, disk, processes, threads
  The 2026-12-28 resource audit (out/resource-audit-20261228/REPORT.md, part C: 1.4, 2.3, 3.3, 3.4, 4.1, 4.3,
  4.4, 5.1, 5.2). Each rule is checked against the code path a peer or a job reaches; sizes are kept small so
  the scenarios run in seconds, and the limits are lowered for them where the real ones are large.

  # 1.4: a task job's source archive (and a client's outputs archive) is a stream of members from a peer
  Scenario: A source archive of folders alone is refused at the member limit
    Given the member limit of an archive is 50
    When a source archive of 60 empty folders is unpacked
    Then the unpacking is refused with "more than this worker allows"

  Scenario: A source archive whose extended header is huge is refused before it is read into memory
    When a source archive with a 48 MiB extended header is unpacked
    Then the unpacking is refused with "header"
    And the unpacking held less than 8 MiB of memory at its peak

  Scenario: The members of an archive are not kept while it is unpacked
    Given the member limit of an archive is 100000
    When a source archive of 4000 empty folders is unpacked
    Then tarfile kept at most 1 member at a time

  # 2.3: placement of a solve that came without a memory estimate
  Scenario: A solve without an estimate waits on a worker with less RAM than the assumed need
    Given a worker with one GPU and 1 GiB of RAM available
    When a solve without an estimate is submitted
    Then the job is not offered and its reason says "no memory estimate: counted as 2.0 GiB"

  Scenario: A solve without an estimate runs on a worker with room for the assumed need
    Given a worker with one GPU and 20 GiB of RAM available
    When a solve without an estimate is submitted
    Then the job is offered

  Scenario: A second solve without an estimate waits while the first one sets up
    Given a worker with two GPUs and 3 GiB of RAM available
    When two solves without an estimate are submitted
    Then one job is offered and the other's reason says "host memory"

  Scenario: A worker that does not report its RAM still takes a solve without an estimate
    Given a worker with one GPU that reports no RAM
    When a solve without an estimate is submitted
    Then the job is offered

  Scenario: A dry run without an estimate is not held by the assumed need
    Given a worker with a CPU slot and 1 GiB of RAM available
    When a dry run is submitted
    Then the job is offered

  # 3.3: free disk space before receiving a file, the coordinator's store, the agent's log
  Scenario: A file larger than the free space less the floor is refused before a byte is written
    Given the receiving disk has 3 GiB free
    When a file of 1.5 GiB is announced
    Then the file is refused with "free disk space" and no part file is left

  Scenario: A file that fits above the floor is received
    Given the receiving disk has 30 GiB free
    When a file of 1 KiB is sent
    Then the file is received whole

  Scenario: The coordinator refuses a job whose input and results would pass its store cap
    Given a farm whose coordinator keeps at most 1 MiB of job files, all of them taken
    And a client "alice"
    When "alice" submits a job
    Then the submission is refused with "job store"

  Scenario: The coordinator takes a job its store has room for
    Given a farm whose coordinator keeps at most 2048 MiB of job files, 1 MiB of them taken
    And a client "alice"
    When "alice" submits a job
    Then the submission is accepted

  Scenario: The agent's log is rotated by size while the worker writes it
    Given a worker log of 11 MiB open for appending
    When the worker checks its log
    Then the log is empty and the previous one holds the 11 MiB
    And a line written afterwards starts the log

  Scenario: A log under the size is left alone
    Given a worker log of 1 MiB open for appending
    When the worker checks its log
    Then the log still holds its 1 MiB

  Scenario: The doctor's work folder figure counts the input limit the worker was given
    Given an agent configured with an input limit of 1024 MB
    And the farm folder's disk has 5 GiB free
    When the work folder is checked
    Then the work folder check fails and names 5.25 needed

  Scenario: The coordinator measures its job store off its event loop, leaving files still arriving out
    Given a farm with a coordinator
    And a client "alice"
    And the job store holds 1 MiB of results and a 1 MiB input still arriving
    When "alice" submits a job
    Then the store was measured off the event loop as 1 MiB

  Scenario: The doctor warns when the farm folder's disk is low, without blocking a start
    Given the farm folder's disk has 1 GiB free
    When the farm folder's disk is checked
    Then the check fails, does not block a start, and names 1.0 GiB free

  # 3.4: the worker's own disk (its per-job disk gating is split out: wip/farm-disk-gating)
  Scenario: The coordinator's disk going low while a job runs does not cost the job its results
    Given a farm with a coordinator
    And a client "alice"
    And a worker "w1" offering "stub gpu a"
    When "alice" submits a job that runs for two seconds
    And the coordinator's job store disk has 1 GiB free once the job runs
    Then the job finishes

  Scenario: The coordinator refuses a job its disk has no room for
    Given a farm with a coordinator
    And a client "alice"
    And the coordinator's job store disk has 1 GiB free
    When "alice" submits a job
    Then the submission is refused with "free disk space on the coordinator"

  Scenario: An old build tree is removed, the one in use and a recent one are kept
    Given a worker with build trees "old" and "busy" last used 30 days ago and "recent" used today
    And the build "busy" is in use
    When the worker sweeps its folders
    Then the build tree "old" is gone and "busy" and "recent" are kept

  # 4.1: agent stop signals a listed solver only when it is the process the worker started
  Scenario: agent stop leaves a listed pid alone when its start time is not the recorded one
    Given an agent whose status lists a solver with its real start time and one with another start time
    When the agent is stopped
    Then the solver with the real start time is gone and the other process is still running
    And the stop names the other pid as not stopped, with why
    And the status file no longer lists the other pid, which is proven another process

  Scenario: A listed solver whose start time cannot be read is named, and the stop succeeds
    Given an agent whose status lists a solver whose start time cannot be read
    When "agent stop" is run
    Then it exits 0 and prints "was not stopped: its start time could not be read" for that pid

  Scenario: agent stop leaves a hand-run worker's solver alone while its own agent runs
    Given an agent of our own running, and a status file last written by a worker started by hand with its live solver
    When the agent is stopped
    Then the hand-run worker's solver is still running and the status file is unchanged

  Scenario: A discard that comes while a job's run is ending still removes its kept folder
    Given a worker with a CPU slot whose job's solve writes a checkpoint and is told to discard it as it pauses
    When the job's run ends
    Then the job's folder is gone

  Scenario: agent stop with no agent leaves a worker started by hand and its solver alone
    Given a worker started by hand whose status lists its live solver with its real start time
    When the agent is stopped
    Then the solver is still running and the status file is unchanged

  # 4.3: lock --hold keeps the turn until stdin closes, without keeping what stdin sends
  Scenario: A held lock drains stdin in pieces
    Given a farm with a coordinator
    And a client "alice"
    When "alice" holds the lock "cpu:box" while 64 MiB arrive on stdin
    Then the hold ends when stdin closes, having held less than 8 MiB of memory at its peak

  # 4.4: one identity cannot take every connection or every place in the lock queue
  Scenario: A peer over its connection cap is refused with the reason
    Given a farm whose coordinator allows 2 connections per device
    And a client "alice"
    When "alice" keeps 2 connections open
    Then a status request from "alice" is refused with "connections open"
    And a status request from "alice" works once those connections close

  Scenario: A device's lock requests do not count against its connection cap
    Given a farm whose coordinator allows 1 connections per device
    And a client "alice"
    When "alice" holds the lock "cpu:box"
    Then a status request from "alice" works

  Scenario: A peer over its lock queue cap is refused with the reason
    Given a farm whose coordinator allows 1 lock request per device
    And a client "alice"
    When "alice" holds the lock "cpu:box"
    Then another lock request from "alice" is refused with "lock requests"
    And that refusal names its cap and the policy.json setting that raises it

  # 5.1: a CPU job behind a CPU queue never asks for more threads than the queue granted
  Scenario: The CPU queue's launcher lowers --threads to the cores granted
    When the launcher runs a command with --threads 8 inside a grant of 2 cores
    Then the command gets --threads 2

  Scenario: Without a grant the launcher passes --threads on unchanged
    When the launcher runs a command with --threads 8 and no grant
    Then the command gets --threads 8

  # 5.2: the worker's file work (unpacking, packing) has a pool of its own
  Scenario: The worker's file work never runs on more than two threads at once
    When a worker is given 8 pieces of file work at once
    Then at most 2 of them ran at the same time

  # a device fault on a resume (a lost GPU, a TinyGPU helper that would not open) exits 1 with its own words: the
  # worker passes it on to its eGPU wedge check, and only exit 65 with the marker line is a refused checkpoint
  Scenario Outline: The worker reads a resume's ending by its status and marker line
    When a resumed run ends with status <code> and the last line "<line>"
    Then the worker reads it as <verdict>

    Examples:
      | code | line                                                                  | verdict                |
      | 1    | emfdtd: TinyGPU helper: No interface for NV                           | not a refusal          |
      | 1    | emfdtd: vkQueueSubmit: VK_ERROR_DEVICE_LOST in /w/checkpoint/run      | not a refusal          |
      | 65   | emfdtd: checkpoint refused: no checkpoint can be resumed in /w: other | a refused checkpoint   |
      | 1    | emfdtd: no checkpoint can be resumed in /w: ckpt.a is damaged         | a refused checkpoint   |

  # the settings a submitted job may not set: the worker's machine, not the job, decides them
  Scenario: A job may not switch the host memory check off
    When a job with the setting host_memory_check "warn" is validated
    Then it is refused with "host_memory_check"

  Scenario: A job may not set the CPU threads of the worker
    When a job with the setting cpu_threads "64" is validated
    Then it is refused with "cpu_threads"

  Scenario: A job may not switch the disk space check off
    When a job with the setting disk_space_check "off" is validated
    Then it is refused with "disk_space_check"

  Scenario: A job may not change the free space the worker keeps on its disk
    When a job with the setting disk_free_margin_mb "0" is validated
    Then it is refused with "disk_free_margin_mb"
