Feature: The TinyGPU helper's watchdog ends a helper that emfdtd can no longer end
  A helper stuck inside a tinygrad call reads no pipe. Its watcher (a process forked before any import) kills it
  when emfdtd's lifeline closes, and a request deadline (faulthandler's timer, which needs no GIL) stops it when
  a request takes too long (docs/PLAN.md, "TinyGPU back end", "Helper watchdog"). The hang is a test hook that
  holds the GIL, as a call stuck inside tinygrad might. These run on the reference device; the C++ scenarios
  (tests/tinygpu/tinygpu_watchdog_test.cpp) check the same through emfdtd's side and on the card.

  Scenario: The test hook is refused unless the test variable is set
    Given a helper on the reference device started with the hang hook but without the test variable
    When it is sent HELLO
    Then the reply is an error naming the test variable
    And the helper has exited within 10 seconds

  Scenario: The hang hook holds the GIL
    Given a thread that counts while it holds the GIL
    When the hook's GIL-holding call blocks for 1 second
    Then the thread counted at most 2 times during that second

  Scenario: The watcher keeps only the lifeline and its pipe from the helper
    Given a helper on the reference device
    When its watcher's open descriptors are listed
    Then they are stdin, stdout, stderr, the lifeline and one more, five in all
    And neither protocol descriptor is among them

  Scenario: A helper hung holding the GIL is killed only after the watcher's grace when emfdtd dies
    Given a helper on the reference device with the hang hook at the first STEP and a 1 second grace
    And the helper is hung in that STEP
    When emfdtd dies
    Then the helper is killed by SIGKILL between 1 and 6 seconds later
    And its watcher has exited within 5 seconds
    And the watcher said it killed the helper

  Scenario: An idle helper whose emfdtd dies exits by itself, not killed
    Given a helper on the reference device with the synthetic run
    When emfdtd dies
    Then the helper has exited with status 0 within 5 seconds
    And its watcher has exited within 5 seconds
    And the watcher said the helper exited by itself

  Scenario: A helper with a long kernel in flight when emfdtd dies finishes it and exits by itself
    Given a helper on the reference device with the slow hook at the first STEP
    And the helper is in that slow STEP
    When emfdtd dies
    Then the helper has exited with status 0 within 10 seconds
    And its watcher has exited within 5 seconds
    And the watcher said the helper exited by itself

  Scenario: A request past its deadline stops the helper and prints where it hung
    Given a helper on the reference device with the hang hook at the first STEP
    When a STEP is sent with a deadline of 1 second
    Then the reply pipe closes between 1 and 5 seconds after the request
    And the helper exited with status 1 having printed the timeout and the hung call

  Scenario: The watcher exits with its helper
    Given a helper on the reference device
    When the helper is told to QUIT
    Then the helper has exited within 10 seconds
    And its watcher has exited within 5 seconds

  # The card is given back explicitly after serving (__main__.finalize_devices), so a failed unload is seen:
  # tinygrad's own atexit unload prints "Exception ignored" and exits 0 (the 2026-12-30 review, MEDIUM-1).
  Scenario Outline: A helper whose card's unload fails after a clean QUIT exits with its own status
    Given a helper on the reference device with the test hook <hook>
    When the helper is told to QUIT
    Then the helper exited with status <status> within 10 seconds

    Examples:
      | hook         | status |
      | none         | 0      |
      | fail:UNLOAD  | 71     |
      | crash:UNLOAD | -9     |

  Scenario: The explicit unload finalizes every opened device once and leaves none for tinygrad's atexit
    Given a stand-in for tinygrad's device module with two opened devices, the second of which fails to unload
    When the helper's unload runs
    Then both devices were finalized, in order, and the unload says it failed
    And no device is left for tinygrad's atexit handler

  Scenario: Without tinygrad loaded the unload has nothing to do and succeeds
    When the helper's unload runs with no tinygrad device module
    Then the unload succeeds
