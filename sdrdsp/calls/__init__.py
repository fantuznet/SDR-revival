"""Speech and texts of clear DMR and TETRA calls: record them, check them, make sound.

The network monitors (sdrdsp.dmr, sdrdsp.tetra, sdrdsp.netwatch) never open what
people say or write. This package does, for traffic the station may listen to, and keeps
two rules of its own:

- A call is kept only while its own signalling says that it is not encrypted. One
  word to the contrary, and the whole call is thrown away (dmr.py, tetra.py). There
  is no key and no cipher in this package.
- Only where listening is allowed: on the amateur bands, or where the person who
  runs the box has opened it, for a while or for good (permit.py).

docs/clear-traffic.md
"""
