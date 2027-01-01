Feature: A card whose boot did not complete is stopped before the helper lets go of its memory
  After a failed GSP boot tinygrad 0.14.0 leaves the card as it was: bus mastering on and the GSP and SEC2 falcons
  free to run, while the TinyGPU server frees every host buffer once the helper's socket closes. A falcon that
  keeps DMA-ing then writes into freed and reused memory (out/tinygpu-intel-research-20261227/FINDINGS.md,
  "Safety"). So when the boot does not complete the helper first clears Bus Master Enable in PCI_COMMAND, then
  holds the GSP and SEC2 falcons in reset, and only then exits (tinygpu_helper/quiesce.py). Every failure after a
  good open is left to tinygrad's own teardown, as before. A card whose PCI_COMMAND or vendor ID reads all ones has
  left the bus and is not touched again; before a register access only NVIDIA's vendor ID (0x10de) counts as answering. SIGTERM and SIGINT are held while the card opens. Every
  scenario uses a fake card that records its config and register accesses in order, and the card scenarios run
  the helper's real TinyGpuDevice on a stand-in for tinygrad; no card, no GPU and no tinygrad are needed.

  Scenario: A boot that does not complete turns bus mastering off, then holds both falcons in reset
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then the card saw PCI_COMMAND written as 0x0402, then 1 written to 0x1103c0, then 1 written to 0x8403c0, then its close
    And the error the helper reports is the boot's own, unchanged
    And the helper logged "quiesce: bus master off (PCI_COMMAND 0x0406 -> 0x0402, reads back 0x0402)" and "quiesce: GSP and SEC2 held in reset (0x1103c0 reads back 0x1, 0x8403c0 reads back 0x1)"
    And tinygrad never listed the card for its exit teardown

  Scenario: A refusal after a good open is left to tinygrad's teardown
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And the card answers with another card's PCI device id
    When the helper opens it as a run does
    Then the card saw its close only, with no write
    And the error the helper reports is a CardMismatch
    And tinygrad's own exit teardown of the card still runs

  Scenario: A Blackwell card whose boot does not complete gets bus master off but its falcons are left alone
    Given a fake Blackwell card whose PCI_COMMAND reads 0x0406
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then the card saw PCI_COMMAND written as 0x0402, then its close
    And the helper logged why the falcons were not held in reset

  Scenario: A failure before any card is opened writes nothing
    Given no card is attached
    When the helper opens it as a run does
    Then nothing was written to any card
    And the error the helper reports is the listing's refusal

  Scenario: A quiesce step that fails does not stop the next one nor hide the original error
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its config writes fail
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then the card saw 1 written to 0x1103c0, then 1 written to 0x8403c0, then its close
    And the error the helper reports is the boot's own, unchanged
    And the helper logged why bus master could not be turned off

  Scenario: A card whose PCI_COMMAND reads all ones has left the bus, and nothing more touches it
    Given a fake Ada card that has left the bus
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then after the first all-ones config read the card saw nothing but its close
    And the helper logged that the card has left the bus and is not touched again
    And tinygrad never listed the card for its exit teardown

  Scenario: A card that reads back all ones after its PCI_COMMAND write gets no register access
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And the card leaves the bus when its PCI_COMMAND is written
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then the card saw PCI_COMMAND written as 0x0402, then its close
    And after the first all-ones config read the card saw nothing but its close
    And the helper logged that the card has left the bus and is not touched again

  Scenario: A card that leaves the bus after the GSP's reset write gets no read-back and no SEC2 write
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And the card leaves the bus when its GSP reset is written
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then the card saw PCI_COMMAND written as 0x0402, then 1 written to 0x1103c0, then its close
    And after the first all-ones config read the card saw nothing but its close
    And no register was read after the GSP's reset write
    And the helper logged that the card has left the bus and is not touched again

  Scenario: A card whose vendor ID reads 0x0001 before a falcon reset gets no register access
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its vendor ID reads 0x0001 in a 2-byte read
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then the card saw PCI_COMMAND written as 0x0402, then its close
    And no register was written or read
    And the helper logged that the card is not ready and is not touched again, naming 0x0001

  Scenario: A card whose vendor ID is not NVIDIA's before a falcon reset gets no register access
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its vendor ID reads 0x1002 in a 2-byte read
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then the card saw PCI_COMMAND written as 0x0402, then its close
    And no register was written or read
    And the helper logged that the card is not ready and is not touched again, naming 0x1002

  Scenario: A vendor-ID read that fails before a falcon reset gets no register access
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its 2-byte vendor-ID read fails with "RPC failed: config read refused"
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then the card saw PCI_COMMAND written as 0x0402, then its close
    And no register was written or read
    And the helper logged that the card is not ready because its vendor-ID read failed, with bus master off

  Scenario: A vendor-ID read that fails after the bus-master write also failed says to switch the enclosure off
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its config writes fail
    And its 2-byte vendor-ID read fails with "RPC failed: config read refused"
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then no register was written or read
    And the helper logged that neither safeguard ran and to switch the enclosure off, shutting an Intel Mac down first

  Scenario: A card not ready after the bus-master write failed is told to be switched off
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its config writes fail
    And its vendor ID reads 0x0001 in a 2-byte read
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then no register was written or read
    And the helper logged that neither safeguard ran and to switch the enclosure off, shutting an Intel Mac down first

  Scenario: Only one falcon held while bus master was not confirmed off is told to be switched off
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its config writes fail
    And its 2-byte vendor-ID reads answer 0x10de, 0x10de, then 0x0001
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then the GSP reset was written and read back, and the SEC2 reset was not written
    And the helper logged that bus master was not confirmed off with only GSP held, and to switch off

  Scenario: A card that stops answering between the two falcon resets is said to have had one register write
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its 2-byte vendor-ID reads answer 0x10de, 0x10de, then 0x0001
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then the GSP reset was written and read back, and the SEC2 reset was not written
    And the helper logged that only GSP is held in reset and the card gets no further register access

  Scenario: A PCI_COMMAND of all ones from a card whose vendor ID still answers gets no write and no register access
    Given a fake Ada card whose PCI_COMMAND reads 0xffff
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then the card saw its close only, with no write
    And no register was written or read
    And the helper logged that PCI_COMMAND read all ones while the vendor ID read 0x10de
    And the helper logged that neither safeguard ran and to switch the enclosure off, shutting an Intel Mac down first

  Scenario: Every vendor-ID read before a register access is logged with its value
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then the helper logged the vendor ID 0x10de before each of the four register accesses

  Scenario: Each falcon reset write and its read-back come right after a vendor-ID config read
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then each register write and read came right after a vendor-ID config read

  Scenario: A warm card refused by refuse_warm_open is stopped, and never reset
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its record has refuse_warm_open on and its WPR2 reads 0x12340
    When the helper opens it as a run does
    Then the card saw PCI_COMMAND written as 0x0402, then 1 written to 0x1103c0, then 1 written to 0x8403c0, then its close
    And the card was never reset and tinygrad's early init never ran
    And the error the helper reports says "power-cycle the enclosure"

  Scenario: Quiescing twice writes once
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    And the helper quiesces the card a second time
    Then the card saw PCI_COMMAND written as 0x0402, then 1 written to 0x1103c0, then 1 written to 0x8403c0, then its close

  Scenario: With the trace on, a boot that fails writes a line before the open, then the quiesce's, then the failure
    Given the helper's trace is on
    And a fake Ada card whose PCI_COMMAND reads 0x0406
    And its PCI Status reads 0x2010
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then the trace's phases after start are driver_instances, open_begin, open_pci_status, quiesce_done and open_failed
    And the open_pci_status line has PCI Status 0x2010, read before tinygrad's own early init
    And the open_failed line names "RPC call 4097 failed with result 101"

  Scenario: With the trace on, a clean open and tinygrad's unload write lines before and after the unload, the guard's counters after it
    Given the helper's trace is on
    And a card-access guard counts the card's requests
    And a fake Ada card whose PCI_COMMAND reads 0x0406
    And its PCI Status reads 0x2010
    When the helper opens it as a run does
    And tinygrad unloads the card at exit
    Then the trace's phases after start are driver_instances, open_begin, open_pci_status, open_done, unload_begin and unload_done
    And the unload_begin and unload_done lines have PCI Status 0x2010
    And the unload_done line carries the guard's counters

  Scenario: A failure during a run is left to tinygrad's teardown, and its error text is unchanged
    Given a helper serving a fake Ada card that opened cleanly, whose PCI_COMMAND reads 0x0406
    When the second STEP of a run fails on the card with "Device fault detected"
    Then nothing was written to any card
    And the ERROR reply reads "device error: RuntimeError: Device fault detected"
    And tinygrad's own exit teardown of the card still runs

  Scenario: A run that succeeds writes nothing to quiesce the card
    Given a helper serving a fake Ada card that opened cleanly, whose PCI_COMMAND reads 0x0406
    When a run of two STEPs succeeds and emfdtd sends QUIT
    Then nothing was written to any card
    And tinygrad's own exit teardown of the card still runs

  Scenario: A SIGTERM during a boot that fails is held, and acts after the quiesce
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And a SIGTERM arrives in the middle of one of the boot's requests to the server
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it with signals held, as --serve does
    Then the request finished before anything else touched the card
    And the card saw PCI_COMMAND written as 0x0402, then 1 written to 0x1103c0, then 1 written to 0x8403c0, then the SIGTERM handler
    And the helper exits with status 143, having printed the boot's error

  Scenario: A SIGTERM during a boot that succeeds is held, and then ends the helper the normal way
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And a SIGTERM arrives in the middle of one of the boot's requests to the server
    When the helper opens it with signals held, as --serve does
    Then nothing was written to any card
    And the helper exits with status 143 after the open returned, with tinygrad's teardown still to run

  Scenario: A SystemExit that still reaches the boot is not quiesced, because it may have cut a request in half
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its GSP boot is interrupted by a SystemExit
    When the helper opens it as a run does
    Then the card saw its close only
    And the SystemExit is what the helper raises, unchanged
    And the helper logged that the quiesce was not attempted and why

  Scenario: A second signal during the open aborts at once, with no quiesce writes
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And two SIGTERMs arrive in the middle of one of the boot's requests to the server
    And an abort is recorded instead of ending the test process
    When the helper opens it with signals held, as --serve does
    Then the open stopped at once, inside that request
    And the helper printed the waiting line once
    And nothing was written to any card
    And the abort was for SIGTERM

  Scenario: A process holding its signals dies at once of a second Ctrl-C
    Given a process that holds its signals for an open that takes 5 seconds
    When it gets Ctrl-C twice
    Then it ends by SIGINT within 2 seconds, before the open finished
    And it printed the waiting line once

  Scenario: Setup prints its failure line before a held signal ends it
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And a SIGTERM arrives in the middle of one of the boot's requests to the server
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When setup opens it to record it
    Then the card saw PCI_COMMAND written as 0x0402, then 1 written to 0x1103c0, then 1 written to 0x8403c0, then setup's failure line, then the SIGTERM handler
    And setup's failure line names the boot's error

  Scenario: The fail:BOOT test hook fails the boot after the booter, inside the guard, and the quiesce runs
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And the test variables EMFDTD_TINYGPU_TESTING=1 and EMFDTD_TINYGPU_TEST_HOOK=fail:BOOT
    And the boot waits for the GSP's status queue after the booter has run
    When the helper arms its test hook and opens the card as --serve does
    Then the card saw PCI_COMMAND written as 0x0402, then 1 written to 0x1103c0, then 1 written to 0x8403c0, then its close
    And the error says the failure was forced by the test hook
    And the helper logged that the hook was armed and that the boot failed on purpose

  Scenario: The fail:BOOT test hook cannot be armed without EMFDTD_TINYGPU_TESTING=1
    Given the test variable EMFDTD_TINYGPU_TEST_HOOK=fail:BOOT alone
    When the helper reads its test hook
    Then the hook is refused, naming EMFDTD_TINYGPU_TESTING
    And arming the forced failure directly without the variable is refused too, leaving tinygrad's queue as it was
    And fail:BOOT on the reference device is refused
