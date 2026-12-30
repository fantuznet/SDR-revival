"""SDR box: GNU Radio receive chains, SigMF recording and a guarded TX test
for the RTL-SDR, Airspy R2, Airspy HF+, HackRF One and bladeRF x115 in one machine.

Run `python3 -m sdrdsp --help`. See gnuradio/README.md.
"""

import os

# The math library of the NumPy that pip installs wakes a thread on every core for each small
# product, and they wait for the next one with their cores busy: aircraft took 321 % of a core
# instead of 23 %. It reads this once, when NumPy is loaded.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

__version__ = "0.30.0"
