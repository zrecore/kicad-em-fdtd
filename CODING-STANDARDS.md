# Coding standards

Version 5.

General programming practices shared by several repositories. This file is copied as is into each of them; it
names no project, path, tool script, person or event.

## 0. How to use this file

- **Copy it unchanged.** A change is made here first and then copied to every repository that uses it, so the
  copies stay identical. Repository-specific facts never go into this file.
- **Each repository keeps an enforcement map** (`docs/standards-enforcement.md`): for each rule ID below, the
  check that enforces it there (a script, a build flag, a CI step, a lint, or "review only"), its status
  (enforced, partial, planned, not applicable), and the history and lessons behind it. A rule with no entry in the
  map is a gap, not a pass.
- **A rule may be recorded as planned or partial, with its reason, in the map.** The rules scale with the
  repository: sections 1 to 7 apply to every repository, but a small one may meet a rule in a lighter form, or
  later, when its map says how and why. A rule's own text says where it scales. A planned entry names what makes it
  due (a milestone or an event), so "planned" ends.
- **Sections 8 and 9 apply where they apply.** A repository with no Rust skips the Rust rules; a repository with no
  hardware skips the hardware rules. In any section, a rule whose stated condition does not hold (no CI, no user
  interface, no hardware, no shared machine) is recorded as not applicable, with the reason. The map says "not
  applicable" for each skipped rule, so a skip is a decision and not an oversight.
- **Each repository's agent instructions file** keeps a short summary and points to both files.
- **Format of a rule:** an ID and the rule in bold, then two list items: **Enforce:** (the kind of check that
  keeps it) and **Why:** (the general reason). IDs are stable: a rule that moves to another section keeps its ID,
  a removed rule is retired (listed at the end, its number never reused), a renamed rule's old ID is listed there
  as an alias, and a new rule gets the next free number of its prefix.
- **Hardware** is a device the code drives below a stable OS interface (its registers, its firmware, its bus). A
  program that only uses a stable OS or driver API (a graphics API, a file system) is not accessing hardware in
  these rules, but its tests that need a device stay opt-in (T-14).
- **The protected branches** are the integration branch (where work is merged) and any release branch. **The
  gate** is the full check that must pass before a merge into, or a push to, a protected branch (T-4). A
  repository that commits straight to its integration branch runs the gate before each push.

## 1. General practice

**G-1. Write the scenario before the code.** Describe the behavior as GIVEN / WHEN / THEN (or tests named as
scenarios), and put the exact expectation or the numeric tolerance in the THEN.

- **Enforce:** review; a lint that refuses bare, unnamed test cases where the framework allows one.
- **Why:** a test written after the code tends to check what the code does, not what it should do.

**G-2. Comment every file, function, type and test fixture.** Say what it does, its units, what it returns and
which error it gives. A file opens with what it is and why it exists. A comment never repeats the code.

- **Enforce:** a comment checker or the language's missing-docs lints at error level; where existing code has
  gaps, a locked baseline that may only go down; the checker itself has planted gaps it must find.
- **Why:** the reader may be new to the domain, and an uncommented interface gets misused.

**G-3. Say why, with the source.** Every decision that is not obvious from the code says why, with the number or
the document behind it. Every register offset, field, protocol constant and limit carries its source (a
specification section, or a file and line at a tagged version).

- **Enforce:** review.
- **Why:** a number with no source cannot be checked, and it is later changed by someone who does not know why it
  was chosen.

**G-4. A declaration's documentation lives on the declaration only.** A function declared in a header (or an
interface) carries its doc block there; the definition does not repeat it. File-local helpers, types and constants
are documented where they are defined.

- **Enforce:** the comment checker; review.
- **Why:** two copies of the same documentation drift apart.

**G-5. One source per fact.** Each interface, constant, limit and version is defined in one place. Every mirror
(another language's copy of an ABI, a limit repeated in a test tool, a copied text that must stay identical) is
checked equal to the source by a test. Generated tables are checked fresh.

- **Enforce:** a script that compares each mirror with its source; a "regenerate and diff" check for generated
  files.
- **Why:** two definitions of one fact agree only until one of them changes.

**G-6. No hard coding.** No magic numbers, strings, paths, hosts, ports, identifiers, credentials or environment
assumptions in code. Values that vary come from configuration, data, arguments or the environment, are validated
on the way in, and give a clear error when missing. Data files are located from the installed program, not from
the current folder.

- **Enforce:** review; lints for magic numbers where the language has them; the privacy and secrets scans
  (section 4); a test run from another folder.
- **Why:** a hard-coded value is right on one machine, for one model, on one day.

**G-7. Discover at run time, and confirm.** A value found at run time (a device, a service, an index, an entry in a
list) is confirmed before it is used: ask, check the answer's type and meaning, refuse an ambiguous answer, and
never fall back to a default index or entry.

- **Enforce:** scenarios with zero, one and several candidates, and with a candidate of the wrong type; review.
- **Why:** "the first one" works until there are two, and a default entry hides the fact that nothing matched.

**G-8. Policy numbers live in exactly one place, with their source.** Limits, ranges, timeouts, counts and sizes
go in a data file, or in one named constants module where the runtime allows no file I/O. Each value carries where
it came from; a value that is assumed rather than measured or specified is listed as assumed.

- **Enforce:** a test that every copy elsewhere equals the one source; review of the assumed list.
- **Why:** scattered limits disagree, and an assumption stated as a fact is never revisited.

**G-9. True constants are defined once, named, with their source.** This covers physical, protocol and format
constants. Protocol and format constants come from a layout description that carries each field's meaning and its
source line, not just its offset, and a test pins it.

- **Enforce:** a test over the layout description (offsets, sizes, meanings) against the source document; review.
- **Why:** a field read at the right offset with the wrong meaning passes every test written from the same
  misreading.

**G-10. A per-model table is keyed by a confirmed identity, with no fallback entry.** An unknown model is refused,
not served the nearest or the default entry.

- **Enforce:** a scenario with an unknown identity that must be refused.
- **Why:** a default entry makes a new model look supported while it gets another model's facts.

**G-11. Every resource is owned by a wrapper that releases it.** Handles, mappings, locks, files and memory from
any API are held by an owning object (RAII or the language's equivalent) and released on every path. No raw
allocation and release calls outside such wrappers.

- **Enforce:** review; lints against raw acquire and release calls; leak checks in sanitizer builds.
- **Why:** a release that depends on every path remembering it is missed on the error path.

**G-12. Physical quantities use SI units inside, converted at the boundary, in one module per language.** Names
carry the unit where it is not SI.

- **Enforce:** review; a search for conversion factors outside the conversion module.
- **Why:** unit mix-ups survive tests that use round numbers, and conversions scattered through the code disagree.

**G-14. Concurrency is race-free by construction.** Threads only where a scenario needs them. Concurrency goes
through one primitive, and its results are identical (bit for bit where they are numeric) for every thread count.

- **Enforce:** a lint that refuses thread starts outside the one primitive; a test that compares results across
  thread counts; a thread-sanitizer run of every concurrent test.
- **Why:** a data race found by a sanitizer costs minutes; one found in the field costs days.

**G-15. A costly mistake gets a lessons entry, in the same change, with its enforcement.** When a mistake costs
more than about an hour, the change that fixes it adds an entry: what happened, what it cost, the rule, and how the
rule is enforced (a test, a check, a lint, or "review only").

- **Enforce:** review.
- **Why:** a rule with no enforcement is a wish.

**G-16. Wait on events, never in a polling loop.** Where there is no event source, use a bounded wait with a
deadline, and treat the deadline as a failure that is reported.

- **Enforce:** review; a search for sleep calls inside loops.
- **Why:** polling wastes shared machines and adds delay; a wait with no deadline can hang forever.

**G-17. Outcomes a machine reads are typed codes, never parsed from prose.** Exit codes, status fields and
enumerated result names carry the outcome; messages for people are separate. A schema changes only by addition (a
new field or code), never by changing or removing the meaning of an existing one, and carries its version.

- **Enforce:** tests over every code and field; a test that an old reader still reads a new record; review.
- **Why:** prose changes for its readers and silently breaks the program that parses it.

**G-18. Each result records its exact build.** A result file, log or report names the commit, whether the tree was
clean, and the build options. A long-lived service checks that it runs the current build and reports which build
it runs.

- **Enforce:** a build identity field in every result format, checked by tests; the service's version or identity
  query.
- **Why:** a result from an old binary is otherwise taken for the new code's.

**G-19. Keep it simple.** Choose the simplest design that meets the stated requirement. Build nothing for a future
that has no current user: no speculative options, layers or generality. Prefer fewer moving parts to clever ones,
and delete what is no longer used. A layer required by an external constraint (portability, a platform API, a safety
rule) states that constraint in its design note, so it does not read as speculative generality.

- **Enforce:** review; complexity limits where the linters have them (a cognitive or cyclomatic complexity check per
  language), as a ratchet: no new violations, existing ones listed in a baseline that only shrinks, with the
  thresholds and the baseline in the map; a design note names the requirement or constraint each new layer or
  option serves.
- **Why:** every extra part is code to test, review and keep safe, and speculative generality is rarely what the
  later need turns out to be.

**G-20. Make small, atomic changes.** One concern per change, so it can be reviewed, gated and reverted on its own.
Keep refactors apart from behavior changes, and mechanical edits (renames, formatting, moves) in their own commits.
A fix found while doing something else goes in its own commit at least, and in its own change when it is unrelated
to the change's purpose. A change is small enough when a reviewer can hold the whole of it in mind; a larger one is
split, or says why it cannot be.

- **Enforce:** review; the map names a size guideline for a change (lines or files), above which the change
  description must justify it; each commit that reaches a protected branch passes the fast tier (T-1). On a work
  branch a deliberately failing test commit is allowed when the same change makes it pass (red, then green), and the
  red is recorded in the commit message or a log, since a merge commit brings the work branch's history along.
- **Why:** a small change is reviewed properly and reverted cleanly; a bundled one hides a mistake in the part
  nobody was looking at, and can only be reverted whole.

**G-21. Documentation is current before every push.** Every document a change makes stale is updated in the same
change, before it is pushed: the readme and setup documents, the plan, the agent instructions file, the changelog,
comments and docstrings, the enforcement map, and the change's own description. A document that cannot be updated
yet says what is out of date and why.

- **Enforce:** review, with the change description listing the documents it updated and those it checked that
  needed no change (so "checked, nothing stale" differs from "not checked"); a check that a change to code
  or behavior also changes the changelog (or carries an explicit "no user-visible change" note); checks that the
  commands and paths named in the instructions and readme still exist, where a script can see them.
- **Why:** a stale document misleads the next reader, person or agent, exactly where they trust it most, and
  catching up later costs more than writing it with the change.

**S-6. Fail closed on doubt, and test hooks can only tighten.** On doubt (an unexpected value, a failed read, an
unknown state) a safety path refuses or stops. Each test-hook or override field declares the direction it may move
a limit (tighter only), and an unknown field is refused.

- **Enforce:** scenarios for each doubtful input; a test that every hook field is declared and that loosening is
  refused.
- **Why:** a path that continues on doubt does the unsafe thing exactly when something is already wrong, and a
  hook that can loosen a limit will be left loosened somewhere.

**A11Y-1. Every user interface is usable without sight, a mouse or default display settings.** Where a repository
has a user interface: every control is named for assistive technology; every action is reachable by keyboard; the
system's display preferences (text size, contrast, reduced motion, light or dark appearance) are respected; color
is never the only carrier of meaning; sizes go through one scaling helper.

- **Enforce:** a UI dump in the tests that fails on an unnamed control or on text that cannot be drawn at the
  scaled size; a keyboard-only scenario.
- **Why:** an interface that needs sight, a mouse or one display setting shuts people out, and fixed sizes break
  scaling.

## 2. Testing

**T-1. Test effort scales with the change and its risk.** While iterating, run only the narrow tests the change
touches. Before asking for review, run the path-selected suites: every module the change touches and every module
that depends on it (T-2's dependency map). Run the full gate once before every merge into, or push to, a protected
branch, at each milestone gate the repository's plan names, and before a release. Before code drives hardware, at
least the path-selected tier (T-2) runs on the exact tree that will run, covering every module on the device path;
a repository may require the full gate there, and its map says which. The full gate is still required before merge
or push.

- **Enforce:** a fast runner that selects suites from the changed paths and their dependents, for iteration and
  for review; one gate script (T-4) for merges, pushes and milestones; the merge procedure.
- **Why:** running everything on every edit wastes shared machines; running too little before a merge lets
  breakage in.

**T-2. A module earns path selection.** Where a tier below the full gate selects suites by path (T-1), each module
it may narrow to needs a defined boundary, a dependency map (a change to a shared interface widens the run to
everything that uses it), seeded-bug evidence that its tests catch faults, and no flaky tests. Anything on the
device path is selected whenever hardware will run (T-1). A repository whose full gate
is fast may skip path selection and run the gate every time.

- **Enforce:** the fast runner's path-to-check map, with planted cases for the mapping; review of the seeded-bug
  record.
- **Why:** a fast tier is only as good as its map of what a change can break.

**T-3. A fast runner is never the gate.** Where a repository has one, its last line says it is not the gate, a
changed path it has no check for fails the run rather than passing unchecked, and it runs the gate's own commands
and flags, never weaker ones.

- **Enforce:** planted cases for the fast runner (an unmapped path fails; its flags equal the gate's).
- **Why:** a quick pass that reads like a gate pass gets merged.

**T-4. The gate is one script, and its literal last line decides.** Nothing merges into, or is pushed to, a
protected branch unless that script, run on a clean tree of the exact commit (a fresh clone, or a tree shown free
of untracked and modified files), ends with its literal success line. A run that skipped any step says so in its
last line instead and does not count as a pass by itself. A change that touches only documentation may pass,
instead, the documentation checks its map names, with the same path exclusions as DEP-3.

- **Enforce:** the gate script, which names the commit and states the tree's cleanliness; hooks or branch
  protection that refuse a force push or branch deletion on a protected branch (and, where work merges by request,
  a direct commit to it); a merge request, where there is one, says which gate ran.
- **Why:** an exit code from a partly skipped run, or a run on a different tree, proves nothing about the commit
  merged.

**T-5. Clean tests: each run builds its own environment.** Every test and check starts from an environment
built from an allowlist, never the caller's whole environment. A test that starts a child process
passes it an environment it built, including any setting the parent relies on. A small repository may instead
clear, in its gate, every variable its map lists as able to change a result, until it grows a wrapper.

- **Enforce:** the gate re-runs itself through an allowlist wrapper; planted variables that are first shown to
  break a step when not removed.
- **Why:** a caller's sanitizer option, compiler override or lint cap can turn a failure into a pass.

**T-6. Clean tests: own HOME and temporary folder, nothing left behind.** Each test sets its own HOME and
temporary folder, and removes what it made on every path. The gate fails if anything is left in its temporary folders, including any fallback
location a test can use.

- **Enforce:** a leftovers check at the end of the gate, shown to fail on a planted leak.
- **Why:** leftovers fill disks, and a later run can read an earlier run's state.

**T-7. No test outside the hardware label touches real state.** No such test or check touches a real device, a
real service, live lock files, or records that a live run uses. A program that the checks run cannot reach a real
device: it does not link the device interface, or it refuses device access in check mode, shown by a planted case.
Hardware tests are opt-in (T-14).

- **Enforce:** a check of the test binaries' linked libraries and imported symbols, with a control that must show
  the device interface in a build that does link it; or, for a program that links it, a planted case in which a
  check-mode run that tries to reach the device is refused.
- **Why:** a test that can reach real hardware will, on the day the hardware is attached.

**T-8. Clean tests: no stale caches.** Checks never read or write interpreter bytecode or other caches that can be
older than the source. Build trees are rebuilt by dependency tracking that covers every included file, never
assumed fresh.

- **Enforce:** caches disabled in the gate (a cache location that does not exist, since disabling writes alone may
  still read a stale cache); a check that no cache appeared in the source tree; the build system's dependency
  files.
- **Why:** a stale cache runs old code and makes a deliberate fault look caught or missed.

**T-9. After a deliberate change, the next run shows no trace of it.** A seeded bug, an override or a fault hook is
removed and the next run is checked clean.

- **Enforce:** the seeded-bug procedure ends with a clean run on the restored tree.
- **Why:** a forgotten override passes or fails the next run for the wrong reason.

**T-10. Prove a check where the gate runs.** A check of state or environment is shown to work in the same location
and mode where gates actually run (a fresh clone, as the gate makes it), and each detector is shown to fail on a
planted case there.

- **Enforce:** gates run on fresh clones; the planted cases run in the gate.
- **Why:** a check proven in the author's own tree can be blind where it matters.

**T-11. Every check shows it can fail.** Each check has planted bad cases that must fail and a control that must
pass, and each plant is matched to the property it must fail on (a plant that fails for an unrelated reason, such
as a binary that cannot start, proves nothing). After a change that touches the syntax of many lines, rerun each
line-based check against its planted cases.

- **Enforce:** a self-test suite for the checks, run by the gate; compile-fail tests with a control that must
  build.
- **Why:** a check that matched nothing reports success.

**T-12. The number of tests run equals the number listed.** Every listed test runs exactly once and passes; a run
of zero tests fails, and so does a filter that matched nothing. Test filters are anchored (a filter is often a
pattern and matches more than meant, or splits on characters such as commas).

- **Enforce:** a script that compares the runner's listing with its run report by name.
- **Why:** a filtered, truncated or partly skipped run can exit with success.

**T-13. A test section inside a loop carries the loop value in its name.** Where the framework tells sections
apart by name, a fixed name inside a loop runs only the first iteration.

- **Enforce:** a lint that refuses a fixed section name inside a loop; comparing a new property test's assertion
  count with what the loop should give.
- **Why:** a test that silently checks one case of many claims coverage it does not have.

**T-14. Tests are labeled by what they need and by kind.** Needs: a device, long run time, a network, a lock.
Kinds: unit, property, fuzz, stress, perf. Tests that need hardware are opt-in, kept separate, never run by
default, and run under the device's lock (M-1).

- **Enforce:** the test registration (labels or tags), with a check that every test carries one; the default run
  excludes tests that need hardware.
- **Why:** a default run that can reach hardware is unsafe on a shared machine, and an unlabeled slow test gets
  run, or skipped, by accident.

**T-15. Fakes and stand-ins come from the source document, not from the code.** They are written independently of
the code they test, and they hand the code the worst inputs the real system was seen to give (the worst alignment,
the longest delay, the most fragmented list). A scenario that asserts a refusal is checked against what the real
system does, not only against the design's own reasoning.

- **Enforce:** review; each fake cites its source; scenarios at the worst observed inputs.
- **Why:** a fake written from the same assumption as the code agrees with the bug.

**T-16. Fuzz every reader of untrusted input.** A committed corpus replays in every gate. A fuzzing budget runs
before every release, and in the gate where its time allows. Fuzzers run with memory limits, and corpora are
capped in size.

- **Enforce:** fuzz targets and seed replay in the gate; the release procedure.
- **Why:** hand-written cases miss the inputs nobody thought of.

**T-17. Every safety change must be caught by a test.** Each safety rule (HW-5, or the repository's own list) has
tests tagged with the rule's ID (a check maps rules to tests and tests to rules), and reverting the rule's code in
a scratch copy must make a tagged test fail.

- **Enforce:** a tag-mapping check; a seeded-bug or revert run per safety rule.
- **Why:** a safety rule whose removal no test notices is not tested.

**T-18. Scripts that report results fail loudly on a missing input.** A missing binary, input file or linter is a
failure, never a skip and never a default pass.

- **Enforce:** planted cases with the input removed.
- **Why:** "nothing found" from a step that did not run reads as clean.

**T-19. Test what you ship.** Build once, test that build, and ship or deploy that same build. A release ships
only from a protected branch; an internal deploy for testing may come from any branch if it names its exact commit
(G-18). A bundle sent to another machine is first unpacked fresh and run as the target will run it (its
architecture, its tools, its options).

- **Enforce:** the release or deploy procedure (one build, its tests, its artifact deployed); review.
- **Why:** a rebuild at release time is an untested build, and a bundle that worked in the author's tree fails on
  the target for reasons the author's tree hides.

**T-20. Review scales with risk, and is independent where it counts.** Changes to safety paths, shared interfaces
and releases get an independent review before they merge; other changes may be checked by the author against the
gate. A fresh reviewer gets the code (or the diff), not the author's conclusions, and later rounds review the
delta. A line a reviewer has shown wrong is not merged, even when its gate passed. Claims carry their evidence
(measured, read, inferred, open).

- **Enforce:** the merge procedure; review.
- **Why:** a reviewer handed the author's conclusion tends to confirm it.

**T-21. No commit in a tree while its gate runs.** The gate checks a fixed tree; whatever is merged or pushed is
the tree it checked.

- **Enforce:** the gate notes the commit and tree it checked; review.
- **Why:** a commit during the run makes the result describe a tree that no longer exists.

**S-7. Measure closed or unmeasured runtime behavior before depending on it.** An assumption about what a closed
runtime, library or service does, or when, is tagged unmeasured. The design must not depend on it, or it is
measured first on a harmless test case on the target (a minimal test component, nothing real at stake), with real
calls of each shape the real run will make.

- **Enforce:** review; an "unmeasured" tag on each such assumption; the measurement record before the first real
  run.
- **Why:** a scenario written from the assumption passes, and the real system does something else.

**S-9. A judge reads a complete, durable record.** A tool that decides pass or fail from events reads the stored
record, never a lossy live stream. It records both counts where both exist; an event that the stored record lacks
is a failure.

- **Enforce:** the judging tool reads the stored record, with planted cases for lost and extra entries.
- **Why:** a live stream can drop entries, and a judge that can pass on a lossy source can also pass on entries it
  never saw.

## 3. Safety at the boundary and with hardware

**S-1. Every request is checked before it reaches hardware, and a bad one is refused, never clamped.** Check the
region, offset, size, alignment, overflow of offset plus size, handle validity and state.

- **Enforce:** a wrong-request table of scenarios at every layer; property tests against an independent oracle.
- **Why:** a clamped request does something the caller did not ask for, silently.

**S-2. Bad input never ends in a crash, trap or panic.** At every layer, a bad request returns an error.

- **Enforce:** fuzzing; lints that forbid panicking constructs on input paths; scenarios for each refusal.
- **Why:** a crash in a component that holds a device open can take the device, or the machine, with it.

**S-3. Sizes from input are checked against a hard maximum before anything is allocated or read.** This holds in
test harnesses, fakes and tools too.

- **Enforce:** scenarios with lengths just over the maximum and near the integer limit; fuzzing under a memory cap.
- **Why:** one length field claiming terabytes can exhaust a shared machine's memory.

**S-4. Offset plus size is computed with checked arithmetic, everywhere.**

- **Enforce:** overflow-checking builds or builtins; wrap-around scenarios; an overflow sanitizer in test builds.
- **Why:** a wrapped sum passes a bounds check it should fail.

**S-5. Memory owned by a runtime or another process is accessed only as bytes.** Copy it byte-wise into storage
you own, never through a typed pointer whose alignment the owner does not promise.

- **Enforce:** one byte-copy helper used at every such boundary; scenarios with the buffer at the worst alignment
  seen.
- **Why:** a misaligned typed access is undefined behavior, and a trapping build turns it into a crash.

**S-8. Stop a device holder through its own shutdown path first, and never power-cycle hardware mid-run.** A
forced kill comes only after a bounded grace period, and the device then stays out of service until a person
checks it. A repository may forbid the forced kill altogether.

- **Enforce:** procedure; the stop tooling targets only its own child by checked process ID, with the grace period
  and the out-of-service mark in code.
- **Why:** a killed device holder can leave the device, its bus, or the machine in a bad state.

## 4. Privacy and secrets

**P-1. No identifiers of real machines or people in anything committed.** No host names, network or hardware
addresses, serial numbers, device UUIDs or other identifiers of real machines, and no names (beyond the copyright
line), emails or locations of real people. Project role labels for machines (a "test machine", a numbered worker)
are allowed. No content of private inputs that you may read but not publish. Examples, fixtures and recordings use
obviously synthetic values; recordings are scrubbed before commit.

- **Enforce:** the privacy scan (P-2).
- **Why:** a repository that may become public cannot carry the details of the machines and people it was built
  with.

**P-2. Scan before every push.** Scan the tracked files and every commit about to be pushed (its message and the
lines it adds) against a private pattern list kept outside the repository, and for identifier shapes (hardware
addresses, UUIDs, long hex strings) with an allowlist of synthetic values. The scan prints file names and counts,
never the matched text.

- **Enforce:** the privacy scan script, run by the gate and before each push; a missing pattern list fails the
  local scan. Where the list cannot exist (CI), the run does the shape scan only and says so.
- **Why:** the private values cannot live in the repository that is scanned for them, and a shape scan catches
  values nobody listed.

**P-3. No keys, certificates or secrets in version control, ever.** Not even public certificates. A check refuses
any tracked key or certificate file whatever the ignore rules say. A key that was ever committed is rotated, not
just deleted.

- **Enforce:** a tracked-file check in the gate; ignore rules as a first net.
- **Why:** history keeps what a later commit deletes.

## 5. Clean room and licensing

**L-1. Never copy or translate another project's code.** This includes other projects in the same field, vendors'
sample code, and your own other repositories. Read documentation and specifications for behavior and facts, cite
them, and write your own. Tooling shared between your own repositories on purpose (this file included) is copied
unchanged, with its origin recorded and checked equal to the source (G-5). Running another program to compare
results with it is fine.

- **Enforce:** review; where a repository must not name certain projects, a scan like P-2; the equality check for
  shared tooling.
- **Why:** copied code brings its license and its bugs, and a clean-room record is only as good as its weakest
  file.

**L-2. Methods from the literature cite a peer-reviewed source with a verified DOI.** Facts from a specification
cite its section. A citation says if the source's contents were not read (only its abstract or a secondary
account).

- **Enforce:** review (the DOI is resolved, not just present).
- **Why:** an uncited method cannot be checked or defended, and a citation of an unread source claims more than
  was checked.

**L-3. A dependency is added only after reading its license, and recorded in the credits file in the same
change.**

- **Enforce:** review; the lockfile diff shows every new dependency.
- **Why:** a license found after release is a release that has to be withdrawn.

## 6. Dependencies and CI

**DEP-1. Dependencies are locked.** The lockfile is committed, installs are frozen to it, and the manifest names
exact versions where the package manager would otherwise accept a range.

- **Enforce:** the install command in the gate and CI; a check of the manifest for ranges.
- **Why:** a range installs a different dependency next week.

**DEP-2. Third-party CI steps are pinned by content hash.** Actions, images or scripts fetched by reference are
pinned by commit or digest, not by a tag.

- **Enforce:** a check of the workflow files.
- **Why:** a tag can be moved to different code.

**DEP-3. CI path filters are written as "everything except docs".** Exclude what does not need the gate; never list
what does.

- **Enforce:** review of the workflow files.
- **Why:** an include list misses every new folder.

## 7. Shared machines

**M-1. Heavy work goes through the machine-wide queue.** Builds, test suites, fuzzing and timing runs take the
shared CPU lock (exclusive for timing and load tests; shared cores for correctness work); GPU work takes the shared
GPU lock. A device that has its own lock is not also wrapped in the shared one. Never wrap a command in a lock the
command takes itself. Checking the queue's status must not take a turn in it. Never hold a lock while idle.

- **Enforce:** the queue wrapper, with a status query that does not queue; review.
- **Why:** two heavy jobs at once slow both, and a command wrapped in its own lock waits on itself.

**M-2. Every job has its own memory ceiling.** The CPU queue budgets cores, not memory. Fuzzers run with memory
limits; servers, soak and stress runs have a watchdog that kills its own child above a set footprint and records
that as a failed, capped run. Keep the total of parallel jobs within a fixed budget, and start nothing new while
free memory is low.

- **Enforce:** the harness watchdogs and fuzzer flags; review.
- **Why:** one runaway job can push every other session on the machine out of memory.

**M-3. Outputs that grow go on a volume with room, never in the system temp directory.** Keep them in the
project's ignored output folder. Check free space before a run that writes much, cap corpora, and stop when space
is low.

- **Enforce:** review; the gate's own temporary folder inside the build tree.
- **Why:** temp folders are cleared without notice, and the system disk is often the one nearly full.

**M-4. Delete only your own outputs.** By a literal path, or by a variable path the script has checked is
non-empty and inside its own work folder; never an unchecked recursive delete of a variable.

- **Enforce:** review; shell lint.
- **Why:** an empty variable turns a cleanup into deleting someone else's work.

**M-5. Kill only your own processes, by checked process ID and command line.** Never by name pattern. If another
owner's process looks wrong, report its ID, command and size to its owner.

- **Enforce:** review.
- **Why:** a name pattern matches other sessions' processes.

**M-6. Single timings lie on a shared machine.** Use paired or interleaved runs with a noise-floor pair (A against
A), write the significance threshold down before running, and record what else was running.

- **Enforce:** review of the timing report.
- **Why:** background load moves a single timing more than most changes do.

**M-7. Long jobs run in the background with a completion notice.** Wait on the notice (G-16); say what is running
and for about how long.

- **Enforce:** review.
- **Why:** polling wastes the resources the job needs, and others need to know what is running.

**M-8. Nothing that can open an interactive permission prompt runs unattended.** Debuggers and anything that asks
for elevated access run only with a person at the machine. When programs hang at launch, look for a pending prompt
first.

- **Enforce:** review; a search of the scripts for debugger and privilege calls.
- **Why:** an unanswered prompt can block unrelated programs on the machine for hours.

**M-9. Never modify another project's working tree.** Reading its files is fine.

- **Enforce:** review.
- **Why:** its own session may be mid-change.

**M-10. On a shared working tree, stage named files only.** Never stage everything at once.

- **Enforce:** review.
- **Why:** staging everything commits another session's half-done change.

## 8. Languages

**LANG-1. Every language has a formatter and a linter, both at error level, run by the gate.** A missing linter is
a failure, not a skip. Linter versions differ between machines: print the version on failure and expect skew.

- **Enforce:** the gate's format and lint steps.
- **Why:** style findings left as warnings accumulate until real findings hide among them.

### C and C++

**CPP-1. Bounded views, not raw pointers.** Use spans and fixed arrays; no raw pointer arithmetic and no C arrays.

- **Enforce:** unsafe-buffer-usage warnings as errors, with exceptions only at OS and C ABI boundaries, each with a
  comment saying why; static analysis.
- **Why:** most memory-safety bugs are pointer arithmetic past the end.

**CPP-2. A hardened standard library and sanitizers in every test build the gate runs.** Address and
undefined-behavior sanitizers (with unsigned-overflow checks) in each such build, and the test framework built the
same way where its code allows; a thread sanitizer for concurrent code. A test fails to build if a sanitizer build
loses the hardened mode. A slow check the gate deliberately runs optimized without sanitizers is named as such in
the map.

- **Enforce:** build flags in one place; a compile-time assertion test on the hardening mode.
- **Why:** a sanitizer build that silently dropped hardening reports clean while bounds go unchecked.

**CPP-4. No exceptions across a boundary that has none; every status code is checked.**

- **Enforce:** building the code shared with such a boundary with exceptions disabled; static analysis of unused
  return values.
- **Why:** an exception through a boundary that cannot handle it terminates the process.

**CPP-5. Every function that returns a value is `[[nodiscard]]`, overrides included.** C++ does not carry the
attribute from a virtual function to its override, so each override states it again.

- **Enforce:** a script that finds value-returning functions without it; a compile-fail test (a dropped result
  must not build) with a control that must build; static analysis of unused return values.
- **Why:** a dropped error status is the most common way an error is ignored.

**CPP-6. Production builds trap on undefined behavior where a trap is safer than continuing.** Use a trapping
undefined-behavior sanitizer in production for components where stopping is safer than running on in an undefined
state.

- **Enforce:** production build flags in one place; a check of the built binary.
- **Why:** undefined behavior that continues can corrupt state silently; a trap stops at the fault. (This is why
  S-5 matters: a trap at a misaligned access is still a crash.)

**CPP-7. Warnings are errors; formatter and static analysis at error level.** At least all and extra warnings and
shadowing as errors; a recursion check where G-13 applies; any analysis baseline is locked and only goes down.

- **Enforce:** build flags; the gate's format and analysis steps.
- **Why:** see LANG-1.

### Rust

**RS-1. Overflow checks in every profile, release included.**

- **Enforce:** the workspace manifest.
- **Why:** a release build that wraps silently has a different behavior from the one tested.

**RS-2. No panic reachable from input.** The linter denies arithmetic with side effects, slice indexing, unwrap,
expect and explicit panics; linter warnings are errors; missing documentation is denied for public and private
items.

- **Enforce:** workspace lints; the gate's lint step.
- **Why:** a panic in a server that holds a device stops the device's only user mid-operation.

**RS-3. `unsafe` stays in one small module.** The workspace denies unsafe code; only the FFI or device-memory
module allows it, and a check fails if any other file does. Device memory is reached only through volatile
accesses behind bounds checks. Every `unsafe` block has a `SAFETY:` comment.

- **Enforce:** workspace lints that deny unsafe code and undocumented unsafe blocks; a script that lists files
  allowing unsafe code.
- **Why:** a small unsafe surface can be reviewed line by line.

### Python

**PY-1. Lint at error level, targeting the oldest supported interpreter.** At least rules for undefined names and
unused imports, style, likely bugs, outdated syntax, and docstrings for modules, classes, functions and methods.

- **Enforce:** the gate's lint step.
- **Why:** a tool that works on the newest interpreter only breaks on the oldest machine that runs it.

**PY-2. Checks run isolated and without bytecode.** No user site directory, no interpreter environment variables,
no bytecode read or written (see T-8). Child interpreters get the same settings.

- **Enforce:** the gate's interpreter flags; the no-cache check.
- **Why:** a stale bytecode file or a stray environment variable runs code other than the source.

### Shell

**SH-1. Syntax-check each script with the shell its first line names, at the oldest version it must run on.**
Avoid features newer than that version (for example an empty array under `set -u`, or a quote inside a
parameter-expansion message, in older shells).

- **Enforce:** a syntax check of every tracked script with the shell its first line names, at the oldest supported
  version.
- **Why:** a script that parses on the author's shell can fail to parse on the target's.

**SH-2. Clean under a shell static analyzer.** Expect version skew between machines; print the version on failure.

- **Enforce:** the gate's shell analysis step.
- **Why:** see LANG-1.

**SH-3. Pass values to shell functions as arguments.** In some shells, `VAR=x some_function` leaves VAR set after
the function returns.

- **Enforce:** review; shell lint where it catches it.
- **Why:** the assignment leaks into everything that runs after.

**SH-4. Replace a script by renaming a new file over it, never by editing it in place.** Write the new version to
a temporary file in the same folder, then rename it over the old one.

- **Enforce:** review; tools that update scripts write and rename.
- **Why:** a running shell reads its script as it goes, so an edit in place changes what a running copy executes
  next.

### TypeScript and web

**TS-1. Strict type checking.** The compiler's strict mode, with no implicit any.

- **Enforce:** the compiler configuration; type checking in the gate.
- **Why:** types that are not checked are documentation that can be wrong.

**TS-2. Lint at error level; formatter enforced.**

- **Enforce:** the gate's lint and format steps.
- **Why:** see LANG-1.

## 9. If applicable

### GPU and graphics APIs

**GPU-1. Never fork after a GPU or graphics API is initialized, or while a device handle is open.** Start helper
processes before initialization, or use a spawn call that does not duplicate the parent.

- **Enforce:** review; a search for fork calls in code that holds a device.
- **Why:** a forked child inherits device state it cannot use safely.

### Cross-platform tools

**XP-1. Cross-platform tools also pass on the other platform, at the oldest supported interpreter.** Run them in a
container or on a machine of the other platform.

- **Enforce:** a gate step in that container or on that machine.
- **Why:** a tool tested on one platform carries that platform's assumptions.

### Safety-critical cores

**G-13. Simple control flow, after "The Power of Ten: Rules for Developing Safety-Critical Code" (IEEE Computer,
doi:10.1109/MC.2006.212).** In a core whose failure is a safety hazard: no recursion, direct or through other
functions; every loop has a fixed upper bound, except a service loop that is endless on purpose, which is named as
such in a comment and has a stop condition; the core allocates nothing after setup (fixed storage, or storage the
caller provides). Test seams are interfaces whose implementations are final and never call back into a core entry
point.

- **Enforce:** a recursion lint per translation unit, a call-graph check across files, review for loop bounds and
  callbacks.
- **Why:** bounded stack depth, bounded run time and no allocation failure in the middle of an operation.

### Hardware drivers

**HW-1. The machine's owner does every install and security change by hand.** Installing, loading, activating or
approving a system extension or driver, changing the system's security settings, running privileged commands and
using a real signing identity are done by the owner of the machine. Tools only build (unsigned or ad hoc signed)
and check.

- **Enforce:** review; no tool in the repository calls those commands.
- **Why:** these steps can leave a machine unbootable or open, and the owner must know they happened.

**HW-2. Hardware runs need the owner's yes for each series, and first runs happen on a dedicated test machine.**
Never first on a main working machine. Record the system log during every series, stop at the first hardware or bus
fault the system reports, and do not retry.

- **Enforce:** the hardware-session procedure.
- **Why:** a new driver path can freeze or crash the machine and damage what it is attached to.

**HW-3. Everything testable without hardware is tested against a virtual device first.** A wrong address or size
must fail a test there, not crash a machine.

- **Enforce:** the virtual device is the default backend of every test that is not a hardware test.
- **Why:** a fault found in software costs a test run; a fault found on hardware can cost the machine.

**HW-4. A component limited to a set of system calls has its linked symbols checked against that allowlist.**

- **Enforce:** a script over the built binary's imported symbols, with planted forbidden symbols.
- **Why:** a call that the design forbids can enter through a helper; the binary shows what the source hides.

**HW-5. Keep a hazard list.** Each hazard has its cause, how it is detected, the safe end state every stop must
reach, the safety rules that prevent or contain it, and the tests tagged with those rules (T-17). The list is
reviewed before each hardware stage, and an approval names the hazards it accepts.

- **Enforce:** a check that every safety rule has a tagged test and every tag names a rule; review of the list.
- **Why:** a risk nobody wrote down is accepted by nobody, and a safe end state chosen during a fault is chosen
  badly.

## 10. Research and evidence

How a claim is established before it is relied on, in code, documents or reviews. Several earlier rules apply this
section to their own area: G-3 (why, with the source), L-2 (methods from the literature), T-15 (fakes from the
source), S-7 (closed runtimes measured first), M-6 (timing) and T-20 (claims marked in review).

**R-1. Measure before recommending.** A claim that a decision rests on is measured before the decision when a test
or measurement can settle it; other claims carry their evidence label. The labels: measured; read; derived
(computed from measured or read inputs); inferred; open.

- **Enforce:** review; documents tag their claims; a recommendation without a measurement says so.
- **Why:** a reasoned guess reads like a fact, and the closed parts of a system are where guesses fail.

**R-2. Cite every factual claim precisely enough to re-check.** A document and section, a file and line at a stated
version, a DOI, or a measurement log with its location.

- **Enforce:** review; a claim with no source is marked inferred or open.
- **Why:** a claim that cannot be traced cannot be corrected when it turns out wrong.

**R-3. Prefer primary and peer-reviewed sources, within L-1.** In order: specifications, standards, and the
vendor's own documentation or source; peer-reviewed publications, cited with a verified DOI; reputable secondary
sources; forums, blogs and summaries last, and labeled as such. A primary source may be one that can be read for
behavior but not copied from (L-1): reading it is allowed, copying or translating it is not.

- **Enforce:** review; a claim resting only on the lowest tier is labeled.
- **Why:** each step down the list adds a reader between the claim and the thing it describes.

**R-4. A summary is not a reading.** A search result, a snippet or a tool's summary of a page counts as unread until
the page itself is opened and the claim found in it. A report from another person, agent or tool (a review, a
subagent's summary, a CI log's one-line verdict) is evidence to check, not a reading, until its claim is confirmed
against the source or the raw data. A source that could not be read (blocked, paywalled, missing) is reported as
unread, never filled in from memory. Record what was read, at which version or date (R-2).

- **Enforce:** review; a separate tag for summarized-but-unread sources.
- **Why:** summaries mix old and current text, and a citation of an unread page claims more than was checked.

**R-5. Record disagreements.** When sources disagree, or a source disagrees with a measurement, write down both,
say which is relied on and why, and settle it by measurement where one is possible.

- **Enforce:** review.
- **Why:** a silently chosen side hides the question, and the next reader repeats the work.

**R-6. Fix the test before the result.** Write down the method, the pass threshold and any planted controls
before running. A result records how to reproduce it: exact versions, inputs, the machine, and where the raw data
is kept.

- **Enforce:** review; the evaluation's plan is committed before its runs; result files carry the build identity
  (G-18).
- **Why:** a threshold chosen after seeing the data fits the data, and an unreproducible result cannot be checked.

**R-7. Record negative results and corrections.** A failed experiment, a tool that found nothing, and a correction
to an earlier claim are recorded where the claim was, with the date; a wrong claim is retracted visibly, never
dropped silently.

- **Enforce:** review; corrections cite what they replace.
- **Why:** a quietly removed claim leaves its copies standing elsewhere, and a missing negative result invites the
  same failed attempt again.

## Retired rules

- **CPP-3** (no raw new or delete; RAII for every handle): merged into G-11.
- **RS-5** (Rust tests named as scenarios): repeated G-1.
- **TS-6** (deploy only a tested artifact): merged into T-19.
- **RS-4** (every Rust build uses the committed lockfile, in locked mode): repeated DEP-1; the language's example
  is kept in each repository's map.
- **TS-3, TS-4, TS-5**: renamed when they moved to "Dependencies and CI". Aliases: TS-3 is DEP-1, TS-4 is DEP-2,
  TS-5 is DEP-3.

## Changelog

**Version 2 (from version 1):**

- Section 0: rules may be recorded as planned or partial in the map, with their reason; a rule whose condition does
  not hold is recorded as not applicable; "agent instructions file"; protected branches (the integration branch and
  any release branch) replace "the main branch"; retired IDs are listed at the end.
- Moved, keeping their IDs: G-13 to "Safety-critical cores" (cited by title and DOI); S-6 and A11Y-1 to section 1;
  S-7 and S-9 to Testing (S-9 generalized to a complete, durable record); TS-3 to TS-5 to a new "Dependencies and
  CI" section.
- Merged or retired: T-19 with TS-6 ("test what you ship"); CPP-3 into G-11; RS-5 (repeated G-1); RS-4 (repeated
  the locked-dependencies rule).
- Added: G-16 (event waits, bounded), G-17 (typed outcomes, additive schemas), G-18 (build identity in results),
  M-10 (stage named files), SH-4 (rename over a script), HW-5 (hazard list).
- Reworded: T-1 (four tiers), T-2 and T-3 (where path selection exists), T-4 (clean tree of the exact commit), T-5
  (lighter form for small repositories), T-6, T-7 ("no test outside the hardware label"), T-8 (dependency
  tracking), T-10, T-12 (a run of zero tests fails), T-14 (labels by need and kind), T-16 (fuzz budget scaled),
  T-20 (review by risk), G-6, G-9, G-12, G-14, P-1 (identifiers of real machines or people; role labels allowed),
  L-1 (shared tooling copied unchanged and checked equal), L-2 (say if a source was not read), M-1 (devices with
  their own lock, no self-wrapping, a status query takes no turn), M-8, HW-2, CPP-2, CPP-7, SH-1 (the shell the
  first line names); tool names replaced by kinds of tool.

**Version 3 (from version 2):**

- Section 0: a definition of hardware; a planned entry names what makes it due; renamed rules keep their old IDs
  as aliases; a version line and this changelog.
- T-1: before code drives hardware, at least the path-selected tier runs on the exact tree, covering every module
  on the device path (a repository may require the full gate there); the full gate is still required before merge
  or push. T-2 follows it.
- T-4: a documentation-only change may pass the documentation checks its map names, with DEP-3's exclusions.
- T-5: "every test and check". T-6: each test sets its own HOME. T-7: a check program may link a device interface
  if it refuses device access in check mode, shown by a planted case. T-14: the device's lock (M-1).
- T-19: only a release needs a protected branch; an internal test deploy names its exact commit.
- P-2: a missing pattern list fails the local scan; CI runs the shape scan only and says so.
- S-8: the shutdown path first; a forced kill only after a bounded grace period, the device then out of service
  until a person checks it; a repository may forbid the forced kill.
- Section 6: TS-3, TS-4 and TS-5 renamed DEP-1, DEP-2 and DEP-3.

**Version 4 (from version 3):**

- Added: G-19 (keep it simple: the simplest design for the stated requirement, nothing built without a current
  user, a layer required by an external constraint states it, complexity limits as a shrinking-baseline ratchet in
  the map) and G-20 (small, atomic changes: one concern per change, refactors and mechanical edits apart, a found
  fix in its own commit at least, a size guideline in the map, red-then-green test commits allowed on work branches
  and recorded).

**Version 5 (from version 4):**

- Added: section 10, "Research and evidence", R-1 to R-7 (measure what a decision rests on, with evidence labels
  including "derived"; cite precisely; prefer primary and peer-reviewed sources within L-1; a summary or a report is
  not a reading; record disagreements; fix the test before the
  result; record negative results and corrections). Existing rules on sources and measurement point to it and keep
  their IDs.
- Added: G-21 (documentation is current before every push: every document the change makes stale, updated in the
  same change; a changelog check; named commands and paths checked where a script can see them).
