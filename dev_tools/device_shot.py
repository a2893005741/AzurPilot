"""开发用设备命令行：截无损截图、点击、滑动、按键，供找界面和采集模板/OCR 素材。

不需要启动 WebUI，也不需要接入 MCP；每条命令在独立子进程里连接设备，
超时与进程树回收沿用 MCP 设备工具（``module.mcp.execution.run_device``）。

点击、滑动、按键会直接操作模拟器，使用前先在 WebUI 停止该实例的调度器，
否则会和正在运行的任务抢设备。截图不受此限制。

示例::

    uv run python -m dev_tools.device_shot shot alas --name main_page
    uv run python -m dev_tools.device_shot click alas 1180 660
    uv run python -m dev_tools.device_shot swipe alas 900 400 300 400 --duration 400
    uv run python -m dev_tools.device_shot key alas BACK

截图保存在 ``screenshots/<实例>/<时间>[_<标签>].png``，为 1280×720 无损 PNG，
可直接用于裁剪 ``assets/`` 模板或离线调试 OCR 区域。
"""
import argparse
import json
import re
import sys
from pathlib import Path

from module.mcp.device_contract import KEYCODES, SNAPSHOT_NAME_PATTERN


def instance_name(value):
    """只接受已存在的实例配置，避免设备子进程按不存在的名字新建配置文件。"""
    if not Path('config', f'{value}.json').is_file():
        raise argparse.ArgumentTypeError(f'找不到实例配置 config/{value}.json')
    return value


def snapshot_name(value):
    if not re.fullmatch(SNAPSHOT_NAME_PATTERN, value):
        raise argparse.ArgumentTypeError('标签只能用 ASCII 字母数字、_ 与 -，最长 64 个字符')
    return value


def parser():
    root = argparse.ArgumentParser(prog='dev_tools.device_shot', description=__doc__.split('\n\n')[0])
    commands = root.add_subparsers(dest='command', required=True)

    shot = commands.add_parser('shot', help='截图并保存无损 PNG')
    shot.add_argument('instance', type=instance_name)
    shot.add_argument('--name', type=snapshot_name, default='', help='文件名标签，如 main_page')

    click = commands.add_parser('click', help='点击 1280×720 坐标')
    click.add_argument('instance', type=instance_name)
    click.add_argument('x', type=int)
    click.add_argument('y', type=int)

    press = commands.add_parser('long_press', help='长按 1280×720 坐标')
    press.add_argument('instance', type=instance_name)
    press.add_argument('x', type=int)
    press.add_argument('y', type=int)
    press.add_argument('--duration', type=int, default=1000, help='毫秒，默认 1000')

    swipe = commands.add_parser('swipe', help='从 (x1,y1) 滑到 (x2,y2)')
    swipe.add_argument('instance', type=instance_name)
    for axis in ('x1', 'y1', 'x2', 'y2'):
        swipe.add_argument(axis, type=int)
    swipe.add_argument('--duration', type=int, default=300, help='毫秒，默认 300')

    key = commands.add_parser('key', help='发送按键，如 BACK')
    key.add_argument('instance', type=instance_name)
    key.add_argument('key', choices=sorted(KEYCODES))
    return root


def request(args):
    """把命令行参数转换为设备子进程的操作名与参数。"""
    if args.command == 'shot':
        return 'get_screenshot', {'save': True, 'name': args.name}
    if args.command == 'click':
        return 'click', {'x': args.x, 'y': args.y}
    if args.command == 'long_press':
        return 'long_press', {'x': args.x, 'y': args.y, 'duration_ms': args.duration}
    if args.command == 'swipe':
        return 'swipe', {'x1': args.x1, 'y1': args.y1, 'x2': args.x2, 'y2': args.y2,
                         'duration_ms': args.duration}
    return 'press_key', {'key': args.key}


def main(argv=None):
    from module.api.protocol import ApiError
    from module.mcp.execution import run_device

    args = parser().parse_args(argv)
    operation, params = request(args)
    try:
        result = run_device(operation, args.instance, params)
    except ApiError as exc:
        print(json.dumps({'error': exc.message, 'code': exc.code, 'details': exc.details},
                         ensure_ascii=False), file=sys.stderr)
        return 1
    # base64 图像与灰度签名对命令行没有用处，只输出路径和元数据。
    for key in ('image', 'signature'):
        result.pop(key, None)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
