SDR box live USB
================

This small drive (SDRBOXCFG) is part of the SDR box live stick.

  sdrbox-credentials.txt   password and/or SSH key for the user "sdr"
                           (read at every live boot and by the installer)

Boot menu:
  Try ...                        live system, nothing kept
  Try with persistence           keeps changes on the stick, once you have
                                 run "sudo sdrbox-live persistence" (or used
                                 the desktop icon "Keep changes on this stick")
  Try, copied to RAM             the stick can be removed after boot
  Install SDR box to a disk      text installer; asks before it erases a disk

Dashboard: http://<address shown on the console>:8080 from your LAN.
Docs: https://github.com/fantuznet/sdr-revival/blob/main/image/README.md
