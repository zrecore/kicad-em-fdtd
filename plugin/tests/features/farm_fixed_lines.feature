Feature: A job can carry fixed grid lines for the solver's --fixed-lines, as numbers the worker writes to a file

  The solver's --fixed-lines (an experiment option, docs/PLAN.md item 3) takes a JSON file. A farm job carries
  the box and its lines as numbers; the worker writes them to a file it names inside the job folder and passes
  that path. A path never comes from the submitter.

  Background:
    Given the solver's settings with tiers

  Scenario: A job with fixed lines in metres becomes --fixed-lines with a file holding the same numbers to the bit
    When the job has one fixed-lines box with lines in metres
    And the argv is built for a GPU in a fresh job folder
    Then the argv has "--fixed-lines" once, followed by a file inside the job folder
    And that file holds the box and every line exactly as given

  Scenario: Fixed lines in millimetres are passed on in millimetres
    When the job has one fixed-lines box with lines in millimetres
    And the argv is built for a GPU in a fresh job folder
    Then that file holds the box and every line exactly as given

  Scenario: A dry-run job with fixed lines passes them too, so its grid is the run's
    When the job is a dry run with one fixed-lines box
    And the dry-run argv is built in a fresh job folder
    Then the argv has "--fixed-lines" once, followed by a file inside the job folder

  Scenario: A job without fixed lines builds the same command line as before
    When the job has no fixed lines
    And the argv is built for a GPU in a fresh job folder
    Then the argv has no "--fixed-lines"
    And the job folder holds no fixed-lines file

  Scenario Outline: A malformed fixed-lines field is refused
    When the job has a fixed-lines field that is <bad>
    Then validation fails with a message naming fixed lines

    Examples:
      | bad                                    |
      | not a list                             |
      | a box that is not an object            |
      | a box with three corner numbers        |
      | a box whose x1 is not above x0         |
      | a box with lines in both units         |
      | a box with no y lines                  |
      | a box with one x line                  |
      | a box whose x lines do not increase    |
      | a box with a line that is text         |
      | a box with a line that is infinite     |
      | a box with an unknown key named path   |
      | too many boxes                         |
      | a box with too many lines              |

  Scenario: The submit command reads a fixed-lines file and puts its numbers in the job
    Given a local fixed-lines file with lines in metres
    When the submit spec is made with that file
    Then the spec's fixed lines equal the file's box and lines exactly
