SDR box live USB
================

This small drive (SDRBOXCFG) is part of the SDR box live stick.

  sdrbox-credentials.txt   password and/or SSH key for the user "sdr"
                           (read at every live boot and by the installer)
  sdrbox-profile.tar.gz    optional: your stations and settings, applied at
                           every live boot (sudo sdrbox profile export --to-stick)

Boot menu:
  Try ...                        live system, nothing kept
  Try with persistence           keeps changes on the stick, once you have
                                 run "sudo sdrbox-live persistence" (or used
                                 the desktop icon "Keep changes on this stick")
  Try, copied to RAM             the stick can be removed after boot
  Install SDR box to a disk      text installer; asks before it erases a disk

Data disk: label a USB disk SDRBOX-DATA (sudo sdrbox storage prepare /dev/sdX1)
and recordings, captures and profiles go there instead of RAM.

Dashboard: https://<hostname shown on the console>:8080 from your LAN.
Verify the self-signed certificate fingerprint before trusting it.
Docs: https://github.com/fantuznet/sdr-revival/blob/main/image/README.md
      https://github.com/fantuznet/sdr-revival/blob/main/docs/storage-and-profiles.md
