Feature: submit takes the far field the way the solver does
  `emfdtd --far-field MODE[:GHZ,...]` is shorthand for the settings far_field_mode and far_field_ghz. A script
  written with the solver's spelling failed at submit (2026-12-22, docs/PLAN.md "Reliability findings"), so
  submit takes the same flag, with the solver's rule that a far field is field data.

  Scenario: A mode alone becomes the mode setting
    When submit is given "--far-field resonance --keep-fields"
    Then the job's settings have far_field_mode "resonance" and no far_field_ghz
    And the worker's command line sets far_field_mode=resonance

  Scenario: A mode with frequencies becomes both settings
    When submit is given "--far-field list:2.402,2.44 --keep-fields"
    Then the job's settings have far_field_mode "list" and far_field_ghz "2.402,2.44"

  Scenario: A far field without kept fields is refused, as the solver refuses it
    When submit is given "--far-field resonance"
    Then submit refuses it because a far field needs --keep-fields

  Scenario: The flag and a far_field_mode setting together are refused
    When submit is given "--far-field resonance --keep-fields --set far_field_mode=even"
    Then submit refuses it because the far field is given twice
