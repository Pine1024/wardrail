"""`python3 -m orchestrator` 的入口，等价于 `python3 -m orchestrator.cli`。"""

from .cli import main

raise SystemExit(main())
