/**
 * @fileoverview 任务设置页参数分组卡的默认折叠偏好。
 *
 * 只决定分组卡进页面时是否收起；用户点分组标题展开或收起后以手动状态为准。
 */

import { prefStore } from './prefStore'

/** `mobile` —— 默认，仅窄屏（手机端）默认折叠。`always` —— 始终默认折叠。`never` —— 始终默认展开。 */
export type GroupCollapseMode = 'mobile' | 'always' | 'never'

const store = prefStore<GroupCollapseMode>('azurpilot.group-collapse', raw => raw === 'always' || raw === 'never' ? raw : 'mobile')

/** 读取默认折叠偏好：存储不可用或值无效时回落 'mobile'。 */
export const readGroupCollapse = store.read
/** 订阅默认折叠偏好变化，返回退订函数。 */
export const subscribeGroupCollapse = store.subscribe
/** 写入并持久化默认折叠偏好，随后通知所有订阅者。 */
export const setGroupCollapse = store.write
