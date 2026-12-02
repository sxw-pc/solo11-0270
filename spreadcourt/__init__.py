from . import topology,budget,rebalance
MODULES={'topology':topology,'budget':budget,'rebalance':rebalance}

from . import carousel, qualification, qualification_order
MODULES.update(carousel=carousel, qualification=qualification,
               qualification_order=qualification_order)
