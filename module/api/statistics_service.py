"""复用既有统计源，为分类页面提供指标、时间线和可导出的明细。"""
from __future__ import annotations

import math
import threading
from datetime import datetime, timedelta
from operator import itemgetter
from typing import TYPE_CHECKING, NamedTuple

# numpy 只在分桶时按需导入：WebSocket 推送循环会在事件循环线程里导入本模块取指纹，
# 顶层导入 numpy 会让首次导入阻塞事件循环。
if TYPE_CHECKING:
    import numpy as np

from module.api.protocol import ApiError
from module.persistence.database import configured_database, get_database
from module.statistics.metric_catalog import TABLE_INFO, metric_meaning, table_header

_loot_lock = threading.Lock()


def get_statistics_fingerprint(instance: str, directory=None) -> str:
    """检测总库、已提交 WAL 和实例配置的修改时间与大小。"""
    database = get_database(directory)
    parts = []
    for label, path in (('business', database.path), ('wal', database.path.with_name(database.path.name + '-wal')),
                        ('config', database.directory / (instance + '.json'))):
        try:
            stat = path.stat()
            parts.append(f'{label}:{stat.st_mtime_ns}:{stat.st_size}')
        except OSError:
            parts.append(label + ':none')
    return ';'.join(parts)


@configured_database
def refresh_loot(configs, instance: str) -> dict:
    """重新计算已有本地掉落记录，复用旧界面刷新操作。

    Args:
        configs: 配置管理服务实例。
        instance: 实例名称。

    Returns:
        dict: 包含刷新成功标识的字典。
    """
    configs.path(instance)
    from module.statistics.azurstats import AzurStats
    with _loot_lock:
        AzurStats.get_meowofficer_farming(instance=instance)
    return {'refreshed': True}


RESOURCE_LABELS = {
    'Oil': '石油', 'Coin': '物资', 'Gem': '钻石', 'Cube': '心智魔方', 'Pt': '活动 PT',
    'Core': '核心数据', 'Medal': '荣誉勋章', 'Merit': '功勋', 'GuildCoin': '舰队币',
    'ActionPoint': '行动力', 'YellowCoin': '作战补给凭证', 'PurpleCoin': '特别兑换凭证',
    'MetaPt': 'META 点数',
}


def table(title: str, columns: list[str], rows: list[list], note: str = '', default_sort: dict = None,
          key: str = None) -> dict:
    """构造前端通用的数据表格结构字典。

    Args:
        title: 表格标题。
        columns: 列名称列表。
        rows: 数据行列表。
        note: 表格备注或提示说明。
        default_sort: 默认排序规则字典，如 ``{'index': 0, 'descending': True}``。
        key: 稳定的表格键，供 MCP 等调用方引用；缺省时退回标题。

    Returns:
        dict: 格式化后的表格结构字典。
    """
    result = {'key': key or title, 'title': title, 'columns': columns, 'rows': rows, 'note': note}
    if key:
        # 键、列键与说明来自同一份目录，避免 MCP 侧再维护一套中文列名映射。
        header = table_header(key)
        if len(header['keys']) == len(columns):
            result['column_keys'] = header['keys']
        result['meaning'] = TABLE_INFO.get(key, {}).get('meaning', '')
    if default_sort is not None:
        result['defaultSort'] = default_sort
    return result


# 1970-01-01 的日期序数：与日期序数相减即可得到协调世界时秒数。
EPOCH_ORDINAL = 719163


def wallclock_micros(timestamp: datetime) -> int:
    """把墙上时钟编码为微秒整数：按协调世界时解释，客户端同样按协调世界时取回，换时区访问也不偏移。"""
    seconds = (timestamp.toordinal() - EPOCH_ORDINAL) * 86400         + timestamp.hour * 3600 + timestamp.minute * 60 + timestamp.second
    return seconds * 1000000 + timestamp.microsecond


def compact_axis(series_list: list) -> dict:
    """时间轴完全一致时改列式下发：共用一份时间轴，数值按序列成数组。

    九条资源序列取自同一批快照，时刻逐点相同；逐点各带一份时间戳会造成九倍重复。
    轴不一致（其它分类可能不同源）、没有点或已分桶（列式放不下开高低与条数）时按逐点形式返回。

    Args:
        series_list: 报表里的序列列表。

    Returns:
        dict: 含 axis 与列式 series，或原样的 series。
    """
    if not series_list or not series_list[0]['points'] or any(item.get('bucket') for item in series_list):
        return {'series': series_list}
    times = [point['t'] for point in series_list[0]['points']]
    if any([point['t'] for point in item['points']] != times for item in series_list):
        return {'series': series_list}
    columns = []
    for item in series_list:
        column = {'key': item['key'], 'label': item['label'],
                  'values': [point['v'] for point in item['points']]}
        if item.get('icon'):
            column['icon'] = item['icon']
        if item.get('truncated'):
            column['truncated'] = item['truncated']
        sources = [point.get('s', '') for point in item['points']]
        if any(sources):
            column['sources'] = sources
        columns.append(column)
    return {'axis': times, 'series': columns}


def series(rows: list[dict], key: str, label: str, options: 'SeriesOptions' = None) -> dict | None:
    """提取时间线序列数据，保留真实采集时间与来源，跳过无效值。

    绝不把缺失值补充为零。

    Args:
        rows: 包含时间戳与属性值的数据字典列表。
        key: 数据字段键名。
        label: 展现标签名称。
        options: 序列的筛选与分桶选项，见 ``SeriesOptions``。

    Returns:
        dict: 包含字段键、标签及按时间排序的数据点列表字典；被 ``options.keys`` 排除时为 None。
    """
    result = series_list(rows, [(key, label)], options)
    return result[0] if result else None


# 自动分桶可选的粒度（分钟），与前端「采样粒度」一致；按从细到粗尝试。
BUCKET_MINUTES = (5, 60, 1440)


class SeriesOptions(NamedTuple):
    """报表序列的筛选与分桶选项；全部缺省时逐点返回全部序列，与旧接口一致。

    Attributes:
        max_points: 同一批序列中有一条超过该点数时，整批按最细的足够粒度分桶。
        keys: 只构造这些序列；None 表示全部。
        since: 只保留不早于该墙上时钟微秒的点。
        until: 只保留不晚于该墙上时钟微秒的点。
    """
    max_points: int | None = None
    keys: frozenset | None = None
    since: int | None = None
    until: int | None = None


def series_options(max_points: int = None, keys: list = None, range_from: str = None,
                   range_to: str = None) -> SeriesOptions:
    """由接口参数构造序列选项；起止时间为图表的本地墙上时钟分钟，两端都含（终点含到该分钟 59.999 秒）。

    起点晚于终点时与前端筛选一样得到空曲线，由前端提示，不报错。

    Raises:
        ApiError: 起止时间无法解析 (INVALID_PARAMS)。
    """
    try:
        since = wallclock_micros(datetime.fromisoformat(range_from)) if range_from else None
        until = wallclock_micros(datetime.fromisoformat(range_to)) + 59999000 if range_to else None
    except ValueError as exc:
        raise ApiError('INVALID_PARAMS', '时间范围格式应为 YYYY-MM-DDTHH:MM') from exc
    return SeriesOptions(max_points=max_points, keys=frozenset(keys) if keys is not None else None,
                         since=since, until=until)


def _as_float(value) -> float:
    """逐个转换数值；缺失或无法转换的记为 NaN，与逐点路径一样被跳过。"""
    if value is None:
        return math.nan
    try:
        return float(value)
    except (TypeError, ValueError):
        return math.nan


def _column_values(timed: list[tuple], key: str) -> np.ndarray:
    """取一列数值为浮点数组，缺失记为 NaN；整列能直接转换时走向量化，否则逐个转换。"""
    import numpy as np
    raw = [row.get(key) for _, row in timed]
    try:
        return np.array(raw, dtype=float)
    except (TypeError, ValueError):
        return np.array([_as_float(value) for value in raw], dtype=float)


def _value_matrix(timed: list[tuple], keys: list[str]) -> np.ndarray | None:
    """一次取出各行全部曲线列为浮点矩阵（每列一条曲线），缺失记为 NaN。

    逐列逐行 ``row.get`` 在十几万行、九条曲线时是分桶的主要开销；这里用 C 实现的 itemgetter 按行取。
    有行缺列或某列含无法整体转换的值时返回 None，由调用方逐列走 ``_column_values``，规则不变。
    """
    import numpy as np
    getter = itemgetter(*keys)
    try:
        return np.array([getter(row) for _, row in timed], dtype=float).reshape(len(timed), len(keys))
    except (KeyError, TypeError, ValueError):
        return None


def _bucket_starts(micros: np.ndarray, minutes: int) -> np.ndarray:
    """桶起点按墙上时钟截断，与前端按本地时间截断一致（墙上时钟按协调世界时编码）。"""
    width = minutes * 60 * 1000000
    return micros - micros % width


def _bucket_count(micros: np.ndarray, minutes: int) -> int:
    """已排序点位按该粒度分桶后的桶数。"""
    import numpy as np
    if not len(micros):
        return 0
    starts = _bucket_starts(micros, minutes)
    return int(np.count_nonzero(starts[1:] != starts[:-1])) + 1


def bucket_points(micros: np.ndarray, values: np.ndarray, minutes: int) -> list[dict]:
    """把按时间排好序的点位聚成开高低收桶。

    每桶保留首值、最高、最低、末值与条数：最新值、区间变化、最值与原始条数都能从桶里精确还原。

    Args:
        micros: 已按时间升序排列的墙上时钟微秒。
        values: 与 micros 等长的有限数值。
        minutes: 桶宽（分钟）。

    Returns:
        list[dict]: ``{'t': 桶起点, 'v': 末值, 'o': 首值, 'h': 最高, 'l': 最低, 'n': 条数}``。
    """
    if not len(values):
        return []
    import numpy as np
    starts = _bucket_starts(micros, minutes)
    edges = np.flatnonzero(starts[1:] != starts[:-1]) + 1
    heads = np.concatenate(([0], edges))
    tails = np.concatenate((edges - 1, [len(values) - 1]))
    counts = np.diff(np.concatenate((heads, [len(values)])))
    return [{'t': t, 'v': v, 'o': o, 'h': h, 'l': low, 'n': n} for t, v, o, h, low, n in zip(
        starts[heads].tolist(), values[tails].tolist(), values[heads].tolist(),
        np.maximum.reduceat(values, heads).tolist(), np.minimum.reduceat(values, heads).tolist(), counts.tolist())]


def series_list(rows: list[dict], columns: list[tuple], options: SeriesOptions = None) -> list[dict]:
    """同一批行提取多条序列：时间戳只解析、排序一次，结果与逐条调用 series() 相同。

    资源快照一个月可达十几万行、九条序列，逐条解析时间戳是报表的主要开销。
    给出 ``options.max_points`` 且有序列超出时，这一批序列统一按最细的足够粒度分桶，
    序列带 ``bucket``（分钟），点位改为开高低收与条数；逐点原始数据由不带 max_points 的请求取回。
    分桶用数组运算完成，跳过缺失与非有限值的规则与逐点路径相同。

    Args:
        rows: 包含时间戳与属性值的数据字典列表。
        columns: ``[(字段键, 标签), ...]``。
        options: 序列的筛选与分桶选项。

    Returns:
        list[dict]: 与 columns 同序的序列字典列表（被 ``options.keys`` 排除的不返回）。
    """
    options = options or SeriesOptions()
    columns = [(key, label) for key, label in columns if options.keys is None or key in options.keys]
    if not columns:
        return []
    timed = []
    for row in rows:
        try:
            timestamp = datetime.fromisoformat(str(row['ts']))
        except (KeyError, ValueError, TypeError):
            continue
        micros = wallclock_micros(timestamp)
        if (options.since is not None and micros < options.since) or (options.until is not None and micros > options.until):
            continue
        timed.append((micros, row))
    # 稳定排序：先排再筛与逐条「先筛再排」的点序一致。
    timed.sort(key=lambda item: item[0])

    # 行数不超过上限时任何一条曲线都不可能超出，直接走逐点路径。
    if options.max_points is not None and len(timed) > options.max_points:
        import numpy as np
        micros = np.fromiter((item[0] for item in timed), dtype=np.int64, count=len(timed))
        matrix = _value_matrix(timed, [key for key, _ in columns])
        arrays = []
        for index, (key, label) in enumerate(columns):
            values = matrix[:, index] if matrix is not None else _column_values(timed, key)
            finite = np.isfinite(values)
            arrays.append((key, label, micros[finite], values[finite]))
        if max(len(values) for *_, values in arrays) > options.max_points:
            minutes = next((size for size in BUCKET_MINUTES
                            if max(_bucket_count(times, size) for _, _, times, _ in arrays) <= options.max_points),
                           BUCKET_MINUTES[-1])
            return [{'key': key, 'label': label, 'bucket': minutes, 'points': bucket_points(times, values, minutes)}
                    for key, label, times, values in arrays]

    result = []
    for key, label in columns:
        points = []
        for micros, row in timed:
            value = row.get(key)
            try:
                if value is None or not math.isfinite(float(value)):
                    continue
            except (ValueError, TypeError):
                continue
            point = {'t': micros, 'v': float(value)}
            if row.get('source'):
                point['s'] = row['source']
            points.append(point)
        result.append({'key': key, 'label': label, 'points': points})
    return result


# 不分桶（原始记录表、导出、MCP）时单次最多读取的快照行数，约合一个多月的资源快照。
# 更长的区间只保留最近的部分，曲线带 truncated 供原始记录表提示；图表请求按 max_points 分桶，输出点数有界，不限行数。
RAW_ROW_LIMIT = 200000


def _row_limit(series_options: SeriesOptions = None) -> int | None:
    """本次请求的快照行数上限；分桶的图表请求不设上限。"""
    return None if series_options is not None and series_options.max_points is not None else RAW_ROW_LIMIT


def _cap_rows(rows: list, limit: int | None, result: dict) -> tuple:
    """超出上限时只保留最近的 limit 行，并在报表备注中说明。"""
    if limit is None or len(rows) <= limit:
        return rows, False
    result['notes'].append(f'记录超过 {limit:,} 条，原始记录只列出最近 {limit:,} 条；'
                           '图表包含全部记录，缩短时间范围可查看更早的原始记录。')
    return rows[-limit:], True


def _mark_truncated(series_items: list, truncated: bool) -> list:
    """被截取的逐点曲线标出行数上限，原始记录表与导出据此提示，不让截取悄无声息。"""
    if truncated:
        for item in series_items:
            item['truncated'] = RAW_ROW_LIMIT
    return series_items


def _research_record_rows(instance: str, start: datetime, end: datetime, scope: str) -> list[list]:
    """获取指定区间内的科研掉落记录，供「掉落记录」表使用。

    只列当前视图认定的物品：那一次只掉了本视图不看的物品时，不算作一次有效掉落。

    Args:
        instance: 实例名称。
        start: 区间起点（含）。
        end: 区间终点（不含）。
        scope: 视图口径。

    Returns:
        list[list]: 表格数据行列表，每行为 [时间, 项目, 期数, 掉落物]。
    """
    from module.statistics.cl1_database import db as cl1_db
    from module.statistics.research_stats import item_info, should_show

    entries = []
    cursor = start.replace(day=1)
    while cursor < end:
        entries.extend(cl1_db.get_research_drop(instance, cursor.year, cursor.month))
        cursor = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
    entries = [entry for entry in entries
               if start.isoformat(sep=' ') <= str(entry.get('ts', '')).replace('T', ' ') < end.isoformat(sep=' ')]
    entries.sort(key=lambda entry: entry['ts'])
    rows = []
    for entry in entries:
        shown = [(item_info(name)['zh'], amount) for name, amount in (entry.get('items') or {}).items()
                 if should_show(name, scope=scope)]
        if not shown:
            continue
        rows.append([
            entry['ts'], entry.get('project') or '—', entry.get('series') or '—',
            '、'.join(f'{zh} x{amount}' for zh, amount in shown),
        ])
    return rows


def _month_end(moment: datetime) -> datetime:
    """计算指定时刻所在月份的下月 1 号（0 点）。

    Args:
        moment: 基准时间对象。

    Returns:
        datetime: 下月首日零点的时间对象。
    """
    return (moment.replace(day=28) + timedelta(days=4)).replace(day=1)


def _trend_window(selected: datetime, now: datetime, period: str, days: int) -> tuple:
    """给出资源类趋势窗口的起止时间：日取最近 N 天，周取本周，月取选定月份。"""
    if period == 'month':
        start = selected.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        # 窗口两端都含，上界取本月最后一刻。
        return start, _month_end(start) - timedelta(microseconds=1)
    if period == 'week':
        start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=now.weekday())
        return start, now
    return now - timedelta(days=days), now


@configured_database
def report(configs, instance: str, category: str, month: str, days: int, period: str,
           research_series: int = 0, research_scope: str = 'series', loot_task: str = None,
           include_series: bool = True, series_options: SeriesOptions = None,
           storage_item: str = None) -> dict:
    """生成并获取指定维度的统计报表。"""
    configs.path(instance)
    return _report(configs, instance, category, month, days, period,
                   research_series, research_scope, loot_task, include_series=include_series,
                   series_options=series_options, storage_item=storage_item)


def _report(configs, instance: str, category: str, month: str, days: int, period: str,
            research_series: int = 0, research_scope: str = 'series', loot_task: str = None,
            include_series: bool = True, series_options: SeriesOptions = None,
            storage_item: str = None) -> dict:
    """生成并获取指定维度的统计报表。

    支持资源变动趋势、大世界运营、委托收益、舰船经验以及科研和大世界掉落明细。

    Args:
        configs: 配置管理服务实例。
        instance: 实例名称。
        category: 统计分类（resources, opsi, action, commission, ships, research, loot, storage）。
        month: 目标月份，格式为 ``YYYY-MM``。
        days: 趋势查询天数。
        period: 汇总周期（day, week, month）。
        research_series: 科研期数过滤编号。
        research_scope: 科研口径范围（series, consumable 等）。
        loot_task: 掉落所属任务过滤名称。
        include_series: 是否构造时间序列。
        series_options: 序列的筛选与分桶选项；缺省逐点返回全部序列。
        storage_item: 仓库物品图标标识；指定后只读取该物品的库存和历史。

    Returns:
        dict: 统计报表数据字典，包含 metrics 指标、series 时间序列、tables 表格及 notes 备注。

    Raises:
        ApiError: 月份格式错误或超出有效年份范围 (INVALID_PARAMS)。
    """
    now = datetime.now()
    try:
        selected = datetime.strptime(month, '%Y-%m') if month else now.replace(day=1)
    except ValueError as exc:
        raise ApiError('INVALID_PARAMS', '月份格式应为 YYYY-MM') from exc
    if not 2020 <= selected.year <= 9998:
        raise ApiError('INVALID_PARAMS', '统计月份应在 2020 至 9998 年之间')
    year, month_number = selected.year, selected.month
    result = {'instance': instance, 'category': category, 'month': f'{year:04d}-{month_number:02d}',
              'metrics': [], 'series': [], 'tables': [], 'notes': []}

    def metric(key, label, value, unit='', icon=None):
        entry = {'key': key, 'label': label, 'value': value, 'unit': unit,
                 'meaning': metric_meaning(category, key, label)}
        if icon:
            # 前端按 icon 找图标，找不到就用 label 查内置表；科研物品写 'research:<模板名>'
            entry['icon'] = icon
        result['metrics'].append(entry)

    if category == 'storage':
        from pathlib import Path
        from module.statistics.storage_snapshot import get_storage_timeline, latest_snapshot
        from module.storage.statistics_recognition import StorageCatalog
        catalog = StorageCatalog()
        database = getattr(configs, 'database', None) or get_database(Path(configs.path(instance)).parent)
        snapshot = latest_snapshot(instance, database=database)
        if catalog.full:
            icons = {item['id']: 'storage:templates/' + item['warehouse_template'] for item in catalog.items}
        else:
            icons = {item['id']: 'storage:' + item['templates'][0].removeprefix('assets/stats/').removesuffix('.png')
                     for item in catalog.items}
        if snapshot is None:
            result['notes'].append('尚未运行仓库统计任务。运行并完成完整扫描后才会更新物品数量。')
            items = [dict(item, amount=None) for item in catalog.items]
        else:
            items = catalog.merge_items(snapshot['items'])
            result['notes'].append(f"最近完整扫描：{snapshot['finished_at']}；服务器：{snapshot['server']}；复核 {snapshot['pages']} 页。")
            if snapshot['catalog_version'] != catalog.version:
                result['notes'].append('模板目录已更新，当前显示上次扫描结果，请重新运行仓库统计任务。')
        if storage_item:
            items = [item for item in items if icons.get(item['id']) == storage_item]
        result['notes'].append('刷新只读取已有快照；未发现的物品显示“未发现”，不把无法确认的数量当成 0。')
        result['tables'] = [table('仓库物品', ['图标', '物品', '分类', '数量', '状态'],
            [[icons.get(item['id'], ''), item['name'], item['group'], item['amount'],
              '未扫描' if snapshot is None else '已复核' if item['amount'] is not None else '未发现']
             for item in items], key='storage_items')]
        result['tables'][0]['note'] = ' '.join(result['notes'])
        if include_series:
            start, end = _trend_window(selected, now, period, days)
            item_ids = None
            if storage_item:
                selected_ids = {item['id'] for item in items}
                item_ids = sorted(selected_ids | {alias for alias, target in catalog.aliases.items()
                                                  if target in selected_ids})
            limit = _row_limit(series_options)
            rows = (get_storage_timeline(instance, since=start.isoformat(sep=' '), until=end.isoformat(sep=' '),
                                         through_id=snapshot['id'], item_ids=item_ids, database=database,
                                         limit=-1 if limit is None else limit + 1) if snapshot else [])
            rows, truncated = _cap_rows(rows, limit, result)
            rows = catalog.merge_timeline(rows)
            series_items = items if storage_item or (catalog.full and snapshot is not None) else catalog.items
            columns = [(item['id'], item['name']) for item in series_items
                       if storage_item or not catalog.full or item['id'] in catalog.tracked_ids
                       or item.get('amount') is not None]
            result['series'] = _mark_truncated([dict(entry, icon=icons.get(entry['key'], ''))
                                                for entry in series_list(rows, columns, series_options)], truncated)
            result['notes'].append('趋势与原始记录只包含成功扫描中已确认的数量；未发现的物品不补为零。')
        return result

    if category == 'resources':
        if include_series:
            from module.statistics.resource_stats import RESOURCE_COLUMNS, get_resource_timeline
            start, end = _trend_window(selected, now, period, days)
            # 窗口过滤下推到 SQL，只读窗口内的行。
            # 大世界资源在独立趋势分类展示。
            limit = _row_limit(series_options)
            resource_items = [
                (name, key) for name, key in RESOURCE_COLUMNS.items()
                if name not in ('ActionPoint', 'YellowCoin', 'PurpleCoin', 'MetaPt')
            ]
            # 只读要构造的曲线列：原始记录按单条曲线取时只读一列。
            wanted = tuple(key for _, key in resource_items
                           if series_options is None or series_options.keys is None or key in series_options.keys)
            rows = get_resource_timeline(instance, limit=-1 if limit is None else limit + 1, since=start.isoformat(sep='T'),
                                         until=end.isoformat(sep='T'), include_opsi=False, columns=wanted)
            rows, truncated = _cap_rows(rows, limit, result)
            result['series'] = _mark_truncated(series_list(
                rows, [(key, RESOURCE_LABELS[name]) for name, key in resource_items], series_options), truncated)
        return result

    from module.statistics.cl1_database import db
    if category == 'opsi':
        from module.statistics.opsi_month import get_opsi_stats, compute_monthly_cl1_akashi_ap
        summary = get_opsi_stats(instance).summary(year, month_number)
        battles = summary['total_battles']
        # 沿用旧界面口径：向上取整，每轮侵蚀1消耗 5 行动力。
        rounds = (battles + 1) // 2
        cost = rounds * 5
        purchased = compute_monthly_cl1_akashi_ap(year, month_number, instance_name=instance)
        encounters = summary['akashi_encounters']
        devices = summary['siren_research_devices']
        for key, label, value, unit in [
            ('battles', '战斗次数', battles, '场'), ('sorties', '出击轮数', rounds, '轮'),
            ('action_point_cost', '出击消耗', cost, '行动力'),
            ('akashi_encounters', '明石遭遇', encounters, '次'),
            ('akashi_encounter_rate', '明石遭遇率', round(encounters / rounds * 100, 2) if rounds else None, '%'),
            ('siren_research_devices', '塞壬研究装置', devices, '个'),
            ('siren_research_rate', '装置获取率', round(devices / rounds * 100, 2) if rounds else None, '%'),
            ('action_point_purchased', '购买行动力', purchased, ''),
            ('action_point_per_purchase', '平均每次购买', round(purchased / encounters, 2) if encounters else None, ''),
            ('net_action_point', '净行动力', purchased - cost, ''),
            ('loop_efficiency', '循环效率', round((purchased - cost) / cost * 100, 2) if cost else None, '%'),
        ]:
            metric(key, label, value, unit)
        # 收获卡片同时给出舰船经验侧的效率与今日进度，与「舰船经验」页同一批数据。
        from module.statistics.ship_exp_stats import ShipExpStats
        exp_stats = ShipExpStats(instance_name=instance)
        today_exp = exp_stats.get_today_stats() or {}
        metric('average_battle_time', '平均战斗时长', exp_stats.get_average_battle_time(), '秒')
        metric('exp_per_hour', '预估经验效率', exp_stats.get_exp_per_hour(), '/小时')
        metric('today_battles', '今日战斗', today_exp.get('battle_count'), '场')
        metric('today_exp', '今日经验', today_exp.get('total_exp_gained'))
        metric('today_runtime_minutes', '今日运行',
               round(today_exp['total_run_time'] / 60, 1) if 'total_run_time' in today_exp else None, '分钟')
        rows = []
        for hazard in (3, 5):
            data = db.get_meow_stats(instance, year, month_number, hazard_level=hazard)
            rows.append([hazard, data.get('battle_count'), data.get('effective_rounds'),
                         data.get('avg_battle_time'), data.get('avg_round_time'),
                         data.get('siren_research_devices'), round(data.get('siren_research_rate', 0) * 100, 2),
                         {'exact': '实测', 'estimated': '估算', 'none': '暂无记录'}.get(data.get('by_hazard', {}).get(str(hazard), {}).get('source', 'none'))])
        result['tables'].append(table('短猫运行统计', ['侵蚀等级', '战斗次数', '有效轮数', '平均战斗秒数', '平均每轮秒数', '研究装置', '获取率（%）', '统计来源'], rows,
                                      key='meow_runs'))
        # 收获只作卡片渲染：卡片 / 表格两种呈现由前端布局按页切换，后端不另出表。
    elif category == 'action':
        if include_series:
            from module.statistics.opsi_month import get_ap_timeline, get_coins_timeline, get_meta_pt_timeline
            ap = get_ap_timeline(year, month_number, instance)
            coins = get_coins_timeline(year, month_number, instance)
            ap_normalized = []
            for row in ap:
                # 兼容已有当前读数与缓存估计记录：保留海里数，排除总行动力及资产曲线。
                total = row.get('ap_total') if row.get('source') != 'hazard1_estimate' else None
                ap_normalized.append({**row, 'ap': total, 'asset': row.get('asset') if total is not None else None})
            result['series'] = [*series_list(ap_normalized, [('ap', '行动力'), ('asset', '行动力资产')], series_options),
                                *series_list(ap, [('distance', '海里数')], series_options),
                                *series_list(coins, [('yellow_coins', '作战补给凭证'), ('purple_coins', '特别兑换凭证')],
                                             series_options)]
            if series_options is None or series_options.keys is None or 'meta_pt' in series_options.keys:
                meta_pt = get_meta_pt_timeline(year, month_number, instance)
                result['series'].extend(series_list(meta_pt, [('meta_pt', 'META 点数')], series_options))
    elif category == 'commission':
        from module.statistics.commission_income_stats import get_commission_income_interval_summary
        start = selected.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        if period != 'month':
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            if period == 'week':
                start -= timedelta(days=start.weekday())
            end = now
        summary = get_commission_income_interval_summary(instance, start, end)
        metric('commissions', '完成委托', summary['total_commissions'], '项')
        labels = {**RESOURCE_LABELS, 'Chip': '心智单元'}
        for name, item in summary['items'].items():
            metric(f'resource:{name}', labels[name], item['total'])
        result['tables'].append(table('委托收益明细', ['资源', '总收益', '掉落记录数', '平均每次掉落'],
            [[labels[item['name']], item['total'], item['count'], item['avg']] for item in summary['detail_rows']],
            key='commission_rewards'))
        entries = []
        cursor = start.replace(day=1)
        while cursor < end:
            entries.extend(db.get_commission_income(instance, cursor.year, cursor.month))
            cursor = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
        entries = [item for item in entries if start.isoformat(sep=' ') <= str(item.get('ts', '')).replace('T', ' ') < end.isoformat(sep=' ')]
        entries.sort(key=lambda item: item['ts'])
        from module.statistics.commission_income_stats import COMMISSION_ITEM_NAME_MAP
        normalized = [{**item, 'items': {COMMISSION_ITEM_NAME_MAP.get(k, k): v for k, v in item.get('items', {}).items()}} for item in entries]
        result['tables'].append(table('委托结算记录', ['时间', '委托数量', '钻石', '魔方', '心智单元', '石油', '物资'],
            [[item['ts'], item.get('commission_count', 1), *[item['items'].get(k) for k in ('Gem', 'Cube', 'Chip', 'Oil', 'Coin')]] for item in normalized],
            default_sort={'index': 0, 'descending': True}, key='commission_records'))
        if include_series:
            result['series'] = series_list([{'ts': item['ts'], **item['items']} for item in normalized],
                                           [(k, labels[k]) for k in ('Gem', 'Cube', 'Chip', 'Oil', 'Coin')], series_options)
    elif category == 'ships':
        from module.statistics.ship_exp_stats import ShipExpStats
        from module.statistics.opsi_month import get_opsi_stats
        stats = ShipExpStats(instance_name=instance)
        data = stats.data
        metric('target_level', '目标等级', data.get('target_level', 125))
        metric('exp_per_hour', '预估经验效率', stats.get_exp_per_hour(), '/小时')
        metric('average_battle_time', '平均战斗时长', stats.get_average_battle_time(), '秒')
        metric('average_round_time', '平均每轮时长', stats.get_average_round_time(), '秒')
        metric('average_meow_battle_time', '短猫平均战斗时长', stats.get_average_meow_battle_time(), '秒')
        today = stats.get_today_stats() or {}
        metric('today_battles', '今日战斗', today.get('battle_count'), '场')
        metric('today_exp', '今日经验', today.get('total_exp_gained'))
        metric('today_runtime_minutes', '今日运行',
               round(today['total_run_time'] / 60, 1) if 'total_run_time' in today else None, '分钟')
        battles = get_opsi_stats(instance).summary()['total_battles']
        progress = stats.get_all_progress(battles)
        result['tables'].append(table('舰船升级进度', ['位置', '等级', '当前经验', '累计经验', '目标经验', '检测后战斗数', '还需经验', '还需战斗', '预估用时'],
            [[p.get(k) for k in ('position', 'level', 'current_exp', 'total_exp', 'target_exp', 'battles_done', 'exp_needed', 'battles_needed', 'time_needed')] for p in progress],
            f"上次检测：{data.get('last_check_time', '尚未检测')}；舰队：{data.get('fleet_index', '—')}。",
            key='ship_progress'))
        daily = [{'ts': key, **value} for key, value in sorted(data.get('daily_stats', {}).items())]
        if include_series:
            result['series'] = series_list(daily, [('total_exp_gained', '每日经验'), ('battle_count', '每日战斗'), ('total_run_time', '每日运行秒数')],
                                           series_options)
    elif category == 'research':
        from module.statistics.research_stats import (
            CONSUMABLE_ITEMS, collect, item_info, RARITY_LABELS, SCOPE_SERIES)
        # 走表格的 note 而不是 notes：前端只渲染 tables，notes 仅在导出 CSV 时用到，
        # 放在那里用户界面上什么都看不到（会以为功能坏了）。
        # 两个视图（期数 / 心智物资）共用同一套布局与列名：上面收益卡片、中间收获明细、
        # 下面原始掉落记录——前端按数据形状渲染，这里保持一致即得一致版式。
        detail_columns = ['图标', '物品', '稀有度', '总收益', '掉落记录数', '平均每次掉落']
        record_columns = ['时间', '项目', '期数', '掉落物']
        # 两个视图都照委托收益的样子按「汇总周期」框时间（period=month 看选定月份，
        # day/week 看今天/本周）；差别只在期数视图还按期过滤。
        start = selected.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end = _month_end(start)
        if period != 'month':
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            if period == 'week':
                start -= timedelta(days=start.weekday())
            end = now

        if research_scope != SCOPE_SERIES:
            # 不分期：心智单元与物资各期混着出，只有时间范围跟着「汇总周期」走。
            summary = collect(instance, series=research_series, scope=research_scope, start=start, end=end)
            title = '心智/物资收获明细'
            note = ('心智单元与物资不绑期数、各期混着出，所以这里不分期统计'
                    '（时间范围跟着「汇总周期」走）；清单里没掉过的也留一行，便于对照。'
                    '图标暂用当前物品模板。')
            if not summary['records']:
                result['tables'].append(table(title, detail_columns, [], note=(
                    '这段时间里没有掉落记录。「汇总周期」选今天/本周时窗口很短，'
                    '改成「选定月份」能看得更多；统计在领奖时自动完成，把「科研截图」设为'
                    '「保存」或「上传」即可（两者都会统计，区别只是要不要把截图落盘）。'),
                    key='research_rewards'))
                return result
            record_rows = _research_record_rows(instance, start, end, research_scope)
            metric('drops', '掉落记录', len(record_rows), '次')
            by_name = {item['name']: item for item in summary['items']}
            rows = []
            for name in CONSUMABLE_ITEMS:
                # 两件物品都留一行（没掉过的显示「—」），与期数视图的固定清单一致
                info = item_info(name)
                entry = by_name.get(name)
                amount = entry['amount'] if entry else 0
                rows.append([f'research:{name}', info['zh'],
                             RARITY_LABELS.get(info.get('rarity'), '—'),
                             amount or None, (entry['count'] if entry else 0) or None,
                             (entry['avg'] if entry else 0) or None])
                metric(f'item:{name}', info['zh'], amount or None, icon=f'research:{name}')
            # 三档时间总计固定看今日 / 本月 / 选定月份，不受上面「汇总周期」影响；
            # 三者窗口常常重合（选的就是本月时是同一个），同窗口只查一次库。
            windows = (
                ('today_total', '今日总计', now.replace(hour=0, minute=0, second=0, microsecond=0), now + timedelta(seconds=1)),
                ('month_total', '本月总计', now.replace(day=1, hour=0, minute=0, second=0, microsecond=0), None),
                ('selected_month_total', '选定月份总计', selected.replace(day=1, hour=0, minute=0, second=0, microsecond=0), None),
            )
            totals = {}
            for key, label, begin, finish in windows:
                finish = _month_end(begin) if finish is None else finish
                if (begin, finish) not in totals:
                    totals[(begin, finish)] = collect(
                        instance, series=research_series, scope=research_scope,
                        start=begin, end=finish)['total']
                metric(key, label, totals[(begin, finish)] or None)
            result['tables'].append(table(
                title, detail_columns, rows, note=note,
                default_sort={'index': 3, 'descending': True}, key='research_rewards',
            ))
            result['tables'].append(table(
                '掉落记录', record_columns, record_rows[-200:],
                note='按时间倒序；只列掉了心智单元或物资的记录。'
                     + ('记录超过 200 条，只显示最近 200 条。' if len(record_rows) > 200 else ''),
                default_sort={'index': 0, 'descending': True}, key='research_records',
            ))
            return result

        summary = collect(instance, series=research_series, scope=SCOPE_SERIES, start=start, end=end)
        title = f'第 {summary["series"]} 期收获明细'
        note = ('每期只统计该期各艘船的图纸与该期的彩装图纸；'
                '心智与物资在「心智/物资」里看。图标暂用当前物品模板。'
                '清单里本期没掉过的也留一行，便于对照。')
        if not summary['records']:
            if summary['available']:
                hint = (f'第 {summary["series"]} 期在统计区间内没有记录；有记录的期数：'
                        + '、'.join(f'第 {item} 期' for item in summary['available'])
                        + '（可把「汇总周期」改成选定月份再看）')
            else:
                hint = ('还没有科研掉落记录。统计会在下次科研领奖时自动完成；'
                        '「科研掉落上报」仅控制上传与截图保存，选择「不上传」也会保留本地统计。')
            result['tables'].append(table(title, detail_columns, [], note=hint,
                                          key='research_rewards'))
            return result
        # 原始掉落记录：本视图认的物品才算「一次掉落」，只列这些
        record_rows = _research_record_rows(instance, start, end, SCOPE_SERIES)

        metric('drops', '掉落记录', len(record_rows), '次')
        for item in summary['items']:
            # 0 传 null：前端与委托收益一样显示「—」，区分「没有」和「真是 0」
            metric(f'item:{item["name"]}', item['zh'], item['amount'] or None,
                   icon=f'research:{item["name"]}')
        rows = [
            [f'research:{item["name"]}', item['zh'], RARITY_LABELS.get(item.get('rarity'), '—'),
             item['amount'] or None, item['count'] or None, item['avg'] or None]
            for item in summary['items']
        ]
        result['tables'].append(table(
            title, detail_columns, rows, note=note,
            default_sort={'index': 3, 'descending': True}, key='research_rewards',
        ))
        result['tables'].append(table(
            '掉落记录', record_columns, record_rows[-200:],
            note='按时间倒序；只列掉了本期图纸或彩装的记录，那一次只掉心智或物资的不算。'
                 + ('记录超过 200 条，只显示最近 200 条。' if len(record_rows) > 200 else ''),
            default_sort={'index': 0, 'descending': True}, key='research_records',
        ))
    elif category == 'loot':
        from module.statistics.azurstats import AzurStats
        from module.statistics.opsi_drop_stats import collect as collect_opsi_drop, total as opsi_drop_total
        from module.statistics.research_stats import RARITY_LABELS
        # 版式与科研掉落一致：上面收益卡片、中间收获明细、下面掉落记录。
        # 「汇总周期」框时间：month 看选定月份，day/week 看今天/本周。
        start = selected.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end = _month_end(start)
        if period != 'month':
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            if period == 'week':
                start -= timedelta(days=start.weekday())
            end = now
        task = loot_task or None
        # 页面只展示最近 200 条，没必要把整段时间的记录都格式化。
        summary = collect_opsi_drop(instance, start, end, task=task, record_limit=200)
        detail_columns = ['图标', '物品', '稀有度', '总收益', '掉落记录数', '平均每次掉落']
        record_columns = ['时间', '任务', '海域', '掉落物']
        title = '大世界掉落明细'
        note = ('统计金菜（部件T4）、装备研发图纸SSR/UR型、六种金色研发材料、'
                '机密/绝密实验计划及特装型突破部件；其他物品照常入库，只是不在这里展示。'
                '统计在任务跑完解析掉落时完成：把该任务的「掉落截图」设为保存或上传均可'
                '（两者都统计，区别只是要不要把截图落盘）。')
        # 独立或共用掉落开关的任务始终可选，次数不受当前任务筛选影响。
        result['taskOptions'] = summary['tasks']
        if not summary['record_count']:
            result['tables'].append(table(title, detail_columns, [], note=(
                note + ' 这段时间里没有掉落记录——「汇总周期」选今天/本周时窗口很短，'
                '改成「选定月份」能看得更多。'), key='loot_rewards'))
        else:
            metric('drops', '掉落记录', summary['record_count'], '次')
            for item in summary['items']:
                # 0 传 null：前端与委托收益一样显示「—」，区分「没有」和「真是 0」
                metric(f'item:{item["name"]}', item['zh'], item['amount'] or None,
                       icon=f'opsi:{item["name"]}')
            # 三档总计只要数量合计，在库内求和；与上面汇总区间相同的窗口直接复用。
            totals = {(start, end): summary['total']}
            for key, label, begin, finish in (
                ('today_total', '今日总计', now.replace(hour=0, minute=0, second=0, microsecond=0), now + timedelta(seconds=1)),
                ('month_total', '本月总计', now.replace(day=1, hour=0, minute=0, second=0, microsecond=0), None),
                ('selected_month_total', '选定月份总计', selected.replace(day=1, hour=0, minute=0, second=0, microsecond=0), None),
            ):
                finish = _month_end(begin) if finish is None else finish
                if (begin, finish) not in totals:
                    totals[(begin, finish)] = opsi_drop_total(instance, begin, finish, task=task)
                metric(key, label, totals[(begin, finish)] or None)
            rows = [
                [f'opsi:{item["name"]}', item['zh'], RARITY_LABELS.get(item.get('rarity'), '—'),
                 item['amount'] or None, item['count'] or None, item['avg'] or None]
                for item in summary['items']
            ]
            result['tables'].append(table(
                title, detail_columns, rows, note=note,
                default_sort={'index': 3, 'descending': True}, key='loot_rewards',
            ))
            result['tables'].append(table(
                '掉落记录', record_columns, summary['records'],
                note='按时间倒序；只列含上述统计物品的掉落记录，其余掉落不入这张表。'
                     + ('记录超过 200 条，只显示最近 200 条。' if summary['record_count'] > 200 else ''),
                default_sort={'index': 0, 'descending': True}, key='loot_records',
            ))

        # 短猫按侵蚀等级的收益汇总：沿用原「短猫掉落」页的数据源，放在最下面
        rows = []
        with _loot_lock:
            cached = AzurStats.load_meowofficer_farming(instance=instance)
        for row in cached:
            if row[2] > 0:
                rows.append([int(row[0]), datetime.fromtimestamp(row[1]).isoformat(sep=' '), float(row[2]), *[round(float(value), 4) for value in row[3:]]])
        result['tables'].append(table('短猫掉落收益', AzurStats.meowofficer_farming_labels, rows,
                                      key='meow_loot'))
        result['notes'].append('仅统计当前实例的掉落；旧记录缺少实例信息，作为历史共享数据保留，不计入当前实例。')
    return result
