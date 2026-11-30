/**
 * @fileoverview 统计数据管道的回归测试：线上格式折算、时间聚合、多源合并与涨跌分段。
 */

import { describe, expect, it } from 'vitest'
import {aggregatePoints, buildSeriesView, hasBucketedSeries, isActionPointSeries, mergeMultiSeriesRows, normalizeReport, riseFallDeltas, riseFallSegments} from './statisticsData'
import type {StatPoint} from '../api/types'

describe('仓库趋势传输', () => {
  it('逐点和共用时间轴都保留物品模板图标与真实数量', () => {
    const base = {instance: 'test', category: 'storage', month: '2026-10', metrics: [], tables: [], notes: []}
    const icon = 'storage:storage_items/CognitiveChipsII'
    for (const wire of [
      {...base, series: [{key: 'chips', label: '心智单元II', icon, points: [{t: 1790985600000000, v: 1204, s: '仓库统计'}]}]},
      {...base, axis: [1790985600000000], series: [{key: 'chips', label: '心智单元II', icon, values: [1204], sources: ['仓库统计']}]},
    ]) {
      expect(normalizeReport(wire).series[0]).toEqual({key: 'chips', label: '心智单元II', icon,
        points: [{time: '2026-10-03 00:00:00', value: 1204, source: '仓库统计'}]})
    }
  })
})

describe('统计时间聚合', () => {
  it('K 线保留开高低收以及零值，不用平均值代替收盘', () => {
    const points = [10, 30, 0, 20].map((value, index) => ({time: `2026-09-13 10:0${index}:00`, value}))
    expect(aggregatePoints(points, 60)).toEqual([{time: '2026-09-13 10:00:00', open: 10, close: 20, low: 0, high: 30, count: 4}])
  })
  it('日聚合按本地自然日分桶，原始视图保留同一时刻的多次记录', () => {
    const points = [{time: '2026-09-13 23:59:00', value: 1}, {time: '2026-09-14 00:01:00', value: 2}, {time: '2026-09-14 00:01:00', value: 3}]
    expect(aggregatePoints(points, 1440)).toHaveLength(2)
    expect(aggregatePoints(points, 0)).toHaveLength(3)
  })
})

describe('多数据源行合并', () => {
  it('按时间戳将多个数据源对齐合并并降序排列', () => {
    const seriesList = [
      {key: 'oil', label: '石油', points: [{time: '2026-09-20 12:00:00', value: 1000, source: '出击'}, {time: '2026-09-20 13:00:00', value: 900, source: '出击'}]},
      {key: 'coin', label: '物资', points: [{time: '2026-09-20 12:00:00', value: 50000, source: '出击'}, {time: '2026-09-20 14:00:00', value: 60000, source: '委托'}]},
      {key: 'cube', label: '魔方', points: [{time: '2026-09-20 13:00:00', value: 300, source: '出击'}]},
    ]
    const rows = mergeMultiSeriesRows(seriesList)
    expect(rows).toEqual([
      ['2026-09-20 14:00:00', '—', 60000, '—', '委托'],
      ['2026-09-20 13:00:00', 900, '—', 300, '出击'],
      ['2026-09-20 12:00:00', 1000, 50000, '—', '出击'],
    ])
  })

  it('支持时间范围过滤', () => {
    const seriesList = [
      {key: 'oil', label: '石油', points: [{time: '2026-09-20 10:00:00', value: 100}, {time: '2026-09-20 12:00:00', value: 200}]},
    ]
    const rows = mergeMultiSeriesRows(seriesList, '2026-09-20T11:00')
    expect(rows).toHaveLength(1)
    expect(rows[0]?.[0]).toBe('2026-09-20 12:00:00')
  })
})

describe('riseFallDeltas', () => {
  it('首点记 0，其后按相邻两点做差', () => {
    expect(riseFallDeltas([10, 12, 9, 9, null, 15])).toEqual([0, 2, -3, 0, 0, 0])
  })
})

describe('riseFallSegments 与行动力识别', () => {
  it('按方向分段，涨与持平同组，段间用 "-" 断开', () => {
    const {rise, fall} = riseFallSegments([1, 2, 3, 4], [10, 12, 9, 9])
    expect(rise).toEqual([[1, 10], [2, 12], '-', [3, 9], [4, 9], '-'])
    expect(fall).toEqual([[2, 12], [3, 9], '-'])
  })

  it('行动力按固定键识别，标签可兜底', () => {
    expect(isActionPointSeries({key: 'ap', label: '别的名字'}, '行动力')).toBe(true)
    expect(isActionPointSeries({key: 'mileage', label: '行动力'}, '行动力')).toBe(true)
    expect(isActionPointSeries({key: 'mileage', label: '海里数'}, '行动力')).toBe(false)
  })
})

describe('后端分桶曲线', () => {
  /* 每 7 分钟一条、共 300 条的原始点；值有起伏，含 0 与重复。 */
  const raw: StatPoint[] = Array.from({length: 300}, (_, index) => {
    const date = new Date(Date.UTC(2026, 10, 1, 0, index * 7))
    const pad = (value: number) => String(value).padStart(2, '0')
    return {time: `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())} ${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}:00`,
      value: (index * 37) % 101, source: ''}
  })
  /* 模拟后端：按 60 分钟分桶，每桶带首值、最值、末值与条数。 */
  const serverBuckets = aggregatePoints(raw, 60).map(bucket => ({time: bucket.time, value: bucket.close, source: '', open: bucket.open, high: bucket.high, low: bucket.low, count: bucket.count}))

  it('线上分桶点还原首值、最值与条数，并标出粒度', () => {
    const wire = {instance: 'test', category: 'resources', month: '2026-11', metrics: [], tables: [], notes: [],
      series: [{key: 'oil', label: '石油', bucket: 60, points: [{t: 1793491200000000, v: 5, o: 1, h: 9, l: 0, n: 12}]}]}
    const report = normalizeReport(wire)
    expect(report.series[0]).toEqual({key: 'oil', label: '石油', icon: undefined, bucket: 60,
      points: [{time: '2026-11-01 00:00:00', value: 5, source: '', open: 1, high: 9, low: 0, count: 12}]})
    expect(hasBucketedSeries(report)).toBe(true)
    expect(hasBucketedSeries(normalizeReport({...wire, series: [{key: 'oil', label: '石油', points: [{t: 1793491200000000, v: 5}]}]}))).toBe(false)
  })

  it('逐点与共用时间轴两种格式都保留截取上限', () => {
    const base = {instance: 'test', category: 'resources', month: '2026-11', metrics: [], tables: [], notes: []}
    for (const wire of [
      {...base, series: [{key: 'oil', label: '石油', truncated: 200000, points: [{t: 1793491200000000, v: 5}]}]},
      {...base, axis: [1793491200000000], series: [{key: 'oil', label: '石油', truncated: 200000, values: [5]}]},
    ]) expect(normalizeReport(wire).series[0]?.truncated).toBe(200000)
  })

  it('最新值、变化、最值与原始条数与逐点计算完全一致', () => {
    const options = {selectedKeys: ['oil'], mode: 'line' as const, bucket: 0, from: '', to: ''}
    const exact = buildSeriesView([{key: 'oil', label: '石油', points: raw}], options).seriesData[0]
    const view = buildSeriesView([{key: 'oil', label: '石油', bucket: 60, points: serverBuckets}], options)
    const bucketed = view.seriesData[0]
    expect(view.serverBucket).toBe(60)
    expect(view.effectiveBucket).toBe(60)
    expect(bucketed && exact && [bucketed.latest, bucketed.change, bucketed.maximum, bucketed.minimum, bucketed.count])
      .toEqual(exact && [exact.latest, exact.change, exact.maximum, exact.minimum, exact.count])
    expect(exact?.count).toBe(300)
  })

  it('再聚成更粗的粒度时与从原始点直接聚合相同，更细的粒度退回后端粒度', () => {
    expect(aggregatePoints(serverBuckets, 1440)).toEqual(aggregatePoints(raw, 1440))
    const fine = buildSeriesView([{key: 'oil', label: '石油', bucket: 60, points: serverBuckets}], {selectedKeys: ['oil'], mode: 'line', bucket: 5, from: '', to: ''})
    expect(fine.effectiveBucket).toBe(60)
    const coarse = buildSeriesView([{key: 'oil', label: '石油', bucket: 60, points: serverBuckets}], {selectedKeys: ['oil'], mode: 'line', bucket: 1440, from: '', to: ''})
    expect(coarse.effectiveBucket).toBe(1440)
  })

  it('分桶曲线不再按桶起点裁剪起止时间：后端已按原始点筛过', () => {
    const view = buildSeriesView([{key: 'oil', label: '石油', bucket: 60, points: serverBuckets}], {selectedKeys: ['oil'], mode: 'line', bucket: 0, from: '2026-11-01T00:30', to: ''})
    expect(view.seriesData[0]?.points).toHaveLength(serverBuckets.length)
  })
})
