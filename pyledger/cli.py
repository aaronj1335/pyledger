import sys
from argparse import ArgumentParser, Namespace, RawDescriptionHelpFormatter
from collections.abc import Callable, Sequence
from importlib import import_module
from pathlib import Path
from typing import Any, NamedTuple, Protocol, cast


class CommandModule(Protocol):
    main: Callable[[Namespace], int]


class Command(NamedTuple):
    name: str
    aliases: tuple[str, ...]
    module: CommandModule


def discover_commands() -> tuple[Command, ...]:
    package_path = Path(__file__).parent
    commands: list[Command] = []
    for main_path in sorted(package_path.rglob('main.py')):
        relative = main_path.relative_to(package_path.parent).with_suffix('')
        module_name = '.'.join(relative.parts)
        name = '.'.join(relative.parts[1:-1])
        try:
            module = cast('CommandModule', import_module(module_name))
        except (ImportError, SyntaxError) as error:
            print(f'Error importing {name}:\n{error}', file=sys.stderr)
            continue
        aliases: tuple[str, ...] = tuple(getattr(module, 'ALIASES', ()))
        commands.append(Command(name=name, aliases=aliases, module=module))
    return tuple(commands)


def build_argument_parser(
    commands: Sequence[Command],
    **kwargs: Any,
) -> ArgumentParser:
    kwargs.setdefault('formatter_class', RawDescriptionHelpFormatter)
    parser = ArgumentParser(**kwargs)
    subparsers = parser.add_subparsers(dest='command')
    for command in commands:
        description = command.module.__doc__ or ''
        subparser = subparsers.add_parser(
            command.name,
            aliases=command.aliases,
            description=description,
            help=description.strip().split('\n')[0],
            formatter_class=RawDescriptionHelpFormatter,
        )
        add_arguments = getattr(command.module, 'add_arguments', None)
        if add_arguments is not None:
            add_arguments(subparser)
    return parser
