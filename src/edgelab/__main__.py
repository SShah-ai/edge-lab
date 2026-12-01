"""Allow `python -m edgelab ...` as well as the `edgelab` command."""

from edgelab.cli import main

raise SystemExit(main())
