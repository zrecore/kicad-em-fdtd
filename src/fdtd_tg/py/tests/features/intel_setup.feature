Feature: The Intel Mac setup script checks and records, refuses when it should, and never installs or changes anything for the user

  scripts/tinygpu/intel-setup.sh (docs/tinygpu.md, "Intel Mac (experimental)") runs here against stand-ins for
  uname, sysctl, csrutil, codesign, systemextensionsctl, ioreg and system_profiler that record every call; the
  driver source, patches and manifest are small synthetic ones, except in the first scenario, which checks the
  repository's own patches against its own provenance.json. No card, no driver, no install.

  Scenario: The repository's patches match provenance.json and their README
    Given the repository's scripts/tinygpu/intel folder
    Then every patch's SHA-256 is the one in provenance.json and in the patches README
    And provenance.json has no placeholder and names tinygrad v0.14.0 6f87158d and PR 17776 4ccc1000
    And the patches folder holds tinygrad's MIT license notice

  Scenario: Without --i-accept-the-risks it prints the warning and stops before checking anything
    Given an Intel Mac with SIP disabled
    When the user runs "check" without --i-accept-the-risks
    Then it exits 2 with the warning, naming "SIP" and "a machine you can afford to lose data on"
    And no stand-in was called

  Scenario: The warning says the path is independent of tinygrad and where problems go
    Given an Intel Mac with SIP disabled
    When the user runs "check" without --i-accept-the-risks
    Then it exits 2 with the warning, naming "not affiliated with or supported by tinygrad" and "not to tinygrad"
    And no stand-in was called

  Scenario: It refuses on Apple silicon, natively and under Rosetta
    Given an Apple silicon Mac
    When the user runs "check" with --i-accept-the-risks
    Then it exits 4 saying "not an Intel Mac"
    Given an Apple silicon Mac whose shell runs under Rosetta
    When the user runs "check" with --i-accept-the-risks
    Then it exits 4 saying "Apple silicon"

  Scenario: It refuses while SIP is on and only reads SIP's state
    Given an Intel Mac with SIP enabled
    When the user runs "check" with --i-accept-the-risks
    Then it exits 4 saying "csrutil disable"
    And csrutil was only asked for its status

  Scenario: It refuses while the manifest has a placeholder or a patch does not match it
    Given an Intel Mac with SIP disabled
    And a synthetic driver source, patch and manifest
    And the manifest has a PLACEHOLDER value
    When the user runs "check" with --i-accept-the-risks
    Then it exits 4 saying "PLACEHOLDER"
    Given a synthetic driver source, patch and manifest
    And the patch file was changed after the manifest was written
    When the user runs "check" with --i-accept-the-risks
    Then it exits 4 saying "does not check out"

  Scenario: verify-source checks the source file for file before and after the patches, and builds nothing
    Given an Intel Mac with SIP disabled
    And a synthetic driver source, patch and manifest
    When the user runs "verify-source" with --i-accept-the-risks
    Then it exits 0 and the patched copy holds SOURCE-VERIFIED.json and prints "./install_nosip.sh --build"
    And no build or install command was run
    Given the driver source has one file changed
    When the user runs "verify-source" with --i-accept-the-risks
    Then it exits 4 saying "not tinygrad PR 17776's driver tree"

  Scenario: record-build records the CDHashes of the build installed from the checked source, and only that build
    Given an Intel Mac with SIP disabled
    And a synthetic driver source, patch and manifest
    And verify-source has made the patched copy and the user built and installed it, version 1.0.0/4 enabled
    When the user runs "record-build" with --i-accept-the-risks
    Then it exits 0 and the record holds the installed app's and driver extension's CDHashes
    Given the installed driver extension is not the one built from the checked source
    When the user runs "record-build" with --i-accept-the-risks
    Then it exits 4 saying "not the one built in"
    Given the installed driver extension is the one built, but macOS runs another copy
    When the user runs "record-build" with --i-accept-the-risks
    Then it exits 4 saying "the driver extension macOS keeps at"

  Scenario: The gate before a card run refuses a replaced app, another driver enabled or running, and a missing TinyGPU zip
    Given an Intel Mac with SIP disabled
    And a synthetic driver source, patch and manifest
    And a recorded build that is installed and enabled, with tinygrad's TinyGPU zip cached
    When the user runs "check" with --i-accept-the-risks
    Then it exits 0 saying "will not reinstall the app"
    Given tinygrad's TinyGPU zip is not cached
    When the user runs "check" with --i-accept-the-risks
    Then it exits 3 saying "replaces your build with its signed release app"
    Given tinygrad's TinyGPU zip is cached
    And the installed app is no longer the recorded build
    When the user runs "check" with --i-accept-the-risks
    Then it exits 4 saying "not the build recorded on this Mac"
    Given the installed app is the recorded build but the enabled driver extension is version (1.0.0/3)
    When the user runs "check" with --i-accept-the-risks
    Then it exits 4 saying "not version 1.0.0/4"
    Given the installed app is the recorded build but the enabled driver extension is version (1.0.0/40)
    When the user runs "check" with --i-accept-the-risks
    Then it exits 4 saying "not version 1.0.0/4"
    Given the driver extension macOS runs is not the recorded build
    When the user runs "check" with --i-accept-the-risks
    Then it exits 4 saying "the driver extension macOS keeps at"

  Scenario: configure records the four overrides, guard_card_access on, only for a listed card, without opening it
    Given an Intel Mac with SIP disabled
    And a synthetic driver source, patch and manifest
    And a recorded build that is installed and enabled, with tinygrad's TinyGPU zip cached
    And the Intel Mac's card attached as 746710de28031b37
    When the user runs "configure --card 746710de2803cb02" with --i-accept-the-risks
    Then it exits 4 saying "not listed"
    When the user runs "configure --card 746710de28031b37" with --i-accept-the-risks
    Then it exits 0 and card 746710de28031b37's refuse_warm_open is off and guard_card_access on
    When the user runs "configure --card 746710de28031b37 --refuse-warm-open" with --i-accept-the-risks
    Then it exits 0 and card 746710de28031b37's overrides are guard_card_access, sysmem_flush_page, pcie_link_pin and refuse_warm_open on
    And no command but listings, hashes and the helper was run

  Scenario: The undo steps print without checks, in the order a lost card and a removal need
    When the user runs "undo" without --i-accept-the-risks
    Then it exits 0 printing the removal order, the lost-card power cycle and the UNTESTED undo ending "csrutil enable"
    And no stand-in was called
