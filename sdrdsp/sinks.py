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
    fd:<n>[:<rate>]  raw signed 16-bit little-endian mono on file descriptor n,
                     at 48 kHz or resampled to <rate> (multimon-ng wants
                     22050): how a recording is replayed into a decoder,
                     e.g. sh -c 'sdrdsp rx ... --out fd:3 3>&1 1>&2 | direwolf -'
    null             discard (for level metering only)
    """
    kind, _, rest = target.partition(":")
    if kind == "audio":
        from gnuradio import audio

        return audio.sink(AUDIO_RATE, rest, True)
    if kind == "wav":
        if not rest:
            raise ValueError("wav: needs a path")
        return blocks.wavfile_sink(
            rest, 1, AUDIO_RATE, blocks.FORMAT_WAV, blocks.FORMAT_PCM_16, False
        )
    if kind == "udp":
        from gnuradio import network

        host, _, port = rest.rpartition(":")
        hier = gr.hier_block2(
            "udp_audio", gr.io_signature(1, 1, gr.sizeof_float), gr.io_signature(0, 0, 0)
        )
        to_s16 = blocks.float_to_short(1, 32767)
        # header_type 0 = none; 960 bytes = 10 ms of audio per packet
        udp = network.udp_sink(gr.sizeof_short, 1, host or "127.0.0.1", int(port), 0, 960, False)
        hier.connect(hier, to_s16, udp)
        return hier
    if kind == "fd":
        fd_number(target)
        from fractions import Fraction

        from gnuradio import filter as gr_filter

        fd_text, _, rate_text = rest.partition(":")
        if not fd_text.isdigit():
            raise ValueError("fd: needs a file descriptor number, e.g. fd:3 or fd:3:22050")
        hier = gr.hier_block2(
            "fd_audio", gr.io_signature(1, 1, gr.sizeof_float), gr.io_signature(0, 0, 0)
        )
        chain = []
        rate = int(float(rate_text)) if rate_text else AUDIO_RATE
        if rate != AUDIO_RATE:
            ratio = Fraction(rate, AUDIO_RATE)
            chain.append(gr_filter.rational_resampler_fff(ratio.numerator, ratio.denominator))
        chain.append(blocks.float_to_short(1, 32767))
        chain.append(blocks.file_descriptor_sink(gr.sizeof_short, sample_fd(int(fd_text))))
        hier.connect(hier, *chain)
        return hier
    if kind == "null":
        return blocks.null_sink(gr.sizeof_float)
    raise ValueError(
        f"unknown output {target!r} (audio, wav:<path>, udp:<host>:<port>, fd:<n>, null)"
    )


def sample_fd(fd: int) -> int:
    """The descriptor to write samples to for 'fd:<fd>'.

    fd:1 is stdout: the samples take it over and everything sdrdsp or GNU
    Radio prints afterwards goes to stderr, so the pipe carries samples only.
    That is how Windows pipes samples to a decoder (a native program there
    inherits only fds 0-2); Linux uses fd:3 with 3>&1 1>&2 in the shell.
    """
    if fd != 1:
        return fd
    if _moved_stdout:
        return _moved_stdout[0]
    import os
    import sys

    sys.stdout.flush()
    _moved_stdout.append(os.dup(1))
    os.dup2(2, 1)
    return _moved_stdout[0]


_moved_stdout: list[int] = []  # the samples' copy of the original stdout


END_SILENCE_S = 1.0


def end_with_silence(target: str) -> None:
    """A second of silence behind a recording, for the decoder on 'fd:<n>[:<rate>]'.

    Dire Wolf leaves as soon as its input ends, also in the middle of a packet that it
    is still printing: the last one of a recording could come out empty. Call it when
    the flowgraph has ended and still exists, because its sink closes the descriptor.
    """
    import contextlib
    import os

    rate = target.split(":")[2] if target.count(":") > 1 else AUDIO_RATE
    left = memoryview(bytes(2 * int(END_SILENCE_S * float(rate))))
    with contextlib.suppress(OSError):  # the decoder has gone already
        while left:
            left = left[os.write(sample_fd(fd_number(target)), left) :]


def fd_number(target: str) -> int:
    """The descriptor of 'fd:<n>' or 'fd:<n>:<rate>'."""
    kind, _, rest = target.partition(":")
    fd_text = rest.partition(":")[0]
    if kind != "fd" or not fd_text.isdigit():
        raise ValueError("fd: needs a file descriptor number, e.g. fd:3 or fd:3:22050")
    return int(fd_text)
