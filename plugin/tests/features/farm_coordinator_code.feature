Feature: A coordinator that runs older code than its files says so
  A long-lived coordinator keeps the code it loaded at start. When its files change on disk (a commit, a pull,
  an edit) it runs old code until restarted, and once it refused a field a new client sent (docs/lessons.md 11).
  It takes a digest of its farm package at start and says in every status reply whether the files still match;
  `queue` and `submit` print a warning when they do not.

  Scenario: The digest of a package changes when one of its files changes
    Given a folder with two Python files
    When one of them is edited
    Then the folder's code digest changes

  Scenario: A coordinator whose files are unchanged says nothing
    Given a farm with a coordinator
    And a client "alice"
    Then the status reply says the coordinator's code has not changed

  Scenario: A coordinator whose files changed after it started says so in the status reply
    Given a farm with a coordinator whose files change after it starts
    And a client "alice"
    Then the status reply says the coordinator's code has changed

  Scenario: queue warns when the coordinator's code changed
    When queue runs against a coordinator whose code changed
    Then it warns that the coordinator runs older code than its files and to restart it when idle
