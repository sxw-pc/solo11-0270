from . import topology,budget,rebalance
MODULES={'topology':topology,'budget':budget,'rebalance':rebalance}

from . import filters, dispatch
MODULES.update(filters=filters, dispatch=dispatch)
