"""普通活动单次视觉开荒。只使用本回合观察到的网格，不加载关卡文件。"""
import re
from collections import deque

import numpy as np

from module.base.button import Button
from module.base.timer import Timer
from module.campaign.campaign_base import CampaignBase
from module.exception import CampaignEnd, CampaignNameError, ScriptEnd
from module.logger import logger
from module.map.assets import FLEET_NUM_1, FLEET_NUM_2
from module.ui.page import page_event, page_main
from module.war_archives.assets import WAR_ARCHIVES_CAMPAIGN_CHECK


class VisualBoard:
    """一次移动前的拼图。以首次视野中心为原点，滑动只更新相机，走一步即丢弃。"""

    def __init__(self):
        self.sea = set()
        self.fleets = set()
        self.current = set()
        self.mobs = set()
        self.bosses = set()

    def observe(self, view, camera):
        offset = np.subtract(camera, view.center_loca)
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
            elif grid.is_submarine or grid.predict_sea():
                self.sea.add(pos)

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

    def run_once(self):
        """从当前活动页选择指定普通关卡，单次出击，不接管已在进行的战役。

        Pages:
            in: page_event 或 page_main
            out: page_event，无法确认下一步时保留现场
        """
        name = self.config.Campaign_Name.strip().lower()
        logger.hr(f'视觉开荒 {name.upper()}', level=1)
        settings = self.config.temporary(
            STAGE_ENTRANCE=['half', '20240725'], MAP_HAS_FLEET_STEP=True,
            MAP_HAS_SIREN=True, MAP_SIREN_TEMPLATE=[], MAP_SIREN_HAS_BOSS_ICON_SMALL=True,
            MAP_HAS_AMBUSH=False, MAP_HAS_MYSTERY=False, MAP_SWIPE_OPTIMIZE=False,
            MAP_CLEAR_ALL_THIS_TIME=True,
        )
        try:
            if not re.fullmatch(r'[ab][1-3]|t[1-6]', name):
                raise ScriptEnd('请填写当前可见的普通活动关卡 A1–B3 或 T1–T6')
            self.device.screenshot()
            if self.ui_page_appear(page_main):
                self.ui_ensure(page_event)
            if not self.ui_page_appear(page_event) or self.appear(WAR_ARCHIVES_CAMPAIGN_CHECK, offset=(20, 20)):
                raise ScriptEnd('请停在普通活动选关页，不接管其他页面或已开始的战役')
            if self.get_oil() < max(self.config.StopCondition_OilLimitHardFloor, self.config.StopCondition_OilLimit):
                raise ScriptEnd('石油不足')
            if self.coin_limit_triggered():
                raise ScriptEnd('达到物资上限')
            self._sortie(name)
        except ScriptEnd as exc:
            logger.warning(f'[视觉开荒] {exc}')
        finally:
            settings.recover()
            # 本任务没有关卡断点，不能让调度器从未知画面自动发起第二局。
            self.config.Scheduler_Enable = False

    def _entrance(self, name):
        """菱形内的进度/Clear 定位，右侧 OCR 必须命中原名，不使用 A/C 互换别名。"""
        for image in self.loop(skip_first=False, timeout=5):
            if not self.ui_page_appear(page_event):
                continue
            try:
                self._get_stage_name(image)
            except CampaignNameError:
                continue
            if self.campaign_chapter == name[0] and name in self.stage_entrance:
                return self.stage_entrance[name]
        raise ScriptEnd(f'未找到 {name.upper()}，请确认普通模式和上/下篇')

    def _sortie(self, name):
        self.battle_count = 0
        self.hp_reset()
        self.lv_reset()
        self.boss_engaged = False
        entrance = self._entrance(name)
        logger.attr('视觉入口', (name, entrance.button))
        # 无刷新表，只预检各出击舰队的首战；后续由 combat_preparation 逐战检查。
        self.emotion.check_reduce(2 if self.fleet_boss_index == 2 else 1)
        try:
            self.enter_map(entrance, mode='normal')
            self.handle_map_fleet_lock()
            self._select_fleet(1)
            for _ in range(60):
                self._advance()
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
            delta = self._prev_view.predict_swipe(self.view)
            self._prev_view = None
            # 靠近边界时 3 格滑动可能实际只走 1 格，不能按请求距离推算。
            if delta is None or any(d * s < 0 or abs(d) > abs(s) + 1 for d, s in zip(delta, self._prev_swipe)):
                raise ScriptEnd(f'无法对齐相邻视野：计划 {self._prev_swipe}，实测 {delta}')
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
                if getattr(self.view, edge):
                    return
                if not pan(vector) and not pan(vector):
                    return
            raise ScriptEnd('未能确定地图边界')

        sweep((-3, 0), 'left_edge')
        sweep((0, -2), 'lower_edge')  # Homography 的 lower 指较小的屏幕 y。
        for row in range(8):
            if row % 2:
                sweep((-3, 0), 'left_edge')
            else:
                sweep((3, 0), 'right_edge')
            if self.view.upper_edge or (not pan((0, 2)) and not pan((0, 2))):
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
            self.map_swipe(tuple(np.clip(diff, (-3, -2), (3, 2)).tolist()))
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
        board.observe(self.view, self.camera)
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
                        return
                else:
                    arrived.clear()
            else:
                arrived.clear()
                if self.handle_retirement() or self.handle_combat_low_emotion():
                    continue
        raise ScriptEnd('未确认战斗或舰队到达，请检查当前画面')
