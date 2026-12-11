Feature: One selected pad is a port against the copper under it (docs/ux.md, Port definition)
  The default port is one click: the pad is driven against the reference copper on the next copper layer toward
  the inside of the board. The port is thin (one grid node wide), the convention validated on 2026-11-20 (wide ports
  read an apparent loss, narrow ones are exact; docs/PLAN.md) and used by the coupon series. Whatever cannot make a
  good port is refused before the run, with the reason named.

  Scenario: A top-layer pad over a ground pour is a thin vertical port down to it
    Given a 2-layer board with a 1 mm pad of net RF on F.Cu at 5,5 mm over a GND pour on B.Cu
    When a port is made from that pad
    Then the port runs from F.Cu to B.Cu at 5,5 mm, 0 mm wide, 50 ohms
    And the port names the nets RF and GND

  Scenario: A bottom-layer pad looks up for its reference
    Given a 2-layer board with a 1 mm pad of net RF on B.Cu at 5,5 mm over a GND pour on F.Cu
    When a port is made from that pad
    Then the port runs from B.Cu to F.Cu at 5,5 mm, 0 mm wide, 50 ohms

  Scenario: On a 4-layer board the nearest layer is the reference, not the far side
    Given a 4-layer board with a 1 mm pad of net RF on F.Cu at 5,5 mm and GND pours on In1.Cu and B.Cu
    When a port is made from that pad
    Then the port runs from F.Cu to In1.Cu at 5,5 mm, 0 mm wide, 50 ohms

  Scenario: No copper under the pad is refused, naming the layer and the place
    Given a 2-layer board with a 1 mm pad of net RF on F.Cu at 5,5 mm and nothing on B.Cu
    When a port is made from that pad
    Then it is refused with a reason that names "B.Cu" and "5.000, 5.000 mm"
    And the reason suggests selecting two pads

  Scenario: A pour KiCad has not filled is named, not reported as missing copper
    Given a 2-layer board with a 1 mm pad of net RF on F.Cu at 5,5 mm over an unfilled GND zone on B.Cu
    When a port is made from that pad
    Then it is refused with a reason that names "the zone 'GND' on B.Cu holds" and "Fill All Zones"

  Scenario: A pour with neither a name nor a net is called an unnamed zone, not an empty name
    Given a 2-layer board with a 1 mm pad of net RF on F.Cu at 5,5 mm over an unfilled zone with no name or net on B.Cu
    When a port is made from that pad
    Then it is refused with a reason that names "and an unnamed zone on B.Cu holds" and "Fill All Zones"

  Scenario: A zone marked filled that holds no copper counts as without fill
    Given an open board whose GND zone on B.Cu is marked filled but has no fill polygons, and a rule area
    When its zones without copper are listed
    Then the list names the GND zone on B.Cu and not the rule area

  Scenario: A pad over a clearance hole in the pour is refused like no copper
    Given a 2-layer board with a 1 mm pad of net RF on F.Cu at 5,5 mm over a GND pour on B.Cu with a 3 mm hole under the pad
    When a port is made from that pad
    Then it is refused with a reason that names "B.Cu" and "5.000, 5.000 mm"

  Scenario: Copper of the pad's own net under it would short the port
    Given a 2-layer board with a 1 mm pad of net RF on F.Cu at 5,5 mm over an RF pour on B.Cu
    When a port is made from that pad
    Then it is refused with a reason that names "RF" and "short"

  Scenario: A through-hole pad is refused: its own barrel would short a vertical port
    Given a 2-layer board with a 1 mm through-hole pad of net RF at 5,5 mm on both layers, GND poured on B.Cu
    When a port is made from that pad
    Then it is refused with a reason that names "through-hole" and "two pads"

  Scenario: A single copper layer has no reference for a one-pad port
    Given a 1-layer board with a 1 mm pad of net RF on F.Cu at 5,5 mm
    When a port is made from that pad
    Then it is refused with a reason that names "one copper layer" and "two pads"

  Scenario: More than two selected pads are refused, saying how many
    Given 3 selected pads
    When a port is made from the selection
    Then it is refused with a reason that names "3 pads" and "one pad"

  Scenario: The window refuses a selected pad that cannot be a port instead of keeping the old port
    Given an open board whose one selected pad has no copper under it, and the port of an earlier export
    When the user opens the window
    Then it is refused with the pad's reason, and no process was started
