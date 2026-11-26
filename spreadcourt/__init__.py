from . import topology,budget,rebalance
MODULES={'topology':topology,'budget':budget,'rebalance':rebalance}

from . import carousel, qualification
MODULES.update(carousel=carousel, qualification=qualification)
