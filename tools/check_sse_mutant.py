"""Known-negative: disabling only cross-event scans must break the contract."""
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ritma.sse_guard import SSEGuard

spec = importlib.util.spec_from_file_location('contracts',
    Path(__file__).resolve().parents[1] / 'tests/test_sse_guard.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
with patch.object(SSEGuard, '_scan_concatenated', lambda *args: None):
    positive = unittest.TestResult()
    module.SSEGuardContracts('test_ordinary_multi_event_values_are_released').run(positive)
    negative = unittest.TestResult()
    module.SSEGuardContracts('test_split_credentials_across_events_and_json_escapes_refuse').run(negative)
assert positive.wasSuccessful(), 'ordinary control failed'
assert len(negative.failures) == 2 and not negative.errors, 'mutant was not killed for both credentials'
print('cross-event-only mutant: ordinary control PASS; both credential controls FAIL as required')

# Isolate key traversal: keep value concatenation enabled.
with patch.object(SSEGuard, '_scan_concatenated',
                  lambda self, by_path, wire, model_text, keys: (
                      [self._scan(''.join(v)) for v in by_path.values()],
                      self._scan(''.join(wire)), self._scan(''.join(model_text)))):
    negative = unittest.TestResult()
    module.SSEGuardContracts('test_split_keys_across_events_refuse').run(negative)
assert len(negative.failures) == 2 and not negative.errors, 'split-key mutant survived'
print('key-concatenation-only mutant: both credential controls FAIL as required')

# No per-path and no wire-order join: only the model-text leaves and keys are
# scanned. The non-text split controls must now fail.
with patch.object(SSEGuard, '_scan_concatenated',
                  lambda self, by_path, wire, model_text, keys: (
                      self._scan(''.join(model_text)), self._scan(''.join(keys)))):
    negative = unittest.TestResult()
    module.SSEGuardContracts('test_realistic_split_outside_text_leaves_refuses').run(negative)
    module.SSEGuardContracts('test_bare_split_across_content_and_non_text_path_refuses').run(negative)
assert len(negative.failures) >= 2 and not negative.errors, 'no-join mutant survived'
print('no-per-path, no-wire-order mutant: non-text split controls FAIL as required')

# No wire-order join only: per-path joins still run. The bare content+text split
# must now be released, so its control must fail.
with patch.object(SSEGuard, '_scan_concatenated',
                  lambda self, by_path, wire, model_text, keys: (
                      [self._scan(''.join(v)) for v in by_path.values()],
                      self._scan(''.join(model_text)), self._scan(''.join(keys)))):
    negative = unittest.TestResult()
    module.SSEGuardContracts('test_bare_split_across_content_and_non_text_path_refuses').run(negative)
assert negative.failures and not negative.errors, 'no-wire-order mutant survived'
print('no-wire-order mutant: bare content+text split control FAILS as required')
