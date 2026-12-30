Feature: A GPU the pre-job check missed is checked again after a reconnect
  Before each job the worker lists its GPU live, inside the GPU's turn; a GPU it does not find is reported not
  ok in its heartbeats and the job goes back to the queue. A connect makes no Vulkan call (devices_for_hello),
  so the hello offers the recorded GPUs as they are, and the first job after a reconnect is that GPU's next live
  check. Only an eGPU inside its wait after a failed open, or stood down, is sent not ok in the hello.
  (The job the missed GPU was offered to may fail: a second offer can come before the heartbeat that says not
  ok; that is today's behavior and not what this checks.)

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
