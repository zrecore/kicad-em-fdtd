Feature: A job goes only to a worker with the host memory for it
  The solver's dry run says how much host (system) memory a job needs at its peak, per backend: the CPU, a GPU
  with unified memory, or a discrete GPU (whose memory Windows charges to the process). A worker says in its hello and every
  heartbeat how much RAM is available; a job fits when its need plus 0.5 GiB for the process is at most 90
  percent of that, less what the worker's running jobs will take until a report comes after their first step
  line (the peak is the setup, before stepping). A worker that did not say is not refused; a solve that did not
  say is counted at an assumed need (farm_resource_safety.feature, 2026-12-29)
  (out/host-mem-20261213: the PC once ran out of RAM on a job its GPU had room for).

  Scenario: A job that fits the worker's available RAM is offered
    Given a worker with a discrete GPU of 16 GiB and 20 GiB of RAM available
    When a job that needs 2 GiB of GPU memory and 10 GiB of host memory on a discrete GPU is submitted
    Then the job is offered to the GPU

  Scenario: A job that needs more host memory than the worker has waits and says why
    Given a worker with a discrete GPU of 16 GiB and 20 GiB of RAM available
    When a job that needs 2 GiB of GPU memory and 30 GiB of host memory on a discrete GPU is submitted
    Then the job is not offered and its reason names 30.5 GiB of host memory and 20.0 GiB available

  Scenario: A unified-memory GPU is judged by the unified figure, not the discrete one
    Given a worker with a unified GPU of 16 GiB and 20 GiB of RAM available
    When a job that needs 2 GiB of GPU memory and 30 GiB of host memory on a discrete GPU is submitted
    Then the job is offered to the GPU

  Scenario: A worker that does not report its RAM is not refused
    Given a worker with a discrete GPU of 16 GiB that reports no RAM
    When a job that needs 2 GiB of GPU memory and 30 GiB of host memory on a discrete GPU is submitted
    Then the job is offered to the GPU

  Scenario: A second job waits while the first one's memory is not yet in the worker's report
    Given a worker with two discrete GPUs of 16 GiB and 20 GiB of RAM available
    When two jobs that each need 2 GiB of GPU memory and 10 GiB of host memory on a discrete GPU are submitted
    Then only one job is offered and the other's reason names host memory

  Scenario: A job's reservation ends once a report after its first step shows its memory
    Given a worker with two discrete GPUs of 16 GiB and 20 GiB of RAM available
    When two jobs that each need 2 GiB of GPU memory and 10 GiB of host memory on a discrete GPU are submitted
    And the running job prints its first step line
    And the worker's heartbeat says 15 GiB of RAM is available
    Then the second job is offered too

  Scenario: A job that can pause at a checkpoint on a worker that writes them counts the checkpoint too
    Given a worker that writes checkpoints, with a discrete GPU of 16 GiB and 20 GiB of RAM available
    When a pausable job that needs 10 GiB of host memory and 8 GiB more while it writes a checkpoint is submitted
    Then the job is not offered and its reason names 18.5 GiB of host memory and 20.0 GiB available

  Scenario: A heartbeat with more RAM available lets a waiting job go
    Given a worker with a discrete GPU of 16 GiB and 20 GiB of RAM available
    When a job that needs 2 GiB of GPU memory and 30 GiB of host memory on a discrete GPU is submitted
    And the worker's heartbeat says 40 GiB of RAM is available
    Then the job is offered to the GPU
