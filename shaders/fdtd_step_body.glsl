// The leapfrog step's shader body, included by four kernels (src/fdtd_vk/gpu_solver.hpp, StepKernel):
//   fdtd_step.comp               CPML_FOLD: production (2026-12-24)
//   fdtd_step_twopass.comp       neither: the step before the fold, kept for the fold's checks
//   fdtd_step_precise.comp       STEP_PRECISE: the two-pass step with every update `precise` (tests only)
//   fdtd_step_fold_precise.comp  both (tests only)
//   fdtd_step_disp.comp          CPML_FOLD and DISPERSION: production for a wideband dielectric run (2026-12-26)
// One leapfrog half-step per dispatch (phase 0: H from E, phase 1: E from H). Grid-stride loop over nodes;
// x varies fastest. Same operation order as the CPU reference (src/fdtd/solver.cpp).
//
// CPML_FOLD: the CPML terms are computed inside the H and E updates instead of in six CPML dispatches after them.
// A node inside a wall's layers updates its psi from the difference the curl already uses and adds the term
// before its one write, in the order the separate dispatches used (derivative axis 0, 1, 2); psi's layout and
// element order are unchanged (cpml() documents them). Why: CPML was 28-39 % of a small board's step (Mac and
// RTX, 2026-12-16), mostly re-reading two field neighbors, the component and the material word per term; folded,
// the step is 13-29 % faster on the small boards (out/fuse2-20261216/PREDICTION.md, out/cpml-fold-20261224).
// The fold moves results at the rounding level only: compilers contract a*b+c into FMAs differently when the
// expression changes shape (S11 1.5-2e-8 relative on the bit_identical boards). With `precise` on both kernels
// (STEP_PRECISE) the fold and the two-pass step agree bit for bit, which tests/gpu/gpu_solver_test.cpp checks
// ("The CPML fold computes what the two CPML passes did"); `precise` is not used in production because it
// doubles the step time on MoltenVK.
#ifdef STEP_PRECISE
#define PREC precise
#else
#define PREC
#endif
// UPDATE(dst, value, folds) writes an E update, UPDATE_H(dst, delta, folds) the H update dst - delta. The two-pass
// step writes them as before the fold (H as `dst -= delta`, which loads dst after delta: kept so its SPIR-V is the
// old step's instruction for instruction); with STEP_PRECISE they go through a `precise` temporary; with
// CPML_FOLD the statements `folds` add the CPML terms to f first.
#if defined(CPML_FOLD)
#define UPDATE(dst, value, folds) { PREC float f = value; folds dst = f; }
#define UPDATE_H(dst, delta, folds) { PREC float f = dst - delta; folds dst = f; }
#elif defined(STEP_PRECISE)
#define UPDATE(dst, value, folds) { precise float f = value; dst = f; }
#define UPDATE_H(dst, delta, folds) { precise float f = dst - delta; dst = f; }
#else
#define UPDATE(dst, value, folds) dst = value;
#define UPDATE_H(dst, delta, folds) dst -= delta;
#endif
// E_UPDATE(c, dst, ca, cb, curl, folds) writes component c's E update dst = ca dst + cb curl (then the folds).
// DISPERSION (the wideband dielectric, out/dispersion-plan-20261225/PLAN.md section 3): an edge whose material
// word has bit 24 + c set adds the pole terms, dst = ca' dst + cb (curl + sum_p c_p S_p), and advances its pole
// state (dispersion()); every other edge takes the plain expression, token for token. Without DISPERSION the
// macro expands to the plain expression alone, so the other four kernels' preprocessed text is unchanged.
#ifdef DISPERSION
#define E_UPDATE(c, dst, ca, cb, curl, folds) \
  if (((m >> (24u + c)) & 1u) != 0u) UPDATE(dst, ca * dst + cb * (curl + dispersion(c, m, i, j, k, dst)), folds) \
  else UPDATE(dst, ca * dst + cb * (curl), folds)
#else
#define E_UPDATE(c, dst, ca, cb, curl, folds) UPDATE(dst, ca * dst + cb * (curl), folds)
#endif
layout(local_size_x = 256) in;
layout(std430, binding = 0) buffer EX { float ex[]; };
layout(std430, binding = 1) buffer EY { float ey[]; };
layout(std430, binding = 2) buffer EZ { float ez[]; };
layout(std430, binding = 3) buffer HX { float hx[]; };
layout(std430, binding = 4) buffer HY { float hy[]; };
layout(std430, binding = 5) buffer HZ { float hz[]; };
layout(std430, binding = 6) readonly buffer Mat { uint mat[]; };       // per node: 3 palette indices, 8 bits each (x,y,z)
layout(std430, binding = 8) readonly buffer Pal { vec2 pal[]; };       // palette: (ca, cb) per distinct edge material
layout(std430, binding = 7) readonly buffer Tab { float tab[]; };    // 1/cell and 1/dual sizes
layout(std430, binding = 9) buffer Psi { float psi[]; };               // CPML auxiliary fields, slab-compact
layout(std430, binding = 10) buffer Ports { uint ctr; uint pad0, pad1, pad2; float portData[]; };
// portData: per port 8 words (node, component, coupling = 1/(R dA), unused, gl = dt dl / (2 L) or 0, 1/dA,
// inductor current I_L (n - 1/2), E at the end of the previous step), then waveform[maxSteps][ports], then
// the logged port E[maxSteps][ports] (E after the step's update), both for the current submit only.
layout(push_constant) uniform PC { StepParams p; };
#ifdef DISPERSION
// The dispersion table and the pole state (src/fdtd/device_model.hpp, kDispHeader): header words 0-7 as u32
// bits (N, box corner i0 j0 k0, box node counts bx by bz, box nodes), g_p at 8 + p, c_p at 12 + p, then d_p of
// palette entry e at 16 + 4 e + p; S of pole p, component c at (3 p + c) * boxNodes + local.
layout(std430, binding = 11) readonly buffer DispCoef { float dc[]; };
layout(std430, binding = 12) buffer DispState { float ds[]; };
// The pole terms of a dispersive component-c edge at node (i, j, k) with material word m and E^n = eOld:
// returns sum_p c_p S_p^n and stores S_p^{n+1} = S_p^n + (d_p E^n - g_p S_p^n) (the g form: written as
// a S + d E the a near 1 rounds; out/dispersion-plan-20261225 zero_d_g.txt). S^{n+1} needs only E^n and S^n,
// so it is stored before E is written, and whatever the PORTS phase adds to E later lands in
// P^{n+1} = S^{n+1} + b E^{n+1} by itself. Called only for an edge inside the box (bit 24 + c is set only there).
float dispersion(uint c, uint m, uint i, uint j, uint k, float eOld) {
  const uint np = floatBitsToUint(dc[0]);
  const uint bx = floatBitsToUint(dc[4]), by = floatBitsToUint(dc[5]), boxNodes = floatBitsToUint(dc[7]);
  const uint local = (i - floatBitsToUint(dc[1])) + bx * ((j - floatBitsToUint(dc[2])) + by * (k - floatBitsToUint(dc[3])));
  const uint entry = (m >> (8u * c)) & 255u;
  float sum = 0.0;
  for (uint q = 0u; q < np; ++q) {
    const uint at = (q * 3u + c) * boxNodes + local;
    const float s = ds[at];
    sum += dc[12u + q] * s;
    ds[at] = s + (dc[16u + 4u * entry + q] * eOld - dc[8u + q] * s);
  }
  return sum;
}
#endif

float getE(uint c, uint n) { return c == 0u ? ex[n] : (c == 1u ? ey[n] : ez[n]); }
void addE(uint c, uint n, float v) {
  if (c == 0u) ex[n] += v; else if (c == 1u) ey[n] += v; else ez[n] += v;
}
float getH(uint c, uint n) { return c == 0u ? hx[n] : (c == 1u ? hy[n] : hz[n]); }
void addH(uint c, uint n, float v) {
  if (c == 0u) hx[n] += v; else if (c == 1u) hy[n] += v; else hz[n] += v;
}
// The precise CPML pass (only the two-pass kernel dispatches the CPML phases; the folded one adds the terms in
// fold() and leaves cpml() as it was).
#if defined(STEP_PRECISE) && !defined(CPML_FOLD)
#define PRECISE_CPML_PASS
#endif
#ifdef PRECISE_CPML_PASS
// Writes H component c at node n (the precise CPML pass writes through a `precise` temporary).
void setH(uint c, uint n, float v) {
  if (c == 0u) hx[n] = v; else if (c == 1u) hy[n] = v; else hz[n] = v;
}
// Writes E component c at node n.
void setE(uint c, uint n, float v) {
  if (c == 0u) ex[n] = v; else if (c == 1u) ey[n] = v; else ez[n] = v;
}
#endif

// CPML for derivative axis d (phase CPML_H or CPML_E). Each invocation owns one slab element and updates the
// (at most two) components whose curl contains a d-derivative; terms of different axes run in separate
// dispatches, so no two invocations touch the same field sample.
void cpml(uint d, bool hPhase) {
  const uvec3 nn = uvec3(p.nxn, p.nyn, p.nzn);
  const uvec3 nc = nn - 1u;
  const uint u = d == 0u ? 1u : 0u, v = d == 2u ? 1u : 2u;
  const uint layers = 2u * p.pmlCells;
  const uint slab = layers * nn[u] * nn[v];
  // psi layout: H terms of d = 0,1,2 (two arrays each), then the E terms the same way.
  uint base = 0u;
  for (uint q = 0u; q < d; ++q) {
    const uint qu = q == 0u ? 1u : 0u, qv = q == 2u ? 1u : 2u;
    base += 2u * layers * nn[qu] * nn[qv];
  }
  if (!hPhase) {
    for (uint q = 0u; q < 3u; ++q) {
      const uint qu = q == 0u ? 1u : 0u, qv = q == 2u ? 1u : 2u;
      base += 2u * layers * nn[qu] * nn[qv];
    }
  }
  // Term t (0 or 1): updated component, differenced field component and sign. The same table serves H and E
  // phases: curl(F)_c = d_a F_b - d_b F_a gives, per derivative axis, these two (component, field, sign) terms.
  uint comp[2], field[2];
  float sgn[2];
  if (d == 0u) {
    comp = uint[2](1u, 2u); field = uint[2](2u, 1u); sgn = float[2](-1.0, 1.0);
  } else if (d == 1u) {
    comp = uint[2](0u, 2u); field = uint[2](2u, 0u); sgn = float[2](1.0, -1.0);
  } else {
    comp = uint[2](0u, 1u); field = uint[2](1u, 0u); sgn = float[2](-1.0, 1.0);
  }
  const uint stride = gl_NumWorkGroups.x * gl_WorkGroupSize.x;
  const uint strideD = d == 0u ? 1u : (d == 1u ? p.nxn : p.nxn * p.nyn);
  const uint tabInv = hPhase ? (d == 0u ? p.icx : (d == 1u ? p.icy : p.icz))
                             : (d == 0u ? p.idx : (d == 1u ? p.idy : p.idz));
  const uint tabB = hPhase ? p.pmlBH[d] : p.pmlBE[d];
  const uint tabA = hPhase ? p.pmlAH[d] : p.pmlAE[d];
  for (uint e = gl_GlobalInvocationID.x; e < slab; e += stride) {
    // Element order: the x slab (d = 0) runs over its layers fastest, so neighboring invocations touch
    // neighboring x samples (with u = y fastest they were a row of nodes apart and each read took a sector of
    // its own: 11.5 of 14.4 ms of CPML per step on the RTX at 89 M cells). The y and z slabs already run over
    // x first. psi follows the same order (pi below).
    uint lu, lv, layer;
    if (d == 0u) {
      layer = e % layers;
      const uint r = e / layers;
      lu = r % nn[u];
      lv = r / nn[u];
    } else {
      lu = e % nn[u];
      const uint r = e / nn[u];
      lv = r % nn[v];
      layer = r / nn[v];
    }
    uint id;
    if (layer < p.pmlCells) id = layer;
    else id = nc[d] - p.pmlCells + (hPhase ? 0u : 1u) + (layer - p.pmlCells);
    uvec3 idx;
    idx[d] = id; idx[u] = lu; idx[v] = lv;
    const uint n = idx.x + p.nxn * (idx.y + p.nyn * idx.z);
    const float a = tab[tabA + id];
    if (a == 0.0) continue;
    const float b = tab[tabB + id];
    const float inv = tab[tabInv + id];
    for (uint t = 0u; t < 2u; ++t) {
      const uint c = comp[t];
      bool ok = true;
      for (uint ax = 0u; ax < 3u && ok; ++ax) {
        if (hPhase) ok = ax == c ? idx[ax] <= nc[ax] : idx[ax] < nc[ax];
        else ok = ax == c ? idx[ax] < nc[ax] : (idx[ax] >= 1u && idx[ax] < nc[ax]);
      }
      if (!ok) continue;
      float diff;
      if (hPhase) diff = (getE(field[t], n + strideD) - getE(field[t], n)) * inv;
      else diff = (getH(field[t], n) - getH(field[t], n - strideD)) * inv;
      const uint pi = base + t * slab + e;
#ifdef PRECISE_CPML_PASS
      precise float ps = b * psi[pi] + a * diff;
      psi[pi] = ps;
      if (hPhase) {
        precise float w = getH(c, n) + -p.dtOverMu * sgn[t] * ps;
        setH(c, n, w);
      } else {
        precise float w = getE(c, n) + pal[(mat[n] >> (8u * c)) & 255u].y * sgn[t] * ps;
        setE(c, n, w);
      }
#else
      psi[pi] = b * psi[pi] + a * diff;
      if (hPhase) addH(c, n, -p.dtOverMu * sgn[t] * psi[pi]);
      else addE(c, n, pal[(mat[n] >> (8u * c)) & 255u].y * sgn[t] * psi[pi]);
#endif
    }
  }
}

#ifdef CPML_FOLD
// psi offset of derivative axis d's terms (the H block first, then E), as cpml() computes `base`.
uint foldBase(uint d, bool hPhase) {
  const uvec3 nn = uvec3(p.nxn, p.nyn, p.nzn);
  const uint layers = 2u * p.pmlCells;
  uint base = 0u;
  const uint qEnd = hPhase ? d : 3u + d;
  for (uint q = 0u; q < qEnd; ++q) {
    const uint qq = q % 3u;
    const uint qu = qq == 0u ? 1u : 0u, qv = qq == 2u ? 1u : 2u;
    base += 2u * layers * nn[qu] * nn[qv];
  }
  return base;
}
// Returns f plus term t of derivative axis d at node idx (n its index) when idx lies in a layer of that axis and
// its coefficient a is not 0, else f; diff is the scaled difference the curl used, sgn the term's sign. The same
// arithmetic and psi element as cpml() (which also decides which (component, term) pairs exist).
float fold(float f, uint d, uint t, uvec3 idx, uint n, float diff, float sgn, bool hPhase) {
  if (p.pmlCells == 0u) return f;
  const uvec3 nn = uvec3(p.nxn, p.nyn, p.nzn);
  const uint nc = nn[d] - 1u;
  const uint id = idx[d];
  uint layer;
  if (id < p.pmlCells) layer = id;
  else {
    const uint lo = nc - p.pmlCells + (hPhase ? 0u : 1u);
    if (id < lo || id >= lo + p.pmlCells) return f;
    layer = p.pmlCells + (id - lo);
  }
  const float a = tab[(hPhase ? p.pmlAH[d] : p.pmlAE[d]) + id];
  if (a == 0.0) return f;
  const float b = tab[(hPhase ? p.pmlBH[d] : p.pmlBE[d]) + id];
  const uint u = d == 0u ? 1u : 0u, v = d == 2u ? 1u : 2u;
  const uint layers = 2u * p.pmlCells;
  const uint slab = layers * nn[u] * nn[v];
  const uint e = d == 0u ? layer + layers * (idx[u] + nn[u] * idx[v]) : idx[u] + nn[u] * (idx[v] + nn[v] * layer);
  const uint pi = foldBase(d, hPhase) + t * slab + e;
  PREC float ps = b * psi[pi] + a * diff;
  psi[pi] = ps;
  PREC float g;
  if (hPhase) g = f + -p.dtOverMu * sgn * ps;
  else g = f + pal[(mat[n] >> (8u * (d == 0u ? (t == 0u ? 1u : 2u) : (d == 1u ? (t == 0u ? 0u : 2u) : t)))) & 255u].y * sgn * ps;
  return g;
}
#endif

void main() {
  if (p.phase >= FDTD_PHASE_CPML_H) {
    if (p.phase == FDTD_PHASE_PORTS) {
      const uint stride = gl_NumWorkGroups.x * gl_WorkGroupSize.x;
      for (uint q = gl_GlobalInvocationID.x; q < p.portCount; q += stride) {
        const uint n = floatBitsToUint(portData[8u * q]), c = floatBitsToUint(portData[8u * q + 1u]);
        const float coupling = portData[8u * q + 2u];
        const float gl = portData[8u * q + 4u], invArea = portData[8u * q + 5u];
        const float iPrev = portData[8u * q + 6u], ePrev = portData[8u * q + 7u];
        const uint wave = 8u * p.portCount, logBase = wave + p.maxSteps * p.portCount;
        const float vs = portData[wave + ctr * p.portCount + q];
        // the source half of the edge current, and the inductor's current drawn from the edge (the E^(n+1)
        // half of the trapezoid sits in the edge's coefficients); then the inductor current advances
        addE(c, n, pal[(mat[n] >> (8u * c)) & 255u].y * (vs * coupling - iPrev * invArea));
        const float e1 = getE(c, n);
        portData[8u * q + 6u] = iPrev + gl * (ePrev + e1);
        portData[8u * q + 7u] = e1;
        portData[logBase + ctr * p.portCount + q] = e1;
      }
    } else if (p.phase == FDTD_PHASE_COUNTER) {
      if (gl_GlobalInvocationID.x == 0u) ctr += 1u;
    } else if (p.phase < FDTD_PHASE_CPML_E) {
      cpml(p.phase - FDTD_PHASE_CPML_H, true);
    } else {
      cpml(p.phase - FDTD_PHASE_CPML_E, false);
    }
    return;
  }
  const uint stride = gl_NumWorkGroups.x * gl_WorkGroupSize.x;
  const uint nodes = p.nxn * p.nyn * p.nzn;
  const uint nx = p.nxn - 1u, ny = p.nyn - 1u, nz = p.nzn - 1u;
  const uint sy = p.nxn, sz = p.nxn * p.nyn;
  for (uint n = gl_GlobalInvocationID.x; n < nodes; n += stride) {
    const uint i = n % p.nxn, r = n / p.nxn, j = r % p.nyn, k = r / p.nyn;
#ifdef CPML_FOLD
    // One test per node: only nodes within pmlCells of a wall run fold()'s exact per-term checks (without it
    // the fold slowed every node: 1.06 ms per step at pml_cells 2 on the Mac, 2026-12-16).
    const uint q = p.pmlCells;
    const bool edge = q != 0u && (i < q || i + q >= nx || j < q || j + q >= ny || k < q || k + q >= nz);
#endif
    if (p.phase == FDTD_PHASE_H) {
      if (j < ny && k < nz) {
        const float dy = tab[p.icy + j], dz = tab[p.icz + k];
        UPDATE_H(hx[n], p.dtOverMu * ((ez[n + sy] - ez[n]) * dy - (ey[n + sz] - ey[n]) * dz),
               if (edge) f = fold(f, 1u, 0u, uvec3(i, j, k), n, (ez[n + sy] - ez[n]) * dy, 1.0, true);
               if (edge) f = fold(f, 2u, 0u, uvec3(i, j, k), n, (ey[n + sz] - ey[n]) * dz, -1.0, true);)
      }
      if (i < nx && k < nz) {
        const float dx = tab[p.icx + i], dz = tab[p.icz + k];
        UPDATE_H(hy[n], p.dtOverMu * ((ex[n + sz] - ex[n]) * dz - (ez[n + 1u] - ez[n]) * dx),
               if (edge) f = fold(f, 0u, 0u, uvec3(i, j, k), n, (ez[n + 1u] - ez[n]) * dx, -1.0, true);
               if (edge) f = fold(f, 2u, 1u, uvec3(i, j, k), n, (ex[n + sz] - ex[n]) * dz, 1.0, true);)
      }
      if (i < nx && j < ny) {
        const float dx = tab[p.icx + i], dy = tab[p.icy + j];
        UPDATE_H(hz[n], p.dtOverMu * ((ey[n + 1u] - ey[n]) * dx - (ex[n + sy] - ex[n]) * dy),
               if (edge) f = fold(f, 0u, 1u, uvec3(i, j, k), n, (ey[n + 1u] - ey[n]) * dx, 1.0, true);
               if (edge) f = fold(f, 1u, 1u, uvec3(i, j, k), n, (ex[n + sy] - ex[n]) * dy, -1.0, true);)
      }
    } else {
      const uint m = mat[n];
      if (i < nx && j >= 1u && j < ny && k >= 1u && k < nz) {
        const float dy = tab[p.idy + j], dz = tab[p.idz + k];
        const vec2 c = pal[m & 255u];
        E_UPDATE(0u, ex[n], c.x, c.y, (hz[n] - hz[n - sy]) * dy - (hy[n] - hy[n - sz]) * dz,
               if (edge) f = fold(f, 1u, 0u, uvec3(i, j, k), n, (hz[n] - hz[n - sy]) * dy, 1.0, false);
               if (edge) f = fold(f, 2u, 0u, uvec3(i, j, k), n, (hy[n] - hy[n - sz]) * dz, -1.0, false);)
      }
      if (i >= 1u && i < nx && j < ny && k >= 1u && k < nz) {
        const float dx = tab[p.idx + i], dz = tab[p.idz + k];
        const vec2 c = pal[(m >> 8) & 255u];
        E_UPDATE(1u, ey[n], c.x, c.y, (hx[n] - hx[n - sz]) * dz - (hz[n] - hz[n - 1u]) * dx,
               if (edge) f = fold(f, 0u, 0u, uvec3(i, j, k), n, (hz[n] - hz[n - 1u]) * dx, -1.0, false);
               if (edge) f = fold(f, 2u, 1u, uvec3(i, j, k), n, (hx[n] - hx[n - sz]) * dz, 1.0, false);)
      }
      if (i >= 1u && i < nx && j >= 1u && j < ny && k < nz) {
        const float dx = tab[p.idx + i], dy = tab[p.idy + j];
        const vec2 c = pal[(m >> 16) & 255u];
        E_UPDATE(2u, ez[n], c.x, c.y, (hy[n] - hy[n - 1u]) * dx - (hx[n] - hx[n - sy]) * dy,
               if (edge) f = fold(f, 0u, 1u, uvec3(i, j, k), n, (hy[n] - hy[n - 1u]) * dx, 1.0, false);
               if (edge) f = fold(f, 1u, 1u, uvec3(i, j, k), n, (hx[n] - hx[n - sy]) * dy, -1.0, false);)
      }
    }
  }
}
