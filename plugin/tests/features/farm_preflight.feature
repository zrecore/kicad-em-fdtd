Feature: Before a job runs, its model is checked: by the submitter's dry run, and by the worker against it

  # The submitter: every note of the local dry run is shown, and --strict refuses the findings that mean the model is
  # not the board. Judged on the real solver's dry runs of two generic boards (tests/data, README.md there).

  Scenario: The strict findings are named from a real dry run of a board with planted faults
    Given the real dry run of the board with planted faults
    When its notes are judged
    Then every note is kept to be shown
    And the strict findings name a body that covers no cell, a via that short-circuits, copper that touches, a bridge, a layout break and a port joined by copper
    And no note about refinement is a strict finding

  Scenario: The antenna warning a connector-fed board always gets is not a strict finding
    Given the real dry run of the clean board
    When its notes are judged
    Then its notes include "WARNING: CHECK antenna not in the model"
    And there are no strict findings

  Scenario: A fitted part that is open in the model is a strict finding
    Given the real dry run of the board with an open part
    When its notes are judged
    Then the strict findings name a part open in the model

  Scenario: A port that reaches the copper at neither end is a strict finding
    # 2026-12-25: a driven port's strips are checked like a part's; this one stops a cell short of the copper at
    # both ends, so none of its strips reaches it and the port drives only its own gap
    Given the real dry run of the board with a port short of the copper
    When its notes are judged
    Then its notes include "WARNING: CHECK port strips: P1: none of its "
    And the strict findings name a port that drives only its own gap

  Scenario: A fitted part whose gap copper joins its two pads is a strict finding
    # 2026-12-26: cells of a part's gap that lie over copper go back to copper (the pour-short fix); when that copper
    # joins both pads the part is shorted in the model
    Given the real dry run of the board with copper across a part's whole gap
    When its notes are judged
    Then its notes include "the part is shorted in the model"
    And the strict findings name a part shorted in the model

  Scenario: A fitted part with another conductor's copper in its gap is a strict finding
    Given the real dry run of the board with an island of another net in a part's gap
    When its notes are judged
    Then its notes include "so the part touches another conductor in the model"
    And the strict findings name a part or port touching another conductor in the model
    And no other strict finding is named

  Scenario: Slab copper asked for on a layer with no thickness is a strict finding
    # 2026-12-08: four runs of a slab known-answer test were void; their line snapshots had no copper thickness, so
    # "slab" stayed sheet copper and the files came out bit-identical to the sheet runs (docs/lessons.md 45)
    Given the real dry run of the clean board with the slab model
    When its notes are judged
    Then its notes include "WARNING: copper layer F.Cu has no thickness"
    And the strict findings name copper asked for as a slab that stays a sheet

  Scenario: A part whose dead strips were left out is shown but is not a strict finding
    Given the real dry run of the board with a cut-corner pad
    When its notes are judged
    Then its notes include "CHECK part strips: R1: "
    And there are no strict findings

  Scenario: Submit shows the dry run's notes on stderr and sends the job
    Given a local solver whose dry run is the one of the board with planted faults
    When a job is submitted
    Then the job is sent
    And stderr lists the dry run's notes with the strict findings marked
    And stdout is only the job id

  Scenario: Submit --strict refuses a job with strict findings and sends nothing
    Given a local solver whose dry run is the one of the board with planted faults
    When a job is submitted with --strict
    Then nothing is sent and the submit fails saying "--strict"

  Scenario: Submit --strict sends a job whose only finding is the antenna warning
    Given a local solver whose dry run is the one of the clean board
    When a job is submitted with --strict
    Then the job is sent

  Scenario: Submit --strict refuses when the local dry run cannot be made
    Given a local solver whose dry run fails
    When a job is submitted with --strict
    Then nothing is sent and the submit fails saying "dry run"

  Scenario: The captured dry runs are still what the solver prints (skipped where no solver is built)
    Given the solver built in this checkout
    Then its dry runs of the two test boards have the captured notes and grids

  Scenario: Submit --json keeps stdout one document, with the notes in it
    Given a local solver whose dry run is the one of the clean board
    When a job is submitted with --json
    Then stdout is one JSON document with the jobs and the notes

  Scenario: A dry run made with a solver that is not the current clean build is said, and refused under --strict
    Given a local solver whose dry run is the one of the clean board and whose build is dirty
    When a job is submitted
    Then the job is sent and stderr says "not the current clean build"
    When a job is submitted with --strict
    Then nothing is sent and the submit fails saying "not the current clean build"

  # The fingerprint: the dry run's grid travels with the job, so the worker can compare the real run's grid with it.

  Scenario: A job carries the dry run's grid as its fingerprint
    Given a local solver whose dry run is the one of the clean board
    When a job is submitted
    Then the job carries a fingerprint with the grid 250 x 135 x 55, its time step and its lines

  Scenario Outline: Some jobs carry no fingerprint
    Given a local solver whose dry run is the one of the clean board
    When a job is submitted <how>
    Then the job carries no fingerprint

    Examples:
      | how                    |
      | as a sweep             |
      | with --allow-old-solver |
      | with --no-estimate     |

  Scenario Outline: A fingerprint is validated like every other job field
    When a job with the fingerprint <fingerprint> is validated
    Then it is <verdict>

    Examples:
      | fingerprint                       | verdict  |
      | a good one                        | accepted |
      | one with a grid of two numbers    | refused  |
      | one with a negative time step     | refused  |
      | one with too many lines           | refused  |
      | one with a line that is not a number | refused |

  Scenario: Only a worker that says it can check a fingerprint gets one
    Given a job with a fingerprint
    Then a worker that says it checks fingerprints gets the job with it
    And an older worker gets the job without it

  # The worker: the real run's grid against the fingerprint, as soon as the solver has made it (before it solves).

  Scenario Outline: The worker's check reads the solver's own lines
    Given a fingerprint with the grid 3 x 2 x 2, time step 0.0693 ps and its lines
    When the check is fed <lines>
    Then its verdict is <verdict>

    Examples:
      | lines                                                         | verdict                  |
      | the matching grid line and a matching mesh report             | the same                 |
      | the matching grid line after a resume line                    | the same so far          |
      | a grid line of 3 x 2 x 3                                      | different: grid          |
      | a grid line with the time step 0.0700 ps                      | different: time step     |
      | the matching grid line and a mesh report with one line moved  | different: x line        |
      | the matching grid line and a mesh report within 0.1 um        | the same                 |
      | no grid line and no mesh report                               | not compared             |

  Scenario: The submitter's dry run and the worker's run get the same model arguments
    Given a job with a profile, settings, refine boxes, parts, bodies, nets and ground nets
    Then the estimate's dry run and the worker's command line carry the same model arguments

  Scenario: A worker whose real grid matches the fingerprint runs the job
    Given a farm with a coordinator
    And a client "alice"
    And a worker "gpu-box" offering "Stub GPU A"
    When "alice" submits a job with a fingerprint the stub's run matches
    Then the latest job finishes

  Scenario: A worker whose grid size differs stops the solver at once and fails the job, not to be retried
    Given a farm with a coordinator
    And a client "alice"
    And a worker "gpu-box" offering "Stub GPU A"
    When "alice" submits a job whose fingerprint has the grid 10 x 10 x 10 while the stub's run makes 10 x 10 x 11
    Then the latest job fails and its reason says "10 x 10 x 10"
    And its reason says the model here differs, with both grids
    And the stub never reached its solve

  Scenario: A worker whose grid lines differ at the same size fails the job and names the first line that differs
    Given a farm with a coordinator
    And a client "alice"
    And a worker "gpu-box" offering "Stub GPU A"
    When "alice" submits a job whose fingerprint has an x line at 1.5 mm where the stub's run has 1.6 mm
    Then the latest job fails and its reason says "x line"
    And the stub never reached its solve

  Scenario: An older worker, which does not check fingerprints, gets the job without one and runs it
    Given a farm with a coordinator
    And a client "alice"
    And a worker "old-box" offering "Stub GPU A" that does not check fingerprints
    When "alice" submits a job whose fingerprint has the grid 10 x 10 x 10 while the stub's run makes 10 x 10 x 11
    Then the latest job finishes

  Scenario: A run that prints no grid line is not failed, and the worker says it could not compare
    Given a farm with a coordinator
    And a client "alice"
    And a worker "gpu-box" offering "Stub GPU A"
    When "alice" submits a job with a fingerprint to a stub that prints no grid line
    Then the latest job finishes
    And the job's run.log says "not compared"
