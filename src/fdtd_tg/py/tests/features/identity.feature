Feature: Each TinyGPU card has an identity of its own, read without opening it, and a run gets the card it asked for

  The helper lists the cards from macOS's own listings (ioreg and system_profiler, tinygpu_helper/iokit.py) and
  names each by "7467" + PCI vendor + device + 4 hex digits of its enclosure's Thunderbolt UID (or of its PCIe
  root when no single enclosure is on its bus). Setup records each card under that uuid; a run is told its uuid
  and checks the card before and after opening it (docs/tinygpu.md, "Which card is which"). All listings here are
  synthetic.

  Scenario: Two identical cards on two ports get two uuids
    Given an IOKit listing with two 10de:2c05 display devices under Slot-0 and Slot-2
    And a Thunderbolt listing with enclosure U0 on bus 0 and enclosure U2 on bus 2
    When the helper identifies the cards
    Then it lists two cards with different uuids, both starting "746710de2c05"
    And each names its root (Slot-0, Slot-2) and its enclosure UID

  Scenario: A card keeps its uuid when its box moves to another port
    Given an IOKit listing with one 10de:2c05 display device under Slot-0
    And a Thunderbolt listing with enclosure U0 on bus 0
    When the helper identifies the cards
    And the same box is plugged into the port of bus 2 instead
    Then the card's uuid is the same both times

  Scenario: A bus with no single enclosure gives the port's uuid and says so
    Given an IOKit listing with one 10de:2803 display device under Slot-1
    And a Thunderbolt listing with two devices daisy-chained on bus 1
    When the helper identifies the cards
    Then the card's uuid starts "746710de2803" and its note says "the uuid follows the port"

  Scenario: A listing that fails fails the probe instead of falling back to the port
    Given system_profiler times out
    When the helper lists the cards
    Then the listing raises an error naming system_profiler
    And "python -m tinygpu_helper --probe" exits 1 when ioreg fails

  Scenario: Cards that would share a uuid are both marked, and a run refuses them
    Given an IOKit listing with two 10de:2c05 display devices under Slot-0 and Slot-2
    And a Thunderbolt listing that reports the same enclosure UID on bus 0 and on bus 2
    When the helper identifies the cards
    Then both cards are marked duplicate with a note to unplug all but one

  Scenario: Per-card setup records share one kernel cache
    Given card A (10de:2803) attached alone and set up for sm_89 without opening it
    And card B (10de:2c05) attached alone and set up for sm_120 in the same cache
    When the probe lists A and then B
    Then A shows arch sm_89 and B shows arch sm_120, neither needing setup
    And both cubin sets are in the cache side by side and the kernels check passes for each

  Scenario: A record from before per-card records belongs to no card until a person adopts it
    Given a kernel cache with a single record of the old kind (NVIDIA AD106, sm_89)
    And card A (10de:2803) attached alone
    When the probe lists the cards
    Then A needs setup and its note says "--adopt"
    When the record is adopted for A
    Then A shows arch sm_89 and the name NVIDIA AD106 (TinyGPU)

  Scenario: Before opening, a run refuses when more than one card is attached or its card is not there
    Given two TinyGPU cards attached
    When a run asks for the first of them
    Then it is refused before opening with "only the first card can be used"
    And with one other card attached, a run asking for a card that is not there is refused naming both uuids

  Scenario: A card that answers as the wrong card is refused, and the helper exits by itself
    Given the setup record for card X has GPU UUID G1
    And the reference helper reports GPU UUID G2 after opening
    When a run asks for card X
    Then HELLO is refused naming X, G1 and G2
    And the helper has exited by itself within 10 seconds

  Scenario: Two cards of the same model from different makers are told apart by their subsystem ids
    Given a card X listed with subsystem 196e:1427
    When the card that opens says subsystem 1043:89f4
    Then the identity check refuses it naming both subsystems

  Scenario: A run that names no card uses the attached card's own record when the cache holds two
    Given card A (10de:2803) set up for sm_89 and card B (10de:2c05) set up for sm_120 in one cache
    When B alone is attached and a run names no card
    Then the run resolves to B with arch sm_120 and B's own record

  Scenario: An attached card with no record of its own is refused before opening, even beside another card's record
    Given card A (10de:2803) set up for sm_89 and card B (10de:2c05) set up for sm_120 in one cache
    When a card C (10de:2c05) with no record is attached alone and a run names no card
    Then the run is refused before opening, telling to set up card C

  Scenario: A card that will not open says why, with every reason tinygrad groups under its first line
    Given tinygrad's "No interface for NV:0 is available" grouping a GSP boot failure "RPC call 4097 failed with result 101"
    When the helper describes the error
    Then the description starts with "No interface for NV:0" and contains "RPC call 4097 failed with result 101"
