Feature: An opt-in guard that stops every request to a card once it has left the bus

  On the Intel Mac the card appeared to drop off the bus after the GSP started, and the CPU's next access to the
  missing device froze the Mac. The quiesce stops touching such a card, but during the boot, a run and the unload
  tinygrad keeps sending requests. With guard_card_access on (per card, off by default, any architecture, refused
  unless tinygrad's files are 0.14.0's), tinygrad 0.14.0's RemotePCIDevice requests go through a guard
  (tinygpu_helper/access_guard.py): a vendor-ID config read before each BAR request; a config read of all ones
  (two bytes or more) or a vendor ID of all ones marks the card gone, logged once, and from then on every request
  raises without being sent; a 4-byte BAR read of all ones is confirmed with one vendor-ID read; 0xbadf.... is an
  answering card refusing, not a missing one. The guard counts its checks so their cost can be measured. These
  scenarios use a stand-in for tinygrad's system module and a stand-in card that records every request it gets.

  Scenario: The guard is installed only when it is on, on tinygrad's RemotePCIDevice, for any card
    Given a stand-in for tinygrad's system module
    When guard_card_access is installed for PCI device 2c05
    Then RemotePCIDevice's read_config, write_config, reset, _bulk_read and _bulk_write are the guard's
    And with every switch off RemotePCIDevice keeps tinygrad's own methods

  Scenario: Before each BAR request the card's vendor ID is read, and the checks are counted
    Given a guarded stand-in card that stays on the bus
    When the simulated open and unload run
    Then every BAR request came right after a vendor-ID config read, and no other request did
    And the guard counted one check per BAR request, and every other request it passed

  Scenario: The card leaving at any request of an open and unload: nothing is sent once the guard marks it gone
    Given a guarded stand-in card
    When the card leaves the bus at each request of the simulated open and unload in turn, the caller going on after every error
    Then in every case the guard marked the card gone once, and no request reached the card after that
    And in every case at most 3 requests reached the card between its leaving and the guard marking it gone
    And without the guard, requests reach a card that has left in most of the same cases

  Scenario: Once the card is gone, the server requests that are not card registers are refused unsent too
    Given a guarded stand-in card that the guard has marked gone during the boot
    When a host buffer, a BAR address and a BAR resize are asked for, on the card and on TinyGPU's device
    Then each raised CardGone and no request reached the card or the server

  Scenario: A BAR read of 0xbadf.... is an answering card refusing, not a missing one
    Given a guarded stand-in card whose BAR0 register 0x100 reads 0xbadf1234
    When that register is read through the guard
    Then the read gives 0xbadf1234, the card is not marked gone, and no confirming read was made

  Scenario: A 4-byte BAR read of all ones from a card that answers is confirmed once and passed on
    Given a guarded stand-in card whose BAR0 register 0x100 reads 0xffffffff
    When that register is read through the guard
    Then the read gives 0xffffffff after one confirming vendor-ID read, and the card is not marked gone

  Scenario: A 4-byte BAR read of all ones from a card that left during it marks the card gone
    Given a guarded stand-in card that leaves the bus during the read of BAR0 register 0x100
    When that register is read through the guard
    Then the read raises CardGone after one confirming vendor-ID read, and the card is marked gone

  Scenario: A one-byte config read of 0xff does not mark the card gone
    Given a guarded stand-in card whose config byte 0x3c reads 0xff
    When that config byte is read through the guard
    Then the read gives 0xff and the card is not marked gone

  Scenario: The quiesce of a card the guard has marked gone sends nothing and says the card left
    Given a guarded stand-in card that the guard has marked gone during the boot
    When the quiesce runs on it
    Then no request reached the card during the quiesce
    And the quiesce logged that the card has left the bus and is not touched again
