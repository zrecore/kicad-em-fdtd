Feature: The agent starts and stops a real worker and says what it is doing

  Background:
    Given a farm with a coordinator
    And a client "alice"
    And this machine is enrolled as the worker "agent-box" and the agent is configured for the stub GPU

  Scenario: Doctor passes against a live coordinator
    When the user runs "agent doctor --json"
    Then every check passes
    And the certificate check says the coordinator accepted us

  Scenario: Doctor says which build the solver is
    When the user runs "agent doctor --json"
    Then the check "build" passes saying "rev="

  Scenario: Doctor fails a solver older than the build-info flag
    Given the solver is older than the build-info flag
    When the user runs "agent doctor --json"
    Then the command fails
    And the check "build" fails saying "no build info"
    And that check has a fix

  Scenario: Doctor passes a dirty solver build with a warning
    Given the solver was built with uncommitted edits
    When the user runs "agent doctor --json"
    Then the check "build" passes saying "warning"

  Scenario: A certificate from another farm is rejected by the doctor
    Given the worker identity is replaced by one issued by a different farm
    When the user runs "agent doctor --json"
    Then the command fails
    And the check "certificate" fails saying "rejected"

  Scenario: Start runs a worker that connects, and status says so
    When the user starts the agent
    Then the coordinator sees the worker "agent-box" online
    And the agent status says running and connected to the coordinator with a pid and an uptime

  Scenario: A job runs on the agent's worker and the status shows it
    When the user starts the agent
    And "alice" submits a slow job
    Then the agent status shows a job with a phase
    And the job finishes

  Scenario: A second start is refused
    When the user starts the agent
    And the user starts the agent again
    Then the second start fails saying "already running"

  Scenario: A stale pid file of a dead agent is cleaned up
    Given a pid file naming a process that is gone
    When the user starts the agent
    Then the agent status says running and connected to the coordinator with a pid and an uptime

  Scenario: A recycled pid is never mistaken for the agent
    Given a pid file naming an unrelated running process
    Then the agent status says not running
    When the user stops the agent
    Then the unrelated process is still running
    When the user starts the agent
    Then the agent status says running and connected to the coordinator with a pid and an uptime

  Scenario: Start refuses, with the reason, when a check fails
    Given the worker role is turned off
    When the user starts the agent
    Then the start fails saying "The worker role is on"
    And no agent process was started

  Scenario: Stop ends the agent and the solver it is running
    When the user starts the agent
    And "alice" submits a job whose solver hangs
    And the solver is running
    And the user stops the agent
    Then the agent process is gone
    And the solver process is gone
    And the agent status says not running

  Scenario: Restart gives a new agent that connects
    When the user starts the agent
    And the user restarts the agent
    Then the agent status says running and connected to the coordinator with a pid and an uptime
    And the pid changed

  Scenario: The log records what the agent did
    When the user starts the agent
    Then the log mentions that the worker is connecting out

  Scenario Outline: Doctor names each problem and its one-line fix
    Given <problem>
    When the user runs "agent doctor --json"
    Then the command fails
    And the check "<id>" fails saying "<text>"
    And that check has a fix

    Examples:
      | problem                                          | id          | text                    |
      | the worker role is turned off                    | role        | off                     |
      | no worker identity is stored                     | identity    | no worker identity      |
      | no coordinator address is stored                 | coordinator | no coordinator address  |
      | the coordinator is stopped                       | coordinator | ConnectionRefused       |
      | the recorded devices are deleted                 | devices     | no recorded devices     |
      | the configured device matches nothing            | devices     | none of                 |
      | a second configured device is not recorded       | devices     | not in the recorded     |
      | the work folder has almost no free disk          | workdir     | GiB free                |
      | this Python has no TLS 1.3                       | tls13       | no TLS 1.3              |

  Scenario: A start with one configured device not recorded still offers the recorded ones and says so
    Given a second configured device is not recorded
    When the user runs "agent start"
    Then the agent is running
    And the output says "configured but not in the recorded devices: 746710de0000ffff"
    When the user runs "agent stop --json"
    Then the output has exactly the keys was_running, stopped and forced and says it stopped a running agent

  Scenario: Start, stop and status have fixed JSON shapes
    When the user runs "agent start --json"
    Then the output is a status with the fixed keys and running true
    When the user runs "agent stop --json"
    Then the output has exactly the keys was_running, stopped and forced and says it stopped a running agent
    When the user runs "agent stop --json"
    Then the output says there was no running agent

  Scenario: A frozen agent is killed with its solver when it ignores the polite stop
    When the user starts the agent
    And "alice" submits a job whose solver hangs
    And the solver is running
    And the agent is frozen so that it cannot answer a polite stop
    And the user stops the agent with 2 seconds of patience
    Then the stop had to kill it
    And the agent process is gone
    And the solver process is gone

  Scenario: The agent leaves cleanly when its stop file appears (how a stop works on Windows)
    When the user starts the agent
    And the stop file is written
    Then the agent process is gone
    And the agent status says not running

  # The agent's Python (docs/farm.md, "The agent's Python"). On Windows a venv's python.exe is a launcher that
  # runs the real Python as a child, so the process the agent starts is not the worker; a shell script that runs
  # Python without exec does the same here, on every platform.
  Scenario: A worker started through a launcher is found at once, and a stop leaves nothing running
    Given the agent's Python is a launcher that runs the real Python as a child process
    When the user starts the agent
    Then the start returned within 5 seconds
    And the agent status says running and connected to the coordinator with a pid and an uptime
    And the agent status names the worker's own pid, not the launcher's
    When the user stops the agent
    Then neither the launcher nor the worker is left running
    And the agent status says not running

  Scenario: The worker runs on the Python named in the agent's settings
    Given a second Python environment
    And the agent is configured to use that Python
    When the user starts the agent
    Then the agent status says running and connected to the coordinator with a pid and an uptime
    And the agent status says the worker runs on that Python

  Scenario: Start refuses a configured Python without TLS 1.3, and says how to fix it
    Given the agent's Python is a stand-in that has no TLS 1.3
    When the user starts the agent
    Then the start fails saying "TLS 1.3"
    And no agent process was started

  # Autostart (2026-12-26, mbp-intel): a start at login used to exit 1 when the coordinator was not reachable at
  # that moment (Wi-Fi not up yet, coordinator off), and nothing tried again. A start with --wait-for-coordinator
  # (what every autostart entry runs) starts the worker anyway, which retries by itself; a terminal start still
  # refuses at once, and a problem that waiting cannot fix still stops both.
  Scenario: A start at login with the coordinator down starts the worker anyway, and it connects when the coordinator is back
    Given the coordinator is stopped
    When the agent is started as autostart does
    Then the start says the coordinator is not reachable yet and that the agent keeps trying
    And the agent status says running and not connected, with the last error
    When the coordinator is started again on its port
    Then the agent status says running and connected to the coordinator with a pid and an uptime
    And the log has a line for a failed try that names the next pause

  Scenario: A start from a terminal with the coordinator down refuses at once, with the fix
    Given the coordinator is stopped
    When the user starts the agent
    Then the start fails saying "The coordinator is reachable"
    And the start fails saying "check the address, that the coordinator is running, and the firewall"
    And no agent process was started

  Scenario: A start at login with the coordinator down still refuses another problem, naming that one
    Given the coordinator is stopped
    And the recorded devices are deleted
    When the agent is started as autostart does
    Then the start fails saying "no recorded devices"
    And no agent process was started

  Scenario Outline: A start at login still refuses a problem that waiting cannot fix
    Given <problem>
    When the agent is started as autostart does
    Then the start fails saying "<text>"
    And no agent process was started

    Examples:
      | problem                                                          | text                      |
      | the worker role is turned off                                    | The worker role is on     |
      | no coordinator address is stored                                 | no coordinator address    |
      | the worker identity is replaced by one issued by a different farm | rejected                  |
      | the recorded devices are deleted                                 | no recorded devices       |
