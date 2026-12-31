# Updates with apt

Every release of the SDR box is also in a signed apt repository on the project's website. A
box that knows it gets new versions like every other package, with `apt upgrade`.

It serves Debian 13 and Ubuntu 26.04, on PCs (amd64) and on a Raspberry Pi with a 64-bit
system (arm64). It holds the last five releases, each with `sdr-box`, `sdrbox`, `sdrdsp` and
`sdrdsp-vulkan`. Builds between releases are not in it.

## Turn it on

The Raspberry Pi and live images made after release 0.30.0 have it on already.

**The box runs a version after 0.30.0:** key and source came with the `sdrbox` package.

```bash
sudo cp /usr/share/sdrbox/sdr-box.sources /etc/apt/sources.list.d/
sudo apt update
```

**An older version, or none yet:** get both files from the website.

```bash
sudo apt install curl gnupg
sudo curl -fsSo /usr/share/keyrings/sdr-box-archive-keyring.asc https://fantuznet.github.io/SDR-revival/apt/sdr-box-archive-keyring.asc
sudo curl -fsSo /etc/apt/sources.list.d/sdr-box.sources https://fantuznet.github.io/SDR-revival/apt/sdr-box.sources
gpg --show-keys --with-fingerprint /usr/share/keyrings/sdr-box-archive-keyring.asc
sudo apt update
```

The line with `gpg` is a check. It must show this fingerprint:

```text
2D80 0A8B AB9E 30AC 4C9D  BC3B 1853 8579 B3EC 8588
```

## Update

```bash
sudo apt update && sudo apt upgrade
```

- Read the [release notes](https://github.com/fantuznet/SDR-revival/releases) first.
- The dashboard restarts, and a recording that sdrbox runs can be interrupted.
- When a new version brings another `/etc/sdrbox/stations.yaml` and you edited yours, apt
  asks. Keep your own, which is the answer it suggests.
- Nothing is installed by itself: the
  [automatic security updates](security.md#updates) take only the
  distribution's own packages.

`apt upgrade` renews the packages and nothing else. OpenWebRX+ and the aircraft map (containers),
decoders built from source and the scripts in your checkout stay as they are. For those, go to the
same release in the checkout and [run the installer](install.md#update-to-the-next-stable-release).
The installer always puts in the build of its checkout, so running it from an older one takes the
packages back to that version.

## A new installation

On a PC, start with [the installer](install.md#install-a-stable-release), which sets up more than
the packages, and turn the repository on afterwards. For the packages alone, on Ubuntu with
`universe` enabled (on Debian, `contrib` adds the bladeRF firmware):

```bash
sudo apt install sdr-box
```

## Go back a version, or turn it off

```bash
apt-cache policy sdrbox                                                # versions on offer
sudo apt install sdr-box=0.30.0 sdrbox=0.30.0 sdrdsp=0.30.0            # one of them
sudo rm /etc/apt/sources.list.d/sdr-box.sources && sudo apt update     # turn it off
```

Removing the `sdrbox` package also removes the source, because its key goes with the package.
Going back to 0.30.0 or older takes only the key away, since those packages don't have it: get
it again with the first `curl` line [above](#turn-it-on), or `apt update` reports an error.
The `.deb` files of every release stay on the
[release page](https://github.com/fantuznet/SDR-revival/releases) for an installation by hand.

## What the signature covers

apt accepts the package lists only with a signature of the project's key, and each package only
with the checksum from those lists. A changed or damaged file is refused, whoever serves it. The
source names the key in `Signed-By`, so the key counts for this repository alone.

Before the packages are signed, the workflow compares each one with the digest that GitHub recorded
at the release and with its
[build attestation](releasing.md#what-a-release-contains). So the
key only ever signs files that the Release workflow built from a tag.

What it can't do: the lists carry no expiry date, so somebody who controls the connection and
GitHub's certificate could hold back an update. The key itself lives at GitHub. Whoever can change
the workflows on `main` can sign.

## For the maintainer

### How it is published

[`pages.yml`](../.github/workflows/pages.yml) builds the website on every push to `main` and at the
end of every release. A deployment replaces the whole website, so each one builds the repository
again with [`scripts/ci/apt_repo.py`](../scripts/ci/apt_repo.py), in three jobs:

1. **Fetch and verify** downloads the packages of the newest releases. It has no key, so it can
   also be started by hand on a branch.
2. **Build and sign** is the only job that sees the key. It installs nothing.
3. **Build and check the site** adds the result as `/apt`.

If one fails, nothing is deployed and boxes keep using what is there. A release withdrawn on
GitHub (deleted, or marked as a pre-release) leaves the repository at the next deployment: start
**Actions → Demo website → Run workflow**. Boxes that installed it keep it until a newer one is out.

### The signing key

One Ed25519 key without a passphrase and without an end date, used for nothing else:

- The private half is the secret `APT_SIGNING_KEY` of the environment `apt-signing`, which only
  `main` may use (**Settings → Environments**). As a plain repository secret, a workflow on any
  branch could read it. A copy belongs in the maintainer's password manager.
- The public half is
  [`packaging/apt/sdr-box-archive-keyring.asc`](../packaging/apt/sdr-box-archive-keyring.asc).
  The signing job stops when the two don't belong together.

It is made like this:

```bash
bash -c '
export GNUPGHOME=$(mktemp -d)
gpg --batch --quiet --passphrase "" --quick-gen-key "SDR box packages" ed25519 sign never
umask 077
gpg --armor --export-secret-keys > ~/sdr-box-apt-PRIVATE.asc
gpg --armor --export > ~/sdr-box-apt-public.asc
rm -rf "$GNUPGHOME"
'
```

**To change it in peace**, put the new public key into the file next to the old one, release, and
give the boxes time to update. Then change the secret. After the next release, take the old one out.

**If it leaked**, change the secret and the file at once and release. `apt update` then fails on
every box until its owner fetches the new key as under [Turn it on](#turn-it-on), so say so in
the release notes.
