import re
from decimal import Decimal

ZERO = Decimal(0)
HALF = Decimal('0.5')
ONE = Decimal(1)

NUMBER_RE = r'[+-]?\s*[0-9]+(?:,[0-9]{3})*(?:\.[0-9]*)?'
_CLEAN_NUMBER_RE = re.compile(r'[,\s]+')


class MISSING:
    pass


def D(strord: Decimal | str | float | None = None) -> Decimal:  # ruff: ignore[non-lowercase-function-name]
    if strord is None or strord == '':  # ruff: ignore[compare-to-empty-string]
        return ZERO
    if isinstance(strord, Decimal):
        return strord
    if isinstance(strord, str):
        return Decimal(_CLEAN_NUMBER_RE.sub('', strord))
    if isinstance(strord, int):
        return Decimal(strord)
    if isinstance(strord, float):
        return Decimal(str(strord))
    raise TypeError(f'Unsupported type for Decimal conversion: {type(strord)!r}')


def round_to(number: Decimal, increment: Decimal) -> Decimal:
    return (number / increment).to_integral_value() * increment


def same_sign(number1: Decimal, number2: Decimal) -> bool:
    return (number1 >= ZERO) == (number2 >= ZERO)
