Feature: A worker started from its agent configuration picks up a new solver between jobs
  Before 2026-12-02 the agent read agent.json once, at start: after every solver commit the PC's worker went on
  offering the old build (and the coordinator refused jobs to it) until the user restarted the agent. Now, at
  each heartbeat while idle, the worker reads the solver path agent.json names; a new one that reports a build is
  used, and the session is ended so that the reconnect reports the new build, as a restart would. It never
  switches under a job, nor while a paused job's checkpoint needs the old binary.

  Scenario: An idle worker switches to the solver its configuration now names
    Given an idle worker running solver "old" whose configuration now names solver "new"
    When a heartbeat passes
    Then the worker uses solver "new", has forgotten the old settings list and ended its session

  Scenario: A worker with a job keeps its solver
    Given an idle worker running solver "old" whose configuration now names solver "new"
    And a job is running on it
    When a heartbeat passes
    Then the worker uses solver "old" and its session goes on

  Scenario: A worker holding a paused job's checkpoint keeps its solver and says why
    Given an idle worker running solver "old" whose configuration now names solver "new"
    And it holds the checkpoint of a paused job
    When a heartbeat passes
    Then the worker uses solver "old" and its session goes on
    And its status says the old solver is kept for the checkpoint

  Scenario: A named solver that reports no build is refused once, and asked again only when the file changes
    Given an idle worker running solver "old" whose configuration now names a binary that reports no build
    When a heartbeat passes
    Then the worker uses solver "old" and its session goes on
    And its status says the named solver reports no build
    When a heartbeat passes
    Then the binary was asked for its build 1 time
    When the binary is replaced by one that reports a build and a heartbeat passes
    Then the worker uses the replaced binary and ended its session

  Scenario: An unreadable configuration keeps the solver
    Given an idle worker running solver "old" whose configuration cannot be read
    When a heartbeat passes
    Then the worker uses solver "old" and its session goes on
    And its status says the configuration was not read

  Scenario: A worker started with --solver never switches
    Given an idle worker running solver "old" started without an agent configuration
    When a heartbeat passes
    Then the worker uses solver "old" and its session goes on
