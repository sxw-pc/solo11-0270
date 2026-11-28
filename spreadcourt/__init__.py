from . import topology,budget,rebalance
MODULES={'topology':topology,'budget':budget,'rebalance':rebalance}

from . import callsigns, radio, radio_handoff
MODULES.update(callsigns=callsigns, radio=radio, radio_handoff=radio_handoff)
