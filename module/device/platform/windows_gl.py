"""在独立进程探测桌面 OpenGL，避免卡死的显卡驱动阻塞或崩溃调度器。"""

import ctypes as ct
import struct

import win32con
import win32gui


def probe():
    """用不可见窗口创建新的 WGL 上下文，返回版本和实际渲染器。"""
    gl = ct.WinDLL('opengl32')
    gdi = ct.WinDLL('gdi32')
    gl.wglCreateContext.restype = ct.c_void_p
    gl.glGetString.restype = ct.c_char_p
    window = win32gui.CreateWindow('STATIC', '', win32con.WS_POPUP, 0, 0, 8, 8, 0, 0, 0, None)
    dc = ct.c_void_p(win32gui.GetDC(window))
    context = None
    try:
        # PIXELFORMATDESCRIPTOR：窗口绘制、OpenGL、双缓冲，24 位 RGBA。
        pixel = ct.create_string_buffer(40)
        struct.pack_into('<HHIBB', pixel, 0, len(pixel), 1, 0x04 | 0x20 | 0x01, 0, 24)
        index = gdi.ChoosePixelFormat(dc, pixel)
        if not index or not gdi.SetPixelFormat(dc, index, pixel):
            return None
        context = ct.c_void_p(gl.wglCreateContext(dc))
        if not context or not gl.wglMakeCurrent(dc, context):
            return None
        version = gl.glGetString(0x1F02)  # GL_VERSION
        renderer = gl.glGetString(0x1F01)  # GL_RENDERER
        if version and renderer:
            return (version.split()[0] + b' / ' + renderer).decode('ascii', 'replace')
    finally:
        if context:
            gl.wglMakeCurrent(None, None)
            gl.wglDeleteContext(context)
        win32gui.ReleaseDC(window, dc.value)
        win32gui.DestroyWindow(window)


if __name__ == '__main__':
    print(probe() or 'unavailable')
