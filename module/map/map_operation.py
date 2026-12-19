"""地图操作与战斗准备。

本模块提供战役地图中的基础操作，包括：
- 舰队切换与准备（fleet_set、fleet_preparation）
- 进入战役关卡的完整流程（enter_map）
- 地图难度模式切换（handle_map_mode_switch）
- 地图准备阶段处理（handle_map_preparation）
- 撤退操作（withdraw）
- 猫猫攻击跳过（handle_map_cat_attack）
- 舰队顺序反转处理（handle_fleet_reverse）

``MapOperation`` 继承了 ``MysteryHandler``（神秘格子处理）、
``FleetPreparation``（舰队准备）、``Retirement``（退役处理）
和 ``FastForwardHandler``（快进处理），组合了进入地图所需的全部子流程。
"""

from datetime import timedelta

import cv2

from module.base.button import Button
from module.base.runtime_params import HANDOVER_CONFLICT_RETRY_MINUTES
from module.base.timer import Timer
from module.campaign.assets import (
    DELEGATION_DETAIL_CLAIM,
    DELEGATION_DETAIL_CLOSE,
    DELEGATION_DETAIL_TERMINATE,
    DELEGATION_POPUP_CANCEL,
    DELEGATION_POPUP_CHECK,
    DELEGATION_SHIP_SKIP,
    DELEGATION_TERMINATE_CONFIRM,
    DELEGATION_TOTAL_CONFIRM,
    DELEGATION_TOTAL_LEAVE,
)
from module.combat.assets import BATTLE_PREPARATION, GET_SHIP
from module.config import server
from module.campaign.multiple_sorties import MultipleSorties
from module.config.time_source import now as current_time
from module.config.utils import read_run_param
from module.exception import CampaignEnd, RequestHumanTakeover, ScriptEnd
from module.handler.fast_forward import FastForwardHandler
from module.handler.mystery import MysteryHandler
from module.logger import logger
from module.map.assets import *
from module.map.map_fleet_preparation import FleetPreparation
from module.retire.retirement import Retirement
from module.ui.assets import BACK_ARROW, DAILY_CHECK

MAP_DETAIL_IMMEDIATE_START = Button(
    area=(908, 486, 1110, 550),
    color=(234, 188, 114),
    button=(908, 486, 1110, 550),
    name='MAP_DETAIL_IMMEDIATE_START',
)

MAP_PREPARATION_FALLBACK = Button(
    area=(980, 494, 1170, 550),
    color=(243, 207, 118),
    button=(960, 487, 1172, 558),
    name='MAP_PREPARATION_FALLBACK',
)
# 读不到作战委托结束时间时的兜底重试间隔走 WebUI「运行参数」页
# （RunParams.Handover），默认值集中在 module/base/runtime_params.py。


class MapOperation(MultipleSorties, MysteryHandler, FleetPreparation, Retirement, FastForwardHandler):
    """地图操作处理器。

    封装战役地图中的所有基础操作，包括进入关卡、舰队切换、
    撤退、模式切换等。组合了神秘格子、舰队准备、退役和快进处理。

    Attributes:
        map_cat_attack_timer (Timer): 猫猫攻击检测的节流计时器。
        map_clear_percentage_prev (float): 上一次记录的地图通关百分比。
        map_clear_percentage_timer (Timer): 通关百分比变化检测计时器。
        fleet_show_index (int): 屏幕上显示的舰队编号（1 或 2）。
        fleet_current_index (int): 当前逻辑舰队编号（考虑舰队顺序反转）。
    """

    map_cat_attack_timer = Timer(2)
    map_clear_percentage_prev = -1
    map_clear_percentage_timer = Timer(0.3, count=1)
    WITHDRAW_RESULT_HANDLERS = (
        'handle_battle_status',
        'handle_exp_info',
        'handle_get_ship',
        'handle_get_items',
    )

    # 屏幕上显示的舰队编号。
    fleet_show_index = 1
    # 注意：这与 get_fleet_current_index() 不同。
    # 在 fleet_current_index 中，1 表示道中队，2 表示 Boss 队。
    fleet_current_index = 1

    def get_fleet_show_index(self):
        """获取屏幕上当前显示的舰队编号。

        Returns:
            int: 屏幕显示的舰队编号（1 或 2）。

        Pages:
            in: in_map
        """
        if self.appear(FLEET_NUM_1, offset=(20, 20)):
            self.fleet_show_index = 1
            return 1
        elif self.appear(FLEET_NUM_2, offset=(20, 20)):
            self.fleet_show_index = 2
            return 2
        else:
            logger.warning('[地图-操作] 未知的舰队当前索引，默认使用1')
            self.fleet_show_index = 1
            return 1

    def get_fleet_current_index(self):
        """获取当前逻辑舰队编号（考虑舰队顺序反转）。

        Returns:
            int: 逻辑舰队编号（1 为道中队，2 为 Boss 队）。
        """
        if self.fleets_reversed:
            self.fleet_current_index = 3 - self.fleet_show_index
            return self.fleet_current_index
        else:
            self.fleet_current_index = self.fleet_show_index
            return self.fleet_current_index

    def fleet_set(self, index=None, skip_first_screenshot=True):
        """切换到目标逻辑舰队。

        Args:
            index (int, optional): 目标逻辑舰队编号（1 或 2）。默认为 None。
            skip_first_screenshot (bool, optional): 是否跳过首次截图。默认为 True。

        Returns:
            bool: 是否进行了舰队切换。
        """
        logger.info(f'[地图-操作] 舰队设置为 {index}')
        timeout = Timer(5, count=10).start()
        count = 0
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if timeout.reached():
                logger.warning('[地图-操作] 舰队设置超时，假设当前舰队正确')
                break

            if self.handle_story_skip():
                timeout.reset()
                continue
            if self.handle_in_stage():
                timeout.reset()
                continue

            self.get_fleet_show_index()
            self.get_fleet_current_index()
            logger.info(f'[地图-操作] 舰队: {self.fleet_show_index}, 当前舰队索引: {self.fleet_current_index}')
            if self.fleet_current_index == index:
                break
            elif self.appear_then_click(SWITCH_OVER):
                count += 1
                self.device.sleep((1, 1.5))
                timeout.reset()
                continue
            else:
                logger.warning('[地图-操作] 未找到切换按钮')
                continue

        return count > 0

    def handle_handover_conflict(self):
        """联动入口与普通出击共用同一套委托处理流程。"""
        return self.handle_delegation_popup()

    def handover_conflict_delay(self):
        """只使用当前详情中的剩余时间，不把任务预约当成委托结束时间。"""
        from module.campaign.operation_handover import _OCR_RUNNING_TIME, _parse_duration

        remaining = None
        if self.appear(HANDOVER_STOP_CHECK, offset=(20, 20)):
            try:
                remaining = _parse_duration(_OCR_RUNNING_TIME.ocr(self.device.image))
            except Exception:
                pass
        now = current_time()
        if remaining is not None:
            target = now + remaining + timedelta(minutes=1)
        else:
            conflict_retry = int(read_run_param(
                self.config, 'Handover_ConflictRetryMinutes',
                HANDOVER_CONFLICT_RETRY_MINUTES, 5, 120))
            target = now + timedelta(minutes=conflict_retry)
        self.config.task_delay(target=target)
        return target

    def enter_map(self, button, mode='normal', skip_first_screenshot=True):
        """进入战役关卡。

        包含关卡点击、准备页面检测、自律与通关模式配置、舰队切换、剧情跳过等。

        Args:
            button (Button): 要进入的战役按钮。
            mode (str, optional): 难度模式，'normal' 或 'hard'。默认为 'normal'。
            skip_first_screenshot (bool, optional): 是否跳过首次截图。默认为 True。

        Returns:
            bool: 成功进入地图返回 True，若已在地图中则返回 False。

        Raises:
            RequestHumanTakeover: 点击次数过多或未满足限制时抛出，请求人工接管。
            ScriptEnd: 达成关卡停止条件时抛出。
        """
        logger.hr('进入地图')
        campaign_timer = Timer(5)
        map_timer = Timer(5)
        fleet_timer = Timer(5)
        campaign_click = 0
        map_click = 0
        fleet_click = 0
        checked_in_map = False
        refresh_entrance = None
        self.stage_entrance = button
        self.map_clear_percentage_prev = -1
        self.map_clear_percentage_timer.reset()
        # 困难战役强制启用自动搜索。新版客户端可能从关卡详情直接进入
        # 舰队准备并开始加载，跳过原本在地图准备页设置该运行时状态的步骤。
        if mode == 'hard' and self.config.Campaign_UseAutoSearch:
            self.map_is_auto_search = True

        with self.stat.new(
                genre=self.config.campaign_name, method=self.config.DropRecord_CombatRecord
        ) as drop:
            while 1:
                if skip_first_screenshot:
                    skip_first_screenshot = False
                else:
                    self.device.screenshot()

                # 检查错误
                if campaign_click > 5:
                    logger.critical(f"[Map] 无法进入 {button}，对 {button} 的点击次数过多")
                    logger.critical("[Map] 可能原因 #1: 您尚未达到解锁该关卡的指挥官等级。")
                    raise RequestHumanTakeover
                if fleet_click > 5:
                    logger.critical(f"[Map] 无法进入 {button}，对 FLEET_PREPARATION 的点击次数过多")
                    logger.critical("[Map] 可能原因 #1: "
                                    "您的舰队尚未满足该关卡的属性限制。")
                    logger.critical("[Map] 可能原因 #2: "
                                    "该关卡每天只能刷一次，"
                                    "但这是您第二次进入")
                    raise RequestHumanTakeover

                # 已在地图中
                if not checked_in_map and self.is_in_map():
                    logger.info('[地图-操作] 已在地图中，跳过进入地图')
                    return False
                else:
                    checked_in_map = True

                # 意外点击处理
                if self.appear(DAILY_CHECK, offset=(20, 20), interval=3):
                    logger.info(f'{DAILY_CHECK} -> {BACK_ARROW}')
                    self.device.click(BACK_ARROW)
                    continue

                # 关卡被作战委托占用时会弹出提示窗，遮挡地图准备流程
                if self.handle_delegation_popup():
                    campaign_timer.reset()
                    continue

                # 新版客户端会先打开关卡详情弹窗，再显示地图准备按钮。
                if self.handle_map_detail():
                    campaign_timer.reset()
                    continue

                # 连续作战面板与中止信号只在本批请求连续作战时处理。
                if self.__dict__.get('_multiple_sorties_requested', 0) and self.multiple_sorties_panel_appear():
                    if self.handle_multiple_sorties_preparation():
                        campaign_timer.reset()
                        fleet_timer.reset()
                    continue
                if (self.__dict__.get('_multiple_sorties_requested', 0)
                        and self._multiple_sorties_abort is not None
                        and self.appear(FLEET_PREPARATION, offset=(20, 50))):
                    raise self._multiple_sorties_abort

                # 地图准备
                if map_timer.reached() and self.handle_map_mode_switch(mode):
                    prep_button = self.handle_map_preparation()
                else:
                    prep_button = None
                if prep_button:
                    self.map_get_info()
                    self.handle_map_walk_speedup()
                    self.handle_fast_forward()
                    self.handle_auto_search()
                    if self.triggered_map_stop():
                        self.enter_map_cancel()
                        self.handle_map_stop()
                        raise ScriptEnd(f'Reach condition: {self.config.StopCondition_MapAchievement}')
                    self.device.click(prep_button)
                    map_click += 1
                    map_timer.reset()
                    campaign_timer.reset()
                    # always clear self.map_fleet_checked after MAP_PREPARATION
                    # we will enter FLEET_PREPARATION very soon,
                    # fleets get reset when leaving FLEET_PREPARATION, it only get stored after entering stage,
                    self.map_fleet_checked = False
                    continue

                # 舰队准备
                if fleet_timer.reached() and self.appear(FLEET_PREPARATION, offset=(20, 50)):
                    if mode == 'normal' or mode == 'hard':
                        self.handle_2x_book_setting(mode='prep')
                        self.fleet_preparation()
                        self.handle_auto_submarine_call_disable()
                        self.handle_auto_search_setting()
                        self.map_fleet_checked = True
                        # re-check FLEET_PREPARATION after tons of preparation clicks
                        # and also update FLEET_PREPARATION.button because fleet_bar re-detected it as avoid_area
                        if not self.appear(FLEET_PREPARATION, offset=(20, 50)):
                            logger.warning('FLEET_PREPARATION button disappeared after fleet_preparation()')
                            continue
                    if self.__dict__.get('_multiple_sorties_requested', 0):
                        if not self.appear(MULTIPLE_SORTIES_ENTER, offset=(20, 20)):
                            raise ScriptEnd('[连续作战] 当前关卡没有连续作战入口')
                        self.device.click(MULTIPLE_SORTIES_ENTER)
                    else:
                        self.device.click(FLEET_PREPARATION)
                    fleet_click += 1
                    fleet_timer.reset()
                    campaign_timer.reset()
                    continue

                # 自动搜索继续
                if self.handle_auto_search_continue(drop=drop):
                    campaign_timer.reset()
                    continue

                # 退役
                if self.handle_retirement():
                    # 离开船坞的首帧可能还在转场，等选关页真正出现再定位入口。
                    refresh_entrance = getattr(self, 'refresh_entrance_after_retirement', None)
                    continue

                # 使用数据密钥
                if self.handle_use_data_key():
                    continue

                # 16-1/16-2 潜艇支援弹窗
                if self.handle_submarine_support_popup():
                    continue

                # 情绪处理
                if self.handle_combat_low_emotion():
                    continue

                # 紧急委托
                if self.handle_urgent_commission(drop=drop):
                    continue

                # 2倍经验书弹窗
                if self.handle_2x_book_popup():
                    continue

                if self.handle_submarine_cost_popup():
                    continue

                # 进入下一关前可能残留上一轮的出船结果页。
                # CampaignBase 复用 Combat.handle_get_ship() 记录新船；
                # 仅继承 MapOperation 的功能则直接点击通用确认区域。
                if hasattr(self, 'handle_get_ship'):
                    if self.handle_get_ship(drop=drop):
                        continue
                elif self.appear_then_click(GET_SHIP, interval=1):
                    continue

                # 剧情跳过
                if self.handle_story_skip():
                    campaign_timer.reset()
                    continue

                # 进入战役
                if campaign_timer.reached():
                    if refresh_entrance:
                        refreshed = refresh_entrance(button)
                        if refreshed is not None:
                            button = self.stage_entrance = refreshed
                            refresh_entrance = None
                    if not refresh_entrance and self.appear_then_click(button):
                        campaign_click += 1
                        campaign_timer.reset()
                        continue

                # 结束判断
                if self.map_is_auto_search:
                    if self.is_auto_search_running():
                        logger.info('[地图-操作] 自动搜索运行中出现')
                        break
                    if hasattr(self, 'is_combat_loading') and self.is_combat_loading():
                        logger.info('[地图-操作] 进入地图时检测到战斗加载画面')
                        break
                else:
                    if hasattr(self, 'is_combat_loading') and self.is_combat_loading():
                        logger.info('[地图-操作] 进入地图时检测到战斗加载画面')
                        break
                    if self.handle_in_map_with_enemy_searching():
                        # self.handle_map_after_combat_story()
                        break

        return True

    def enter_map_cancel(self, skip_first_screenshot=True):
        """取消进入地图，从地图准备界面退回关卡选择界面。

        Args:
            skip_first_screenshot (bool, optional): 是否跳过首次截图。默认为 True。

        Returns:
            bool: 始终返回 True。
        """
        logger.hr('取消进入地图')
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            # 结束判断
            if self.is_in_stage():
                break

            if self.handle_enter_map_preparation_cancel():
                continue

        return True

    def handle_map_mode_switch(self, mode):
        """处理地图难度模式切换（普通/困难）。

        Args:
            mode (str): 目标模式，'normal' 或 'hard'。

        Returns:
            bool: 地图模式是否满足要求。若地图无模式切换则始终返回 True。
        """
        if not self.config.MAP_HAS_MODE_SWITCH:
            return True

        if mode == 'normal':
            if self.match_template_color(MAP_MODE_SWITCH_NORMAL, offset=(20, 20)):
                logger.attr('地图模式', '普通')
                return True
            if self._is_mod_switch_hard_appear(active=False, interval=2):
                logger.attr('地图模式', '困难')
                MAP_MODE_SWITCH_NORMAL.clear_offset()
                self.device.click(MAP_MODE_SWITCH_NORMAL)
                self.interval_reset(MAP_MODE_SWITCH_HARD)
            return False
        elif mode == 'hard':
            if self._is_mod_switch_hard_appear(active=True):
                logger.attr('地图模式', '困难')
                return True
            if self.match_template_color(MAP_MODE_SWITCH_NORMAL, offset=(20, 20), interval=2):
                logger.attr('地图模式', '普通')
                MAP_MODE_SWITCH_HARD.clear_offset()
                self.device.click(MAP_MODE_SWITCH_HARD)
                return False
            return False
        else:
            logger.attr('地图模式', '未知')
            return False

    def _is_mod_switch_hard_appear(self, active=True, interval=0):
        """检测困难模式切换按钮是否出现。

        遍历多个可能的困难模式按钮模板进行匹配。

        Args:
            active (bool, optional): 是否需要检查按钮处于激活状态。默认为 True。
            interval (int | float, optional): 操作间隔时间（秒）。默认为 0。

        Returns:
            bool: 困难模式按钮是否出现（且若需要检查则是否处于激活状态）。
        """
        if interval:
            interval = self.get_interval_timer(MAP_MODE_SWITCH_HARD, interval=interval)
            if not interval.reached():
                return False

        for button in [
            MAP_MODE_SWITCH_HARD,
            MAP_MODE_SWITCH_HARD2,
            MAP_MODE_SWITCH_HARD3,
            MAP_MODE_SWITCH_HARD4,
            MAP_MODE_SWITCH_HARD5,
            MAP_MODE_SWITCH_HARD6,
        ]:
            if self.appear(button, offset=(20, 20), similarity=0.7):
                if active:
                    return self._is_mod_switch_hard_active(button)
                else:
                    return True
        return False

    def _is_mod_switch_hard_active(self, button):
        """通过颜色检测判断困难模式按钮是否处于激活状态。

        激活状态的按钮包含白色图标（RGB 最大值 > 235 的像素占比 > 50%）。

        Args:
            button (Button): 困难模式切换按钮。

        Returns:
            bool: 按钮是否处于激活状态。
        """
        image = self.image_crop(button.button)
        # 取 RGB 三通道最大值
        r, g, b = cv2.split(image)
        cv2.max(r, g, dst=r)
        cv2.max(r, b, dst=r)
        # 活跃按钮有白色图标，检查是否有颜色 > 235 的像素
        cv2.inRange(r, 235, 255, dst=r)
        sum_ = cv2.countNonZero(r)
        total = r.shape[0] * r.shape[1]
        return sum_ / total > 0.5

    def handle_map_preparation(self):
        """处理地图准备阶段，等待地图信息动画完成。

        Returns:
            Button | None: 地图准备页出现且信息动画结束时，返回普通或困难模式
                对应的准备按钮；否则返回 None。
        """
        prep_button = self.appear_map_preparation()
        if not prep_button:
            self.map_clear_percentage_prev = -1
            self.map_clear_percentage_timer.reset()
            return None
        if not self.config.MAP_HAS_CLEAR_PERCENTAGE:
            logger.attr('地图有通关百分比', self.config.MAP_HAS_CLEAR_PERCENTAGE)
            return prep_button
        if self.config.MAP_IS_ONE_TIME_STAGE:
            logger.attr('地图是一次性关卡', self.config.MAP_IS_ONE_TIME_STAGE)
            return prep_button
        # 信息栏会遮挡进度条和 MAP_GREEN
        if self.info_bar_count():
            return None

        percent = self.get_map_clear_percentage()
        logger.attr('地图通关百分比', f'{int(percent * 100)}%')
        # 注意：进度条从 100% 开始，然后从 0% 增加到实际值。
        # 2022.08.21 当 `percent` 从 0 上升时仍然启用此逻辑。
        if percent > 0.95 and 0 <= self.map_clear_percentage_prev < 0.95:
            # 地图通关进度达到 100%，直接退出
            return prep_button
        if abs(percent - self.map_clear_percentage_prev) < 0.02:
            self.map_clear_percentage_prev = percent
            if self.map_clear_percentage_timer.reached():
                return prep_button
            else:
                return None
        else:
            self.map_clear_percentage_prev = percent
            self.map_clear_percentage_timer.reset()
            return None

    def handle_delegation_popup(self):
        """处理关卡被作战委托占用时的提示窗。

        作战委托是独立于日常委托的玩法，被委托占用的关卡在委托结束前无法进入。
        该弹窗沿用了通用双按钮样式，但右键文案为「查看委托」而非「确认」，
        不会被 handle_popup_cancel 消化，需要单独识别。

        Returns:
            bool: 是否在作战委托流程中完成了一次检测或点击。

        Raises:
            TaskEnd: 详情页仍在进行中且没有领取按钮时，延后任务重试。
        """
        if (self.appear(DELEGATION_POPUP_CHECK, offset=(20, 20))
                and self.appear(DELEGATION_POPUP_CANCEL, offset=(20, 20), interval=2)
                or self.appear(HANDOVER_CONFLICT_CHECK, offset=(20, 20), interval=2)):
            logger.hr('进入作战委托详情')
            self.device.click(DELEGATION_POPUP_CHECK)
            self._delegation_detail_open = True
            self._delegation_reward_flow = False
            self._delegation_termination_pending = False
            return True

        if (self.appear(DELEGATION_DETAIL_CLAIM, offset=(20, 20), interval=1)
                or self.appear(HANDOVER_PASS_CLICK, offset=(20, 20), interval=1)):
            logger.info(f'{DELEGATION_DETAIL_CLAIM} -> 领取奖励')
            self.device.click(DELEGATION_DETAIL_CLAIM)
            self._delegation_detail_open = False
            self._delegation_reward_flow = True
            self._delegation_termination_pending = False
            return True


        # 领取时的熟练度溢出确认，沿用通用信息弹窗处理器。
        if getattr(self, '_delegation_reward_flow', False) \
                and not getattr(self, '_delegation_termination_pending', False) \
                and self.handle_popup_confirm(name='DELEGATION_REWARD_OVERFLOW'):
            return True

        # 新船展示页出现在奖励汇总页之前，跳过按钮不依赖前置状态即可识别。
        if getattr(self, '_delegation_reward_flow', False) \
                and self.appear(DELEGATION_SHIP_SKIP, offset=(20, 20), interval=1):
            logger.info(f'{DELEGATION_SHIP_SKIP} -> 跳过新船展示')
            self.device.click(DELEGATION_SHIP_SKIP)
            return True
        # 汇总页确认按钮用于继续奖励流程；完成后若仍有新船展示，下一轮会跳过。
        if getattr(self, '_delegation_reward_flow', False) \
                and self.appear(DELEGATION_TOTAL_CONFIRM, offset=(20, 20), interval=1):
            logger.info(f'{DELEGATION_TOTAL_CONFIRM} -> 继续奖励流程')
            self.device.click(DELEGATION_TOTAL_CONFIRM)
            return True
        if getattr(self, '_delegation_reward_flow', False) \
                and self.appear(DELEGATION_TOTAL_LEAVE, offset=(20, 20), interval=1):
            logger.info(f'{DELEGATION_TOTAL_LEAVE} -> 返回战役')
            self.device.click(DELEGATION_TOTAL_LEAVE)
            self._delegation_detail_open = False
            self._delegation_reward_flow = False
            return True

        # 未完成详情页没有可验证的领取按钮，只能安全退出并延后下次检查。
        close_button = None
        if (getattr(self, '_delegation_detail_open', False)
                or self.appear(HANDOVER_STOP_CHECK, offset=(20, 20))):
            for candidate in (DELEGATION_DETAIL_CLOSE, HANDOVER_DIALOG_CLOSE):
                if self.appear(candidate, offset=(20, 20), interval=2):
                    close_button = candidate
                    break
        if close_button is not None:
            logger.warning('[作战委托] 详情仍在进行中，暂时无法领取，延后重试')
            self.handover_conflict_delay()
            self.device.click(close_button)
            self._delegation_detail_open = False
            self._delegation_reward_flow = False
            self._delegation_termination_pending = False
            self.config.task_stop('Delegation is still running')

        return False

    def handle_map_detail(self):
        """点击关卡详情弹窗中的立即前往按钮。"""
        if not self.appear(MAP_DETAIL_IMMEDIATE_START, interval=2):
            return False
        logger.info(f'{MAP_DETAIL_IMMEDIATE_START} -> 进入地图')
        # 新版客户端会从详情页直接进入战斗加载，跳过地图准备页。
        # 提前继承自动搜索状态，避免加载画面被当作普通地图初始化入口。
        config = getattr(self, 'config', None)
        if config and getattr(config, 'Campaign_UseAutoSearch', False) and not (
                getattr(config, 'Campaign_UseClearMode', False)
                and getattr(config, 'MAP_CLEAR_ALL_THIS_TIME', False)):
            self.map_is_auto_search = True
        self.device.click(MAP_DETAIL_IMMEDIATE_START)
        return True

    def appear_map_preparation(self, interval=0):
        """检测地图准备按钮，兼容困难模式资源和新版客户端放大的按钮。"""
        if interval:
            appear_kwargs = {'offset': (20, 20), 'interval': interval}
        else:
            appear_kwargs = {'offset': (20, 20)}
        if self.appear(MAP_PREPARATION, **appear_kwargs):
            return MAP_PREPARATION
        if self.appear(MAP_PREPARATION_HARD, **appear_kwargs):
            return MAP_PREPARATION_HARD
        if server.server != 'cn':
            return None
        if interval:
            appeared = self.appear(MAP_PREPARATION_FALLBACK, interval=interval, threshold=20)
        else:
            appeared = self.appear(MAP_PREPARATION_FALLBACK, threshold=20)
        return MAP_PREPARATION_FALLBACK if appeared else None

    def withdraw(self, skip_first_screenshot=True):
        """从当前战役地图撤退。

        Args:
            skip_first_screenshot (bool, optional): 是否跳过首次截图。默认为 True。

        Raises:
            CampaignEnd: 成功撤退并回到关卡选择界面时抛出。
        """
        logger.hr('地图撤退')
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if self.handle_withdraw_battle_preparation():
                continue
            if self.handle_enter_map_preparation_cancel():
                continue
            if self.handle_withdraw_result():
                continue
            if self.appear_then_click(FLEET_SWITCH_CONFIRM, offset=(30, 30)):
                continue
            if self.handle_popup_confirm('WITHDRAW'):
                continue
            if self.appear_then_click(WITHDRAW, interval=5):
                continue
            if self.handle_auto_search_exit():
                continue
            # 意外点击处理
            if self.appear(DAILY_CHECK, offset=(20, 20), interval=3):
                logger.info(f'{DAILY_CHECK} -> {BACK_ARROW}')
                self.device.click(BACK_ARROW)
                continue

            # 结束判断
            if self.handle_in_stage():
                raise CampaignEnd('Withdraw')

    def handle_withdraw_battle_preparation(self):
        """退出撤退前仍残留的战斗准备页。"""
        if self.appear(BATTLE_PREPARATION, offset=(20, 20), interval=2):
            logger.info(f'{BATTLE_PREPARATION} -> {BACK_ARROW}')
            self.device.click(BACK_ARROW)
            return True
        return False

    def handle_enter_map_preparation_cancel(self):
        """从舰队准备或地图准备页退回关卡选择页。"""
        if self.appear(MAP_PREPARATION, offset=(20, 20), interval=2):
            logger.info(f'{MAP_PREPARATION} -> {MAP_PREPARATION_CANCEL}')
            self.device.click(MAP_PREPARATION_CANCEL)
            return True
        if self.appear(MAP_PREPARATION_HARD, offset=(20, 20), interval=2):
            logger.info(f'{MAP_PREPARATION_HARD} -> {MAP_PREPARATION_CANCEL}')
            self.device.click(MAP_PREPARATION_CANCEL)
            return True
        if self.appear(FLEET_PREPARATION, offset=(20, 50), interval=2):
            logger.info(f'{FLEET_PREPARATION} -> {MAP_PREPARATION_CANCEL}')
            self.device.click(MAP_PREPARATION_CANCEL)
            return True
        return False

    def handle_withdraw_result(self):
        """推进撤退过程中可能出现的战斗结算页面。"""
        # MapOperation 也由不混入 Combat 的任务复用，结算处理器在该场景下是可选的。
        self._withdraw_result_processing = True
        try:
            for name in self.WITHDRAW_RESULT_HANDLERS:
                handler = getattr(self, name, None)
                if handler and handler():
                    return True
            return self.handle_popup_confirm('COMBAT_STATUS')
        finally:
            self._withdraw_result_processing = False

    def handle_map_cat_attack(self):
        """处理地图上的指挥喵伏击/攻击动画并点击跳过。

        Returns:
            bool: 是否检测到并点击跳过了动画。
        """
        if not self.map_cat_attack_timer.reached():
            return False
        if self.image_color_count(MAP_CAT_ATTACK, color=(255, 231, 123), threshold=30, count=100):
            logger.info('[地图-操作] 跳过指挥喵攻击')
            self.device.click(MAP_CAT_ATTACK)
            self.map_cat_attack_timer.reset()
            return True
        if not self.map_is_clear_mode:
            # 威胁检测：Medium 模式有 106 像素计数，MAP_CAT_ATTACK_MIRROR 有 290。
            if self.image_color_count(MAP_CAT_ATTACK_MIRROR, color=(255, 231, 123), threshold=30, count=200):
                logger.info('[地图-操作] 跳过地图被攻击')
                self.device.click(MAP_CAT_ATTACK)
                self.map_cat_attack_timer.reset()
                return True

        return False

    @property
    def fleets_reversed(self):
        """是否反转了道中队与 Boss 队在游戏界面上的出击顺序。

        Returns:
            bool: 是否反转。
        """
        if not self.config.FLEET_2:
            return False
        return self.config.Fleet_FleetOrder in ['fleet1_boss_fleet2_mob', 'fleet1_standby_fleet2_all']

    def handle_fleet_reverse(self):
        """处理舰队出击顺序反转。

        游戏会选择编号较小的舰队作为第一舰队，无论我们在舰队准备中如何选择。
        自动搜索更新后，游戏不再忽略用户设置。

        Returns:
            bool: 舰队是否发生了变更。
        """
        if not self.map_is_hard_mode \
                and self.config.Fleet_FleetOrder in ['fleet1_boss_fleet2_mob', 'fleet1_standby_fleet2_all']:
            logger.warning(f"[地图-操作] 普通模式不应使用反转的舰队顺序 ({self.config.Fleet_FleetOrder})。")
            logger.warning('[地图-操作] 请交换舰队 1 和舰队 2 的配置，'
                           '使用 "fleet1_mob_fleet2_boss" 或 "fleet1_all_fleet2_standby"')
            # raise RequestHumanTakeover

        if not self.fleets_reversed:
            return False

        return self.fleet_set(index=2)
