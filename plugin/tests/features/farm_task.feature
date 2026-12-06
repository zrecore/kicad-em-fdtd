Feature: Task jobs: commands from the submitter's source tree on a worker's CPU slot (docs/farm.md, Task jobs)

  # Who may: a grant in no role's defaults, a worker that opted in, programs on the worker's own allow-list

  Scenario: The task grant is in no role's defaults
    Then no role's default grants hold "task" and a newly enrolled client may not submit a task job

  Scenario: A client without the task grant is refused, and the refusal is audited
    Given a farm with a coordinator
    And a client "alice"
    And a worker "box" that takes task jobs running "python3"
    When "alice" sends a task job printing "hello"
    Then the task submission is refused saying "may not task"
    And the audit log records the refused task grant for "client:alice"

  Scenario: A worker that did not opt in is never offered a task job
    Given a farm with a coordinator
    And a client "alice" with the task grant
    And a worker "old" with a CPU slot and no task jobs
    When "alice" sends a task job printing "hello"
    Then the task job stays queued saying "no online worker takes task jobs" and "old" ran nothing
    And a worker's hello says nothing about task jobs unless they are on

  Scenario: The scheduler never offers a task job to a worker that did not say it takes them
    Given a scheduler with a worker "pc" offering a CPU slot without the task feature
    When "client:alice" submits a task job running "cmake" and its input arrives
    And offers are made
    Then the task job is queued with a reason saying "no online worker takes task jobs"

  Scenario: A worker checks its own allow-list, whatever the coordinator offers
    Given a farm with a coordinator
    And a client "alice" with the task grant
    And a worker "box" that takes task jobs running "python3" and claims "rm" as a capability
    When "alice" sends a task job running "rm -rf x"
    Then the task job fails saying "'rm' is not on this worker's task_commands (python3)"

  Scenario: A worker refuses a task job when task jobs are off, and a program that is not on its list
    Then a worker with task jobs off refuses a task job, and one with them on refuses a program not on its list

  Scenario: Task settings that do not go together are refused
    Then task jobs without the CPU slot, without task_commands or with a folder in a command, and task_commands with task jobs off are refused

  # What is sent

  Scenario: The source is HEAD with the edits and the untracked files git does not ignore, and nothing private
    Given a local git checkout with a commit
    And it has an edited file, a deleted file, a new file, an ignored file, an excluded new file, an excluded tracked file and a nested repository
    When its source is packed
    Then the archive holds the edited and new files and none of the deleted, ignored, excluded or nested ones
    And the base is HEAD, the tree id is git's tree of the archive and the patch hash is the SHA-256 of the binary diff
    And the checkout's own index and status are unchanged
    And the excluded and nested paths are listed as not sent

  Scenario: An excluded path that git already ignores does not stop the packing
    # found live on 2026-12-06: git refuses an exclude pathspec that names an ignored file ("Use -f")
    Given a local git checkout with a commit
    And it ignores a file that the exclude list also names
    When its source is packed
    Then the archive does not hold the ignored file

  Scenario: A clean checkout sends HEAD with the empty patch hash, and an edit changes both hashes
    Given a local git checkout with a commit
    When its source is packed
    Then the patch hash is the empty hash and the tree is HEAD's tree
    When a file is edited and the source is packed again
    Then the patch hash and the tree id change

  Scenario: A file over the size limit is refused before anything is sent
    Given a local git checkout with a commit
    And it has a new file of 3 MB
    Then packing with a 1 MB file limit is refused naming the file

  # The job record

  Scenario: Outputs and commands that could reach out of the tree are refused
    Then task records with ../x, /etc/passwd, C:/x, a backslash or an empty part as an output, a folder in a command, no commands or no source hashes are refused

  Scenario: A task record is a CPU job whose needs include every command's program, and its row says task
    Then a task record has cpu true, needs that include every command's program, and a public row with task true

  # Worker side: unpacking and outputs

  Scenario: The worker unpacks regular files only and refuses paths that leave the tree
    Then an archive with a ../ path, an absolute path, a link or a file under the kept build folder is refused

  Scenario: An output reached through a link out of the tree, or with a name the submitter cannot unpack, is refused
    Then collecting outputs packs files and folders inside the tree, lists a missing pattern and refuses a link to a file outside and a name with a colon

  # Capabilities

  Scenario: A task job goes to the worker that has what it needs
    Given a scheduler with task workers "mac" offering "os:macos,cmake,python3" and "pc" offering "os:windows,cmake,msvc"
    When "client:alice" submits a task job running "cmake" that needs "msvc" and its input arrives
    And offers are made
    Then the task job runs on the CPU slot of "pc"

  Scenario: A task job that no worker can take waits with the reason
    Given a scheduler with task workers "mac" offering "os:macos,cmake,python3" and "pc" offering "os:windows,cmake,msvc"
    When "client:alice" submits a task job running "ninja" that needs "openems" and its input arrives
    And offers are made
    Then the task job is queued with a reason saying "mac lacks ninja, openems; pc lacks ninja, openems"

  # End to end on the in-process farm

  Scenario: A task job runs in its own tree, returns its outputs, log and record, and leaves nothing behind
    Given a farm with a coordinator
    And a client "alice" with the task grant
    And a worker "box" that takes task jobs running "python3"
    And a git checkout with a commit and an untracked file "notes/new.txt"
    When "alice" sends a task job from it that copies notes/new.txt to out/copy.txt and declares out/copy.txt and missing/*.bin
    Then the task job is done with exit status 0
    And the results hold out/copy.txt with the new file's text, the log and a record with the base, tree and patch hash
    And the record lists missing/*.bin as missing
    And the worker's task folders are gone

  Scenario: A failing command is a result: the next one does not run and the exit status is kept
    Given a farm with a coordinator
    And a client "alice" with the task grant
    And a worker "box" that takes task jobs running "python3"
    And a git checkout with a commit
    When "alice" sends a task job from it whose first command exits with 3
    Then the task job is done with exit status 3 from command 1 and the second command never ran
    And the job's row says "exited with 3"

  Scenario: A command that prints one very long line is not stalled, and the whole line is in the log
    Given a farm with a coordinator
    And a client "alice" with the task grant
    And a worker "box" that takes task jobs running "python3"
    And a git checkout with a commit
    When "alice" sends a task job from it that prints one line of 300 kB and then "after"
    Then the task job is done with exit status 0
    And the log holds the whole long line and then "after"

  Scenario: A build folder is kept between jobs of one build, and unchanged files keep their time stamps
    Given a farm with a coordinator
    And a client "alice" with the task grant
    And a worker "box" that takes task jobs running "python3"
    And a git checkout with a commit
    When "alice" sends two jobs of the build "b" from it, editing b.txt in between
    Then the second job counted 2, a.txt kept its time stamp and b.txt got a newer one
    And the build's tree holds only its build folder after the jobs

  Scenario: A real CMake project builds incrementally through the farm: the second build compiles nothing
    Given a farm with a coordinator
    And a client "alice" with the task grant
    And a worker "box" that takes task jobs running "cmake"
    And a git checkout with a one-file CMake project
    When "alice" configures and builds it in the build "c", then builds it again
    Then the first build compiled the program and the second had no work to do

  Scenario: A task job takes the farm lock cpu:WORKER and the machine's CPU queue, once for all its commands
    Given a farm with a coordinator
    And a client "alice" with the task grant
    And a worker "box" that takes task jobs running "python3" behind a CPU lock command
    And a git checkout with a commit
    When "alice" sends a task job from it with two commands
    Then the task job is done with exit status 0
    And the farm lock "cpu:box" was held for it and the CPU lock command wrapped the runner once

  Scenario: Waiting in the machine's CPU queue does not count against a task job's ceiling
    Given a farm with a coordinator
    And a client "alice" with the task grant
    And a worker "box" that takes task jobs with a 0.04 minute ceiling behind a CPU lock command that waits 4 seconds
    And a git checkout with a commit
    When "alice" sends a task job printing "hello"
    Then the task job is done with exit status 0

  Scenario: Cancelling a running task job stops its commands
    Given a farm with a coordinator
    And a client "alice" with the task grant
    And a worker "box" that takes task jobs running "python3"
    And a git checkout with a commit
    When "alice" sends a task job from it that sleeps for a minute
    And the task's command has started
    And "alice" cancels the task job
    Then the task job is cancelled and its command is gone
    And the worker's task folders are gone

  # Records of the other jobs, and the settings

  Scenario: GPU and phase-1 CPU job records and a worker's hello are what they were before task jobs
    Then the CPU and dry-run specs, their worker specs, command lines and rows, a GPU row and a hello without task jobs equal the recorded ones

  Scenario: The agent's settings carry task jobs and the agent window keeps them when it saves
    Then the agent accepts task_jobs with its commands, leaves the keys out when they are off, and the window round-trips them
