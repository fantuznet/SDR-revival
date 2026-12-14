"""Weak signals in heavy noise: correlation, integration and noise rejection.

detect.py holds the methods (numpy only), scene.py simulates a scene for
each one and checks the answer, cli.py is `sdrdsp weak`. docs/weak-signals.md
explains when each method helps and what gain to expect.

Everything here only receives and analyses samples.
"""

from .detect import (
    align_and_combine,
    blank_impulses,
    ca_cfar,
    carrier_search,
    coherence,
    coincidence,
    cyclic_spectrum,
    fold,
    matched_filter,
    pfa_threshold,
    spectral_kurtosis,
)

__all__ = [
    "align_and_combine",
    "blank_impulses",
    "ca_cfar",
    "carrier_search",
    "coherence",
    "coincidence",
    "cyclic_spectrum",
    "fold",
    "matched_filter",
    "pfa_threshold",
    "spectral_kurtosis",
]
