// The line that runs out of the grid through the absorbing boundary, shared by the CPU scenario (the boundary
// terminates it) and the GPU one (the GPU engine gives the CPU's S11 on it). Lengths in metres.
#pragma once
#include <string>

#include "board/snapshot.hpp"
#include "board/voxelize.hpp"
#include "sim/simulation.hpp"

namespace line_test {

// A 10 x 10 mm board (0.8 mm core, er 4.4, lossless; ground on B.Cu) with a 2 mm wide F.Cu strip from x = 2
// mm to the edge at x = 10 mm, fed by a vertical 50 ohm port at x = 3 mm. Past the edge the strip and the
// ground go on as metal bodies (1 mm thick, one whole air cell: a thinner one whose face meets a cell centre
// covers no cell) to x = 1 m, far beyond any grid: an air-spaced line that leaves the grid through the
// boundary. `extra` adds components; `passive` adds a passive 100 ohm vertical load at x = 2 mm, the strip's
// start.
inline std::string snapshot(const std::string& extra, bool passive = false) {
  return R"({"format":"kicad-em-fdtd.snapshot","version":1,"board":{"name":"line-into-cpml"},
    "outline":[[0,0],[0.01,0],[0.01,0.01],[0,0.01]],
    "stackup":[{"name":"F.Cu","kind":"copper"},
               {"name":"core","kind":"dielectric","thickness":0.0008,"epsilon_r":4.4,"loss_tangent":0.0},
               {"name":"B.Cu","kind":"copper"}],
    "copper":[{"layer":"B.Cu","owner":"","net":"GND","polygon":[[0,0],[0.01,0],[0.01,0.01],[0,0.01]]},
              {"layer":"F.Cu","owner":"","net":"A","polygon":[[0.002,0.004],[0.01,0.004],[0.01,0.006],[0.002,0.006]]}],
    "vias":[],
    "ports":[{"name":"P1","layer":"F.Cu","layer_b":"B.Cu","a":[0.003,0.005],"width":0,"impedance":50})" +
         std::string(
             passive
                 ? R"(,{"name":"LOAD","layer":"F.Cu","layer_b":"B.Cu","a":[0.002,0.005],"width":0,"impedance":100})"
                 : "") +
         R"(],
    "components":[
      {"ref":"STRIP","value":"","x":0.01,"y":0.005,"layer":"F.Cu",
       "body":{"polygon":[[0.0095,0.004],[1,0.004],[1,0.006],[0.0095,0.006]],"height":0.001}},
      {"ref":"PLATE","value":"","x":0.01,"y":0.005,"layer":"B.Cu",
       "body":{"polygon":[[0.0095,0],[1,0],[1,0.01],[0.0095,0.01]],"height":0.001}})" +
         extra + "]}";
}

// PTFE (er 2.05) filling the 0.8 mm between strip and plate past the board edge: a top-side body hanging down
// from the surface (offset -0.8 mm), a dielectric-filled line as in a connector.
inline std::string ptfeFill() {
  return R"(,{"ref":"FILL","value":"","x":0.01,"y":0.005,"layer":"F.Cu",
       "body":{"polygon":[[0.01,0],[1,0],[1,0.01],[0.01,0.01]],"height":0.0008,"offset":-0.0008}})";
}

// 1 mm lateral and air cells, even air, the boundary `margin` metres beyond the board.
inline board::GridPlan plan(double margin) {
  return board::GridPlan{.lateralCell = 1e-3,
                         .maxDielectricCell = 0.4e-3,
                         .airMargin = margin,
                         .airCell = 1e-3,
                         .airGrowth = 1.0};
}

// Metal strip, plate and cap; PTFE fill.
inline board::Selection selection() {
  board::Selection sel;
  sel.bodies["STRIP"] = {board::BodyKind::Metal, 1.0};
  sel.bodies["PLATE"] = {board::BodyKind::Metal, 1.0};
  sel.bodies["CAP"] = {board::BodyKind::Metal, 1.0};
  sel.bodies["FILL"] = {board::BodyKind::Dielectric, 2.05};
  return sel;
}

// 2 to 3 GHz, five points, a 6-cell CPML.
inline sim::RunOptions options() {
  sim::RunOptions o;
  o.fMinHz = 2e9;
  o.fMaxHz = 3e9;
  o.points = 5;
  o.cpmlCells = 6;
  return o;
}

// The voxelized model of `snapshot(extra, passive)` with the boundary `margin` beyond the board.
inline board::Model model(const std::string& extra, double margin, bool passive = false) {
  return board::voxelize(board::parseSnapshot(snapshot(extra, passive)), selection(), plan(margin), 2.5e9);
}

} // namespace line_test
