from module.campaign.campaign_base import CampaignBase as BaseCampaign
from module.exception import CampaignNameError
from module.logger import logger
from module.ui.page import page_event


class CampaignBase(BaseCampaign):
    def refresh_entrance_after_retirement(self, button):
        """仅在活动选关页重读入口，转场中交回进入地图循环继续识别。"""
        if self.appear(button):
            return button
        if not self.ui_page_appear(page_event, interval=1):
            return None
        try:
            self._get_stage_name(self.device.image)
            refreshed = self.campaign_get_entrance(button.name.lower())
        except (CampaignNameError, IndexError):
            return None
        finally:
            self.stage_entrance = button
        if self.appear(refreshed):
            logger.info(f'[战役] 退役返回后已重新定位关卡入口：{refreshed}')
            return refreshed
        return None
