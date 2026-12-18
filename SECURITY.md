# Security policy

SDR box controls local hardware, starts decoder processes, exposes a web API
and can be configured to transmit. Treat a reported security defect as an
operational issue even when the default deployment is a private network.

## Supported versions

Security fixes are made on `main` and released in the newest stable version.
Only that newest release receives security fixes. Older releases and source
checkouts are not supported once a fixed release is available.

## Request a private reporting channel

GitHub private vulnerability reporting is not currently enabled for this
repository, so its **Report a vulnerability** button is not available. Do not
put vulnerability details, proof-of-concept code, secrets or affected-host
information in a public issue. Instead, open a detail-free issue titled
`Security contact request`. A maintainer can then arrange a private channel;
the repository owner should replace this paragraph with the GitHub Security
Advisory route when private reporting is enabled.

Include only what is needed to reproduce and assess the report:

- affected version or full commit ID;
- operating system, installation method and whether the service is reachable
  beyond localhost;
- the trust boundary crossed and the least-privileged account required;
- concise reproduction steps and observed impact;
- a suggested fix, if you have one.

Never attach dashboard tokens, passwords, private keys, complete backup or
profile archives, precise home locations, callsigns that should remain
private, or raw recordings containing private traffic. `sdrbox doctor`
redacts common secret fields, but review its report before sharing it.

The maintainers aim to acknowledge a report within 3 working days, provide an
initial assessment within 7 working days, and coordinate a fix and disclosure
timeline according to severity. These are response targets, not a warranty.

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

Checksums detect accidental corruption; they do not authenticate an archive
whose author can recompute them. Profiles, backups, firmware and package
artifacts from another party must therefore be treated as untrusted input.

## Deployment boundary

The documented default is a host or trusted local network, not direct Internet
exposure. Use a dashboard token, a firewall and a VPN or authenticated TLS
reverse proxy for remote access. Keep transmit support disabled unless it is
needed and legally permitted. See [Security and backups](docs/security.md).
