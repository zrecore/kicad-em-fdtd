Feature: A job with an estimate goes where it finishes soonest, and a quick check goes ahead of its owner's long jobs

  Background:
    Given a scheduler with a worker "win" offering an RTX at 2000 Mcells/s and a Radeon at 200 Mcells/s

  # Soonest finish

  Scenario: A small job goes to the idle Radeon while the RTX is busy for an hour
    Given the RTX runs a job that needs about 60 more minutes
    When "client:alice" submits a job of 1e10 cell-steps and its input arrives
    And offers are made
    Then the job runs on the Radeon
    And its reason says it finishes soonest there

  Scenario: A large job waits for the RTX that frees in 5 minutes instead of taking the Radeon for 50
    Given the RTX runs a job that needs about 5 more minutes
    When "client:alice" submits a job of 4.8e11 cell-steps and its input arrives
    And offers are made
    Then the job is queued with a reason saying "frees in about 5 min"
    And the Radeon is idle

  Scenario: Jobs already waiting for the RTX are counted, so a later one takes the idle Radeon
    Given the RTX runs a job that needs about 5 more minutes
    When "client:alice" submits 4 jobs of 7.68e10 cell-steps and their inputs arrive
    And offers are made
    Then 3 jobs wait for the RTX and the last one runs on the Radeon

  Scenario: A job without an estimate takes the fastest idle device as before
    Given the RTX runs a job that needs about 5 more minutes
    When "client:alice" submits a job without an estimate and its input arrives
    And offers are made
    Then the job runs on the Radeon

  Scenario: A running job without an estimate is not counted on to free its device soon
    Given the RTX runs a job without an estimate
    When "client:alice" submits a job of 4.8e11 cell-steps and its input arrives
    And offers are made
    Then the job runs on the Radeon

  Scenario: A job held by its checkpoint never moves to another device
    Given the RTX runs a job that needs about 60 more minutes
    And a job of "client:alice" holds a checkpoint on the RTX of "win"
    When offers are made
    Then the held job is still queued and the Radeon is idle

  # Quick checks first

  Scenario: A quick check goes ahead of its owner's longer jobs
    When "client:alice" submits a job of 2e13 cell-steps and its input arrives
    And "client:alice" submits a job of 1e10 cell-steps and its input arrives
    And the RTX is the only device and offers are made
    Then the second job runs and the first is queued
    And the second job's reason says "quick check: ahead of 1 longer job"

  Scenario: A long job that has waited past the limit keeps its place
    When "client:alice" submits a job of 2e13 cell-steps submitted 3 hours ago and its input arrives
    And "client:alice" submits a job of 1e10 cell-steps and its input arrives
    And the RTX is the only device and offers are made
    Then the first job runs and the second is queued

  Scenario: The threshold of a quick check is a setting
    Given quick checks are jobs of at most 0 minutes
    When "client:alice" submits a job of 2e13 cell-steps and its input arrives
    And "client:alice" submits a job of 1e10 cell-steps and its input arrives
    And the RTX is the only device and offers are made
    Then the first job runs and the second is queued

  Scenario: Quick checks can be switched off, dry runs included
    Given quick checks are jobs of at most 0 minutes
    And the worker "win" offers only a CPU slot at 10 Mcells/s
    When "client:alice" submits a CPU job of 2e13 cell-steps and its input arrives
    And "client:alice" submits a dry-run job and its input arrives
    And offers are made
    Then the first job runs and the second is queued

  Scenario: The placement note is cleared when the job is done
    Given the RTX runs a job that needs about 60 more minutes
    When "client:alice" submits a job of 1e10 cell-steps and its input arrives
    And offers are made
    And the job finishes
    Then its reason is empty

  Scenario: The coordinator takes the two settings from serve
    Then serve's --quick-minutes and --long-wait-minutes reach the scheduler
