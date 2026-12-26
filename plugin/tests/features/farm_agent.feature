Feature: A person configures, checks and inspects the farm agent without an assistant

  Scenario: Configure saves a validated, private file with nothing secret in it
    Given a clean farm home
    When the user configures the agent with the stub solver, the device "stub gpu a" and no lock
    Then the saved configuration is exactly those settings
    And the configuration file can be read only by its owner
    And the configuration holds no key, token or certificate

  Scenario Outline: A bad configuration is refused with a reason
    Given a clean farm home
    When the user configures the agent with <what>
    Then the command fails saying "<message>"
    And nothing is saved

    Examples:
      | what                                    | message                             |
      | no way to take the GPU's turn           | exactly one of                      |
      | two ways to take the GPU's turn         | exactly one of                      |
      | a solver that does not exist            | does not exist                      |
      | no device                               | devices must list                   |
      | a tier that is not one of the tiers     | invalid choice                      |
      | a watchdog of zero seconds              | watchdog must be between            |
      | a lock command that is empty            | lock_command                        |
      | a ceiling of minus five minutes         | max_minutes must be a number        |

  Scenario: The saved configuration can be shown as JSON and replaced from JSON on stdin
    Given a clean farm home
    When the user configures the agent with the stub solver, the device "stub gpu a" and no lock
    And the user runs "agent configure --show --json"
    Then the output is the saved configuration as JSON
    When the user saves this JSON on stdin with "agent configure --json-in --json": a configuration with the device "stub gpu b" and a 45 minute ceiling
    Then the saved configuration has the device "stub gpu b" and a ceiling of 45 minutes
    When the user saves this JSON on stdin with "agent configure --json-in --json": a configuration with an unknown key
    Then the command fails and prints a JSON error naming "unknown setting"

  Scenario: Showing a configuration that does not exist is a clean failure
    Given a clean farm home
    When the user runs "agent configure --show --json"
    Then the command fails and prints a JSON error naming "no saved configuration"

  Scenario: Doctor on a blank machine reports every check with a stable id and a fix
    Given a clean farm home
    When the user runs "agent doctor --json"
    Then the command fails
    And the report has the checks tls13, python, role, identity, coordinator, certificate, solver, build, settings, devices, workdir, config, tinygpu in that order
    And every failing check has a title, a detail and a one-line fix

  Scenario: Status of an agent that is not running has the fixed shape
    Given a clean farm home
    When the user runs "agent status --json"
    Then the status says not running and has exactly the keys running, pid, started, uptime_s, connected, coordinator, job, device, last_error, log, cpu_slot, launcher_pid and python

  Scenario: Logs prints the last lines
    Given a clean farm home
    And an agent log of 30 lines
    When the user runs "agent logs -n 5"
    Then the output is the last 5 lines of the log

  Scenario: Autostart is off by default and reports how it would be done
    Given a clean farm home
    When the user runs "agent autostart status --json"
    Then autostart is off and names a mechanism
    When the user runs "agent autostart on"
    Then the command fails saying "configure the agent first"

  Scenario Outline: The autostart files and commands are exactly what is documented
    Given a clean farm home
    Then the autostart for <platform> uses the mechanism <mechanism> and the text or command in <what>
    And the autostart for <platform> starts the agent with --wait-for-coordinator, so a coordinator that is not reachable at login does not keep it offline

    Examples:
      | platform | mechanism | what          |
      | darwin   | launchd   | the plist     |
      | linux    | systemd   | the unit      |
      | win32    | schtasks  | the task argv |

  # Found 2026-12-26 on mbp-intel (macOS 15.8.5): re-running `agent autostart on` with the entry already loaded made
  # launchctl bootstrap fail with "Bootstrap failed: 5: Input/output error" (not an "already" message), leaving a
  # rewritten plist and the old job loaded; the upgrade advice (run `autostart on` again) hit exactly this.
  Scenario: Turning autostart on again on macOS reloads an entry that is already loaded
    Given a clean farm home
    Then on darwin a second autostart on unloads the loaded entry before loading the new one, and succeeds

  Scenario Outline: Turning autostart on and off installs and removes only its own entry
    Given a clean farm home
    Then on <platform> autostart on writes its file, runs the install commands, and off removes them again

    Examples:
      | platform |
      | darwin   |
      | linux    |
      | win32    |

  Scenario: The agent's Python is a setting that survives reconfiguring and can be cleared
    Given a clean farm home
    When the user configures the agent with the stub solver, the device "stub gpu a", no lock and this Python
    Then the saved configuration names this Python
    And the agent window's settings keep that Python through a Save
    When the user configures the agent with the stub solver, the device "stub gpu a" and no lock
    Then the saved configuration names this Python
    When the user configures the agent with the stub solver, the device "stub gpu a", no lock and an empty Python
    Then the saved configuration names no Python

  Scenario: A configured Python that does not exist is refused
    Given a clean farm home
    When the user configures the agent with a Python that does not exist
    Then the command fails
    And it says the Python does not exist

  Scenario: A process's whole command line is read, however narrow the terminal setting
    Given a running process whose command line is longer than 120 characters
    And the environment says the terminal is 40 columns wide
    When the agent reads that process's command line
    Then it gets the whole command line, not the first 40 characters

  Scenario: With a saved configuration, one flag changes one setting and keeps the rest
    Given a clean farm home
    And a saved configuration with a lock command, the CPU slot, task jobs, a task environment and limits
    When the user changes only the Python to this Python
    Then the command succeeds
    And the saved configuration differs from before only in "python"

  Scenario Outline: Each setting can be changed on its own
    Given a clean farm home
    And a saved configuration with a lock command, the CPU slot, task jobs, a task environment and limits
    When the user changes only <change>
    Then the command succeeds
    And the saved configuration differs from before only in "<key>"

    Examples:
      | change                          | key         |
      | the solver to a copy of the stub | solver      |
      | the ceiling to 90 minutes        | max_minutes |
      | the turn to the coordinator's    | turn        |
      | the devices to "stub gpu b"      | devices     |

  Scenario: Task jobs and then the CPU slot are switched off by name
    Given a clean farm home
    And a saved configuration with a lock command, the CPU slot, task jobs, a task environment and limits
    When the user changes only the task jobs to off
    Then the command succeeds
    And the saved configuration has no task-job settings and keeps the CPU slot, the turn and the limits
    When the user changes only the CPU slot to off
    Then the command succeeds
    And the saved configuration has no CPU slot and keeps the turn and the limits

  Scenario: Switching off the CPU slot while task jobs need it is refused and changes nothing
    Given a clean farm home
    And a saved configuration with a lock command, the CPU slot, task jobs, a task environment and limits
    When the user changes only the CPU slot to off
    Then the command fails saying "turn on cpu_slot"
    And the saved configuration is unchanged

  Scenario: A saved configuration whose solver has gone is repaired by naming a new one
    Given a clean farm home
    And a saved configuration whose solver has since been removed
    When the user changes only the solver to a copy of the stub
    Then the command succeeds
    And the saved configuration differs from before only in "solver"

  Scenario: With nothing saved, a single flag is not a configuration
    Given a clean farm home
    When the user changes only the Python to this Python
    Then the command fails saying "no configuration is saved yet"
    And the command fails saying "exactly one of"
    And nothing is saved

  Scenario: Two ways of taking the GPU's turn are refused on a saved configuration too
    Given a clean farm home
    And a saved configuration with a lock command, the CPU slot, task jobs, a task environment and limits
    When the user changes only the turn to both no lock and the coordinator's
    Then the command fails saying "at most one of"
    And the saved configuration is unchanged


  Scenario: A scenario that sets no farm folder still works only in its own temporary folders
    Given nothing in this scenario chooses a farm folder or a home folder
    Then the farm folder and the home folder are inside this test's temporary folder
