"""视觉开荒：回放 A3 首战后移动到第二个敌人旁的局部网格。"""
from unittest.mock import Mock

import numpy as np

from module.event.visual import EventVisual, VisualBoard
from module.map_detection.grid_info import GridInfo
from module.map_detection.view import View


def local_view(center, mobs):
    view = object.__new__(View)
    view.center_loca = center
    view.grids = {}
    for location, scale in mobs.items():
        grid = GridInfo()
        grid.location = location
        grid.is_enemy = True
        grid.enemy_scale = scale
        view.grids[location] = grid
    return view


def test_confirmed_landing_without_green_arrow_reaches_adjacent_mob():
    view = local_view((4, 3), {(3, 3): 2, (5, 4): 1, (2, 5): 1})
    fleet = GridInfo()
    fleet.location = (3, 2)
    fleet.is_fleet = True
    fleet.screen2grid = lambda points: (np.asarray(points) - (580, 274)) / 120 + 0.5
    view.grids[fleet.location] = fleet
    for landing in (None, (700, 274), (580, 274)):
        board = VisualBoard()
        board.observe(view, (0, 0), landing=landing)
        assert board.route() == ([(-1, 0)] if landing == (580, 274) else [])


def test_swipe_without_texture_requires_unambiguous_markers():
    before = local_view((4, 3), {(3, 3): 2, (5, 4): 1, (2, 5): 1})
    after = local_view((2, 3), {(4, 3): 2, (6, 4): 1, (3, 5): 1})
    before.predict_swipe = Mock(return_value=None)
    after.predict = after.show = Mock()
    task = object.__new__(EventVisual)
    task.view, task._prev_view, task._prev_swipe = after, before, (-3, 0)
    task._update_view_data()
    assert task.camera == (-3, 0)
    assert task._prev_view is None
    single = local_view((2, 3), {(4, 3): 2})
    assert VisualBoard.marker_shift(before, single, (-3, 0)) is None
    repeated = local_view((2, 3), {(4, 3): 2, (6, 4): 1, (3, 3): 2, (5, 4): 1})
    assert VisualBoard.marker_shift(before, repeated, (-3, 0)) is None
