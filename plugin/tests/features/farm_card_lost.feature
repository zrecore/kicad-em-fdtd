Feature: An eGPU lost while a run has it open is stood down until a person re-enables it

  The user's decision (2026-12-30): an eGPU (a TinyGPU card) lost while a run has it open (a power cut, a
  brownout, the enclosure switched off, the card no longer answering) is stood down at once: no retry on that card,
  and only a person re-enables it (`agent configure --enable-device`), so the farm never makes an unattended cold
  start of a card that came back by itself. A run has the card open from the solver's line `emfdtd tinygpu: card
  open`, printed the moment its helper has accepted HELLO, before the engine's setup and a resume's restore; a
  solver from before that line is judged by the first line only a stepping engine prints (its progress line, a
  checkpoint line, the wideband kernel line, a card guard warning), which most scenarios here use. After that,
  any end but 0 (finished), 75 (paused), 65 (checkpoint refused), 73 (no disk room), 77 (card guard, its own path)
  and 143 (a SIGTERM answered, the card closed) counts as the card lost: a failed exit, a signal, a solver that
  vanished. The solver's last lines only name the cause in the reason (docs/lessons.md 63). A solver bug on the
  eGPU stands the card down too: fail closed, a person re-enables it. Before the card opened, today's failed-open
  path (the 15-minute wait, the stand-down after two) is unchanged. Everything runs the stub solver; no card is
  opened.

  Scenario Outline: A run that ends after the card opened stands the eGPU down and pauses the job at its checkpoint
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job with checkpoints whose solver <how> at step 20, after the card opened
    Then within 15 seconds the job is paused at step 20, its reason naming "eGPU lost" and "--enable-device 746710de28030000"
    And the job's reason names "<cause>"
    And the coordinator shows the eGPU of "mac" stood down as lost while open, saying how to re-enable it
    And the work folder's stand-down record names "lost or failed while a run had it open"
    And the job's solver ran once
    And a wait on the job with farm_wait.py ends with status 3

    Examples:
      | how                                              | cause                      |
      | exits with 1 after a TinyGPU helper error         | the eGPU is not answering  |
      | is killed by SIGKILL                              | signal 9                   |
      | exits with 1 after the card has left the bus      | has left the bus           |
      | exits with 3 after config reads of all ones       | reads 0xffff               |

  Scenario: The paused job waits for its owner after the re-enable, then resumes on the eGPU
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job with checkpoints whose solver exits with 1 after a TinyGPU helper error at step 20, after the card opened
    Then within 15 seconds the job is paused at step 20, its reason naming "eGPU lost" and "--enable-device 746710de28030000"
    And for 2 seconds the eGPU of "mac" stays out of the farm
    When the eGPU is re-enabled as "agent configure --enable-device" does
    Then for 2 seconds the job stays paused and its solver is not started again
    And the eGPU of "mac" is offered again within 5 seconds
    When "alice" resumes the job
    Then while the resumed run goes on, the job's checkpoint carries no lost mark
    And the job finishes within 20 seconds, resumed at step 20

  Scenario: The stand-down survives an agent restart
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job with checkpoints whose solver exits with 1 after a TinyGPU helper error at step 20, after the card opened
    Then within 15 seconds the job is paused at step 20, its reason naming "eGPU lost" and "--enable-device 746710de28030000"
    And a worker started again on the same folder sends the eGPU not ok, stood down as lost, in its hello and its first heartbeat

  # The job with no checkpoint: requeued on another device, never on the stood-down card; a job that fits no other
  # device (pinned to that card) fails without a retry.
  Scenario: A job with no checkpoint pinned to the lost eGPU fails without a retry
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job without checkpoints whose solver exits with 1 after a TinyGPU helper error at step 20, after the card opened
    Then within 15 seconds the job fails without a retry, its reason naming "eGPU lost" and "no other device"
    And the coordinator shows the eGPU of "mac" stood down as lost while open, saying how to re-enable it
    And the job's solver ran once

  Scenario: The scheduler requeues a lost card's job with no checkpoint elsewhere, never on that card
    Given a scheduler whose job without a checkpoint runs on the eGPU of worker "mac", which also has GPU A
    When the worker reports that the job lost its eGPU, with a retry
    Then the scheduler has the job queued with its reason naming "eGPU lost"
    And its next offer is for GPU A of "mac"
    And a second job is not offered to the eGPU before the worker's next heartbeat
    And when the eGPU is ok again and GPU A is busy, the job is not offered to the eGPU
    And the job keeps the lost card on its avoid list across a coordinator restart

  Scenario: The scheduler fails a lost card's job that no other device fits
    Given a scheduler whose job without a checkpoint, pinned to the eGPU, runs on the eGPU of worker "mac", which also has GPU A
    When the worker reports that the job lost its eGPU, with a retry
    Then the scheduler has the job failed without a retry, its reason naming "no other device"

  # Before the card opened, the failed-open path is unchanged: a failure with no wedge words fails the job and leaves
  # the eGPU in the farm (the wedge words' 15-minute wait and stand-down after two are farm_tinygpu.feature's).
  Scenario: A failure before the card opened does not stand the eGPU down
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job with checkpoints whose solver exits with 1 after a TinyGPU helper error at step 20, before any progress line
    Then within 15 seconds the job fails without a retry, its reason naming "the solver exited with 1" and "not answering"
    And the eGPU of "mac" is not stood down

  # With the card-open line, a loss during the engine's setup (no progress line yet) is a lost card too: it never
  # falls back to the failed-open path.
  Scenario: A loss right after the card-open line, before any progress line, stands the eGPU down
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job whose solver says the card is open, then exits with 1 after a TinyGPU helper error before any progress line
    Then within 15 seconds the job fails without a retry, its reason naming "eGPU lost" and "no other device"
    And the coordinator shows the eGPU of "mac" stood down as lost while open, saying how to re-enable it
    And the job's solver ran once

  Scenario: The worker's card-open line is the solver's, word for word
    Then the worker's card-open line equals the solver's kCardOpenLine

  Scenario: A Vulkan GPU's failure after the solve started is a plain failure, as before
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits a GPU A job with checkpoints whose solver exits with 1 after a TinyGPU helper error at step 20, after the card opened
    Then within 15 seconds the job fails without a retry, its reason naming "the solver exited with 1" and "not answering"
    And GPU A of "mac" is ok and nothing is stood down

  Scenario Outline: A clean end after the card opened does not stand the eGPU down
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the eGPU with a ceiling of 0.03 minutes, with its own turn for the eGPU
    When "alice" submits an eGPU job with checkpoints that <ends> after the card opened
    Then within 15 seconds the job has <state>
    And the eGPU of "mac" is not stood down

    Examples:
      | ends                           | state                       |
      | finishes                       | finished                    |
      | pauses at its ceiling          | paused at its ceiling       |

  # The worker's report can be lost: its agent restarts, or its session drops, right after the loss. The stand-down
  # and the job's checkpoint mark are written before any message, so the restarted or reconnected worker's hello
  # keeps the eGPU out and turns the coordinator's hold for the checkpoint into the same pause.
  Scenario Outline: A loss whose report never reached the coordinator still leaves the job paused, not resumed
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    And the reports of "mac" after a card loss never reach the coordinator
    When "alice" submits an eGPU job with checkpoints whose solver exits with 1 after a TinyGPU helper error at step 20, after the card opened
    And the work folder's stand-down record names "lost or failed while a run had it open" within 10 seconds
    And <what>
    Then within 15 seconds the job is paused at step 20, its reason naming "eGPU lost" and "--enable-device 746710de28030000"
    When the eGPU is re-enabled as "agent configure --enable-device" does
    Then for 2 seconds the job stays paused and its solver is not started again

    Examples:
      | what                                                          |
      | the agent of "mac" is restarted on the same work folder       |
      | the session of "mac" drops and it reconnects                  |

  Scenario: A loss with no checkpoint whose report never reached the coordinator is never offered to the stood-down eGPU
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    And the reports of "mac" after a card loss never reach the coordinator
    When "alice" submits an eGPU job without checkpoints whose solver exits with 1 after a TinyGPU helper error at step 20, after the card opened
    And the work folder's stand-down record names "lost or failed while a run had it open" within 10 seconds
    And the agent of "mac" is restarted on the same work folder
    Then for 3 seconds the job is not running and its solver is not started again

  # A run cut short by the worker itself (its session ended) is judged once its solver has exited: a solver that
  # could not answer the SIGTERM cleanly (no checkpoint, a failed exit) on a card it had open stands the card down.
  Scenario: A run whose session ended stands the eGPU down when its solver then ends dirty
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job with checkpoints whose solver answers a SIGTERM with exit 1, after the card opened
    And the job is running with the card open
    And the session of "mac" drops and it reconnects
    Then within 10 seconds the work folder's stand-down record names "lost or failed while a run had it open"
    And the coordinator shows the eGPU of "mac" stood down as lost while open, saying how to re-enable it

  # 143 is the solver's clean answer to a SIGTERM (its helper closed the card): not a loss.
  Scenario: A run whose session ended does not stand the eGPU down when its solver answers the SIGTERM with 143
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job with checkpoints whose solver answers a SIGTERM with exit 143, after the card opened
    And the job is running with the card open
    And the session of "mac" drops and it reconnects
    Then for 4 seconds the work folder has no stand-down record of the eGPU

  # A card guard STOP stood the card down with its own advice (enclosure OFF, check the power plug); a session that
  # drops before its solver exits 77 gets the solver killed after the grace, and that kill is not a lost card.
  Scenario: A card guard stop whose solver is killed after a dropped session keeps the guard's stand-down
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job with progress lines whose card guard stops it at step 10 and whose solver then takes 30 seconds to exit
    And the work folder's stand-down record names "card guard STOP" within 10 seconds
    And the session of "mac" drops and it reconnects
    Then for 4 seconds the work folder's stand-down record names "card guard STOP" and not "lost or failed while a run had it open"

  Scenario: A lost card's mark on the job's checkpoint survives a later checkpoint line
    Then a job folder whose checkpoint carries a lost card's mark keeps it when the worker records a later checkpoint

  Scenario: A loss's reason keeps the re-enable command and the resume command within 300 characters
    Then a loss with a long helper line, paused at step 123456 on a worker named "mac-mini-2018x", keeps "--enable-device 746710de28030000" and "emfdtd-farm resume" in its reason
