from pathlib import Path
import unittest
from unittest.mock import patch

from openpilot.cereal import log
from openpilot.starpilot.schema_cache import inspect_cache
from tools.ci import replay_fixture_cache as fixture_cache


class TestReplayFixtureCache(unittest.TestCase):
  def test_unreviewed_recording_rejected_before_schema_load(self):
    with patch.object(fixture_cache, 'URLFile') as download:
      with self.assertRaisesRegex(ValueError, 'no reviewed immutable recording'):
        fixture_cache.verified_fixture_params('unreviewed', b'input')
      download.assert_not_called()

  def test_modified_pinned_recording_rejected_before_schema_load(self):
    segment = next(iter(fixture_cache.FIXTURES))
    with patch.object(fixture_cache, 'URLFile') as download:
      with self.assertRaisesRegex(ValueError, 'no reviewed immutable recording'):
        fixture_cache.verified_fixture_params(segment, b'changed')
      download.assert_not_called()

  def test_target_schema_drift_requires_new_review(self):
    segment = next(iter(fixture_cache.FIXTURES))
    with patch.dict(fixture_cache.FIXTURES[segment], {'input_bytes': 5}), \
         patch.object(fixture_cache, '_digest', side_effect=[fixture_cache.FIXTURES[segment]['input_sha256'], 'changed']), \
         patch.object(fixture_cache, 'URLFile') as download:
      with self.assertRaisesRegex(ValueError, 'target schema changed'):
        fixture_cache.verified_fixture_params(segment, b'input')
      download.assert_not_called()

  def test_source_schema_drift_rejected_before_decoding(self):
    segment = next(iter(fixture_cache.FIXTURES))
    with patch.dict(fixture_cache.FIXTURES[segment], {'input_bytes': 5}), \
         patch.object(fixture_cache, '_digest', side_effect=[fixture_cache.FIXTURES[segment]['input_sha256'],
                                                           fixture_cache.TARGET_CAR_SHA256, 'changed']), \
         patch.object(fixture_cache, 'URLFile') as download, \
         patch.object(fixture_cache.capnp, 'SchemaParser') as parser:
      download.return_value.read.return_value = b'changed'
      with self.assertRaisesRegex(ValueError, 'producing schema digest mismatch'):
        fixture_cache.verified_fixture_params(segment, b'input')
      parser.assert_not_called()

  def test_modified_published_reference_rejected_before_cache_creation(self):
    segment = next(iter(fixture_cache.FIXTURES))
    schema_hashes = [entry[3] for entry in fixture_cache.SOURCE_FILES.values()]
    with patch.dict(fixture_cache.FIXTURES[segment], {'input_bytes': 5}), \
         patch.object(fixture_cache, '_digest', side_effect=[fixture_cache.FIXTURES[segment]['input_sha256'],
                                                           fixture_cache.TARGET_CAR_SHA256, *schema_hashes]), \
         patch.object(fixture_cache, 'URLFile') as download, \
         patch.object(fixture_cache.capnp, 'SchemaParser'), \
         patch.object(fixture_cache, 'put_cache') as writer:
      download.return_value.read.return_value = b'changed'
      with self.assertRaisesRegex(ValueError, 'reference digest mismatch'):
        fixture_cache.verified_fixture_params(segment, b'input')
      writer.assert_not_called()

  def test_b10_current_schema_produces_a_verified_car_params_cache(self):
    init = log.Event.new_message()
    init.init('initData')
    init.initData.gitCommit = fixture_cache.B10_SOURCE_COMMIT
    init.initData.dirty = False
    event = log.Event.new_message()
    event.init('carParams')
    event.carParams.carFingerprint = 'LEAPMOTOR_B10'
    event.carParams.fingerprintSource = 'fw'
    event.carParams.openpilotLongitudinalControl = True
    event.carParams.init('safetyConfigs', 1)
    event.carParams.safetyConfigs[0].safetyModel = 'leapmotor'
    event.carParams.safetyConfigs[0].safetyParam = 1
    raw = init.to_bytes() + event.to_bytes()
    with patch.object(fixture_cache, 'B10_INPUT_BYTES', len(raw)), \
         patch.object(fixture_cache, 'B10_INPUT_SHA256', fixture_cache._digest(raw)):
      cache = fixture_cache.verified_b10_params(raw)['CarParamsCache']
    inspected = inspect_cache('CarParamsCache', cache)
    self.assertEqual(inspected.status, 'valid')
    assert inspected.payload is not None
    with fixture_cache.car.CarParams.from_bytes(inspected.payload) as params:
      self.assertEqual(params.carFingerprint, 'LEAPMOTOR_B10')
      self.assertTrue(params.openpilotLongitudinalControl)

  def test_b10_changed_recording_is_rejected(self):
    with self.assertRaisesRegex(ValueError, 'Leapmotor replay input changed'):
      fixture_cache.verified_b10_params(b'changed')

  def test_b10_changed_schemas_are_rejected(self):
    raw = b'input'
    root = Path(fixture_cache.__file__).resolve().parents[2]
    original_read = Path.read_bytes
    for name in ('opendbc_repo/opendbc/car/car.capnp', 'openpilot/cereal/log.capnp'):
      with self.subTest(schema=name):
        def changed_read(path, expected_path=root / name):
          data = original_read(path)
          return data + b'\n# changed\n' if path == expected_path else data
        with patch.object(fixture_cache, 'B10_INPUT_BYTES', len(raw)), \
             patch.object(fixture_cache, 'B10_INPUT_SHA256', fixture_cache._digest(raw)), \
             patch.object(Path, 'read_bytes', changed_read):
          with self.assertRaisesRegex(ValueError, 'Leapmotor replay schema changed'):
            fixture_cache.verified_b10_params(raw)

