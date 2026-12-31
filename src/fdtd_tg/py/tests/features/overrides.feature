Feature: Two opt-in Blackwell overrides, off by default, applied in the helper's process only

  For an RTX 50 card that fails its TinyGPU gates, the user approved (2026-12-26) GSP firmware 570.190 with
  Blackwell's nonWprHeapSize 0x230000, and leaving a GB20x card's GSP running at exit (tinygpu_helper/overrides.py,
  docs/tinygpu.md "Blackwell overrides"). Both are recorded per card and refused unless the card is GB20x and
  tinygrad's files are 0.14.0's. These scenarios use stand-ins for tinygrad's modules; the last one reads the
  installed tinygrad without opening a card. The third Blackwell switch, bus_master_off_at_exit (2026-12-30), has its
  scenarios in boot_overrides.feature, next to the fake card's close.

  Scenario: With every override off nothing of tinygrad is touched
    Given stand-ins for tinygrad's ip and nvdev modules
    When the overrides of a card with none on are installed for PCI device 2c05
    Then no override is applied and both modules are unchanged

  Scenario: An override on an Ada card is refused before the card is opened
    Given stand-ins for tinygrad's ip and nvdev modules
    When gsp_fw_570_190 is installed for PCI device 2803
    Then it is refused naming "GB20x" and "2803", and both modules are unchanged

  Scenario: An override on a tinygrad whose files differ is refused, naming the file
    Given a tinygrad folder whose ip.py differs from 0.14.0's
    When its files are checked
    Then the check names "runtime/support/nv/ip.py" and the other three files as missing

  Scenario: The firmware override fetches the three 570.190 files by their SHA-256 and refuses any other
    Given stand-ins for tinygrad's ip and nvdev modules
    When gsp_fw_570_190 is installed for PCI device 2c05
    Then ip's fmc, bootloader and GSP image fetches go to the 570.190 release with their recorded SHA-256
    And a fetch of booter_load-570.144.bin is refused

  Scenario: The firmware override writes Blackwell's heap size into the boot record, and only there
    Given stand-ins for tinygrad's ip and nvdev modules
    When gsp_fw_570_190 is installed for PCI device 2c05
    And a GSP built from nvdev's class makes its boot record on an FMC-booted card
    Then the record's nonWprHeapSize reads 0x230000
    And on a card that is not FMC-booted it keeps what tinygrad wrote

  Scenario: Left resident on a GB20x chip, unloaded on an Ada chip even with the switch on
    Given stand-ins for tinygrad's ip and nvdev modules
    When gsp_resident_at_exit is installed for PCI device 2c05
    Then fini_hw on a chip read as GB203 does not unload the GSP
    And fini_hw on a chip read as AD106 unloads it

  Scenario: Turning an override on records it for the card, and the firmware is fetched first
    Given a kernel cache with card 746710de2c05aaaa set up
    When gsp_fw_570_190 is turned on for that card
    Then its record says gsp_fw_570_190 on and the firmware download ran once
    And turning any override on for card 746710de2803aaaa is refused
    And an unknown override name is refused

  Scenario: The installed tinygrad is the one the overrides were written for
    Given the helper's Python with tinygrad 0.14.0 (EMFDTD_TINYGPU_PYTHON)
    When the overrides are checked and installed there for a GB20x PCI id without opening a card
    Then no file differs, and nvdev builds its GSP from the overrides' class
    And the heap rewrite on tinygrad's own struct reads back 0x230000 and changes nothing else
