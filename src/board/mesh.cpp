#include "board/mesh.hpp"

#include <algorithm>
#include <cmath>
#include <stdexcept>
#include <string>

namespace board {

namespace {

// A cell may be this much larger than asked before the hard limit acts: the size field is sampled at a
// quarter of the finest cell, so a cell that was made to fit exactly can come out a rounding over.
constexpr double kHardLimitTolerance = 1e-3;

// The size field a line of cells was made from: sample i holds the size from lo + i ds to lo + (i + 1) ds.
class SizeField {
public:
  // Keeps a reference to `size` (one value per sample of length ds, metres), which must outlive it.
  SizeField(double lo, double ds, const std::vector<double>& size) : lo_(lo), ds_(ds), size_(size) {
    sum_.reserve(size.size() + 1);
    sum_.push_back(0);
    for (double s : size)
      sum_.push_back(sum_.back() + ds / s);
  }
  // How many cells of the asked size fit between lo and x (the integral of dx / size; increases with x).
  double cellsTo(double x) const {
    const std::size_t i = sampleOf(x);
    return sum_[i] + (x - lo_ - static_cast<double>(i) * ds_) / size_[i];
  }
  // The inverse of cellsTo.
  double at(double cells) const {
    const auto above = std::ranges::upper_bound(sum_, cells);
    const std::size_t i = std::min(
        size_.size() - 1, static_cast<std::size_t>(std::max<std::ptrdiff_t>(1, above - sum_.begin()) - 1));
    return lo_ + static_cast<double>(i) * ds_ + (cells - sum_[i]) * size_[i];
  }

private:
  // The sample that holds x; positions outside the line belong to the first or the last one.
  std::size_t sampleOf(double x) const {
    return std::min(size_.size() - 1, static_cast<std::size_t>(std::max(0.0, (x - lo_) / ds_)));
  }
  double lo_, ds_;
  const std::vector<double>& size_;
  std::vector<double> sum_; // cells up to the start of each sample
};

// Whether the cell from a to b is larger than asked: by the size field (which also holds where the cells grow
// away from a box), or by the box its middle lies in (a cell across a box's border is not excused).
bool oversize(double a, double b, const SizeField& field, double hMax, const std::vector<Refinement>& fine) {
  double limit = hMax;
  for (const Refinement& r : fine)
    if (0.5 * (a + b) >= r.lo && 0.5 * (a + b) <= r.hi)
      limit = std::min(limit, r.cell);
  return b - a > (1 + kHardLimitTolerance) * limit ||
         field.cellsTo(b) - field.cellsTo(a) > 1 + kHardLimitTolerance;
}

// Lays the free lines of every stretch between two kept ones again, if a cell of it is larger than asked: at
// equal parts of the size field, with as few cells as it takes. `keep` marks the lines that stay (snapped
// ones and those that lay on a target already); the two ends always stay.
std::vector<double> limitCells(const std::vector<double>& edges, const std::vector<bool>& keep,
                               const SizeField& field, double hMax, const std::vector<Refinement>& fine) {
  std::vector<double> out{edges.front()};
  for (std::size_t first = 0; first + 1 < edges.size();) {
    std::size_t last = first + 1;
    while (last + 1 < edges.size() && !keep[last])
      ++last;
    bool over = false;
    for (std::size_t e = first; e < last; ++e)
      over = over || oversize(edges[e], edges[e + 1], field, hMax, fine);
    if (!over) {
      out.insert(out.end(), edges.begin() + static_cast<long>(first) + 1,
                 edges.begin() + static_cast<long>(last) + 1);
    } else {
      const double a = edges[first], b = edges[last], from = field.cellsTo(a), all = field.cellsTo(b) - from;
      std::vector<double> laid;
      for (std::size_t n = static_cast<std::size_t>(std::max(1.0, std::ceil(all - kHardLimitTolerance)));
           over; ++n) {
        laid.assign(1, a);
        for (std::size_t k = 1; k < n; ++k)
          laid.push_back(field.at(from + all * static_cast<double>(k) / static_cast<double>(n)));
        laid.push_back(b);
        over = false;
        for (std::size_t e = 1; e < laid.size(); ++e)
          over = over || oversize(laid[e - 1], laid[e], field, hMax, fine);
      }
      out.insert(out.end(), laid.begin() + 1, laid.end());
    }
    first = last;
  }
  return out;
}

// Appends to `out` each distinct target of `targets` (sorted; positions within kOnLineM are one) that has no
// line of `edges` (sorted) within kOnLineM, with the reason the snap loop recorded for it in `passed`; one it
// recorded none for lay on a line that a later snap's taper moved off (Displaced). Metres.
void reportUnsnapped(const std::vector<double>& edges, const std::vector<double>& targets,
                     const std::vector<SnapDrop>& passed, std::vector<SnapDrop>& out) {
  for (std::size_t t = 0; t < targets.size(); ++t) {
    const double target = targets[t];
    if (t > 0 && std::abs(target - targets[t - 1]) < kOnLineM)
      continue;
    const auto above = std::ranges::lower_bound(edges, target);
    double nearest = above == edges.end() ? edges.back() : *above;
    if (above != edges.begin() && std::abs(*(above - 1) - target) < std::abs(nearest - target))
      nearest = *(above - 1);
    if (std::abs(nearest - target) < kOnLineM)
      continue;
    const auto why = std::ranges::find_if(
        passed, [&](const SnapDrop& d) { return std::abs(d.target - target) < kOnLineM; });
    if (why != passed.end())
      out.push_back(*why);
    else
      out.push_back({.target = target, .reason = SnapDropReason::Displaced, .nearest = nearest});
  }
}

} // namespace

std::vector<double> gradedEdges(double lo, double hi, double hMax, const std::vector<Refinement>& fine,
                                double ratio, const std::vector<double>& snap, bool hardLimit,
                                std::size_t maxLines, std::vector<SnapDrop>* dropped) {
  if (!std::isfinite(lo) || !std::isfinite(hi) || !(hi > lo) || !std::isfinite(hMax) || !(hMax > 0) ||
      !(ratio > 1))
    throw std::invalid_argument("gradedEdges: need finite lo < hi, hMax > 0, ratio > 1");
  double hMin = hMax;
  for (const Refinement& r : fine) {
    // a cell of 0 divided by zero below and a negative one never advanced (out/resource-audit-20261228, 1.2)
    if (!std::isfinite(r.cell) || !(r.cell > 0) || !std::isfinite(r.lo) || !std::isfinite(r.hi))
      throw std::invalid_argument("gradedEdges: a refinement needs a finite span and a cell above 0");
    hMin = std::min(hMin, r.cell);
  }
  // Size field on a sampling finer than the finest cell: the requested size, then limited so that it can grow
  // by at most (ratio - 1) per unit length from any finer place (two sweeps of a distance transform).
  const double ds = hMin / 4;
  const double samples = std::ceil((hi - lo) / ds) + 1; // in doubles: the size_t cast below must not wrap
  auto mm = [](double v) { return std::to_string(v * 1e3); };
  // No cell is larger than hMax but the last (a sliver merged into it reaches 1.5 hMax), so a mesh has at
  // least (hi - lo) / hMax + 0.5 lines: one of more than maxLines coarse cells can never fit, and one that
  // ends with exactly maxLines lines after the merge is not refused here (the post-checks below count the
  // real lines).
  if (maxLines > 0 && (hi - lo) / hMax > static_cast<double>(maxLines))
    throw MeshLimit("the mesh needs more than " + std::to_string(maxLines) + " lines over " + mm(hi - lo) +
                    " mm even at its coarse cell of " + mm(hMax) + " mm (max_lines_per_axis)");
  if (maxLines > 0 && samples > static_cast<double>(kSizeSamplesPerLine * maxLines))
    throw MeshLimit("a cell of " + mm(hMin) + " mm is too fine for a mesh " + mm(hi - lo) +
                    " mm long: it would need more than " + std::to_string(maxLines) +
                    " lines (max_lines_per_axis); use a larger cell or a smaller region");
  const auto n = static_cast<std::size_t>(samples);
  std::vector<double> size(n, hMax);
  for (const Refinement& r : fine)
    for (std::size_t i = 0; i < n; ++i) {
      const double x = lo + static_cast<double>(i) * ds;
      if (x >= r.lo && x <= r.hi)
        size[i] = std::min(size[i], r.cell);
    }
  const double growth =
      0.6 * (ratio - 1) * ds; // margin: a cell spans h, not a point, so the realised ratio is higher
  for (std::size_t i = 1; i < n; ++i)
    size[i] = std::min(size[i], size[i - 1] + growth);
  for (std::size_t i = n - 1; i-- > 0;)
    size[i] = std::min(size[i], size[i + 1] + growth);

  auto sizeAt = [&](double x) {
    return size[std::min(n - 1, static_cast<std::size_t>(std::max(0.0, (x - lo) / ds)))];
  };
  std::vector<double> edges{lo};
  auto tooMany = [&](std::size_t lines) {
    return MeshLimit("the mesh needs more than " + std::to_string(maxLines) + " lines over " + mm(hi - lo) +
                     " mm (" + std::to_string(lines) + " laid; cells down to " + mm(hMin) +
                     " mm; max_lines_per_axis): use larger cells or smaller refinement boxes");
  };
  while (edges.back() < hi) {
    const double x = edges.back();
    double h = sizeAt(x);
    h = std::min(h, sizeAt(x + h)); // look ahead so a step never jumps over a refinement
    edges.push_back(x + h);
    if (maxLines > 0 && edges.size() > maxLines + 1) // + 1: the sliver dropped below may bring it back
      throw tooMany(edges.size());
  }
  // Land exactly on hi: drop a sliver, then stretch the final cells.
  if (edges.size() >= 3 && hi - edges[edges.size() - 2] < 0.5 * (edges.back() - edges[edges.size() - 2]))
    edges.pop_back();
  edges.back() = hi;
  if (edges.size() >= 2 && edges.back() <= edges[edges.size() - 2]) {
    edges.pop_back();
    edges.back() = hi;
  }
  // Snap: move the nearest edge onto each requested position, tapering the shift over neighbouring cells.
  const std::vector<double> original = edges;
  std::vector<bool> fixed(edges.size(), false);
  std::vector<double> targets = snap;
  std::sort(targets.begin(), targets.end());
  // Why each target was passed over, for `dropped` (written only, so the lines are the same without it); the
  // final grid decides which are reported, below.
  std::vector<SnapDrop> passed;
  auto passOver = [&](const SnapDrop& d) {
    if (dropped && (passed.empty() || !(std::abs(passed.back().target - d.target) < kOnLineM)))
      passed.push_back(d);
  };
  for (double target : targets) {
    if (!(target > lo && target < hi) || edges.size() < 5) {
      if (!(target >= lo && target <= hi)) // at lo or hi a target is on the end line
        passOver({.target = target, .reason = SnapDropReason::Outside});
      else if (target != lo && target != hi)
        passOver({.target = target, .reason = SnapDropReason::TooFewLines});
      continue;
    }
    // the nearest edge that no earlier target has claimed (two targets a cell apart need two edges)
    std::size_t i = 0;
    for (std::size_t e = 1; e + 1 < edges.size(); ++e)
      if (!fixed[e] && (i == 0 || std::abs(edges[e] - target) < std::abs(edges[i] - target)))
        i = e;
    if (i == 0)
      passOver({.target = target, .reason = SnapDropReason::NoFreeLine});
    if (i == 0 || std::abs(edges[i] - target) < 1e-15)
      continue;
    {
      bool taken = false; // an already fixed edge sits on this target: nothing to do
      for (std::size_t e = 1; e + 1 < edges.size(); ++e)
        taken = taken || (fixed[e] && std::abs(edges[e] - target) < 1e-12);
      if (taken)
        continue;
    }
    const double shift = target - edges[i];
    constexpr std::size_t kTaper = 3;
    std::vector<double> trial = edges;
    std::size_t reachOf[2] = {0, 0}; // per side (below, above), for the report
    for (int dir : {-1, 1}) {
      std::size_t reach =
          0; // how many neighbouring edges on this side can move before a fixed edge or the end
      while (reach < kTaper) {
        const long next = static_cast<long>(i) + dir * static_cast<long>(reach + 1);
        if (next <= 0 || next >= static_cast<long>(edges.size()) - 1 || fixed[static_cast<std::size_t>(next)])
          break;
        ++reach;
      }
      reachOf[dir > 0 ? 1 : 0] = reach;
      for (std::size_t d = 1; d <= reach; ++d)
        trial[static_cast<std::size_t>(static_cast<long>(i) + dir * static_cast<long>(d))] +=
            shift * (1.0 - static_cast<double>(d) / static_cast<double>(reach + 1));
    }
    trial[i] = target;
    std::size_t squeezed = 0; // the first cell (by its upper line) the move leaves under the 60 % rule
    for (std::size_t e = 1; e < trial.size() && squeezed == 0; ++e)
      if (!(trial[e] - trial[e - 1] >= kSnapMinShrink * (original[e] - original[e - 1])))
        squeezed = e;
    if (squeezed != 0) { // a neighbouring snap or the end is too close; leave this one unsnapped
      if (dropped) {
        // the line that held the taper back on the squeezed cell's side: one past the lines that moved
        const bool above = squeezed > i;
        const std::size_t reach = reachOf[above ? 1 : 0];
        const std::size_t stop = above ? i + reach + 1 : i - reach - 1;
        passOver({.target = target,
                  .reason = SnapDropReason::Squeeze,
                  .nearest = edges[i],
                  .cellLo = original[squeezed - 1],
                  .cellHi = original[squeezed],
                  .shrink =
                      (trial[squeezed] - trial[squeezed - 1]) / (original[squeezed] - original[squeezed - 1]),
                  .limit = stop == 0 || stop + 1 == edges.size() ? SnapLimit::DomainEnd
                           : fixed[stop]                         ? SnapLimit::SnappedLine
                                                                 : SnapLimit::Taper,
                  .limitAt = edges[stop]});
      }
      continue;
    }
    edges = std::move(trial);
    fixed[i] = true;
  }
  if (maxLines > 0 && edges.size() > maxLines)
    throw tooMany(edges.size());
  if (hardLimit) {
    // The lines that stay: those on a target. `fixed` does not do: a line that lay on one was never moved.
    std::vector<bool> keep(edges.size(), false);
    for (std::size_t e = 1; e + 1 < edges.size(); ++e)
      for (double target : targets)
        if (std::abs(edges[e] - target) < kOnLineM)
          keep[e] = true;
    edges = limitCells(edges, keep, SizeField(lo, ds, size), hMax, fine);
    if (maxLines > 0 && edges.size() > maxLines)
      throw tooMany(edges.size());
  }
  if (dropped)
    reportUnsnapped(edges, targets, passed, *dropped);
  return edges;
}

std::vector<double> spliceFixedLines(const std::vector<double>& edges, const std::vector<double>& lines) {
  if (lines.size() < 2 || edges.size() < 2)
    throw std::invalid_argument("spliceFixedLines: need at least two fixed lines and a line to put them in");
  for (std::size_t i = 1; i < lines.size(); ++i)
    if (!(lines[i] > lines[i - 1]))
      throw std::invalid_argument("spliceFixedLines: fixed lines must increase strictly");
  if (!(lines.front() > edges.front() && lines.back() < edges.back()))
    throw std::invalid_argument("spliceFixedLines: fixed lines must lie strictly inside the line");
  // Half an end spacing on each side: a graded line closer than that to the fixed span would leave a sliver
  // (the smallest cell sets the time step); one farther out stays where the grading put it.
  const double lo = lines.front() - 0.5 * (lines[1] - lines[0]);
  const double hi = lines.back() + 0.5 * (lines.back() - lines[lines.size() - 2]);
  std::vector<double> out;
  out.reserve(edges.size() + lines.size());
  for (double e : edges)
    if (e <= lo || e == edges.front())
      out.push_back(e);
  out.insert(out.end(), lines.begin(), lines.end());
  for (double e : edges)
    if (e >= hi || e == edges.back())
      if (e > out.back())
        out.push_back(e);
  return out;
}

} // namespace board
