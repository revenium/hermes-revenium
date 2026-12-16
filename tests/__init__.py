"""Test-suite preconditions.

Collection, classification, reporting and enforcement all fail closed
without a consent record (scripts/consent.sh). The suite's existing tests
exercise those paths as an operator who has opted in, so the package grants
every capability through REVENIUM_CONSENT_FILE unless a test set its own.
Tests of the consent gates themselves strip REVENIUM_* from their
environment and see the real default.
"""
import json as _json
import os as _os
import tempfile as _tempfile

if "REVENIUM_CONSENT_FILE" not in _os.environ:
    _fd, _path = _tempfile.mkstemp(prefix="revenium-test-consent-", suffix=".json")
    with _os.fdopen(_fd, "w") as _fh:
        _json.dump({name: True for name in (
            "collectUsage", "classifyTasks", "reportToRevenium", "attributeSubscribers", "enforceBudgets",
            "estimateJobValue")}, _fh)
    _os.environ["REVENIUM_CONSENT_FILE"] = _path
