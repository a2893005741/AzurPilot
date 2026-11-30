"""统计曲线的自动分桶：点数受控，且最新值、变化、最值与原始条数都能从桶里精确还原。"""
import random
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from module.api import statistics_service
from module.api.statistics_service import (
    SeriesOptions, compact_axis, report, series_list, series_options, wallclock_micros)
from module.statistics import resource_stats
from tests.opsi_test_support import install_store

START = datetime(2026, 11, 1)


def make_rows(count, step_seconds=18, seed=7):
    """按固定间隔造快照行；夹带缺失值与非法时间，验证分桶与逐点的跳过规则一致。"""
    rng = random.Random(seed)
    rows = []
    for index in range(count):
        ts = (START + timedelta(seconds=step_seconds * index)).isoformat()
        rows.append({'ts': ts, 'oil': rng.randint(0, 25000), 'coin': None if index % 7 == 0 else rng.randint(0, 99999),
                     'source': 'resource'})
    rows.append({'ts': 'not-a-time', 'oil': 1})
    return rows


class SeriesBucketTests(unittest.TestCase):
    def test_without_options_points_are_unchanged(self):
        rows = make_rows(500)
        plain = series_list(rows, [('oil', '石油'), ('coin', '物资')])
        self.assertEqual(series_list(rows, [('oil', '石油'), ('coin', '物资')], SeriesOptions(max_points=500)), plain)
        self.assertNotIn('bucket', plain[0])
        self.assertEqual(len(plain[0]['points']), 500)
        self.assertEqual(len(plain[1]['points']), 500 - len(range(0, 500, 7)))
        self.assertEqual(plain[0]['points'][0], {'t': wallclock_micros(START), 'v': float(rows[0]['oil']), 's': 'resource'})

    def test_buckets_reproduce_raw_summary_exactly(self):
        rows = make_rows(30 * 24 * 200)  # 一个月、每 18 秒一条
        raw = {item['key']: item['points'] for item in series_list(rows, [('oil', '石油'), ('coin', '物资')])}
        bucketed = series_list(rows, [('oil', '石油'), ('coin', '物资')], SeriesOptions(max_points=5000))
        for item in bucketed:
            with self.subTest(key=item['key']):
                points, values = item['points'], [point['v'] for point in raw[item['key']]]
                # 一个月 5 分钟粒度约 8640 桶，超过上限；1 小时粒度 720 桶，是最细的可行粒度。
                self.assertEqual(item['bucket'], 60)
                self.assertLessEqual(len(points), 5000)
                self.assertEqual(sum(point['n'] for point in points), len(values))
                self.assertEqual(points[0]['o'], values[0])
                self.assertEqual(points[-1]['v'], values[-1])
                self.assertEqual(max(point['h'] for point in points), max(values))
                self.assertEqual(min(point['l'] for point in points), min(values))
                width = 60 * 60 * 1000000
                for point in points[:50]:
                    inside = [p['v'] for p in raw[item['key']] if point['t'] <= p['t'] < point['t'] + width]
                    self.assertEqual((point['o'], point['h'], point['l'], point['v'], point['n']),
                                     (inside[0], max(inside), min(inside), inside[-1], len(inside)))

    def test_bucketed_path_skips_the_same_values_as_point_path(self):
        rows = make_rows(3000)
        for index, odd in enumerate(('abc', float('inf'), float('nan'), '12', True, {}, None)):
            rows[index * 400]['oil'] = odd
        raw = series_list(rows, [('oil', '石油')])[0]['points']
        bucketed = series_list(rows, [('oil', '石油')], SeriesOptions(max_points=100))[0]['points']
        values = [point['v'] for point in raw]
        self.assertEqual(sum(point['n'] for point in bucketed), len(values))
        self.assertEqual((bucketed[0]['o'], bucketed[-1]['v']), (values[0], values[-1]))
        self.assertEqual((max(point['h'] for point in bucketed), min(point['l'] for point in bucketed)),
                         (max(values), min(values)))

    def test_smallest_sufficient_bucket_is_chosen(self):
        rows = make_rows(7 * 24 * 200)  # 一周：5 分钟粒度约 2016 桶
        self.assertEqual(series_list(rows, [('oil', '石油')], SeriesOptions(max_points=5000))[0]['bucket'], 5)
        self.assertEqual(series_list(rows, [('oil', '石油')], SeriesOptions(max_points=1000))[0]['bucket'], 60)
        self.assertEqual(series_list(rows, [('oil', '石油')], SeriesOptions(max_points=100))[0]['bucket'], 1440)

    def test_daily_buckets_align_to_wallclock_midnight(self):
        rows = [{'ts': '2026-11-01T23:59:59', 'oil': 1}, {'ts': '2026-11-02T00:00:00', 'oil': 2},
                {'ts': '2026-11-02T23:00:00', 'oil': 3}]
        points = series_list(rows, [('oil', '石油')], SeriesOptions(max_points=1))[0]['points']
        self.assertEqual([point['t'] for point in points],
                         [wallclock_micros(datetime(2026, 11, 1)), wallclock_micros(datetime(2026, 11, 2))])
        self.assertEqual([point['n'] for point in points], [1, 2])

    def test_keys_and_range_filter_series(self):
        rows = make_rows(1000, step_seconds=60)
        options = series_options(keys=['coin'], range_from='2026-11-01T01:00', range_to='2026-11-01T01:09')
        result = series_list(rows, [('oil', '石油'), ('coin', '物资')], options)
        self.assertEqual([item['key'] for item in result], ['coin'])
        times = [point['t'] for point in result[0]['points']]
        expected = [wallclock_micros(START + timedelta(minutes=minute)) for minute in range(60, 70) if minute % 7]
        self.assertEqual(times, expected)
        self.assertEqual(series_list(rows, [('oil', '石油')], series_options(keys=[])), [])

    def test_bucketed_series_are_not_columnized(self):
        rows = make_rows(2000)
        plain = series_list(rows, [('oil', '石油')])
        self.assertIn('axis', compact_axis(plain))
        bucketed = series_list(rows, [('oil', '石油')], SeriesOptions(max_points=100))
        self.assertEqual(compact_axis(bucketed), {'series': bucketed})

    def test_value_matrix_matches_per_column_extraction(self):
        """整行取值成矩阵与逐列取值结果一致；有行缺列或含无法转换的值时退回逐列，结果同样一致。"""
        columns = [('oil', '石油'), ('coin', '物资')]
        clean = make_rows(3000)[:-1]
        for index, odd in enumerate(('12', True, float('inf'), float('nan'), None)):
            clean[index * 500]['oil'] = odd
        missing = make_rows(3000)
        del missing[100]['coin']
        broken = make_rows(3000)
        broken[200]['coin'] = 'abc'
        options = SeriesOptions(max_points=100)
        for name, rows in (('clean', clean), ('missing', missing), ('broken', broken)):
            with self.subTest(rows=name):
                with patch.object(statistics_service, '_value_matrix', return_value=None):
                    expected = series_list(rows, columns, options)
                self.assertEqual(series_list(rows, columns, options), expected)
        self.assertIsNotNone(statistics_service._value_matrix([(0, row) for row in clean], ['oil', 'coin']))
        self.assertIsNone(statistics_service._value_matrix([(0, row) for row in missing], ['oil', 'coin']))


class ReportBucketTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix='azurpilot-bucket-')
        self.addCleanup(shutil.rmtree, self.directory, True)
        install_store(self, self.directory)
        database = Path(self.directory) / 'config' / 'azurstats_local.db'
        original = resource_stats._LOCAL_DB, resource_stats._table_ensured
        resource_stats._LOCAL_DB, resource_stats._table_ensured = str(database), False
        self.addCleanup(lambda: setattr(resource_stats, '_LOCAL_DB', original[0]))
        self.addCleanup(lambda: setattr(resource_stats, '_table_ensured', original[1]))
        resource_stats._ensure_table()
        for index in range(600):
            assert resource_stats.record_resource_snapshot(
                'default', {'Oil': index, 'Coin': 1000 - index}, observed_at=START + timedelta(minutes=index))
        self.configs = SimpleNamespace(path=lambda instance: database.parent / f'{instance}.json')

    def test_report_buckets_only_when_asked_and_raw_stays_available(self):
        plain = report(self.configs, 'default', 'resources', '2026-11', 7, 'month')
        bucketed = report(self.configs, 'default', 'resources', '2026-11', 7, 'month',
                          series_options=SeriesOptions(max_points=100))
        raw_oil = next(item for item in plain['series'] if item['key'] == 'oil')
        oil = next(item for item in bucketed['series'] if item['key'] == 'oil')
        self.assertNotIn('bucket', raw_oil)
        self.assertEqual(len(raw_oil['points']), 600)
        self.assertEqual(oil['bucket'], 60)
        self.assertEqual(sum(point['n'] for point in oil['points']), 600)
        self.assertEqual((oil['points'][0]['o'], oil['points'][-1]['v']), (0.0, 599.0))
        # 原始记录只取选中曲线，逐点完整。
        selected = report(self.configs, 'default', 'resources', '2026-11', 7, 'month',
                          series_options=series_options(keys=['oil']))
        self.assertEqual(selected['series'], [raw_oil])
        self.assertEqual(bucketed['metrics'], plain['metrics'])
        self.assertEqual(bucketed['tables'], plain['tables'])

    def test_report_reads_only_needed_columns_with_identical_series(self):
        """资源报表只读要构造的列；与读整行时的曲线逐项相同。"""
        original = resource_stats.get_resource_timeline
        requested = []

        def whole_rows(*args, columns=None, **kwargs):
            requested.append(columns)
            return original(*args, **kwargs)

        cases = {'plain': None, 'chart': SeriesOptions(max_points=100), 'raw oil': series_options(keys=['oil'])}
        for name, options in cases.items():
            with self.subTest(case=name):
                lean = report(self.configs, 'default', 'resources', '2026-11', 7, 'month', series_options=options)
                with patch.object(resource_stats, 'get_resource_timeline', whole_rows):
                    whole = report(self.configs, 'default', 'resources', '2026-11', 7, 'month', series_options=options)
                self.assertEqual(lean, whole)
        self.assertEqual(requested[-1], ('oil',))
        self.assertEqual(len(requested[0]), 9)


    def test_chart_reads_every_row_and_raw_cap_is_flagged(self):
        with patch.object(statistics_service, 'RAW_ROW_LIMIT', 250):
            chart = report(self.configs, 'default', 'resources', '2026-11', 7, 'month',
                           series_options=SeriesOptions(max_points=100))
            raw = report(self.configs, 'default', 'resources', '2026-11', 7, 'month')
        oil = next(item for item in chart['series'] if item['key'] == 'oil')
        # 图表分桶后不设行数上限：600 条全部计入，首值仍是最早一条。
        self.assertEqual(sum(point['n'] for point in oil['points']), 600)
        self.assertEqual(oil['points'][0]['o'], 0.0)
        self.assertNotIn('truncated', oil)
        self.assertFalse(any('原始记录只列出' in note for note in chart['notes']))
        # 逐点请求超出上限时只给最近的部分，并在曲线与备注上明确标出。
        raw_oil = next(item for item in raw['series'] if item['key'] == 'oil')
        self.assertEqual([point['v'] for point in raw_oil['points']], [float(value) for value in range(350, 600)])
        self.assertEqual(raw_oil['truncated'], 250)
        self.assertIn('truncated', compact_axis(raw['series'])['series'][0])
        self.assertTrue(any('原始记录只列出最近 250 条' in note for note in raw['notes']))


if __name__ == '__main__':
    unittest.main()
