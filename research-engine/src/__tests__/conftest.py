"""Test-session defaults for the research engine.

``src/main.py`` creates its workspace and upload directories at import time.
Inside Docker those live under ``/app``; on a developer host ``/app`` may not
exist or may be read-only. Point the tests at writable temporary directories
unless the caller has already configured them.
"""

import os
import tempfile

os.environ.setdefault(
    "WORKSPACE_DIR", tempfile.mkdtemp(prefix="skeptical-test-workspaces-")
)
os.environ.setdefault(
    "UPLOAD_DIR", tempfile.mkdtemp(prefix="skeptical-test-uploads-")
)
