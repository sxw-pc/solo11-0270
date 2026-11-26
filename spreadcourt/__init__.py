from . import topology,budget,rebalance
MODULES={'topology':topology,'budget':budget,'rebalance':rebalance}

from . import lanes, scope
MODULES.update(lanes=lanes, scope=scope)
