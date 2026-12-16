"""普通活动单次视觉开荒。只使用本回合观察到的网格，不加载关卡文件。"""
import re
from collections import Counter, deque

import numpy as np

from module.base.button import Button
from module.base.timer import Timer
from module.campaign.campaign_base import CampaignBase
from module.campaign.campaign_ui import ASIDE_SWITCH_20241219, ASIDE_SWITCH_20260326, MODE_SWITCH_20241219
from module.event.assets import MAIN_GOTO_EVENT_20261216
from module.exception import CampaignEnd, CampaignNameError, ScriptEnd
from module.logger import logger
from module.map.assets import FLEET_NUM_1, FLEET_NUM_2, WITHDRAW
from module.ui.assets import CAMPAIGN_MENU_NO_EVENT
from module.ui.page import page_campaign_menu, page_event
from module.war_archives.assets import WAR_ARCHIVES_CAMPAIGN_CHECK


class VisualAlignmentError(ScriptEnd):
    """本次拼图无法继续使用，仍可从当前画面重新定位。"""


class VisualBoard:
    """一次移动前的拼图。以首次视野中心为原点，滑动只更新相机，走一步即丢弃。"""

    def __init__(self):
        self.sea = set()
        self.fleets = set()
        self.current = set()
        self.mobs = set()
        self.bosses = set()

    def observe(self, view, camera, landing=None):
        offset = np.subtract(camera, view.center_loca)
        landed = None
        for grid in view:
            pos = tuple((offset + grid.location).tolist())
            if grid.is_boss:
                self.bosses.add(pos)
            elif grid.is_siren or grid.is_enemy:
                self.mobs.add(pos)
            elif grid.is_current_fleet:
                self.current.add(pos)
            elif grid.is_fleet:
                self.fleets.add(pos)
                # 绿箭头可能被顶栏遮住。只在到达或战胜后，用新图同一位置的舰队标志确认落点。
                if landing is not None and np.max(np.abs(grid.screen2grid([landing])[0] - 0.5)) < 0.2:
                    landed = pos
            elif grid.is_submarine or grid.predict_sea():
                self.sea.add(pos)
        if landed is not None and not self.current:
            self.current.add(landed)
            self.fleets.discard(landed)
            logger.attr('视觉落点确认', landed)

    @staticmethod
    def marker_shift(before, after, swipe):
        """海面纹理匹配失败时，要求至少两个同类标志支持唯一的最佳位移。"""
        def markers(view):
            for grid in view:
                if grid.is_enemy or grid.is_siren or grid.is_boss or grid.is_fleet:
                    kind = 'fleet' if grid.is_fleet else grid.str
                    yield kind, np.subtract(grid.location, view.center_loca)

        votes = Counter()
        old, new = list(markers(before)), list(markers(after))
        for kind, start in old:
            for other, end in new:
                if kind != other:
                    continue
                delta = tuple((start - end).tolist())
                if all(d * s >= 0 and abs(d) <= abs(s) + 1 for d, s in zip(delta, swipe)):
                    votes[delta] += 1
        best = votes.most_common(2)
        if best and best[0][1] >= 2 and (len(best) == 1 or best[0][1] > best[1][1]):
            return best[0][0]

    def route(self, allow_boss=False):
        """按海面四邻接找最近的敌人。敌格只可作为终点，不能穿过 Boss 赶路。"""
        if len(self.current) != 1 or self.bosses & self.mobs:
            return []
        targets = self.mobs
        if not targets and allow_boss and len(self.bosses) == 1:
            targets = self.bosses
        start, = self.current
        queue = deque([(start, [])])
        seen = {start}
        while queue:
            (x, y), path = queue.popleft()
            for pos in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if pos in seen or pos in self.fleets:
                    continue
                seen.add(pos)
                if pos in targets:
                    return path + [pos]
                if pos in self.sea and pos not in self.bosses:
                    queue.append((pos, path + [pos]))
        return []


class EventVisual(CampaignBase):
    """独立单局任务，普通活动图仍走 CampaignRun 的静态地图。"""

    _landing = None
    _swipe_limit = (3, 2)

    def run_once(self):
        """自动导航到指定普通活动关卡，单次出击，不接管已在进行的战役。

        Pages:
            in: 任意可导航页面
            out: page_event，无法确认下一步时保留现场
        """
        name = self.config.Campaign_Name.strip().lower()
        logger.hr(f'视觉开荒 {name.upper()}', level=1)
        settings = self.config.temporary(
            STAGE_ENTRANCE=['half', '20240725'], MAP_HAS_FLEET_STEP=True,
            MAP_HAS_SIREN=True, MAP_SIREN_TEMPLATE=[], MAP_SIREN_HAS_BOSS_ICON_SMALL=True,
            MAP_HAS_AMBUSH=False, MAP_HAS_MYSTERY=False, MAP_SWIPE_OPTIMIZE=False,
            MAP_CLEAR_ALL_THIS_TIME=True, MAP_CHAPTER_SWITCH_20241219=True, MAP_HAS_MODE_SWITCH=False,
        )
        try:
            if not re.fullmatch(r'[ab][1-3]|t[1-6]', name):
                raise ScriptEnd('请选择普通活动关卡 A1–B3 或 T1–T6')
            self.device.screenshot()
            self._goto_visual_event()
            entrance = self._entrance(name)
            if self.get_oil() < max(self.config.StopCondition_OilLimitHardFloor, self.config.StopCondition_OilLimit):
                raise ScriptEnd('石油不足')
            if self.coin_limit_triggered():
                raise ScriptEnd('达到物资上限')
            self._sortie(entrance)
        except ScriptEnd as exc:
            logger.warning(f'[视觉开荒] {exc}')
        finally:
            settings.recover()
            # 本任务没有关卡断点，不能让调度器从未知画面自动发起第二局。
            self.config.Scheduler_Enable = False

    def ui_additional(self, get_ship=True):
        # 通用导航遇到撤退按钮会自动撤退。视觉任务不能接管导航途中恢复的其他战役。
        if self.appear(WITHDRAW, offset=(30, 30)):
            raise ScriptEnd('已有进行中的战役，不自动撤退')
        return super().ui_additional(get_ship=get_ship)

    def _on_event_page(self):
        return self.ui_page_appear(page_event) and not self.appear(WAR_ARCHIVES_CAMPAIGN_CHECK, offset=(20, 20))

    def _goto_visual_event(self):
        """优先走已识别的首页快捷入口，其他活动通过出击菜单进入。

        Pages:
            in: 任意可导航页面
            out: page_event
        """
        if self.is_in_map() or self.appear(WITHDRAW, offset=(30, 30)):
            raise ScriptEnd('已有进行中的战役，不自动撤退')
        if self._on_event_page():
            return
        if not self.ui_page_appear(page_campaign_menu):
            self.ui_goto_main()
            if self.appear_then_click(MAIN_GOTO_EVENT_20261216, offset=(15, 20), interval=3):
                logger.info('[视觉开荒] 从主页活动横幅进入')
                for _ in self.loop(skip_first=False, timeout=8):
                    if self._on_event_page():
                        return
                    self.ui_additional()
        # 不调用 is_event_entrance_available，避免一次试跑停掉其他活动任务。
        self.ui_ensure(page_campaign_menu)
        if self.appear(CAMPAIGN_MENU_NO_EVENT, offset=(20, 20)):
            raise ScriptEnd('出击菜单未开放活动')
        self.ui_goto(page_event)

    def _select_tab(self, switch, target):
        # 未选中的按钮匹配失败会留下偏移，点击前恢复原始位置。
        button = switch.get_data(target)['click_button']
        if self.get_interval_timer(button, interval=2).reached_and_reset():
            logger.attr(switch.name, target)
            button.clear_offset()
            self.device.click(button)

    def _entrance(self, name):
        """切到作战、目标篇章和普通难度，最终只接受当前截图中的同名菱形入口。

        Pages:
            in: page_event
            out: page_event
        """
        part = 'part2' if name.startswith('b') else 'part1'
        self._stage_mode_switch_phase = None
        for image in self.loop(timeout=20):
            if self._stage_mode_switch_phase:
                if self.ui_additional():
                    continue
                entrance = self.campaign_switch_stage_mode(name)
                if entrance is not None and self._on_event_page():
                    return entrance
                continue
            if not self._on_event_page():
                self.ui_additional()
                continue
            if MODE_SWITCH_20241219.get(self) == 'story':
                self._select_tab(MODE_SWITCH_20241219, 'combat')
                continue
            aside = ASIDE_SWITCH_20241219
            if name.startswith('t') and ASIDE_SWITCH_20260326.appear(self):
                aside = ASIDE_SWITCH_20260326
            if aside.get(self) not in (part, 'unknown'):
                self._select_tab(aside, part)
                continue
            try:
                self._get_stage_name(image)
            except (IndexError, CampaignNameError):
                continue
            # 普通和困难入口可以混排，A3、C2、C1 同屏时不能按多数前缀 C 排除 A3。
            if name in self.stage_entrance:
                return self.stage_entrance[name]
            # 如果只显示 C3，打开详情切普通，再从新画面识别 A3，不直接用 C3 出击。
            self.campaign_switch_stage_mode(name)
        raise ScriptEnd(f'未能确认普通活动关卡 {name.upper()}，停止出击')

    def _sortie(self, entrance):
        self.battle_count = 0
        self.hp_reset()
        self.lv_reset()
        self.boss_engaged = False
        logger.attr('视觉入口', (entrance.name, entrance.button))
        # 无刷新表，只预检各出击舰队的首战；后续由 combat_preparation 逐战检查。
        self.emotion.check_reduce(2 if self.fleet_boss_index == 2 else 1)
        try:
            self.enter_map(entrance, mode='normal')
            self.handle_map_fleet_lock()
            self._select_fleet(1)
            self._swipe_limit = (3, 2)
            for _ in range(60):
                try:
                    self._advance()
                except VisualAlignmentError as exc:
                    # 从当前画面重新建图，最多缩小两次，不沿用失去定位前的路线。
                    if self._swipe_limit == (1, 1):
                        raise
                    self._swipe_limit = (self._swipe_limit[0] - 1, 1)
                    logger.warning(f'[视觉开荒] {exc}，丢弃拼图，以 {self._swipe_limit} 重扫')
                    continue
                self._swipe_limit = (3, 2)
            raise ScriptEnd('已达到单局行动上限，请检查地图')
        except CampaignEnd:
            if self.boss_engaged and not self.combat_result.defeated:
                logger.info('[视觉开荒] Boss 战后返回选关页，单次开荒结束')
            else:
                logger.warning('[视觉开荒] 提前离开地图，未确认 Boss 击破')

    def _select_fleet(self, index):
        self.fleet_set(index=index, skip_first_screenshot=False)
        # fleet_set 超时会沿用默认队号，双队出击时必须再实际看到目标编号。
        expected = 3 - index if self.fleets_reversed else index
        marker = FLEET_NUM_1 if expected == 1 else FLEET_NUM_2
        if self.fleet_current_index != index or (self.config.FLEET_2 and not self.appear(marker, offset=(20, 20))):
            raise ScriptEnd('未确认目标舰队，停止移动')
        self.handle_strategy(index=self.fleet_show_index)
        self.move_limit = self.fleet_step
        logger.attr('视觉开荒舰队/步数', (self.fleet_show_index, self.move_limit))

    def _update_view_data(self):
        """复用 Camera.update 的截图及透视重试，不用未知地图的 shape 校准边界。"""
        self.view.predict()
        if self._prev_view is not None:
            # predict_swipe 返回当前图的物体相对参数图的位移，和相机运动方向相反。
            previous, swipe = self._prev_view, self._prev_swipe
            self._prev_view = self._prev_swipe = None
            delta = previous.predict_swipe(self.view)
            # 靠近边界时 3 格滑动可能实际只走 1 格，不能按请求距离推算。
            if delta is None or any(d * s < 0 or abs(d) > abs(s) + 1 for d, s in zip(delta, swipe)):
                shift = VisualBoard.marker_shift(previous, self.view, swipe)
                if shift is None:
                    raise VisualAlignmentError(f'无法对齐相邻视野：计划 {swipe}，实测 {delta}')
                logger.attr('视觉标志对齐', shift)
                delta = shift
            self.camera = tuple(np.add(self.camera, delta).tolist())
        logger.attr('视觉相机', self.camera)
        self.view.show()
        return True

    def _scan(self, board):
        """先到左上，再蛇形遍历重叠视野。边线缺失时两次实测无法再滑才判定到边。"""
        logger.hr('视觉开荒全图复查', level=2)

        def pan(vector):
            before = self.camera
            self.map_swipe(vector)
            board.observe(self.view, self.camera)
            axis = 0 if vector[0] else 1
            return self.camera[axis] != before[axis]

        def sweep(vector, edge):
            for _ in range(8):
                if board.route() or getattr(self.view, edge):
                    return
                if not pan(vector) and not pan(vector):
                    return
            raise ScriptEnd('未能确定地图边界')

        dx, dy = self._swipe_limit
        sweep((-dx, 0), 'left_edge')
        sweep((0, -dy), 'lower_edge')  # Homography 的 lower 指较小的屏幕 y。
        for row in range(8):
            if row % 2:
                sweep((-dx, 0), 'left_edge')
            else:
                sweep((dx, 0), 'right_edge')
            # 可达道中出现就可以继续走；只有找 Boss 才需要完成全图复查。
            if board.route() or self.view.upper_edge or (not pan((0, dy)) and not pan((0, dy))):
                return
        raise ScriptEnd('未能确定地图下边界')

    def _locate(self, target):
        """把本次拼图的目标移入可点击区域，避开顶栏、底栏和右侧战略按钮。"""
        for _ in range(6):
            diff = np.subtract(target, self.camera)
            local = tuple(diff + self.view.center_loca)
            if local in self.view:
                grid = self.view[local]
                x, y = grid.grid2screen([[0.5, 0.5]])[0].round().astype(int)
                if 135 < x < 1180 and 165 < y < 615:
                    area = (x - 9, y - 9, x + 9, y + 9)
                    return grid, Button(area, (0, 0, 0), area, name=f'VISUAL_{target}')
            before = self.camera
            self.map_swipe(tuple(np.clip(diff, np.negative(self._swipe_limit), self._swipe_limit).tolist()))
            if self.camera == before:
                break
        raise ScriptEnd(f'目标 {target} 不在可点击范围')

    def _advance(self):
        self.camera = (0, 0)
        self.update()
        self.hp_get()
        if self.hp_retreat_triggered():
            self.withdraw()
        board = VisualBoard()
        board.observe(self.view, self.camera, landing=self._landing)
        self._landing = None
        route = board.route()
        if not route:
            self._scan(board)
            logger.attr('视觉复查', f'当前舰队={board.current} 道中={board.mobs} Boss={board.bosses}')
            route = board.route(allow_boss=True)
        if not route:
            raise ScriptEnd('未找到可确认的舰队、目标或路线，不尝试猜测 Boss 位置')
        boss = route[-1] in board.bosses
        fleet = self.fleet_boss_index if boss else 1
        if self.fleet_current_index != fleet:
            self._select_fleet(fleet)
            return  # 切队后相机和可移动范围都可能改变。
        target = route[min(self.move_limit, len(route)) - 1]
        attack = target == route[-1]
        grid, button = self._locate(target)
        # 复扫和回焦期间可能有敌舰移动。用新截图复核目标，不沿用拼图中的旧标志。
        self.device.screenshot()
        if not self.is_in_map():
            raise ScriptEnd('点击前地图状态已改变')
        self.view.update(self.device.image)
        self.view.predict()
        if boss and any((g.is_enemy or g.is_siren) and not g.is_boss for g in self.view):
            logger.info('[视觉开荒] 发现新的道中目标，取消 Boss 路线')
            return
        if attack:
            if boss != grid.is_boss or not (grid.is_boss or grid.is_enemy or grid.is_siren):
                raise ScriptEnd('目标标志与规划不一致，取消本次攻击')
        elif (grid.is_boss or grid.is_enemy or grid.is_siren or grid.is_fleet
              or grid.is_current_fleet or not grid.predict_sea()):
            raise ScriptEnd('中途落点未确认为空海面')
        logger.attr('视觉路线', f'{route} -> {target} ({grid.str})')
        self._move(grid, button, boss=boss and attack, attack=attack)

    def _move(self, grid, button, boss, attack):
        """等待战斗或舰队到达；动画期间不重复点格子。

        Pages:
            in: in_map
            out: in_map 或 page_event
        """
        self.device.click(button)
        arrived = Timer(0.5, count=2)
        for image in self.loop(skip_first=False, timeout=20):
            if self.combat_appear():
                self.boss_engaged = boss
                self.combat(fleet_index=self.fleet_show_index, expected_end=None)
                self.battle_count += 1
                logger.attr('视觉开荒已战斗', self.battle_count)
                if self.combat_result.defeated:
                    raise ScriptEnd('舰队战败，停止开荒')
                self.boss_engaged = False
                if attack:
                    self._landing = grid.grid2screen([[0.5, 0.5]])[0]
                return
            if self.handle_in_stage() or self.handle_story_skip() or self.handle_guild_popup_cancel():
                continue
            if self.is_in_map():
                if self.handle_map_cat_attack():
                    continue
                if self.handle_walk_out_of_step():
                    if self.move_limit <= 1:
                        raise ScriptEnd('无法到达相邻格子')
                    self.move_limit -= 1
                    logger.attr('视觉步数修正', self.move_limit)
                    return
                self.view.update(image)
                if not attack and (grid.predict_current_fleet() or grid.predict_fleet()):
                    if arrived.start().reached():
                        self._landing = grid.grid2screen([[0.5, 0.5]])[0]
                        return
                else:
                    arrived.clear()
            else:
                arrived.clear()
                if self.handle_retirement() or self.handle_combat_low_emotion():
                    continue
        raise ScriptEnd('未确认战斗或舰队到达，请检查当前画面')
