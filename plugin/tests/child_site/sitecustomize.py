"""Test-only: loaded by Python at start-up in a Speakeasy server process a test launched (SPK-682).

The test run's own guards (no real Hermes API, no real model, no global sign-ins) are monkeypatches in
the pytest process; a server process started from a test is a fresh interpreter without them. Tests
put this directory first on that process's PYTHONPATH, so Python imports this file before anything
else and the same guards hold there.
"""
import errno
import os
import socket

if os.environ.get("SPEAKEASY_TEST_CHILD") == "1":
    _BLOCKED = {8642}
    _connect, _connect_ex = socket.socket.connect, socket.socket.connect_ex

    def _guarded(self, address):
        if isinstance(address, tuple) and len(address) >= 2 and address[1] in _BLOCKED:
            raise ConnectionRefusedError(errno.ECONNREFUSED, "tests may not reach a real Hermes API")
        return _connect(self, address)

    def _guarded_ex(self, address):
        if isinstance(address, tuple) and len(address) >= 2 and address[1] in _BLOCKED:
            return errno.ECONNREFUSED
        return _connect_ex(self, address)

    socket.socket.connect = _guarded
    socket.socket.connect_ex = _guarded_ex
    try:
        import offline_model
        offline_model.block_real_model_calls()
    except Exception:
        pass
    try:
        import hermes_cli.auth as _auth
        _auth._global_auth_file_path = lambda: None
    except Exception:
        pass
