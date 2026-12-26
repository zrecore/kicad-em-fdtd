Feature: A worker that cannot reach its coordinator says why and keeps trying on its own

  # Found 2026-12-26 on the macOS worker mbp-intel (agent autostart through launchd): before Python was allowed
  # under Privacy & Security > Local Network, both starts at login failed with "[Errno 65] No route to host"
  # while a start from a Terminal worked, and the fix text named only the address, the coordinator and the
  # firewall. The errno is simulated in every scenario here; nothing touches the network.

  Scenario Outline: The doctor's fix for an unreachable coordinator names the Local Network permission only where it applies
    Given a farm home that is enrolled with a coordinator address
    When the coordinator probe fails with errno <errno> on <platform>
    Then the coordinator check fails and its fix <verdict> the Local Network permission

    Examples:
      | errno | platform | verdict       |
      | 65    | darwin   | names         |
      | 51    | darwin   | names         |
      | 64    | darwin   | names         |
      | 61    | darwin   | does not name |
      | 65    | linux    | does not name |
      | 113   | linux    | does not name |
      | 65    | win32    | does not name |

  Scenario: The Local Network fix names the Python that runs the agent, where to allow it and the telltale
    Given a farm home that is enrolled with a coordinator address
    When the coordinator probe fails with errno 65 on darwin
    Then the coordinator check's fix names the agent's Python
    And it says where the permission is granted
    And it says that a Terminal start working while the start at login fails is the telltale

  Scenario: The errno of a connection to a host with several addresses is read from its message
    Then the errno of an OSError without one, whose message says "Multiple exceptions: [Errno 65] No route to host", is 65
    And the errno of an OSError(65, "No route to host") is 65
    And the errno of a timeout is unknown

  Scenario: The worker keeps trying an unreachable coordinator with growing, capped, jittered pauses and logs each try
    Given a worker whose coordinator cannot be reached with errno 61 on linux, with a fake clock
    When it has tried 8 times
    Then the pauses were 0.9, 1.8, 3.6, 7.2, 14.4, 27, 27, 27 seconds
    And the log has one line per try naming the error and the next pause
    And no pause is longer than 30 seconds, so agent status still sees a fresh status file

  Scenario: Every pause is between 80 and 100 percent of its step, whatever the random draw
    Then the pauses with the random draw at 0 are 1, 2, 4, 8, 16, 30 seconds
    And the pauses with the random draw just under 1 are each more than 80 percent of 1, 2, 4, 8, 16, 30 seconds

  Scenario: On macOS the worker's log and last error name the Local Network permission
    Given a worker whose coordinator cannot be reached with errno 65 on darwin, with a fake clock
    When it has tried 2 times
    Then its last error names the errno and the Local Network permission with this Python
    And its log names the Local Network permission

  Scenario: Off macOS the same errno gives no Local Network hint
    Given a worker whose coordinator cannot be reached with errno 65 on linux, with a fake clock
    When it has tried 2 times
    Then its last error and log do not mention the Local Network permission

  Scenario: After a session that had connected ends, the next pause starts short again
    Given a worker whose coordinator cannot be reached with errno 61 on linux, with a fake clock
    When it has tried 4 times
    And a session connects and then drops
    And it has tried 2 more times
    Then the last 3 pauses were 0.9, 1.8, 3.6 seconds

  Scenario: A worker the coordinator refuses after its hello waits the longest pause before trying again
    Given a worker that the coordinator refuses, with a fake clock
    When it has tried 3 times
    Then the pauses were 27, 27, 27 seconds
