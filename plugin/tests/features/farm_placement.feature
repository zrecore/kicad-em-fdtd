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

  # Without an estimate (2026-12-06: seven unpinned coupon runs sent with --no-estimate went to the idle
  # Radeon, ten times slower than the busy RTX; docs/lessons.md 40)

  Scenario: A job without an estimate waits for a busy device rather than take one far slower
    Given the RTX runs a job that needs about 5 more minutes
    When "client:alice" submits a job without an estimate and its input arrives
    And offers are made
    Then the job is queued with a reason saying "no estimate"
    And its reason names the RTX, the Radeon and both ways out
    And the Radeon is idle

  Scenario: A job without an estimate takes a slower device within the allowed slowdown
    Given a job without an estimate may take a device up to 20 times slower
    And the RTX runs a job that needs about 5 more minutes
    When "client:alice" submits a job without an estimate and its input arrives
    And offers are made
    Then the job runs on the Radeon

  Scenario: The slowdown rule can be switched off
    Given a job without an estimate may take a device up to 0 times slower
    And the RTX runs a job that needs about 5 more minutes
    When "client:alice" submits a job without an estimate and its input arrives
    And offers are made
    Then the job runs on the Radeon

  Scenario: A job without an estimate pinned to the Radeon runs there
    Given the RTX runs a job that needs about 5 more minutes
    When "client:alice" submits a job without an estimate pinned to "win:Radeon" and its input arrives
    And offers are made
    Then the job runs on the Radeon

  Scenario: A job without an estimate takes the Radeon when it is the only device left
    Given the RTX is gone
    When "client:alice" submits a job without an estimate and its input arrives
    And offers are made
    Then the job runs on the Radeon

  Scenario: A job without an estimate takes the RTX when both are idle
    When "client:alice" submits a job without an estimate and its input arrives
    And offers are made
    Then the job runs on the RTX

  Scenario: A dry run takes the idle slower CPU slot: it has no steps to weigh
    Given CPU slots on "mac" at 50 Mcells/s, busy, and on "pc" at 5 Mcells/s, idle
    When "client:alice" submits a dry-run job and its input arrives
    And offers are made
    Then the job runs on the CPU slot of "pc"

  Scenario: A task job takes the idle slower CPU slot: Mcells/s says nothing about a build
    Given CPU slots on "mac" at 50 Mcells/s, busy, and on "pc" at 5 Mcells/s, idle
    When "client:alice" submits a task job and its input arrives
    And offers are made
    Then the job runs on the CPU slot of "pc"

  Scenario: A CPU solve without an estimate waits for the much faster CPU slot
    Given CPU slots on "mac" at 50 Mcells/s, busy, and on "pc" at 5 Mcells/s, idle
    When "client:alice" submits a CPU job without an estimate and its input arrives
    And offers are made
    Then the job is queued with a reason saying "no estimate"

  Scenario: A running job without an estimate is not counted on to free its device soon
    Given the RTX runs a job without an estimate
    When "client:alice" submits a job of 4.8e11 cell-steps and its input arrives
    And offers are made
    Then the job runs on the Radeon

  Scenario: A running job without an estimate frees its device at the worker's time ceiling
    Given the worker "win" allows jobs of at most 60 minutes
    And the RTX runs a job without an estimate that started 55 minutes ago
    When "client:alice" submits a job of 4.8e11 cell-steps and its input arrives
    And offers are made
    Then the job is queued with a reason saying "frees in about 5 min"
    And the Radeon is idle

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

  Scenario: The coordinator takes its placement settings from serve
    Then serve's --quick-minutes, --long-wait-minutes and --max-slowdown reach the scheduler

  Scenario: A running job that outran its estimate still frees its device at the worker's time ceiling
    Given the worker "win" allows jobs of at most 60 minutes
    And the RTX runs a job estimated at 45 minutes that started 55 minutes ago
    When "client:alice" submits a job of 4.8e11 cell-steps and its input arrives
    And offers are made
    Then the job is queued with a reason saying "frees in about 5 min"

  Scenario: The job that waited for the ceiling gets the RTX when the running job pauses there
    Given the worker "win" allows jobs of at most 60 minutes
    And the RTX runs a job without an estimate that started 55 minutes ago
    When "client:alice" submits a job of 4.8e11 cell-steps and its input arrives
    And offers are made
    And 5 minutes later the RTX job pauses at its ceiling and its owner resumes it
    And offers are made
    Then the job runs on the RTX
    And the resumed job waits for the RTX

  # Over the ceiling (2026-12-06, the user: "build it"): a job that can pause at a checkpoint keeps its estimate
  # and runs to the ceiling; only one that cannot pause is kept off

  Scenario: A job over every ceiling that can pause runs and says it will pause
    Given the worker "win" allows jobs of at most 60 minutes
    And the worker "win" writes checkpoints
    When "client:alice" submits a job of 2e13 cell-steps and its input arrives
    And offers are made
    Then the job runs on the RTX
    And its reason says "pauses at a checkpoint"

  Scenario: A job over every ceiling that keeps its fields cannot pause and waits with the reason
    Given the worker "win" allows jobs of at most 60 minutes
    And the worker "win" writes checkpoints
    When "client:alice" submits a job of 2e13 cell-steps that keeps its fields and its input arrives
    And offers are made
    Then the job is queued with a reason saying "cannot pause"

  Scenario: A job over every ceiling on a worker that writes no checkpoints waits as before
    Given the worker "win" allows jobs of at most 60 minutes
    When "client:alice" submits a job of 2e13 cell-steps and its input arrives
    And offers are made
    Then the job is queued with a reason saying "the online workers allow 60"

  Scenario: The scheduler's rule for which jobs pause is the worker's own
    Then for a plain job, one that keeps its fields, a dry run and a task, can_pause agrees with the worker's checkpoint plan
