#include "app/disk_space.hpp"

#include <algorithm>
#include <cstdio>
#include <limits>
#include <system_error>

#include "app/port_record.hpp"

#ifndef _WIN32
#include <sys/stat.h>
#endif

namespace fs = std::filesystem;

namespace app {
namespace {

// The nearest folder of `path` that exists (itself, or a parent), so a folder not made yet is asked about on
// the volume it will be made on; the current folder for a relative path with no existing part.
fs::path nearestExisting(const fs::path& path) {
  std::error_code ec;
  fs::path p = fs::absolute(path, ec);
  if (ec)
    p = path;
  while (!p.empty()) {
    if (fs::exists(p, ec))
      return p;
    if (p == p.parent_path())
      break;
    p = p.parent_path();
  }
  return fs::current_path(ec);
}

// A size for a message: "1.2 GB" from 1 GB up, else "35 MB" (decimal units, as the run's other lines).
std::string sizeText(std::uint64_t bytes) {
  char buf[48];
  const double b = static_cast<double>(bytes);
  if (b >= 1e9)
    std::snprintf(buf, sizeof buf, "%.1f GB", b * 1e-9);
  else
    std::snprintf(buf, sizeof buf, "%.0f MB", b * 1e-6);
  return buf;
}

// Appends "NAME SIZE" to `parts` (joined with " + ") when `bytes` is not 0.
void addPart(std::string& parts, const std::string& name, std::uint64_t bytes) {
  if (bytes == 0)
    return;
  parts += (parts.empty() ? "" : " + ") + name + " " + sizeText(bytes);
}

} // namespace

std::optional<std::uint64_t> freeBytes(const fs::path& path) {
  std::error_code ec;
  const fs::space_info s = fs::space(nearestExisting(path), ec);
  if (ec ||
      s.available == std::numeric_limits<std::uintmax_t>::max()) // what space() reports when it cannot tell
    return std::nullopt;
  return static_cast<std::uint64_t>(s.available);
}

bool sameVolume(const fs::path& a, const fs::path& b) {
  const fs::path pa = nearestExisting(a), pb = nearestExisting(b);
#ifdef _WIN32
  std::error_code ec;
  const fs::path ca = fs::weakly_canonical(pa, ec), cb = fs::weakly_canonical(pb, ec);
  return !ec && !ca.root_name().empty() && ca.root_name() == cb.root_name();
#else
  struct stat sa{}, sb{};
  return ::stat(pa.c_str(), &sa) == 0 && ::stat(pb.c_str(), &sb) == 0 && sa.st_dev == sb.st_dev;
#endif
}

std::uint64_t checkpointFileBytes(const Estimate& e, bool gpu, std::size_t steps, std::size_t strips) {
  const double state = gpu ? e.hostCheckpointGpuBytes : e.hostCheckpointCpuBytes;
  return static_cast<std::uint64_t>(std::max(0.0, state)) + portRecordDataBytes(steps, strips);
}

std::uint64_t existingCheckpointBytes(const fs::path& dir) {
  std::uint64_t n = 0;
  for (const char* name : {"ckpt.a", "ckpt.b", "ckpt.tmp"}) {
    std::error_code ec;
    const std::uintmax_t size = fs::file_size(dir / name, ec);
    if (!ec)
      n += static_cast<std::uint64_t>(size);
  }
  return n;
}

DiskPlan diskPlanFor(const Settings& settings, const Prepared& prepared, const Estimate& estimate, bool gpu,
                     const fs::path& resultsFolder, const fs::path& checkpointFolder,
                     std::uint64_t fieldBytes) {
  // the driven port's strips: the port record and the checkpoint's histories hold one column each
  const std::size_t strips = prepared.model.ports.empty() ? 0 : prepared.model.ports.front().parallel;
  DiskPlan plan;
  plan.resultsFolder = resultsFolder;
  plan.checkpointFolder = checkpointFolder;
  plan.fieldBytes = fieldBytes;
  if (settings.text("port_record") == "on")
    plan.portRecordBytes = portRecordDataBytes(estimate.steps, strips);
  plan.checkpointStateBytesCpu = checkpointFileBytes(estimate, false, estimate.steps, strips);
  plan.checkpointStateBytesGpu = checkpointFileBytes(estimate, true, estimate.steps, strips);
  plan.checkpointStateBytes = gpu ? plan.checkpointStateBytesGpu : plan.checkpointStateBytesCpu;
  if (!checkpointFolder.empty())
    plan.existingCheckpointBytes = existingCheckpointBytes(checkpointFolder);
  plan.marginBytes = static_cast<std::uint64_t>(settings.number("disk_free_margin_mb") * 1e6);
  return plan;
}

std::vector<DiskNeed> diskNeeds(const DiskPlan& plan, const FreeBytesFn& free) {
  DiskNeed results;
  results.folder = plan.resultsFolder;
  results.needBytes = plan.fieldBytes + plan.portRecordBytes + plan.marginBytes;
  addPart(results.parts, "field data", plan.fieldBytes);
  addPart(results.parts, "port record", plan.portRecordBytes);
  std::vector<DiskNeed> out;
  if (!plan.checkpointFolder.empty()) {
    const std::uint64_t peak = 3 * plan.checkpointStateBytes;
    const std::uint64_t checkpoints =
        peak > plan.existingCheckpointBytes ? peak - plan.existingCheckpointBytes : 0;
    // Never the word "checkpoint" in these lines: the farm worker reads a resumed job that fails with it in
    // its last three lines as a refused checkpoint, and the scheduler discards the checkpoint and starts at
    // step 0 (plugin/src/emfdtd_plugin/farm/worker.py, CHECKPOINT_REFUSED; tests/cpu/disk_space_test.cpp).
    const std::string what =
        "saved run state 3 x " + sizeText(plan.checkpointStateBytes) +
        (plan.existingCheckpointBytes ? " less " + sizeText(plan.existingCheckpointBytes) + " already there"
                                      : std::string());
    if (sameVolume(plan.resultsFolder, plan.checkpointFolder)) {
      results.needBytes += checkpoints;
      results.parts += (results.parts.empty() ? "" : " + ") + what;
    } else {
      DiskNeed ck;
      ck.folder = plan.checkpointFolder;
      ck.needBytes = checkpoints + plan.marginBytes;
      ck.parts = what + " + margin " + sizeText(plan.marginBytes);
      ck.freeBytes = free(ck.folder);
      out.push_back(std::move(ck));
    }
  }
  addPart(results.parts, "margin", plan.marginBytes);
  results.freeBytes = free(results.folder);
  out.insert(out.begin(), std::move(results));
  return out;
}

std::string diskRefusal(const std::vector<DiskNeed>& needs) {
  std::string text;
  for (const DiskNeed& n : needs)
    if (n.freeBytes && *n.freeBytes < n.needBytes) // as DiskNeed::fits, spelled out for the optional
      text += (text.empty() ? "" : "; ") + n.folder.string() + " has " + sizeText(*n.freeBytes) +
              " free and the run needs about " + sizeText(n.needBytes) + " there (" + n.parts + ")";
  if (text.empty())
    return text;
  return "not enough free disk space: " + text +
         ". Free some space, lower disk_free_margin_mb, or run anyway with --set disk_space_check=off (the "
         "figures are estimates)";
}

std::vector<std::string> diskRefusedMarkers(const std::vector<DiskNeed>& needs) {
  std::vector<std::string> out;
  for (const DiskNeed& n : needs)
    if (n.freeBytes && *n.freeBytes < n.needBytes) // the volumes diskRefusal names
      out.push_back("emfdtd disk-refused: need_bytes=" + std::to_string(n.needBytes) +
                    " free_bytes=" + std::to_string(*n.freeBytes));
  return out;
}

DiskRefusal::DiskRefusal(const std::vector<DiskNeed>& needs)
    : std::runtime_error(diskRefusal(needs)), markers_(diskRefusedMarkers(needs)) {}

std::string diskLine(const DiskNeed& n) {
  return "disk: " + (n.freeBytes ? sizeText(*n.freeBytes) : std::string("unknown")) + " free in " +
         n.folder.string() + ", the run needs about " + sizeText(n.needBytes) + " (" +
         (n.parts.empty() ? std::string("nothing") : n.parts) + ")";
}

std::string checkpointSkipLine(const fs::path& dir, std::uint64_t stateBytes, std::uint64_t marginBytes,
                               std::size_t step, const FreeBytesFn& free) {
  const std::optional<std::uint64_t> have = free(dir);
  if (!have || *have >= stateBytes + marginBytes)
    return {};
  // no "checkpoint" here either (see diskNeeds): a resumed job that fails soon after must not be read as
  // refused
  return "saved run state: skipped at step " + std::to_string(step) + ": it needs about " +
         sizeText(stateBytes) + " and " + dir.string() + " has " + sizeText(*have) +
         " free (disk_free_margin_mb keeps " + sizeText(marginBytes) +
         " free); the run goes on, and a crash now would lose the steps since the last save";
}

void fillDiskFacts(clijson::RunFacts& facts, const DiskPlan& plan, const std::vector<DiskNeed>& needs,
                   const std::string& check) {
  facts.disk.clear();
  for (const DiskNeed& n : needs)
    facts.disk.push_back({n.folder.string(), n.freeBytes, n.needBytes, n.fits()});
  facts.diskMarginBytes = plan.marginBytes;
  facts.diskFieldBytes = plan.fieldBytes;
  facts.diskPortRecordBytes = plan.portRecordBytes;
  facts.checkpointStateBytes = plan.checkpointStateBytes;
  facts.checkpointStateBytesCpu = plan.checkpointStateBytesCpu;
  facts.checkpointStateBytesGpu = plan.checkpointStateBytesGpu;
  facts.diskCheck = check;
}

} // namespace app
