import collections
import enum
from decimal import Decimal


class Precision(enum.Enum):
    MOST_COMMON = 1
    MAXIMUM = 2


class Align(enum.Enum):
    NATURAL = 1
    DOT = 2
    RIGHT = 3


class Distribution:
    __slots__ = ('_hist',)

    def __init__(self) -> None:
        self._hist: dict[int, int] = {}

    def empty(self) -> bool:
        return not self._hist

    def update(self, value: int, count: int = 1) -> None:
        self._hist[value] = self._hist.get(value, 0) + count

    def update_from(self, other: Distribution) -> None:
        for value, count in other._hist.items():
            self._hist[value] = self._hist.get(value, 0) + count

    def min(self) -> int | None:
        return min(self._hist) if self._hist else None

    def max(self) -> int | None:
        return max(self._hist) if self._hist else None

    def mode(self) -> int | None:
        if not self._hist:
            return None
        best_count = -1
        best_value = 0
        for value, count in self._hist.items():
            if count > best_count or (count == best_count and value > best_value):
                best_count = count
                best_value = value
        return best_value


class _ContextBase:
    __slots__ = ('has_sign', 'integer_max')

    def __init__(self) -> None:
        self.has_sign: bool = True
        self.integer_max: int = 1

    def update(self, number: Decimal) -> None:
        num_tuple = number.as_tuple()
        if num_tuple.sign:
            self.has_sign = True
        exponent = num_tuple.exponent
        if isinstance(exponent, int):
            integer_digits = len(num_tuple.digits) + exponent
            self.integer_max = max(self.integer_max, integer_digits)

    def update_raw_parts(
        self,
        integer_digits: int,
        fractional_digits: int,  # ruff: ignore[unused-method-parameter]
        count: int = 1,  # ruff: ignore[unused-method-parameter]
    ) -> None:
        self.integer_max = max(self.integer_max, integer_digits)

    def update_from(self, other: _ContextBase) -> None:
        self.has_sign = self.has_sign or other.has_sign
        self.integer_max = max(self.integer_max, other.integer_max)

    def get_fractional(self, precision: Precision) -> int | None:
        raise NotImplementedError


class _CurrencyContext(_ContextBase):
    __slots__ = ('fractional_dist',)

    def __init__(self) -> None:
        super().__init__()
        self.fractional_dist = Distribution()

    def update(self, number: Decimal) -> None:
        super().update(number)
        exponent = number.as_tuple().exponent
        if isinstance(exponent, int):
            self.fractional_dist.update(-exponent)

    def update_raw_parts(
        self, integer_digits: int, fractional_digits: int, count: int = 1,
    ) -> None:
        self.integer_max = max(self.integer_max, integer_digits)
        self.fractional_dist.update(fractional_digits, count)

    def update_from(self, other: _ContextBase) -> None:
        super().update_from(other)
        if isinstance(other, _CurrencyContext):
            self.fractional_dist.update_from(other.fractional_dist)

    def get_fractional(self, precision: Precision) -> int | None:
        if self.fractional_dist.empty():
            return None
        if precision == Precision.MOST_COMMON:
            return self.fractional_dist.mode()
        if precision == Precision.MAXIMUM:
            return self.fractional_dist.max()
        raise ValueError(f'Unknown precision: {precision}')


class _FixedPrecisionContext(_ContextBase):
    __slots__ = ('fractional_digits',)

    def __init__(self, fractional_digits: int) -> None:
        super().__init__()
        self.fractional_digits = fractional_digits

    def get_fractional(
        self, precision: Precision,  # ruff: ignore[unused-method-parameter]
    ) -> int | None:
        return self.fractional_digits


class DisplayFormatter:
    __slots__ = ('dcontext', 'fmtstrings', 'fmtstrings_name', 'precision')

    def __init__(
        self,
        dcontext: DisplayContext,
        precision: Precision,
        fmtstrings: dict[str, str],
        fmtstrings_name: dict[str, str],
    ) -> None:
        self.dcontext = dcontext
        self.precision = precision
        self.fmtstrings = fmtstrings
        self.fmtstrings_name = fmtstrings_name

    def format(self, number: Decimal, currency: str = '__default__') -> str:
        fmt = self.fmtstrings.get(currency)
        if fmt is None:
            fmt = self.fmtstrings['__default__']
        return fmt.format(number)

    def quantize(self, number: Decimal, currency: str = '__default__') -> Decimal:
        return self.dcontext.quantize(number, currency, self.precision)


class DisplayContext:
    DEFAULT_UNINITIALIZED_PRECISION = None

    def __init__(self) -> None:
        self.ccontexts: dict[str, _ContextBase] = collections.defaultdict(
            _CurrencyContext,
        )
        self.ccontexts['__default__'] = _CurrencyContext()
        self.commas: bool = False

    def set_commas(self, commas: bool) -> None:
        self.commas = commas

    def set_fixed_precision(self, currency: str, fractional_digits: int) -> None:
        existing = self.ccontexts.get(currency)
        fixed = _FixedPrecisionContext(fractional_digits)
        if existing is not None:
            fixed.has_sign = existing.has_sign
            fixed.integer_max = existing.integer_max
        self.ccontexts[currency] = fixed

    def update(self, number: Decimal, currency: str = '__default__') -> None:
        ctx = self.ccontexts.get(currency)
        if ctx is None:
            ctx = _CurrencyContext()
            self.ccontexts[currency] = ctx
        ctx.update(number)

    def update_raw(
        self, raw_number: str, currency: str = '__default__', count: int = 1,
    ) -> None:
        s = raw_number
        if ',' in s:
            s = s.replace(',', '')
        start = 1 if s and s[0] in {'-', '+'} else 0
        dot = s.find('.', start)
        if dot == -1:
            frac_digits = 0
            int_part = s[start:].lstrip('0')
            int_digits = len(int_part) if int_part else 1
        else:
            frac_digits = len(s) - dot - 1
            int_part = s[start:dot].lstrip('0')
            int_digits = len(int_part) if int_part else 0
        ctx = self.ccontexts.get(currency)
        if ctx is None:
            ctx = _CurrencyContext()
            self.ccontexts[currency] = ctx
        ctx.update_raw_parts(int_digits, frac_digits, count)

    def update_digits(
        self, currency: str, integer_digits: int, fractional_digits: int, count: int,
    ) -> None:
        ctx = self.ccontexts.get(currency)
        if ctx is None:
            ctx = _CurrencyContext()
            self.ccontexts[currency] = ctx
        ctx.update_raw_parts(integer_digits, fractional_digits, count)

    def update_from(self, other: DisplayContext) -> None:
        for currency, other_ctx in other.ccontexts.items():
            if currency == '__default__':
                continue
            existing = self.ccontexts.get(currency)
            if existing is None:
                if isinstance(other_ctx, _FixedPrecisionContext):
                    new_ctx: _ContextBase = _FixedPrecisionContext(
                        other_ctx.fractional_digits,
                    )
                    new_ctx.has_sign = other_ctx.has_sign
                    new_ctx.integer_max = other_ctx.integer_max
                else:
                    new_ctx = _CurrencyContext()
                    new_ctx.update_from(other_ctx)
                self.ccontexts[currency] = new_ctx
            else:
                existing.update_from(other_ctx)

    def quantize(
        self,
        number: Decimal,
        currency: str,
        precision: Precision = Precision.MOST_COMMON,
    ) -> Decimal:
        ctx = self.ccontexts.get(currency)
        if ctx is None:
            return number
        frac = ctx.get_fractional(precision)
        if frac is None:
            return number
        q = Decimal(1).scaleb(-frac)
        return number.quantize(q)

    def build(
        self,
        alignment: Align = Align.NATURAL,
        precision: Precision = Precision.MOST_COMMON,
        commas: bool | None = None,
        reserved: int = 0,
    ) -> DisplayFormatter:
        if commas is None:
            commas = self.commas
        comma_str = ',' if commas else ''

        fmtstrings: dict[str, str] = {}
        fmtstrings_name: dict[str, str] = {}

        if alignment == Align.NATURAL:
            for currency, ctx in self.ccontexts.items():
                num_frac = ctx.get_fractional(precision)
                if num_frac is None:
                    fmt = f'{{:{comma_str}f}}'
                    fmt_name = f'{{number:{comma_str}f}}'
                else:
                    fmt = f'{{:{comma_str}.{num_frac}f}}'
                    fmt_name = f'{{number:{comma_str}.{num_frac}f}}'
                fmtstrings[currency] = fmt
                fmtstrings_name[currency] = fmt_name
        elif alignment == Align.RIGHT:
            max_width = 0
            for ctx in self.ccontexts.values():
                int_digits = ctx.integer_max + reserved
                if commas:
                    int_digits += (int_digits - 1) // 3
                num_frac = ctx.get_fractional(precision) or 0
                width = (
                    (1 if ctx.has_sign else 0)
                    + int_digits
                    + (1 + num_frac if num_frac > 0 else 0)
                )
                max_width = max(max_width, width)
            for currency, ctx in self.ccontexts.items():
                num_frac = ctx.get_fractional(precision)
                if num_frac is None:
                    fmt = f'{{:>{max_width}{comma_str}}}'
                    fmt_name = f'{{number:>{max_width}{comma_str}}}'
                else:
                    fmt = f'{{:>{max_width}{comma_str}.{num_frac}f}}'
                    fmt_name = f'{{number:>{max_width}{comma_str}.{num_frac}f}}'
                fmtstrings[currency] = fmt
                fmtstrings_name[currency] = fmt_name
        elif alignment == Align.DOT:
            max_int = 0
            max_frac = 0
            for ctx in self.ccontexts.values():
                int_digits = ctx.integer_max + reserved
                if commas:
                    int_digits += (int_digits - 1) // 3
                if ctx.has_sign:
                    int_digits += 1
                max_int = max(max_int, int_digits)
                num_frac = ctx.get_fractional(precision) or 0
                max_frac = max(max_frac, num_frac)
            for currency, ctx in self.ccontexts.items():
                num_frac = ctx.get_fractional(precision)
                if num_frac is None:
                    fmt = f'{{:>{max_int}{comma_str}}}'
                    fmt_name = f'{{number:>{max_int}{comma_str}}}'
                else:
                    total_w = max_int + (1 + num_frac if num_frac > 0 else 0)
                    dot_pad = 1 if max_frac > 0 and num_frac == 0 else 0
                    pad_right = ' ' * ((max_frac - num_frac) + dot_pad)
                    spec = f'>{total_w}{comma_str}.{num_frac}f'
                    fmt = f'{{:{spec}}}{pad_right}'
                    fmt_name = f'{{number:{spec}}}{pad_right}'
                fmtstrings[currency] = fmt
                fmtstrings_name[currency] = fmt_name

        return DisplayFormatter(self, precision, fmtstrings, fmtstrings_name)


DEFAULT_DISPLAY_CONTEXT = DisplayContext()
DEFAULT_FORMATTER = DEFAULT_DISPLAY_CONTEXT.build()
