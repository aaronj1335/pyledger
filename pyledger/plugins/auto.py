from . import auto_accounts, implicit_prices

__plugins__ = (
    auto_accounts.auto_insert_open,
    implicit_prices.add_implicit_prices,
)
