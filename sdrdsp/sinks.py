"""Where 48 kHz audio goes: sound card, WAV file, or UDP for other programs."""

from gnuradio import blocks, gr

from .chains import AUDIO_RATE


def audio_sink(target: str) -> gr.basic_block:
    """Return a float sink for one of:

    audio            default sound card (PipeWire/PulseAudio/ALSA)
    audio:<device>   a named ALSA device, e.g. audio:hw:1,0
    wav:<path>       16-bit mono WAV file
    udp:<host>:<port> raw signed 16-bit little-endian mono at 48 kHz.
                     Listen with: nc -lu 7355 | aplay -r 48000 -f S16_LE -c 1
    null             discard (for level metering only)
    """
    kind, _, rest = target.partition(":")
    if kind == "audio":
        from gnuradio import audio
        return audio.sink(AUDIO_RATE, rest, True)
    if kind == "wav":
        if not rest:
            raise ValueError("wav: needs a path")
        return blocks.wavfile_sink(rest, 1, AUDIO_RATE, blocks.FORMAT_WAV,
                                   blocks.FORMAT_PCM_16, False)
    if kind == "udp":
        from gnuradio import network
        host, _, port = rest.rpartition(":")
        hier = gr.hier_block2("udp_audio", gr.io_signature(1, 1, gr.sizeof_float),
                              gr.io_signature(0, 0, 0))
        to_s16 = blocks.float_to_short(1, 32767)
        # header_type 0 = none; 960 bytes = 10 ms of audio per packet
        udp = network.udp_sink(gr.sizeof_short, 1, host or "127.0.0.1", int(port), 0, 960, False)
        hier.connect(hier, to_s16, udp)
        return hier
    if kind == "null":
        return blocks.null_sink(gr.sizeof_float)
    raise ValueError(f"unknown output {target!r} (audio, wav:<path>, udp:<host>:<port>, null)")
