"""Dimensionamento de quantidade para compra spot.

Extraído do motor original para o projeto standalone não depender
do restante do sistema (função pura, sem estado).
"""

from __future__ import annotations

import math
from typing import Any


def qty_para_notional(inst: Any, notional: float, price: float) -> float:
    """Quantidade para um notional, nunca abaixo do mínimo da exchange.

    ``Instrument.round_qty`` trunca no passo (int()): com passo grosso isso pode
    deixar o notional abaixo do mínimo e a ordem é recusada (ex.: ZEC com 3
    casas, US$ 10,50 → 0,013 = US$ 9,81 < US$ 10). Nesse caso sobe **um passo**,
    e só nesse caso o arredondamento é para cima. Entradas que já cabem no
    mínimo seguem exatamente como antes.
    """
    if price <= 0 or notional <= 0:
        return 0.0
    qty = inst.round_qty(notional / price)
    min_notional = float(getattr(inst, "min_notional", 0) or 0)
    min_qty = float(getattr(inst, "min_qty", 0) or 0)
    step = float(getattr(inst, "qty_step", 0) or 0)
    if qty <= 0:
        # notional pequeno abaixo de um passo: usa o mínimo aceito pela exchange
        if min_qty > 0:
            qty = min_qty
        elif step > 0:
            qty = step
        else:
            return 0.0
    if min_qty > 0 and qty < min_qty:
        qty = min_qty
    if min_notional and step > 0 and price * qty < min_notional:
        needed = math.ceil((min_notional / price) / step - 1e-9) * step
        qty = max(qty, needed, min_qty)
        qty = round(math.ceil(qty / step - 1e-9) * step, 10)
    return qty

