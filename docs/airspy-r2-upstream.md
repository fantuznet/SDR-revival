# Airspy R2 after rc10-6

The [published R2 release](https://github.com/airspy/airspyone_firmware/releases/tag/v1.0.0-rc10-6)
from 8 May 2020 is the reference for the [SDR-revival lab](../firmware/airspy-r2/README.md).
The [upstream comparison](https://github.com/airspy/airspyone_firmware/compare/400818502ffe782d81d561122f3e4b73390564d7...cf1a37440d40e4229e9b474077e9fdd56f4926b1)
contains eight additional commits through 6 October 2021, including a
side branch written earlier. The preview retains the released R820T tuning
algorithm, both Si5351 tables, sample rates and two packing modes.

| Upstream commits | What changed | Implication for the R2 |
| --- | --- | --- |
| [4ddd73b6c8](https://github.com/airspy/airspyone_firmware/commit/4ddd73b6c848af1dbda8d4b79541c9e778a477f8) | M0 accepts packing selector 2 | The M4 still produces ordinary packed samples. Keep the USB interface at 0 and 1. |
| [3685715d6f](https://github.com/airspy/airspyone_firmware/commit/3685715d6f229f685fee25e1ee1c7a2fcf989530) | Shift and subtract in the tuner PLL, revised clock tables | Test reference rounding independently of clock generation. |
| [60ad9da706](https://github.com/airspy/airspyone_firmware/commit/60ad9da70631597b20ea6ef605f70e3fc936e2f9) | Combined tuning loop and divider check | Low-frequency rejection can leave the host unaware of a failed tune. |
| `0b818d51d1`, `ee18414b4e`, `8a60e3759e` | Merges | Count the resulting changes once. |
| [21ce1f5575](https://github.com/airspy/airspyone_firmware/commit/21ce1f557529091e62c565e3dd1b1ad97256c31b), [cf1a37440d](https://github.com/airspy/airspyone_firmware/commit/cf1a37440d40e4229e9b474077e9fdd56f4926b1) | Windows and Linux build dependencies and Python bootstrap | The lab uses its pinned build inputs. The final tuner file matches `60ad9da706` byte for byte. |

## What the host can observe

Despite the reference to timestamps in the first commit message, the
[USB handler](https://github.com/airspy/airspyone_firmware/blob/cf1a37440d40e4229e9b474077e9fdd56f4926b1/airspy_m0/airspy_usb_req.c#L416-L424)
only relaxes an upper bound. The [M4 selector](https://github.com/airspy/airspyone_firmware/blob/cf1a37440d40e4229e9b474077e9fdd56f4926b1/airspy_m4/airspy_m4.c#L219-L230)
treats every nonzero value alike. The [packer](https://github.com/airspy/airspyone_firmware/blob/cf1a37440d40e4229e9b474077e9fdd56f4926b1/airspy_m4/airspy_m4.c#L496-L503)
still fills all 6,144 bytes with 4,096 twelve-bit samples. There is no
transmitted timestamp, sample index or GPS epoch. A shared 10 MHz reference
alone cannot align the first sample of two receivers.

A successful USB transaction also cannot establish that the tuner reached
the requested frequency. At a 1.25 MHz intermediate frequency (IF), the
lowest RF frequency inside the modeled divider limits is 26,406,250 Hz.
At 24 MHz RF, the released code and `3685715d6f` select division by 64
outside those limits. The [later tuner code](https://github.com/airspy/airspyone_firmware/blob/cf1a37440d40e4229e9b474077e9fdd56f4926b1/common/r820t.c#L486-L604)
rejects that setting after calling the tracking filter, with the previous
frequency still cached. The [USB handler](https://github.com/airspy/airspyone_firmware/blob/cf1a37440d40e4229e9b474077e9fdd56f4926b1/airspy_m0/airspy_usb_req.c#L537-L542)
acknowledges the request anyway. At 5 MHz IF, all three accept 24 MHz.

Outside the comparison band, a local oscillator (LO) request of
1,950,000,001 Hz makes all three select division by four after 32-bit
wraparound. A future tuner change should validate RF + IF and the divider
using wide arithmetic before touching the filter, then propagate any
failure to the host. A register model cannot establish actual RF lock.

## R820T precision and processor work

The [native test](../firmware/airspy-r2/tests/compare_pll.py) compiles the
upstream tuning functions with simulated filter and register writes. Each
case starts at a cached 100 MHz and empty registers. It tests 3,643 RF/IF
pairs per correction, spanning 24 to 1,800 MHz at both R2 IFs. The sweep
combines one staggered point per MHz, 14 examples and probes at divider
boundaries and one hertz either side. Of these, 3,638 pairs have a divider
D in 2, 4, 8, 16, 32 or 64 that puts D × (RF + IF) between 1.77 and
3.90 GHz. Both later revisions agree on those register settings.

The model decodes the PLL integer N and fractional word from the register
values. The absolute residual is the distance in hertz between the requested
LO and `(N + fraction / 65536) × corrected_reference / D`. Each valid pair
has equal weight. The reference follows the [internal clock correction](https://github.com/airspy/airspyone_firmware/blob/cf1a37440d40e4229e9b474077e9fdd56f4926b1/common/airspy_core.c#L483-L499)
with integer truncation after adding half. The external clock path skips it.

| Correction (ppb) | Reference (Hz) | Mean absolute residual, rc10-6 (Hz) | Both later revisions (Hz) | Pairs with increased error |
| ---: | ---: | ---: | ---: | ---: |
| −1,040 | 24,999,975 | 32.258 | 43.548 | 1,020 |
| −1,000 | 24,999,976 | 32.088 | 32.088 | 0 |
| 0 | 25,000,000 | 32.132 | 32.132 | 0 |
| +1,000 | 25,000,025 | 32.090 | 43.222 | 1,021 |
| +1,040 | 25,000,026 | 32.084 | 32.084 | 0 |

For odd integer-Hz references, halving and doubling in the newer code
discards one hertz before quantisation. At +1,000 ppb the largest residual
increases from 97.492 to 167.290 Hz. All other pairs in each row are
unchanged. At nominal reference, the sigma-delta enable bit differs for
20 settings with the same ideal frequency. Spur levels remain unmeasured.

The [Cortex-M0 replay](../firmware/airspy-r2/tests/count_pll.py) checks
every tenth sorted point plus the named examples, keeping 387 valid pairs
at each of 0 and ±1,000 ppb. All 3,483 returns and register comparisons
matched native C. With Arm GCC 14.2.1 at `-Os` and Unicorn 2.1.4, the
mean instruction counts at nominal reference were 294.39, 310.64 and
309.87 in revision order. Both revisions remove software division. Counts
include simulated writes and exclude firmware link-time optimisation,
bus timing and oscillator settling. They cannot predict tune time or USB
throughput.

## Si5351 clock plans

The [revised R2 tables](https://github.com/airspy/airspyone_firmware/blob/3685715d6f229f685fee25e1ee1c7a2fcf989530/common/airspy_nos_conf.c)
change one register for the internal source and eight for CLKIN.
Register 23 enables integer feedback for PLL B on the internal path.
With 10 MHz CLKIN, registers 22 and 23 enable integer feedback on both
PLLs. Registers 29 and 37 change the multipliers, 44 and 45 change CLK0
and 91 and 92 change CLK7.

| External reference path | rc10-6 and preview | Later upstream | Output |
| --- | --- | --- | --- |
| CLK0, tuner | 900 MHz ÷ 18 ÷ 2 | 800 MHz ÷ 4 ÷ 8 | 25 MHz |
| CLK7, processor | 880 MHz ÷ 22 ÷ 2 | 640 MHz ÷ 8 ÷ 4 | 20 MHz |

Both plans depend on a working input. The table differences alone cannot
explain a failure before USB enumeration. The [startup tests](../firmware/airspy-r2/NO_FLASH.md#linked-preview-startup)
check the selected input and required locks at existing observation points.
A physical comparison would need independent startup, phase noise, spur
and lock measurements with the other settings held constant.

## Reproducing the comparison offline

From `firmware/airspy-r2`, use the [lab toolchain](../firmware/airspy-r2/README.md).
Set `upstream` to a local checkout of `airspy/airspyone_firmware` with
the four revisions available. Only the named C files are extracted. Each
script checks the source SHA-256 before compiling a revision.

```sh
set -eu
sources=$(mktemp -d)
for revision in 400818502f 3685715d6f 60ad9da706 cf1a37440d; do
    git -C "$upstream" show "$revision:common/r820t.c" > "$sources/r820t-$revision.c"
done
python3 -B tests/compare_pll.py "$sources"
PYTHONPATH="$work/emulator" python3 -B tests/count_pll.py "$sources"
```

CI runs the stock replay against the source already verified by the build.
The additional revisions are optional offline comparison inputs. No test
requires a receiver, USB access or a write to a clock or radio.
