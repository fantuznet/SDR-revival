"""Environment context: earthquakes, lightning, storms, space weather, ionosondes.

sources.py fetches and normalises open data, store.py caches it, analyse.py
tests whether what the radios hear (noise floor, detections, decodes) moves
with it, honestly: every correlation comes with a shuffle test so chance
patterns are not mistaken for physics. cli.py is `sdrdsp context`.
"""
