collect_ignore_glob = []

# Block pytest-qt from loading — it imports PyQt5 at startup which fails on macOS < 13.
# logikal-tools has no Qt dependency.
pytest_plugins = []
