from . import topology,budget,rebalance
MODULES={'topology':topology,'budget':budget,'rebalance':rebalance}

from . import filters, dispatch, compile_table
MODULES.update(filters=filters, dispatch=dispatch, compile_table=compile_table)
