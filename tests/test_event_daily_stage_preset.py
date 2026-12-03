"""活动每日关卡预设：按活动目录的地图选出普通、困难或全部关卡。"""

import os
import unittest

from module.event.campaign_abcd import select_preset_stages


def folder_stages(event):
    return [file[:-3] for file in os.listdir(f'./campaign/{event}') if file.endswith('.py')]


class StagePresetTests(unittest.TestCase):
    def test_abcd_event_splits_ab_normal_and_cd_hard(self):
        stages = folder_stages('event_20240912_cn')
        self.assertEqual(select_preset_stages(stages, 'normal'), ['a1', 'a2', 'a3', 'b1', 'b2', 'b3'])
        self.assertEqual(select_preset_stages(stages, 'hard'), ['c1', 'c2', 'c3', 'd1', 'd2', 'd3'])
        self.assertEqual(select_preset_stages(stages, 'normal_hard'),
                         ['a1', 'a2', 'a3', 'b1', 'b2', 'b3', 'c1', 'c2', 'c3', 'd1', 'd2', 'd3'])

    def test_t_event_splits_t_normal_and_ht_hard_in_numeric_order(self):
        stages = folder_stages('event_20250814_cn')
        self.assertEqual(select_preset_stages(stages, 'normal'), [f't{i}' for i in range(1, 7)])
        self.assertEqual(select_preset_stages(stages, 'normal_hard'),
                         [f't{i}' for i in range(1, 7)] + [f'ht{i}' for i in range(1, 7)])

    def test_event_without_hard_stages_selects_nothing_for_hard(self):
        stages = folder_stages('event_20261022_cn')
        self.assertEqual(select_preset_stages(stages, 'hard'), [])
        self.assertEqual(select_preset_stages(stages, 'normal_hard'), [f't{i}' for i in range(1, 7)])


if __name__ == '__main__':
    unittest.main()
