Feature: The card guard: the eGPU's power and temperature watched during a run, and a safe stop on an anomaly

  The helper samples the card's GSP shared data page (card_power_page) once a second, writes every sample as one JSON
  line to the run folder's card_sensors.jsonl (and to the trace when EMFDTD_TINYGPU_TRACE is set), and judges it by
  the rules R1-R6 with limits from data/card_guard.json (one entry per card model, each value with a source; the page's
  own live power limit takes precedence over the data file's rating). A STOP rides on the next STEP reply as integer
  words; the helper still serves SAVE, SENSORS and QUIT after it, and refuses further STEPs after a grace. A stop does
  not remove power from the card: every alarm tells the person to switch the enclosure OFF and check the power plug.
  The software cannot see a melting connector (one 12 V pin overheating while the board's total power stays normal).
  These scenarios use a fake sensor source, a fake clock and the reference device; no card is opened.

  # ---- the sample stream ----------------------------------------------------------------------------------------

  Scenario: A sample becomes one JSON line with the time, watts, degrees, P-state, limit, clock cuts and source
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the page reads average 252.3 W, instant 280.1 W, 61.5 degC, P-state P0, limit 300.0 W and clocks cut "software power cap"
    When the guard samples at 12.0 s while stepping
    Then the stream's last line has avg_w 252.3, inst_w 280.1, degc 61.5, pstate "P0", limit_w 300.0, limit_source "page", source "page" and t_s 12.0
    And the stream's last line has clocks_cut "software power cap" and a unix_s time

  Scenario: A section the firmware has not written is left out of the line, never written as 0
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the page reads average 252.3 W with no temperature and no P-state
    When the guard samples at 1.0 s while stepping
    Then the stream's last line has no "degc", no "pstate" and no "inst_w"
    And the stream's last line has avg_w 252.3

  Scenario: Without the page's own limit the data file's rating applies, and the line says which
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the page reads average 100.0 W and 50.0 degC with no limit
    When the guard samples at 1.0 s while stepping
    Then the stream's last line has limit_w 300.0 and limit_source "data"

  Scenario: Each sample is also a line in the trace when the trace is on
    Given the trace is on
    And a guard for the card "10de:2c05" writing its stream to a file
    And the page reads average 100.0 W and 50.0 degC with no limit
    When the guard samples at 1.0 s while stepping
    Then the trace has a "card_sample" line with avg_w 100.0 and degc 50.0

  Scenario: The stream is appended to, so a resumed run keeps the lines of its first part
    Given a stream file that already holds 2 lines
    And a guard for the card "10de:2c05" writing its stream to that file
    And the page reads average 100.0 W and 50.0 degC with no limit
    When the guard samples at 1.0 s while stepping
    Then the stream file holds 3 lines

  Scenario: A stream file that cannot be written is said once and the guard goes on judging
    Given a guard for the card "10de:2c05" writing its stream into a folder that does not exist
    And the page reads average 400.0 W and 50.0 degC with no limit
    When the guard samples at 1.0, 2.0 and 3.0 s while stepping
    Then the helper said once that the stream could not be written
    And the guard's verdict is a STOP by rule R1

  Scenario: The guard samples once a period, however many requests arrive
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the page reads average 100.0 W and 50.0 degC with no limit
    When the guard is ticked at 1.0, 1.2, 1.4, 1.9 and 2.0 s while stepping
    Then the stream file holds 2 lines

  # ---- the rules --------------------------------------------------------------------------------------------------

  Scenario: R1, average power above 1.10 x the limit for 3 readings in a row, stops the run; 2 readings do not
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the page's power limit is 300.0 W
    When the page reads 331.0 W at 1.0 s and 332.0 W at 2.0 s
    Then the guard has no verdict
    When the page reads 333.0 W at 3.0 s
    Then the guard's verdict is a STOP by rule R1 with watts_x10 3330

  Scenario: R1 counts one firmware reading once, however often it is looked at
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the page's power limit is 300.0 W
    And the page reads 340.0 W once and the firmware writes nothing new after it
    When the guard samples at 1.0, 2.0 and 3.0 s while idle
    Then the guard has no verdict

  Scenario: R1, a reading under the threshold starts the count again
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the page's power limit is 300.0 W
    When the page reads 331.0 W at 1.0 s and 332.0 W at 2.0 s
    And the page reads 320.0 W at 3.0 s
    And the page reads 331.0 W at 4.0 s and 332.0 W at 5.0 s
    Then the guard has no verdict

  Scenario: The page's live power limit takes precedence over the data file's rating
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the page's power limit is 250.0 W
    When the page reads 280.0 W at 1.0 s and 281.0 W at 2.0 s
    And the page reads 282.0 W at 3.0 s
    Then the guard's verdict is a STOP by rule R1 with watts_x10 2820

  Scenario: R2, the card's maximum temperature stops the run; 5 degrees below it warns once
    Given a guard for the card "10de:2c05" writing its stream to a file
    When the page reads 82.0 degC at 1.0 s
    Then the guard has no verdict
    And the guard warned 0 times
    When the page reads 83.5 degC at 2.0 s
    And the page reads 84.0 degC at 3.0 s
    Then the guard warned 1 time, by rule R2 with degc_x10 835
    When the page reads 88.0 degC at 4.0 s
    Then the guard's verdict is a STOP by rule R2 with degc_x10 880

  Scenario: R3, the firmware cutting clocks for thermal slowdown warns once; still cut after 30 s it stops
    Given a guard for the card "10de:2c05" writing its stream to a file
    When the page reads clocks cut "hardware thermal slowdown" every second from 1.0 s to 30.0 s
    Then the guard warned 1 time, by rule R3
    And the guard has no verdict
    When the page reads clocks cut "hardware thermal slowdown" at 31.0 s
    Then the guard's verdict is a STOP by rule R3

  Scenario: R3, a thermal cut that clears starts the 30 s again
    Given a guard for the card "10de:2c05" writing its stream to a file
    When the page reads clocks cut "software thermal slowdown" every second from 1.0 s to 20.0 s
    And the page reads clocks cut "none" at 21.0 s
    And the page reads clocks cut "software thermal slowdown" every second from 22.0 s to 45.0 s
    Then the guard has no verdict
    And the guard warned 2 times, by rule R3

  Scenario: R3 is not set off by a power cap, which is the firmware doing its job
    Given a guard for the card "10de:2c05" writing its stream to a file
    When the page reads clocks cut "software power cap" every second from 1.0 s to 40.0 s
    Then the guard has no verdict
    And the guard warned 0 times

  Scenario: R4, readings that stop changing for 5 s during a run stop it
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the page reads 100.0 W at 1.0 s
    When the firmware writes nothing new and the guard samples every second from 2.0 s to 5.0 s while stepping
    Then the guard has no verdict
    When the guard samples at 6.0 s while stepping
    Then the guard's verdict is a STOP by rule R4

  Scenario: R4, a long request is not a stale page when the firmware went on writing meanwhile
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the page reads 100.0 W at 1.0 s
    When the page reads 101.0 W at 31.0 s while stepping
    Then the guard has no verdict

  Scenario: R4 is not judged before the run starts (no INIT yet)
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the page reads 100.0 W at 1.0 s
    When the firmware writes nothing new and the guard samples every second from 2.0 s to 20.0 s while idle
    Then the guard has no verdict

  Scenario: R4 is judged after every request of a run, a save or a field read as well as a step
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the run has started
    And the page reads 100.0 W at 1.0 s
    When the firmware writes nothing new and the guard samples every second from 2.0 s to 6.0 s while idle
    Then the guard's verdict is a STOP by rule R4

  # ---- review fixes: the guard must never fail open -------------------------------------------------------------

  Scenario: A STOP is delivered even when its log line cannot be written (stderr gone, or a full disk)
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the helper's log raises OSError from now on
    When the page reads 95.0 degC at 1.0 s
    Then the next STEP words are a STOP by rule 2
    And STEPs are refused once the stop's grace has passed

  Scenario: A guard whose judging fails while its log raises still stops by R4
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the page reads 100.0 W at 1.0 s
    And the guard's judging raises from now on
    And the helper's log raises OSError from now on
    When the guard samples every second from 2.0 s to 6.0 s while stepping
    Then the next STEP words are a STOP by rule 4

  Scenario Outline: A data file with a rule value of the wrong type or out of range is refused before the card opens (R0)
    Given a copy of the project's data file whose rule <rule> is <value>
    And a card record with card_power_page on for the PCI device "10de:2c05"
    When the guard is armed for it with that data file
    Then the arming refuses by rule R0 naming "<rule>"

    Examples:
      | rule                     | value |
      | stale_stop_s             | null  |
      | power_over_limit_factor  | "x"   |
      | sample_period_s          | 0     |
      | required_sections        | []    |
      | thermal_cut_reasons      | 5     |
      | power_over_limit_samples | 2.5   |
      | collapse_fraction        | 1.5   |

  Scenario: A card entry whose figures are out of range is refused before the card opens (R0)
    Given a copy of the project's data file whose card "10de:2c05" has board power -1
    And a card record with card_power_page on for the PCI device "10de:2c05"
    When the guard is armed for it with that data file
    Then the arming refuses by rule R0 naming "board_power_w"

  Scenario: Any error from the guard's sampling during a run becomes an R4 STOP on the STEP reply, never only a log line
    Given a server whose device's guard raises when it samples, after the run has started
    When a STEP is answered
    Then its guard words are a STOP by rule 4

  Scenario: An alarm is queued before its line is logged, and a log that raises any error loses nothing
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the helper's log notes whether each alarm was already queued, then raises RuntimeError
    When the page reads 95.0 degC at 1.0 s
    Then the STOP was already queued when its line was logged
    And the next STEP words are a STOP by rule 2

  Scenario: After INIT, R4 judges the samples of requests that are not steps, and the SENSORS reply carries the STOP
    Given a server on a guarded device whose page stops changing right after INIT
    When INIT is answered, then only FIELD requests for 6 seconds
    Then the SENSORS reply carries the guard's STOP by rule 4

  Scenario Outline: An R0 refusal's words say its cause, so emfdtd's last line says what to do
    Given <record>
    When the guard is armed for it <how>
    Then the refusal's words carry the cause "<cause>"

    Examples:
      | record                                                                  | how                     | cause            |
      | a card record with card_power_page on for the PCI device "10de:ffff"    | with the project's data | model missing    |
      | a card record with card_power_page on for the PCI device "10de:2c05"    | with no data file       | reinstall emfdtd |
      | a card record with card_power_page on for the PCI device "10de:2c05"    | with a broken data file | fix the data     |

  # ---- review fixes: readings that cannot be right ------------------------------------------------------------

  Scenario: A page of zeros whose timestamps move is not a reading: R4 stops the run
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the page reads average 0.0 W and 0.0 degC with no limit
    When the guard samples every second from 1.0 s to 6.0 s while stepping
    Then the guard's verdict is a STOP by rule R4
    And the helper said a reading was implausible

  Scenario: A temperature outside -40..150 degC is not a reading
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the page reads average 100.0 W and 400.0 degC with no limit
    When the guard samples every second from 1.0 s to 6.0 s while stepping
    Then the guard's verdict is a STOP by rule R4
    And the stream's last line has no "degc"

  Scenario: A power above the plausible bound is not a reading
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the page reads average 5000.0 W and 50.0 degC with no limit
    When the guard samples every second from 1.0 s to 6.0 s while stepping
    Then the guard's verdict is a STOP by rule R4

  Scenario: A live power limit far above the card's rating is clamped to the data file's bound, and R1 still works
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the page's power limit is 1000000.0 W
    When the page reads 400.0 W at 1.0 s and 401.0 W at 2.0 s
    And the page reads 402.0 W at 3.0 s
    Then the guard's verdict is a STOP by rule R1
    And the stream's last line has limit_source "clamped"
    And the helper said the live limit was clamped

  Scenario: R5's baseline is a bounded window of the run's latest stepping samples
    Given a guard for the card "10de:2c05" writing its stream to a file
    When the page reads 200.0 W every second from 1.0 s to 1000.0 s while stepping
    Then the guard keeps no more stepping samples than the data file's collapse_window_samples

  # ---- review fixes: a STOP is never lost at the start or the end of a run ------------------------------------

  Scenario: A first reading already over the card's maximum refuses INIT
    Given the reference helper with a fake card "10de:2c05" whose temperature reaches 90.0 degC at the first sample
    When a run is set up
    Then INIT is refused with the guard status and rule 2

  Scenario: A STOP found after the last STEP is carried by the SENSORS reply
    Given the reference helper with a fake card "10de:2c05" whose temperature reaches 90.0 degC at the fourth sample
    When a run is set up and stepped once
    And a field is read
    Then the SENSORS reply carries a STOP by rule 2

  # ---- review fixes: a refusal before the card opens says what to do ------------------------------------------

  Scenario: The refusal of a card with no sensor switch puts the setup command first and guard_unwatched last
    Given a card record with no switches for the PCI device "10de:2c05"
    When the guard is armed for it
    Then the refusal's words say it was refused before the card was opened
    And the refusal's message starts with "scripts/tinygpu/setup.sh --card UUID --override card_temp_control=on"
    And the refusal's message names guard_unwatched only as the last resort
    And the refusal's words carry no page hint

  Scenario: The refusal of an Ada card with no sensor switch points to card_power_page, the full guard there
    Given a card record with no switches for the PCI device "10de:2803"
    When the guard is armed for it
    Then the refusal's message starts with "scripts/tinygpu/setup.sh --card UUID --override card_power_page=on"
    And the refusal's words carry the page hint

  Scenario: An Ada card record with card_power_page arms the full guard, power and temperature, never "temperature only"
    Given a card record with card_power_page on for the PCI device "10de:2803"
    When the guard is armed for it
    Then the guard watches it through the page, with the card's 165 W and 90 degC
    And a guard on that page stops by R1 on 200 W, its words and summary not marked temperature only

  Scenario: A card that runs unwatched says so in its summary line
    Given the reference helper with a fake card "10de:2c05" whose record says guard_unwatched
    When a run is set up and stepped once
    Then the SENSORS lines include "card guard: OFF (guard_unwatched)"

  Scenario: R4, a temperature that stops changing while the power still moves stops the run too
    Given a guard for the card "10de:2c05" writing its stream to a file
    When the power moves every second from 1.0 s to 7.0 s while the temperature was written only at 1.0 s
    Then the guard's verdict is a STOP by rule R4

  Scenario: A guard whose own judging fails stays closed: R4 stops the run when no sample was judged for 5 s
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the page reads 100.0 W at 1.0 s
    And the guard's judging raises from now on
    When the guard samples every second from 2.0 s to 5.0 s while stepping
    Then the guard has no verdict
    When the guard samples at 6.0 s while stepping
    Then the guard's verdict is a STOP by rule R4
    And the helper said that the guard could not judge a sample

  Scenario: A section whose timestamp says it is being written is not counted as fresh
    Given a guard for the card "10de:2c05" writing its stream to a file
    And the page reads 100.0 W at 1.0 s
    When the power section's timestamp reads all ones, as one being written, every second from 2.0 s to 6.0 s while stepping
    Then the guard's verdict is a STOP by rule R4

  Scenario: R5, power collapsing under 10 % of the run's median for 3 s while the solver steps warns
    Given a guard for the card "10de:2c05" writing its stream to a file
    When the page reads 200.0 W every second from 1.0 s to 12.0 s while stepping
    And the page reads 15.0 W every second from 13.0 s to 15.0 s while stepping
    Then the guard has no verdict
    And the guard warned 0 times
    When the page reads 15.0 W at 16.0 s while stepping
    Then the guard warned 1 time, by rule R5 with watts_x10 150
    And the guard has no verdict

  Scenario: R6, the temperature's rate of rise is recorded, never acted on
    Given a guard for the card "10de:2c05" writing its stream to a file
    When the page reads 40.0 degC at 1.0 s
    And the page reads 46.0 degC at 3.0 s
    Then the stream's last line has degc_per_s 3.0
    And the guard has no verdict
    And the guard warned 0 times

  Scenario: Every alarm the helper logs tells the person to switch the enclosure off and check the power plug
    Given a guard for the card "10de:2c05" writing its stream to a file
    When the page reads 83.5 degC at 1.0 s
    And the page reads 88.0 degC at 2.0 s
    Then every alarm line the helper logged says "switch the enclosure OFF and check the power plug"
    And the stream has an alarm line for rule R2 with action "warn" and one with action "stop"

  # ---- the data file and what arms the guard ---------------------------------------------------------------------

  Scenario: The data file holds the RTX 5070 Ti's figures from NVIDIA's spec page and marks every rule value provisional
    Given the project's data file data/card_guard.json
    Then the card "10de:2c05" has board power 300 W and maximum temperature 88 degC, each with a source naming nvidia.com
    And every rule value has a source and is marked provisional

  Scenario: A card with the power page on but no entry in the data file is refused before it is opened (rule R0)
    Given a card record with card_power_page on for the PCI device "10de:ffff"
    When the guard is armed for it
    Then the arming refuses by rule R0 naming "no entry for 10de:ffff"

  Scenario: A card with no sensor source and no opt-in is refused before it is opened (rule R4)
    Given a card record with no switches for the PCI device "10de:2c05"
    When the guard is armed for it
    Then the arming refuses by rule R4 naming "guard_unwatched"

  Scenario: A card whose record says it has no sensors runs unwatched, and says so
    Given a card record with guard_unwatched on for the PCI device "10de:2c05"
    When the guard is armed for it
    Then the guard is off, logged as "card guard: OFF for this card (guard_unwatched: no power or temperature readings)"

  Scenario: The unwatched opt-in is refused for a card whose sensors are on
    When the overrides card_power_page and guard_unwatched are installed together
    Then the install refuses naming "guard_unwatched cannot be used with card_power_page"

  Scenario: No data file given is a refusal for a card, never an unwatched run (rule R0)
    Given a card record with card_power_page on for the PCI device "10de:2c05"
    When the guard is armed for it with no data file
    Then the arming refuses by rule R0 naming "no card guard data"

  # ---- the protocol -----------------------------------------------------------------------------------------------

  Scenario: Every STEP reply carries the guard's words after the port words, none when all is well
    Given the reference helper with a fake card "10de:2c05" whose readings are normal
    When a run is set up and stepped once
    Then the STEP reply ends with the guard words version 1, action none

  Scenario: A STOP rides on the next STEP reply, and SAVE, SENSORS and QUIT are still served
    Given the reference helper with a fake card "10de:2c05" whose temperature reaches 90.0 degC at the fifth sample
    When a run is set up and stepped 3 times
    Then the last STEP reply ends with the guard words version 1, action stop, rule 2, degc_x10 900
    And SAVE and SENSORS are answered OK after it
    And the SENSORS lines include "card guard: STOP by R2"
    And QUIT ends the helper with status 0

  Scenario: STEPs after the stop's grace are refused with the guard status and the stop's words
    Given the reference helper with a fake card "10de:2c05" whose temperature reaches 90.0 degC at the fifth sample
    When a run is set up and stepped 3 times
    And the run is stepped until the stop's grace has passed
    Then the next STEP is refused with the guard status and rule 2

  Scenario: A page that never fills refuses INIT with the guard status, rule R4
    Given the reference helper with a fake card "10de:2c05" whose page never fills
    When a run is set up
    Then INIT is refused with the guard status and rule 4
    And QUIT ends the helper with status 0

  Scenario: A warning is delivered once, on one STEP reply
    Given the reference helper with a fake card "10de:2c05" whose temperature reaches 84.0 degC at the fourth sample
    When a run is set up and stepped 4 times
    Then exactly one STEP reply carried a warning, by rule 2

  Scenario: A card refused before it is opened answers the first request with the guard status
    Given the reference helper with a fake card "10de:2c05" whose record has no sensor source
    When HELLO is sent
    Then HELLO is refused with the guard status and rule 4

  Scenario: HELLO says whether the card guard watches the card, so emfdtd knows a lost end-of-run reply matters
    Given a device with no card guard, and one with a guard
    Then HELLO's guard field is "off" for the first and "armed" for the second

  Scenario: The fake sensor hook needs EMFDTD_TINYGPU_TESTING=1
    Given the fake sensor hook is set without EMFDTD_TINYGPU_TESTING
    When the reference device is opened
    Then the open raises naming "EMFDTD_TINYGPU_TESTING=1"
