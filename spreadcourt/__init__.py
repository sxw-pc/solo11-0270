from . import topology,budget,rebalance
MODULES={'topology':topology,'budget':budget,'rebalance':rebalance}

from . import cpu, latches
MODULES.update(cpu=cpu, latches=latches)
