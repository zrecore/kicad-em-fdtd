Feature: A card whose boot did not complete is stopped before the helper lets go of its memory
  After a failed GSP boot tinygrad 0.14.0 leaves the card as it was: bus mastering on and the GSP and SEC2 falcons
  free to run, while the TinyGPU server frees every host buffer once the helper's socket closes. A falcon that
  keeps DMA-ing then writes into freed and reused memory (out/tinygpu-intel-research-20261227/FINDINGS.md,
  "Safety"). So when the boot does not complete the helper first clears Bus Master Enable in PCI_COMMAND, then
  holds the GSP and SEC2 falcons in reset, and only then exits (tinygpu_helper/quiesce.py). Every failure after a
  good open is left to tinygrad's own teardown, as before. SIGTERM and SIGINT are held while the card opens. Every
  scenario uses a fake card that records its config and register accesses in order, and the card scenarios run
  the helper's real TinyGpuDevice on a stand-in for tinygrad; no card, no GPU and no tinygrad are needed.

  Scenario: A boot that does not complete turns bus mastering off, then holds both falcons in reset
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then the card saw PCI_COMMAND written as 0x0402, then 1 written to 0x1103c0, then 1 written to 0x8403c0, then its close
    And the error the helper reports is the boot's own, unchanged
    And the helper logged "quiesce: bus master off" and "quiesce: GSP and SEC2 held in reset"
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

  Scenario: A card that no longer answers config reads is not written all ones
    Given a fake Ada card whose PCI_COMMAND reads 0xffff
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    Then the card saw 1 written to 0x1103c0, then 1 written to 0x8403c0, then its close
    And the helper logged that the card did not answer its config read

  Scenario: Quiescing twice writes once
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it as a run does
    And the helper quiesces the card a second time
    Then the card saw PCI_COMMAND written as 0x0402, then 1 written to 0x1103c0, then 1 written to 0x8403c0, then its close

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
