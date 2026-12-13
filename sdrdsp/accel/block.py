"""GNU Radio block around an accel Engine: one wide input, one output per channel.

Each output runs at its own rate (in_rate / decimation of that channel), so
this is a general block that consumes whole hops and produces on every
output what those hops gave.
"""

from __future__ import annotations

import numpy as np

from gnuradio import gr

from .engine import Engine


class FastConvChannelizer(gr.basic_block):
    def __init__(self, engine: Engine):
        plan = engine.plan
        gr.basic_block.__init__(
            self,
            name="fastconv_channelizer",
            in_sig=[np.complex64],
            out_sig=[np.complex64] * len(plan.channels),
        )
        self.engine = engine
        self.hop = plan.hop
        self.blocks = plan.blocks
        self.per_hop = [plan.hop // c.decim for c in plan.channels]
        for i, n in enumerate(self.per_hop):
            self.set_min_output_buffer(i, max(4096, 2 * n * plan.blocks))

    def forecast(self, noutput_items, ninputs):
        return [self.hop] * ninputs

    def general_work(self, input_items, output_items):
        x = input_items[0]
        nb = min(self.blocks, len(x) // self.hop)
        for out, n in zip(output_items, self.per_hop, strict=True):
            nb = min(nb, len(out) // n)
        if nb <= 0:
            return 0
        res = self.engine.process(x[: nb * self.hop])
        for i, y in enumerate(res):
            output_items[i][: len(y)] = y
            self.produce(i, len(y))
        self.consume(0, nb * self.hop)
        return gr.WORK_CALLED_PRODUCE

    def stop(self):
        self.engine.close()
        return True
