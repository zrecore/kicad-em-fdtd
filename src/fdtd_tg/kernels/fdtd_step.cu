// The TinyGPU back end's kernels (docs/PLAN.md, "TinyGPU back end"): the production step of
// shaders/fdtd_step_body.glsl (CPML_FOLD: H, E with the CPML terms folded in, PORTS, COUNTER), its E phase
// with the wideband dielectric's pole terms (fdtd_e_disp: fdtd_step_disp.comp, CPML_FOLD and DISPERSION) and
// the phasor accumulator of shaders/phasor_accum.comp, in CUDA C++. The arithmetic and its order copy the
// Vulkan shaders, not src/fdtd/solver.cpp (they differ on purpose: CPML terms one at a time, the port source
// in one float add).
//
// One source, two builds:
//   - CUDA, through tinygrad's nvcc with --fmad=false (no a*b+c contraction), one kernel per module: the helper
//     prepends `#define FDTD_TG_KERNEL_<NAME>` (tinygrad reads one module's register count and constant layout
//     for every kernel in it). blockDim/gridDim read 0 under tinygrad's NV runtime, so the block size (256) is
//     written in and each thread handles one element: the grid is ceil(elements / 256) blocks.
//   - The hardware-free reference (FDTD_TG_REFERENCE): the same bodies as plain C++ (clang++ or g++ with
//     -ffp-contract=off), each called once per element by a loop. H, E and the CPML psi update only their own
//     element, so the loop order cannot change a bit, and the reference equals the GPU bit for bit.
// The parameters come from src/shared/fdtd_params.h (one definition for C++, GLSL and these kernels), which the
// helper prepends to this source.

#if defined(FDTD_TG_REFERENCE)
#include <cstring>
#define FDTD_TG_ALL
#define KDEV static inline
#define KFN(name) static void name##_body
#define TID_PARAM , unsigned tid
#define TID tid
// The u32 bits stored in a float word.
KDEV unsigned bitsOf(float f) {
  unsigned u;
  std::memcpy(&u, &f, 4);
  return u;
}
#else
#define KDEV __device__ static inline
#define KFN(name) extern "C" __global__ void name
#define TID_PARAM
#define TID (blockIdx.x * 256u + threadIdx.x)
// The u32 bits stored in a float word.
KDEV unsigned bitsOf(float f) { return __float_as_uint(f); }
#endif

using fdtd_gpu::AccumParams;
using fdtd_gpu::StepParams;

// The ports buffer's words (src/fdtd/device_model.hpp): word 0 is the device step counter.
#define PORT_HEADER 4u
#define PORT_STRIDE 8u

// The step counter kept in word 0 of the ports buffer.
KDEV unsigned* counterOf(float* words) { return reinterpret_cast<unsigned*>(words); }

// psi offset of derivative axis d's terms (the H block first, then E), as cpml() computes `base`.
KDEV unsigned foldBase(const StepParams* p, unsigned d, bool hPhase) {
  const unsigned nn[3] = {p->nxn, p->nyn, p->nzn};
  const unsigned layers = 2u * p->pmlCells;
  unsigned base = 0u;
  const unsigned qEnd = hPhase ? d : 3u + d;
  for (unsigned q = 0u; q < qEnd; ++q) {
    const unsigned qq = q % 3u;
    const unsigned qu = qq == 0u ? 1u : 0u, qv = qq == 2u ? 1u : 2u;
    base += 2u * layers * nn[qu] * nn[qv];
  }
  return base;
}

// Returns f plus term t of derivative axis d at node idx (n its index) when idx lies in a layer of that axis and
// its coefficient a is not 0, else f; diff is the scaled difference the curl used, sgn the term's sign
// (fold() of shaders/fdtd_step_body.glsl, statement for statement).
KDEV float fold(const StepParams* p, const float* tab, const float* pal, const unsigned* mat, float* psi, float f,
                unsigned d, unsigned t, const unsigned idx[3], unsigned n, float diff, float sgn, bool hPhase) {
  if (p->pmlCells == 0u)
    return f;
  const unsigned nn[3] = {p->nxn, p->nyn, p->nzn};
  const unsigned nc = nn[d] - 1u;
  const unsigned id = idx[d];
  unsigned layer;
  if (id < p->pmlCells)
    layer = id;
  else {
    const unsigned lo = nc - p->pmlCells + (hPhase ? 0u : 1u);
    if (id < lo || id >= lo + p->pmlCells)
      return f;
    layer = p->pmlCells + (id - lo);
  }
  const float a = tab[(hPhase ? p->pmlAH[d] : p->pmlAE[d]) + id];
  if (a == 0.0f)
    return f;
  const float b = tab[(hPhase ? p->pmlBH[d] : p->pmlBE[d]) + id];
  const unsigned u = d == 0u ? 1u : 0u, v = d == 2u ? 1u : 2u;
  const unsigned layers = 2u * p->pmlCells;
  const unsigned slab = layers * nn[u] * nn[v];
  const unsigned e =
      d == 0u ? layer + layers * (idx[u] + nn[u] * idx[v]) : idx[u] + nn[u] * (idx[v] + nn[v] * layer);
  const unsigned pi = foldBase(p, d, hPhase) + t * slab + e;
  float ps = b * psi[pi] + a * diff;
  psi[pi] = ps;
  float g;
  if (hPhase)
    g = f + -p->dtOverMu * sgn * ps;
  else {
    const unsigned comp = d == 0u ? (t == 0u ? 1u : 2u) : (d == 1u ? (t == 0u ? 0u : 2u) : t);
    g = f + pal[2u * ((mat[n] >> (8u * comp)) & 255u) + 1u] * sgn * ps;
  }
  return g;
}

#if defined(FDTD_TG_ALL) || defined(FDTD_TG_KERNEL_H)
// The H half-step at one node (phase H of the shader, with the CPML terms folded).
KFN(fdtd_h)(float* ex, float* ey, float* ez, float* hx, float* hy, float* hz, const unsigned* mat,
            const float* tab, const float* pal, float* psi, const StepParams* p TID_PARAM) {
  const unsigned n = TID;
  const unsigned nodes = p->nxn * p->nyn * p->nzn;
  if (n >= nodes)
    return;
  const unsigned nx = p->nxn - 1u, ny = p->nyn - 1u, nz = p->nzn - 1u;
  const unsigned sy = p->nxn, sz = p->nxn * p->nyn;
  const unsigned i = n % p->nxn, r = n / p->nxn, j = r % p->nyn, k = r / p->nyn;
  const unsigned q = p->pmlCells;
  const bool edge = q != 0u && (i < q || i + q >= nx || j < q || j + q >= ny || k < q || k + q >= nz);
  const unsigned idx[3] = {i, j, k};
  if (j < ny && k < nz) {
    const float dy = tab[p->icy + j], dz = tab[p->icz + k];
    float f = hx[n] - p->dtOverMu * ((ez[n + sy] - ez[n]) * dy - (ey[n + sz] - ey[n]) * dz);
    if (edge)
      f = fold(p, tab, pal, mat, psi, f, 1u, 0u, idx, n, (ez[n + sy] - ez[n]) * dy, 1.0f, true);
    if (edge)
      f = fold(p, tab, pal, mat, psi, f, 2u, 0u, idx, n, (ey[n + sz] - ey[n]) * dz, -1.0f, true);
    hx[n] = f;
  }
  if (i < nx && k < nz) {
    const float dx = tab[p->icx + i], dz = tab[p->icz + k];
    float f = hy[n] - p->dtOverMu * ((ex[n + sz] - ex[n]) * dz - (ez[n + 1u] - ez[n]) * dx);
    if (edge)
      f = fold(p, tab, pal, mat, psi, f, 0u, 0u, idx, n, (ez[n + 1u] - ez[n]) * dx, -1.0f, true);
    if (edge)
      f = fold(p, tab, pal, mat, psi, f, 2u, 1u, idx, n, (ex[n + sz] - ex[n]) * dz, 1.0f, true);
    hy[n] = f;
  }
  if (i < nx && j < ny) {
    const float dx = tab[p->icx + i], dy = tab[p->icy + j];
    float f = hz[n] - p->dtOverMu * ((ey[n + 1u] - ey[n]) * dx - (ex[n + sy] - ex[n]) * dy);
    if (edge)
      f = fold(p, tab, pal, mat, psi, f, 0u, 1u, idx, n, (ey[n + 1u] - ey[n]) * dx, 1.0f, true);
    if (edge)
      f = fold(p, tab, pal, mat, psi, f, 1u, 1u, idx, n, (ex[n + sy] - ex[n]) * dy, -1.0f, true);
    hz[n] = f;
  }
}
#endif

#if defined(FDTD_TG_ALL) || defined(FDTD_TG_KERNEL_E) || defined(FDTD_TG_KERNEL_E_DISP)
// The wideband dielectric's pole terms of a dispersive component-c edge at node (i, j, k) with material word
// m and E^n = eOld (dispersion() of shaders/fdtd_step_body.glsl under DISPERSION, statement for statement):
// returns sum_p c_p S_p^n and stores S_p^{n+1} = S_p^n + (d_p E^n - g_p S_p^n). The table `dc` and the pole
// state `ds` are laid out as src/fdtd/device_model.hpp (kDispHeader = 16 header words, d_p of palette entry e
// at 16 + 4 e + p, kMaxPoles = 4) says. Called only for an edge whose bit 24 + c is set, which is inside the
// box.
KDEV float poleTerms(const float* dc, float* ds, unsigned c, unsigned m, unsigned i, unsigned j, unsigned k,
                     float eOld) {
  const unsigned np = bitsOf(dc[0]);
  const unsigned bx = bitsOf(dc[4]), by = bitsOf(dc[5]), boxNodes = bitsOf(dc[7]);
  const unsigned local = (i - bitsOf(dc[1])) + bx * ((j - bitsOf(dc[2])) + by * (k - bitsOf(dc[3])));
  const unsigned entry = (m >> (8u * c)) & 255u;
  float sum = 0.0f;
  for (unsigned q = 0u; q < np; ++q) {
    const unsigned at = (q * 3u + c) * boxNodes + local;
    const float s = ds[at];
    sum += dc[12u + q] * s;
    ds[at] = s + (dc[16u + 4u * entry + q] * eOld - dc[8u + q] * s);
  }
  return sum;
}

// The E half-step at node n (phase E of the shader, with the CPML terms folded). kDisp (fdtd_e_disp only):
// an edge whose material word has bit 24 + c set adds its pole terms, ca dst + cb (curl + sum_p c_p S_p), as
// the shader's E_UPDATE does under DISPERSION; every other edge, and every edge of fdtd_e, takes ca dst +
// cb curl. dc and ds are null for fdtd_e (never read).
template <bool kDisp>
KDEV void eNode(float* ex, float* ey, float* ez, const float* hx, const float* hy, const float* hz,
                const unsigned* mat, const float* tab, const float* pal, float* psi, const float* dc,
                float* ds, const StepParams* p, unsigned n) {
  const unsigned nodes = p->nxn * p->nyn * p->nzn;
  if (n >= nodes)
    return;
  const unsigned nx = p->nxn - 1u, ny = p->nyn - 1u, nz = p->nzn - 1u;
  const unsigned sy = p->nxn, sz = p->nxn * p->nyn;
  const unsigned i = n % p->nxn, r = n / p->nxn, j = r % p->nyn, k = r / p->nyn;
  const unsigned q = p->pmlCells;
  const bool edge = q != 0u && (i < q || i + q >= nx || j < q || j + q >= ny || k < q || k + q >= nz);
  const unsigned idx[3] = {i, j, k};
  const unsigned m = mat[n];
  if (i < nx && j >= 1u && j < ny && k >= 1u && k < nz) {
    const float dy = tab[p->idy + j], dz = tab[p->idz + k];
    const float* c = &pal[2u * (m & 255u)];
    const float curl = (hz[n] - hz[n - sy]) * dy - (hy[n] - hy[n - sz]) * dz;
    float f = kDisp && ((m >> 24u) & 1u) != 0u
                  ? c[0] * ex[n] + c[1] * (curl + poleTerms(dc, ds, 0u, m, i, j, k, ex[n]))
                  : c[0] * ex[n] + c[1] * curl;
    if (edge)
      f = fold(p, tab, pal, mat, psi, f, 1u, 0u, idx, n, (hz[n] - hz[n - sy]) * dy, 1.0f, false);
    if (edge)
      f = fold(p, tab, pal, mat, psi, f, 2u, 0u, idx, n, (hy[n] - hy[n - sz]) * dz, -1.0f, false);
    ex[n] = f;
  }
  if (i >= 1u && i < nx && j < ny && k >= 1u && k < nz) {
    const float dx = tab[p->idx + i], dz = tab[p->idz + k];
    const float* c = &pal[2u * ((m >> 8) & 255u)];
    const float curl = (hx[n] - hx[n - sz]) * dz - (hz[n] - hz[n - 1u]) * dx;
    float f = kDisp && ((m >> 25u) & 1u) != 0u
                  ? c[0] * ey[n] + c[1] * (curl + poleTerms(dc, ds, 1u, m, i, j, k, ey[n]))
                  : c[0] * ey[n] + c[1] * curl;
    if (edge)
      f = fold(p, tab, pal, mat, psi, f, 0u, 0u, idx, n, (hz[n] - hz[n - 1u]) * dx, -1.0f, false);
    if (edge)
      f = fold(p, tab, pal, mat, psi, f, 2u, 1u, idx, n, (hx[n] - hx[n - sz]) * dz, 1.0f, false);
    ey[n] = f;
  }
  if (i >= 1u && i < nx && j >= 1u && j < ny && k < nz) {
    const float dx = tab[p->idx + i], dy = tab[p->idy + j];
    const float* c = &pal[2u * ((m >> 16) & 255u)];
    const float curl = (hy[n] - hy[n - 1u]) * dx - (hx[n] - hx[n - sy]) * dy;
    float f = kDisp && ((m >> 26u) & 1u) != 0u
                  ? c[0] * ez[n] + c[1] * (curl + poleTerms(dc, ds, 2u, m, i, j, k, ez[n]))
                  : c[0] * ez[n] + c[1] * curl;
    if (edge)
      f = fold(p, tab, pal, mat, psi, f, 0u, 1u, idx, n, (hy[n] - hy[n - 1u]) * dx, 1.0f, false);
    if (edge)
      f = fold(p, tab, pal, mat, psi, f, 1u, 1u, idx, n, (hx[n] - hx[n - sy]) * dy, -1.0f, false);
    ez[n] = f;
  }
}
#endif

#if defined(FDTD_TG_ALL) || defined(FDTD_TG_KERNEL_E)
// The E half-step at one node, every edge without pole terms (the production step of a constant run).
KFN(fdtd_e)(float* ex, float* ey, float* ez, float* hx, float* hy, float* hz, const unsigned* mat,
            const float* tab, const float* pal, float* psi, const StepParams* p TID_PARAM) {
  eNode<false>(ex, ey, ez, hx, hy, hz, mat, tab, pal, psi, nullptr, nullptr, p, TID);
}
#endif

#if defined(FDTD_TG_ALL) || defined(FDTD_TG_KERNEL_E_DISP)
// The E half-step of a wideband dielectric run (the Vulkan back end's FoldDispersive kernel): fdtd_e plus the
// pole terms on the dispersive edges, with the dispersion table `dc` and the pole state `ds`.
KFN(fdtd_e_disp)(float* ex, float* ey, float* ez, float* hx, float* hy, float* hz, const unsigned* mat,
                 const float* tab, const float* pal, float* psi, const float* dc, float* ds,
                 const StepParams* p TID_PARAM) {
  eNode<true>(ex, ey, ez, hx, hy, hz, mat, tab, pal, psi, dc, ds, p, TID);
}
#endif

#if defined(FDTD_TG_ALL) || defined(FDTD_TG_KERNEL_PORTS)
// The E field of component c at node n.
KDEV float* fieldE(float* ex, float* ey, float* ez, unsigned c, unsigned n) {
  return c == 0u ? &ex[n] : (c == 1u ? &ey[n] : &ez[n]);
}
// One lumped port (phase PORTS of the shader): the source half of the edge current and the inductor's current
// drawn from the edge, then the inductor current advances and E is logged at row ctr.
KFN(fdtd_ports)(float* ex, float* ey, float* ez, const unsigned* mat, const float* pal, float* words,
                const StepParams* p TID_PARAM) {
  const unsigned q = TID;
  if (q >= p->portCount)
    return;
  float* pd = words + PORT_HEADER;
  const unsigned ctr = *counterOf(words);
  const unsigned n = bitsOf(pd[PORT_STRIDE * q]), c = bitsOf(pd[PORT_STRIDE * q + 1u]);
  const float coupling = pd[PORT_STRIDE * q + 2u];
  const float gl = pd[PORT_STRIDE * q + 4u], invArea = pd[PORT_STRIDE * q + 5u];
  const float iPrev = pd[PORT_STRIDE * q + 6u], ePrev = pd[PORT_STRIDE * q + 7u];
  const unsigned wave = PORT_STRIDE * p->portCount, logBase = wave + p->maxSteps * p->portCount;
  const float vs = pd[wave + ctr * p->portCount + q];
  float* e = fieldE(ex, ey, ez, c, n);
  *e += pal[2u * ((mat[n] >> (8u * c)) & 255u) + 1u] * (vs * coupling - iPrev * invArea);
  const float e1 = *e;
  pd[PORT_STRIDE * q + 6u] = iPrev + gl * (ePrev + e1);
  pd[PORT_STRIDE * q + 7u] = e1;
  pd[logBase + ctr * p->portCount + q] = e1;
}
#endif

#if defined(FDTD_TG_ALL) || defined(FDTD_TG_KERNEL_COUNTER)
// Advances the step counter (phase COUNTER of the shader): one thread.
KFN(fdtd_counter)(float* words TID_PARAM) {
  if (TID == 0u)
    *counterOf(words) += 1u;
}
#endif

#if defined(FDTD_TG_ALL) || defined(FDTD_TG_KERNEL_ACCUM)
// One Kahan-compensated addition of x into acc[at] (compensation at at + 2 C N), as phasor_accum.comp's kahan()
// with its `precise` temporaries (nothing here may be contracted or reassociated).
KDEV void kahan(float* acc, unsigned at, unsigned cn, float x) {
  float y = x - acc[at + 2u * cn];
  float s = acc[at] + y;
  float c = (s - acc[at]) - y;
  acc[at] = s;
  acc[at + 2u * cn] = c;
}
// One sample of one channel into its running DFT at every frequency (shaders/phasor_accum.comp).
KFN(fdtd_accum)(const float* ex, const float* ey, const float* ez, const float* hx, const float* hy,
                const float* hz, const unsigned* list, float* acc, const float* trig,
                const AccumParams* a TID_PARAM) {
  const unsigned c = TID;
  if (c >= a->channels)
    return;
  const unsigned id = list[2u * c], node = list[2u * c + 1u];
  const float* f = id == 0u ? ex : id == 1u ? ey : id == 2u ? ez : id == 3u ? hx : id == 4u ? hy : hz;
  const float v = f[node];
  const unsigned kind = id >= 3u ? 1u : 0u;
  const unsigned cn = a->channels * a->freqs;
  for (unsigned k = 0u; k < a->freqs; ++k) {
    const float tx = trig[2u * (kind * a->freqs + k)], ty = trig[2u * (kind * a->freqs + k) + 1u];
    const unsigned at = k * a->channels + c;
    kahan(acc, at, cn, v * tx);
    kahan(acc, at + cn, cn, -v * ty);
  }
}
#endif

#if defined(FDTD_TG_REFERENCE)
// The reference build's entry points (ctypes): each runs its kernel once per element, in order.
extern "C" {
// H half-step over `elements` nodes.
void run_fdtd_h(float* ex, float* ey, float* ez, float* hx, float* hy, float* hz, const unsigned* mat,
                const float* tab, const float* pal, float* psi, const StepParams* p, unsigned elements) {
  for (unsigned t = 0; t < elements; ++t)
    fdtd_h_body(ex, ey, ez, hx, hy, hz, mat, tab, pal, psi, p, t);
}
// E half-step over `elements` nodes.
void run_fdtd_e(float* ex, float* ey, float* ez, float* hx, float* hy, float* hz, const unsigned* mat,
                const float* tab, const float* pal, float* psi, const StepParams* p, unsigned elements) {
  for (unsigned t = 0; t < elements; ++t)
    fdtd_e_body(ex, ey, ez, hx, hy, hz, mat, tab, pal, psi, p, t);
}
// The E half-step with the pole terms over `elements` nodes.
void run_fdtd_e_disp(float* ex, float* ey, float* ez, float* hx, float* hy, float* hz, const unsigned* mat,
                     const float* tab, const float* pal, float* psi, const float* dc, float* ds,
                     const StepParams* p, unsigned elements) {
  for (unsigned t = 0; t < elements; ++t)
    fdtd_e_disp_body(ex, ey, ez, hx, hy, hz, mat, tab, pal, psi, dc, ds, p, t);
}
// The ports over `elements` ports.
void run_fdtd_ports(float* ex, float* ey, float* ez, const unsigned* mat, const float* pal, float* words,
                    const StepParams* p, unsigned elements) {
  for (unsigned t = 0; t < elements; ++t)
    fdtd_ports_body(ex, ey, ez, mat, pal, words, p, t);
}
// The counter (one element).
void run_fdtd_counter(float* words, unsigned elements) {
  for (unsigned t = 0; t < elements; ++t)
    fdtd_counter_body(words, t);
}
// One phasor sample over `elements` channels.
void run_fdtd_accum(const float* ex, const float* ey, const float* ez, const float* hx, const float* hy,
                    const float* hz, const unsigned* list, float* acc, const float* trig, const AccumParams* a,
                    unsigned elements) {
  for (unsigned t = 0; t < elements; ++t)
    fdtd_accum_body(ex, ey, ez, hx, hy, hz, list, acc, trig, a, t);
}
}
#endif
