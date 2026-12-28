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

  Scenario: With card_sensors off nothing is read
    Given a fake Ada card set up with no overrides, whose GSP answers the P-state control with 0x1
    When the helper opens it
    And the run ends with QUIT and the helper finishes serving
    Then the P-state was never read

  Scenario: A P-state that cannot be read at the open does not stop the open
    Given a fake Ada card set up with card_sensors on, whose GSP fails the P-state control with "timeout"
    When the helper opens it
    Then the open succeeded and the log says "card sensors at open: P-state could not be read"

  Scenario Outline: The close reading comes only after a run that ended normally
    Given a fake open card whose GSP answers the P-state control with 0x100
    When serving ended with <ended>
    Then the close reading was <taken>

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
