Feature: The board outline and its cutouts are exported as drawn on Edge.Cuts
  A rounded corner, a routed slot or an opening changes the board, so none of them is replaced by a rectangle.

  Scenario: Four lines make a rectangular board
    Given Edge.Cuts with a 20 mm by 10 mm rectangle drawn as four lines
    When the outline is read
    Then the board is a ring of 4 points with an area of 200 square mm
    And there are no cutouts

  Scenario: A rounded corner is followed along its arc
    Given Edge.Cuts with a 20 mm by 10 mm rectangle whose top right corner is an arc of radius 3 mm
    When the outline is read
    Then the board area is less than 200 square mm by about 1.93 square mm
    And there are no cutouts

  Scenario: A circle or a slot inside the board is a cutout
    Given Edge.Cuts with a 20 mm by 10 mm rectangle and a circle of radius 2 mm inside it
    When the outline is read
    Then the board is the rectangle
    And there is 1 cutout of area about 12.5 square mm

  Scenario: A loop that is not closed is reported, not silently dropped
    Given Edge.Cuts with a 20 mm by 10 mm rectangle and a stray line
    When the outline is read
    Then the notes mention 1 piece that does not close

  Scenario: A board inside a panel is separated from its frame at the breakaway tabs
    Given a 60 mm by 40 mm panel with a 40 mm by 20 mm board held by four corner tabs across 1.6 mm slots
    When the panel frame is excluded around the board center
    Then the board is about 40 mm by 20 mm and holds 0 slots
    And the notes mention the panel frame

  Scenario: A board with one isolation slot is not taken for a panel
    Given Edge.Cuts with a 20 mm by 10 mm rectangle and a circle of radius 2 mm inside it
    When the panel frame is excluded around the board center
    Then no panel is found

  Scenario: A routed slot that bends around a board corner is still a slot
    Given a 60 mm by 40 mm panel with a 40 mm by 20 mm board held by four mid-edge tabs 2 mm wide between L-shaped slots around its corners
    When the panel frame is excluded around the board center
    Then the board is about 40 mm by 20 mm and holds 0 slots
    And the notes say 4 tabs were bridged

  Scenario: Arc slots around a round board are slots
    Given a 60 mm by 40 mm panel with a round board of radius 15 mm held by four tabs 2 mm wide between arc slots 1.6 mm wide
    When the panel frame is excluded around the board center
    Then the board area is about 707 square mm within 1 percent
    And the notes say 4 tabs were bridged

  Scenario: A short slot only 3.5 times as long as it is wide is still a slot
    Given a 20 mm by 20 mm panel with a 12 mm by 12 mm board held by four corner tabs across slots 2 mm wide and 7 mm long
    When the panel frame is excluded around the board center
    Then the board is about 12 mm by 12 mm and holds 0 slots

  Scenario: A grip cutout inside the board stays a cutout and is not taken for a slot
    Given a 60 mm by 40 mm panel with a 40 mm by 20 mm board held by four corner tabs across 1.6 mm slots and a 3 mm by 5 mm cutout inside the board
    When the panel frame is excluded around the board center
    Then the board is about 40 mm by 20 mm and holds 1 slots

  Scenario: Tabs too wide to bridge from the slot ends alone are not guessed, and the miss is reported
    Given a 60 mm by 40 mm panel with a 40 mm by 20 mm board held by four mid-edge tabs 8 mm wide between L-shaped slots around its corners
    When the panel frame is excluded around the board center
    Then no panel is found
    And the miss note names 4 slot-like cutouts and the tabs that could not be bridged

  Scenario: A slot's board side is found by length, not by how many pieces each edge is drawn in
    Given a 60 mm by 40 mm panel with a 40 mm by 20 mm board held by four mid-edge tabs 2 mm wide between L-shaped slots whose outer edges are drawn as many short pieces near one end
    When the panel frame is excluded around the board center
    Then the board is about 40 mm by 20 mm and holds 0 slots
    And the notes say 4 tabs were bridged

  Scenario: A frame whose slots are too wide to be taken for slots is reported, not dropped silently
    Given a 60 mm by 40 mm panel with a 40 mm by 20 mm board held by four mid-edge tabs 2 mm wide between L-shaped slots 3.5 mm wide around its corners
    When the panel frame is excluded around the board center
    Then no panel is found
    And the miss note names 4 slot-like cutouts, 4 wider than 3 mm

  Scenario: Rows of perforation holes across wide tabs mark the cut lines
    Given a 60 mm by 40 mm panel with a 40 mm by 20 mm board held by four mid-edge tabs 8 mm wide between L-shaped slots around its corners
    And a row of seven 0.5 mm holes at 1 mm pitch across each tab, just inside the board edge
    When the panel frame is excluded around the board center
    Then the board is about 40 mm by 20 mm and holds 0 slots
    And the notes say 4 tabs were bridged

  Scenario: Perforation holes drawn as small circles on Edge.Cuts count as a row too
    Given a 60 mm by 40 mm panel with a 40 mm by 20 mm board held by four mid-edge tabs 8 mm wide between L-shaped slots around its corners
    And a row of seven 0.5 mm circles at 1 mm pitch on Edge.Cuts across each tab, just inside the board edge
    When the panel frame is excluded around the board center
    Then the board is about 40 mm by 20 mm and holds 28 slots

  Scenario: A plain board is left as drawn, with no panel note
    Given Edge.Cuts with a 20 mm by 10 mm rectangle drawn as four lines
    When the panel frame is excluded around the board center
    Then no panel is found
    And there is no panel note

  Scenario: A row of perforation holes with no frame around the board is reported
    Given Edge.Cuts with a 20 mm by 10 mm rectangle drawn as four lines
    And a row of seven 0.5 mm holes at 1 mm pitch across the middle of the board
    When the panel frame is excluded around the board center
    Then no panel is found
    And the miss note names 1 perforation row

  Scenario: The unplated round holes of footprints are passed to the panel check
    Given unplated pads with a round 0.5 mm drill, a round 3 mm drill and an oval drill, a plated pad with a round 0.65 mm drill, and a pad with no drill
    When the perforation holes are read from the pads
    Then 2 holes are found, of 0.5 mm and 3 mm
    And the notes say the drill of 1 unplated pad could not be read

  Scenario: A board with two isolation slots near each other is left as drawn, with no panel note
    Given a 40 mm by 20 mm board with no frame and two thin slots 10 mm long whose ends are 3 mm apart, both above its middle
    When the panel frame is excluded around the board center
    Then no panel is found
    And there is no panel note

  Scenario: A panel that is not found is reported in the exported snapshot's notes
    Given an open KiCad board drawn as a panel with tabs 8 mm wide between L-shaped slots and no perforation holes
    When the open board is exported
    Then the snapshot has no board proper
    And the snapshot's notes say the panel frame was not found

  Scenario: Unplated footprint holes across wide tabs reach the panel check through the export
    Given an open KiCad board drawn as a panel with tabs 8 mm wide between L-shaped slots and no perforation holes
    And footprints on it with rows of unplated 0.5 mm holes across each tab
    When the open board is exported
    Then the snapshot has a board proper about 40 mm by 20 mm
    And the snapshot's notes say 4 tabs were bridged
