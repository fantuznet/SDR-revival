# winget manifest schemas

Unchanged copies of `schemas/JSON/manifests/v1.28.0/` from
[microsoft/winget-cli](https://github.com/microsoft/winget-cli), commit
`3cd30920bb9b603bf350f92ec8578a9be9d68543`, under the MIT license in
`LICENSE`. `tests/release/test_winget.py` checks the manifests of
`packaging/windows/winget.py` against them without the network.

The version to use is the one the pull request template of
[microsoft/winget-pkgs](https://github.com/microsoft/winget-pkgs) names. For a
newer one, replace the three files and change `SCHEMA` in `winget.py`.
