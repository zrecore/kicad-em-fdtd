Feature: A dropped checkpoint's discard reaches its worker before the job's next offer
  Whenever the farm gives a job's checkpoint up, it tells the worker that holds it to delete it (a discard), and
  the job may be offered again at once, from step 0, to that same worker. A worker applies a discard that arrives
  during a run when that run ends, so a discard sent after the new offer deleted the checkpoint of the new run's
  own pause (found 2026-12-29). The coordinator therefore sends every queued discard before the offers of the
  same placement pass, whatever gave the checkpoint up. (A refused resume, exit 65, is covered end to end in
  farm_checkpoint.feature.)

  Scenario Outline: The worker is told to delete the old checkpoint before the job is offered to it again
    Given a coordinator with worker "w1" offering one GPU, and alice's job with a checkpoint on it
    When <trigger>
    Then the coordinator's next placement tells w1 to delete the job's checkpoint before it offers the job again from step 0

    Examples:
      | trigger                                                                         |
      | the job's hold on w1 runs out while bob's job has the GPU, and bob's job ends   |
      | w1 reconnects without the job's checkpoint                                      |
      | alice restarts the job after its pause at the ceiling                           |
