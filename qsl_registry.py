"""Single source of QSL receipt methods and quick-button presentation order.

Add a method here to enable recognition, receipt selection, QSL merging and
quick-entry buttons. A receipt records the service used, not award acceptance.
"""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Method:
    name: str
    quick_order: int | None = None

    @property
    def receipt(self):
        return self.name + '.R'


REGISTRY = (
    Method('BURO', 40), Method('CARD', 70), Method('1way'), Method('Direct'),
    Method('LoTW', 10), Method('eQSL', 30), Method('hQSL', 20),
    Method('QRZ', 50), Method('QSLWorld', 60), Method('Other', 80),
)
METHODS = tuple(method.receipt for method in REGISTRY)
QSL_FLAGS = frozenset(METHODS)
QUICK_METHODS = tuple(method.receipt for method in sorted(
    (method for method in REGISTRY if method.quick_order is not None),
    key=lambda method: method.quick_order))
TOKEN = re.compile(r'(?<![\w./-])(?:' + '|'.join(
    re.escape(value) for value in sorted(
        {value for method in REGISTRY for value in (method.name, method.receipt)},
        key=len, reverse=True)) + r')(?![\w./-])', re.I)

# The No QSL list historically also excludes user-written, unknown *.R tags.
# Preserve that behavior without treating unknown methods as supported services.
ANY_RECEIPT = re.compile(r'(?<![\w./-])[A-Za-z0-9][A-Za-z0-9_-]*\.R(?![\w./-])', re.I)
