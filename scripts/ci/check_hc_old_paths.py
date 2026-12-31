"""Run the offline hc-path guard in Python isolated mode."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hc_old_paths import (  # noqa: E402
    FACTORY_TRANSITIONS as FACTORY_TRANSITIONS,
    TRANSITIONS as TRANSITIONS,
    main,
    scan as scan,
)

if __name__ == '__main__':
    raise SystemExit(main())
