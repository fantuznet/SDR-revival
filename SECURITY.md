# Security policy

SDR box controls local hardware, starts decoder processes, exposes a web API
and can be configured to transmit. Treat a reported security defect as an
operational issue even when the default deployment is a private network.

Use this policy for vulnerabilities that could cross a trust boundary, expose
credentials or private data, execute unintended commands, enable unintended
radio transmission, exhaust a shared resource, or compromise a published
artifact. Report ordinary defects and feature requests through the public
[issue tracker](https://github.com/fantuznet/SDR-revival/issues) without
including secrets or vulnerability details.

## Supported versions

Security fixes are made on `main` and released in the newest stable version.
Only that newest release receives security fixes.

| Version | Security support |
| --- | --- |
| Latest stable GitHub release | Supported |
| Older releases | Not supported |
| `main` and pre-releases | Development and testing; not stable deployments |

When a fix is published, upgrade to the release identified in the advisory.
Do not assume that a source checkout or a moved package from an older release
contains the same fix.

## Report a vulnerability privately

Use GitHub's
[private vulnerability report](https://github.com/fantuznet/SDR-revival/security/advisories/new).
The report and follow-up discussion are visible only to the reporter and the
repository's security managers. Do not put vulnerability details,
proof-of-concept code, secrets or affected-host information in a public issue,
pull request, discussion, commit message or CI artifact.

If the private form is temporarily unavailable, open a detail-free public
issue titled `Security contact request`. Include no technical details; a
maintainer will arrange a private channel. This fallback is for establishing
contact, not for submitting the report itself.

Include only what is needed to reproduce and assess the report:

- affected version or full commit ID;
- operating system, installation method and whether the service is reachable
  beyond localhost;
- the trust boundary crossed and the least-privileged account required;
- concise reproduction steps and observed impact;
- whether the behavior still occurs with simulated devices or a generated
  recording, when that can be tested safely;
- a suggested fix, if you have one.

Never attach dashboard tokens, passwords, private keys, complete backup or
profile archives, precise home locations, callsigns that should remain
private, or raw recordings containing private traffic. `sdrbox doctor`
redacts common secret fields, but review its report before sharing it.

The maintainers aim to acknowledge a report within 3 working days, provide an
initial assessment within 7 working days, and coordinate a fix and disclosure
timeline according to severity. These are response targets, not a warranty.
The initial assessment should confirm scope, severity, affected versions and
the next expected update. Please keep all follow-up in the private advisory
unless a maintainer explicitly agrees on another channel.

## Safe testing boundaries

Test only systems, accounts, radios and networks that you own or are expressly
authorized to assess. Use simulated devices or recordings where they can
demonstrate the issue. Do not transmit over the air, interfere with radio or
network services, collect private traffic, access other users' data, degrade a
public service, or retain secrets beyond what is necessary to report the
problem. Stop and report privately if testing could affect safety or
availability.

## Disclosure and releases

Please keep the report private until a fixed release is available and users
have had a reasonable opportunity to update. The advisory should credit the
reporter unless they prefer otherwise, identify affected versions, describe
practical mitigations and link the fixing commit and release.

Releases produced by the current workflow publish `SHA256SUMS`, a
machine-readable `RELEASE-MANIFEST.json` and an SPDX JSON SBOM. Release
checksums detect
accidental corruption; the build-provenance attestations additionally bind
artifact digests to this repository's GitHub Actions workflow. Verify a
downloaded asset with:

```bash
gh attestation verify PATH --repo fantuznet/SDR-revival
```

[Security and release integrity](docs/release-integrity.md) has the whole procedure, what is
signed on each platform, and which checks run before a release. A manifest,
SBOM or attestation describes provenance and contents; it does not prove that
the software is vulnerability-free.

Profiles, backups, firmware and package artifacts from another party remain
untrusted input even when their internal checksums are valid: their author can
recompute those checksums.

## Deployment boundary

The documented default is a host or trusted local network, not direct Internet
exposure. Use a dashboard token, a firewall and a VPN or authenticated TLS
reverse proxy for remote access. Keep transmit support disabled unless it is
needed and legally permitted. A generated self-signed certificate encrypts
traffic but does not establish server identity until an operator verifies or
pins it. SoapyRemote has no application-layer authentication and must remain
limited to explicit trusted peers behind the supplied firewall and preferably
a VPN. See [Security and backups](docs/security.md).
