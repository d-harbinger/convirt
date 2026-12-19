"""Try OpenGL on a GPU render node the way QEMU's virgl path does.

QEMU's headless and SPICE OpenGL displays open the render node, make a
GBM device on it and initialise EGL on that device. When Mesa has no
working driver for the GPU, eglInitialize fails and QEMU refuses to start
("egl: eglInitialize failed: EGL_NOT_INITIALIZED"). This repeats those
steps, then makes a context and reads the renderer, so a host whose
Mesa falls back to software (llvmpipe) is told apart from a real GPU.

It runs as its own process (python3 -I glprobe.py NODE), because a
graphics driver that crashes should take this down and not the window,
and prints one JSON object: ok (true or false), stage, detail, renderer.
It uses only the standard library and the system's libgbm and libEGL.
"""
import ctypes
import ctypes.util
import json
import os
import sys

EGL_PLATFORM_GBM_KHR = 0x31D7
EGL_SUCCESS = 0x3000
EGL_VENDOR = 0x3053
EGL_OPENGL_ES_API = 0x30A0
EGL_CONTEXT_CLIENT_VERSION = 0x3098
EGL_NONE = 0x3038
GL_RENDERER = 0x1F01
EGL_ERRORS = {
    0x3001: "EGL_NOT_INITIALIZED", 0x3002: "EGL_BAD_ACCESS",
    0x3003: "EGL_BAD_ALLOC", 0x3004: "EGL_BAD_ATTRIBUTE",
    0x3005: "EGL_BAD_CONFIG", 0x3006: "EGL_BAD_CONTEXT",
    0x3008: "EGL_BAD_DISPLAY", 0x3009: "EGL_BAD_MATCH",
    0x300C: "EGL_BAD_PARAMETER",
}
# Renderers Mesa uses when it has no driver for the hardware.
SOFTWARE = ("llvmpipe", "softpipe", "swrast", "lavapipe")


def library(name, fallback):
    return ctypes.CDLL(ctypes.util.find_library(name) or fallback)


def probe(node):
    result = {"ok": False, "stage": "", "detail": "", "renderer": ""}
    try:
        fd = os.open(node, os.O_RDWR | os.O_CLOEXEC)
    except OSError as error:
        result.update(stage="open", detail=error.strerror)
        return result
    try:
        gbm = library("gbm", "libgbm.so.1")
        egl = library("EGL", "libEGL.so.1")
    except OSError as error:
        result.update(stage="libraries", detail=str(error))
        return result

    gbm.gbm_create_device.restype = ctypes.c_void_p
    gbm.gbm_create_device.argtypes = [ctypes.c_int]
    egl.eglGetError.restype = ctypes.c_int
    egl.eglGetPlatformDisplay.restype = ctypes.c_void_p
    egl.eglGetPlatformDisplay.argtypes = [
        ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    egl.eglInitialize.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    egl.eglBindAPI.argtypes = [ctypes.c_uint]
    egl.eglCreateContext.restype = ctypes.c_void_p
    egl.eglCreateContext.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_int)]
    egl.eglMakeCurrent.argtypes = [ctypes.c_void_p] * 4

    def error():
        code = egl.eglGetError()
        return EGL_ERRORS.get(code, hex(code))

    device = gbm.gbm_create_device(fd)
    if not device:
        result.update(stage="gbm", detail="no GBM device on this node")
        return result
    display = egl.eglGetPlatformDisplay(EGL_PLATFORM_GBM_KHR, device, None)
    if not display:
        result.update(stage="egl", detail="no EGL display: " + error())
        return result
    if not egl.eglInitialize(display, None, None):
        result.update(stage="egl", detail="eglInitialize failed: " + error())
        return result

    egl.eglBindAPI(EGL_OPENGL_ES_API)
    attributes = (ctypes.c_int * 3)(EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE)
    context = egl.eglCreateContext(display, None, None, attributes)
    if not context:
        result.update(stage="context",
                      detail="no OpenGL context: " + error())
        return result
    if not egl.eglMakeCurrent(display, None, None, context):
        result.update(stage="context",
                      detail="context not usable: " + error())
        return result
    try:
        gles = library("GLESv2", "libGLESv2.so.2")
        gles.glGetString.restype = ctypes.c_char_p
        gles.glGetString.argtypes = [ctypes.c_uint]
        renderer = (gles.glGetString(GL_RENDERER) or b"").decode(
            errors="replace")
    except OSError:
        renderer = ""
    result.update(ok=True, stage="done", renderer=renderer)
    return result


def main(argv):
    if len(argv) != 2:
        print("usage: glprobe.py /dev/dri/renderD128", file=sys.stderr)
        return 2
    print(json.dumps(probe(argv[1])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
