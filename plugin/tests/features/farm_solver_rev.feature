Feature: A solver that is not the build of this checkout is noticed
  A farm worker once ran jobs for a day with a pinned solver binary that predated a mesh fix. The solver now
  says which commit it was built from (emfdtd --build-info); a solver is current when that commit is the last
  one that changed the solver sources or a descendant of it. A farm solver must be current and clean; a local
  development binary must be current and may be dirty.

  Scenario Outline: The build info line is read, anything else is not build info
    When the text <text> is read as build info
    Then the revision is <rev> and the dirty flag is <dirty>

    Examples:
      | text                              | rev          | dirty |
      | rev=abc123def456 dirty=0          | abc123def456 | False |
      | rev=abc123def456 dirty=1          | abc123def456 | True  |
      | rev=unknown dirty=0               | unknown      | False |
      | hello                             | None         | None  |
      | usage: emfdtd SNAPSHOT.json [--ui] | None        | None  |
      | rev=XYZ dirty=0                   | None         | None  |
      | rev=abc123def456 dirty=2          | None         | None  |

  Scenario Outline: A solver is judged against the last solver change of a checkout
    Given a checkout whose last solver change is followed by a change to the docs only
    When a <build> solver built from <from> is judged under the <policy> policy
    Then the verdict is <state>, <ok>

    Examples:
      | build | from                         | policy | state   | ok    |
      | clean | the last solver change       | farm   | current | True  |
      | clean | a later docs-only commit     | farm   | current | True  |
      | clean | the commit before the change | farm   | stale   | False |
      | clean | a commit of an unrelated line | farm  | stale   | False |
      | clean | a commit this checkout lacks | farm   | stale   | False |
      | dirty | the last solver change       | farm   | dirty   | False |
      | dirty | the last solver change       | local  | dirty   | True  |
      | dirty | the commit before the change | local  | stale   | False |

  Scenario: A solver without build info or with an unknown revision is not current
    Given a checkout whose last solver change is followed by a change to the docs only
    Then a solver with no build info is "missing" and one built outside git is "unknown", both refused with a fix

  Scenario: The reason for a stale farm solver says how to fix it
    Given a checkout whose last solver change is followed by a change to the docs only
    When a clean solver built from the commit before the change is judged under the farm policy
    Then the reason names the rebuild, a new path beside the pinned one and agent configure, not a copy over it

  Scenario Outline: The check script judges binaries
    Given a checkout whose last solver change is followed by a change to the docs only
    And a fake solver <solver>
    When the script checks it with <options>
    Then the script exits <code> and prints "<text>"

    Examples:
      | solver                                | options              | code | text                |
      | built from the last solver change     | no options           | 0    | ok                  |
      | built from the commit before the change | no options         | 1    | STALE               |
      | built dirty from the last solver change | no options         | 1    | DIRTY               |
      | built dirty from the last solver change | --allow-dirty      | 0    | ok (dirty)          |
      | that predates the build-info flag     | no options           | 1    | no build info       |
      | that does not exist                   | no options           | 1    | no such file        |

  Scenario: The script checks the pinned solver of the farm agent
    Given a checkout whose last solver change is followed by a change to the docs only
    And a fake solver built from the commit before the change
    And the farm agent is configured with that solver
    When the script checks the agent
    Then the script exits 1 and prints "agent configure --solver"

  Scenario: The script accepts the pinned solver of the farm agent when it is current
    Given a checkout whose last solver change is followed by a change to the docs only
    And a fake solver built from the last solver change
    And the farm agent is configured with that solver
    When the script checks the agent
    Then the script exits 0 and prints "ok"

  Scenario: The script skips the agent check where no agent is configured
    Given a checkout whose last solver change is followed by a change to the docs only
    When the script checks the agent
    Then the script exits 0 and prints "skipped"

  Scenario Outline: The coordinator keeps what a worker says about its solver, sanitized
    When a worker reports the solver <rev> <dirty>
    Then the coordinator keeps the revision <kept> and the dirty flag <kept_dirty>

    Examples:
      | rev          | dirty | kept         | kept_dirty |
      | abc123def456 | True  | abc123def456 | True       |
      | unknown      | False | unknown      | False      |
      | not-hex!     | False | unknown      | False      |
      | 0123456789abcdef0123456789abcdef0123456789abcdef | False | unknown | False |
      | abc123def456 | yes   | abc123def456 | False      |

  Scenario: An older worker that sends no build is kept as not reporting
    When a worker reports no solver build
    Then the coordinator keeps the revision None and the dirty flag None

  Scenario: A real worker reports its solver's build and the queue shows it
    Given a farm with a coordinator
    And a client "alice"
    And a stub solver that says rev=abc123def456 dirty=0
    And a worker "gpu-box" offering "Stub GPU A"
    Then the queue lists the device with "solver abc123def456"

  Scenario: A worker with a solver that predates the flag shows as unknown
    Given a farm with a coordinator
    And a client "alice"
    And a stub solver that predates the build-info flag
    And a worker "gpu-box" offering "Stub GPU A"
    Then the queue lists the device with "solver unknown"

  Scenario Outline: The queue prints each device's solver build
    When the queue shows a device with the revision <rev> and the dirty flag <dirty>
    Then the device line shows "<text>"

    Examples:
      | rev          | dirty | text                       |
      | abc123def456 | False | solver abc123def456        |
      | abc123def456 | True  | solver abc123def456 (dirty) |
      | unknown      | False | solver unknown             |
      | None         | None  | solver unknown             |

  Scenario Outline: Submit checks the solvers of the devices the job could run on
    Given a checkout whose last solver change is followed by a change to the docs only
    And a farm with the devices win-egpu (<win>) and mac-m1 (current)
    When a job is submitted <how>
    Then the submit <result> and says "<text>"

    Examples:
      | win   | how                                   | result    | text                              |
      | stale | pinned to win-egpu                    | is refused | --allow-old-solver               |
      | stale | pinned to win-egpu with --allow-old-solver | is sent | sent anyway                    |
      | stale | pinned to mac-m1                      | is sent   | -                                 |
      | stale | without a pin                         | is sent   | win-egpu's solver                 |
      | current | pinned to win-egpu                  | is sent   | -                                 |
      | not reporting | pinned to win-egpu            | is refused | does not report its build        |
      | not reporting | pinned to win-egpu with --allow-old-solver | is sent | sent anyway            |

  Scenario: Submit does not check where there is no checkout
    Given no checkout can be found
    And a farm with the devices win-egpu (stale) and mac-m1 (current)
    When a job is submitted pinned to win-egpu
    Then the submit is sent and says "-"

  Scenario Outline: An unpinned job carries the solvers it may run on, and a pinned one too
    Given a checkout whose last solver change is followed by a change to the docs only
    And a farm with the devices win-egpu (<win>) and mac-m1 (current)
    When a job is submitted <how>
    Then the job carries solver_revs <revs>
    And the submit says "<text>"

    Examples:
      | win           | how                                        | revs            | text                                      |
      | stale         | without a pin                              | mac-m1          | win-egpu's solver                         |
      | stale         | without a pin                              | mac-m1          | this job will not run there               |
      | current       | without a pin                              | both            | -                                         |
      | not reporting | without a pin                              | mac-m1          | this job will not run there               |
      | stale         | pinned to mac-m1                           | mac-m1          | -                                         |
      | stale         | without a pin with --allow-old-solver      | nothing         | --allow-old-solver                        |

  Scenario: An unpinned job is refused when no online device has a current solver
    Given a checkout whose last solver change is followed by a change to the docs only
    And a farm with the devices win-egpu (stale) and mac-m1 (stale)
    When a job is submitted without a pin
    Then the submit is refused and says "no online device has a current, clean solver"
    And the submit says "--allow-old-solver"

  Scenario: An unpinned job is sent anyway with --allow-old-solver when no device is current
    Given a checkout whose last solver change is followed by a change to the docs only
    And a farm with the devices win-egpu (stale) and mac-m1 (stale)
    When a job is submitted without a pin with --allow-old-solver
    Then the submit is sent and says "it may get this job"
    And the job carries solver_revs nothing

  Scenario: A device that is offline does not decide what the job accepts
    Given a checkout whose last solver change is followed by a change to the docs only
    And a farm with the devices win-egpu (current, offline) and mac-m1 (current)
    When a job is submitted without a pin
    Then the job carries solver_revs mac-m1

  Scenario: Where no checkout can be found no hint is sent
    Given no checkout can be found
    And a farm with the devices win-egpu (stale) and mac-m1 (current)
    When a job is submitted without a pin
    Then the job carries solver_revs nothing

  Scenario Outline: The solver revisions of a job are validated
    When a job with solver_revs <value> is validated
    Then the job is <result>

    Examples:
      | value                                | result   |
      | ["abc123def456", "0123abcd"]         | accepted |
      | []                                   | rejected |
      | "abc123def456"                       | rejected |
      | ["ABC123"]                           | rejected |
      | ["abc"]                              | rejected |
      | ["abc123def456; rm -rf"]             | rejected |
      | [123456]                             | rejected |
      | 17 revisions                         | rejected |
      | 16 revisions                         | accepted |

  Scenario: The worker never sees the solver revisions
    When a job with solver_revs ["abc123def456"] is validated
    Then the worker's copy of the job has no solver_revs

  Scenario: The scheduler offers a job only to a device whose solver it accepts
    Given a scheduler with the devices win (solver abc123def456), mac (solver 0123456789ab) and old (no solver report)
    When a job that accepts the solver 0123456789ab is queued and offered
    Then it is offered to mac

  Scenario: A job that accepts a solver nobody runs says what it waits for
    Given a scheduler with the devices win (solver abc123def456), mac (solver 0123456789ab) and old (no solver report)
    When a job that accepts the solvers fedcba987654 and 111122223333 is queued and offered
    Then it is not offered
    And its reason says "waiting for a device whose solver is one of: fedcba987654, 111122223333"
    And its reason says "submitted again, or submit with --allow-old-solver"

  Scenario: A job pinned to a device whose solver it does not accept waits with the same reason
    Given a scheduler with the devices win (solver abc123def456), mac (solver 0123456789ab) and old (no solver report)
    When a job pinned to win that accepts the solver 0123456789ab is queued and offered
    Then it is not offered
    And its reason says "waiting for a device whose solver is one of: 0123456789ab"

  Scenario: A job without the hint is offered to any device
    Given a scheduler with the devices win (solver abc123def456), mac (solver 0123456789ab) and old (no solver report)
    When a job without the hint is queued and offered
    Then it is offered, whichever the device

  Scenario: A real farm runs a job only on a worker whose solver it accepts
    Given a farm with a coordinator
    And a client "alice"
    And a stub solver that says rev=abc123def456 dirty=0
    And a worker "gpu-box" offering "Stub GPU A"
    When "alice" submits a job that accepts the solver 111122223333
    Then the job stays queued and its reason says "one of: 111122223333"
    When "alice" submits a job that accepts the solver abc123def456
    Then the latest job finishes

  Scenario Outline: The coordinator keeps what a worker says about its agent bundle, sanitized
    When a worker reports the agent <rev> <dirty>
    Then the coordinator keeps the agent revision <kept> and the dirty flag <kept_dirty>

    Examples:
      | rev          | dirty | kept         | kept_dirty |
      | abc123def456 | True  | abc123def456 | True       |
      | source       | False | source       | False      |
      | unknown      | False | unknown      | False      |
      | not-hex!     | False | unknown      | False      |
      | abc123def456 | yes   | abc123def456 | False      |

  Scenario: An older worker that sends no agent revision is kept as not reporting
    When a worker reports no agent revision
    Then the coordinator keeps the agent revision None and the dirty flag None

  Scenario Outline: An agent bundle reports the revision in its BUNDLE_INFO
    Given a bundle folder whose BUNDLE_INFO says <text>
    Then the bundle reports the agent <rev> <dirty>

    Examples:
      | text                     | rev          | dirty |
      | rev=abc123def456 dirty=0 | abc123def456 | False |
      | rev=abc123def456 dirty=1 | abc123def456 | True  |
      | nonsense                 | unknown      | False |
      | no file                  | source       | False |

  Scenario: A real worker reports its agent and the queue shows it
    Given a farm with a coordinator
    And a client "alice"
    And a worker "gpu-box" offering "Stub GPU A"
    Then the queue lists the device with "agent source"

  Scenario Outline: The queue prints each worker's agent bundle after the solver
    When the queue shows a device whose agent is <rev> <dirty>
    Then the device line ends with "<text>"

    Examples:
      | rev          | dirty | text                      |
      | 0123456789ab | False | agent 0123456789ab        |
      | 0123456789ab | True  | agent 0123456789ab (dirty) |
      | source       | False | agent source              |
      | None         | None  | agent unknown             |

  Scenario Outline: Submit warns, never refuses, about an agent bundle older than the last farm change
    Given a checkout whose last farm change is followed by a change to the docs only
    And a farm with the devices win-egpu (current, agent <agent>) and mac-m1 (current)
    When a job is submitted without a pin
    Then the submit is sent and says "<text>"

    Examples:
      | agent                        | text                                                             |
      | the last farm change         | -                                                                |
      | a later docs-only commit     | -                                                                |
      | the commit before the change | win-egpu's agent bundle (rev                                     |
      | absent                       | win-egpu's agent bundle unknown (older than build reporting): update it |
      | unknown                      | win-egpu's agent bundle unknown (older than build reporting): update it |

  Scenario: A solver replaced while the worker runs is read again
    Given a farm with a coordinator
    And a client "alice"
    And a worker "gpu-box" offering "Stub GPU A" with its own copy of the stub solver
    When "alice" submits a job with the setting new_knob "7"
    Then the latest job fails and its reason says "not allowed"
    When the solver file of "gpu-box" is replaced by one that also lists new_knob
    And "alice" submits a job with the setting new_knob "7"
    Then the latest job finishes
