"""活动日常关卡（ABCD 等非 SP 关卡）执行模块。

按配置过滤器排序依次执行活动关卡，支持从上次中断的关卡继续执行。
每个关卡每日执行 1 次，全部完成后延迟到次日服务器刷新。

关卡扫描自 campaign/{event_name}/ 目录，通过 EventDaily_StageFilter 配置
筛选和排序要执行的关卡。执行进度通过 EventDaily_LastStage 持久化，
支持跨任务会话的断点续刷。

配置路径: EventDaily.StagePreset (关卡预设：过滤器／全部普通／全部困难／全部普通+困难)、
EventDaily.StageFilter (关卡预设为过滤器时使用)
"""

import os
import re

from module.config.config import TaskEnd
from module.config.utils import get_server_last_update
from module.event.base import STAGE_FILTER, EventBase, EventStage
from module.exception import ScriptEnd, RequestHumanTakeover
from module.logger import logger

# 与 CampaignUI.campaign_get_mode_names() 的普通／困难划分一致：
# A/B、T 为普通，C/D、HT 为困难；SP、EX 等不参与预设。
PRESET_STAGE = re.compile(r'^(?P<chapter>[abcd]|t|ht)(?P<index>\d+)$')
HARD_CHAPTERS = ('c', 'd', 'ht')


def select_preset_stages(stages, preset):
    """按关卡预设从活动目录的地图中选出普通、困难或全部关卡。

    Args:
        stages (list[str]): 活动目录中的关卡名，如 a1、ht3、sp。
        preset (str): 'normal'、'hard' 或 'normal_hard'。

    Returns:
        list[str]: 先普通后困难、按章节和序号排列的关卡。
    """
    selected = []
    for stage in stages:
        match = PRESET_STAGE.match(stage)
        if not match:
            continue
        hard = match['chapter'] in HARD_CHAPTERS
        if preset == 'normal' and hard or preset == 'hard' and not hard:
            continue
        # T 与 HT 以去掉 h 后的章节名排序，保证 t1 与 ht1 同列。
        selected.append((hard, match['chapter'].lstrip('h'), int(match['index']), stage))
    return [stage for *_, stage in sorted(selected)]


class CampaignABCD(EventBase):
    """活动日常关卡（ABCD 等非 SP 关卡）的执行器。

    按过滤器排序依次执行活动关卡，支持从上次中断的关卡继续。
    每个关卡执行 1 次，全部完成后延迟到次日服务器刷新。

    Pages:
        in: page_event
        out: page_event
    """

    def run(self, *args, **kwargs):
        """执行活动日常关卡流程。

        流程：扫描活动目录 → 过滤关卡 → 从上次进度继续 → 依次执行 → 延迟到次日。
        """
        resume_stage = self.name if self.__dict__.get('_resume_campaign_run', False) else None
        # 扫描活动目录下的所有地图文件
        stages = [EventStage(file) for file in os.listdir(f'./campaign/{self.config.Campaign_Event}')]
        stages = self.convert_stages(stages)
        logger.attr('关卡', [str(stage) for stage in stages])
        preset = self.config.EventDaily_StagePreset
        if preset == 'custom':
            logger.attr('关卡过滤器', self.config.EventDaily_StageFilter)
            STAGE_FILTER.load(self.config.EventDaily_StageFilter)
            self.convert_stages(STAGE_FILTER)
            stages = [str(stage) for stage in STAGE_FILTER.apply(stages)]
        else:
            logger.attr('关卡预设', preset)
            stages = select_preset_stages([str(stage) for stage in stages], preset)
        logger.attr('过滤排序', ' > '.join(stages))

        # 过滤后无可用关卡，禁用调度器并停止任务
        if not stages:
            logger.warning('无关卡满足当前筛选')
            self.config.Scheduler_Enable = False
            self.config.task_stop()

        # 从上次执行到的关卡继续，避免重复刷已完成的关卡
        logger.info(f'[活动-关卡] 上次关卡 {self.config.EventDaily_LastStage}，记录于 {self.config.Scheduler_NextRun}')
        if get_server_last_update(self.config.Scheduler_ServerUpdate) >= self.config.Scheduler_NextRun:
            logger.info('[活动-关卡] 上次关卡记录过期，重置')
            self.config.EventDaily_LastStage = 0
        else:
            last = str(self.config.EventDaily_LastStage).lower()
            last = self.convert_stages(last)
            if last in stages:
                # 跳到上次关卡之后的下一个关卡
                stages = stages[stages.index(last) + 1:]
                logger.attr('过滤排序', ' > '.join(stages))
            else:
                logger.info('从头开始')

        if resume_stage is not None:
            # 每日刷新可能发生在重启期间；先完成原图，不能从第一关重打。
            if resume_stage not in stages:
                self.config.task_stop('原关卡已不在活动每日过滤器中，停止续接')
            stages = stages[stages.index(resume_stage):]

        # 依次执行每个关卡
        for stage in stages:
            stage = str(stage)
            try:
                super().run(name=stage, folder=self.config.Campaign_Event, total=1)
            except TaskEnd:
                # 捕获任务切换，正常中断
                pass
            except ScriptEnd as e:
                # 来自 CampaignUI.ensure_campaign_ui() 的关卡名错误
                if str(e) == 'Campaign name error':
                    task = self.config.task.command
                    logger.critical(
                        f'无法找到关卡 "{stage}". '
                        f'任务 "{task}" 是用于 3 倍日常PT的，如果您还没有解锁 {stage}，'
                        f'应该使用任务 "Event" 来解锁它，而不是使用任务 "{task}"')
                    raise RequestHumanTakeover
                else:
                    raise

            # 关卡执行成功，记录进度并延迟到下一个关卡
            if self.run_count > 0:
                with self.config.multi_set():
                    self.config.EventDaily_LastStage = stage
                    self.config.task_delay(minute=0)
            else:
                self.config.task_stop()
            if self.config.task_switched():
                self.config.task_stop()

        # 所有关卡执行完毕，延迟到次日服务器刷新
        self.config.task_delay(server_update=True)
