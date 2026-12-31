Feature: The card's power, temperature and P-state from its GSP's shared data page (card_power_page)

  With card_power_page on (per card, off by default; on an Intel Mac only with its guards; with gsp_resident_at_exit
  only when bus_master_off_at_exit is on too, see the resident scenarios at the end) the helper
  gives the card's GSP a zeroed 4 KiB host page (RM user shared data, class NV00DE) and asks it to refresh the power,
  thermal and perf sections every second (NV2080_CTRL_CMD_INTERNAL_INIT_USER_SHARED_DATA 0x20800afe and
  _USER_SHARED_DATA_SET_DATA_POLL 0x20800aff, open-gpu-kernel-modules 570.144). Reading it then costs no request to the
  card. The layout was read with clang's offsetof against NVIDIA's own headers (cl00de.h at 570.144, identical at
  570.190). A section whose timestamp is 0, all ones or an odd sequence number is not read as data. Before the page may
  be freed the helper stops the GSP's writes and checks that the timestamps stand still (tinygpu_helper/power_page.py,
  docs/tinygpu.md "Card sensors"). These scenarios use a fake page and a fake card; no card is opened.

  Scenario: The layout and the control blocks are NVIDIA's
    Then the sections sit at NVIDIA's offsets: throttle 96, utilization 112, P-state 264, power limit 280, temperature 296, average power 368, instant power 392
    And the link block is 8 bytes and the poll block 16 bytes with the interval at offset 8

  Scenario: The start zeroes the page, links it by its bus address, then asks for power, thermal and perf every second
    Given a fake card whose page is at bus address 0x123456789000 and starts full of other bytes
    When the page is started
    Then the controls sent were: link 0x123456789000, then poll mask 0x1a every 1000 ms
    And the page was all zeros before the first control
    And the helper logged "card_power_page: polling requested (page 0x123456789000, every 1000 ms)"

  Scenario: A page at bus address 0 is refused before anything is sent
    Given a fake card whose page is at bus address 0x0 and starts full of other bytes
    When the page is started
    Then the start raises naming "0 or not 4 KiB aligned" and no control was sent

  Scenario: A sample reads watts, degrees, the P-state and why clocks were cut
    Given a started page on a fake card
    And the GSP has written average power 52300 mW, instant power 140000 mW, temperature 15744, P-state 0x1 and clock reasons 0x44
    When the page is sampled
    Then the sample says "52.3 W, 61.5 degC, P0, clocks cut: software power cap, hardware thermal slowdown"
    And the sample's instant power is 140.0 W

  Scenario: A page the GSP has not written yet gives no numbers, not zeros
    Given a started page on a fake card
    When the page is sampled
    Then the sample is empty and says "nothing available yet"

  Scenario Outline: A section that is being written is left out, not read
    Given a started page on a fake card
    And the GSP has written average power 52300 mW, instant power 140000 mW, temperature 15744, P-state 0x1 and clock reasons 0x0
    And the temperature section's timestamp reads <stamp>
    When the page is sampled
    Then the sample has no temperature but has the power

    Examples:
      | stamp              |
      | 0xffffffffffffffff |
      | 0xff00000000000003 |
      | 0x0                |

  Scenario: The peaks over the run are kept and summed up in one line
    Given a started page on a fake card
    And the GSP has written average power 52300 mW, instant power 140000 mW, temperature 15744, P-state 0x1 and clock reasons 0x4
    When the page is sampled
    And the GSP has written average power 61000 mW, instant power 120000 mW, temperature 15360, P-state 0x1 and clock reasons 0x0
    And the page is sampled
    Then the summary is "peak 61.0 W average power, 140.0 W instant, 61.5 degC; clocks cut at some point: software power cap"

  Scenario: The normal stop turns polling off, unlinks the page and checks the timestamps stand still
    Given a started page on a fake card whose GSP is writing
    When the page is stopped
    Then the controls after the start were: poll mask 0, then link 0x0
    And the stop waited 2.5 s to see the page written, then 2.5 s to see it still
    And the stop returned true and the helper logged "card_power_page: polling stopped (timestamps still over 2.5 s)"

  Scenario: The rehearsal's order unlinks first, with polling still on, and only then turns polling off
    Given a started page on a fake card whose GSP is writing
    When the page is stopped in the order unlink-first
    Then the controls after the start were: link 0x0, then poll mask 0
    And the stop returned true and the helper logged "card_power_page: un-linked (timestamps still over 2.5 s)"

  Scenario: A GSP that keeps writing after the stop is reported loudly and the page counts as still written
    Given a started page on a fake card whose GSP keeps writing
    When the page is stopped
    Then the stop returned false and the helper logged "WARNING: the page may still be written"
    And the page still counts as polled

  Scenario: A stop control that fails is logged and the next one is still sent
    Given a started page on a fake card whose GSP is writing
    And the card fails the poll control with "RPC call 76 failed with result 86"
    When the page is stopped
    Then the controls after the start were: poll mask 0, then link 0x0
    And the stop returned false and the helper logged "result 86"

  Scenario: After end of file the stop sends both controls without waiting
    Given a started page on a fake card whose GSP is writing
    When the page is stopped without confirming
    Then the controls after the start were: poll mask 0, then link 0x0
    And the stop did not wait and the helper logged "polling off and unlink sent, not checked"

  Scenario Outline: The unlink-first order is used only in a test run that asks for it
    Then with EMFDTD_TINYGPU_RUSD_ORDER=<order> and EMFDTD_TINYGPU_TESTING=<testing> the stop order is <used>

    Examples:
      | order        | testing | used         |
      | unlink-first | 1       | unlink-first |
      | unlink-first | 0       | poll-first   |
      | other        | 1       | poll-first   |

  Scenario: A page the firmware never writes gives no result at the stop, not a "stopped"
    Given a started page on a fake card whose GSP never writes
    When the page is stopped
    Then the controls after the start were: poll mask 0, then link 0x0
    And the stop returned false and the helper logged "the firmware was never seen writing the page"

  Scenario: Samples that saw the page written spare the stop its first wait
    Given a started page on a fake card whose GSP is writing
    And the GSP has written average power 50000 mW, instant power 60000 mW, temperature 15000, P-state 0x1 and clock reasons 0x0
    When the page is sampled
    And the GSP has written average power 51000 mW, instant power 61000 mW, temperature 15100, P-state 0x1 and clock reasons 0x0
    And the page is sampled
    And the page is stopped
    Then the stop waited only 2.5 s, to see the page still
    And the stop returned true and the helper logged "polling stopped"

  Scenario Outline: A GSP that times out on one stop control is sent no further control
    Given a started page on a fake card whose GSP is writing
    And the card times out on the poll control
    When <stop>
    Then the controls after the start were: poll mask 0
    And the helper logged "skipped (the GSP did not answer the control before)"

    Examples:
      | stop                                   |
      | the page is stopped                    |
      | the page is stopped without confirming |

  Scenario: A firmware that clears the page's timestamps to 0 as it stops counts as still
    Given a started page on a fake card whose GSP is writing and clears the page when unlinked
    When the page is stopped in the order unlink-first
    Then the stop returned true and the helper logged "card_power_page: un-linked (timestamps still over 2.5 s)"

  Scenario Outline: Only a timestamp gone to 0 or left at the same valid value counts as still
    Then timestamps going from <before> to <after> count as <verdict>

    Examples:
      | before             | after              | verdict |
      | 0x1000             | 0x0                | still   |
      | 0x1000             | 0x1000             | still   |
      | 0x1000             | 0x2000             | writing |
      | 0x1000             | 0xffffffffffffffff | writing |
      | 0x1000             | 0xff00000000000001 | writing |
      | 0xffffffffffffffff | 0xffffffffffffffff | writing |
      | 0xff00000000000002 | 0xff00000000000002 | still   |

  # On a GB20x card whose GSP stays running at exit (card_power_page with gsp_resident_at_exit and
  # bus_master_off_at_exit; out/power-page-gb20x/DESIGN.md) nothing unloads the GSP. The stop is detection there:
  # it always checks, reads the GSP's status word for each stop control (the reply's control header, which
  # tinygrad's rm_control drops), and after the timestamps a second window must find the whole 464-byte struct
  # unchanged. A close it cannot confirm prints the card guard's R7 STOP marker once on stderr.
  Scenario: On a resident GSP the stop checks the timestamps, then the whole page, and reads polling off's status
    Given a started page on a fake card whose GSP is writing, on a resident GSP
    When the page is stopped
    Then the controls after the start were: poll mask 0, then link 0x0
    And the stop's controls went through the status path, and the GSP answered each with status 0
    And the stop waited 2.5 s to see the page written, then 2.5 s to see it still, then 2.5 s to see the whole page unchanged
    And the stop returned true and the helper logged "card_power_page: polling stopped (timestamps still over 2.5 s, then the whole page unchanged over 2.5 s more)"
    And stderr has no R7 marker

  Scenario: On a resident GSP a write to a section outside polling after the stop fails it, with the R7 marker
    Given a started page on a fake card whose GSP is writing, on a resident GSP
    And the GSP also writes the non-polled shadowErrCont section at every wait
    When the page is stopped
    Then the stop returned false and the helper logged "timestamps still, then the page changed (shadowErrCont@40)"
    And the page still counts as polled
    And stderr has the R7 marker "emfdtd card-guard: rule=R7 close=1" once, then a line starting "CARD GUARD STOP (R7)"

  Scenario: On a resident GSP the start's controls go through the status path too, and their answers are recorded, not acted on
    Given a page on a fake card whose GSP is writing, on a resident GSP, not yet started
    And the GSP answers the link with status 86
    When the page is started
    Then the start raised nothing, its controls went through the status path, and it recorded the link's 86 and the poll's 0
    And the helper logged "card_power_page: the GSP answered the start's control 0x20800afe with NOT_SUPPORTED (86)"
    And the helper logged "card_power_page: polling requested (page 0x123456789000, every 1000 ms)"

  Scenario: On a resident GSP a GSP that keeps writing fails the stop with the R7 marker
    Given a started page on a fake card whose GSP keeps writing, on a resident GSP
    When the page is stopped
    Then the stop returned false and the helper logged "WARNING: the page may still be written"
    And stderr has the R7 marker "emfdtd card-guard: rule=R7 close=1" once, then a line starting "CARD GUARD STOP (R7)"

  Scenario: On a resident GSP polling off refused by the GSP's own status fails the stop
    Given a started page on a fake card whose GSP is writing, on a resident GSP
    And the GSP answers polling off with status 86
    When the page is stopped
    Then the stop returned false and the helper logged "the GSP refused polling off: NOT_SUPPORTED (86)"
    And stderr has the R7 marker "emfdtd card-guard: rule=R7 close=1" once, then a line starting "CARD GUARD STOP (R7)"

  Scenario: On a resident GSP an unlink the GSP answers with an error is logged and not relied on
    Given a started page on a fake card whose GSP is writing, on a resident GSP
    And the GSP answers the unlink with status 31
    When the page is stopped
    Then the stop returned true and the helper logged "the GSP answered the unlink with INVALID_ARGUMENT (31) (kept, not relied on)"
    And stderr has no R7 marker

  Scenario: On a resident GSP a reply that names another control fails the stop
    Given a started page on a fake card whose GSP is writing, on a resident GSP
    And the GSP's reply to polling off names the control 0x20800a6a
    When the page is stopped
    Then the stop returned false and the helper logged "a reply for control 0x20800a6a, not 0x20800aff"
    And stderr has the R7 marker "emfdtd card-guard: rule=R7 close=1" once, then a line starting "CARD GUARD STOP (R7)"

  Scenario: On a resident GSP the stop after end of file still checks, since the GSP stays up
    Given a started page on a fake card whose GSP is writing, on a resident GSP
    When the page is stopped without confirming
    Then the stop waited 2.5 s to see the page written, then 2.5 s to see it still, then 2.5 s to see the whole page unchanged
    And the stop returned true and the helper logged "polling stopped (timestamps still over 2.5 s"

  Scenario: On a resident GSP a page the firmware never writes gives the R7 marker, not a pass
    Given a started page on a fake card whose GSP never writes, on a resident GSP
    When the page is stopped
    Then the stop returned false and the helper logged "the firmware was never seen writing the page"
    And stderr has the R7 marker "emfdtd card-guard: rule=R7 close=1" once, then a line starting "CARD GUARD STOP (R7)"

  Scenario Outline: At the exit of a helper whose resident page is still polled the R7 marker says the close steps were skipped
    Given a started page on a fake card whose GSP is writing, on a resident GSP
    When <before>
    And the helper process exits
    Then <stderr>

    Examples:
      | before                         | stderr                                                                                                       |
      | serving ends with no stop      | stderr has the R7 marker "emfdtd card-guard: rule=R7 close=2" once, then a line starting "CARD GUARD STOP (R7)" |
      | the page is stopped            | stderr has no R7 marker                                                                                      |

  Scenario: The R7 marker is printed once per helper, however many parts of the close fail
    Given a started page on a fake card whose GSP keeps writing, on a resident GSP
    When the page is stopped
    And the helper process exits
    Then stderr has the R7 marker "emfdtd card-guard: rule=R7 close=1" once, then a line starting "CARD GUARD STOP (R7)"

  Scenario Outline: An Ada card's page (no resident GSP) never prints the R7 marker and keeps its old stop
    Given a started page on a fake card whose GSP <gsp>
    When <stop>
    Then stderr has no R7 marker
    And no exit check was registered

    Examples:
      | gsp           | stop                                    |
      | keeps writing | the page is stopped                     |
      | is writing    | the page is stopped without confirming  |
      | never writes  | the page is stopped                     |

  Scenario: The R7 marker has the card guard's marker form, integers only, the farm worker's pattern
    Then the R7 marker for close 2 matches the farm worker's card guard marker pattern with rule 7 and close 2
