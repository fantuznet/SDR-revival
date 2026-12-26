"""The tests of tests/ and tests_ui/ use the code of their own checkout.

A computer can also have SDR box installed, often an older one. Whichever test
first imported that copy decided it for all tests behind it. So the checkout
goes to the front before any test is read, for the programs that tests start
too. Without a checkout around it (a copy of this folder alone, or the changed
copies of mutation testing), what is installed is used.
"""

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OWN = [
    str(folder)
    for folder, package in ((HERE.parent, "sdrdsp"), (HERE / "src", "sdrbox"))
    if (folder / package / "__init__.py").is_file()
]
if OWN:
    sys.path[:0] = OWN
    inherited = [os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else []
    os.environ["PYTHONPATH"] = os.pathsep.join([*OWN, *inherited])
if str(HERE.parent) in OWN:
    # The Windows bundle names its own copy here. Without it sdrbox takes the folder it is in.
    os.environ.pop("SDRBOX_SDRDSP_DIR", None)
