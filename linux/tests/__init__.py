import os

# Services started by the tests must not pop up notifications on the developer's desktop.
# test_notify points this at a recorder where it needs them.
os.environ.setdefault("ICEPERCH_NOTIFY_SEND", "")
