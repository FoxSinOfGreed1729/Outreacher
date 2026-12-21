"""Allows `python -m outreach ...` as well as the `outreach` command."""

import sys

from .cli import main

sys.exit(main())
