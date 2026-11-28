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
    Then the reason names the rebuild, the copy over the pinned path and the agent restart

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
    Then the script exits 1 and prints "agent restart"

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
    Then the device line ends with "<text>"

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
      | stale | without a pin                         | is sent   | warning: win-egpu's solver        |
      | current | pinned to win-egpu                  | is sent   | -                                 |
      | not reporting | pinned to win-egpu            | is refused | does not report its build        |
      | not reporting | pinned to win-egpu with --allow-old-solver | is sent | sent anyway            |

  Scenario: Submit does not check where there is no checkout
    Given no checkout can be found
    And a farm with the devices win-egpu (stale) and mac-m1 (current)
    When a job is submitted pinned to win-egpu
    Then the submit is sent and says "-"
