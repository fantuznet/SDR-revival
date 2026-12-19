"""GNU Radio block that prints signal events of one channel as JSON lines.

Hang it on a Receiver (Receiver(..., probe=EventProbe(...))): it sees the
channel IQ after the channelizer and writes sdrdsp.events output to stdout.
"""

import numpy as np

from gnuradio import gr

from .events import EventDecoder, emit


class EventProbe(gr.sync_block):
    def __init__(self, kind, rate, threshold_db=-40.0, freq=None, name=None, out=None):
        gr.sync_block.__init__(self, name="event_probe", in_sig=[np.complex64], out_sig=None)
        if kind == "aprs":
            from .afsk_rx import PacketEvents

            self.decoder = PacketEvents(rate, freq, name)
        else:
            self.decoder = EventDecoder(kind, rate, threshold_db, freq=freq, name=name)
        self.out = out

    def work(self, input_items, output_items):
        for ev in self.decoder.feed(input_items[0]):
            emit(ev, self.out)
        return len(input_items[0])

    def stop(self):
        # End of the stream (file played out, Ctrl-C, --seconds): report what is pending.
        for ev in self.decoder.finish():
            emit(ev, self.out)
        return True
