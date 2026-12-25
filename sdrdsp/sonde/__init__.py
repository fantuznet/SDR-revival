"""Weather balloons: the radiosondes weather services launch, by their own radio signal.

A radiosonde hangs under a balloon, rises to about 30 km in two hours and falls
back on a parachute. Once a second it sends its position, speed and
measurements for anyone to receive, on 400 to 406 MHz. This package reads the
Vaisala RS41, the one most services in Europe use, the Graw DFM and the
Meteomodem M10 and M20 (docs/inventions.md).
"""
