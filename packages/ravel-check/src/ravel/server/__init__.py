"""The engine as an HTTP server: `pip install "ravel-security[server]"`, then `ravel-security serve`.

The routes are in app.py (create_app), what every request passes first in gate.py, the check threads in pool.py and
the settings in settings.py. This file imports nothing, so the settings can be read without the server's libraries.
"""
