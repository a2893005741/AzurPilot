"""
META 奖励收取模块。

自动化 META 系统中的奖励收取流程，包括余烬信标（Beacon）奖励
和档案（Dossier）奖励两种类型。

主要功能：
    - 检测并收取 META 同步奖励（sync reward）：累积 META 点数达到 100%
      后获取 META 舰船
    - 检测并收取 META 信标奖励（beacon reward）：余烬信标战斗后的奖励
    - 检测并收取档案奖励（dossier reward）：已完成的旧 META 档案奖励
    - 处理新 META 舰船锁定确认、物品获取弹窗

META 系统机制：
    - 余烬信标：玩家通过余烬信标战斗累积点数，达到 100% 可获取 META 舰船
    - 同步（Sync）：累积点数的过程，完成后可获取舰船
    - 档案（Dossier）：已完成的旧 META 活动，可领取遗留奖励

继承关系：
    - BeaconReward: 继承 Combat + UI，处理信标奖励和同步奖励
    - DossierReward: 继承 Combat + UI，处理档案奖励
    - MetaReward: 继承 BeaconReward + DossierReward，统一入口

服务器支持：CN、EN、JP（TW 不支持）

Pages:
    META 页面：page_meta
    档案 META 页面：dossier meta page
"""

from module.base.timer import Timer
from module.combat.combat import Combat
from module.log_res import LogRes
from module.logger import logger
from module.meta_reward.assets import *
from module.ocr.ocr import Digit
from module.os_ash.assets import (ASH_SHOWDOWN, BEACON_MY, DOSSIER_LIST,
                                  META_MAIN_BEACON_ENTRANCE)
from module.ui.page import page_meta
from module.ui.ui import UI


BEACON_REWARD_SERVERS = ('cn', 'en', 'jp')
OCR_META_SYNC_PT = Digit(META_SYNC_PT, letter=(255, 255, 255), threshold=128, name='OCR_META_SYNC_PT')
# 舰船未满 100% 时研究室中部显示「当前/目标」，当前值为红字、目标值为浅粉字，按红色只取当前值。
OCR_META_SYNC_COUNT = Digit(META_SYNC_COUNT, letter=(235, 85, 85), threshold=75, name='OCR_META_SYNC_COUNT')


class BeaconReward(Combat, UI):
    """余烬信标奖励处理器。

    处理 META 页面中的信标战斗奖励和同步奖励收取。
    同步奖励是玩家累积 META 点数达到 100% 后获得 META 舰船的过程；
    信标奖励是余烬信标战斗后的常规奖励。

    核心流程：
        1. 导航至 META 页面，等待页面加载完成
        2. 检测同步奖励红点，收取同步奖励（获取 META 舰船）
        3. 检测信标奖励红点，收取信标奖励（物品/经验）

    配置项:
        OpsiAshBeacon_AutoCollectShip: 是否自动收取 META 舰船
    """
    last_meta_sync_pt = None

    def record_meta_sync_pt(self, ocr=None):
        """读取当前截图，有效时记录当期累计同步点数。

        Args:
            ocr (Digit | None): 读数区域，默认读取同步页；研究室未满 100% 时传 OCR_META_SYNC_COUNT。
        """
        ocr = ocr or OCR_META_SYNC_PT
        pt = ocr.ocr(self.device.image)
        if getattr(ocr, 'last_valid', False) and 0 <= pt <= 200000:
            self.last_meta_sync_pt = pt
            LogRes(self.config).record('MetaPt', pt, observed=True)
            logger.attr('META同步值', pt)
            return pt
        return None

    def beacon_sync_enter(self, skip_first_screenshot=True):
        """通过「资讯同步」进入同步页并读取点数。

        Pages:
            in: BEACON_LIST，或相邻的信标入口、支援列表
            out: REWARD_CHECK 或研究室 SYNC_ENTER（成功时）
        """
        return self._sync_page_enter(skip_first_screenshot, from_research=False)

    def beacon_sync_record(self):
        """从信标相关页面采集点数；没有缓存截图时先截图。"""
        self.last_meta_sync_pt = None
        return self.beacon_sync_enter()

    def _sync_page_enter(self, skip_first_screenshot, *, from_research):
        """进入能读到当期点数的页面并记录；超时不影响主任务。

        舰船满 100% 后点数在 REWARD_CHECK 同步页；未满时没有同步页，
        「资讯同步」只会提示同步值不足（信标页的入口也落到研究室），点数是研究室中部计数的当前值。
        """
        timeout = Timer(8).start()
        skip_first_screenshot = skip_first_screenshot and getattr(self.device, 'image', None) is not None
        while True:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if self.appear(REWARD_CHECK, offset=(20, 20)):
                self.record_meta_sync_pt()
                return True
            if self.appear(SYNC_ENTER, offset=(20, 20)) \
                    and self.record_meta_sync_pt(OCR_META_SYNC_COUNT) is not None:
                return True
            if timeout.reached():
                logger.warning('[META-同步] 等待同步页超时，跳过点数采集')
                return False

            if from_research:
                if (self.appear_then_click(REWARD_ENTER, offset=(20, 20), interval=2)
                        or (self.config.SERVER == 'en'
                            and self.appear_then_click(SYNC_ENTER2, offset=(20, 20), interval=2))):
                    continue
            else:
                if self.appear_then_click(BEACON_SYNC_ENTER, offset=(20, 20), interval=2):
                    continue
                if self.appear_then_click(BEACON_MY, offset=(20, 20), interval=2):
                    continue
                if self.appear(ASH_SHOWDOWN, offset=(30, 30), interval=2):
                    self.device.click(META_MAIN_BEACON_ENTRANCE)
                    continue

    def meta_reward_notice_appear(self):
        """检查 META 奖励提示红点是否出现。

        Returns:
            bool: 出现红点返回 True，否则返回 False。

        Pages:
            in: page_meta
        """
        if self.appear(META_REWARD_NOTICE, threshold=30):
            return True
        else:
            return False

    def meta_reward_receive(self, skip_first_screenshot=True):
        """领取 META 信标阶段奖励。

        Args:
            skip_first_screenshot (bool): 是否跳过首次截图。

        Returns:
            bool: 成功领取到奖励或舰船返回 True，否则返回 False。

        Pages:
            in: page_meta 或 REWARD_CHECK
            out: REWARD_CHECK
        """
        logger.hr('领取META奖励', level=1)
        confirm_timer = Timer(1, count=3).start()
        received = False
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            # 结束判断：REWARD_CHECK 出现且 REWARD_RECEIVE 变为灰色
            if self.appear(REWARD_CHECK, offset=(20, 20)) and \
                    self.image_color_count(REWARD_RECEIVE, color=(49, 52, 49), threshold=30, count=400):
                self.record_meta_sync_pt()
                break

            if self.appear_then_click(REWARD_ENTER, offset=(20, 20), interval=3):
                continue
            if self.match_template_color(REWARD_RECEIVE, offset=(20, 20), interval=3):
                self.device.click(REWARD_RECEIVE)
                confirm_timer.reset()
                continue
            if self.handle_popup_confirm('META_REWARD'):
                # 锁定新获得的 META 舰船
                confirm_timer.reset()
                continue
            if self.handle_get_items():
                received = True
                confirm_timer.reset()
                continue
            if self.handle_get_ship():
                received = True
                confirm_timer.reset()
                continue

        logger.info(f'[META-奖励] META奖励领取完成, 领取={received}')
        return received

    def meta_sync_notice_appear(self, interval=0):
        """检查 META 同步进度奖励红点或点击提示是否出现。

        同步阶段为累积 META 点数至 100% 获得 META 舰船的过程。

        Args:
            interval (int | float): 检测或点击间隔时间。

        Returns:
            bool: 出现同步红点或提示返回 True，否则返回 False。

        Pages:
            in: page_meta
        """
        if self.appear(SYNC_REWARD_NOTICE, threshold=30, interval=interval):
            return True
        elif self.appear(SYNC_TAP, threshold=30, interval=interval):
            return True
        else:
            return False

    def meta_sync_receive(self, skip_first_screenshot=True):
        """领取 META 同步阶段奖励与 META 舰船。

        Args:
            skip_first_screenshot (bool): 是否跳过首次截图。

        Returns:
            bool: 成功领取到同步奖励或舰船返回 True，否则返回 False。

        Pages:
            in: SYNC_ENTER
            out: 同步未满 100% 为 SYNC_ENTER，达到 100% 为 REWARD_ENTER
        """
        logger.hr('META同步领取', level=1)
        received = False
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            # 结束：同步进度已达 100%
            if self.appear(REWARD_ENTER, offset=(20, 20)):
                logger.info('[META-同步] 同步领取在REWARD_ENTER结束')
                break

            if self.config.SERVER == 'en':
                if self.appear(SYNC_ENTER, offset=(20, 20)):
                    logger.info('meta_sync_receive ends at SYNC_ENTER')
                    break
                elif self.appear(SYNC_ENTER2, offset=(20, 20)):
                    if not self.meta_sync_notice_appear():
                        logger.info('meta_sync_receive ends at SYNC_ENTER2')
                        break
            else:
                if self.appear(SYNC_ENTER, offset=(20, 20)):
                    if not self.meta_sync_notice_appear():
                        logger.info('[META-同步] 同步领取在SYNC_ENTER结束')
                        break

            # 点击交互
            if self.handle_popup_confirm('META_REWARD'):
                # 锁定新获得的 META 舰船
                continue
            if self.handle_get_items():
                received = True
                continue
            if self.handle_get_ship():
                received = True
                continue
            if self.appear(SYNC_REWARD_NOTICE, threshold=30, interval=3):
                logger.info(f'[META-同步] 同步奖励通知出现 -> {SYNC_ENTER}')
                self.device.click(SYNC_ENTER)
                received = True
                continue
            if self.config.OpsiAshBeacon_AutoCollectShip:
                # 自动收集舰船
                if self.appear_then_click(SYNC_TAP, offset=(20, 20), interval=3):
                    received = True
                    continue
            else:
                # 手动收集舰船，跳过 SYNC_TAP
                if self.appear(SYNC_TAP, offset=(20, 20)):
                    logger.info('[META-奖励] 跳过舰船收集，因为自动收集舰船已禁用')
                    received = False
                    break

        logger.info(f'[META-同步] META同步领取完成, 领取={received}')
        return received

    def meta_wait_reward_page(self, skip_first_screenshot=True):
        """等待 META 页面奖励元素或加载动画完成。

        Args:
            skip_first_screenshot (bool): 是否跳过首次截图。

        Pages:
            in: page_meta
            out: page_meta (加载完成状态)
        """
        timeout = Timer(2, count=6).start()
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if timeout.reached():
                logger.warning('[META-同步] 等待奖励页面超时')
                break
            if self.appear(REWARD_ENTER, offset=(20, 20)):
                logger.info(f'[META-同步] 等待奖励页面在 {REWARD_ENTER} 结束')
                break
            if self.config.SERVER == 'en':
                if self.appear(SYNC_ENTER, offset=(20, 20)):
                    logger.info(f'[META-同步] 等待奖励页面在 {SYNC_ENTER} 结束')
                    break
                elif self.appear(SYNC_ENTER2, offset=(20, 20)):
                    logger.info(f'[META-同步] 等待奖励页面在 {SYNC_ENTER2} 结束')
                    break
            else:
                if self.appear(SYNC_ENTER, offset=(20, 20)):
                    logger.info(f'[META-同步] 等待奖励页面在 {SYNC_ENTER} 结束')
                    break
            if self.appear(SYNC_TAP, offset=(20, 20)):
                logger.info(f'[META-同步] 等待奖励页面在 {SYNC_TAP} 结束')
                break
            if self.meta_sync_notice_appear():
                logger.info('[META-同步] 等待奖励页面在同步红点结束')
                break
            if self.meta_reward_notice_appear():
                logger.info('[META-同步] 等待奖励页面在奖励红点结束')
                break

    def run(self):
        """执行余烬信标与同步奖励领取主流程。

        Pages:
            in: 任意页面
            out: page_meta
        """
        if self.config.SERVER not in BEACON_REWARD_SERVERS:
            logger.info(f'[META-同步] MetaReward不支持 {self.config.SERVER} 服务器，请联系服务器维护者')
            return None

        self.last_meta_sync_pt = None
        self.ui_ensure(page_meta)
        self.meta_wait_reward_page()

        # 同步奖励
        if self.meta_sync_notice_appear():
            logger.info('[META-同步] 找到META同步红点或同步按钮')
            self.meta_sync_receive()
        else:
            logger.info('[META-同步] 未找到META同步红点或同步按钮')

        # 信标阶段奖励
        if self.meta_reward_notice_appear():
            logger.info('[META-同步] 找到META奖励红点')
            self.meta_reward_receive()
        else:
            logger.info('[META-同步] 未找到META奖励红点')
            # 支援也会排入领奖流程；没有红点时，从当前研究室页面采集。
            self._sync_page_enter(skip_first_screenshot=True, from_research=True)

        return self.last_meta_sync_pt


class DossierReward(Combat, UI):
    """META 档案奖励处理器。

    处理已完成的旧 META 档案中遗留的奖励收取。档案是已结束的
    META 活动，玩家可从中领取之前未收取的奖励。

    核心流程：
        1. 导航至档案 META 页面
        2. 检测是否有可收取的档案奖励红点
        3. 进入奖励界面并逐个收取奖励
    """
    def meta_reward_notice_appear(self):
        """检测档案 META 界面是否存在可领取的奖励红点。

        Returns:
            bool: 存在红点返回 True，否则返回 False。

        Pages:
            in: 档案 META 页面
        """
        self.device.screenshot()
        if self.appear(DOSSIER_REWARD_RECEIVE, offset=(-40, 10, -10, 40), similarity=0.7):
            logger.info('[META-同步] 找到档案奖励红点')
            return True
        else:
            logger.info('[META-同步] 未找到档案奖励红点')
            return False

    def meta_reward_enter(self, skip_first_screenshot=True):
        """进入档案奖励领取界面。

        Args:
            skip_first_screenshot (bool): 是否跳过首次截图。

        Pages:
            in: 档案 META 页面
            out: DOSSIER_REWARD_CHECK
        """
        logger.info('[META-同步] 进入档案奖励')
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if self.appear(DOSSIER_LIST, offset=(20, 20)):
                self.device.click(DOSSIER_REWARD_ENTER)
                continue

            # 结束判断
            if self.appear(DOSSIER_REWARD_CHECK, offset=(20, 20)):
                break

    def meta_reward_receive(self, skip_first_screenshot=True):
        """循环领取所有已完成的档案奖励。

        Args:
            skip_first_screenshot (bool): 是否跳过首次截图。

        Returns:
            bool: 成功领取到奖励返回 True，否则返回 False。

        Pages:
            in: DOSSIER_REWARD_CHECK
            out: DOSSIER_REWARD_CHECK
        """
        logger.hr('档案奖励领取', level=1)
        confirm_timer = Timer(1, count=3).start()
        received = False
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if self.match_template_color(DOSSIER_REWARD_RECEIVE, offset=(20, 20), interval=3):
                self.device.click(DOSSIER_REWARD_RECEIVE)
                confirm_timer.reset()
                continue
            if self.handle_popup_confirm('DOSSIER_REWARD'):
                # 锁定新获得的 META 舰船
                confirm_timer.reset()
                continue
            if self.handle_get_items():
                received = True
                confirm_timer.reset()
                continue
            if self.handle_get_ship():
                received = True
                confirm_timer.reset()
                continue

            # 结束判断：DOSSIER_REWARD_RECEIVE 不再出现
            if not self.appear(DOSSIER_REWARD_RECEIVE, offset=(20, 20)):
                if confirm_timer.reached():
                    break
            else:
                confirm_timer.reset()

        logger.info(f'[META-同步] 档案奖励领取完成, 领取={received}')
        return received

    def run(self):
        """执行档案 META 奖励领取主流程。

        Pages:
            in: 任意页面
            out: 档案 META 界面
        """
        if self.config.SERVER in ['cn', 'en', 'jp']:
            pass
        else:
            logger.info(f'[META-同步] MetaReward不支持 {self.config.SERVER} 服务器，请联系服务器维护者')
            return

        from module.os_ash.meta import OpsiAshBeacon
        OpsiAshBeacon(self.config, self.device).ensure_dossier_page()
        if self.meta_reward_notice_appear():
            self.meta_reward_enter()
            self.meta_reward_receive()


class MetaReward(BeaconReward, DossierReward):
    """META 奖励统一入口类。

    组合 BeaconReward 和 DossierReward，根据 category 参数
    分发到对应的奖励处理流程。
    """
    def run(self, category="beacon"):
        """执行 META 奖励领取统一入口。

        Args:
            category (str): 奖励类型，'beacon' 为信标奖励，'dossier' 为档案奖励。

        Returns:
            int | None: 当期信标流程实测到的累计同步点数；其余场景返回 None。
        """
        if category == "beacon":
            beacon = BeaconReward(self.config, self.device)
            pt = beacon.run()
            self.last_meta_sync_pt = pt
            return pt
        elif category == "dossier":
            DossierReward(self.config, self.device).run()
            return None
        else:
            logger.info(f'[META-同步] 可能的错误参数 {category}，请联系开发者')
            return None
