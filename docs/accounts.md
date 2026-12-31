# Logins and roles for people who share a box

A home box needs none of this: one token opens the dashboard, as before. When several
people share a box, for example in a club, each can have a login of their own. What they
may do depends on their role, and transmitting is tied to a named person.

Nothing changes until the first account exists, and the box goes back to its token when
the last one is removed.

## Start with yourself

```bash
sudo sdrbox user add max --role admin
```

This prints a password for the first login. The dashboard then asks for a name and a
password, and at that first login for a password of your own (at least 10 characters).
No restart is needed. Add the others on the **System** page, panel **People**, or with
the same command.

The panel shows each new password once. Pass it on in person or by phone. Until it is
used, whoever has seen it can log in with it.

## What each role may do

| | viewer | operator | admin |
| --- | --- | --- | --- |
| See maps, decodes, coverage, reports | yes | yes | yes |
| Pager texts, recorded calls and their texts, the output of a decoder | no | yes | yes |
| Start and stop stations, book radios, live spectrum, scan, record | no | yes | yes |
| Delete recordings, edit stations, position, automation, clock settings, backups, test mode for calls | no | no | yes |
| Add and remove people | no | no | yes |
| Transmit | only if granted | only if granted | only if granted |
| Stop a transmission | yes | yes | yes |

- The live spectrum counts as operating, because it takes a radio.
- Editing stations and backups also need `serve --allow-edit`, as without accounts.
- What a viewer may not see is left out by the server: in the live feed, the message log
  and its CSV file, the tracks and the page of the other boxes. It is not only hidden.
- Controls that you may not use are greyed out. Point at one, or press it, to read which
  role it needs.
- "Started by" and the bookings in
  [Who gets which radio](radio-plan.md) show the name of the person.

A change of role, a new password, switching off and removing count at once, also for pages
that are open.

## Who may transmit

This right is not part of a role, not even of admin. It is given on the box itself, with
the person's own callsign:

```bash
sudo sdrbox user transmit anna --callsign HB9XYZ
sudo sdrbox user transmit anna --revoke
```

- It is one more condition. The transmit switch, the station's licence, the band limits,
  the GPS check and the typed callsign all stay ([transmit.md](transmit.md)).
- The **station's** callsign goes on the air. The audit log adds the person and their own.
- Only the person who armed a transmission can send it. If they lose the right, their
  transmission or beacon stops.
- The box cannot check a licence. Whoever gives the right says that this person holds one.
- **The token does not transmit on a box with accounts**, because it does not say who is
  there. You need an account with the right, too.
- The right belongs to one account. Somebody who gets the same name later does not have it.
- A new password for a person who may transmit is made on the box only
  (`sudo sdrbox user password anna`). Otherwise an admin could log in as them.

This covers the dashboard. Whoever has a shell on the box and may use the radios can
start `sdrdsp tx-test` or another program there, as before.

## The token stays

The [login token](dashboard.md#login-token) still opens everything except the transmitter.
Programs, monitoring and paired boxes go on working, and nobody can be locked out. On the
login form it is behind **Use the box token instead**.

So keep it to the people who look after the box: it is worth as much as an admin. The
[touch kiosk](kiosk.md#login-token) logs in with it by itself. On a screen that everybody
can touch, log in as a viewer instead.

## The command

| Command | What it does |
| --- | --- |
| `sudo sdrbox user list` | who has an account, their role, and who may transmit |
| `sudo sdrbox user add <name> --role viewer` | a new account (`viewer`, `operator` or `admin`; viewer if left out); prints the password for the first login |
| `sudo sdrbox user role <name> operator` | another role |
| `sudo sdrbox user password <name>` | a new password for the first login, for somebody who forgot theirs |
| `sudo sdrbox user off <name>` | no login any more |
| `sudo sdrbox user on <name>` | the login works again |
| `sudo sdrbox user transmit <name> --callsign <call>`, `--revoke` | see above |
| `sudo sdrbox user remove <name>` | remove the account |

The last account can only be removed here, not in the browser: after that the token may
transmit again. The panel lists the last changes of accounts and who made them.

## Where it is kept

| File | Owner | Holds |
| --- | --- | --- |
| `/var/lib/sdrbox/accounts.json` | the dashboard, 0600 | names, roles, password hashes, the last 200 changes |
| `/etc/sdrbox/transmitters.json` | root, 0640 | who may transmit, by the number of the account |

- Passwords are kept as scrypt hashes with 32 MiB for each check (N=2^15, r=8, p=3), a
  setting from OWASP's list. At most two are checked at a time, so a Raspberry Pi can keep
  up with its decoders.
- After five wrong passwords, an address has to wait before each further try, up to a
  minute. Behind a reverse proxy everybody comes from one address and shares that wait.
- If the accounts file is damaged, nobody can log in by name and nobody transmits. The
  token still works, and the People panel says what is wrong. The file stays as it is:
  restore it from a backup.
- `sdrbox backup` includes both files. Restoring an old backup also brings back people and
  rights that were removed since: check `sudo sdrbox user list` afterwards. A
  [profile](storage-and-profiles.md) leaves them out, unless you add `--with-secrets`.

The right to transmit protects against people at the dashboard. It does not protect
against somebody who has taken over the sdrbox service or the box itself.

## What is not there

Two-factor login, rights for single radios, LDAP or another directory, and signing up by
e-mail. OpenWebRX+ keeps users of its own (`openwebrx admin`), and its page is not closed
by these logins. [Keys between boxes](fleet.md#who-trusts-whom) are unchanged.

Accounts were tested with simulated radios and transmitters only so far.
