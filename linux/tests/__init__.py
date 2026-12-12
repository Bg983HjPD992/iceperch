import os

# Services started by the tests must not pop up notifications on the developer's desktop.
# test_notify points this at a recorder where it needs them.
os.environ.setdefault("ICEPERCH_NOTIFY_SEND", "")

# Pairing keys (M4) go to a throwaway directory, never the developer's ~/.config/iceperch.
if "ICEPERCH_CONFIG_DIR" not in os.environ:
    import tempfile

    os.environ["ICEPERCH_CONFIG_DIR"] = tempfile.mkdtemp(prefix="iceperch-test-config-")

# A whole run builds many GPU pipelines, and each leaves dmabuf fds behind (linux/PLAN.md open items):
# past the default soft limit of 1024 the viewer watcher can't get its inotify fd. Up to the hard limit,
# as systemd gives the service.
import resource

_soft, _hard = resource.getrlimit(resource.RLIMIT_NOFILE)
if _soft < _hard:
    resource.setrlimit(resource.RLIMIT_NOFILE, (min(_hard, 65536), _hard))
