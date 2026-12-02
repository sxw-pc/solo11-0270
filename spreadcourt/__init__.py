from . import topology,budget,rebalance
MODULES={'topology':topology,'budget':budget,'rebalance':rebalance}

from . import frames, reader, reader_handoff
MODULES.update(frames=frames, reader=reader, handoff=reader_handoff)
