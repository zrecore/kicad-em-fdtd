Feature: A card that failed is stopped before the helper lets go of its memory
  After a failed GSP boot tinygrad 0.14.0 leaves the card as it was: bus mastering on and the GSP and SEC2 falcons
  free to run, while the TinyGPU server frees every host buffer once the helper's socket closes. A falcon that
  keeps DMA-ing then writes into freed and reused memory (out/tinygpu-intel-research-20261227/FINDINGS.md,
  "Safety"). So on every failure after a card is opened the helper first clears Bus Master Enable in PCI_COMMAND,
  then holds the GSP and SEC2 falcons in reset, and only then exits (tinygpu_helper/quiesce.py). Every scenario
  here uses a fake card that records its config and register writes in order; no card and no tinygrad are needed.

  Scenario: A boot that fails after the card is opened turns bus mastering off, then holds both falcons in reset
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it under the quiesce guard
    Then the card saw PCI_COMMAND written as 0x0402, then 1 written to 0x1103c0, then 1 written to 0x8403c0, then its close
    And the error the helper reports is the boot's own, unchanged
    And the helper logged "quiesce: bus master off" and "quiesce: GSP and SEC2 held in reset"
    And tinygrad's own exit teardown of the card is skipped

  Scenario: A quiesce step that fails does not stop the next one nor hide the original error
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its config writes fail
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it under the quiesce guard
    Then the card saw 1 written to 0x1103c0, then 1 written to 0x8403c0, then its close
    And the error the helper reports is the boot's own, unchanged
    And the helper logged why bus master could not be turned off

  Scenario: A failure before any card is opened writes nothing
    Given no card is attached
    When the helper's open fails with "no TinyGPU card is attached" before reaching the card
    Then nothing was written to any card
    And the error the helper reports is the open's own, unchanged
    And the helper logged that the quiesce was skipped because no card was opened

  Scenario: A Blackwell card gets bus master off but its falcons are left alone
    Given a fake Blackwell card whose PCI_COMMAND reads 0x0406
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it under the quiesce guard
    Then the card saw PCI_COMMAND written as 0x0402, then its close
    And the helper logged why the falcons were not held in reset

  Scenario: A card that no longer answers config reads is not written all ones
    Given a fake Ada card whose PCI_COMMAND reads 0xffff
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it under the quiesce guard
    Then the card saw 1 written to 0x1103c0, then 1 written to 0x8403c0, then its close
    And the helper logged that the card did not answer its config read

  Scenario: Quiescing twice writes once
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its GSP boot fails with "RPC call 4097 failed with result 101"
    When the helper opens it under the quiesce guard
    And the helper quiesces the card a second time
    Then the card saw PCI_COMMAND written as 0x0402, then 1 written to 0x1103c0, then 1 written to 0x8403c0, then its close

  Scenario: A failure during a run quiesces the card before the error goes back to emfdtd
    Given a helper serving a fake Ada card that opened cleanly, whose PCI_COMMAND reads 0x0406
    When the second STEP of a run fails on the card with "Device fault detected"
    Then the card saw PCI_COMMAND written as 0x0402, then 1 written to 0x1103c0, then 1 written to 0x8403c0, then the ERROR reply
    And the ERROR reply reads "device error: RuntimeError: Device fault detected"

  Scenario: A run that succeeds writes nothing to quiesce the card
    Given a helper serving a fake Ada card that opened cleanly, whose PCI_COMMAND reads 0x0406
    When a run of two STEPs succeeds and emfdtd sends QUIT
    Then nothing was written to any card
    And tinygrad's own exit teardown of the card still runs

  Scenario: A SIGTERM during the open is not quiesced, because it may have cut a server request in half
    Given a fake Ada card whose PCI_COMMAND reads 0x0406
    And its GSP boot is interrupted by a SIGTERM
    When the helper opens it under the quiesce guard
    Then the card saw its close only
    And the SystemExit is what the helper raises, unchanged
    And the helper logged that the quiesce was not attempted and why
