Feature: One enclosure gives one card uuid on an Apple silicon Mac and on an Intel Mac

  The listings here are real ones, scrubbed (tests/fixtures/scrub_listing.py): `ioreg -a -r -c IOPCIDevice` and
  `system_profiler SPThunderboltDataType -json` from the Intel MacBook Pro 2018 (macOS 15.8.5, 2026-12-27) and
  from the M1 Pro (2026-12-26), each with the same RTX 4060 Ti in the same Sonnet box. Every Thunderbolt UID is
  replaced by a synthetic one (the box's is 0x0008000012345600, whose uuid suffix is 1b37); on the real
  listings both Macs give the real card's uuid, the same on both (checked by hand on the unscrubbed files,
  2026-12-27). Before this
  change the Intel Mac named the card by "root:None", 746710de2803cb02.

  Scenario: The Intel Mac names the card by its enclosure, and both Intel joins agree
    Given the scrubbed listings of the Intel MacBook Pro 2018
    When the helper identifies the cards
    Then there is one card, 746710de28031b37, in the enclosure "eGFX Breakaway Box 650 OC" with no note
    And its tunnel GUID is 0008000012345600 and its host switch is 1111222233334401, the switch of Thunderbolt bus 1

  Scenario: The M1 Pro gives the same box the same uuid
    Given the scrubbed listings of the M1 Pro
    When the helper identifies the cards
    Then there is one card, 746710de28031b37, in the enclosure "eGFX Breakaway Box 650 OC" with no note
    And it is on root Slot-2 with no tunnel GUID and no host switch

  Scenario: Without the tunnel GUID the host's bus still names the enclosure
    Given the scrubbed listings of the Intel MacBook Pro 2018 without any "Tunnel Endpoint GUID"
    When the helper identifies the cards
    Then there is one card, 746710de28031b37, in the enclosure "eGFX Breakaway Box 650 OC" with no note

  Scenario: A card under the Intel Mac's other controller is found on that controller's bus, not by its slot name
    Given the scrubbed Intel listings with the box moved under the first controller's "Slot- 1" and no tunnel GUID
    And the Thunderbolt listing showing the box on bus 0
    When the helper identifies the cards
    Then there is one card, 746710de28031b37, in the enclosure "eGFX Breakaway Box 650 OC" with no note
    And its host switch is 1111222233334400, the switch of Thunderbolt bus 0

  Scenario: When the two Intel joins disagree, the tunnel GUID wins and the note says so
    Given the scrubbed listings of the Intel MacBook Pro 2018
    And the Thunderbolt listing showing the box on bus 0
    When the helper identifies the cards
    Then the card is 746710de28031b37 and its note says "is not listed on Thunderbolt bus 1"

  Scenario Outline: A tunnel GUID of all zeros or all ones counts as missing, so the host's bus answers
    Given the scrubbed listings of the Intel MacBook Pro 2018 with the tunnel GUID set to <bytes>
    When the helper identifies the cards
    Then there is one card, 746710de28031b37, in the enclosure "eGFX Breakaway Box 650 OC" with no note
    And its tunnel GUID is missing

    Examples:
      | bytes      |
      | all zeros  |
      | all ones   |

  Scenario Outline: A DROM UID or a listed enclosure UID of all zeros or all ones names nothing
    Given the scrubbed Intel listings without any tunnel GUID and with <what> set to <bytes>
    When the helper identifies the cards
    Then the card is 746710de2803cb02 and its note says "the uuid follows the port"

    Examples:
      | what                     | bytes     |
      | the host NHIs' DROM UIDs | all zeros |
      | the host NHIs' DROM UIDs | all ones  |
      | the box's listed UID     | all zeros |
      | the box's listed UID     | all ones  |

  Scenario: With neither Intel join the uuid follows the port, as before the change
    Given the scrubbed listings of the Intel MacBook Pro 2018 without any "Tunnel Endpoint GUID" or "ThunderboltDROM"
    When the helper identifies the cards
    Then the card is 746710de2803cb02 and its note says "the uuid follows the port"

  Scenario: A record kept under the port's uuid is named by the probe and moves to the card only when a person says so
    Given a kernel cache with the Intel Mac's record under 746710de2803cb02 (sm_89, guard_card_access on, no enclosure)
    And the Intel Mac's card attached, listed as 746710de28031b37
    When the probe lists the cards
    Then the card needs setup and its note says "--adopt --from 746710de2803cb02"
    When the record is adopted for the card from 746710de2803cb02
    Then the card shows arch sm_89 with guard_card_access on, its enclosure recorded, and 746710de2803cb02 is gone
    And adopting from 746710de2803cb02 again fails with "nothing to adopt"
    And adopting from a card of another model fails with "not the same model"
