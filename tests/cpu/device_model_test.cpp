// The backend-neutral layout of a GPU run (src/fdtd/device_model.hpp): what both GPU back ends upload and how
// they checkpoint, checked without a GPU.
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <stdexcept>
#include <vector>

#include "core/bytes.hpp"
#include "core/units.hpp"
#include "fdtd/device_model.hpp"
#include "fdtd/solver.hpp"

using Catch::Matchers::ContainsSubstring;

namespace {

// A graded 10 x 9 x 8-cell box with two materials, a `pml`-cell CPML (0: none) and two ports: a driven one
// (record) and a passive load. `dispersive`: the second material gets two Debye weights on poles at 1 and 5
// GHz (the wideband dielectric model) and occupies only a block of cells, so the dispersion box is smaller
// than the grid.
fdtd::Solver<float> smallRun(std::size_t pml, bool dispersive = false) {
  std::array<std::vector<double>, 3> edges;
  const std::size_t cells[3] = {10, 9, 8};
  for (std::size_t a = 0; a < 3; ++a) {
    double x = 0;
    edges[a].push_back(x);
    for (std::size_t i = 0; i < cells[a]; ++i)
      edges[a].push_back(x += 1e-3 * (1.0 + 0.1 * static_cast<double>(i)));
  }
  fdtd::Solver<float> s(fdtd::Grid(edges), 0.9);
  std::vector<std::uint8_t> mat(10 * 9 * 8, 0);
  if (dispersive) {
    s.setPoles({1e9, 5e9});
    for (std::size_t k = 2; k < 5; ++k)
      for (std::size_t j = 1; j < 6; ++j)
        for (std::size_t i = 3; i < 8; ++i)
          mat[i + 10 * (j + 9 * k)] = 1;
    s.setMaterials({{1.0, 0.0, false}, {4.2, 0.002, false, {0.05, 0.03, 0, 0}}}, mat);
  } else {
    for (std::size_t c = 0; c < mat.size(); c += 3)
      mat[c] = 1;
    s.setMaterials({{1.0, 0.0, false}, {4.4, 0.02, false}}, mat);
  }
  if (pml)
    s.enableCpml({.cells = pml});
  s.addLumpedPort({3, 2, 1, fdtd::Z, 50.0, [](double t) { return 1e9 * t; }, 0.0, 2e-9});
  fdtd::LumpedPort load{2, 2, 2, fdtd::Y, 75.0, [](double) { return 0.0; }};
  load.record = false;
  s.addLumpedPort(load);
  return s;
}

} // namespace

SCENARIO("The device layout sizes every buffer of a run", "[device_model]") {
  GIVEN("a 10 x 9 x 8-cell run with a 2-cell CPML and two ports") {
    const auto s = smallRun(2);
    WHEN("its layout is taken") {
      const auto l = fdtd_gpu::layoutOf(s);
      THEN("nodes, tables, psi and the ports buffer have the sizes the kernels index") {
        REQUIRE(l.nodes == 11 * 10 * 9);
        REQUIRE(l.nn == std::array<std::size_t, 3>{11, 10, 9});
        REQUIRE(l.pml == 2);
        REQUIRE(l.tableFloats == 3 * ((10 + 11) + (9 + 10) + (8 + 9))); // invCell + invDual, then b/a at both
        REQUIRE(l.psiFloats == 4 * 2 * 2 * (10 * 9 + 11 * 9 + 11 * 10)); // (H + E) * 2 terms * 2*pml layers
        REQUIRE(l.portCount == 2);
        REQUIRE(l.portWords == 4 + 8 * 2 + 2 * 64 * 2);
        AND_THEN("a small grid takes the most steps per submission") {
          REQUIRE(l.stepsPerSubmit == 64);
        }
      }
    }
  }
  GIVEN("the same run without CPML") {
    const auto l = fdtd_gpu::layoutOf(smallRun(0));
    THEN("psi is a single unused float and the tables hold only the spacings") {
      REQUIRE(l.psiFloats == 1);
      REQUIRE(l.tableFloats == (10 + 11) + (9 + 10) + (8 + 9));
    }
  }
}

SCENARIO("Edge materials pack into one word per node through a palette numbered by first appearance",
         "[device_model]") {
  GIVEN("a run with two materials") {
    const auto s = smallRun(0);
    const auto l = fdtd_gpu::layoutOf(s);
    std::vector<std::uint32_t> mat(l.nodes, 0xFFFFFFFFu);
    WHEN("its materials are packed") {
      const auto pal = fdtd_gpu::packMaterials(s, mat);
      THEN("every node's three bytes name the (ca, cb) pair its edges carry, and the palette is small") {
        REQUIRE(pal.size() >= 2);
        REQUIRE(pal.size() <= fdtd_gpu::kMaxPalette);
        for (std::size_t n = 0; n < l.nodes; ++n) {
          REQUIRE((mat[n] >> 24) == 0);
          for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
            const auto& pair = pal[(mat[n] >> (8 * a)) & 0xFFu];
            REQUIRE(pair[0] == s.ca(a)[n]);
            REQUIRE(pair[1] == s.cb(a)[n]);
          }
        }
        AND_THEN("index 0 is the first X edge's pair") {
          REQUIRE(pal[0][0] == s.ca(fdtd::X)[0]);
          REQUIRE(pal[0][1] == s.cb(fdtd::X)[0]);
        }
      }
    }
  }
  GIVEN("a palette builder") {
    fdtd_gpu::PaletteBuilder p;
    WHEN("256 distinct pairs are added") {
      for (int i = 0; i < 256; ++i)
        REQUIRE(p.index(static_cast<float>(i), 1.0f, true) == static_cast<std::uint32_t>(i));
      THEN("a 257th is refused and an unknown pair is an error when not adding") {
        REQUIRE_THROWS_AS(p.index(1000.0f, 1.0f, true), std::runtime_error);
        REQUIRE_THROWS_AS(p.index(2000.0f, 1.0f, false), std::logic_error);
        AND_THEN("a known pair keeps its index") {
          REQUIRE(p.index(7.0f, 1.0f, false) == 7);
        }
      }
    }
  }
}

SCENARIO("The tables hold the spacings then the CPML coefficients, and the step parameters point at them",
         "[device_model]") {
  GIVEN("a run with a 2-cell CPML") {
    const auto s = smallRun(2);
    const auto l = fdtd_gpu::layoutOf(s);
    std::vector<float> tables(l.tableFloats, -1.0f);
    WHEN("the tables are written") {
      const auto p = fdtd_gpu::writeTables(s, l, tables);
      THEN("each offset holds its table exactly and every float is written") {
        const std::uint32_t ic[3] = {p.icx, p.icy, p.icz}, id[3] = {p.idx, p.idy, p.idz};
        for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
          for (std::size_t i = 0; i < s.invCell(a).size(); ++i)
            REQUIRE(tables[ic[a] + i] == s.invCell(a)[i]);
          for (std::size_t i = 0; i < s.invDual(a).size(); ++i)
            REQUIRE(tables[id[a] + i] == s.invDual(a)[i]);
          for (std::size_t i = 0; i < s.cpmlBE(a).size(); ++i) {
            REQUIRE(tables[p.pmlBE[a] + i] == s.cpmlBE(a)[i]);
            REQUIRE(tables[p.pmlAE[a] + i] == s.cpmlAE(a)[i]);
          }
          for (std::size_t i = 0; i < s.cpmlBH(a).size(); ++i) {
            REQUIRE(tables[p.pmlBH[a] + i] == s.cpmlBH(a)[i]);
            REQUIRE(tables[p.pmlAH[a] + i] == s.cpmlAH(a)[i]);
          }
        }
        for (float v : tables)
          REQUIRE(v != -1.0f);
        AND_THEN("the parameters carry the grid, dt/mu0, the CPML depth, the ports and the table capacity") {
          REQUIRE(p.nxn == 11);
          REQUIRE(p.nyn == 10);
          REQUIRE(p.nzn == 9);
          REQUIRE(p.phase == fdtd_gpu::kPhaseH);
          REQUIRE(p.dtOverMu == static_cast<float>(s.dt() / fdtd::units::kMu0));
          REQUIRE(p.pmlCells == 2);
          REQUIRE(p.portCount == 2);
          REQUIRE(p.maxSteps == fdtd_gpu::kMaxStepsPerSubmit);
        }
      }
    }
  }
}

SCENARIO("The port table holds each port's node, component, coupling, inductor gain and 1/area",
         "[device_model]") {
  GIVEN("a run with a driven port with an inductor and a passive load") {
    const auto s = smallRun(0);
    const auto l = fdtd_gpu::layoutOf(s);
    std::vector<float> words(l.portWords, 3.0f);
    WHEN("the port table is written") {
      const auto dl = fdtd_gpu::writePortTable(s, words);
      THEN("the entries match the solver's ports and everything else is zero") {
        const auto& g = s.grid();
        for (std::size_t p = 0; p < 2; ++p) {
          const auto& port = s.ports()[p];
          const float* e = &words[fdtd_gpu::kPortHeader + fdtd_gpu::kPortStride * p];
          std::uint32_t node = 0, comp = 0;
          std::memcpy(&node, &e[fdtd_gpu::kPortNode], 4);
          std::memcpy(&comp, &e[fdtd_gpu::kPortComponent], 4);
          REQUIRE(node == g.nodeIndex(port.i, port.j, port.k));
          REQUIRE(comp == static_cast<std::uint32_t>(port.component));
          REQUIRE(e[fdtd_gpu::kPortCoupling] ==
                  static_cast<float>(1.0 / (port.resistance * s.portArea(port))));
          REQUIRE(e[fdtd_gpu::kPortInvArea] == static_cast<float>(1.0 / s.portArea(port)));
          REQUIRE(e[fdtd_gpu::kPortCurrent] == 0.0f);
          REQUIRE(e[fdtd_gpu::kPortPrevE] == 0.0f);
        }
        REQUIRE(words[fdtd_gpu::kPortHeader + fdtd_gpu::kPortGain] ==
                static_cast<float>(s.dt() * dl[0] / (2 * 2e-9)));
        REQUIRE(words[fdtd_gpu::kPortHeader + fdtd_gpu::kPortStride + fdtd_gpu::kPortGain] == 0.0f); // no L
        for (std::size_t w = fdtd_gpu::kPortHeader + 2 * fdtd_gpu::kPortStride; w < words.size(); ++w)
          REQUIRE(words[w] == 0.0f);
        AND_THEN("the edge lengths are the cell sizes along each port's component") {
          REQUIRE(dl.size() == 2);
          REQUIRE(dl[0] == s.grid().cellSize(fdtd::Z, 1));
          REQUIRE(dl[1] == s.grid().cellSize(fdtd::Y, 2));
        }
      }
    }
  }
}

SCENARIO("A step's dispatch sequence and the elements of each phase", "[device_model]") {
  GIVEN("a run with CPML and ports") {
    const auto s = smallRun(2);
    const auto l = fdtd_gpu::layoutOf(s);
    std::vector<float> tables(l.tableFloats);
    const auto base = fdtd_gpu::writeTables(s, l, tables);
    WHEN("the folded kernel's sequence is made") {
      const auto seq = fdtd_gpu::stepSequence(base, true, l.pml, l.portCount);
      THEN("it is H, E, PORTS, COUNTER over nodes, nodes, ports and one") {
        REQUIRE(seq.size() == 4);
        const std::uint32_t phases[4] = {fdtd_gpu::kPhaseH, fdtd_gpu::kPhaseE, fdtd_gpu::kPhasePorts,
                                         fdtd_gpu::kPhaseCounter};
        const std::uint64_t elements[4] = {l.nodes, l.nodes, 2, 1};
        for (std::size_t i = 0; i < 4; ++i) {
          REQUIRE(seq[i].phase == phases[i]);
          REQUIRE(fdtd_gpu::phaseElements(seq[i], l) == elements[i]);
        }
      }
    }
    WHEN("the two-pass kernel's sequence is made") {
      const auto seq = fdtd_gpu::stepSequence(base, false, l.pml, l.portCount);
      THEN("three CPML phases follow H and E, each over its axis's slab") {
        REQUIRE(seq.size() == 10);
        REQUIRE(seq[1].phase == fdtd_gpu::kPhaseCpmlH + 0);
        REQUIRE(seq[5].phase == fdtd_gpu::kPhaseCpmlE + 0);
        REQUIRE(fdtd_gpu::phaseElements(seq[1], l) == 2ULL * 2 * 10 * 9);  // x: y and z nodes
        REQUIRE(fdtd_gpu::phaseElements(seq[2], l) == 2ULL * 2 * 11 * 9);  // y: x and z nodes
        REQUIRE(fdtd_gpu::phaseElements(seq[3], l) == 2ULL * 2 * 11 * 10); // z: x and y nodes
      }
    }
  }
}

SCENARIO("One submission's port waveform and log", "[device_model]") {
  GIVEN("a run with a driven port and a passive load, 10 steps already done") {
    const auto s = smallRun(0);
    const auto l = fdtd_gpu::layoutOf(s);
    std::vector<float> words(l.portWords, 0.0f);
    words[0] = 7.0f; // a stale counter
    std::vector<std::vector<double>> v(2), vs(2);
    WHEN("the waveform of a 3-step submission is written") {
      fdtd_gpu::writeWaveform(s.ports(), 10, s.dt(), 3, words, vs);
      THEN("the counter is zero and the driven port's source is sampled at the half step; the load gets "
           "none") {
        std::uint32_t ctr = 1;
        std::memcpy(&ctr, &words[0], 4);
        REQUIRE(ctr == 0);
        const float* wave = &words[4 + 8 * 2];
        for (std::uint32_t k = 0; k < 3; ++k) {
          const double t = (10.0 + k + 0.5) * s.dt();
          REQUIRE(wave[k * 2] == static_cast<float>(1e9 * t));
          REQUIRE(vs[0][k] == 1e9 * t);
          REQUIRE(wave[k * 2 + 1] == 0.0f);
        }
        REQUIRE(vs[1].empty());
      }
      AND_WHEN("the device logged E at the driven port for each step") {
        float* log = &words[4 + 8 * 2 + 64 * 2];
        for (std::uint32_t k = 0; k < 3; ++k)
          log[k * 2] = 0.5f * static_cast<float>(k + 1);
        const std::vector<double> dl{2e-3, 1e-3};
        fdtd_gpu::readPortLog(s.ports(), 3, words, dl, v);
        THEN("the history gains E times the edge length per step, and nothing for the load") {
          REQUIRE(v[0] == std::vector<double>{0.5 * 2e-3, 1.0 * 2e-3, 1.5 * 2e-3});
          REQUIRE(v[1].empty());
        }
      }
    }
  }
}

SCENARIO("The GPU state header refuses a checkpoint of another format, grid, port count or CPML depth",
         "[device_model]") {
  GIVEN("a header written for a run with CPML at step 123") {
    const auto l = fdtd_gpu::layoutOf(smallRun(2));
    core::ByteWriter w;
    fdtd_gpu::writeStateHeader(w, l, 123);
    WHEN("it is read back for the same run") {
      core::ByteReader r(w.bytes());
      THEN("the step count comes back") {
        REQUIRE(fdtd_gpu::readStateHeader(r, l) == 123);
      }
    }
    WHEN("it is read for a run without CPML") {
      core::ByteReader r(w.bytes());
      THEN("it is refused for its CPML layers") {
        REQUIRE_THROWS_WITH(fdtd_gpu::readStateHeader(r, fdtd_gpu::layoutOf(smallRun(0))),
                            "the checkpoint was written with another number of CPML layers");
      }
    }
    WHEN("it is read for a run of another size") {
      auto other = l;
      other.nodes += 1;
      core::ByteReader r(w.bytes());
      THEN("it is refused for its grid") {
        REQUIRE_THROWS_WITH(fdtd_gpu::readStateHeader(r, other),
                            "the checkpoint was written for a grid of another size");
      }
    }
  }
  GIVEN("port state and histories written for a driven port and a load") {
    const auto s = smallRun(0);
    const auto l = fdtd_gpu::layoutOf(s);
    std::vector<float> words(l.portWords, 0.0f);
    words[4 + 6] = 0.25f;
    words[4 + 7] = -1.5f;
    const std::vector<std::vector<double>> v{{1, 2, 3}, {}}, vs{{4, 5, 6}, {}};
    core::ByteWriter w;
    fdtd_gpu::writePortState(w, 2, words);
    fdtd_gpu::writeHistories(w, s.ports(), v, vs);
    WHEN("they are read back into empty buffers") {
      core::ByteReader r(w.bytes());
      std::vector<float> back(l.portWords, 0.0f);
      std::vector<std::vector<double>> v2(2), vs2(2);
      fdtd_gpu::readPortState(r, 2, back);
      fdtd_gpu::readHistories(r, s.ports(), 3, v2, vs2);
      THEN("the inductor current, previous E and the driven port's histories return; the load has none") {
        REQUIRE(back[4 + 6] == 0.25f);
        REQUIRE(back[4 + 7] == -1.5f);
        REQUIRE(v2 == v);
        REQUIRE(vs2 == vs);
      }
    }
  }
}

// The wideband dielectric on the GPU (out/dispersion-plan-20261225/PLAN.md, Phase 3): what DeviceModel adds
// for a run with poles, and that a run without them is laid out exactly as before.
SCENARIO("A constant-model run packs and lays out exactly as before the wideband model",
         "[device_model][dispersion]") {
  GIVEN("the two-material run with no poles") {
    const auto s = smallRun(2);
    const auto l = fdtd_gpu::layoutOf(s);
    THEN("it has no dispersion table and no pole state") {
      REQUIRE(l.dispCoefFloats == 0);
      REQUIRE(l.dispStateFloats == 0);
    }
    WHEN("its materials are packed with and without a dispersion output") {
      std::vector<std::uint32_t> a(l.nodes, 0xFFFFFFFFu), b(l.nodes, 0xFFFFFFFFu);
      std::vector<std::array<float, core::kMaxPoles>> d;
      const auto plain = fdtd_gpu::packMaterials(s, a);
      const auto withD = fdtd_gpu::packMaterials(s, b, &d);
      THEN("the words and the (ca, cb) pairs are the same, the top byte is clear and every d is 0") {
        REQUIRE(a == b);
        REQUIRE(plain == withD);
        for (const std::uint32_t w : a)
          REQUIRE((w >> 24) == 0);
        REQUIRE(d.size() == plain.size());
        for (const auto& entry : d)
          for (const float v : entry)
            REQUIRE(v == 0.0f);
      }
    }
  }
}

SCENARIO("A wideband run marks its dispersive edges and gets a dispersion table and a pole state",
         "[device_model][dispersion]") {
  GIVEN("the run with a two-pole block of material") {
    const auto s = smallRun(2, true);
    REQUIRE(s.dispersive());
    const fdtd::NodeBox& box = s.dispersionBox();
    const auto l = fdtd_gpu::layoutOf(s);
    THEN("the layout holds the 1040-float table and 3 components x 2 poles x the box's nodes of state") {
      REQUIRE(l.dispCoefFloats == fdtd_gpu::kDispHeader + core::kMaxPoles * fdtd_gpu::kMaxPalette);
      REQUIRE(l.dispCoefFloats == 1040);
      REQUIRE(l.dispStateFloats == 3 * 2 * box.nodes());
    }
    WHEN("its materials are packed with the dispersion output") {
      std::vector<std::uint32_t> mat(l.nodes, 0xFFFFFFFFu);
      std::vector<std::array<float, core::kMaxPoles>> d;
      const auto pal = fdtd_gpu::packMaterials(s, mat, &d);
      THEN(
          "bit 24 + c is set exactly on the dispersive component-c edges and the palette carries each edge's "
          "(ca, cb) and d_p") {
        const fdtd::Grid& g = s.grid();
        std::size_t marked = 0;
        for (std::size_t k = 0; k < g.nodes(fdtd::Z); ++k)
          for (std::size_t j = 0; j < g.nodes(fdtd::Y); ++j)
            for (std::size_t i = 0; i < g.nodes(fdtd::X); ++i) {
              const std::size_t n = g.nodeIndex(i, j, k);
              for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
                const bool in = box.contains(i, j, k);
                const bool flag = in && s.dispersiveEdges(a)[box.local(i, j, k)] != 0;
                REQUIRE(((mat[n] >> (24 + a)) & 1u) == (flag ? 1u : 0u));
                const std::uint32_t entry = (mat[n] >> (8 * a)) & 0xFFu;
                REQUIRE(pal[entry][0] == s.ca(a)[n]);
                REQUIRE(pal[entry][1] == s.cb(a)[n]);
                for (std::size_t p = 0; p < core::kMaxPoles; ++p)
                  REQUIRE(d[entry][p] == (flag && p < 2 ? s.dispersionD(a, p)[box.local(i, j, k)] : 0.0f));
                marked += flag ? 1 : 0;
              }
              REQUIRE((mat[n] >> 27) == 0);
            }
        REQUIRE(marked > 0);
      }
      AND_WHEN("the dispersion table is written") {
        std::vector<float> coef(l.dispCoefFloats, -1.0f);
        fdtd_gpu::writeDispersion(s, d, coef);
        // A header word read back as the unsigned integer it holds.
        const auto word = [&](std::size_t w) {
          std::uint32_t u;
          std::memcpy(&u, &coef[w], 4);
          return u;
        };
        THEN("the header holds N, the box corner and size, its node count, g_p and c_p, then d_p per entry") {
          REQUIRE(word(0) == 2);
          for (std::size_t a = 0; a < 3; ++a) {
            REQUIRE(word(1 + a) == box.lo[a]);
            REQUIRE(word(4 + a) == box.size[a]);
          }
          REQUIRE(word(7) == box.nodes());
          for (std::size_t p = 0; p < core::kMaxPoles; ++p) {
            REQUIRE(coef[8 + p] == s.dispersionG(p));
            REQUIRE(coef[12 + p] == s.dispersionC(p));
          }
          REQUIRE(coef[8] > 0.0f);
          REQUIRE(coef[10] == 0.0f); // past the pole count
          for (std::size_t e = 0; e < fdtd_gpu::kMaxPalette; ++e)
            for (std::size_t p = 0; p < core::kMaxPoles; ++p)
              REQUIRE(coef[16 + 4 * e + p] == (e < d.size() ? d[e][p] : 0.0f));
        }
      }
    }
    WHEN("its materials are packed without a dispersion output (a back end with no dispersive kernel)") {
      std::vector<std::uint32_t> mat(l.nodes, 0);
      THEN("packing refuses, so no kernel ever runs the marked words without the pole terms") {
        REQUIRE_THROWS_AS(fdtd_gpu::packMaterials(s, mat), std::logic_error);
      }
    }
  }
}

SCENARIO("The GPU state format is version 4, holds the pole state's size and refuses version 3",
         "[device_model][dispersion][checkpoint]") {
  GIVEN("a header written for the wideband run") {
    const auto wide = fdtd_gpu::layoutOf(smallRun(2, true));
    core::ByteWriter w;
    fdtd_gpu::writeStateHeader(w, wide, 77);
    WHEN("it is read back for the same run") {
      core::ByteReader r(w.bytes());
      THEN("the step count comes back") {
        REQUIRE(fdtd_gpu::readStateHeader(r, wide) == 77);
      }
    }
    WHEN("it is read for a run with another pole state (here none)") {
      auto other = wide;
      other.dispStateFloats = 0;
      other.dispCoefFloats = 0;
      core::ByteReader r(w.bytes());
      THEN("it is refused for its dielectric model") {
        REQUIRE_THROWS_WITH(fdtd_gpu::readStateHeader(r, other), ContainsSubstring("dielectric"));
      }
    }
    WHEN("its version word says 3") {
      std::vector<std::uint8_t> old = w.bytes();
      const std::uint32_t three = 3;
      std::memcpy(old.data() + 4, &three, sizeof three); // the version follows the tag
      core::ByteReader r(old);
      THEN("it is refused with both version numbers") {
        REQUIRE_THROWS_WITH(fdtd_gpu::readStateHeader(r, wide),
                            ContainsSubstring("version 3") && ContainsSubstring("version 4"));
      }
    }
  }
}

SCENARIO("A device with too few storage buffers per shader stage is refused with both numbers",
         "[device_model][dispersion]") {
  GIVEN("the step kernels' needs: 11 buffers, 13 with the wideband dielectric") {
    REQUIRE(fdtd_gpu::stepStorageBuffers(false) == 11);
    REQUIRE(fdtd_gpu::stepStorageBuffers(true) == 13);
    WHEN("a device allows 12") {
      THEN("a constant run passes and a wideband run is refused, naming 13, 12 and the way out") {
        REQUIRE_NOTHROW(fdtd_gpu::requireStorageBuffers(12, false));
        REQUIRE_THROWS_AS(fdtd_gpu::requireStorageBuffers(12, true), std::runtime_error);
        REQUIRE_THROWS_WITH(fdtd_gpu::requireStorageBuffers(12, true),
                            ContainsSubstring("13") && ContainsSubstring("12") && ContainsSubstring("--cpu"));
      }
    }
    WHEN("a device allows 13, or only the Vulkan minimum of 4") {
      THEN("13 runs both; 4 refuses even a constant run, naming 11 and 4") {
        REQUIRE_NOTHROW(fdtd_gpu::requireStorageBuffers(13, true));
        REQUIRE_THROWS_WITH(fdtd_gpu::requireStorageBuffers(4, false),
                            ContainsSubstring("11") && ContainsSubstring("4"));
      }
    }
  }
}
