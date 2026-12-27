# Decoder test

Much of the box was written without the radio at hand, so the readers need a
check of their own. The **decoder test** takes one recording you already have
and runs every digital reader on it: the system identifier (which names the
mode from the signal), and the DMR, TETRA and TETRAPOL readers. It shows what
each one found, and it can keep that result as the expected one. A later run on
the same recording says whether a reader now finds less than it did, so a change
that made a reader worse is caught before it ships.

It is on the **Decoders** page. Receive only: it reads a recording, never the
air, and the result it keeps holds counts and read shares only — never network
names, frequencies or who was on the air — so it is safe to keep and to compare.

## What it runs

| Reader | What it reports |
|--------|-----------------|
| System identifier | the mode it reads from the signal (DMR, P25, TETRA, TETRAPOL, NXDN/dPMR, MPT1327, analogue) |
| DMR | channels decoded, networks seen, and the lowest read share |
| TETRA | carriers decoded, networks seen, read share and modulation quality |
| TETRAPOL | carriers decoded, networks seen, and the lowest read share |

The **read share** is the share of the signalling a reader could read (its
check sums passed). A reader that cannot run on a recording — too narrow, no
signal of that kind — says so and does not stop the others.

## Making a recording

The test reads a SigMF recording from the data folder. Make one with the
recorder, the workbench, or a scheduled run. Recording outside the amateur
bands needs the test mode or the permanent switch, the same gate as recording
clear calls (see [clear-traffic.md](clear-traffic.md)); the decoder test itself
only reads a recording that already exists.

## Keeping a baseline and comparing

Save a result as the expected one for a recording, and every later run compares
against it. A reader that decodes fewer channels or carriers, sees fewer
networks, or drops its read share is flagged. The identifier is flagged when it
names a different mode. The saved result lives under `decoder-tests/` in the
data folder.

## From the command line

```
sdrbox decodertest list                          # SigMF recordings, and which have a baseline
sdrbox decodertest run recordings/pol.sigmf-meta # run every reader and compare with the expected
sdrbox decodertest run recordings/pol.sigmf-meta --save   # keep this result as the expected one
```

The readers it drives are the `sdrdsp` panel commands `dmr-networks`,
`tetra-scan`, `tetrapol-scan` and the `trunk-id` identifier; they can also be
run one at a time with `python3 -m sdrdsp.panel`.
