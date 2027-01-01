Feature: Trace lines inside the boot, so a card lost mid-boot is dated to a stage

  With EMFDTD_TINYGPU_TRACE on, the helper also writes synced lines inside tinygrad's boot (tinygpu_helper/
  boot_trace.py): after tinygrad's PCI reset returns (when it does one), immediately before the booter (with every
  host buffer allocated so far: size, bus address ranges, tinygrad's call site), immediately after it, and when the
  GSP's status queue comes up. Each sync costs 10 to 60 ms on the Intel Mac and shifts the stage under study, so
  there are no other lines inside the boot: buffers are kept in memory and written in the line before the booter
  (those allocated later in the open go in open_done or open_failed, those after the open are only counted). The
  hooks are installed only while the trace is on, and only on tinygrad 0.14.0's files. Stand-ins for tinygrad's ip
  and system modules record nothing of their own; the trace file is read back.

  Scenario: The stages of a boot each write one synced line, in order, and nothing else inside the boot
    Given the trace is on and the boot hooks are installed on stand-ins for tinygrad
    When a stand-in boot runs: the PCI reset, the falcon work with FWSEC and the booter, then the GSP start
    Then the trace's stage lines are driver_instances, open_begin, pci_reset_done, booter_begin, booter_done, gsp_status_queue_up and open_done

  # Information only, so open outcomes can be set against the count over time: TinyGPU's driver leaves one process
  # per enclosure power-on, and 50 were running when warm opens of an RTX 5070 Ti failed (cause not shown; the M1,
  # 2026-12-31; docs/tinygpu.md, "Is it ready?"). The count must never delay or fail an open.
  Scenario: Before each open the trace counts the TinyGPU driver's processes and servers, before open_begin
    Given the trace is on and the boot hooks are installed on stand-ins for tinygrad
    And the TinyGPU driver has 3 processes running and 3 servers registered
    When a stand-in boot runs: the PCI reset, the falcon work with FWSEC and the booter, then the GSP start
    Then the trace's stage lines start with driver_instances and open_begin and end with open_done
    And the driver_instances line has processes 3 and servers 3

  Scenario Outline: A count that cannot be read is written as unknown and the open goes on
    Given the trace is on and the boot hooks are installed on stand-ins for tinygrad
    And <problem>
    When a stand-in boot runs: the PCI reset, the falcon work with FWSEC and the booter, then the GSP start
    Then the trace's stage lines start with driver_instances and open_begin and end with open_done
    And the driver_instances line has processes <processes> and servers <servers>

    Examples:
      | problem                                   | processes | servers |
      | ps is missing and ioreg times out         | unknown   | unknown |
      | ps lists 2 TinyGPU driver processes and ioreg exits 1 | 2 | unknown |
      | the driver counter itself raises          | unknown   | unknown |

  Scenario: With the trace off the driver's processes are not counted
    Given stand-ins for tinygrad and no trace
    And a TinyGPU driver counter that records each time it is asked
    When a stand-in boot runs: the PCI reset, the falcon work with FWSEC and the booter, then the GSP start
    Then the driver counter was not asked

  Scenario: A card lost in the booter is dated to the booter
    Given the trace is on and the boot hooks are installed on stand-ins for tinygrad
    And the booter fails with "Booter failed to execute"
    When a stand-in boot runs: the PCI reset, the falcon work with FWSEC and the booter, then the GSP start
    Then the trace's stage lines end with booter_begin and open_failed

  Scenario: The boot's host buffers go in the line before the booter, in one line, and later ones in open_done
    Given the trace is on and the boot hooks are installed on stand-ins for tinygrad
    When a stand-in boot allocates a 16 KiB buffer whose pages are 0x1000, 0x2000, 0x3000 and 0x9000 from prep_booter before the booter, and a 4 KiB buffer after it
    And two more buffers are allocated after the open
    And the helper's trace finishes at exit
    Then no line was written per buffer
    And the booter_begin line lists one buffer of 16384 bytes, ranges 0x1000-0x4000 and 0x9000-0xa000, from prep_booter
    And the open_done line lists the 4096-byte buffer allocated after the booter
    And the exit line counts 2 buffers allocated after the open

  Scenario: With the trace off the boot hooks are not installed
    Given stand-ins for tinygrad and no trace
    When the boot hooks are asked to install
    Then nothing of tinygrad's stand-ins was replaced

  Scenario: On a tinygrad whose files differ the boot hooks are skipped, and the trace says so
    Given the trace is on
    When the boot hooks are asked to install on a tinygrad whose files are not 0.14.0's
    Then nothing of tinygrad's stand-ins was replaced
    And the trace has a boot_hooks_skipped line naming "0.14.0"
