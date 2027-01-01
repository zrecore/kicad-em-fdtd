Feature: The helper says whether this Mac is ready to run the TinyGPU back end, without opening a card

  The farm agent's doctor and `emfdtd --tinygpu-check` ask the helper's own Python (docs/tinygpu.md). Every
  check has an id, a result, a detail and a fix; none opens the card.

  Scenario: A Mac with everything in place passes every check
    Given a Mac with tinygrad 0.14.0, TinyGPU.app, its driver enabled, the app zip cached, the kernels compiled and a card attached
    When the helper's checks run
    Then the checks are python, tinygrad, app, driver, driver_instances, app_zip, kernels, card and overrides in that order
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
      | a second TinyGPU card is attached             | card     | only the first card can be used |
      | the card has an override on but is not GB20x  | overrides | --override NAME=off         |

  Scenario: The check runs as a process on a Python without tinygrad
    When "python -m tinygpu_helper --check" runs on this test's Python with an empty kernel cache
    Then it exits 0 within 30 seconds with one JSON line
    And the tinygrad and kernels checks fail, each with a fix
    And the driver_instances check passes

  # Information only (2026-12-31, this M1): TinyGPU's driver extension leaves one process per enclosure power-on,
  # and none exits when the box is switched off. With 50 running (and 50 of its IOUserServer objects registered),
  # warm opens of an RTX 5070 Ti failed and passed after a reboot, but a morning with about 46 was clean, so the
  # cause is not shown and the row never fails (docs/tinygpu.md, "Is it ready?").
  Scenario Outline: The driver_instances row counts the driver's processes and servers and always passes
    Given a Mac with tinygrad 0.14.0, TinyGPU.app, its driver enabled, the app zip cached, the kernels compiled and a card attached
    When the helper's checks run with <processes> TinyGPU driver processes running and <servers> TinyGPU servers registered
    Then the check "driver_instances" passes, right after the driver check, saying "driver processes running: <processes>" and "IOUserServer objects registered: <servers>"
    And the check "driver_instances" passes, right after the driver check, saying "a reboot clears them" and "no threshold"
    And every check passes

    Examples:
      | processes | servers |
      | 0         | 0       |
      | 1         | 1       |
      | 50        | 50      |

  Scenario: Only the driver extension's own processes and server objects are counted
    Given ps lists two TinyGPU driver processes, TinyGPU.app and a grep for the driver's bundle id
    And ioreg lists two TinyGPU servers, their server-name properties, a TinyGPU service and another driver's server
    When the driver instances are counted
    Then 2 driver processes and 2 servers are counted

  Scenario Outline: A listing that cannot be read is reported as unavailable and the row still passes
    Given ps lists two TinyGPU driver processes, TinyGPU.app and a grep for the driver's bundle id
    And ioreg lists two TinyGPU servers, their server-name properties, a TinyGPU service and another driver's server
    But <problem>
    When the driver instances are counted
    Then the driver_instances row passes saying "processes running: <processes>" and "objects registered: <servers>"

    Examples:
      | problem                           | processes                | servers                     |
      | ps is missing                     | unknown (ps unavailable) | 2                           |
      | ps exits 1                        | unknown (ps unavailable) | 2                           |
      | ioreg times out                   | 2                        | unknown (ioreg unavailable) |
      | ioreg is missing and ps times out | unknown (ps unavailable) | unknown (ioreg unavailable) |

  Scenario: A cache set up before per-card records fails the kernels check and says how to adopt it
    Given a Mac with tinygrad 0.14.0, TinyGPU.app, its driver enabled, the app zip cached, the kernels compiled and a card attached
    But the cache holds a single record of the old kind
    When the helper's checks run
    Then only the check "kernels" fails
    And its detail says "--adopt"

  Scenario: The overrides check names every switch of the attached card
    Given a Mac with tinygrad 0.14.0, TinyGPU.app, its driver enabled, the app zip cached, the kernels compiled and a card attached
    When the helper's checks run
    Then the overrides check passes and names gsp_fw_570_190 off and gsp_resident_at_exit off

  Scenario: The overrides check names bus_master_off_at_exit with its state
    Given a Mac with tinygrad 0.14.0, TinyGPU.app, its driver enabled, the app zip cached, the kernels compiled and a card attached
    When the helper's checks run
    Then the overrides check passes and names bus_master_off_at_exit off
    When the attached card is a Blackwell card with gsp_resident_at_exit and bus_master_off_at_exit on
    Then the overrides check passes and names bus_master_off_at_exit on

  # The farm does not insist on the switch the way it insists on guard_card_access on an Intel Mac (a failing row
  # would make --tinygpu-check exit 1 and keep the card out of the farm): it warns, in a row that passes, so the
  # doctor relays it.
  Scenario: A Blackwell card left resident with bus mastering on at close gets a bus_master row that warns but passes
    Given a Mac with tinygrad 0.14.0, TinyGPU.app, its driver enabled, the app zip cached, the kernels compiled and a card attached
    When the attached card is a Blackwell card with gsp_resident_at_exit on and bus_master_off_at_exit off
    Then the check "bus_master" passes, right after the overrides check, saying "bus_master_off_at_exit off" and "DART faults"
    And the check "bus_master" passes, right after the overrides check, saying "after re-pinning older solvers" and "docs/tinygpu.md"
    And every check passes
    When the attached card is a Blackwell card with gsp_resident_at_exit and bus_master_off_at_exit on
    Then the check "bus_master" passes, right after the overrides check, saying "bus_master_off_at_exit on" and "gsp_resident_at_exit"

  Scenario: There is no bus_master row for an Ada card, or for a Blackwell card whose GSP is unloaded at close
    Given a Mac with tinygrad 0.14.0, TinyGPU.app, its driver enabled, the app zip cached, the kernels compiled and a card attached
    When the helper's checks run
    Then there is no bus_master check
    When the attached card is a Blackwell card with no override on
    Then there is no bus_master check

  Scenario: The boot overrides pass the overrides check on an Ada card, and the flush page fails it on a Blackwell card
    Given a Mac with tinygrad 0.14.0, TinyGPU.app, its driver enabled, the app zip cached, the kernels compiled and a card attached
    When the attached Ada card has sysmem_flush_page, pcie_link_pin and refuse_warm_open on and tinygrad's files are 0.14.0's
    Then the overrides check passes and names sysmem_flush_page on, pcie_link_pin on and refuse_warm_open on
    And the same switches on a Blackwell card fail the overrides check naming sysmem_flush_page and GB20x

  Scenario: On an Intel Mac a last row warns that the path is experimental and fails while guard_card_access is off
    Given a Mac with tinygrad 0.14.0, TinyGPU.app, its driver enabled, the app zip cached, the kernels compiled and a card attached
    When the helper's checks run as on an Intel Mac
    Then the last check is "intel_mac", failing, saying "Intel Mac: experimental TinyGPU path" and "guard_card_access required: off"
    And its fix says "intel-setup.sh --i-accept-the-risks configure"
    When the card's guard_card_access is on and the helper's checks run as on an Intel Mac
    Then the last check is "intel_mac", passing, saying "Intel Mac: experimental TinyGPU path" and "guard_card_access required: on"
    And on Apple silicon there is no intel_mac check

  Scenario: Setup's card turn waits for the run that holds emfdtd's TinyGPU lock and says who it is
    Given emfdtd's TinyGPU lock file held by "emfdtd pid 4242"
    When the card turn is asked for
    Then it has not got the turn after 0.5 seconds and has said "emfdtd pid 4242 has it"
    When the holder lets go
    Then it gets the turn within 2 seconds and writes its own pid into the lock file
