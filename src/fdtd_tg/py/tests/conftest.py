"""Fixtures of the TinyGPU helper's tests: one kernel cache per session (the reference library is built once),
and the @tinygpu scenarios skipped unless an eGPU run was asked for (EMFDTD_TINYGPU_TESTS=1)."""

import os
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # support.py
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))  # the tinygpu_helper package


@pytest.fixture(scope="session")
def kernel_cache(tmp_path_factory):
    """The kernel cache: $EMFDTD_TINYGPU_CACHE (where setup put the eGPU's cubins) or a fresh session folder;
    the reference library is built into it once."""
    env = os.environ.get("EMFDTD_TINYGPU_CACHE")
    path = pathlib.Path(env) if env else tmp_path_factory.mktemp("tinygpu-cache")
    from tinygpu_helper import kernels

    kernels.reference_library(path)
    return path


def pytest_collection_modifyitems(config, items):
    """Skips the @tinygpu scenarios unless EMFDTD_TINYGPU_TESTS=1 (they need an eGPU, tinygrad and compiled
    kernels)."""
    if os.environ.get("EMFDTD_TINYGPU_TESTS") == "1":
        return
    skip = pytest.mark.skip(reason="needs an eGPU: set EMFDTD_TINYGPU_TESTS=1 and EMFDTD_TINYGPU_PYTHON")
    for item in items:
        if "tinygpu" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def no_close_failures():
    """Every scenario starts and ends with no recorded close failure (quiesce.CLOSE_FAILURES is process-wide
    state: a scenario whose close failed must not fail the next one's unload)."""
    from tinygpu_helper import quiesce as Q

    del Q.CLOSE_FAILURES[:]
    yield
    del Q.CLOSE_FAILURES[:]


@pytest.fixture(autouse=True)
def apple_silicon_host(monkeypatch):
    """Every scenario runs as if on an Apple silicon Mac, whatever machine runs the suite: on an Intel Mac
    (Darwin x86_64) the helper refuses to open a card without guard_card_access (overrides.is_intel_mac),
    which made 47 scenarios that install overrides without the guard fail there (the mbp-intel review of
    cb10c51).
    The Intel scenarios pass host= explicitly and are not affected."""
    import platform

    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
