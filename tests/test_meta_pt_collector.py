import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

import numpy as np
from PIL import Image

import module.config.server as server

server.server = 'cn'

from module.meta_reward import meta_reward
from module.meta_reward.assets import (BEACON_SYNC_ENTER, META_SYNC_COUNT, META_SYNC_PT, REWARD_CHECK,
                                       REWARD_ENTER, SYNC_ENTER)
from module.ocr.al_ocr import AlOcr, DEFAULT_ONNX_MODEL_VERSION, OcrSettings
from module.ocr.ocr import Digit

SCREENSHOT_DIR = (Path.home() / '.gemini/antigravity/brain'
                  / '73f7d4b8-2abd-48a9-8630-04d288dc7b53/.user_uploaded')
BEACON_SCREENSHOT = SCREENSHOT_DIR / 'media_1796029757171_aa911be6.jpg'
SYNC_SCREENSHOT = SCREENSHOT_DIR / 'media_1796029757247_4da010f9.jpg'


class MetaPtCollectorTests(unittest.TestCase):
    def setUp(self):
        self.reward = object.__new__(meta_reward.BeaconReward)
        self.reward.config = SimpleNamespace(SERVER='cn')
        self.reward.device = SimpleNamespace(image=object(), screenshot=Mock())

    @unittest.skipUnless(BEACON_SCREENSHOT.is_file() and SYNC_SCREENSHOT.is_file(), '未提供本地国服参考截图')
    def test_reference_screenshots(self):
        def load(path):
            with Image.open(path) as image:
                return np.array(image.convert('RGB').resize((1280, 720), Image.Resampling.LANCZOS))

        beacon, sync = load(BEACON_SCREENSHOT), load(SYNC_SCREENSHOT)
        self.assertTrue(BEACON_SYNC_ENTER.match(beacon))
        self.assertTrue(REWARD_CHECK.match(sync))
        self.assertFalse(BEACON_SYNC_ENTER.match(sync))
        self.assertFalse(REWARD_CHECK.match(beacon))

        # 固定使用真实 CPU 模型，避免读取用户配置或选择本机加速设备。
        settings = OcrSettings('onnx', 'cpu', False, DEFAULT_ONNX_MODEL_VERSION['azur_lane'])
        model = AlOcr(name='azur_lane', settings=settings, save_debug_images=False)
        reader = Digit(META_SYNC_PT, letter=(255, 255, 255), threshold=128)
        with patch.object(Digit, 'cnocr', new_callable=PropertyMock, return_value=model):
            self.assertEqual(reader.ocr(sync), 70000)
        self.assertTrue(reader.last_valid)

    def test_only_valid_point_totals_are_recorded(self):
        cases = ((70000, True, 70000), (0, True, 0), (200000, True, 200000),
                 (0, False, None), (70000, None, None), (-1, True, None), (200001, True, None))
        for value, valid, expected in cases:
            with self.subTest(value=value, valid=valid):
                reader = SimpleNamespace(ocr=Mock(return_value=value))
                if valid is not None:
                    reader.last_valid = valid
                with patch.object(meta_reward, 'OCR_META_SYNC_PT', reader), patch.object(meta_reward, 'LogRes') as log:
                    self.assertEqual(self.reward.record_meta_sync_pt(), expected)
                reader.ocr.assert_called_once_with(self.reward.device.image)
                if expected is None:
                    log.assert_not_called()
                else:
                    log.assert_called_once_with(self.reward.config)
                    log.return_value.record.assert_called_once_with('MetaPt', expected, observed=True)

    def test_beacon_sync_waits_for_a_new_sync_page_frame(self):
        own_beacon, loading, sync = object(), object(), object()
        self.reward.device.image = own_beacon
        frames = iter((loading, sync))
        self.reward.device.screenshot.side_effect = lambda: setattr(self.reward.device, 'image', next(frames))
        self.reward.appear = Mock(side_effect=lambda button, **kw: button is REWARD_CHECK
                                  and self.reward.device.image is sync)
        self.reward.appear_then_click = Mock(side_effect=lambda button, **kw: button is BEACON_SYNC_ENTER
                                             and self.reward.device.image is own_beacon)
        self.reward.record_meta_sync_pt = Mock()

        self.assertTrue(self.reward.beacon_sync_enter())
        self.reward.appear_then_click.assert_any_call(BEACON_SYNC_ENTER, offset=(20, 20), interval=2)
        self.assertEqual(self.reward.device.screenshot.call_count, 2)
        self.reward.appear.assert_called_with(REWARD_CHECK, offset=(20, 20))
        self.reward.record_meta_sync_pt.assert_called_once_with()
        self.assertIs(self.reward.device.image, sync)

    def test_unconfirmed_sync_page_times_out_without_recording(self):
        self.reward.appear = Mock(return_value=False)
        self.reward.appear_then_click = Mock(return_value=False)
        self.reward.record_meta_sync_pt = Mock()
        with patch.object(meta_reward, 'Timer') as timer:
            timer.return_value.start.return_value.reached.side_effect = [False, True]
            self.assertFalse(self.reward.beacon_sync_enter())
        self.reward.device.screenshot.assert_called_once_with()
        self.reward.record_meta_sync_pt.assert_not_called()

    def test_reward_completion_reads_once(self):
        self.reward.appear = Mock(return_value=True)
        self.reward.image_color_count = Mock(return_value=True)
        self.reward.record_meta_sync_pt = Mock()
        self.assertFalse(self.reward.meta_reward_receive())
        self.reward.record_meta_sync_pt.assert_called_once_with()

    def test_scheduled_reward_without_red_dot_still_enters_sync_page(self):
        self.reward.ui_ensure = Mock()
        self.reward.meta_wait_reward_page = Mock()
        self.reward.meta_sync_notice_appear = Mock(return_value=False)
        self.reward.meta_reward_notice_appear = Mock(return_value=False)
        research, sync = self.reward.device.image, object()
        self.reward.device.screenshot.side_effect = lambda: setattr(self.reward.device, 'image', sync)
        self.reward.appear = Mock(side_effect=lambda button, **kw: button is REWARD_CHECK
                                  and self.reward.device.image is sync)
        self.reward.appear_then_click = Mock(side_effect=lambda button, **kw: button is REWARD_ENTER
                                             and self.reward.device.image is research)
        self.reward.record_meta_sync_pt = Mock(side_effect=lambda: setattr(self.reward, 'last_meta_sync_pt', 70000) or 70000)

        self.assertEqual(self.reward.run(), 70000)
        self.reward.appear_then_click.assert_called_once_with(REWARD_ENTER, offset=(20, 20), interval=2)
        self.reward.device.screenshot.assert_called_once_with()
        self.reward.record_meta_sync_pt.assert_called_once_with()

    def test_research_page_below_full_sync_reads_counter_without_clicking(self):
        # 未满 100% 时「资讯同步」只提示同步值不足，必须直接读研究室中部计数。
        self.reward.appear = Mock(side_effect=lambda button, **kw: button is SYNC_ENTER)
        self.reward.appear_then_click = Mock(return_value=False)
        self.reward.record_meta_sync_pt = Mock(return_value=405)

        self.assertTrue(self.reward._sync_page_enter(True, from_research=True))
        self.reward.record_meta_sync_pt.assert_called_once_with(meta_reward.OCR_META_SYNC_COUNT)
        self.reward.appear_then_click.assert_not_called()
        self.reward.device.screenshot.assert_not_called()

    def test_research_counter_reads_current_value_only(self):
        # 资源图保留真机研究室「405/500」原样像素：红字为当前值，浅粉色目标值不得混入。
        with Image.open(META_SYNC_COUNT.file) as image:
            frame = np.array(image.convert('RGB'))
        settings = OcrSettings('onnx', 'cpu', False, DEFAULT_ONNX_MODEL_VERSION['azur_lane'])
        model = AlOcr(name='azur_lane', settings=settings, save_debug_images=False)
        reader = Digit(META_SYNC_COUNT, letter=(235, 85, 85), threshold=75)
        with patch.object(Digit, 'cnocr', new_callable=PropertyMock, return_value=model):
            self.assertEqual(reader.ocr(frame), 405)
        self.assertTrue(reader.last_valid)


if __name__ == '__main__':
    unittest.main()
