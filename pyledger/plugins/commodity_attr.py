import ast
from collections.abc import Sequence
from typing import NamedTuple

from ..types import Commodity, Directive, LedgerError, Meta, Options, new_metadata

__plugins__ = ('validate_commodity_attr',)


class ConfigError(NamedTuple):
    source: Meta
    message: str
    entry: Directive | None


class CommodityError(NamedTuple):
    source: Meta
    message: str
    entry: Directive | None


def validate_commodity_attr(
    entries: Sequence[Directive],
    _options_map: Options,
    config_str: str,
) -> tuple[list[Directive], list[LedgerError]]:
    errors: list[LedgerError] = []
    config_obj = ast.literal_eval(config_str)
    if not isinstance(config_obj, dict):
        errors.append(
            ConfigError(
                new_metadata('<commodity_attr>', 0),
                'Invalid configuration for commodity_attr plugin; skipping.',
                None,
            ),
        )
        return list(entries), errors

    validmap: dict[str, tuple[str, ...] | None] = {
        str(attr): tuple(values) if values is not None else None
        for attr, values in config_obj.items()
    }
    for entry in entries:
        if not isinstance(entry, Commodity):
            continue
        for attr, values in validmap.items():
            value = entry.meta.get(attr)
            if value is None:
                errors.append(
                    CommodityError(
                        entry.meta,
                        f"Missing attribute '{attr}' for Commodity "
                        f'directive {entry.currency}',
                        None,
                    ),
                )
                continue
            if values and value not in values:
                opts = ', '.join(values)
                errors.append(
                    CommodityError(
                        entry.meta,
                        f"Invalid value '{value}' for attribute {attr}, "
                        f'Commodity directive {entry.currency}; '
                        f'valid options: {opts}',
                        None,
                    ),
                )

    return list(entries), errors
