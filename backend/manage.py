#!/usr/bin/env python
"""Django 管理入口。"""

import sys

from config.bootstrap import setup

setup()


def main():
    from django.core.management import execute_from_command_line

    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
