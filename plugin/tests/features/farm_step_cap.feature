Feature: A run that cannot end by itself is not sent
  The solver ends a run once it is past the pulse and the port voltage has stayed under the decay level for a
  span of three periods of the slowest signal (src/sim/simulation.cpp, sim/ring_down.hpp). No run can end
  before max(pulse, span), whatever it does. When that floor is over max_steps the run is cut short with S11
  incomplete (docs/lessons.md 36: three such runs held the farm six hours), so submit refuses it, from its own
  dry run. The dry run's step estimate is not the test: it adds a guessed ring-down and runs 2.7 times high on
  real coupon runs, so an estimate at the cap does not mean a run cannot end.

  Scenario: A sweep from 0.05 GHz is not sent: its stop rule alone needs one and a half times the step limit
    Given a local solver whose dry run sweeps from 0.05 GHz with a 0.04 ps time step
    When the job is submitted
    Then nothing is sent and submit fails
    And the reason says the run cannot end by itself and names the floor, the slowest frequency, max_steps and lesson 36

  Scenario: An estimate at the step limit whose floor fits is sent
    Given a local solver whose dry run sweeps from 0.5 GHz with a 0.0397 ps time step and estimates 1000000 steps
    When the job is submitted
    Then the job is sent

  Scenario: A submitter who sets max_steps chooses where the run stops
    Given a local solver whose dry run sweeps from 0.05 GHz with a 0.04 ps time step
    When the job is submitted with max_steps 1000000 set
    Then the job is sent
