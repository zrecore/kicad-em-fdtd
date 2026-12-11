Feature: KiCad's own checks run before a simulation, on a copy, and are written where the window finds them
  The plugin only collects; the window decides, because it knows the ports. Each state of the board's files has a
  result of its own, written by its own check and by no other.

  Scenario: The check runs on a copy and leaves every file of the project alone
    Given a project with a board, a schematic sheet in a subfolder and custom rules
    When the check runs with a tool that writes into the folder of the board it is given
    Then every file of the project is the same to the byte and the second, and none was added
    And the tool was given the board, the project file, the rules, the schematic and its sheet in the copy
    And the tool was asked for findings of every severity

  Scenario: A finding is told by its type, its nets and its place, never by KiCad's translated text
    Given a report in another language with an unconnected pad of net ANT at 12.4, 30.1 mm
    When it is read with the nets of the open board
    Then the finding has the type unconnected_items, the net ANT and the place 0.0124, 0.0301 m

  Scenario Outline: The measured gap of a clearance finding is read whatever the language and the decimal sign
    Given a clearance finding described as "<text>"
    When it is read with the nets of the open board
    Then its gap is <gap> mm
    Examples:
      | text | gap |
      | Clearance violation (rule 'x' clearance 1.0000 mm; actual 0.9944 mm) | 0.9944 |
      | Abstandsverletzung (Regel 'x' Abstand 0,2000 mm; tatsächlich 0,1234 mm) | 0.1234 |
      | Clearance violation (rule 'x' clearance 0.2000 mm; actual -0.0500 mm) | -0.05 |
      | a text without a number | none |

  Scenario: An item the open board does not know has no net
    Given a report in another language with an unconnected pad of net ANT at 12.4, 30.1 mm
    When it is read without the nets of the open board
    Then the finding has no net

  Scenario: A finding excluded in KiCad and a switched-off check are kept as such
    Given a report with one excluded finding and the check via_dangling switched off
    When it is read with the nets of the open board
    Then the finding is marked excluded and via_dangling is listed as not checked

  Scenario: Findings about footprint libraries are left out, because the copy has none of the project's
    Given a report with a footprint that differs from its library and a dangling track
    When it is read with the nets of the open board
    Then only the dangling track is left

  Scenario: What the report cannot say is known
    Given a project with a board, a schematic sheet in a subfolder and custom rules
    Then the result says that there was a schematic and that the switched-off checks are known
    And without a schematic, and from a KiCad that does not list them, it says so

  Scenario Outline: A zone that has copper in the open board and none in the saved file is filled on the copy
    KiCad saves a board as it is in memory, so a board filled but not saved has zones without copper in its
    file; checked as it is, every item on their nets would be reported as not connected, although the run
    uses the open board's copper.
    Given a project whose saved board has <zone>, a rule area and a zone on the silkscreen
    When the check runs, the open board having copper in that zone
    Then the tool was asked to fill the zones of the copy and not to save it
    And the result names the zone <name> on <layers> as filled on the copy, and no other
    And no zone is said to be unjudged
    And every file of the project is the same to the byte and the second, and none was added
    Examples:
      | zone | name | layers |
      | a zone GND on F.Cu and B.Cu that KiCad never filled | GND | F.Cu, B.Cu |
      | a zone written as filled with no copper (as a generator writes it), in the format before KiCad 10 | GND | F.Cu |
      | an unnamed zone of net ANT with no copper | ANT | F.Cu |

  Scenario: A zone with no copper in the open board either is not filled on the copy: the run has none there
    A generated board opened and never filled has zones flagged filled with no copper, which the open board's
    own list of unfilled zones does not name; its missing connections are then the only thing that stops a
    run without that copper.
    Given a project whose saved board has a zone written as filled with no copper (as a generator writes it), in the format before KiCad 10, a rule area and a zone on the silkscreen
    When the check runs, the open board having no copper in that zone
    Then the tool was not asked to fill the zones, and the result names no zone

  Scenario: A saved board whose zones have copper is checked as it is
    Given a project whose saved board has a zone GND with copper, a rule area and a zone on the silkscreen
    When the check runs, the open board having copper in that zone
    Then the tool was not asked to fill the zones, and the result names no zone

  Scenario: When the copy is filled for one zone, another with no copper anywhere is said to be unjudged
    Given a project whose saved board has a zone GND with no copper that the open board has filled, and a zone VDD with no copper in either
    When the check runs, the open board having copper in GND only
    Then the tool was asked to fill the zones of the copy and not to save it
    And the result names the zone GND on F.Cu as filled on the copy, and no other
    And the result names the zone VDD on B.Cu as unjudged

  Scenario: Which zones hold copper in the open board is part of what a result belongs to
    Given a project whose check is done
    When the open board's zone GND gets copper and the plugin starts the check again
    Then a process is started and the result says running

  Scenario: The open board names the zones that hold copper by their ids
    Given an open board with a pad, a track and a via of net ANT, a rule area, a filled zone and an unfilled zone GND on two layers
    When the plugin reads what the check needs from it
    Then only the filled zone is named as holding copper

  Scenario: A fill that fails says that connections could not be judged
    Given a project whose saved board has a zone GND on F.Cu and B.Cu that KiCad never filled, a rule area and a zone on the silkscreen
    When the check runs, the open board having copper in that zone, and the tool ends with an error
    Then the result says failed because kicad-cli ended with code 3 while filling the zones the saved board has no copper in (fill the zones in KiCad and save the board)

  Scenario: A result of the time before the copy was filled is not used again
    Given a project whose check is done
    When the key of its result is made without the version of the check
    Then it is another key

  Scenario: The check reads the open board as KiCad holds it, with its unsaved edits and fill, and judges it as it is
    Given a project whose open board has a zone GND on F.Cu and B.Cu with copper, and whose saved file is older
    When the plugin starts the check of the open board and the worker runs it
    Then the board the tool judged is the open board's text, next to the project file, the rules and the schematic
    And the tool was not asked to fill the zones of the board it judged
    And the result says that it read the open board
    And every file of the project is the same to the byte and the second, and none was added
    And the open board's text is gone from the project's em-fdtd folder

  Scenario Outline: A zone whose copper a refill would change is named; the refill is made on a second copy
    Given a project whose open board has a zone GND on F.Cu and B.Cu with copper, and whose saved file is older
    When the plugin starts the check of the open board and the worker runs it, a refill <change>
    Then the result names <named> as changed by a refill, the biggest change first
    And the refill was made and saved on another copy than the board the tool judged

    Examples:
      | change                                                 | named                                            |
      | growing that zone's copper by 2 mm2 on each layer      | GND on F.Cu and GND on B.Cu, by 2 of 0.5 mm2     |
      | growing it by 2 mm2 on B.Cu and a teardrop's by 3 mm2  | the teardrop on F.Cu by 3 of 0, then GND on B.Cu |
      | growing that zone's copper by 0.5 mm2 on each layer    | no zone                                          |
      | changing nothing                                       | no zone                                          |

  Scenario: A refill that fails leaves the verdicts as they are and says why the fill was not compared
    Given a project whose open board has a zone GND on F.Cu and B.Cu with copper, and whose saved file is older
    When the plugin starts the check of the open board and the worker runs it, the refill ending with an error
    Then the result is done with its findings, names no zone, and says the fill was not compared because kicad-cli ended with code 3

  Scenario: A refill that does not end in time does not hold back the verdicts: it has half the time the window waits
    Given a project whose open board has a zone GND on F.Cu and B.Cu with copper, and whose saved file is older
    When the plugin starts the check of the open board and the worker runs it, the refill not ending in time
    Then the result is done with its findings, names no zone, and says the fill was not compared because it took longer than half the time the window waits

  Scenario: An edit of the open board that was not saved is another check; the same open board is the same check
    Given a project whose open board has a zone GND on F.Cu and B.Cu with copper, and whose saved file is older
    When the plugin starts the check of the open board, of the same open board again, and of it after an edit not saved
    Then the first two have one key and one process, and the edit has another key and a process of its own

  Scenario: The plugin hands the check the open board as KiCad holds it
    Given an open board of a project with a saved file, which KiCad hands over as text
    When the plugin prepares the check
    Then the job holds the open board's text, and the saved file is not what it judges

  Scenario: When KiCad cannot hand over the open board, the saved file is checked and the reason is kept
    Given an open board of a project with a saved file, which KiCad cannot hand over as text
    When the plugin prepares the check
    Then the job is the saved file's, and says why the open board was not read

  Scenario: The check does not run again while nothing it depends on has changed
    Given a project whose check is done
    When the plugin starts the check again
    Then no process is started and the result keeps its findings

  Scenario Outline: The check runs again when a file it depends on changes
    Given a project whose check is done
    When <file> changes and the plugin starts the check again
    Then a process is started and the result says running
    Examples:
      | file |
      | board.kicad_pcb |
      | board.kicad_pro |
      | board.kicad_dru |
      | sub/sheet.kicad_sch |

  Scenario Outline: A check under way is not started twice, and one that has died is started again
    Given a project whose check <what>
    When the plugin starts the check again
    Then a process is started: <answer>
    Examples:
      | what | answer |
      | began ten seconds ago, its worker not heard of yet | no |
      | began ten seconds ago, its worker living | no |
      | began ten seconds ago, its worker dead | yes |
      | began a minute ago, its worker never heard of | yes |
      | began a minute ago, its worker living | no |
      | began eleven minutes ago, its worker living | yes |
      | began tomorrow (the clock was set back), its worker living | yes |
      | began tomorrow (the clock was set back), its worker never heard of | yes |

  Scenario: A net renamed in the open board without saving is another check
    Given a project whose check is done
    When a net of the open board is renamed and the plugin starts the check again
    Then a process is started and the result says running
    And the result of before still has the net's old name, under its own key

  Scenario: The version of the KiCad that exports is part of what a result belongs to
    Given an open board of a project with a saved file
    When the plugin prepares the check with KiCad 10.0.7 and then with KiCad 11.0.0
    Then these are two checks

  Scenario: A worker whose job another has taken does nothing
    Given a project whose check is done
    When a second worker begins with the job that is gone
    Then the result is as the first left it

  Scenario: The board is handed to the window in one step
    Given an open board of a project with a saved file and the port of an earlier export
    When the user starts the action "window" while the file system shows every write
    Then the snapshot was never there half written

  Scenario: A board that cannot be written leaves no request behind
    Given an open board of a project with a saved file
    When the user starts a simulation and the snapshot cannot be written
    Then the error is reported and no request waits for a later export

  Scenario: Another KiCad is another check
    Given a project whose check is done
    When another version of KiCad starts the check again
    Then a process is started and the result says running

  Scenario: A worker that cannot be started leaves nothing behind
    Given a project with a board, a schematic sheet in a subfolder and custom rules
    When the worker cannot be started
    Then the caller is told, and neither a job nor a result is left

  Scenario: The job of a worker that never began is removed in the end
    Given a project whose check is running
    When eleven minutes later another state of the board is checked
    Then the job of before is gone, and the new one is there

  Scenario: Many exports of a board that was never saved leave few results
    Given a project folder without the board's file
    When the plugin starts the check twenty times
    Then only the newest results are kept

  Scenario: A result that cannot be written still has a key of its own
    Given a project with a board, a schematic sheet in a subfolder and custom rules
    When no result can be written and the plugin prepares the check twice
    Then the snapshots name two different results, and there is none

  Scenario: A sheet's name may hold quotes and backslashes
    Given a project with a board, a schematic sheet in a subfolder and custom rules
    When its sheet has quotes in its name
    Then the sheet is among the files of the check

  Scenario: A sheet of another project in the same folder is not this board's
    Given a project whose check is done
    When a schematic that the board's own does not name is added and the plugin starts the check again
    Then no process is started and the result keeps its findings

  Scenario: A sheet outside the project's folder and sheets that name each other do not break the check
    Given a project with a board, a schematic sheet in a subfolder and custom rules
    When its sheets name each other and one outside the folder
    Then the check still finds exactly the board's files

  Scenario: A schematic of KiCad 6 and earlier names its sheets with a space
    Given a project with a board, a schematic sheet in a subfolder and custom rules
    When the schematic names its sheet in the older way
    Then the check still finds exactly the board's files

  Scenario: A sheet that is a link is checked under the name the project uses for it
    Given a project with a board, a schematic sheet in a subfolder and custom rules
    When its sheet is a link to a file elsewhere in the project
    Then the check runs on it under the name the project uses

  Scenario: Two states of the board are checked at once
    Given a project whose check is running
    When the board changes, another check starts and both workers finish, the older one last
    Then each state of the board has its own result, and the newer one's is as its check left it

  Scenario: The board is exported again at the moment its check ends
    Given a project whose check is running
    When the plugin starts the check again at the moment the worker has written its result
    Then no process is started and the result keeps its findings

  Scenario: The worker writes down that it lives
    Given a project whose check is running
    When the worker runs
    Then while the tool worked, the result named the worker's process

  Scenario: The real worker script checks and writes its result
    Given a project with a board, a schematic sheet in a subfolder and custom rules
    When the real worker script runs with a tool that writes a report
    Then the result is done, with the finding and its net

  Scenario: The real worker script, asked to end, leaves nothing behind
    Given a project with a board, a schematic sheet in a subfolder and custom rules
    When the real worker script runs with a tool that takes long, and is asked to end
    Then it had said that it runs and taken its job file away
    And neither a copy of the board nor the tool is left

  Scenario: The real worker script, asked to end while it checks the open board, leaves nothing behind
    Given a project with a board, a schematic sheet in a subfolder and custom rules
    When the real worker script runs on the open board with a tool that takes long, and is asked to end
    Then it had said that it runs and taken its job file away
    And neither a copy of the board nor the tool is left

  Scenario: Old results are removed, and nothing that is not ours
    Given a project with a board, a schematic sheet in a subfolder and custom rules
    When eight states of the board are checked
    Then only the newest results are kept, and a file that is not ours stays

  Scenario: A result that cannot be replaced for a moment is replaced in the end
    Given a project with a board, a schematic sheet in a subfolder and custom rules
    When the result cannot be replaced for a moment, as on Windows while the window reads it
    Then it is replaced in the end

  Scenario: A result that can never be replaced leaves nothing behind
    Given a project with a board, a schematic sheet in a subfolder and custom rules
    When the result can never be replaced
    Then the writer is told, and nothing is left behind

  Scenario: A failed check is tried again
    Given a project whose check failed
    When the plugin starts the check again
    Then a process is started and the result says running

  Scenario Outline: A check that cannot run says why and never raises
    Given a project with a board, a schematic sheet in a subfolder and custom rules
    When the check runs and <what>
    Then the result says failed because <reason>
    Examples:
      | what | reason |
      | kicad-cli was not found | kicad-cli was not found |
      | the tool ends with an error | kicad-cli ended with code 3 |
      | the tool writes no report | kicad-cli wrote no report |
      | the tool writes something that is not a report | kicad-cli's report could not be read |
      | the tool does not finish | it took longer than |
      | the tool may not be run | it could not be started or read: PermissionError |
      | the board was saved again in the meantime | the files changed while they were copied |

  Scenario: A board that was never saved is not checked
    Given a project folder without the board's file
    When the plugin starts the check
    Then no process is started and the result says failed because the board has not been saved, each time anew

  Scenario: The nets of the open board are known by item, and a rule area is not an unfilled zone
    Given an open board with a pad, a track and a via of net ANT, a rule area, a filled zone and an unfilled zone GND on two layers
    When the plugin reads what the check needs from it
    Then every item but the rule area has its net, and only GND is unfilled, on F.Cu and B.Cu

  Scenario: A zone that KiCad has filled and that is empty is not unfilled
    Given an open board with a zone KiCad has filled, which is empty, and a graphic with a net
    When the plugin reads what the check needs from it
    Then no zone is unfilled, and the graphic has its net

  Scenario: A zone that has copper is filled, whatever its flag says
    Given an open board with a zone that has copper and no flag
    When the plugin reads what the check needs from it
    Then no zone is unfilled at all

  Scenario: A zone without a name is called by its net, and a silkscreen zone is no copper
    Given an open board with an unnamed unfilled zone of net ANT and an unfilled zone on the silkscreen
    When the plugin reads what the check needs from it
    Then only a zone called ANT is unfilled

  Scenario: A port from two pads names their nets: its ends may lie off their copper
    Given two selected pads of the nets ANT and GND that do not face each other
    When a port is made from the selection
    Then the port names both nets, although its second end is 1.5 mm off the pad

  Scenario: A port of an earlier export does not name its nets: they may have been renamed
    Given a project whose last export has a port with the nets ANT and GND
    When the window is opened without selecting pads
    Then the port is kept, without the names of its nets

  Scenario: The snapshot says which check belongs to it
    Given an open board of a project with a saved file
    When the plugin prepares the check
    Then the snapshot has the key of the saved files and one process is started

  Scenario: Without kicad-cli the zones without fill are known all the same
    Given an open board of a project with a saved file
    When the plugin prepares the check and KiCad does not tell where kicad-cli is
    Then the zones without fill are in the snapshot all the same

  Scenario Outline: Every action that shows the board starts the check, before the window can see the board
    Given an open board of a project with a saved file and the port of an earlier export
    When the user starts the action "<action>"
    Then the check was started before the snapshot was there, and the snapshot names it
    Examples:
      | action |
      | window |
      | farm |
      | simulate with two pads |

  Scenario: Simulate without a selected pad starts neither a check nor a window
    Given an open board of a project with a saved file and the port of an earlier export
    When the user starts Simulate without selecting a pad
    Then it is refused, and no process was started

  Scenario: A check that cannot even be prepared does not stop the export
    Given an open board that fails to answer
    When the plugin prepares the check
    Then the result says failed with what went wrong, in words first, under the key of the snapshot
