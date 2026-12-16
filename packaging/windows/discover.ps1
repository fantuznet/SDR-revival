# Lists the newest Windows assets of decoder projects with GitHub's sha256
# digests, to fill decoders.json by hand. Not used by the build itself.
param([string]$Token = $env:GITHUB_TOKEN)
$ErrorActionPreference = 'Stop'
$repos = 'merbanan/rtl_433', 'jvde-github/AIS-catcher', 'wb2osz/direwolf', 'gvanem/Dump1090',
         'EliasOenal/multimon-ng', 'TLeconte/acarsdec', 'wiedehopf/readsb', 'SatDump/SatDump',
         'f00b4r0/acarsdec', 'szpajder/dumpvdl2', 'antirez/dump1090'
$headers = @{ 'User-Agent' = 'sdrbox-ci'; 'Accept' = 'application/vnd.github+json' }
if ($Token) { $headers.Authorization = "Bearer $Token" }
foreach ($r in $repos) {
  try {
    $rel = Invoke-RestMethod -Headers $headers "https://api.github.com/repos/$r/releases/latest"
  } catch {
    Write-Output "$r : no release ($($_.Exception.Message))"
    continue
  }
  Write-Output "$r  tag=$($rel.tag_name)"
  foreach ($a in $rel.assets) {
    if ($a.name -match '(?i)win|w64|x64|\.exe$|msvc|mingw') {
      Write-Output ("    {0}  {1}  {2}" -f $a.name, $a.size, $a.digest)
    }
  }
}
Write-Output "busybox-w32 (frippery.org/files/busybox/SHA256SUM, 64-bit Unicode builds):"
(Invoke-WebRequest -UseBasicParsing https://frippery.org/files/busybox/SHA256SUM).Content -split "`n" |
  Where-Object { $_ -match 'w64u|64u' } | Select-Object -Last 6 | ForEach-Object { "    $_" }
