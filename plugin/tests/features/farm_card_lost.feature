Feature: An eGPU lost while a run has it open is stood down until a person re-enables it

  The user's decision (2026-12-30): an eGPU (a TinyGPU card) lost while a run has it open (a power cut, a
  brownout, the enclosure switched off, the card no longer answering) is stood down at once: no retry on that card,
  and only a person re-enables it (`agent configure --enable-device`), so the farm never makes an unattended cold
  start of a card that came back by itself. A run has the card open from the solver's line `emfdtd tinygpu: card
  open`, printed the moment its helper has accepted HELLO, before the engine's setup and a resume's restore, and
  gave it back cleanly only with its line `emfdtd tinygpu: card closed` (after its helper acknowledged QUIT and
  exited with status 0). After the open line, any end without the closed line is the card lost, and so is any end
  but 0 (finished), 75 (paused), 65 (checkpoint refused), 73 (no disk room), 77 (card guard, its own path) and 143
  (a SIGTERM answered): a failed exit, a signal, a solver that vanished. A solver from before those lines is judged
  by the first line only a stepping engine prints (its progress line, a checkpoint line, the wideband kernel line,
  a card guard warning) and its exit status alone. The solver's last lines only name the cause in the reason
  (docs/lessons.md 63). A solver bug on the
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

  Scenario: The worker's card lines are the solver's, word for word
    Then the worker's card-open and card-closed lines equal the solver's kCardOpenLine and kCardClosedLine

  # A solver from before the card lines: the first progress line counts as the open, and the exit status alone
  # decides.
  Scenario: A solver from before the card-open line loses the card after its first progress line
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose solver names no card lines
    When "alice" submits an eGPU job with checkpoints whose solver from before the card lines exits with 1 after a TinyGPU helper error at step 20
    Then within 15 seconds the job is paused at step 20, its reason naming "eGPU lost" and "--enable-device 746710de28030000"
    And the work folder's stand-down record names "lost or failed while a run had it open"

  # M1 of the 2026-12-30 review: a clean exit status does not prove the card was given back; only the closed line
  # does.
  Scenario: A run that finishes after the open but never says the card is closed stands the eGPU down and keeps its results
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job that finishes after the card opened, without the card-closed line
    Then the job finishes within 20 seconds, its results delivered
    And the work folder's stand-down record names "without the card-closed line"
    And the coordinator shows the eGPU of "mac" stood down as lost while open, saying how to re-enable it

  Scenario: A pause at the ceiling without the card-closed line is the card's loss, paused for its owner
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the eGPU with a ceiling of 0.03 minutes, with its own turn for the eGPU
    When "alice" submits an eGPU job with checkpoints that pauses at its ceiling after the card opened, without the card-closed line
    Then within 15 seconds the job is paused, its reason naming "eGPU lost" and "without the card-closed line"
    And the work folder's stand-down record names "without the card-closed line"

  Scenario Outline: A refusal after the open is a clean end only with the card-closed line
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job whose solver exits <code> right after the card-open line, <closed> the card-closed line
    Then within 15 seconds the job fails without a retry, its reason naming "exited with <code>" and "stub"
    And the eGPU's verdict is <verdict>

    Examples:
      | code | closed  | verdict                       |
      | 65   | with    | not stood down                |
      | 73   | with    | not stood down                |
      | 65   | without | stood down as lost while open |
      | 73   | without | stood down as lost while open |

  # M2 of the review: the worker's own stop (a dropped session) no longer stops reading the solver's output after
  # 5 s; the card-open line that comes while the solver stops is seen, and a card lost then is stood down.
  Scenario: A card-open line that comes after the session dropped is still seen, and the loss after it stands the eGPU down
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU and a grace of 12 seconds
    When "alice" submits an eGPU job whose solver ignores SIGTERM, says the card is open 7 seconds in, then exits with 1
    And the job is running
    And the session of "mac" drops and it reconnects
    Then within 20 seconds the work folder's stand-down record names "lost or failed while a run had it open"
    And the job's solver ran once

  # Only the lines read through the stop tell this one: a pause (75) whose card-closed line came after the
  # session dropped is a clean end; unread, the open is unknown and the closed line missing, a stand-down.
  Scenario: Card lines read through the stop make a pause with its card-closed line a clean end
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU and a grace of 12 seconds
    When "alice" submits an eGPU job whose solver ignores SIGTERM, says the card is open 7 seconds in, then pauses with the card-closed line
    And the job is running
    And the session of "mac" drops and it reconnects
    Then for 15 seconds the work folder has no stand-down record of the eGPU

  Scenario: A run cut short whose output was not read to the end counts as open: a dirty end stands the eGPU down
    Then a worker judging a cut-short eGPU run with no card line seen and its output unread to the end stands the eGPU down for exit 1 but not for 75

  # M3 of the review: the open journal. A worker that exits before judging a run that had the card open (a stop
  # that did not wait for a slow solver, a crash) stands the eGPU down at its next start.
  Scenario: The open journal names the eGPU while the card is open and is empty once the run ended cleanly
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits a long eGPU job that says the card is open
    Then within 10 seconds the open journal names the eGPU for the job
    And the job finishes within 30 seconds, its results delivered
    And the open journal is empty
    And the eGPU of "mac" is not stood down

  Scenario Outline: A worker that finds the open journal at its start stands the eGPU down
    Given a farm with a coordinator
    And a client "alice"
    And an open journal in the work folder of "mac" left while job "<job>" had the eGPU open, its solver <state>
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    Then the coordinator shows the eGPU of "mac" stood down naming "never judged" and "<state>"
    And the open journal is empty

    Examples:
      | job                              | state         |
      | 0123456789abcdef0123456789abcdef | gone          |
      | fedcba9876543210fedcba9876543210 | still running |

  Scenario: An eGPU behind a lock command is never offered
    Then a worker whose eGPU has a device_locks command sends it not ok in its hello and refuses it, saying why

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

  # The review's L5: the card lines are a capability the solver names on its --build-info (card_lines=open,closed).
  Scenario: A solver that names only the card-open line gets no eGPU work
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose solver names card_lines=open
    Then the worker's hello and heartbeats send the eGPU not ok and the Apple GPU ok

  Scenario: A solver from before the card lines fails before any progress line: not a loss
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose solver names no card lines
    When "alice" submits an eGPU job with checkpoints whose solver exits with 1 after a TinyGPU helper error at step 20, before any progress line
    Then within 15 seconds the job fails without a retry, its reason naming "the solver exited with 1" and "not answering"
    And the eGPU of "mac" is not stood down

  Scenario: A solver from before the card lines is judged by its exit status alone, its card lines unread
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose solver names no card lines
    When "alice" submits an eGPU job that finishes after the card opened, without the card-closed line
    Then the job finishes within 20 seconds, its results delivered
    And the eGPU of "mac" is not stood down

  # L2: a stand-down held in memory only (its write failed) keeps the journal's entry until it is written.
  Scenario: The open journal keeps an entry whose stand-down could not be written, until it is
    Then a worker whose stand-down write fails keeps the eGPU's journal entry at its start and drops it once the stand-down is written

  # L3: a corrupt open journal fails closed: moved aside, never overwritten, every eGPU kept out until a person
  # re-enables one.
  Scenario: A corrupt open journal at the worker's start keeps every eGPU out until a person re-enables one
    Given a farm with a coordinator
    And a client "alice"
    And an open journal in the work folder of "mac" that cannot be read
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    Then the coordinator shows the eGPU of "mac" stood down naming "cards_open.json" and "cannot be read"
    And the corrupt journal of "mac" was moved aside unchanged and the block marker is there
    When the eGPU is re-enabled as "agent configure --enable-device" does
    Then the eGPU of "mac" is offered again within 5 seconds

  Scenario: A corrupt open journal keeps an eGPU out by its uuid even when devices.json cannot be read
    Then a worker with a corrupt open journal and a corrupt devices.json keeps the eGPU uuid out, and a new open moves the journal aside instead of overwriting it

  # The 2026-12-31 review (HIGH): a helper whose close cannot turn bus mastering off (a card that has left the bus
  # reads PCI_COMMAND 0xffff) exits 71, so the solver prints no card-closed line; its own exit stays 0.
  Scenario: A helper whose close fails leaves no card-closed line: the results are delivered and the eGPU is stood down
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job that finishes after the card opened, its helper's close failing with bus mastering not confirmed off
    Then the job finishes within 20 seconds, its results delivered
    And the eGPU's verdict is stood down as lost while open
    And the work folder's stand-down record names "bus mastering NOT confirmed off"

  # The 2026-12-31 review (MEDIUM): a far-field run builds two engines in one process (apps/emfdtd/main.cpp: the
  # first solve, then the far-field solve), each opening the card and giving it back, so the card-open lines are
  # counted against the card-closed lines.
  Scenario Outline: A run with two engines is a clean end only when each card-open line has its card-closed line
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job with two engines that finishes, <closes>
    Then the job finishes within 20 seconds, its results delivered
    And the eGPU's verdict is <verdict>

    Examples:
      | closes                                          | verdict                       |
      | each engine saying the card is closed           | not stood down                |
      | the second engine not saying the card is closed | stood down as lost while open |

  Scenario: The card-open lines are counted against the card-closed lines, the open journal written at the first open only
    Then a worker judging two card-open lines and one card-closed line stands the eGPU down for exit 0, and not with two closed lines

  # The power page review (D2, 2026-12-31): the TinyGPU helper's R7 close marker means its close was not confirmed,
  # so the run is a lost card whatever its exit status and card lines (fail closed), with R7's advice; a card guard
  # STOP keeps its own path.
  Scenario: The TinyGPU helper's R7 close marker is a lost card with every card-closed line, or with no card-open line
    Then a worker judging the helper's R7 close marker stands the eGPU down for exit 0 with each card-closed line and with no card-open line, with R7's advice, and leaves a card guard STOP to its own path

  # The 2026-12-31 review (LOW): a journal nested too deeply for the parser, or with an entry that is not an object,
  # is a corrupt journal; a block marker that cannot be written fails the worker's start loudly.
  Scenario Outline: An open journal the worker cannot use is a corrupt journal: every eGPU is kept out
    Then a worker whose open journal <is> keeps the eGPU out naming "<why>"

    Examples:
      | is                                 | why            |
      | is nested 100000 levels deep       | cannot be read |
      | has an entry that is not an object | not an object  |

  Scenario: A corrupt open journal whose block marker cannot be written stops the worker's start
    Then a worker with a corrupt open journal whose block marker cannot be written fails to start, the journal put back unchanged

  Scenario: A corrupt open journal met at a card-open line while the block marker cannot be written leaves the run going
    Then a worker that meets a corrupt open journal at a card-open line while its block marker cannot be written keeps every eGPU out and the journal unchanged, without raising
