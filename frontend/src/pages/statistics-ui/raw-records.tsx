/**
 * @fileoverview 原始记录卡：图表曲线经后端分桶时，另取选中曲线的逐点原始数据再生成表格。
 *
 * 表格的搜索、排序与导出都基于逐点全量数据，与未分桶时完全相同；只有取数改为异步。
 */
import {useEffect, useState, type ReactNode} from 'react'
import type {StatSeries, StatTable, StatisticsReport} from '../../api/types'
import {getSelectedKeysForCategory} from '../../app/statisticsPrefs'
import {hasBucketedSeries, resolveSelectedKeys} from '../../components/statisticsData'
import type {UiTranslator} from '../../i18n'
import type {Category} from './shared'

type RawTableOf = (page: Category, report: StatisticsReport | undefined) => StatTable | null

/** 逐点数据的读取状态：按报表对象与选中曲线区分，迟到的旧响应不会覆盖新结果。 */
interface RawState {report: StatisticsReport; keyId: string; series?: StatSeries[]; error?: string}

/**
 * 渲染原始记录卡的表格。
 *
 * @param props.page 统计分类。
 * @param props.report 当前报表（曲线可能已分桶）。
 * @param props.rawTableOf 由曲线生成原始记录表的函数。
 * @param props.render 把表格包成卡片内容（折叠、编辑控件由调用方提供）。
 */
export function RawRecordsTable({page, report, rawTableOf, render, ui}: {
  page: Category
  report: StatisticsReport
  rawTableOf: RawTableOf
  render: (table: StatTable) => ReactNode
  ui: UiTranslator
}) {
  const bucketed = hasBucketedSeries(report)
  const keys = bucketed ? resolveSelectedKeys(report.series, getSelectedKeysForCategory(page, report.series)) : []
  const keyId = keys.join('\u0000')
  const [raw, setRaw] = useState<RawState>()

  useEffect(() => {
    if (!bucketed || !report.loadRaw) return
    let alive = true
    report.loadRaw(keyId ? keyId.split('\u0000') : undefined).then(
      series => { if (alive) setRaw({report, keyId, series}) },
      (error: unknown) => { if (alive) setRaw({report, keyId, error: error instanceof Error ? error.message : String(error)}) },
    )
    return () => { alive = false }
  }, [bucketed, report, keyId])

  if (!bucketed) {
    const table = rawTableOf(page, report)
    return table ? render(table) : null
  }
  // 静默刷新时先保留同一组曲线的上一份逐点数据，避免表格闪成空白。
  const current = raw && raw.keyId === keyId ? raw : undefined
  if (current?.series) {
    const table = rawTableOf(page, {...report, series: current.series})
    if (!table) return null
    // 区间过长时后端只给最近若干条逐点记录：明确提示，不让截取悄无声息。
    const truncated = current.series.find(item => item.truncated)?.truncated
    const note = truncated ? ui('stats.rawTruncated', {count: truncated.toLocaleString()}) : ''
    return render(note ? {...table, note: [table.note, note].filter(Boolean).join(' ')} : table)
  }
  const shell = rawTableOf(page, report)
  if (!shell) return null
  const note = current?.error && current.report === report ? current.error : ui('stats.rawLoading')
  return render({...shell, rows: [], note})
}
