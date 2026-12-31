Feature: An NVIDIA eGPU on a Mac (the TinyGPU back end) is a farm device of its own, with its own turn

  A Mac worker with an eGPU offers it beside its Apple GPU (docs/farm.md, "An eGPU on a Mac"; docs/PLAN.md,
  "TinyGPU back end", item 7). The worker reads `emfdtd --list-devices --json`, so the eGPU's row (backend
  tinygpu, no Vulkan version) is no longer dropped. The agent setting device_locks gives a device its own turn,
  so an eGPU job never queues behind the Apple GPU's shared lock and an Apple-GPU job never behind the eGPU.

  Scenario: The device list is read from the solver's JSON, with each device's backend
    Given the stub solver lists a TinyGPU eGPU beside its Vulkan GPUs
    When the worker lists the devices through a lock command that prints its own lines first
    Then the eGPU "NVIDIA AD106 (TinyGPU)" is listed as a discrete 16.0 GiB device with backend "tinygpu" and usable
    And the device "Stub GPU A" has backend "vulkan"
    And the device "Old GPU" is not usable

  Scenario: An eGPU whose kernels setup has not compiled is listed but not offered
    Given the stub solver lists a TinyGPU eGPU that setup has not prepared
    When the worker lists the devices through a lock command that prints its own lines first
    Then the eGPU "NVIDIA AD106 (TinyGPU)" is listed but not usable
    And a worker allowed "7467" offers no device

  Scenario: A device list recorded before backends existed reads as Vulkan
    Given a devices.json recorded by an older agent, with no backend
    Then the recorded device "Stub GPU A" has backend "vulkan" when the worker offers it

  Scenario: The worker tells the coordinator each device's backend, and the queue shows it
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, with no lock
    Then the coordinator lists "Stub GPU A" of "mac" with backend "vulkan"
    And the coordinator lists "NVIDIA AD106 (TinyGPU)" of "mac" with backend "tinygpu"
    And the queue text names the backend of every device of "mac"

  Scenario Outline: The coordinator keeps a device's backend only when it is one it knows
    Then a device sent with backend <sent> is kept with backend <kept>

    Examples:
      | sent      | kept    |
      | "tinygpu" | tinygpu |
      | "vulkan"  | vulkan  |
      | "metal"   | none    |
      | 7         | none    |
      | absent    | none    |

  Scenario: An eGPU job runs under its own turn while the Apple GPU's lock is held by someone else
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose GPU lock is held by someone else and whose eGPU takes its own turn
    When "alice" submits a job pinned to the eGPU
    Then the job finishes within 15 seconds on the eGPU
    And the Apple GPU's lock command was never used
    And the job's device check asked the solver for TinyGPU devices only

  Scenario: An Apple-GPU job never waits for the eGPU's turn
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose eGPU's own lock is held by someone else
    When "alice" submits a job pinned to the Apple GPU
    Then the job finishes within 15 seconds on the Apple GPU
    And the eGPU's lock command was never used

  # An eGPU's turn is emfdtd's own TinyGPU lock (device_locks none): a lock command around it would turn the
  # solver's signals into exit statuses and hide a lost card, so the worker never offers an eGPU that has one
  # (farm_card_lost.feature).
  Scenario: A job on each GPU runs at the same time, each on its own turn
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A with a lock command and the eGPU on its own turn
    When "alice" submits a slow job pinned to the eGPU and a slow job pinned to the Apple GPU
    Then both jobs are running at the same time on "mac"
    And only the Apple GPU's solve went through the lock command

  Scenario: A worker that waits for the coordinator's turn runs an eGPU job on the eGPU's own turn
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the eGPU that relies on the coordinator's turn and gives the eGPU its own turn
    When "alice" submits a job pinned to the eGPU
    Then the job finishes within 15 seconds on the eGPU

  Scenario: Cancelling an eGPU job ends it and the next eGPU job runs
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose GPU lock is held by someone else and whose eGPU takes its own turn
    When "alice" submits a job pinned to the eGPU whose solver hangs
    And the job is running
    And "alice" cancels it
    Then the job is cancelled and the solver process is gone
    When "alice" submits a job pinned to the eGPU
    Then the newest job finishes within 15 seconds on the eGPU

  Scenario: Cancelling a running eGPU job asks the solver to stop, so its helper gives the card back
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose GPU lock is held by someone else and whose eGPU takes its own turn
    When "alice" submits a slow job pinned to the eGPU that notes how it stopped
    And the job is running
    And "alice" cancels it
    Then the job is cancelled within 5 seconds
    And the solver stopped by itself at its stop file, not by a kill
    And no kill timer of that cancel is left on the worker

  Scenario: An eGPU that will not open goes offline for a while and the job waits for it, then runs
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose eGPU is offered again 3 seconds after a failed open
    When "alice" submits a job pinned to the eGPU whose card will not open the first time
    Then within 5 seconds the coordinator shows the eGPU of "mac" not ok and the job queued again
    And the newest job finishes within 20 seconds on the eGPU

  Scenario: An eGPU that will not open on a resume keeps the job's checkpoint, and the next offer resumes from it
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the eGPU with a ceiling of 0.04 minutes, back 2 s after a failed open
    When "alice" submits a two-run eGPU job whose card will not open on its first resume
    And the eGPU job pauses at a checkpoint
    And "alice" resumes the eGPU job
    Then within 5 seconds the coordinator shows the eGPU of "mac" not ok and the job queued again
    And the eGPU job finishes within 25 seconds, resumed at its checkpoint step

  Scenario: An eGPU that fails to open twice in a row is stood down until a person re-enables it
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose eGPU is offered again 1 second after a failed open
    When "alice" submits a job pinned to the eGPU whose card will not open until it is power-cycled
    Then within 15 seconds the coordinator shows the eGPU of "mac" stood down, saying how to re-enable it
    And the queue text says "STOOD DOWN" and "--enable-device" for the eGPU
    And no third open of the card is tried within 4 seconds, though another job waits for it
    And a worker started again on the same folder keeps the eGPU stood down
    When the card is power-cycled and the eGPU is re-enabled as "agent configure --enable-device" does
    And "alice" submits a job pinned to the eGPU
    Then the newest job finishes within 20 seconds on the eGPU

  Scenario: An agent restarted inside an eGPU's wait after a failed open does not offer the card until the wait is over
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose eGPU is offered again 15 seconds after a failed open
    When "alice" submits a job pinned to the eGPU whose card will not open until it is power-cycled
    Then within 5 seconds the coordinator shows the eGPU of "mac" not ok and the job queued again
    When the agent of "mac" is restarted on the same work folder
    Then for 2 seconds after the new worker's hello the eGPU of "mac" stays not ok, the job stays queued and the card is not opened again
    When the card is power-cycled
    Then the newest job finishes within 30 seconds on the eGPU

  Scenario: An older coordinator that offers the waiting eGPU after a restart does not get the card opened
    Given a farm with a coordinator from before devices could be sent not ok in a hello
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose eGPU is offered again 15 seconds after a failed open
    When "alice" submits a job pinned to the eGPU whose card will not open until it is power-cycled
    Then within 5 seconds the coordinator shows the eGPU of "mac" not ok and the job queued again
    When "alice" submits another job pinned to the eGPU, which waits for it
    And the agent of "mac" is restarted on the same work folder, with its heartbeats 30 seconds apart
    Then within 5 seconds the job has been offered again and refused by the worker, the card opened only once
    And for 2 more seconds the newest job is never failed, its card opened only once in all

  Scenario: A wait after a failed open that ended while the agent was stopped does not keep the eGPU out
    Given a farm with a coordinator
    And a client "alice"
    And a work folder whose record says the eGPU's wait after a failed open ended a minute ago
    When a worker "mac" offering the stub Vulkan GPU A and the eGPU starts on that folder
    Then its hello and its first heartbeat offer the eGPU as ok
    And the record no longer lists the eGPU

  Scenario Outline: A damaged record of the eGPU's wait is ignored, with a line in the worker's log
    Given a farm with a coordinator
    And a client "alice"
    And a work folder whose record of the eGPU's wait after a failed open is <damage>
    When a worker "mac" offering the stub Vulkan GPU A and the eGPU starts on that folder
    Then its hello and its first heartbeat offer the eGPU as ok
    And the worker's log names the damaged record
    And the record no longer lists the eGPU

    Examples:
      | damage                                  |
      | not JSON                                |
      | a time that is a 400-digit whole number |
      | JSON nested 100000 levels deep          |

  Scenario: An agent restarted after its eGPU was stood down sends it not ok from its hello
    Given a farm with a coordinator
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose eGPU is offered again 1 second after a failed open
    When "alice" submits a job pinned to the eGPU whose card will not open until it is power-cycled
    Then within 15 seconds the coordinator shows the eGPU of "mac" stood down, saying how to re-enable it
    When "alice" submits another job pinned to the eGPU, which waits for it
    And the agent of "mac" is restarted on the same work folder
    Then for 2 seconds after the new worker's hello the eGPU of "mac" stays not ok, the newest job is never offered and the card was opened twice in all

  Scenario: An older coordinator that offers a stood-down eGPU after a restart costs the waiting jobs one attempt in all
    Given a farm with a coordinator from before devices could be sent not ok in a hello
    And a client "alice"
    And a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose eGPU is offered again 1 second after a failed open
    When "alice" submits a job pinned to the eGPU whose card will not open until it is power-cycled
    Then within 15 seconds the coordinator shows the eGPU of "mac" stood down, saying how to re-enable it
    When "alice" submits two more jobs pinned to the eGPU, which wait for it
    And the agent of "mac" is restarted on the same work folder, with its heartbeats 30 seconds apart
    Then within 5 seconds one of the waiting jobs has been offered and refused, the card not opened
    And for 2 more seconds no waiting job is failed, one attempt was made in all and the card was opened twice in all

  Scenario: A wall clock set back while an eGPU waits does not stretch the wait past its length
    Given a worker whose eGPU waits 15 minutes after a failed open
    When the wall clock is set back by a day
    Then its next heartbeat keeps the eGPU out at most 15 minutes from the new time, and the record says so

  Scenario: Re-enabling a stood-down eGPU is "agent configure --enable-device", which refuses a device that is not stood down
    Given a clean farm home
    And an agent configured for the stub GPU A and the eGPU
    And the agent's worker has stood the eGPU down
    When the user runs "agent configure --enable-device 746710de28030000 --json"
    Then the eGPU is no longer stood down and the saved configuration is unchanged
    When the user runs "agent configure --enable-device 746710de28030000"
    Then the command fails saying "not stood down" with the configuration kept

  Scenario: The doctor says an eGPU is stood down and how to re-enable it
    Given a clean farm home
    And an agent configured for the stub GPU A and the eGPU
    And the agent's worker has stood the eGPU down
    When the user runs "agent doctor --json"
    Then the check "tinygpu" fails saying "stood down"
    And the check "tinygpu" has a fix saying "agent configure --enable-device 746710de28030000"
    And the check "tinygpu" does not block a start

  # The stand-down record is a safety record since the card guard (a STOP may be in it), so losing it fails
  # closed: a write that fails keeps the device out in memory and says so, a record that cannot be read keeps
  # every eGPU out, and a person's re-enable never overwrites a STOP written at the same moment.
  Scenario: A stand-down that cannot be recorded keeps the eGPU out, and the worker and the doctor say so
    Given a clean farm home
    And an agent configured for the stub GPU A and the eGPU
    And the agent's worker cannot write its stand-down record
    When the agent's worker stands the eGPU down for a card guard STOP
    Then the worker sends the eGPU not ok in its hello and its heartbeat
    And the worker's log and status say the stand-down was not recorded
    When the user runs "agent doctor --json"
    Then the check "tinygpu" fails saying "could not record"
    And the check "tinygpu" does not block a start

  Scenario: A stand-down record that cannot be read keeps every eGPU out, and the doctor says how to fix it
    Given a clean farm home
    And an agent configured for the stub GPU A and the eGPU
    And the agent's stand-down record is damaged
    When a worker starts on the agent's work folder
    Then the worker sends the eGPU not ok in its hello and its heartbeat
    And the worker sends the Apple GPU ok in its hello
    When the user runs "agent doctor --json"
    Then the check "tinygpu" fails saying "cannot be read"
    And the check "tinygpu" has a fix saying "repair"
    When the user runs "agent configure --enable-device 746710de28030000"
    Then the command fails saying "cannot be read" with the configuration kept

  Scenario: A re-enable of one eGPU at the same moment as a STOP on another keeps the STOP
    Given a clean farm home
    And an agent configured for the stub GPU A and the eGPU
    And the agent's record has another eGPU 746710de2803aaaa stood down
    When a person re-enables 746710de2803aaaa while the agent's worker stands the eGPU down for a card guard STOP
    Then the record has the eGPU stood down by the card guard and 746710de2803aaaa no longer stood down

  Scenario Outline: A TinyGPU card's speed moves once to its new uuid
    Given a worker's speed history with <old> at 3044 Mcells/s
    When the recorded devices are <recorded>
    Then the speed history holds <after>

    Examples:
      | old              | recorded                            | after                                  |
      | 746710de28030000 | 746710de28037a3f                    | 746710de28037a3f at 3044               |
      | 746710de28030000 | 746710de28037a3f, 746710de2803aaaa  | 746710de28030000 at 3044               |
      | 746710de28030000 | 746710de28030000                    | 746710de28030000 at 3044               |
      | 746710de28030000 | 746710de2c057a3f                    | 746710de28030000 at 3044               |

  Scenario: An eGPU job is stopped with SIGTERM first and killed only after a grace period
    Then a solver child marked for an eGPU gets SIGTERM, and SIGKILL only once the grace period has passed

  Scenario Outline: The per-device turn is an agent setting, validated
    Given a clean farm home
    When the user configures the agent with the stub solver, two devices, a lock command and <locks>
    Then <outcome>

    Examples:
      | locks                                      | outcome                                                               |
      | --device-lock 7467=none                    | the saved device_locks are {"7467": []}                               |
      | --device-lock "7467=sh /x/egpu_lock.sh"    | the saved device_locks are {"7467": ["sh", "/x/egpu_lock.sh"]}        |
      | --device-lock 74=none                      | the command fails saying "4 to 32 hex digits"                         |
      | --device-lock 7467                         | the command fails saying "PREFIX=COMMAND"                             |
      | --device-lock "7467=sh a" --device-lock "7467=sh b" | the command fails saying "twice"                             |

  Scenario: The per-device turn survives other changes, is shown, and can be cleared
    Given a clean farm home
    When the user configures the agent with the stub solver, two devices, a lock command and --device-lock 7467=none
    And the user runs "agent configure --max-minutes 30"
    Then the saved device_locks are {"7467": []}
    And "agent configure --show --json" prints device_locks {"7467": []}
    When the user runs "agent configure --no-device-locks"
    Then the saved configuration has no device_locks

  Scenario: The agent window keeps the per-device turn through a Save
    Then a configuration with device_locks read into the agent window's settings and saved keeps them

  Scenario: The doctor passes the eGPU check as not offered when no eGPU is offered
    Given a clean farm home
    And an agent configured for the stub GPU A only
    When the user runs "agent doctor --json"
    Then the doctor's last check is "tinygpu"
    And the check "tinygpu" passes saying "no eGPU is offered"

  Scenario: The doctor asks the solver whether the eGPU's helper is ready
    Given a clean farm home
    And an agent configured for the stub GPU A and the eGPU
    And the solver's TinyGPU check passes
    When the user runs "agent doctor --json"
    Then the check "tinygpu" passes saying "python, tinygrad, app, driver, app_zip, kernels, card"

  Scenario: On an Intel Mac the doctor's passing eGPU check still shows the experimental path's warning
    Given a clean farm home
    And an agent configured for the stub GPU A and the eGPU
    And the solver's TinyGPU check passes on an Intel Mac
    When the user runs "agent doctor --json"
    Then the check "tinygpu" passes saying "Intel Mac: experimental TinyGPU path; guard_card_access required: on"

  # The farm warns, it does not insist (docs/tinygpu.md, "Blackwell overrides"): the helper decides the row with
  # its own GB20x detection, and the doctor only relays it, as it relays the intel_mac row.
  Scenario: The doctor's passing eGPU check relays the warning about a resident GSP with bus mastering left on
    Given a clean farm home
    And an agent configured for the stub GPU A and the eGPU
    And the solver's TinyGPU check passes with a resident Blackwell card whose bus mastering stays on at close
    When the user runs "agent doctor --json"
    Then the check "tinygpu" passes saying "gsp_resident_at_exit on with bus_master_off_at_exit off"
    And the check "tinygpu" passes saying "DART faults"
    And the check "tinygpu" passes saying "after re-pinning older solvers"

  Scenario: The doctor's passing eGPU check shows bus_master_off_at_exit on for a resident Blackwell card
    Given a clean farm home
    And an agent configured for the stub GPU A and the eGPU
    And the solver's TinyGPU check passes with a resident Blackwell card whose bus mastering goes off at close
    When the user runs "agent doctor --json"
    Then the check "tinygpu" passes saying "gsp_resident_at_exit with bus_master_off_at_exit on"

  # Both relayed rows are safety warnings: neither may be cut by the doctor's 400-character detail (the eGPU line
  # of an Intel Mac with a resident RTX 50 card measured 443 characters, review of 2026-12-30).
  Scenario: With the Intel Mac row and the bus_master warning both, the doctor's eGPU line keeps both whole
    Given a clean farm home
    And an agent configured for the stub GPU A and the eGPU
    And the solver's TinyGPU check passes on an Intel Mac with a resident Blackwell card whose bus mastering stays on at close
    When the user runs "agent doctor --json"
    Then the check "tinygpu" passes saying "Intel Mac: experimental TinyGPU path; guard_card_access required: on"
    And the check "tinygpu" passes saying "turn it on after re-pinning older solvers (docs/tinygpu.md, Bus mastering off at close)"

  Scenario: The doctor names the eGPU check that failed and its fix
    Given a clean farm home
    And an agent configured for the stub GPU A and the eGPU
    And the solver's TinyGPU check fails at "driver"
    When the user runs "agent doctor --json"
    Then the check "tinygpu" fails saying "driver"
    And the check "tinygpu" has a fix saying "Driver Extensions"

  # The card guard (docs/tinygpu.md) stops a dangerous run with exit 77; a solver whose --build-info does not list
  # it gets no eGPU offers (features/farm_card_guard.feature), and the doctor says why.
  Scenario: The doctor fails the eGPU check when the solver has no card guard
    Given a clean farm home
    And an agent configured for the stub GPU A and the eGPU
    And the solver's TinyGPU check passes
    And the solver names exits 65,73,75 only
    When the user runs "agent doctor --json"
    Then the check "tinygpu" fails saying "no card guard"
    And the check "tinygpu" has a fix saying "card guard"
    And the check "tinygpu" does not block a start

  Scenario: Setup records the eGPU and gives it its own turn
    Given a clean farm home
    And the stub solver lists a TinyGPU eGPU beside its Vulkan GPUs, for setup
    When the devices are recorded for an agent offering "stub gpu a" and "7467" behind a lock command
    Then the recorded devices are "Stub GPU A" with backend "vulkan" and "NVIDIA AD106 (TinyGPU)" with backend "tinygpu"
    And the configuration gives "746710de28030000" its own turn
    And setup said the eGPU takes emfdtd's own TinyGPU lock

  Scenario: The solver keeps the TinyGPU helper's location, and nothing else of the worker's TinyGPU variables
    Then the environment a job's solver gets keeps EMFDTD_TINYGPU_PYTHON and EMFDTD_TINYGPU_CACHE
    And it drops EMFDTD_TINYGPU_TEST_HOOK and EMFDTD_TINYGPU_TESTING

  Scenario: A change to the TinyGPU helper or its kernels is a solver change for the farm's build check
    Given a checkout whose last commit changes only the TinyGPU helper's Python
    Then the last solver change of that checkout is that commit

  Scenario: An agent started from agent.json runs an eGPU job on the eGPU's own turn while its GPU lock is held
    Given a farm with a coordinator
    And a client "alice"
    And this machine is enrolled as the worker "mac-agent", configured for the stub GPU A and the eGPU with --device-lock 7467=none and a GPU lock held by someone else
    When the agent is started
    And "alice" submits a job pinned to "mac-agent:7467"
    Then that job finishes within 20 seconds on the eGPU
    And the Apple GPU's lock command was never used
