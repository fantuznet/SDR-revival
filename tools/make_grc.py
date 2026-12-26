#!/usr/bin/env python3
"""Write the GNU Radio Companion flowgraphs in gnuradio/flowgraphs/.

The .grc files are the thing to open and edit in GRC; this script is how
they were first laid out, kept so they can be regenerated consistently.
After editing a flowgraph in GRC, just save it there; re-running this script
overwrites GRC edits.

    python3 tools/make_grc.py && make -C gnuradio check
"""

import itertools
from pathlib import Path

import yaml

OUT = Path(__file__).resolve().parent.parent / "gnuradio" / "flowgraphs"
GRC_VERSION = "3.10.9.2"


class Flowgraph:
    def __init__(self, fid, title, description, gui=True):
        self.fid, self.title, self.description, self.gui = fid, title, description, gui
        self.blocks, self.connections = [], []
        self._var_x = 200
        self._row = {}

    def var(self, name, value, comment=""):
        self._add(name, "variable", {"value": value, "comment": comment}, (self._var_x, 8))
        self._var_x += 150

    def param(self, name, label, value, ptype="eng_float", short=""):
        self._add(
            name,
            "parameter",
            {"label": label, "type": ptype, "value": value, "short_id": short, "hide": "none"},
            (self._var_x, 8),
        )
        self._var_x += 170

    def range(self, name, label, value, start, stop, step, hint):
        self._add(
            name,
            "variable_qtgui_range",
            {
                "label": label,
                "value": value,
                "start": start,
                "stop": stop,
                "step": step,
                "widget": "counter_slider",
                "rangeType": "float",
                "gui_hint": hint,
            },
            (self._var_x, 8),
        )
        self._var_x += 170

    def block(self, name, bid, params, row=0, col=None):
        col = self._row.get(row, 0) if col is None else col
        self._row[row] = col + 1
        self._add(name, bid, params, (16 + col * 232, 160 + row * 140))
        return name

    def _add(self, name, bid, params, xy):
        self.blocks.append(
            {
                "name": name,
                "id": bid,
                "parameters": {k: str(v) for k, v in params.items()},
                "states": {"coordinate": list(xy), "rotation": 0, "state": "enabled"},
            }
        )

    def chain(self, *names):
        for a, b in itertools.pairwise(names):
            self.connect(a, b)

    def connect(self, a, b, pa=0, pb=0):
        self.connections.append([a, str(pa), b, str(pb)])

    def write(self):
        doc = {
            "options": {
                "parameters": {
                    "author": "SDR box",
                    "title": self.title,
                    "description": self.description,
                    "id": self.fid,
                    "generate_options": "qt_gui" if self.gui else "no_gui",
                    "output_language": "python",
                    "run": "True",
                    "run_options": "prompt" if self.gui else "run",
                    "category": "[GRC Hier Blocks]",
                    "placement": "(0,0)",
                    "window_size": "(1000,1000)",
                    "max_nouts": "0",
                    "realtime_scheduling": "",
                    "sizing_mode": "fixed",
                    "thread_safe_setters": "",
                    "qt_qss_theme": "",
                    "copyright": "",
                    "comment": "",
                    "gen_linking": "dynamic",
                    "gen_cmake": "On",
                    "cmake_opt": "",
                    "hier_block_src_path": ".:",
                    "run_command": "{python} -u {filename}",
                },
                "states": {"coordinate": [8, 8], "rotation": 0, "state": "enabled"},
            },
            "blocks": self.blocks,
            "connections": self.connections,
            "metadata": {"file_format": 1, "grc_version": GRC_VERSION},
        }
        path = OUT / f"{self.fid}.grc"
        path.write_text(yaml.safe_dump(doc, sort_keys=False, width=100))
        return path


def waterfall(fg, src, fc, rate, hint, row=2):
    fg.block(
        "waterfall",
        "qtgui_waterfall_sink_x",
        {
            "type": "complex",
            "name": '""',
            "fftsize": 2048,
            "fc": fc,
            "bw": rate,
            "wintype": "window.WIN_BLACKMAN_hARRIS",
            "int_min": -120,
            "int_max": -20,
            "update_time": 0.05,
            "gui_hint": hint,
            "nconnections": 1,
            "legend": "True",
            "freqhalf": "True",
            "grid": "False",
            "axislabels": "True",
            "showports": "False",
        },
        row=row,
    )
    fg.connect(src, "waterfall")


def spectrum(fg, src, fc, rate, hint, row=2):
    fg.block(
        "spectrum",
        "qtgui_freq_sink_x",
        {
            "type": "complex",
            "name": '""',
            "fftsize": 2048,
            "fc": fc,
            "bw": rate,
            "wintype": "window.WIN_BLACKMAN_hARRIS",
            "ymin": -120,
            "ymax": -10,
            "average": "0.2",
            "update_time": 0.05,
            "gui_hint": hint,
            "nconnections": 1,
            "autoscale": "False",
            "legend": "True",
            "freqhalf": "True",
            "grid": "True",
            "ctrlpanel": "False",
            "axislabels": "True",
            "showports": "False",
            "label": "Relative Gain",
            "units": "dB",
            "tr_mode": "qtgui.TRIG_MODE_FREE",
            "tr_level": 0.0,
            "tr_chan": 0,
            "tr_tag": '""',
            "norm_window": "False",
        },
        row=row,
    )
    fg.connect(src, "spectrum")


def channel_to_audio(fg, src, mode, offset_expr, rate="samp_rate", row=1, squelch=True):
    """Channel select + resample to the channel rate, demod, volume, sound card."""
    chan_rate = 240000 if mode == "wbfm" else 48000
    cutoff = {"wbfm": 100e3, "nbfm": 6.5e3, "am": 4.5e3}[mode]
    fg.var("chan_rate", chan_rate, "rate after channel selection")
    fg.var("decim", f"max(1, int({rate} // chan_rate))", "whole-number first step")
    fg.block(
        "select",
        "freq_xlating_fir_filter_xxx",
        {
            "type": "ccf",
            "decim": "decim",
            "taps": f"firdes.low_pass(1.0, {rate}, {rate}/decim/2, "
            f"{rate}/decim - 2*min({cutoff * 1.6:g}, 0.45*chan_rate))",
            "center_freq": offset_expr,
            "samp_rate": rate,
        },
        row=row,
    )
    fg.block(
        "resample",
        "pfb_arb_resampler_xxx",
        {
            "type": "ccf",
            "rrate": f"chan_rate / ({rate} / decim)",
            "taps": "",
            "nfilts": 32,
            "atten": 80,
            "samp_delay": 0,
        },
        row=row,
    )
    fg.block(
        "chan_filter",
        "low_pass_filter",
        {
            "type": "fir_filter_ccf",
            "decim": 1,
            "interp": 1,
            "gain": 1,
            "samp_rate": "chan_rate",
            "cutoff_freq": cutoff,
            "width": cutoff * 0.25,
            "win": "window.WIN_HAMMING",
            "beta": 6.76,
        },
        row=row,
    )
    names = [src, "select", "resample", "chan_filter"]
    if squelch:
        fg.block(
            "sq",
            "analog_pwr_squelch_xx",
            {
                "type": "complex",
                "threshold": "squelch",
                "alpha": "1e-3",
                "ramp": 0,
                "gate": "False",
            },
            row=row,
        )
        names.append("sq")
    if mode == "wbfm":
        # The three blocks of analog_wfm_rcv, which cannot be told the de-emphasis.
        fg.var("deemph", "50e-6", "75e-6 in most of the Americas and South Korea")
        fg.block(
            "demod", "analog_quadrature_demod_cf", {"gain": "chan_rate/(2*math.pi*75e3)"}, row=row
        )
        fg.block(
            "audio_filter",
            "low_pass_filter",
            {
                "type": "fir_filter_fff",
                "decim": 5,
                "interp": 1,
                "gain": 1,
                "samp_rate": "chan_rate",
                "cutoff_freq": "22.5e3",
                "width": "1.5e3",
                "win": "window.WIN_HAMMING",
                "beta": 6.76,
            },
            row=row,
        )
        fg.block("deemphasis", "analog_fm_deemph", {"samp_rate": 48000, "tau": "deemph"}, row=row)
        names += ["demod", "audio_filter", "deemphasis"]
    elif mode == "nbfm":
        fg.block(
            "demod",
            "analog_nbfm_rx",
            {"audio_rate": 48000, "quad_rate": "chan_rate", "tau": "75e-6", "max_dev": "2.5e3"},
            row=row,
        )
        names.append("demod")
    else:
        fg.block(
            "agc",
            "analog_agc2_xx",
            {
                "type": "complex",
                "attack_rate": "0.1",
                "decay_rate": "1e-3",
                "reference": "1.0",
                "gain": "1.0",
                "max_gain": 65536,
            },
            row=row,
        )
        fg.block(
            "demod",
            "analog_am_demod_cf",
            {"chan_rate": "chan_rate", "audio_decim": 1, "audio_pass": 4000, "audio_stop": 4800},
            row=row,
        )
        fg.block(
            "dc_block", "dc_blocker_xx", {"type": "ff", "length": 256, "long_form": "True"}, row=row
        )
        names += ["agc", "demod", "dc_block"]
    fg.block(
        "volume_ctl",
        "blocks_multiply_const_vxx",
        {"type": "float", "const": "volume", "vlen": 1},
        row=row,
    )
    fg.block(
        "speaker",
        "audio_sink",
        {"samp_rate": 48000, "device_name": '""', "ok_to_block": "True", "num_inputs": 1},
        row=row,
    )
    names += ["volume_ctl", "speaker"]
    fg.chain(*names)


# --------------------------------------------------------------------- RX


def rx_fm_broadcast_rtlsdr():
    fg = Flowgraph(
        "rx_fm_broadcast_rtlsdr",
        "Broadcast FM, RTL-SDR",
        "RTL-SDR Blog V3 or NESDR: tune 88-108 MHz, waterfall, WBFM to the sound card.",
    )
    fg.var("samp_rate", "2.4e6")
    fg.range("freq", "Station (Hz)", "98.5e6", "87.5e6", "108e6", "100e3", "0,0,1,2")
    fg.range("gain", "RF gain (dB)", 30, 0, 49.6, 0.1, "1,0,1,1")
    fg.range("volume", "Volume", 0.5, 0, 2, 0.05, "1,1,1,1")
    fg.var("dev_args", "''", "e.g. 'serial=00000001' for one stick of two")
    # Tune 250 kHz off the station so the RTL's DC spike is not on top of it.
    fg.var("lo_offset", "250e3", "keeps the DC spike off the station")
    fg.block(
        "rtl",
        "soapy_rtlsdr_source",
        {
            "type": "fc32",
            "dev_args": "dev_args",
            "samp_rate": "samp_rate",
            "center_freq": "freq - lo_offset",
            "freq_correction": 0,
            "agc": "False",
            "gain": "gain",
            "bias": "False",
            "bufflen": 16384,
        },
        row=1,
    )
    channel_to_audio(fg, "rtl", "wbfm", "lo_offset", squelch=False)
    waterfall(fg, "rtl", "freq - lo_offset", "samp_rate", "2,0,1,2")
    return fg


def rx_nbfm_2m_airspy():
    fg = Flowgraph(
        "rx_nbfm_2m_airspy",
        "2 m NBFM, Airspy R2",
        "Airspy R2 parked mid 2 m band; pick any 12.5 kHz channel with the slider.",
    )
    fg.var("samp_rate", "2.5e6", "Airspy R2: 2.5e6 or 10e6")
    fg.var("center", "145.0e6", "radio tuned here; covers 143.75-146.25 MHz")
    fg.range("freq", "Channel (Hz)", "145.5e6", "144.0e6", "146.0e6", "12.5e3", "0,0,1,2")
    fg.range("gain", "Linearity gain (dB)", 15, 0, 21, 1, "1,0,1,1")
    fg.range("squelch", "Squelch (dB)", -50, -100, 0, 1, "1,1,1,1")
    fg.range("volume", "Volume", 0.5, 0, 2, 0.05, "3,0,1,1")
    fg.block(
        "airspy",
        "soapy_custom_source",
        {
            "driver": "'airspy'",
            "type": "fc32",
            "nchan": 1,
            "dev_args": "''",
            "stream_args": "''",
            "samp_rate": "samp_rate",
            "tune_args0": "''",
            "settings0": "''",
            "bandwidth0": 0,
            "antenna0": "'RX'",
            "center_freq0": "center",
            "freq_correction0": 0,
            "agc0": "False",
            "gain0": "gain",
            "dc_removal0": "True",
            "dc_offset0": 0,
            "iq_balance0": 0,
        },
        row=1,
    )
    channel_to_audio(fg, "airspy", "nbfm", "freq - center")
    waterfall(fg, "airspy", "center", "samp_rate", "2,0,1,2")
    return fg


def rx_am_airband_nesdr():
    fg = Flowgraph(
        "rx_am_airband_nesdr",
        "Airband AM, NooElec NESDR",
        "NESDR on the VHF airband (118-137 MHz), AM with AGC. Set dev_args to the stick's serial.",
    )
    fg.var("samp_rate", "2.4e6")
    fg.var("center", "125.0e6", "move in 2 MHz steps to cover 118-137 MHz")
    fg.var("dev_args", "'serial=00000002'", "set with rtl_eeprom -s 00000002")
    fg.range("freq", "Channel (Hz)", "124.8e6", "123.9e6", "126.1e6", "8.333e3", "0,0,1,2")
    fg.range("gain", "RF gain (dB)", 35, 0, 49.6, 0.1, "1,0,1,1")
    fg.range("squelch", "Squelch (dB)", -60, -100, 0, 1, "1,1,1,1")
    fg.range("volume", "Volume", 0.5, 0, 2, 0.05, "3,0,1,1")
    fg.block(
        "nesdr",
        "soapy_rtlsdr_source",
        {
            "type": "fc32",
            "dev_args": "dev_args",
            "samp_rate": "samp_rate",
            "center_freq": "center",
            "freq_correction": 0,
            "agc": "False",
            "gain": "gain",
            "bias": "False",
            "bufflen": 16384,
        },
        row=1,
    )
    channel_to_audio(fg, "nesdr", "am", "freq - center")
    waterfall(fg, "nesdr", "center", "samp_rate", "2,0,1,2")
    return fg


def rx_explorer_hackrf():
    fg = Flowgraph(
        "rx_explorer_hackrf",
        "Wideband explorer, HackRF One",
        "HackRF (PortaPack in HackRF mode): 1 MHz-6 GHz, up to 20 MHz wide, spectrum + waterfall.",
    )
    fg.var("samp_rate", "10e6", "2e6 to 20e6")
    fg.range("freq", "Centre (Hz)", "433.92e6", "1e6", "6e9", "100e3", "0,0,1,3")
    fg.range("lna", "LNA / IF gain (dB)", 24, 0, 40, 8, "1,0,1,1")
    fg.range("vga", "VGA / baseband gain (dB)", 20, 0, 62, 2, "1,1,1,1")
    fg.var("amp", "False", "14 dB RF amp: overloads easily, leave off near strong stations")
    fg.block(
        "hackrf",
        "soapy_hackrf_source",
        {
            "type": "fc32",
            "dev_args": "''",
            "samp_rate": "samp_rate",
            "bandwidth": 0,
            "center_freq": "freq",
            "amp": "amp",
            "gain": "lna",
            "vga": "vga",
        },
        row=1,
    )
    spectrum(fg, "hackrf", "freq", "samp_rate", "2,0,1,3", row=1)
    waterfall(fg, "hackrf", "freq", "samp_rate", "3,0,1,3")
    return fg


def rx_bladerf_xb200_2m():
    fg = Flowgraph(
        "rx_bladerf_xb200_2m",
        "2 m NBFM, bladeRF x115 + XB-200",
        "bladeRF needs the XB-200 below 300 MHz. The snippet turns it on, then retunes.",
    )
    fg.var("samp_rate", "5e6")
    fg.var("center", "145.0e6")
    fg.var("xb200", "'auto'", "XB-200 filter: auto, 50M, 144M, 222M, auto1db, auto3db, custom")
    fg.range("freq", "Channel (Hz)", "145.5e6", "144.0e6", "146.0e6", "12.5e3", "0,0,1,2")
    fg.range("gain", "RX gain (dB)", 30, -6, 60, 1, "1,0,1,1")
    fg.range("squelch", "Squelch (dB)", -55, -100, 0, 1, "1,1,1,1")
    fg.range("volume", "Volume", 0.5, 0, 2, 0.05, "3,0,1,1")
    fg.block(
        "blade",
        "soapy_bladerf_source",
        {
            "type": "fc32",
            "dev_args": "''",
            "samp_rate": "samp_rate",
            "bandwidth": "1.5e6",
            "center_freq": "center",
            "freq_correction": 0,
            "gain": "gain",
        },
        row=1,
    )
    fg.block(
        "enable_xb200",
        "snippet",
        {
            "section": "main_after_init",
            "priority": 0,
            "code": "# Attach the XB-200 transverter, then tune again through it.\n"
            "tb.blade.write_setting('xb200', tb.xb200)\n"
            "tb.blade.set_frequency(0, tb.center)",
        },
        row=0,
        col=0,
    )
    channel_to_audio(fg, "blade", "nbfm", "freq - center")
    waterfall(fg, "blade", "center", "samp_rate", "2,0,1,2")
    return fg


# ------------------------------------------------------------ record / play


def record_sigmf():
    fg = Flowgraph(
        "record_sigmf",
        "Record any radio to SigMF",
        "Pick the driver on the command line: --driver rtlsdr|airspy|hackrf|bladerf.",
    )
    fg.param("driver", "Soapy driver", "rtlsdr", "str", "d")
    fg.param("freq", "Centre frequency", "1090e6", "eng_float", "f")
    fg.param("samp_rate", "Sample rate", "2.4e6", "eng_float", "r")
    fg.param("gain", "Gain (dB)", "30", "eng_float", "g")
    fg.param("outfile", "Output (.sigmf-data)", "/srv/sdr/iq/grc-recording.sigmf-data", "str", "o")
    fg.block(
        "radio",
        "soapy_custom_source",
        {
            "driver": "driver",
            "type": "fc32",
            "nchan": 1,
            "dev_args": "''",
            "stream_args": "''",
            "samp_rate": "samp_rate",
            "tune_args0": "''",
            "settings0": "''",
            "bandwidth0": 0,
            "antenna0": "''",
            "center_freq0": "freq",
            "freq_correction0": 0,
            "agc0": "False",
            "gain0": "gain",
            "dc_removal0": "True",
            "dc_offset0": 0,
            "iq_balance0": 0,
        },
        row=1,
    )
    fg.block(
        "sigmf",
        "blocks_sigmf_sink_minimal",
        {
            "filename": "outfile",
            "type": "complex float (fc32_le)",
            "sample_rate": "samp_rate",
            "center_freq": "freq",
            "author": "''",
            "description": "'GRC record_sigmf'",
            "hw_info": "driver",
        },
        row=1,
    )
    fg.connect("radio", "sigmf")
    waterfall(fg, "radio", "freq", "samp_rate", "0,0,1,1")
    return fg


def play_sigmf_nbfm():
    fg = Flowgraph(
        "play_sigmf_nbfm",
        "Play back a recording (NBFM)",
        "No radio needed. Opens a cf32 SigMF/raw file; try: python3 -m sdrdsp testsignal /tmp/test",
    )
    fg.param("infile", "Recording (.sigmf-data, cf32_le)", "/tmp/test.sigmf-data", "str", "i")
    fg.param("samp_rate", "Its sample rate", "2.4e6", "eng_float", "r")
    fg.param("center", "Its centre frequency", "145.0e6", "eng_float", "c")
    fg.range("freq", "Channel (Hz)", "145.25e6", "143.8e6", "146.2e6", "12.5e3", "0,0,1,2")
    fg.range("squelch", "Squelch (dB)", -60, -100, 0, 1, "1,0,1,1")
    fg.range("volume", "Volume", 0.5, 0, 2, 0.05, "1,1,1,1")
    fg.block(
        "file",
        "blocks_file_source",
        {
            "file": "infile",
            "type": "complex",
            "repeat": "True",
            "vlen": 1,
            "begin_tag": "pmt.PMT_NIL",
            "offset": 0,
            "length": 0,
        },
        row=1,
    )
    fg.block(
        "realtime",
        "blocks_throttle",
        {"type": "complex", "samples_per_second": "samp_rate", "vlen": 1, "ignoretag": "True"},
        row=1,
    )
    fg.connect("file", "realtime")
    channel_to_audio(fg, "realtime", "nbfm", "freq - center")
    waterfall(fg, "realtime", "center", "samp_rate", "2,0,1,2")
    return fg


# --------------------------------------------------------------------- TX

TX_NOTE = (
    "Licensed amateurs only. Needs the sdrdsp package: start GRC with "
    "'make -C gnuradio grc'. The tx_plan variable refuses frequencies outside "
    "config/tx-bands.toml before the radio opens. Dummy load first."
)


def _tx_common(fg, mode, default_freq, radio):
    fg.param("callsign", "Callsign (sent in Morse; W6/... in the USA)", "HB9GUS", "str", "c")
    fg.param("freq", "Signal frequency", default_freq, "eng_float", "f")
    fg.param("carrier_s", "Carrier/tone seconds, 300 at most", "5", "eng_float", "s")
    fg.param("dummy_load", "Dummy load connected? (yes)", "no", "str", "y")
    fg.var("samp_rate", "2e6")
    fg.var("lo_offset", "100e3", "LO below the signal: keeps LO leakage off it (also checked)")
    fg.var("place", "sdrdsp_tx.place()", "the position that the check below is for")
    fg.var(
        "tx_bands",
        "(place, sdrdsp_tx.load_tx_bands())[1]",
        "what the licence allows where the box stands",
    )
    fg.var(
        "tx_plan",
        f"sdrdsp_tx.plan(freq, '{mode}', lo_offset, None, samp_rate, tx_bands, "
        f"sdrdsp_tx.tx_ppm('{radio}'))",
        "raises TxNotAllowed outside the allowed bands",
    )
    fg.var("lo", "tx_plan[0]")
    fg.var("on_air", "sdrdsp_tx.on_air(callsign, tx_bands.limits)", "abroad F/HB9XYZ")
    fg.var("message", f"sdrdsp_tx.baseband_message('{mode}', on_air, carrier_s)")
    fg._add("imports", "import", {"imports": "import sdrdsp.tx as sdrdsp_tx"}, (16, 100))
    fg.block(
        "confirm",
        "snippet",
        {
            "section": "init_before_blocks",
            "priority": 0,
            "code": "if self.dummy_load != 'yes':\n"
            "    raise SystemExit('Connect a dummy load, then run with --dummy-load yes')",
        },
        row=0,
        col=0,
    )
    fg.block(
        "keep_watch",
        "snippet",
        {
            "section": "main_after_init",
            "priority": 0,
            "code": "# Stops it when the position, the GPS or the date change what is allowed.\n"
            f"sdrdsp_tx.watch(self, self.freq, self.lo, '{mode}', self.place, '{radio}')",
        },
        row=0,
        col=1,
    )
    fg.block(
        "msg",
        "blocks_vector_source_x",
        {"type": "float", "vector": "message", "tags": "[]", "repeat": "False", "vlen": 1},
        row=1,
    )
    if mode == "cw":
        fg.block("mod", "blocks_float_to_complex", {"vlen": 1}, row=1)
    else:
        fg.block(
            "mod",
            "analog_frequency_modulator_fc",
            {"sensitivity": "2 * math.pi * 2.5e3 / 48000"},
            row=1,
        )
        fg._add("import_math", "import", {"imports": "import math"}, (200, 100))
    fg.block(
        "up5",
        "rational_resampler_xxx",
        {"type": "ccc", "interp": 5, "decim": 1, "taps": "[]", "fbw": "0.4"},
        row=1,
    )
    fg.block(
        "up_rest",
        "rational_resampler_xxx",
        {"type": "ccc", "interp": 25, "decim": 3, "taps": "[]", "fbw": "0.4"},
        row=1,
    )
    fg.block(
        "offset_osc",
        "analog_sig_source_x",
        {
            "type": "complex",
            "samp_rate": "samp_rate",
            "waveform": "analog.GR_COS_WAVE",
            "freq": "freq - lo",
            "amp": 1,
            "offset": 0,
            "phase": 0,
        },
        row=2,
    )
    fg.block("mix", "blocks_multiply_xx", {"type": "complex", "num_inputs": 2, "vlen": 1}, row=1)
    fg.block(
        "headroom",
        "blocks_multiply_const_vxx",
        {"type": "complex", "const": "0.7", "vlen": 1},
        row=1,
    )
    fg.chain("msg", "mod", "up5", "up_rest")
    fg.connect("up_rest", "mix", 0, 0)
    fg.connect("offset_osc", "mix", 0, 1)
    fg.connect("mix", "headroom")


def tx_hackrf_nbfm_test():
    fg = Flowgraph("tx_hackrf_nbfm_test", "HackRF NBFM test with Morse ID", TX_NOTE, gui=False)
    _tx_common(fg, "nbfm", "433.45e6", "hackrf")
    fg.param("vga", "TX VGA gain 0-47 dB", "0", "eng_float", "g")
    fg.block(
        "hackrf",
        "soapy_hackrf_sink",
        {
            "type": "fc32",
            "dev_args": "''",
            "samp_rate": "samp_rate",
            "bandwidth": 0,
            "center_freq": "lo",
            "amp": "False",
            "vga": "vga",
        },
        row=1,
    )
    fg.connect("headroom", "hackrf")
    return fg


def tx_bladerf_cw_test():
    fg = Flowgraph("tx_bladerf_cw_test", "bladeRF CW beacon test with Morse ID", TX_NOTE, gui=False)
    _tx_common(fg, "cw", "432.05e6", "bladerf")
    fg.param("gain", "TX gain -35..25 dB", "-20", "eng_float", "g")
    fg.block(
        "blade",
        "soapy_bladerf_sink",
        {
            "type": "fc32",
            "dev_args": "''",
            "samp_rate": "samp_rate",
            "bandwidth": "1.5e6",
            "center_freq": "lo",
            "freq_correction": 0,
            "gain": "gain",
        },
        row=1,
    )
    fg.block(
        "exact_gain",
        "snippet",
        {
            "section": "main_after_init",
            "priority": 1,
            "code": "# Before anything is sent: the block above makes 17 dB of anything lower.\n"
            "sdrdsp_tx.set_tx_gain(self.blade, self.gain, 'bladerf')",
        },
        row=0,
        col=2,
    )
    fg.connect("headroom", "blade")
    return fg


ALL = [
    rx_fm_broadcast_rtlsdr,
    rx_nbfm_2m_airspy,
    rx_am_airband_nesdr,
    rx_explorer_hackrf,
    rx_bladerf_xb200_2m,
    record_sigmf,
    play_sigmf_nbfm,
    tx_hackrf_nbfm_test,
    tx_bladerf_cw_test,
]

if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for make in ALL:
        print(make().write())
