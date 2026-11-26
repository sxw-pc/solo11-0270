from . import topology,budget,rebalance
MODULES={'topology':topology,'budget':budget,'rebalance':rebalance}

from . import frames, reader
MODULES.update(frames=frames, reader=reader)
