Feature: Opt-in boot overrides for a card that crashes its host at the GSP start, off by default

  On an Intel MacBook Pro 2018 an RTX 4060 Ti (AD106) crashed the Mac at every GSP start under tinygrad 0.14.0. One
  cold start came up after two things tinygrad 0.14.0 omits were done before the boot: the card's sysmem flush
  pointed at a valid, zeroed host page (NV_PFB_NISO_FLUSH_SYSMEM_ADDR, as NVIDIA's driver does at
  kmemsysConstructEngine) and its PCIe link pinned at its current speed (Link Control 2). Which of the two mattered
  is unknown. Each is a per-card switch, sysmem_flush_page and pcie_link_pin, with refuse_warm_open (refuse a card
  whose WPR2 is up instead of letting tinygrad reset it). All are off by default and refused unless tinygrad's files
  are 0.14.0's; sysmem_flush_page and pcie_link_pin are refused on GB20x (tinygpu_helper/overrides.py,
  docs/tinygpu.md "Boot overrides"; guard_card_access has its own feature, card_access_guard.feature). These scenarios run against stand-ins for tinygrad's modules and a fake card that records every
  config and register access, the page allocation and the first falcon reset in one ordered list; no card is opened.

  Scenario: Every switch is named with its state, and all eleven parse
    Given a card record with sysmem_flush_page on and pcie_link_pin off
    Then its description names gsp_fw_570_190 off, gsp_resident_at_exit off, bus_master_off_at_exit off, sysmem_flush_page on, pcie_link_pin off, refuse_warm_open off, guard_card_access off, card_sensors off, card_power_page off, card_temp_control off and guard_unwatched off

  Scenario: The flush page on a Blackwell card is refused before the card is opened
    Given stand-ins for tinygrad's ip, nvdev and ops_nv modules
    When sysmem_flush_page is installed for PCI device 2c05
    Then it is refused naming "sysmem_flush_page" and "GB20x", and every module is unchanged

  Scenario Outline: A boot override on a tinygrad whose files differ is refused
    Given stand-ins for tinygrad's ip, nvdev and ops_nv modules
    When <name> is installed for PCI device 2803 on a tinygrad whose files are not 0.14.0's
    Then it is refused naming "0.14.0" and "setup.sh", and every module is unchanged

    Examples:
      | name              |
      | sysmem_flush_page |
      | pcie_link_pin     |
      | refuse_warm_open  |
      | guard_card_access |

  Scenario: On an Intel Mac a card is opened only with guard_card_access on
    Given stand-ins for tinygrad's ip, nvdev and ops_nv modules
    When the overrides of a card with none on are installed on an Intel Mac
    Then it is refused naming "guard_card_access" and "freeze", and every module is unchanged
    And with guard_card_access on the same card is accepted on an Intel Mac
    And with none on it is accepted on Apple silicon and on Linux x86_64

  Scenario: Only the boot overrides that are on are installed, each at its own seam
    Given stand-ins for tinygrad's ip, nvdev and ops_nv modules
    When pcie_link_pin is installed for PCI device 2803
    Then nvdev builds both falcon classes from the overrides' subclasses
    And nvdev's GSP class, ip's firmware fetch and ops_nv's NVDev are unchanged

  Scenario: Turning the boot overrides on records them for the card, by its PCI id
    Given a kernel cache with an Ada card 746710de2803aaaa and a Blackwell card 746710de2c05aaaa set up
    When sysmem_flush_page, pcie_link_pin and refuse_warm_open are turned on for the Ada card
    Then its record says all three on and nothing was downloaded
    And turning sysmem_flush_page on for the Blackwell card is refused
    And turning pcie_link_pin on for the Blackwell card is refused
    And turning refuse_warm_open on for the Blackwell card is recorded

  Scenario: The flush page is pointed at before the first falcon reset, _HI then _ADDR, and read back
    Given a fake Ada card whose flush page is at host address 0x123456789000
    When the card boots with sysmem_flush_page on
    Then the card saw the page allocated and zeroed in init_sw, then 0x12 written to 0x100c40, then 0x34567890 written to 0x100c10, then both read back, then the first falcon reset
    And the helper logged "sysmem_flush_page: NV_PFB_NISO_FLUSH_SYSMEM_ADDR_HI 0x100c40 0x0 -> 0x12, NV_PFB_NISO_FLUSH_SYSMEM_ADDR 0x100c10 0x0 -> 0x34567890 (page 0x123456789000), read back"
    And the page is still referenced after the falcon object is gone

  Scenario: A flush register that does not read back what was written refuses the boot
    Given a fake Ada card whose flush page is at host address 0x123456789000
    And its flush registers ignore writes
    When the card boots with sysmem_flush_page on
    Then the boot is refused naming "NV_PFB_NISO_FLUSH_SYSMEM_ADDR" and "reads back"
    And the first falcon reset never happened

  Scenario Outline: A page the two fields cannot hold is refused before any register write
    Given a fake Ada card whose flush page is at host address <address>
    When the card boots with sysmem_flush_page on
    Then the boot is refused naming "<words>"
    And no register was written

    Examples:
      | address          | words           |
      | 0x123456789800   | 4 KiB aligned   |
      | 0x800000000000   | 47-bit          |
      | 0x0              | cannot be told  |

  Scenario: A clean unload points the flush back at 0, after the GSP's unload
    Given a fake Ada card whose flush page is at host address 0x123456789000
    When the card boots with sysmem_flush_page on
    And tinygrad unloads the card cleanly at exit
    Then after the GSP's unload the card saw 0 written to 0x100c40, then 0 written to 0x100c10
    And the helper logged "sysmem_flush_page: flush registers back to 0 after the clean unload (read back 0x0, 0x0)"

  Scenario: At a clean close bus mastering goes off before the flush registers go to 0
    Given a fake Ada card whose flush page is at host address 0x123456789000
    When the card boots with sysmem_flush_page on
    And tinygrad unloads the card cleanly at exit
    Then after the GSP's unload the card saw PCI_COMMAND written 0x0402 and read back, then 0 written to 0x100c40, then 0 written to 0x100c10
    And no flush register was written after the GSP's unload while bus mastering was on
    And the helper logged "sysmem_flush_page: bus master off at close (PCI_COMMAND 0x0406 -> 0x0402, reads back 0x0402, PCI Status 0x0010)"

  # The 2026-12-31 review: the flush page's close fails the card's close as bus_master_off_at_exit's does.
  Scenario: A flush-page close that cannot turn bus mastering off fails the close: the helper exits 71
    Given a fake Ada card whose flush page is at host address 0x123456789000
    When the card boots with sysmem_flush_page on
    And the card's PCI_COMMAND reads 0xffff from now on
    And the helper's unload after serving unloads the card cleanly
    Then the helper logged "sysmem_flush_page: flush registers left as they are (bus master not confirmed off)"
    And the helper logged a line starting "the card's close failed"
    And the helper's exit status after serving is 71

  # The same for card_power_page's own close on an Ada card (no flush page, no bus_master_off_at_exit): the
  # falcon's fini_hw turns bus mastering off for the page, and a close that cannot confirm it fails the close.
  Scenario: A card_power_page close on an Ada card that cannot turn bus mastering off fails the close: the helper exits 71
    Given a fake Ada card whose flush page is at host address 0x123456789000
    When the card boots with card_power_page on
    And the card's PCI_COMMAND reads 0xffff from now on
    And the helper's unload after serving unloads the card cleanly
    Then the helper logged a line starting "the card's close failed (card_power_page: bus mastering NOT confirmed off"
    And the helper's exit status after serving is 71

  Scenario: A clean flush-page close through the helper's unload exits 0
    Given a fake Ada card whose flush page is at host address 0x123456789000
    When the card boots with sysmem_flush_page on
    And the helper's unload after serving unloads the card cleanly
    Then the helper's exit status after serving is 0

  Scenario: At a close where PCI_COMMAND reads all ones nothing is written
    Given a fake Ada card whose flush page is at host address 0x123456789000
    When the card boots with sysmem_flush_page on
    And the card leaves the bus before tinygrad unloads it cleanly at exit
    Then nothing was written to the card after the GSP's unload
    And the helper logged that bus mastering and the flush registers were left alone because PCI_COMMAND reads 0xffff

  Scenario: With the trace on, the flush page, the pin and the clearing each write a line with old and new values
    Given the helper's trace is on for the boot overrides
    And a fake Ada card whose flush page is at host address 0x123456789000
    When the card boots with sysmem_flush_page and pcie_link_pin on
    And tinygrad unloads the card cleanly at exit
    Then the trace's boot override lines are sysmem_flush_page, pcie_link_pin, bus_master_off_at_close and flush_cleared
    And the bus_master_off_at_close line has PCI_COMMAND 0x0406 before, 0x0402 after and PCI Status 0x0010
    And the sysmem_flush_page line has _HI 0x0 -> 0x12 and _ADDR 0x0 -> 0x34567890, and the pin line 0x4 -> 0x23

  Scenario: An unload that fails leaves the flush registers as they are
    Given a fake Ada card whose flush page is at host address 0x123456789000
    When the card boots with sysmem_flush_page on
    And tinygrad's GSP unload at exit fails
    Then no register was written after the boot

  Scenario Outline: The link is pinned at its current speed before the first falcon reset
    Given a fake Ada card whose Link Status reads <status> and Link Control 2 reads <control>
    When the card boots with pcie_link_pin on
    Then the card saw <pinned> written to Link Control 2 before the first falcon reset, and read back with Link Status
    And the helper logged "pcie_link_pin: Link Control 2 <control> -> <pinned> (target <speed>, hardware autonomous speed changes off), Link Status <status>"

    Examples:
      | status | control | pinned | speed    |
      | 0x1043 | 0x0004  | 0x0023 | 8 GT/s   |
      | 0x1044 | 0x0044  | 0x0064 | 16 GT/s  |

  Scenario Outline: A link below 8 GT/s is not pinned, and the boot is refused
    Given a fake Ada card whose Link Status reads <status> and Link Control 2 reads 0x0004
    When the card boots with pcie_link_pin on
    Then the boot is refused naming "<speed>" and "power-cycle the enclosure"
    And no config register was written
    And the first falcon reset never happened

    Examples:
      | status | speed    |
      | 0x1041 | 2.5 GT/s |
      | 0x1042 | 5 GT/s   |

  Scenario: A pin that does not take refuses the boot
    Given a fake Ada card whose Link Status reads 0x1043 and Link Control 2 reads 0x0004
    And its Link Control 2 ignores writes
    When the card boots with pcie_link_pin on
    Then the boot is refused naming "pcie_link_pin" and "did not take"
    And the first falcon reset never happened

  Scenario: A link that changes when it is pinned refuses the boot
    Given a fake Ada card whose Link Status reads 0x1043 and Link Control 2 reads 0x0004
    And its link retrains to 2.5 GT/s when Link Control 2 is written
    When the card boots with pcie_link_pin on
    Then the boot is refused naming "pcie_link_pin" and "Link Status changed"
    And the first falcon reset never happened

  Scenario: A card with no PCI Express capability refuses the pin
    Given a fake Ada card with no PCI Express capability
    When the card boots with pcie_link_pin on
    Then the boot is refused naming "pcie_link_pin" and "PCI Express capability"
    And no config register was written

  Scenario: A Blackwell card's link is not pinned: the pin was tried only on an AD106
    Given stand-ins for tinygrad's ip, nvdev and ops_nv modules
    When pcie_link_pin is installed for PCI device 2c05
    Then it is refused naming "pcie_link_pin" and "GB20x", and every module is unchanged

  Scenario: A warm card is refused before tinygrad's reset, with the way out in the message
    Given a fake Ada card whose WPR2 reads 0x12340
    When the card's device is built with refuse_warm_open on
    Then the build is refused naming "WPR2" and "power-cycle the enclosure"
    And the card was neither reset nor had its PCI_COMMAND written, and tinygrad's early init never ran

  Scenario: A cold card under refuse_warm_open opens as usual
    Given a fake Ada card whose WPR2 reads 0x0
    When the card's device is built with refuse_warm_open on
    Then tinygrad's early init ran
    And the helper logged "refuse_warm_open: WPR2 is down (NV_PFB_PRI_MMU_WPR2_ADDR_HI 0x1fa828 reads 0x0): a cold card, opened as usual"

  Scenario: The installed tinygrad has the seams the boot overrides use
    Given the helper's Python with tinygrad 0.14.0 (EMFDTD_TINYGPU_PYTHON) for the boot overrides
    When the boot overrides are installed there for an AD106 PCI id without opening a card
    Then nvdev builds NV_FLCN and NV_FLCN_COT from the overrides' subclasses and ops_nv builds the overrides' NVDev
    And nvdev's GSP class is the overrides' subclass, with its own fini_hw
    And RemotePCIDevice's requests are the card-access guard's, inherited unchanged by TinyGPU's device
    And tinygrad's own WPR2 register is at 0x1fa828

  Scenario: With card_power_page on and no flush page, a clean close turns bus mastering off after the GSP's unload
    Given a fake Ada card whose flush page is at host address 0x123456789000
    When the card boots with card_power_page on
    And tinygrad unloads the card cleanly at exit
    Then after the GSP's unload the card saw PCI_COMMAND written 0x0402 and read back, and no flush register was written
    And the helper logged "card_power_page: bus master off at close (PCI_COMMAND 0x0406 -> 0x0402, reads back 0x0402, PCI Status 0x0010)"

  Scenario: A Blackwell card with card_power_page on has bus mastering turned off at the close too
    Given a fake Blackwell card whose Link Status reads 0x1043 and Link Control 2 reads 0x0004
    When the card boots with card_power_page on
    And tinygrad unloads the card cleanly at exit
    Then after the GSP's unload the card saw PCI_COMMAND written 0x0402 and read back, and no flush register was written

  Scenario Outline: On an Intel Mac card_power_page needs the guard, the flush page and driver build 4 or later
    Given stand-ins for tinygrad's ip, nvdev and ops_nv modules
    When card_power_page is installed on an Intel Mac with <switches> on and TinyGPU driver build <build>
    Then it is <verdict>

    Examples:
      | switches                                 | build | verdict                                              |
      | guard_card_access                        | 4     | refused naming "sysmem_flush_page"                   |
      | guard_card_access and sysmem_flush_page  | 3     | refused naming "build 4 or later"                    |
      | guard_card_access and sysmem_flush_page  | none  | refused naming "build 4 or later"                    |
      | guard_card_access and sysmem_flush_page  | 4     | accepted                                             |
      | guard_card_access and sysmem_flush_page  | 5     | accepted                                             |

  Scenario Outline: The TinyGPU driver build is read from the system extension listing
    When the system extension listing is <listing>
    Then the driver build read is <build>

    Examples:
      | listing                                                                                         | build |
      | "*\t*\t-\torg.tinygrad.tinygpu.driver2 (1.0.0/4)\tTinyGPU\t[activated enabled]"               | 4     |
      | "*\t*\t-\torg.tinygrad.tinygpu.driver2 (1.0.0/3)\tTinyGPU\t[terminated waiting to uninstall]" | none  |
      | "*\t*\t-\torg.tinygrad.tinygpu.driver2 (1.0.0/3)\tTinyGPU\t[activated enabled]"               | 3     |
      | "*\t*\t-\tcom.example.other (2.0.0/9)\tOther\t[activated enabled]"                            | none  |
      | ""                                                                                              | none  |
      | "*\t*\tABCDE12345\torg.tinygrad.tinygpu.driver2 (1.0.0/5)\tTinyGPU\t[activated enabled]"      | none  |
      | "*\t*\t-\torg.tinygrad.tinygpu.driver2 (1.0.0/3)\tTinyGPU\t[activated enabled]\n*\t*\t-\torg.tinygrad.tinygpu.driver2 (1.0.0/4)\tTinyGPU\t[activated enabled]" | 3     |
      | "*\t*\t-\torg.tinygrad.tinygpu.driver2 (1.0.0/4)\tTinyGPU\t[activated disabled]"              | none  |

  Scenario: With gsp_resident_at_exit and bus_master_off_at_exit, a Blackwell card's close leaves the GSP running, then turns bus mastering off
    Given a fake Blackwell card whose Link Status reads 0x1043 and Link Control 2 reads 0x0004
    When the card boots with gsp_resident_at_exit and bus_master_off_at_exit on
    And tinygrad closes the card at exit with its GSP left resident
    Then the helper logged "gsp_resident_at_exit: the GSP of GB203 stays running"
    And after the GSP's fini the card saw PCI_COMMAND written 0x0402 and read back, and no register written
    And the helper logged "bus_master_off_at_exit: bus master off at close (PCI_COMMAND 0x0406 -> 0x0402, reads back 0x0402, PCI Status 0x0010)"
    And the helper's exit status after serving is 0

  Scenario: The resident close with bus_master_off_at_exit logs the read-back's two bits and traces them
    Given the helper's trace is on for the boot overrides
    And a fake Blackwell card whose Link Status reads 0x1043 and Link Control 2 reads 0x0004
    When the card boots with gsp_resident_at_exit and bus_master_off_at_exit on
    And tinygrad closes the card at exit with its GSP left resident
    Then the helper logged "bus_master_off_at_exit: command at close: bus_master=0 memory=1 (PCI_COMMAND 0x0402)"
    And the trace has a bm_off_at_exit_close line with command 0x0402, bus_master 0 and memory 1

  Scenario: A bus_master_off_at_exit write that raises is reported loudly, in the log and the trace
    Given the helper's trace is on for the boot overrides
    And a fake Blackwell card whose Link Status reads 0x1043 and Link Control 2 reads 0x0004
    And its PCI_COMMAND write raises
    When the card boots with gsp_resident_at_exit and bus_master_off_at_exit on
    And tinygrad closes the card at exit with its GSP left resident
    Then the helper logged a line starting "bus_master_off_at_exit: FAILED at close: bus mastering NOT confirmed off"
    And the trace has a bm_off_at_exit_failed line
    And the helper's exit status after serving is 71

  Scenario: A bus_master_off_at_exit read-back that still has bus mastering on is reported loudly
    Given the helper's trace is on for the boot overrides
    And a fake Blackwell card whose Link Status reads 0x1043 and Link Control 2 reads 0x0004
    And its PCI_COMMAND ignores writes
    When the card boots with gsp_resident_at_exit and bus_master_off_at_exit on
    And tinygrad closes the card at exit with its GSP left resident
    Then the helper logged "bus_master_off_at_exit: FAILED at close: bus mastering NOT confirmed off (command at close: bus_master=1 memory=1, PCI_COMMAND 0x0406)"
    And the trace has a bm_off_at_exit_failed line
    And the helper's exit status after serving is 71

  # The 2026-12-31 review (HIGH): a close that cannot turn bus mastering off fails the card's close like a failed
  # unload, so the helper exits 71 and emfdtd prints no card-closed line (the farm then stands the eGPU down).
  Scenario: A card that has left the bus at the resident close fails the close: the helper exits 71
    Given the helper's trace is on for the boot overrides
    And a fake Blackwell card whose Link Status reads 0x1043 and Link Control 2 reads 0x0004
    When the card boots with gsp_resident_at_exit and bus_master_off_at_exit on
    And the card's PCI_COMMAND reads 0xffff from now on
    And tinygrad closes the card at exit with its GSP left resident
    Then after the GSP's fini the card saw no config or register write
    And the helper logged "bus_master_off_at_exit: FAILED at close: bus mastering NOT confirmed off (PCI_COMMAND reads 0xffff: the card has left the bus)"
    And the helper logged a line starting "the card's close failed"
    And the trace has a bm_off_at_exit_failed line
    And the helper's exit status after serving is 71

  Scenario: bus_master_off_at_exit writes nothing at the close of a chip that does not read as GB20x
    Given the helper's trace is on for the boot overrides
    And a fake Blackwell card whose Link Status reads 0x1043 and Link Control 2 reads 0x0004
    When the card boots with gsp_resident_at_exit and bus_master_off_at_exit on
    And the chip reads AD106 at the close
    And tinygrad closes the card at exit with its GSP left resident
    Then after the GSP's fini the card saw no config or register write
    And the helper logged "bus_master_off_at_exit: FAILED at close: not applied, the chip reads AD106, not GB20x; bus mastering left as it is"
    And the trace has a bm_off_at_exit_failed line
    And the helper's exit status after serving is 71

  Scenario: bus_master_off_at_exit adds only NV_FLCN_COT to what gsp_resident_at_exit replaces
    Given stand-ins for tinygrad's ip, nvdev and ops_nv modules
    When gsp_resident_at_exit and bus_master_off_at_exit are installed for PCI device 2c05
    Then NV_GSP and NV_FLCN_COT are replaced, and NV_FLCN and ops_nv's NVDev are tinygrad's own

  Scenario: bus_master_off_at_exit logs the first PCI_COMMAND the open reads, without a request of its own
    Given the helper's trace is on for the boot overrides
    And a stand-in for tinygrad's system module whose PCI_COMMAND reads 0x0402
    When gsp_resident_at_exit and bus_master_off_at_exit are installed for PCI device 2c05 with that system module
    And tinygrad's open reads PCI_COMMAND twice and the vendor ID once
    Then the helper logged "bus_master_off_at_exit: command at open: bus_master=0 memory=1 (PCI_COMMAND 0x0402)" once
    And the system module answered exactly the three reads tinygrad made
    And the trace has a bm_off_at_exit_open line with command 0x0402, bus_master 0 and memory 1

  Scenario: Without bus_master_off_at_exit tinygrad's system module is not touched
    Given stand-ins for tinygrad's ip, nvdev and ops_nv modules
    And a stand-in for tinygrad's system module whose PCI_COMMAND reads 0x0402
    When gsp_resident_at_exit is installed for PCI device 2c05 with that system module
    Then the system module's read_config is tinygrad's own

  Scenario: With gsp_resident_at_exit alone, a Blackwell card's close leaves bus mastering on, as before
    Given a fake Blackwell card whose Link Status reads 0x1043 and Link Control 2 reads 0x0004
    When the card boots with gsp_resident_at_exit on
    And tinygrad closes the card at exit with its GSP left resident
    Then after the GSP's fini the card saw no config or register write

  Scenario: bus_master_off_at_exit on an Ada card is refused before the card is opened, as the resident switch is
    Given stand-ins for tinygrad's ip, nvdev and ops_nv modules
    When bus_master_off_at_exit is installed for PCI device 2803
    Then it is refused naming "bus_master_off_at_exit" and "GB20x", and every module is unchanged

  Scenario: Turning bus_master_off_at_exit on records it for a Blackwell card and refuses it for an Ada card
    Given a kernel cache with a Blackwell card and an Ada card set up
    When bus_master_off_at_exit is turned on with gsp_resident_at_exit for the Blackwell card
    Then the Blackwell card's record says gsp_resident_at_exit on and bus_master_off_at_exit on
    And turning bus_master_off_at_exit on for the Ada card is refused naming "GB20x"

  # Measured only with the GSP resident (2026-12-30), and without it a failed GSP unload stops tinygrad's teardown
  # before the falcon's fini_hw, so the switch would neither write nor say anything there: refused instead.
  Scenario: bus_master_off_at_exit without gsp_resident_at_exit is refused at setup, by the check and before the card is opened
    Given a kernel cache with a Blackwell card and an Ada card set up
    Then turning bus_master_off_at_exit on alone for the Blackwell card is refused naming "gsp_resident_at_exit"
    And turning gsp_resident_at_exit off on the Blackwell card with both on is refused naming "bus_master_off_at_exit=off"
    And turning both off on the Blackwell card is recorded
    And the overrides check fails for a Blackwell record with bus_master_off_at_exit on and gsp_resident_at_exit off
    Given stand-ins for tinygrad's ip, nvdev and ops_nv modules
    When bus_master_off_at_exit is installed for PCI device 2c05
    Then it is refused naming "bus_master_off_at_exit" and "gsp_resident_at_exit", and every module is unchanged

  # 2026-12-31 (out/power-page-gb20x/DESIGN.md): on a GSP left running at exit, what keeps a freed page unwritten
  # is bus mastering off at the close and the next open's reset before bus mastering returns (nvdev.py:105-111),
  # so the page is allowed there only with all three switches; the close then is bus_master_off_at_exit's.
  Scenario: card_power_page with bus_master_off_at_exit needs the resident GSP, and with all three the install is accepted
    Given stand-ins for tinygrad's ip, nvdev and ops_nv modules
    When card_power_page and bus_master_off_at_exit are installed for PCI device 2c05
    Then it is refused naming "bus_master_off_at_exit" and "gsp_resident_at_exit", and every module is unchanged
    When card_power_page, gsp_resident_at_exit and bus_master_off_at_exit are installed for PCI device 2c05
    Then the install applied gsp_resident_at_exit, bus_master_off_at_exit and card_power_page, the page on a resident GSP
    And NV_GSP and NV_FLCN_COT are replaced, and the falcon's close is bus_master_off_at_exit's
    And with card_power_page and bus_master_off_at_exit both on, the falcon's close would be bus_master_off_at_exit's

  Scenario: Setup and the check refuse card_power_page on a resident card without bus_master_off_at_exit, naming it
    Given a kernel cache with a Blackwell card and an Ada card set up
    Then turning card_power_page on for the Blackwell card resident with bus_master_off_at_exit off is refused naming "bus_master_off_at_exit=on"
    And turning card_power_page on for the Blackwell card resident with bus_master_off_at_exit on is recorded
    And turning bus_master_off_at_exit off on the Blackwell card with the page resident is refused naming "card_power_page"
    And the overrides check fails for a Blackwell record with card_power_page and gsp_resident_at_exit on but not bus_master_off_at_exit
    And the overrides check passes for a Blackwell record with card_power_page, gsp_resident_at_exit and bus_master_off_at_exit on

  Scenario: A bus_master_off_at_exit that fails after the page was used on the resident GSP prints the card guard's R7 STOP marker
    Given a fake Blackwell card whose Link Status reads 0x1043 and Link Control 2 reads 0x0004
    And its PCI_COMMAND ignores writes
    And this helper started the power page on a resident GSP
    When the card boots with gsp_resident_at_exit and bus_master_off_at_exit on
    And tinygrad closes the card at exit with its GSP left resident
    Then the helper logged a line starting "bus_master_off_at_exit: FAILED at close: bus mastering NOT confirmed off"
    And stderr has the R7 marker "emfdtd card-guard: rule=R7 close=3" once, then a line starting "CARD GUARD STOP (R7)"
    And the helper logged a line starting "the card's close failed"
    And the helper's exit status after serving is 71

  Scenario Outline: A bus_master_off_at_exit close prints no R7 marker unless it failed with the page used on the resident GSP
    Given a fake Blackwell card whose Link Status reads 0x1043 and Link Control 2 reads 0x0004
    And <writes>
    And <page>
    When the card boots with gsp_resident_at_exit and bus_master_off_at_exit on
    And tinygrad closes the card at exit with its GSP left resident
    Then stderr has no R7 marker
    And the helper's exit status after serving is <status>

    Examples:
      | writes                              | page                                                  | status |
      | its PCI_COMMAND ignores writes      | this helper never started the power page              | 71     |
      | its PCI_COMMAND takes writes        | this helper started the power page on a resident GSP  | 0      |

  # setup's default (2026-12-30): the post-close DART faults were measured only with the GSP resident and bus
  # mastering on, so turning gsp_resident_at_exit on for a GB20x card records bus_master_off_at_exit on with it,
  # unless the person said off. The record always says what a run does (nothing is paired at run time).
  Scenario: Turning gsp_resident_at_exit on for a Blackwell card turns bus_master_off_at_exit on with it, and says so
    Given a kernel cache with a Blackwell card and an Ada card set up
    When gsp_resident_at_exit is turned on for the Blackwell card
    Then the Blackwell card's record says gsp_resident_at_exit on and bus_master_off_at_exit on
    And setting the overrides said "bus_master_off_at_exit turned on with gsp_resident_at_exit"
    And setting the overrides said "re-pin them"

  Scenario: setup.sh's override step records the default and says so on stderr, which setup.sh shows
    Given a kernel cache with a Blackwell card and an Ada card set up
    When the helper runs as setup.sh's override step runs it, turning gsp_resident_at_exit on for the Blackwell card
    Then the helper process exited 0
    And the Blackwell card's record says gsp_resident_at_exit on and bus_master_off_at_exit on
    And the helper process's stderr says "bus_master_off_at_exit turned on with gsp_resident_at_exit"
    And setup.sh's override step runs that command with its stdout discarded and its stderr shown

  Scenario: An explicit bus_master_off_at_exit=off wins over setup's default, in the same call or already recorded
    Given a kernel cache with a Blackwell card and an Ada card set up
    When gsp_resident_at_exit is turned on with bus_master_off_at_exit off for the Blackwell card
    Then the Blackwell card's record says gsp_resident_at_exit on and bus_master_off_at_exit off
    When gsp_resident_at_exit is turned on for the Blackwell card
    Then the Blackwell card's record says gsp_resident_at_exit on and bus_master_off_at_exit off
    And setting the overrides said nothing about bus_master_off_at_exit

  # Deploy safety: an unrelated switch set from a new checkout must not write the new key into a record that the
  # farm's older pinned solver still reads (it would refuse the card).
  Scenario: Another switch on a card already resident does not add bus_master_off_at_exit
    Given a kernel cache with a Blackwell card and an Ada card set up
    And the Blackwell card's record has gsp_resident_at_exit on, written by a setup from before the switch
    When card_sensors is turned on for the Blackwell card
    Then the Blackwell card's record has no bus_master_off_at_exit key

  Scenario: Repeating gsp_resident_at_exit=on on a card already resident does not add bus_master_off_at_exit
    Given a kernel cache with a Blackwell card and an Ada card set up
    And the Blackwell card's record has gsp_resident_at_exit on, written by a setup from before the switch
    When gsp_resident_at_exit is turned on for the Blackwell card
    Then the Blackwell card's record has gsp_resident_at_exit on and no bus_master_off_at_exit key
    And setting the overrides said nothing about bus_master_off_at_exit

  # The compatibility trap, documented as expected (fail closed; overrides.parse_flags): a build that does not
  # know a switch refuses a record that names it, even set to false. So the solvers are re-pinned first and the
  # key is written into the real record only after (docs/tinygpu.md, "Blackwell overrides").
  Scenario: A build from before bus_master_off_at_exit refuses a record that holds it, even set to false
    Given the switch list of a build from before bus_master_off_at_exit
    Then a record with bus_master_off_at_exit false is refused naming "bus_master_off_at_exit"
    And that build's overrides check fails for a Blackwell card whose record holds it
    And this build refuses a record naming an unknown switch future_switch set to false the same way

  Scenario: The PCI command register and its Bus Master Enable bit come from one definition, the PCI spec's
    Then PCI_COMMAND is offset 0x04, Bus Master Enable is bit 2 (mask 0x4) and Memory Space is bit 1 (mask 0x2)
    And the overrides, the quiesce and the card access guard use pci_regs' objects, and no other helper module defines them

  Scenario: card_power_page with gsp_resident_at_exit but not bus_master_off_at_exit is refused, naming the switch to turn on
    Given stand-ins for tinygrad's ip, nvdev and ops_nv modules
    When card_power_page and gsp_resident_at_exit are installed for a Blackwell card
    Then it is refused naming "card_power_page" and "gsp_resident_at_exit", and every module is unchanged
    And the refusal names "--override bus_master_off_at_exit=on"

  Scenario Outline: A GSP unload that fails still turns bus mastering off, then raises the same error
    Given a fake Ada card whose flush page is at host address 0x123456789000
    When the card boots with <switch> on
    And the GSP's unload fails at exit through the overrides' GSP class
    Then the unload's error is raised unchanged
    And after the GSP's unload the card saw PCI_COMMAND written 0x0402 and read back, and no flush register was written
    And the helper logged "<switch> (GSP unload failed): bus master off at close (PCI_COMMAND 0x0406 -> 0x0402, reads back 0x0402, PCI Status 0x0010)"

    Examples:
      | switch            |
      | sysmem_flush_page |
      | card_power_page   |
      | card_temp_control |

  Scenario: A card gone during a failed GSP unload gives a log line, and tinygrad's own error still comes out
    Given a fake Ada card whose flush page is at host address 0x123456789000
    When the card boots with card_power_page on
    And the card leaves the bus, then the GSP's unload fails at exit through the overrides' GSP class
    Then the unload's error is raised unchanged
    And nothing was written to the card after the GSP's unload
    And the helper logged that bus mastering and the flush registers were left alone because PCI_COMMAND reads 0xffff
