Feature: A job that reaches its time ceiling pauses at a checkpoint and can be resumed

  Background:
    Given a farm with a coordinator
    And a client "alice"
    And a client "bob"
    And a worker "w1" offering "stub gpu a"
    And the worker "w1" has a time limit of 0.04 minutes

  Scenario: A job at the time ceiling pauses instead of failing
    When "alice" submits a long job that writes checkpoints
    Then the job is paused with a checkpoint step
    And the reason says "(ceiling reached)" and how to resume it
    And the worker still holds the checkpoint folder

  Scenario: Resume continues from the checkpoint and the job finishes
    When "alice" submits a job that needs two runs
    And the job is paused with a checkpoint step
    And "alice" resumes it
    Then the job finishes
    And the summary says the run was resumed at the checkpoint step

  Scenario: A job whose estimate is over the ceiling is sent, pauses there and finishes when resumed
    Given the worker "w1" has a measured speed of 1 Mcells/s
    And the coordinator knows the ceiling of "w1" as 0.04 minutes
    When "alice" submits a job that needs two runs with an estimate of 60 minutes
    And the job is paused with a checkpoint step
    And "alice" resumes it
    Then the job finishes
    And the summary says the run was resumed at the checkpoint step

  Scenario: Only the owner may resume a paused job
    When "alice" submits a long job that writes checkpoints
    And the job is paused with a checkpoint step
    Then "bob" is refused when resuming it with "only the submitter"

  Scenario: Resume may shorten the ceiling but never raise it above the worker's own
    When "alice" submits a long job that writes checkpoints
    And the job is paused with a checkpoint step
    Then resuming it with a ceiling of 5 minutes is refused with "allows at most 0.04 minutes per run"

  Scenario: Restart drops the checkpoint and runs from step 0
    When "alice" submits a job that needs two runs
    And the job is paused with a checkpoint step
    And "alice" restarts it
    Then the coordinator has dropped the job's checkpoint

  Scenario: Cancelling a paused job removes its checkpoint from the worker
    When "alice" submits a long job that writes checkpoints
    And the job is paused with a checkpoint step
    And "alice" cancels it
    Then the worker no longer holds the checkpoint folder

  Scenario: A checkpoint the solver refuses makes the job start again from step 0
    When "alice" submits a job that needs two runs
    And the job is paused with a checkpoint step
    And the worker "w1" has no time limit
    And the checkpoint files on the worker are damaged
    And "alice" resumes it
    Then the job finishes
    And the summary does not say the run was resumed

  # The refusal discards the old checkpoint, and the job is offered fresh to the same worker. The discard used to
  # be sent after that offer, so it reached the worker during the fresh run, which then removed the folder of
  # its own pause (the worker applies a discard that comes during a run when the run ends).
  Scenario: The checkpoint of a fresh run after a refused resume survives the old checkpoint's discard
    When "alice" submits a job that needs two runs
    And the job is paused with a checkpoint step
    And the checkpoint files on the worker are damaged
    And "alice" resumes it
    Then the job is paused again with a checkpoint step, after a fresh run
    And the worker still holds the checkpoint folder
    When "alice" resumes it
    Then the job finishes
    And the summary says the run was resumed at the checkpoint step

  Scenario: A discard that came while a job's earlier run was ending does not apply to its next run
    Given a worker on which a run of a job is still ending
    When the coordinator's discard of that job's checkpoint arrives
    And a new offer of the same job starts on the worker
    Then no discard is pending for the job, so the new run's pause keeps its folder

  # The solver refuses a checkpoint with exit status 65 and an "emfdtd: checkpoint refused:" line (2026-12-29);
  # before, the worker read the word "checkpoint" in the last lines, which a disk refusal also has.
  Scenario: A failure after a resume that is not a refusal of the checkpoint fails the job with its reason
    When "alice" submits a job that needs two runs and fails on resume with a disk refusal
    And the job is paused with a checkpoint step
    And the worker "w1" has no time limit
    And "alice" resumes it
    Then the job fails saying "not enough free disk space"

  Scenario: A disk refusal that names a work folder called "checkpoint" is not a refused checkpoint
    Given the worker "w1" is replaced by "checkpoint-w2" with a time limit of 0.04 minutes
    When "alice" submits a job that needs two runs and fails on resume with a disk refusal naming its folder
    And the job is paused with a checkpoint step
    And the worker "checkpoint-w2" has no time limit
    And "alice" resumes it
    Then the job fails saying "not enough free disk space"

  # The solver's disk refusal is exit 73 with a marker line since 2026-12-29 (docs/cli-json.md, "disk"). Until the
  # farm acts on it (PR 2 of DISK-GATING-DESIGN.md), the worker treats it exactly as exit 1: the job fails with the
  # refusal's reason; it is not a refused checkpoint (no restart from step 0) nor an eGPU wedge (not held).
  Scenario: A disk refusal with exit 73 on a resume fails the job as exit 1 does
    When "alice" submits a job that needs two runs and is refused on resume with exit 73
    And the job is paused with a checkpoint step
    And the worker "w1" has no time limit
    And "alice" resumes it
    Then the job fails saying "not enough free disk space"
    And the worker no longer holds the checkpoint folder
    And the job was not started again from step 0

  # A device fault on a resume is exit 1 (2026-12-29): a failure like any other, so the job fails and its checkpoint
  # is dropped, as on develop; it is not a refusal, so the job is not started again from step 0 either. Keeping the
  # checkpoint for a later try needs a farm outcome that does not exist yet (DISK-GATING-DESIGN.md).
  Scenario: A device lost while a resume restores its state fails the job and drops its checkpoint
    When "alice" submits a job that needs two runs and loses its device on resume
    And the job is paused with a checkpoint step
    And the worker "w1" has no time limit
    And "alice" resumes it
    Then the job fails saying "VK_ERROR_DEVICE_LOST"
    And the worker no longer holds the checkpoint folder
    And the job was not started again from step 0

  Scenario: An older solver's refusal of a checkpoint still makes the job start again from step 0
    When "alice" submits a job that needs two runs on an older solver
    And the job is paused with a checkpoint step
    And the worker "w1" has no time limit
    And the checkpoint files on the worker are damaged
    And "alice" resumes it
    Then the job finishes
    And the summary does not say the run was resumed

  Scenario: The worker lists the checkpoints it holds and forgets them after the retention time
    When "alice" submits a long job that writes checkpoints
    And the job is paused with a checkpoint step
    Then the worker reports one held checkpoint for the job
    And the worker removes it when it is older than seven days

  Scenario: An old worker without checkpoint support keeps the old behavior
    Given the worker "w1" is replaced by one without checkpoint support
    When "alice" submits a long job that writes checkpoints
    Then the job fails saying "over the time limit"

  Scenario: A worker that stops politely pauses its job and resumes it when it is back
    Given the worker "w1" has no time limit
    When "alice" submits a job that runs for a few seconds and writes checkpoints
    And the job has written its first checkpoint
    And the worker "w1" stops politely
    Then the job waits for "w1" and says it holds the checkpoint
    When the worker "w1" connects again
    Then the job finishes
    And the summary says the run was resumed at the checkpoint step

  # 2026-12-06: two coordinator restarts (each right after a checkpoint) failed a READY coupon run with "worker
  # disconnected; gave up after 2 attempts" and dropped its checkpoint: the shutdown treated its own closing
  # connections as lost workers and charged the job an attempt each time
  Scenario: A job holding a checkpoint survives coordinator restarts and finishes
    Given the worker "w1" has no time limit
    When "alice" submits a job that runs for twenty seconds and writes checkpoints
    And the job has written its first checkpoint
    And the coordinator is restarted
    And the job is running again with a later checkpoint
    And the coordinator is restarted
    And the job is running again with a later checkpoint
    And the coordinator is restarted
    Then the job finishes
    And the summary says the run was resumed at the checkpoint step

  Scenario: A job whose worker was lost waits for it instead of starting elsewhere
    Given the worker "w1" has no time limit
    When "alice" submits a job that runs for a few seconds and writes checkpoints
    And the job has written its first checkpoint
    And the worker "w1" disappears
    And a worker "w2" offering "stub gpu a" connects
    Then the job stays waiting for "w1" while "w2" is idle
    When the worker "w1" connects again
    Then the job finishes
    And the summary says the run was resumed at the checkpoint step

  Scenario: After the waiting time the job starts from step 0 on any worker
    Given the worker "w1" has no time limit
    And the coordinator waits only 2 seconds for a worker's checkpoint
    When "alice" submits a job that runs for a few seconds and writes checkpoints
    And the job has written its first checkpoint
    And the worker "w1" disappears
    And a worker "w2" offering "stub gpu a" connects
    Then the job finishes on "w2"
    And the summary does not say the run was resumed
