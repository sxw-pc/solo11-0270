from . import topology,budget,rebalance
MODULES={'topology':topology,'budget':budget,'rebalance':rebalance}

from . import callsigns, radio
MODULES.update(callsigns=callsigns, radio=radio)
