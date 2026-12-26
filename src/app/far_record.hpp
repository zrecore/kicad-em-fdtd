// The far-field mode "record" (docs/far-field.md): the fields on the far-field box are written in time while
// the run goes on, and the phasors at any frequency are a DFT afterward. One self-contained file,
// fields/ntff_time.f16: the box plan, the samples (half floats with a scale per sample for E and for H) and
// the port histories, so a far field is computed later without rebuilding the grid. Machine byte order
// (little-endian here).
#pragma once
#include <array>
#include <complex>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <functional>
#include <memory>
#include <vector>

#include "app/run_store.hpp"
#include "fdtd/ntff.hpp"
#include "sim/simulation.hpp"

namespace app {

// Steps between samples: the largest multiple of `sampleEvery` whose rate is at least 2.5 times the frequency
// at which the source's Gaussian (sim::bandPulse, 5 % at the edges of the excited band) is 1e-6 of its peak,
// so aliasing is a 1e-6 effect. `slower` multiplies the interval (a test shows that a slow rate fails).
// Throws std::invalid_argument for a band or time step that is not positive, std::runtime_error when
// `sampleEvery` is too coarse for the band.
std::size_t recordInterval(const std::array<double, 2>& excitationHz, double dt, std::size_t sampleEvery,
                           std::size_t slower = 1);

// Bytes of a recording of `steps` steps (the port histories of `strips` strips included).
std::uint64_t recordBytes(std::size_t channels, std::size_t steps, std::size_t interval, std::size_t strips);

// Streams samples to `file` while a run goes on. A recording that is not finished is deleted.
class FarRecorder {
public:
  // `interval` in steps (recordInterval). Creates the folder and the file; throws if it cannot.
  FarRecorder(std::filesystem::path file, fdtd::NtffPlan plan, std::size_t interval);
  ~FarRecorder(); // deletes the file unless finish() was called
  // not copyable: two owners of one file would both delete it
  FarRecorder(const FarRecorder&) = delete;
  FarRecorder& operator=(const FarRecorder&) = delete;
  // Call after every advance with the step count; takes a sample when it is a multiple of the interval.
  void sample(sim::Engine& e, std::size_t stepsDone);
  void finish(const sim::RunResult& r, double impedanceOhm); // the port histories and the footer
  std::size_t samples() const { return samples_; }           // taken so far

private:
  std::filesystem::path file_;
  std::ofstream out_;
  fdtd::NtffPlan plan_;
  std::size_t interval_, samples_ = 0;
  bool finished_ = false;
  // scratch for one sample, kept so a run does not allocate once per sample
  std::vector<float> values_;
  std::vector<std::uint16_t> halves_;
};

// A finished recording. Throws std::runtime_error for a missing, foreign, unfinished or truncated file.
class FarRecording {
public:
  // Opens and checks the file; the samples stay on disk.
  explicit FarRecording(const std::filesystem::path& file);
  // How many samples the file holds; a run of 10 ns has about 100 to 300.
  std::size_t samples() const { return samples_; }
  // The surface the fields were taken on, as it was during the run.
  const fdtd::NtffPlan& plan() const { return plan_; }
  const sim::RunResult& run() const { return run_; } // S11, port histories and time step
  // The phasors of every channel: result[k * channels + c].
  std::vector<std::complex<double>> phasors(const std::vector<double>& hz) const;
  // Pattern, directivity, gain and efficiency at `hz` on an nTheta x nPhi grid.
  std::vector<FarResult> farField(const std::vector<double>& hz, int nTheta = 36, int nPhi = 72) const;

private:
  std::filesystem::path file_;
  fdtd::NtffPlan plan_;
  sim::RunResult run_;
  double impedance_ = 50;
  std::size_t interval_ = 0, samples_ = 0;
  std::uint64_t dataAt_ = 0;
};

// The DFT of samples[n][c], taken after step (n + 1) * interval: E at that step's time, H half a step earlier
// (fdtd::PhasorBank, the reference). The recording's own transform, without the file's rounding.
std::vector<std::complex<double>> recordDft(const std::vector<fdtd::PhasorChannel>& channels,
                                            const std::vector<std::vector<float>>& samples, double dt,
                                            std::size_t interval, const std::vector<double>& hz);

// The far-field figures from phasors[k * channels + c] and the run's port histories: shared by the
// accumulated and the recorded far field.
std::vector<FarResult>
farFigures(const fdtd::NtffPlan& plan,
           const std::function<std::complex<double>(std::size_t, std::uint32_t)>& phasor,
           const sim::RunResult& r, double impedanceOhm, const std::vector<double>& hz, int nTheta, int nPhi);

} // namespace app
