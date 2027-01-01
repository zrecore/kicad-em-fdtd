Feature: A Vulkan GPU whose uuid changed after a restart is recorded again under its new uuid
  Some Vulkan drivers give a GPU another uuid at every boot (measured 2027-01-01: KosmicKrisp on an Apple GPU
  reported three different uuids after three reboots). The worker offers its recorded devices by uuid, so such a
  GPU looked unplugged: every job offered to it failed at once with "the GPU is not present any more" until a
  person recorded it again by hand (docs/farm.md, "A Vulkan GPU whose uuid changed").
  Now the pre-job check, which lists the GPUs live inside the GPU's turn, looks for a recorded Vulkan GPU that is
  missing among the current devices: exactly one usable Vulkan device with the same name, driver text and kind,
  whose uuid no recorded device has, is the same GPU. The worker then records it under the new uuid (devices.json,
  its speed history, its own lock command and the agent settings that named the old uuid), refuses that one job
  with a retry, and, once nothing runs on it, connects again so its hello offers the new uuid. No match, or more
  than one, is refused as before, naming the look-alikes and the fix by hand. An eGPU (TinyGPU) is never
  recorded again this way: its uuid comes from its hardware identity, so a missing eGPU stays missing.
  Every uuid here is synthetic; no card is opened.

  Scenario: A GPU whose uuid changed gets the next job under its new uuid
    Given a farm with a coordinator
    And a client "alice"
    And a worker "w1" offering the stub GPU A by its uuid prefix
    When the stub lists GPU A under a new uuid, as after a restart
    And "alice" submits a plain job
    Then the job finishes within 20 seconds on the new uuid
    And the coordinator shows GPU A of "w1" under the new uuid only
    And the recorded devices of "w1" name the new uuid and not the old one
    And the worker's log says GPU A changed uuid after a restart and was recorded again

  Scenario: After a restart, a job held for its checkpoint follows the GPU to its new uuid
    Given a farm with a coordinator
    And a client "alice"
    And a worker "w1" offering the stub GPU A by its uuid prefix
    When "alice" submits a job that runs for a few seconds and writes checkpoints
    And the job has written its first checkpoint
    And the worker "w1" stops politely
    And the stub lists GPU A under a new uuid, as after a restart
    And the worker "w1" starts again on the same folder
    Then the checkpointed job finishes within 30 seconds on the new uuid, resumed at its checkpoint step

  Scenario: A job paused for its owner on the old uuid is resumed on the new uuid
    Given a farm with a coordinator
    And a client "alice"
    And a worker "w1" offering the stub GPU A by its uuid prefix, with a time limit of 0.04 minutes
    When "alice" submits a job that needs two runs
    And the job is paused at a checkpoint
    And the stub lists GPU A under a new uuid, as after a restart
    And "alice" submits a plain job
    Then the job finishes within 20 seconds on the new uuid
    And the coordinator keeps the paused job's checkpoint on the new uuid
    When "alice" resumes the paused job
    Then the checkpointed job finishes within 30 seconds on the new uuid, resumed at its checkpoint step

  Scenario: The new record keeps the GPU's speed history, its own lock and the agent settings that named it
    Given a worker folder that records the stub GPUs A and B, with a speed history for GPU A
    And a job folder holding a checkpoint written on GPU A
    And an agent configuration offering GPU A by its uuid prefix and GPU B by its name, with its own turn for GPU A
    When the stub lists GPU A under a new uuid, as after a restart
    And the worker checks GPU A before a job
    Then the check refuses the job, saying GPU A was recorded again under the new uuid
    And the recorded devices name the new uuid for GPU A and keep GPU B
    And the speed history of GPU A is under the new uuid only
    And the agent configuration offers the new uuid prefix and GPU B by its name, with its own turn for the new uuid
    And the job's checkpoint record names the new uuid
    And the worker offers GPU A under the new uuid when it next connects
    When the worker checks the old uuid again
    Then the check refuses it without listing the GPUs again

  Scenario: Two devices that look like the missing GPU: nothing is recorded again, and both are named
    Given a worker folder that records the stub GPUs A and B, with a speed history for GPU A
    When the stub lists two devices that look like GPU A, under two new uuids
    And the worker checks GPU A before a job
    Then the check refuses the job as not present, naming both new uuids and the fix by hand
    And nothing was recorded again

  Scenario Outline: A device that differs in <what> is not taken for the missing GPU
    Given a worker folder that records the stub GPUs A and B, with a speed history for GPU A
    When the stub lists GPU A under a new uuid with <change>
    And the worker checks GPU A before a job
    Then the check refuses the job as not present, naming the fix by hand
    And nothing was recorded again

    Examples:
      | what        | change                           |
      | its name    | the name "Stub GPU C"            |
      | its driver  | the driver "Stub 2.0"            |
      | its kind    | an integrated kind               |
      | its backend | the TinyGPU backend              |

  Scenario: A missing eGPU is never recorded again, even with one device that looks like it
    Given a worker folder that records the stub eGPU beside GPU A
    When the stub lists the eGPU under a new uuid with the same name and driver
    And the worker checks the eGPU before a job
    Then the check refuses the job as not present
    And nothing was recorded again for the eGPU

  Scenario: A device already recorded under its own uuid is not taken for the missing GPU
    Given a worker folder that records the stub GPUs A and B, with a speed history for GPU A
    When the stub lists GPU A under the uuid of a recorded GPU with GPU A's name
    And the worker checks GPU A before a job
    Then the check refuses the job as not present, naming the fix by hand
    And nothing was recorded again

  Scenario Outline: The worker connects again for the new uuid only once nothing runs on it
    Given a worker folder that records the stub GPUs A and B, with a speed history for GPU A
    When the stub lists GPU A under a new uuid, as after a restart
    And the worker checks GPU A before a job
    And <what> is still going on at a heartbeat
    Then the worker keeps its session
    When nothing runs any more at the next heartbeat
    Then the worker ends its session once, to connect again

    Examples:
      | what                  |
      | another job's solve   |
      | a run's cleanup       |
