from . import topology,budget,rebalance
MODULES={'topology':topology,'budget':budget,'rebalance':rebalance}

from . import blocks, dictionary
MODULES.update(blocks=blocks, dictionary=dictionary)
