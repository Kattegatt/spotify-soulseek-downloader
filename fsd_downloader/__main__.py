"""Allow ``python -m fsd_downloader`` to launch the desktop application."""

from .app import main


raise SystemExit(main())
