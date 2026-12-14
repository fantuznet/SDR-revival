"""RF-pollution map: noisy and quiet places from open data, and where to put receivers.

sources.py reads OpenStreetMap (Overpass), transmitter lists, OpenCelliD and
WiGLE exports; model.py turns them into noise layers (ITU-R P.372 land use,
power lines and railways, in-band transmitters, front-end overload) and
suggests quiet sites and TDOA node layouts; cli.py is `sdrdsp rfmap`.
"""
