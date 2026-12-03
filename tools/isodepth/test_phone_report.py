import json
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from phone_report import session_report


class PhoneReportTest(unittest.TestCase):
    def test_paired_capture_with_tracking_cross_layer_and_independent_references(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'session.json').write_text(json.dumps({'format_version': 1, 'planned_frames': 2}))
            (root / 'complete').write_text('2\n')
            depth = np.tile(0.5 + 0.1 * np.arange(30, dtype=np.float32), (20, 1))
            reference = root / 'reference.npy'
            np.save(reference, depth + 0.1)
            (root / 'contours.json').write_text(json.dumps({'1': [[[5, 0], [5, 19]]], '2': [[[15, 0], [15, 19]]]}))
            truth = root / 'truth.json'
            truth.write_text(json.dumps({key: {'axial_depth': reference.name, 'contours': 'contours.json'}
                                         for key in ('000', '001')}))
            for index in range(2):
                frame = root / f'{index:03d}'
                frame.mkdir()
                depth.astype('<f4').tofile(frame / 'depth.f32')
                rgba = np.zeros((20, 30, 4), dtype=np.uint8)
                rgba[:, 5, 3] = 255
                rgba.tofile(frame / 'legacy.rgba')
                (frame / 'rgb.jpg').write_bytes(cv2.imencode('.jpg', rgba[:, :, :3])[1].tobytes())
                payload = {'frame': index, 'camera_timestamp_ns': (index + 1) * 250_000_000,
                           'processing_order': ['legacy', 'spline'] if index == 0 else ['spline', 'legacy'],
                           'depth_width': 30, 'depth_height': 20, 'legacy_width': 30, 'legacy_height': 20,
                           'roi': [0, 0, 30, 20], 'levels_m': [1, 2], 'undistorted': False,
                           'contour_ms': {'legacy': 4, 'spline': 2, 'tracking': 1},
                           'spline': [curve(1, 5 + 2 * index, 0), curve(2, 15 + 2 * index, 0)],
                           'tracked': [curve(1, 5 + index, 1, bool(index)), curve(2, 15 + index, 2, bool(index))]}
                (frame / 'frame.json').write_text(json.dumps(payload))
            preview = root / 'preview.png'
            result = session_report(root, True, 2, truth, preview=preview)
            self.assertTrue(result['complete'])
            self.assertTrue(preview.is_file())
            self.assertEqual(result['paired_contour_timings']['tracked_total']['median_ms'], 3)
            first, second = result['frames']
            self.assertEqual(first['adjacent_layers'][0]['links'], [[1, 2]])
            self.assertEqual(second['retained_tracks'], 2)
            self.assertLess(second['fixed_view_temporal_px']['tracked'], second['fixed_view_temporal_px']['spline'])
            self.assertAlmostEqual(first['depth_vs_independent_reference']['comparison']['axial_depth']['mae_m'], 0.1, places=5)
            self.assertEqual(result['confidence_vs_independent_contours']['tracked']['count'], 4)
            self.assertIn('spline_gated', {row['method'] for row in first['curve_vs_independent_reference']})


def curve(level, x, uid, smoothed=False):
    return {'meters': level, 'confidence': 0.9, 'id': uid, 'smoothed': smoothed,
            'points': [x + 0.5, 0.5, x + 0.5, 6.5, x + 0.5, 13.5, x + 0.5, 19.5]}


if __name__ == '__main__':
    unittest.main()
