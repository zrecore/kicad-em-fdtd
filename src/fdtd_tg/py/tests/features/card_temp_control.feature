Feature: The card's temperature asked of its GSP on demand (card_temp_control), for the card guard

  With card_temp_control on (per card, off by default) the helper asks the card's GSP for its temperature about once a
  second between solver chunks, with the read-only control NV2080_CTRL_CMD_THERMAL_SYSTEM_EXECUTE_V2_PHYSICAL
  (0x20808513): a 1432-byte instruction list (version 1, revision 0, instruction size 44, IGNORE_FAIL) of
  GET_INFO_SENSORS_AVAILABLE, GET_INFO_SENSOR_TARGET (sensor 0) and GET_STATUS_SENSOR_READING (sensor 0, whole degC).
  No memory is shared with the card, so it works with gsp_resident_at_exit on. It gives no power: the card guard then
  judges temperature only (R2, R4, R6) and says R1, R3 and R5 are not available, never that they pass. A refusal can
  come in two places, the RPC's result (tinygrad raises) and the control's own status word at offset 12 of the reply
  (tinygrad ignores it); either, a failed instruction, or a sensor 0 that is not the GPU turns the path off for the
  run with one log line, and the guard then sees no temperature (R4 decides). These scenarios use fake GSPs; no card
  is opened.

  Scenario: The request is NVIDIA's layout: 1432 bytes, three published GET instructions, the rest zero
    When the temperature request is built
    Then it is 1432 bytes with version 1, revision 0, instruction size 44, flags IGNORE_FAIL and 3 instructions
    And its instructions are 0x500, then 0x520 for sensor 0, then 0x1500 for sensor 0, and every other byte is 0

  Scenario: A GSP that answers gives a whole-degree temperature sample from the physical control
    Given a fake GSP that answers the temperature control with 47 degC
    When the temperature is read twice
    Then both samples read 47.0 degC with a fresh timestamp each time
    And every control sent was 0x20808513 on the subdevice, waiting at most the data file's temp_control_timeout_s

  Scenario: NOT_SUPPORTED from the physical control falls back to 0x20800513, once, and keeps it
    Given a fake GSP that refuses 0x20808513 with RPC result 86 and answers 0x20800513 with 51 degC
    When the temperature is read twice
    Then both samples read 51.0 degC with a fresh timestamp each time
    And the controls sent were 0x20808513, 0x20800513, 0x20800513

  Scenario: NOT_SUPPORTED from both controls turns the path off with one log line
    Given a fake GSP that refuses every temperature control with RPC result 86
    When the temperature is read 3 times
    Then no sample has a temperature
    And the helper logged once that the temperature control is off for this run, naming "NOT_SUPPORTED (86)"

  Scenario: A bad status word with RPC success turns the path off
    Given a fake GSP whose temperature reply has status word 58 at offset 12
    When the temperature is read 2 times
    Then no sample has a temperature
    And the helper logged once that the temperature control is off for this run, naming "INVALID_PARAM_STRUCT (58)"

  Scenario: A sensor 0 that is not the GPU counts as a failure
    Given a fake GSP whose sensor 0 targets the memory
    When the temperature is read 2 times
    Then no sample has a temperature
    And the helper logged once that the temperature control is off for this run, naming "not the GPU"

  Scenario: A failed instruction counts as a failure
    Given a fake GSP whose sensor reading instruction fails with 31
    When the temperature is read 2 times
    Then no sample has a temperature
    And the helper logged once that the temperature control is off for this run, naming "INVALID_ARGUMENT (31)"

  Scenario: A GSP that never answers turns the path off after the bounded wait
    Given a fake GSP that never answers the temperature control
    When the temperature is read 2 times
    Then no sample has a temperature
    And the helper logged once that the temperature control is off for this run, naming "no answer"

  Scenario: A reply for another control is not taken as the temperature answer
    Given a fake GSP whose temperature reply names control 0x20802068
    When the temperature is read 2 times
    Then no sample has a temperature
    And the helper logged once that the temperature control is off for this run, naming "reply for control 0x20802068"

  Scenario: After a timeout the late reply is drained once, before any later control and before the close
    Given a fake GSP that never answers the temperature control in time, then sends its late reply
    When the temperature is read 3 times
    Then the late reply was drained once, waiting at most the data file's temp_control_drain_s
    And the helper logged that the late reply was drained

  Scenario: guard_unwatched is refused with a sensor switch at the setup command, and nothing is recorded
    Given a kernel cache with a Blackwell card set up for the temperature control
    When card_temp_control and guard_unwatched are turned on together for that card
    Then the setup command refuses naming "guard_unwatched cannot be used with card_temp_control"
    And the card's record has no overrides

  Scenario: A temperature-only guard stops on R2 and says R1, R3 and R5 are not available, never that they pass
    Given a temperature-only guard for the card "10de:2c05" whose control reads 60 degC, then 88 degC
    When the guard samples at 1.0 and 2.0 s while stepping
    Then the guard's verdict is a STOP by rule R2 marked temperature only
    And every sample line has source "control", no "avg_w", and not_available R1, R3 and R5
    And the guard's summary line says "temperature only, no power reading" and "R1, R3 and R5 not available (no power page)"

  Scenario: A temperature-only guard whose control turned off is stopped by R4
    Given a temperature-only guard for the card "10de:2c05" whose control reads 60 degC, then turns off
    When the guard samples every second from 1.0 s to 7.0 s while stepping
    Then the guard's verdict is a STOP by rule R4

  Scenario: card_temp_control arms a temperature-only guard, and works with gsp_resident_at_exit
    Given a card record with card_temp_control and gsp_resident_at_exit on for the PCI device "10de:2c05"
    When the guard is armed for it
    Then the guard watches it through the temperature control
    And installing card_temp_control with gsp_resident_at_exit for PCI device 2c05 is accepted

  Scenario: guard_unwatched is refused for a card whose temperature control is on
    When the overrides card_temp_control and guard_unwatched are installed together
    Then the install refuses naming "guard_unwatched cannot be used with card_temp_control"

  Scenario: A temperature-only STOP's words say temperature only
    Given a temperature-only guard for the card "10de:2c05" whose control reads 60 degC, then 88 degC
    When the guard samples at 1.0 and 2.0 s while stepping
    Then the next STEP words are a STOP by rule 2 with the temperature-only flag

  Scenario: Turning card_temp_control on records it for the card, like the other overrides
    Given a kernel cache with a Blackwell card set up for the temperature control
    When card_temp_control is turned on for that card
    Then the card's record says card_temp_control on
