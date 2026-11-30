"""浏览器测试专用服务，使用临时配置并禁止真实游戏进程。"""
import json
import os
import shutil
import tempfile
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import uvicorn

from module.api.app import create_app
from module.api.config_service import ROOT
from module.config.config_updater import EVENTS
from tests.test_api import fixture
from module.runtime.account_local import LocalProtector


def main():
    # E2E 只验证背景偏好与同源代理行为，不应依赖公网随机图 API。
    # 否则多个页面同时触发 10 秒级服务端解析会占满 WebSocket worker，
    # 让无关的 schema/config 请求排队并产生级联超时。
    # 首屏会并发请求总览与公告；真实 NTP 校时和公告拉取同样会占住 worker，
    # 冷启动时把任务配置页拖过 5 秒断言上限，因此一并离线化。
    os.environ['AZURPILOT_NTP_DISABLE'] = '1'
    background_svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720"><rect width="1280" height="720" fill="#9acbff"/></svg>'
    with tempfile.TemporaryDirectory(prefix='azurpilot-ui-') as directory, \
            tempfile.TemporaryDirectory(prefix='azurpilot-ui-keys-') as keys, \
            patch.object(LocalProtector, 'key_directory', return_value=Path(keys) / 'private'), \
            patch('module.api.app.LIBRARY_DIR', Path(directory) / 'background-library'), \
            patch('module.api.background_service.LIBRARY_DIR', Path(directory) / 'background-library'), \
            patch('module.api.background_service.INDEX_FILE', Path(directory) / 'background-library/index.json'), \
            patch('module.api.announcement_service.AnnouncementService.get', return_value=None), \
            patch('module.runtime.account_tpm.TpmProtector.available', return_value=False), \
            patch('module.api.background_service.resolve',
                  side_effect=lambda url: {'final_url': url, 'content_type': 'image/svg+xml'}), \
            patch('module.api.app.proxy_fetch', return_value=(background_svg, 'image/svg+xml')), \
            patch('module.base.api_client.ApiClient.get_announcement', return_value=None):
        root = fixture(directory)
        # 共用的 fixture 只带 zh-CN、en-US；界面切到其它语言时配置架构会读取对应 i18n 文件，缺失则整页报错。
        for language in ('ja-JP', 'zh-TW', 'zh-CN-neko'):
            target = root / f'module/config/i18n/{language}.json'
            if not target.exists():
                shutil.copy(ROOT / f'module/config/i18n/{language}.json', target)
        shutil.copytree(ROOT / 'frontend/dist', root / 'frontend/dist')
        # 活动候选按实例服务器过滤，当期国服可能只有一个活动；固定两个有地图文件的活动供统一活动用例切换。
        # 上游刷新当期活动后旧活动可能不在全服 option 中，统一活动候选也一并补齐。
        fixed = ['event_20250912_cn', 'event_20261022_cn']
        args_path = root / 'module/config/argument/args.json'
        args = json.loads(args_path.read_text(encoding='utf-8'))
        for task in EVENTS:
            field = args[task]['Campaign']['Event']
            field['option_cn'] = fixed
            field['option'] = field['option'] + [event for event in fixed if event not in field['option']]
        unified = args['EventGeneral']['EventGeneral']['UnifiedEvent']
        unified['option'] = unified['option'] + [event for event in fixed if event not in unified['option']]
        args_path.write_text(json.dumps(args, ensure_ascii=False), encoding='utf-8')
        # 生成器只为当期候选写统一活动文案；补入的旧活动借用 Campaign.Event 的同名文案显示。
        for language in ('zh-CN', 'en-US'):
            i18n_path = root / f'module/config/i18n/{language}.json'
            i18n = json.loads(i18n_path.read_text(encoding='utf-8'))
            for event in fixed:
                i18n['EventGeneral']['UnifiedEvent'].setdefault(event, i18n['Campaign']['Event'][event])
            i18n_path.write_text(json.dumps(i18n, ensure_ascii=False), encoding='utf-8')
        path = root / 'config/testpilot.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        # 保留旧版的数字断点，验证文本字段能编辑历史配置中的 0。
        for task in ('EventA', 'EventB', 'EventC', 'EventD'):
            data[task]['EventDaily']['LastStage'] = 0
        for name, value in {'Oil': 14200, 'Coin': 186420, 'Gem': 2468, 'Cube': 384}.items():
            data['Dashboard'][name]['Value'] = value
            data['Dashboard'][name]['Record'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        app = create_app(root=root, password='', manage_runtime=False, mount_mcp=False)
        runtime = app.state.gateway.router.runtime
        def reject_execution(*args, **kwargs):
            from module.api.protocol import ApiError
            raise ApiError('TEST_ENVIRONMENT', '浏览器测试服务不会执行游戏任务')
        runtime.start = runtime.stop = reject_execution
        # 手动派发验收只保存请求，禁止启动真实模拟器。
        def run_now(instance, task):
            from module.api.protocol import ConfigChange
            return app.state.gateway.router.configs.patch(instance, None, [ConfigChange(
                path=f'{task}.Scheduler.NextRun', value='2020-01-01 00:00:00')])
        runtime.run_now = run_now
        # 浏览器验收可测试密码流程，但不能写入真实模拟器或建立主机 TPM 密钥。
        account_method = app.state.gateway.router.methods['accounts.manage']
        def manage_test_account(params):
            if params.action in ('capture', 'select'):
                return reject_execution()
            if params.action == 'bind_tpm':
                from unittest.mock import patch
                from module.api.protocol import ApiError
                with patch('module.runtime.account_tpm.TpmProtector.wrap',
                           side_effect=ApiError('TPM_UNAVAILABLE', '模拟 TPM 验证失败')):
                    return account_method.handler(params)
            return account_method.handler(params)
        from module.api.router import Method
        app.state.gateway.router.methods['accounts.manage'] = Method(account_method.params, manage_test_account, True)
        # 测试页面只能读取版本信息，禁止触发真实仓库获取、更新和取消。
        from module.api.router import Method
        from module.api.protocol import Params
        for method in ('updater.fetch', 'updater.apply', 'updater.cancel'):
            app.state.gateway.router.methods[method] = Method(Params, reject_execution, True)
        runtime.statistics = lambda instance, days, resource: {
            'instance': instance, 'resource': resource, 'points': [], 'truncated': False,
        }
        methods = app.state.gateway.router.methods
        methods['statistics.report'] = replace(methods['statistics.report'], handler=lambda params: {
            'instance': params.instance, 'category': params.category, 'month': params.month,
            'metrics': [], 'series': [{'key': 'oil', 'label': '石油', 'points': []}], 'tables': [], 'notes': [],
        })
        uvicorn.run(app, host='127.0.0.1', port=22391, log_level='warning')


if __name__ == '__main__':
    main()
