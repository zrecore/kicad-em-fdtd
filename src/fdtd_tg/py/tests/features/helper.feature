Feature: The TinyGPU helper runs the FDTD step for emfdtd over its protocol pipes
  The helper (src/fdtd_tg/py/tinygpu_helper) keeps one run's buffers on a device and runs the step's kernels in
  the Vulkan back end's order. The reference device (the kernels' C++ build) needs no GPU; the same scenarios run
  on an eGPU when one is attached (marker tinygpu), and the two must agree bit for bit.

  Scenario: A run answers HELLO, takes its buffers and returns them unchanged before any step
    Given a helper on the reference device
    And a synthetic run with a 2-layer CPML and two ports, initialized with random fields
    When the six fields are read back
    Then they equal the fields that were sent, bit for bit
    And HELLO names the reference backend

  Scenario: Ten steps in one submission equal ten submissions of one step
    Given two helpers on the reference device with the same synthetic run
    When one runs 10 steps in one STEP and the other 10 STEPs of 1 step
    Then the fields of both are identical bit for bit
    And the driven port's logged E rows and its inductor state are identical

  Scenario: The fields change, the passive port logs, and the counter counts the steps
    Given a helper on the reference device
    And a synthetic run with a 2-layer CPML and two ports, initialized with random fields
    When it runs 5 steps in one STEP
    Then every field component differs from what was sent
    And the port words' counter reads 5

  Scenario: A queued phasor sample counts the same as one taken at once
    Given two helpers on the reference device with the same synthetic run and a phasor list of 20 channels at 3 frequencies
    When one queues a sample and then steps, and the other takes the sample, reads the phasors, then steps
    Then both lists' phasors are identical bit for bit after a second sample each

  Scenario: A checkpoint restored and continued equals the run that never stopped
    Given a helper on the reference device
    And a synthetic run with a 2-layer CPML and two ports, initialized with random fields
    When it runs 5 steps, saves, runs 5 more, restores the save and runs the same 5 again
    Then the fields and port words after both continuations are identical bit for bit

  Scenario: A wideband run's checkpoint carries its pole state and continues as the run that never stopped
    Given a helper on the reference device
    And a synthetic wideband run with 2 poles in a box, initialized with random fields
    When it runs 5 steps, saves, runs 5 more, restores the save and runs the same 5 again
    Then the fields and port words after both continuations are identical bit for bit
    And the save holds the six fields, psi, the pole state and the port words, in that order

  Scenario: The pole terms act: a wideband run's fields differ from the same run without its poles
    Given two helpers on the reference device, one with the synthetic wideband run and one without its poles
    When both run 20 steps in one STEP
    Then every E component differs between the two and every H component too

  Scenario: Requests that do not fit the run are refused with a reason and the helper stays up
    Given a helper on the reference device
    When it is asked to step before INIT
    Then the reply is an error saying INIT comes first
    And after INIT, a STEP of 65 steps is refused as more than a submission holds
    And a STEP with the wrong number of port words is refused naming the expected size
    And a phasor list with a channel outside the grid is refused

  @tinygpu
  Scenario: The eGPU computes what the reference computes, bit for bit
    Given a helper on the eGPU and one on the reference device with the same synthetic run and a phasor list
    When both run 3 submissions of 64 steps with a phasor sample before each
    Then the fields, the port words and the phasors are identical bit for bit

  @tinygpu
  Scenario: The eGPU computes what the reference computes for a wideband run, bit for bit
    Given a helper on the eGPU and one on the reference device with the same synthetic wideband run and a phasor list
    When both run 3 submissions of 64 steps with a phasor sample before each
    Then the fields, the port words and the phasors are identical bit for bit

  Scenario: Without setup, a helper for the eGPU refuses at once and never touches a card
    Given a helper for the eGPU started with an empty kernel cache
    When it is sent HELLO
    Then the reply is an error telling to run the TinyGPU setup
    And the helper has exited within 10 seconds

  @tinygpu
  Scenario: A helper on the eGPU starts no compiler and no process but its watcher
    Given a helper on the eGPU with the synthetic run
    When it runs one submission of 64 steps
    Then the helper's only child is its watcher (tinygrad's Docker compile server is never started)
