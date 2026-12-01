Feature: The client estimates how long a job will take before sending it

  Scenario Outline: The estimate is the solver's own, whatever the stop threshold
    Given a solver whose dry run says 9456774 cells and 278043 steps
    When the client estimates a job with the stop threshold <threshold>
    Then the estimate has 9456774 cells and about 278000 steps

    Examples:
      | threshold |
      | default   |
      | 0.001     |
      | 0.00001   |

  Scenario: A solver that cannot do a dry run gives no estimate and says why
    Given a solver that fails its dry run
    When the client estimates a job with the default stop threshold
    Then there is no estimate and the reason mentions "dry run"

  Scenario: The dry run is the CPU one and writes nothing next to the board
    Given a solver whose dry run says 1000 cells and 100 steps
    When the client estimates a job with the default stop threshold
    Then the dry run was called with "--cpu", "--dry-run" and "--json" and a project folder of its own
