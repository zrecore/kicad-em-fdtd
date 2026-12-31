Feature: The card's temperature asked of its GSP on demand (card_temp_control), for the card guard

  With card_temp_control on (per card, off by default) the helper asks the card's GSP for its temperature about once a
  second between solver chunks, with the read-only control NV2080_CTRL_CMD_THERMAL_SYSTEM_EXECUTE_V2_PHYSICAL
  (0x20808513): a 1432-byte instruction list (version 1, revision 0, instruction size 44, IGNORE_FAIL). Which sensor
  is the GPU's is asked at every open, never assumed: the counts of targets and sensors, then every target's type and
  every sensor's target index in one list, which must fit the list's 32 instructions; exactly one target must be the
  GPU and exactly one sensor must name it, or the path turns off naming what it found. Every reading asks again, in
  the same reply as the value, that the sensor names that target and that the target is the GPU, and the value must
  lie inside the data file's temperature_plausible_c. No memory is shared with the card, so it works with
  gsp_resident_at_exit on. It gives no power: the card guard then judges temperature only (R2, R4, R6) and says R1,
  R3 and R5 are not available, never that they pass. A refusal can come in two places, the RPC's result (tinygrad
  raises) and the control's own status word in the reply's control header (tinygrad ignores it); either, a failed
  instruction or a refused discovery turns the path off for the run with one log line, and the guard then sees no
  temperature (R4 decides). These scenarios use a fake firmware that executes whatever instruction list arrives,
  decoded with the header's own numbers, not the helper's layouts; no card is opened.

  Scenario: The parameter layouts are the header's: every offset the helper uses is pinned
    Then the thermal layouts match ctrl2080thermal.h at 610.43.03
      | struct                     | field                   | offset | size | kind | line |
      | EXECUTE_V2_PARAMS          | clientAPIVersion        | 0      | 4    | U32  | 408  |
      | EXECUTE_V2_PARAMS          | clientAPIRevision       | 4      | 4    | U32  | 409  |
      | EXECUTE_V2_PARAMS          | clientInstructionSizeOf | 8      | 4    | U32  | 410  |
      | EXECUTE_V2_PARAMS          | executeFlags            | 12     | 4    | U32  | 411  |
      | EXECUTE_V2_PARAMS          | successfulInstructions  | 16     | 4    | U32  | 412  |
      | EXECUTE_V2_PARAMS          | instructionListSize     | 20     | 4    | U32  | 413  |
      | EXECUTE_V2_PARAMS          | instructionList         | 24     | 1408 | raw  | 414  |
      | INSTRUCTION                | result                  | 0      | 4    | U32  | 398  |
      | INSTRUCTION                | executed                | 4      | 4    | U32  | 399  |
      | INSTRUCTION                | opcode                  | 8      | 4    | U32  | 400  |
      | INSTRUCTION                | operands                | 12     | 32   | raw  | 401  |
      | TARGETS_AVAILABLE_OPERANDS | availableTargets        | 0      | 4    | U32  | 158  |
      | TARGET_TYPE_OPERANDS       | targetIndex             | 0      | 4    | U32  | 185  |
      | TARGET_TYPE_OPERANDS       | type                    | 4      | 4    | U32  | 186  |
      | SENSORS_AVAILABLE_OPERANDS | availableSensors        | 0      | 4    | U32  | 227  |
      | SENSOR_TARGET_OPERANDS     | sensorIndex             | 0      | 4    | U32  | 294  |
      | SENSOR_TARGET_OPERANDS     | targetIndex             | 4      | 4    | U32  | 295  |
      | SENSOR_READING_OPERANDS    | sensorIndex             | 0      | 4    | U32  | 273  |
      | SENSOR_READING_OPERANDS    | value                   | 4      | 4    | S32  | 274  |
      | CONTROL_HEADER             | cmd                     | 8      | 4    | U32  | 0    |
      | CONTROL_HEADER             | status                  | 12     | 4    | U32  | 0    |
      | CONTROL_HEADER             | paramsSize              | 16     | 4    | U32  | 0    |
    And the parameter block is 1432 bytes, an instruction 44, the list holds 32 and TARGET_GPU is 1

  Scenario: The first request asks for the counts only, then the map, then the re-verified reading
    Given a fake firmware with targets "gpu" and sensors on targets "0" reading "47"
    When the temperature is read once
    Then the first request is 1432 bytes with version 1, revision 0, instruction size 44, flags IGNORE_FAIL and 2 instructions
    And its instructions are 0x100, then 0x500, their outputs hold the unwritten sentinel, and every other byte is 0
    And the second request lists 0x101 for target 0, then 0x520 for sensor 0
    And the third request lists 0x520 for sensor 0, then 0x101 for target 0, then 0x1500 for sensor 0

  Scenario: A firmware that answers gives a whole-degree temperature sample from the physical control
    Given a fake firmware with targets "gpu" and sensors on targets "0" reading "47"
    When the temperature is read twice
    Then both samples read 47.0 degC with a fresh timestamp each time
    And every control sent was 0x20808513 on the subdevice, waiting at most the data file's temp_control_timeout_s

  Scenario: A GPU below freezing reads negative: the reading is signed
    Given a fake firmware with targets "gpu" and sensors on targets "0" reading "-5"
    When the temperature is read once
    Then the sample reads -5.0 degC

  Scenario Outline: Several sensors on the GPU target are all read, and the guard gets the hottest, first or last
    Given a fake firmware with targets "gpu, memory" and sensors on targets "0, 1, 0" reading "<readings>"
    When the temperature is read twice
    Then both samples read 52.0 degC with a fresh timestamp each time
    And the helper logged "reading sensors 0, 2 (target 0, the GPU; the hottest each time)"
    And the helper logged "first reading 52 degC, the hottest of <each>"

    Examples:
      | readings   | each                             |
      | 52, 70, 45 | sensor 0 at 52, sensor 2 at 45   |
      | 45, 70, 52 | sensor 0 at 45, sensor 2 at 52   |

  Scenario: The reading list names the GPU sensors in order
    Given a fake firmware with targets "gpu, memory" and sensors on targets "0, 1, 0" reading "52, 70, 45"
    When the temperature is read once
    Then the third request lists 0x520 for sensor 0, then 0x520 for sensor 2, then 0x101 for target 0, then 0x1500 for sensor 0, then 0x1500 for sensor 2

  Scenario: One bad sensor on the GPU target fails the whole reading (R4 decides)
    Given a fake firmware with targets "gpu" and sensors on targets "0, 0" reading "45, -100"
    When the temperature is read 2 times
    Then no sample has a temperature
    And the helper logged once that the temperature control is off for this run, naming "sensor 1 read -100 degC, outside"

  Scenario Outline: GPU sensors that would not fit one reading list are refused at the open
    Given a fake firmware with a GPU target and <n> sensors, all on it
    When the temperature is read once
    Then <outcome>

    Examples:
      | n  | outcome                                                                                                   |
      | 15 | the sample reads 40.0 degC                                                                                |
      | 16 | the helper logged once that the temperature control is off for this run, naming "16 sensors name the GPU target 0; one reading list holds 32" |

  Scenario Outline: The GPU's sensor is found from the targets' types and the sensors' target indices
    Given a fake firmware with targets "<targets>" and sensors on targets "<sensors>" reading "<readings>"
    When the temperature is read twice
    Then both samples read <degc> degC with a fresh timestamp each time
    And the helper logged "<found>"
    And the helper logged "reading sensor <sensor> (target <target>, the GPU)"

    Examples:
      | targets            | sensors | readings   | degc | found                                                                                    | sensor | target |
      | gpu                | 0       | 47         | 47.0 | targets: 0 gpu; sensors: 0 -> target 0                                                   | 0      | 0      |
      | none, gpu          | 0, 1    | 30, 52     | 52.0 | targets: 0 none, 1 gpu; sensors: 0 -> target 0, 1 -> target 1                            | 1      | 1      |
      | memory, board, gpu | 2, 1, 0 | 61, 35, 44 | 61.0 | targets: 0 memory, 1 board, 2 gpu; sensors: 0 -> target 2, 1 -> target 1, 2 -> target 0  | 0      | 2      |

  Scenario Outline: An answer that is not one GPU target with a sensor on it is refused, naming what was found
    Given a fake firmware with targets "<targets>" and sensors on targets "<sensors>" reading "<readings>"
    When the temperature is read 2 times
    Then no sample has a temperature
    And the helper logged once that the temperature control is off for this run, naming "<why>"
    And no sensor reading was asked

    Examples:
      | targets      | sensors | readings | why                                                                                      |
      | none, memory | 0, 1    | 30, 40   | no target is the GPU (targets: 0 none, 1 memory; sensors: 0 -> target 0, 1 -> target 1)  |
      | gpu, gpu     | 0, 1    | 30, 40   | several targets are the GPU (targets: 0 gpu, 1 gpu                                       |
      | gpu, memory  | 1       | 40       | no sensor names the GPU target 0                                                         |
      | gpu          | 1       | 40       | sensor 0 names a target that does not exist                                              |
      | unknown      | 0       | 40       | no target is the GPU (targets: 0 unknown                                                 |

  Scenario Outline: Counts of none, or beyond one instruction list's capacity, are refused before any further request
    Given a fake firmware that reports <targets> targets and <sensors> sensors
    When the temperature is read 2 times
    Then no sample has a temperature
    And the helper logged once that the temperature control is off for this run, naming "<why>"
    And only the counts request was sent

    Examples:
      | targets    | sensors | why                                                              |
      | 0          | 1       | the card reports 0 thermal targets and 1 sensors                 |
      | 1          | 0       | the card reports 1 thermal targets and 0 sensors                 |
      | 1          | 32      | 1 thermal targets and 32 sensors; one instruction list holds 32  |
      | 40         | 1       | 40 thermal targets and 1 sensors; one instruction list holds 32  |
      | 4294967294 | 1       | one instruction list holds 32                                    |

  Scenario: Counts that just fill one instruction list are accepted
    Given a fake firmware with a GPU target, a board target and 30 sensors, only sensor 29 on the GPU, reading 45
    When the temperature is read once
    Then the sample reads 45.0 degC

  Scenario Outline: A malformed answer to the discovery is refused
    Given a fake firmware with targets "gpu" and sensors on targets "0" reading "47" whose <opcode> instructions <fault>
    When the temperature is read 2 times
    Then no sample has a temperature
    And the helper logged once that the temperature control is off for this run, naming "<why>"

    Examples:
      | opcode | fault            | why                                   |
      | 0x101  | fail with 31     | (0x101) failed: INVALID_ARGUMENT (31) |
      | 0x101  | are not executed | (0x101) failed: not executed          |
      | 0x520  | fail with 31     | (0x520) failed: INVALID_ARGUMENT (31) |
      | 0x100  | fail with 31     | (0x100) failed: INVALID_ARGUMENT (31) |
      | 0x100  | write nothing    | (0x100) left availableTargets unwritten |
      | 0x500  | write nothing    | (0x500) left availableSensors unwritten |
      | 0x520  | write nothing    | (0x520) left targetIndex unwritten    |
      | 0x101  | write nothing    | no target is the GPU (targets: 0 unknown |
      | 0x1500 | write nothing    | (0x1500) left value unwritten         |
      | 0x520  | echo sensorIndex 7 | echoes sensorIndex 7, not 0         |
      | 0x101  | echo targetIndex 3 | echoes targetIndex 3, not 0         |
      | 0x1500 | echo opcode 0x520  | echoes opcode 0x520, not 0x1500     |
      | 0x1500 | echo sensorIndex 7 | (0x1500) echoes sensorIndex 7, not 0 |

  Scenario Outline: A malformed READING reply is refused after a discovery that passed
    Given a fake firmware with targets "gpu" and sensors on targets "0" reading "47" whose <opcode> instructions in the reading only <fault>
    When the temperature is read 2 times
    Then no sample has a temperature
    And the helper logged "reading sensor 0 (target 0, the GPU)"
    And the helper logged once that the temperature control is off for this run, naming "<why>"

    Examples:
      | opcode | fault              | why                                          |
      | 0x520  | echo sensorIndex 7 | instruction 0 (0x520) echoes sensorIndex 7, not 0 |
      | 0x101  | echo targetIndex 3 | instruction 1 (0x101) echoes targetIndex 3, not 0 |
      | 0x520  | write nothing      | instruction 0 (0x520) left targetIndex unwritten  |
      | 0x101  | write nothing      | target 0 is unknown: no longer the GPU            |

  Scenario: A late reply to an identical reading request passes every echo check and is taken
    Given a fake firmware with targets "gpu" and sensors on targets "0" whose readings go "45, 50" and whose second reading is answered with the first reading's reply
    When the temperature is read twice
    Then the samples read 45.0 and 45.0 degC
    And a reading request is identical to the one before it, byte for byte

  Scenario Outline: A reply that is not the answer to this request is refused
    Given a fake firmware with targets "gpu" and sensors on targets "0" reading "47" that <fault>
    When the temperature is read 2 times
    Then no sample has a temperature
    And the helper logged once that the temperature control is off for this run, naming "<why>"

    Examples:
      | fault                                                     | why                                         |
      | answers the reading with the map's reply                  | a reply to another request                  |
      | reports one more successful instruction than ran          | 3 successful instructions, not 2            |
      | reports one fewer successful instruction than ran         | 1 successful instructions, not 2            |
      | changes the instruction count in its reply                | 3 instructions in the reply, not 2          |
      | sends a short reply                                       | a reply of 1000 bytes, not 1432             |
      | names a wrong size in its control header                  | 0x20808513: a reply of 1000 bytes, not 1432 |

  Scenario: A firmware whose target types change after the open is caught at the next reading
    Given a fake firmware with targets "gpu, memory" and sensors on targets "0, 1" reading "47, 30"
    When the temperature is read once
    And the firmware now says the targets are "memory, gpu"
    And the temperature is read 2 more times
    Then the first sample read 47.0 degC and the others have no temperature
    And the helper logged once that the temperature control is off for this run, naming "no longer the GPU found at the open"

  Scenario: A firmware whose sensor moves to another target after the open is caught at the next reading
    Given a fake firmware with targets "gpu, memory" and sensors on targets "0, 1" reading "47, 30"
    When the temperature is read once
    And the firmware now says the sensors are on targets "1, 1"
    And the temperature is read 2 more times
    Then the first sample read 47.0 degC and the others have no temperature
    And the helper logged once that the temperature control is off for this run, naming "sensor 0 now names target 1"

  Scenario Outline: A reading is taken only inside the data file's temperature_plausible_c, edges included
    Given a fake firmware whose GPU sensor reads the data file's plausible <edge>, then one degree <beyond>
    When the temperature is read 3 times
    Then the first sample reads the plausible <edge> and the others have no temperature
    And the helper logged once that the temperature control is off for this run, naming "outside"

    Examples:
      | edge    | beyond |
      | maximum | more   |
      | minimum | less   |

  Scenario: The discovery's raw replies are logged in hex, on stderr and in the trace
    Given a trace file
    And a fake firmware with targets "none, gpu" and sensors on targets "0, 1" reading "30, 52"
    When the temperature is read twice
    Then the helper logged "counts reply to 0x20808513: [0] 0x100 result 0 executed 1 operands 0x00000002 0x00000000"
    And the helper logged "[1] 0x101 result 0 executed 1 operands 0x00000001 0x00000001"
    And the helper logged the reading reply once
    And the trace has one temp_control_reply line each for the counts, the map and the reading, with eight operand words per instruction

  Scenario: A firmware with no GPU target fails closed: the guard's INIT is refused by R4
    Given a temperature-only guard for the card "10de:2c05" on a fake firmware with targets "none, memory" and sensors on targets "0, 1"
    When the guard waits for its first readings
    Then the guard refuses the run by rule R4 before it starts
    And the helper logged once that the temperature control is off for this run, naming "no target is the GPU"

  Scenario: NOT_SUPPORTED from the physical control falls back to 0x20800513, once, and keeps it
    Given a fake firmware that refuses 0x20808513 with RPC result 86 and reads 51 degC through 0x20800513
    When the temperature is read twice
    Then both samples read 51.0 degC with a fresh timestamp each time
    And the controls sent were 0x20808513, 0x20800513, 0x20800513, 0x20800513, 0x20800513

  Scenario: NOT_SUPPORTED from both controls turns the path off with one log line
    Given a fake GSP that refuses every temperature control with RPC result 86
    When the temperature is read 3 times
    Then no sample has a temperature
    And the helper logged once that the temperature control is off for this run, naming "NOT_SUPPORTED (86)"

  Scenario: A bad status word with RPC success turns the path off
    Given a fake GSP whose temperature reply has status word 58 in its control header
    When the temperature is read 2 times
    Then no sample has a temperature
    And the helper logged once that the temperature control is off for this run, naming "INVALID_PARAM_STRUCT (58)"

  Scenario: A failed reading instruction counts as a failure
    Given a fake firmware with targets "gpu" and sensors on targets "0" reading "47" whose 0x1500 instructions fail with 31
    When the temperature is read 2 times
    Then no sample has a temperature
    And the helper logged once that the temperature control is off for this run, naming "(0x1500) failed: INVALID_ARGUMENT (31)"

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
