Feature: Read-only card sensors (card_sensors): the card's P-state at the open and before the close

  TinyGPU has no nvidia-smi, so nothing tells whether an open card idles at a low P-state under tinygrad's minimal
  start-up (tinygrad 0.14.0 also asks for maximum clocks at every open, ops_nv.py:600). With card_sensors on (per
  card, off by default) the helper asks the card's GSP for its current P-state (NV2080_CTRL_CMD_PERF_GET_CURRENT_PSTATE,
  0x20802068, open-gpu-kernel-modules 570.144 ctrl2080perf.h) just after the open and again after a run that ended
  normally, before tinygrad's unload at exit. Nothing is written to the card and the close is unchanged; a reading
  that fails is logged and never fails the run (tinygpu_helper/sensors.py, docs/tinygpu.md "Card sensors"). These
  scenarios run against stand-ins for tinygrad and a fake card; no card is opened.

  Scenario Outline: A P-state value is named only when it is exactly one of the sixteen bits
    Then the P-state value <value> is named <name>

    Examples:
      | value   | name |
      | 0x1     | P0   |
      | 0x4     | P2   |
      | 0x100   | P8   |
      | 0x8000  | P15  |
      | 0x0     | none |
      | 0x3     | none |
      | 0x10000 | none |

  Scenario: The reading asks the card's subdevice with the P-state control and a 4-byte parameter block
    Given a fake open card whose GSP answers the P-state control with 0x100
    When its P-state is read
    Then the reading is P8
    And one control was sent: 0x20802068 on the card's subdevice with 4 bytes of parameters

  Scenario: An answer that is not a P-state is an error, not a P-state
    Given a fake open card whose GSP answers the P-state control with 0x0
    When its P-state is read
    Then the reading raises naming "not a P-state"

  Scenario: A failed reading is logged and traced, and never raises
    Given a fake open card whose GSP fails the P-state control with "RPC call 76 failed with result 86"
    When the card sensors take a snapshot at close
    Then one log line says both "card sensors at close: P-state could not be read" and "result 86"
    And the snapshot is an error, not a P-state

  Scenario: With card_sensors on, the open reads the P-state after the card is known, and the close reads it again
    Given a fake Ada card set up with card_sensors on, whose GSP answers the P-state control with 0x1
    When the helper opens it
    Then the log says "card sensors at open: P-state P0"
    And the P-state was read after tinygrad's early init and the identity check
    When the run ends with QUIT and the helper finishes serving
    Then the log says "card sensors at close: P-state P0"
    And the P-state was read twice, both before tinygrad's unload

  Scenario: After end of file (emfdtd has gone) there is no close reading, so the exit stays short
    Given a fake Ada card set up with card_sensors on, whose GSP answers the P-state control with 0x1
    When the helper opens it
    And the run ends with end of file and the helper finishes serving
    Then the P-state was read once, at the open

  Scenario: With card_sensors off nothing is read
    Given a fake Ada card set up with no overrides, whose GSP answers the P-state control with 0x1
    When the helper opens it
    And the run ends with QUIT and the helper finishes serving
    Then the P-state was never read

  Scenario: A P-state that cannot be read at the open does not stop the open
    Given a fake Ada card set up with card_sensors on, whose GSP fails the P-state control with "timeout"
    When the helper opens it
    Then the open succeeded and the log says "card sensors at open: P-state could not be read"

  Scenario Outline: The device hears of the close only after a run that ended normally, and how it ended
    Given a fake open card whose GSP answers the P-state control with 0x100
    When serving ended with <ended>
    Then the device was told of the close: <taken>

    Examples:
      | ended             | taken     |
      | quit              | taken     |
      | eof               | taken     |
      | device_error      | not taken |
      | reply_pipe_closed | not taken |

  Scenario Outline: The server records how serving ended
    When a server is sent <what>
    Then the server says serving ended with <ended>

    Examples:
      | what                          | ended        |
      | QUIT                          | quit         |
      | nothing before the pipe ends  | eof          |
      | a HELLO its device fails      | device_error |

  Scenario: With card_power_page on, the open starts the page, requests sample it, and QUIT stops it in order
    Given a fake Ada card set up with card_power_page on, whose page starts
    When the helper opens it
    Then the page was started after tinygrad's early init and the identity check
    When the server answers 4 requests 0, 0.5, 1 and 6 seconds after the open
    Then the page was sampled 3 times
    When the run ends with QUIT and the helper finishes serving
    Then the page was sampled, summed up, then stopped with the wait that confirms it, before tinygrad's unload

  Scenario: After end of file the page is stopped without the confirming wait
    Given a fake Ada card set up with card_power_page on, whose page starts
    When the helper opens it
    And the run ends with end of file and the helper finishes serving
    Then the page was stopped without the confirming wait and not summed up
    And the page was built without a resident GSP and without the GSP's status path

  # The install is a stand-in naming the switches it applied (the arch checks are boot_overrides.feature's).
  Scenario: With the page on a resident GSP the device builds the page for it, with the GSP's status path for its stop
    Given a fake card whose install applies card_power_page, gsp_resident_at_exit and bus_master_off_at_exit, whose page starts
    When the helper opens it
    Then the page was built for a resident GSP, with the GSP's status path to send its stop controls

  # The 2026-12-31 review (finding 4): on a resident GSP a start that fails fails the open; its undo is the page's
  # abandon_failed_start (no confirming waits under the open's deadline, no close marker), not the close's stop.
  Scenario: A page that cannot start on a resident GSP fails the open, abandoned rather than stopped
    Given a fake card whose install applies card_power_page, gsp_resident_at_exit and bus_master_off_at_exit, whose page fails to start with "RPC call 76 failed"
    When the helper tries to open it
    Then the open failed naming "card_power_page: could not start" and "the open fails"
    And the failed page was abandoned, not stopped

  Scenario: A page that cannot start is undone, and the card guard then refuses the run for want of readings (R4)
    Given a fake Ada card set up with card_power_page on, whose page fails to start with "RPC call 76 failed"
    When the helper opens it
    Then the open succeeded and the log says "card_power_page: could not start"
    And the failed page was stopped, and requests do not sample it
    And INIT is refused with the guard status and rule 4 after the guard waited for readings

  Scenario: A card with no sensor source is refused by the real card guard before tinygrad opens it
    Given a fake Ada card set up with no overrides, whose GSP answers the P-state control with 0x1
    And the real card guard arms the open
    When the helper tries to open it
    Then the open was refused by the card guard (R4) before the card was opened

  Scenario: Before the close a timed-out temperature control's late reply is drained, before any other control
    Given a fake Blackwell card set up with card_temp_control and card_sensors on
    When the helper opens it
    And its temperature control has a late reply waiting
    And the run ends with QUIT and the helper finishes serving
    Then the late reply was drained before the close's P-state reading

  Scenario: A card with card_temp_control on is watched through the temperature control, temperature only
    Given a fake Blackwell card set up with card_temp_control on
    When the helper opens it
    Then its card guard reads the temperature control, temperature only

  Scenario: A sensor sample that raises does not end the run
    When a server whose device's sensor sample raises is sent HELLO, then QUIT
    Then HELLO was answered OK, serving ended with quit, and stderr says "card sensors: a sample failed"

  Scenario: Close steps that raise are reported and the exit goes on
    When the helper finishes serving after QUIT on a device whose close steps raise
    Then finishing returned normally and stderr says "card sensors: the close steps failed"

  Scenario: SENSORS gives the run summary one line with the P-state at the open and the page's peaks
    Given a fake Ada card set up with card_sensors and card_power_page on
    When the helper opens it
    Then its sensor lines are "card sensors: P-state P0 at the open; peak 1.0 W average power (the card firmware's own figures)" and the card guard's line

  Scenario: With the card sensors off SENSORS gives no sensor line, only that the card runs unwatched
    Given a fake Ada card set up with no overrides, whose GSP answers the P-state control with 0x1
    When the helper opens it
    Then its only sensor line says the card guard is off (guard_unwatched)

  Scenario Outline: The server answers SENSORS with JSON lines, and with none when the device fails
    When a server whose device's sensor lines <behave> is sent SENSORS
    Then the SENSORS reply is OK with lines <lines>

    Examples:
      | behave                 | lines                    |
      | are "card sensors: x"  | ["card sensors: x"]      |
      | raise                  | []                       |
