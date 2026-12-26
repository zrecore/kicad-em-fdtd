Feature: The helper says whether this Mac is ready to run the TinyGPU back end, without opening a card

  The farm agent's doctor and `emfdtd --tinygpu-check` ask the helper's own Python (docs/tinygpu.md). Every
  check has an id, a result, a detail and a fix; none opens the card.

  Scenario: A Mac with everything in place passes every check
    Given a Mac with tinygrad 0.14.0, TinyGPU.app, its driver enabled, the app zip cached, the kernels compiled and a card attached
    When the helper's checks run
    Then the checks are python, tinygrad, app, driver, app_zip, kernels and card in that order
    And every check passes

  Scenario Outline: A missing piece fails its own check, and only that one, with a fix
    Given a Mac with tinygrad 0.14.0, TinyGPU.app, its driver enabled, the app zip cached, the kernels compiled and a card attached
    But <missing>
    When the helper's checks run
    Then only the check "<id>" fails
    And its fix says "<fix>"

    Examples:
      | missing                                       | id       | fix                          |
      | tinygrad 0.15.0 is installed instead          | tinygrad | tinygrad 0.14.0 by hash      |
      | tinygrad is not installed                     | tinygrad | scripts/tinygpu/setup.sh     |
      | TinyGPU.app is not in Applications            | app      | install TinyGPU.app by hand  |
      | the driver extension waits for the user       | driver   | Driver Extensions            |
      | the app zip is not in tinygrad's cache        | app_zip  | scripts/tinygpu/setup.sh     |
      | the kernels were compiled for an older source | kernels  | scripts/tinygpu/setup.sh     |
      | no card answers the scan                      | card     | plug in the eGPU             |

  Scenario: The check runs as a process on a Python without tinygrad
    When "python -m tinygpu_helper --check" runs on this test's Python with an empty kernel cache
    Then it exits 0 within 30 seconds with one JSON line
    And the tinygrad, kernels and card checks fail, each with a fix

  Scenario: Setup's card turn waits for the run that holds emfdtd's TinyGPU lock and says who it is
    Given emfdtd's TinyGPU lock file held by "emfdtd pid 4242"
    When the card turn is asked for
    Then it has not got the turn after 0.5 seconds and has said "emfdtd pid 4242 has it"
    When the holder lets go
    Then it gets the turn within 2 seconds and writes its own pid into the lock file
