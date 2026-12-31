Feature: The card guard's TEST data file may only tighten the installed one
  For the attended forced-STOP sessions emfdtd may hand the helper a TEST copy of data/card_guard.json
  (EMFDTD_CARD_GUARD_TEST_DATA with EMFDTD_TINYGPU_TESTING=1; docs/tinygpu.md, "Card guard"). The helper loads both
  files when it arms the guard, before the card is opened, and uses the TEST copy only if it is no looser than the
  installed file in every value: limits, factors, sample counts, durations, periods and grace at or below the
  installed ones (the warning margin and the collapse fraction at or above), the two values with no safe direction
  equal, the required sections and the counted clock-cut reasons a superset, the plausible temperature range
  inside the installed one, and exactly the installed set of cards and fields. Anything else is refused by rule R0
  naming the value and the TEST file (the 2026-12-30 review: a TEST file could raise a card's rating to 2000 W and
  switch R4 off). These scenarios arm the real guard on copies of the project's data file; no card is opened.

  Scenario Outline: A TEST copy looser than the installed file in one rule value is refused before the card opens (R0)
    Given a card record with card_power_page on for the PCI device "10de:2803"
    And a TEST copy of the installed data file whose rule <rule> is <value>
    When the guard is armed with the installed data file and that TEST copy
    Then the arming refuses by rule R0 naming "<rule>" and the TEST copy
    And the refusal's words say the TEST data file is the one to fix

    Examples:
      | rule                         | value                                            |
      | sample_period_s              | 2.0                                              |
      | power_over_limit_factor      | 1.2                                              |
      | power_over_limit_samples     | 4                                                |
      | temperature_warn_below_max_c | 4.0                                              |
      | thermal_cut_stop_s           | 31.0                                             |
      | thermal_cut_reasons          | ["software thermal slowdown"]                    |
      | stale_stop_s                 | 6.0                                              |
      | first_sample_wait_s          | 6.0                                              |
      | required_sections            | ["avg_power"]                                    |
      | collapse_fraction            | 0.05                                             |
      | collapse_s                   | 4.0                                              |
      | collapse_baseline_samples    | 11                                               |
      | stop_grace_s                 | 11.0                                             |
      | temp_control_timeout_s       | 3.0                                              |
      | temp_control_drain_s         | 9.0                                              |
      | temp_control_drain_s         | 11.0                                             |
      | page_control_timeout_s       | 11.0                                             |
      | collapse_window_samples      | 599                                              |
      | collapse_window_samples      | 601                                              |
      | power_plausible_factor       | 2.5                                              |
      | limit_clamp_factor           | 1.3                                              |
      | temperature_plausible_c      | [-41.0, 150.0]                                   |
      | temperature_plausible_c      | [-40.0, 151.0]                                   |

  Scenario Outline: A TEST copy that raises a card's figure is refused before the card opens (R0)
    Given a card record with card_power_page on for the PCI device "10de:2803"
    And a TEST copy of the installed data file whose card "<card>" has <field> <value>
    When the guard is armed with the installed data file and that TEST copy
    Then the arming refuses by rule R0 naming "<field>" and the TEST copy

    Examples:
      | card      | field          | value |
      | 10de:2803 | board_power_w  | 166   |
      | 10de:2803 | max_gpu_temp_c | 91    |
      | 10de:2c05 | board_power_w  | 301   |

  Scenario Outline: A TEST copy whose fields differ from the installed file's is refused, unknown fields included (R0)
    Given a card record with card_power_page on for the PCI device "10de:2803"
    And a TEST copy of the installed data file with <change>
    When the guard is armed with the installed data file and that TEST copy
    Then the arming refuses by rule R0 naming "<named>" and the TEST copy

    Examples:
      | change                                   | named         |
      | a card the installed file lacks          | 10de:ffff     |
      | the RTX 5070 Ti's entry removed          | 10de:2c05     |
      | an unknown top-level field               | extra_field   |
      | an unknown rule                          | new_rule      |
      | an unknown field in a rule entry         | stale_stop_s  |
      | an unknown field in a card entry         | 10de:2803     |
      | an unknown field in a card figure        | board_power_w |
      | another schema number                    | schema        |

  Scenario: The 2026-12-30 review's loose TEST file (2000 W, 130 degC, R4 on the P-state only) is refused (R0)
    Given a card record with card_power_page on for the PCI device "10de:2803"
    And a TEST copy of the installed data file with every value of the review's loose example
    When the guard is armed with the installed data file and that TEST copy
    Then the arming refuses by rule R0 naming "the TEST data file" and the TEST copy

  Scenario: A TEST copy no looser in any value and tighter in some is used, and the helper says so
    Given a card record with card_power_page on for the PCI device "10de:2803"
    And a TEST copy of the installed data file whose card "10de:2803" has max_gpu_temp_c 40
    And the TEST copy's rule stale_stop_s is 3.0
    When the guard is armed with the installed data file and that TEST copy
    Then the guard is armed with the card's maximum 40 degC and the TEST copy's stale_stop_s 3.0
    And the helper logged that the TEST data file is used, no looser than the installed one

  Scenario: A TEST copy identical to the installed file is used
    Given a card record with card_power_page on for the PCI device "10de:2c05"
    And a TEST copy of the installed data file unchanged
    When the guard is armed with the installed data file and that TEST copy
    Then the guard is armed with the card's maximum 88 degC

  Scenario: A TEST copy without EMFDTD_TINYGPU_TESTING=1 in the helper's environment is refused, never ignored (R0)
    Given a card record with card_power_page on for the PCI device "10de:2803"
    And a TEST copy of the installed data file unchanged
    When the guard is armed with the installed data file and that TEST copy without EMFDTD_TINYGPU_TESTING=1
    Then the arming refuses by rule R0 naming "EMFDTD_TINYGPU_TESTING=1" and the TEST copy

  Scenario: An invalid TEST copy is refused naming the TEST copy, not the installed file (R0)
    Given a card record with card_power_page on for the PCI device "10de:2803"
    And a TEST copy of the installed data file whose rule stale_stop_s is null
    When the guard is armed with the installed data file and that TEST copy
    Then the arming refuses by rule R0 naming "stale_stop_s" and the TEST copy
    And the refusal's words say the TEST data file is the one to fix

  Scenario: An invalid installed file is refused naming the installed file, even with a valid TEST copy (R0)
    Given a card record with card_power_page on for the PCI device "10de:2803"
    And a broken installed data file whose rule stale_stop_s is null
    And a TEST copy of the installed data file unchanged
    When the guard is armed with the broken installed file and that TEST copy
    Then the arming refuses by rule R0 naming the broken installed file
    And the refusal's words say the installed data file is the one to fix

  Scenario: Every rule value has a declared direction for the TEST check, and only the rule values do
    Given the guard module
    Then its TEST directions name exactly the rule values the data file must hold

  Scenario Outline: A data file of the wrong JSON shape is an R0 refusal naming its cause, never an error
    Given a card record with card_power_page on for the PCI device "10de:2803"
    And <which> written as <shape>
    When the guard is armed with the files of the scenario
    Then the arming refuses by rule R0 for <which>, with the cause flag that names it

    Examples:
      | which                  | shape                          |
      | the installed file     | a top-level list               |
      | the installed file     | a card entry that is a string  |
      | the installed file     | rules that are a list          |
      | the installed file     | cards that are a list          |
      | the installed file     | a card figure that is a number |
      | the installed file     | a rule entry that is a number  |
      | the installed file     | a top-level number             |
      | the TEST copy          | a top-level list               |
      | the TEST copy          | a card entry that is a string  |
      | the TEST copy          | rules that are a list          |
      | the TEST copy          | cards that are a list          |
      | the TEST copy          | a card figure that is a number |
      | the TEST copy          | a rule entry that is a number  |
      | the TEST copy          | the status text that is a list |
