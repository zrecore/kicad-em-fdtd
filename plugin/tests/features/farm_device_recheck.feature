Feature: A GPU the pre-job check missed is checked again after a reconnect
  Before each job the worker lists its GPU live, inside the GPU's turn; a GPU it does not find is reported not
  ok in its heartbeats and the job goes back to the queue. A connect makes no Vulkan call (devices_for_hello),
  so the hello offers the recorded GPUs as they are, and the first job after a reconnect is that GPU's next live
  check. Only an eGPU inside its wait after a failed open, or stood down, is sent not ok in the hello.
  The worker sends a heartbeat saying not ok before it refuses the job, so the coordinator does not offer the
  missed GPU another job (or the same one again) at once; before 2026-12-29 the next offer came before the
  periodic heartbeat, and two refusals in a row failed a job after both its attempts.

  Scenario: A GPU missed once by the pre-job check, then present again, gets a job after a reconnect
    Given a farm with a coordinator
    And a client "alice"
    And a worker "w1" offering "stub gpu a"
    When the GPU of "w1" is not listed any more
    And "alice" submits a plain job
    Then within 10 seconds the coordinator shows the GPU of "w1" not ok
    When "alice" submits a plain job, which waits
    And the GPU of "w1" is listed again and "w1" reconnects without an agent restart
    Then the newest job finishes within 20 seconds

  Scenario: A GPU the pre-job check missed costs two queued jobs one attempt in all
    Given a farm with a coordinator
    And a client "alice"
    And a worker "w1" offering "stub gpu a", with its heartbeats 30 seconds apart
    When the GPU of "w1" is not listed any more
    And "alice" submits two plain jobs
    Then within 5 seconds one of the jobs has been offered to "w1" and refused
    And for 2 more seconds no job is failed and only one attempt was made in all
    And the coordinator shows the GPU of "w1" not ok
