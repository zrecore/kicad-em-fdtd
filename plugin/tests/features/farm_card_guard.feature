Feature: A card guard STOP pauses the job and stands its eGPU down until a person re-enables it

  The solver's card guard (docs/tinygpu.md, "Card guard") watches an eGPU's power and temperature and stops a run
  that looks dangerous: it writes a checkpoint, prints a marker line `emfdtd card-guard: rule=R<n> ...` on stderr
  and exits 77. A refusal before the card opened (no data for the card, no sensor switch) is the same marker with
  before_open=1. The worker takes that as a guarded stop, never as a failure to retry: the job pauses at its
  checkpoint and waits for a person (`emfdtd-farm resume`), and the device is stood down as after a second
  failed open, until `agent configure --enable-device`. A report that is not exactly that (exit 77 with no marker,
  a marker with another exit status) is treated as a STOP too: fail closed. Everything here runs the stub solver;
  no card is opened.

  Scenario: A STOP with its checkpoint pauses the job, names the rule and stands the eGPU down
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job whose card guard stops it with R2 at step 20
    Then within 15 seconds the job is paused at step 20, its reason naming "rule=R2" and "--enable-device 746710de28030000"
    And the coordinator shows the eGPU of "mac" stood down by the card guard, saying how to re-enable it
    And the work folder's stand-down record names the card guard and rule R2
    And the job's solver ran once
    And a wait on the job with farm_wait.py ends with status 3
    And the queue text shows the job paused by the card guard
    And asking for the job's results says it is paused, with the reason
    When the eGPU is re-enabled as "agent configure --enable-device" does
    Then for 2 seconds the job stays paused and its solver is not started again
    When "alice" resumes the job
    Then the job finishes within 20 seconds, resumed at step 20

  Scenario: The eGPU is stood down as soon as the marker line appears, before the solver has exited
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job whose card guard stops it with R1 at step 10 and whose solver then takes 5 seconds to exit
    Then within 4 seconds the work folder's stand-down record names the card guard, while the solver is still running
    And a worker started again on the same folder sends the eGPU not ok in its hello and its first heartbeat
    And within 15 seconds the job is paused at step 10, its reason naming "rule=R1" and "--enable-device 746710de28030000"

  # The worker's report can be lost: its agent restarts, or the session drops, between the marker and the report.
  # The coordinator then only sees a lost worker and holds the job for its checkpoint; the job's checkpoint carries
  # the card guard's mark, so the restarted worker's hello turns that hold into the guard's pause.
  # Either the worker's early report reaches the coordinator (it then pauses the job when the worker is lost), or
  # it does not and the hello's checkpoint mark is the backstop.
  Scenario Outline: An agent restarted between the STOP marker and the worker's report leaves the job paused, not resumed
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    And the early card guard reports of "mac" <fate>
    When "alice" submits an eGPU job whose card guard stops it with R1 at step 10 and whose solver then takes 5 seconds to exit
    And the work folder's stand-down record names the card guard within 4 seconds
    And the agent of "mac" is restarted on the same work folder before the solver exits
    Then within 15 seconds the job is paused at step 10, its reason naming "card guard" and "rule=R1"
    When the eGPU is re-enabled as "agent configure --enable-device" does
    Then for 2 seconds the job stays paused and its solver is not started again

    Examples:
      | fate                          |
      | reach the coordinator         |
      | never reach the coordinator   |

  # Without the early report the worker's own report decides: its "guard" pause, and its failure without a retry.
  Scenario: A STOP whose early report never reached the coordinator is still paused by the worker's report
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    And the early card guard reports of "mac" never reach the coordinator
    When "alice" submits an eGPU job whose card guard stops it with R2 at step 20
    Then within 15 seconds the job is paused at step 20, its reason naming "rule=R2" and "--enable-device 746710de28030000"
    When the eGPU is re-enabled as "agent configure --enable-device" does
    Then for 2 seconds the job stays paused and its solver is not started again

  Scenario: An R0 refusal whose early report never reached the coordinator fails the job without a retry
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    And the early card guard reports of "mac" never reach the coordinator
    When "alice" submits an eGPU job whose card guard refuses it with R0 before the card opens
    Then within 15 seconds the job fails without a retry, its reason naming "R0" and "data/card_guard.json"
    And the job's solver ran once

  # The worker tells the coordinator about the STOP as soon as the marker appears (a progress line with the
  # guard's reason, under the job's lease), and the coordinator keeps it on the job: a worker that is lost
  # afterwards (switched off, crashed) then never sends the job back to the queue or holds it for a return.
  Scenario Outline: A worker lost after the STOP marker leaves the job paused by the card guard at once
    Given a farm with a coordinator
    And the coordinator holds a lost worker's job for its checkpoint for <hold> seconds
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job whose card guard stops it with R1 at step 10 and whose solver then takes 5 seconds to exit
    And the work folder's stand-down record names the card guard within 4 seconds
    And the coordinator has heard of the card guard's stop
    And the worker "mac" is lost for good
    Then within 5 seconds the job is paused at step 10, its reason naming "card guard" and "rule=R1"
    And the job's solver ran once

    Examples:
      | hold |
      | 3600 |
      | 0    |

  Scenario: A worker lost after a STOP with no checkpoint fails the job without a retry
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job with no checkpoint whose card guard stops it with R2 at step 10 and whose solver then takes 5 seconds to exit
    And the work folder's stand-down record names the card guard within 4 seconds
    And the coordinator has heard of the card guard's stop
    And the worker "mac" is lost for good
    Then within 5 seconds the job fails without a retry, its reason naming "card guard" and "no checkpoint"
    And the job's solver ran once

  Scenario: A checkpoint line after the STOP marker keeps the card guard's mark on the job's checkpoint
    Then a job folder whose checkpoint carries the card guard's mark keeps it when the worker records a later checkpoint

  Scenario: A card guard pause's reason keeps the re-enable command, the resume command and the whole marker
    Then a STOP with a full-length marker, paused at step 999999 on a worker named "mbp-intel-egpu", keeps the marker, "--enable-device 746710de2803aaaa" and "emfdtd-farm resume" in its reason

  Scenario: A card guard warning is not a stop
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job whose card guard warns with R2 at step 5 and which then finishes
    Then the job finishes within 15 seconds on the eGPU
    And the eGPU of "mac" is not stood down

  # On a GB20x card whose GSP stays running at exit the TinyGPU helper prints its own R7 marker at the close when it
  # could not confirm the shared data page stopped or bus mastering off (tinygpu_helper/power_page.py close_alarm),
  # and that fails the card's close: the helper exits 71, so emfdtd prints no card-closed line (emfdtd itself still
  # exits 0 for a finished run). The 2026-12-31 review (D2): the worker judges the run a lost card, with R7's advice
  # in the stand-down record and the job's reason instead of the lost card's; the job pauses at its checkpoint (so
  # its results are not delivered). A closed line after the marker should not happen any more; it changes nothing.
  Scenario Outline: The TinyGPU helper's close marker stands the eGPU down with R7's advice and pauses the job at its checkpoint
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job with checkpoints that finishes after the card opened, its TinyGPU helper's close printing the close marker for close <code> <times> times, <closed>
    Then within 15 seconds the job is paused at step 30, its reason naming "card guard STOP R7 at the close" and "--enable-device 746710de28030000"
    And the job's reason names "switch the enclosure OFF"
    And the coordinator shows the eGPU of "mac" stood down by the card guard, saying how to re-enable it
    And the work folder's stand-down record names "switch the enclosure OFF"
    And the work folder's stand-down record names "emfdtd card-guard: rule=R7 close=<code>"
    And the job's solver ran once

    Examples:
      | code | times | closed                                     |
      | 1    | 1     | with no card-closed line                   |
      | 3    | 1     | with no card-closed line                   |
      | 1    | 2     | with no card-closed line                   |
      | 1    | 1     | and then the card-closed line all the same |

  # With no checkpoint to pause at, a finished run with the marker is not delivered either: the job fails with a
  # retry on another device, never that card; pinned to the eGPU, nothing else fits, so it fails (Scheduler).
  Scenario: The TinyGPU helper's close marker after a finished run with no checkpoint fails the job pinned to that eGPU, its results not delivered
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job without checkpoints that finishes after the card opened, its TinyGPU helper's close printing the close marker for close 1 1 times, with no card-closed line
    Then within 15 seconds the job fails without a retry, its reason naming "card guard STOP R7 at the close" and "no other device"
    And the work folder's stand-down record names "switch the enclosure OFF"
    And the job's solver ran once

  # The second review (finding 2): a far-field run builds a second engine; once the first engine's close failed
  # emfdtd refuses to open the card again in that process and exits 1. The worker still stands the eGPU down with
  # R7's reason (the marker came first) and pauses the job.
  Scenario: A two-engine run whose first engine's close prints the close marker is refused its second open and stands the eGPU down with R7's advice
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits a two-engine eGPU job with checkpoints whose first engine's TinyGPU helper close prints the close marker for close 1, with no card-closed line
    Then within 15 seconds the job is paused at step 30, its reason naming "card guard STOP R7 at the close" and "--enable-device 746710de28030000"
    And the job's reason names "exit 1"
    And the work folder's stand-down record names "switch the enclosure OFF"
    And the job's solver ran once

  Scenario: The worker's close rule is the TinyGPU helper's
    Then the worker's GUARD_CLOSE_RULE equals the helper's power_page.CLOSE_RULE

  # The second review of 2026-12-31 (finding 3): the worker keeps the most serious close marker by its number, which
  # holds only while the helper ranks its close's parts in number order.
  Scenario: The helper ranks its close's parts in number order, and the worker keeps the most serious marker
    Then the helper's power_page.CLOSE_SEVERITY lists its close codes in rising number order
    And a worker fed close markers 1, 3, 2 keeps close 3
    And a worker fed a well-formed close marker for close 3 longer than 500 characters, then close 1, keeps close 3

  Scenario Outline: Only a well-formed R7 marker with a close field is the helper's close marker
    Then the line "<line>" <is> the TinyGPU helper's close marker

    Examples:
      | line                                         | is     |
      | emfdtd card-guard: rule=R7 close=1           | is     |
      | emfdtd card-guard: rule=R7 close=3           | is     |
      | emfdtd card-guard: rule=R7 degc_x10=881      | is not |
      | emfdtd card-guard: rule=R2 close=1           | is not |
      | emfdtd card-guard: rule=R7 close=one         | is not |
      | emfdtd card-guard-warning: rule=R7 close=1   | is not |

  Scenario Outline: A card guard report that is not well formed is treated as a STOP
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job that stops at step 20 with exit <code> and <marker>
    Then within 15 seconds the job is paused at step 20, its reason naming "malformed" and "--enable-device 746710de28030000"
    And the coordinator shows the eGPU of "mac" stood down by the card guard, saying how to re-enable it
    And the job's solver ran once

    Examples:
      | code | marker                       |
      | 77   | no marker line               |
      | 77   | a marker with no rule number |
      | 1    | the STOP marker for R2       |
      | 0    | the STOP marker for R2       |

  # A paused job needs a checkpoint on its worker (a resume asks for one, and a worker's hello without it fails
  # the job), so a stop with nothing to pause at fails the job instead, never with a retry.
  Scenario Outline: A stop with no checkpoint to pause at fails the job without a retry
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job whose first checkpoint cannot be written and that stops at step 20 with exit 77 and <marker>
    Then within 15 seconds the job fails without a retry, its reason naming "<named>" and "--enable-device 746710de28030000"
    And the coordinator shows the eGPU of "mac" stood down by the card guard, saying how to re-enable it
    And the job's solver ran once

    Examples:
      | marker                 | named     |
      | the STOP marker for R2 | rule=R2   |
      | no marker line         | malformed |

  Scenario: An R0 refusal before the card opened fails a fresh job without a retry and stands the eGPU down with its cause
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU
    When "alice" submits an eGPU job whose card guard refuses it with R0 before the card opens
    Then within 15 seconds the job fails without a retry, its reason naming "R0" and "data/card_guard.json"
    And the coordinator shows the eGPU of "mac" stood down by the card guard, saying how to re-enable it
    And the work folder's stand-down record names "data/card_guard.json"
    And the job's solver ran once

  Scenario: An R0 refusal on a resume keeps the earlier checkpoint and pauses the job there
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the eGPU with a ceiling of 0.04 minutes, with its own turn for the eGPU
    When "alice" submits a two-run eGPU job whose card guard refuses its resume with R0 before the card opens
    And the job pauses at its ceiling
    And "alice" resumes the job
    Then within 15 seconds the job is paused at its ceiling's step, its reason naming "R0" and "--enable-device 746710de28030000"
    And the coordinator shows the eGPU of "mac" stood down by the card guard, saying how to re-enable it

  Scenario: A pinned solver without the card guard's exit status keeps the eGPU out of the farm
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose solver names exits 65,73,75
    Then the worker's hello and heartbeats send the eGPU not ok and the Apple GPU ok
    When "alice" submits a job pinned to the eGPU of "mac"
    Then for 2 seconds the job stays queued and no solver is started

  Scenario: A worker offered the eGPU by an older coordinator refuses it when its solver has no card guard
    Given a worker offering the eGPU whose solver names exits 65,73,75, and stand-ins for its slow parts
    When the eGPU is offered a job
    Then the job is refused with retry before it starts, saying the solver has no card guard
    And a heartbeat saying the eGPU is not ok went before the refusal

  # A refused checkpoint normally starts a job again from step 0 on any worker; for a job the card guard stopped,
  # the guard's stop wins (the review of 3b13d92: the refused-checkpoint branch of Scheduler.fail requeued
  # without looking at it).
  Scenario: A refused checkpoint reported for a job the card guard stopped does not start it again
    Given a scheduler whose job, resumed on the eGPU of "mac" from a checkpoint at step 40, had its card guard stop reported
    When the worker reports that the job's checkpoint was refused
    Then the scheduler has the job paused at step 40 by the card guard, not queued again
