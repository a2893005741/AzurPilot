// @vitest-environment jsdom
/** @fileoverview 原始记录卡：曲线分桶时改取选中曲线的逐点数据，未分桶时照旧直接用报表曲线。 */
import {cleanup, render, screen, waitFor} from '@testing-library/react'
import {afterEach, describe, expect, it, vi} from 'vitest'
import type {StatSeries, StatTable, StatisticsReport} from '../../api/types'
import {translateUi} from '../../i18n'
import {RawRecordsTable} from './raw-records'

const ui = ((key: Parameters<typeof translateUi>[1], params?: Parameters<typeof translateUi>[2]) => translateUi('zh-CN', key, params)) as never
/* 只把曲线压成「标题 + 每行时间与数值」，便于断言表格用的是哪份数据。 */
const rawTableOf = (_page: string, report: StatisticsReport | undefined): StatTable | null => report ? {
  title: report.series.map(item => item.label).join('+'), columns: ['时间', '数值'],
  rows: report.series.flatMap(item => item.points.map(point => [point.time, point.value])),
} : null
const renderTable = (table: StatTable) => <div><h3>{table.title}</h3>{table.note && <p>{table.note}</p>}<ol>{table.rows.map(row => <li key={String(row[0])}>{row.join(' ')}</li>)}</ol></div>

const rawOil: StatSeries = {key: 'oil', label: '石油', points: [
  {time: '2026-11-01 00:00:00', value: 1}, {time: '2026-11-01 00:20:00', value: 7}, {time: '2026-11-01 00:40:00', value: 3},
]}
const base = {instance: 'test', category: 'resources', month: '2026-11', metrics: [], tables: [], notes: []}

afterEach(cleanup)

describe('原始记录卡', () => {
  it('曲线已分桶时取选中曲线的逐点数据，表格逐条完整', async () => {
    const loadRaw = vi.fn(async () => [rawOil])
    const report: StatisticsReport = {...base, loadRaw, series: [
      {key: 'oil', label: '石油', bucket: 60, points: [{time: '2026-11-01 00:00:00', value: 3, open: 1, high: 7, low: 1, count: 3}]},
      {key: 'coin', label: '物资', bucket: 60, points: [{time: '2026-11-01 00:00:00', value: 5, open: 5, high: 5, low: 5, count: 1}]},
    ]}
    render(<RawRecordsTable page="resources" report={report} rawTableOf={rawTableOf} render={renderTable} ui={ui}/>)
    expect(screen.getByText('正在加载原始记录…')).toBeTruthy()
    await waitFor(() => expect(screen.getAllByRole('listitem')).toHaveLength(3))
    expect(loadRaw).toHaveBeenCalledWith(['oil'])
    expect(screen.getAllByRole('listitem').map(item => item.textContent)).toEqual(
      ['2026-11-01 00:00:00 1', '2026-11-01 00:20:00 7', '2026-11-01 00:40:00 3'])
  })

  it('逐点数据被截取时在表格上明确提示', async () => {
    const report: StatisticsReport = {...base, loadRaw: vi.fn(async () => [{...rawOil, truncated: 200000}]), series: [
      {key: 'oil', label: '石油', bucket: 60, points: [{time: '2026-11-01 00:00:00', value: 3, open: 1, high: 7, low: 1, count: 3}]},
    ]}
    render(<RawRecordsTable page="resources" report={report} rawTableOf={rawTableOf} render={renderTable} ui={ui}/>)
    await waitFor(() => expect(screen.getAllByRole('listitem')).toHaveLength(3))
    expect(screen.getByText(/原始记录只列出最近 200,000 条/)).toBeTruthy()
  })

  it('取逐点数据失败时显示原因，不把分桶结果当作原始记录', async () => {
    const report: StatisticsReport = {...base, loadRaw: vi.fn(async () => { throw new Error('连接已断开') }), series: [
      {key: 'oil', label: '石油', bucket: 60, points: [{time: '2026-11-01 00:00:00', value: 3, open: 1, high: 7, low: 1, count: 3}]},
    ]}
    render(<RawRecordsTable page="resources" report={report} rawTableOf={rawTableOf} render={renderTable} ui={ui}/>)
    await waitFor(() => expect(screen.getByText('连接已断开')).toBeTruthy())
    expect(screen.queryAllByRole('listitem')).toHaveLength(0)
  })

  it('未分桶时直接用报表曲线，不额外请求', () => {
    const loadRaw = vi.fn(async () => [rawOil])
    render(<RawRecordsTable page="resources" report={{...base, loadRaw, series: [rawOil]}} rawTableOf={rawTableOf} render={renderTable} ui={ui}/>)
    expect(screen.getAllByRole('listitem')).toHaveLength(3)
    expect(loadRaw).not.toHaveBeenCalled()
  })
})
