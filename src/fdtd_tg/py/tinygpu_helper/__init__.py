"""The TinyGPU back end's helper process (docs/tinygpu.md, docs/PLAN.md "TinyGPU back end"): runs the FDTD
step's CUDA kernels on an NVIDIA eGPU through tinygrad 0.14.0 and TinyGPU, or their plain-C++ build as a
hardware-free reference, for emfdtd's TinyGpuEngine (src/fdtd_tg). Python 3.9 compatible; the reference needs
no tinygrad."""
