#!/usr/bin/env python

'''Top-level script for pyledger development commands.'''

import gc
import sys

from pyledger.cli import build_argument_parser, discover_commands


def main() -> int:
    gc.set_threshold(50_000)

    commands = discover_commands()
    parser = build_argument_parser(commands, description=__doc__)
    args = parser.parse_args()

    for command in commands:
        if args.command == command.name or args.command in command.aliases:
            return command.module.main(args)

    parser.error('Unrecognized command.')
    return 1


if __name__ == '__main__':
    sys.exit(main())
