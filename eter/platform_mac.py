"""macOS accessory-app and native menu background helpers.

The packaged .app sets LSUIElement in Info.plist, but when running from source
we flip the activation policy at runtime via the Objective-C runtime (ctypes,
no pyobjc dependency). Menu backgrounds use the same runtime; the presenter
falls back to solid colors if native integration is unavailable.
"""
from __future__ import annotations

import sys


class _Cocoa:
    """Small, typed AppKit bridge. Created lazily, only by the Cocoa UI backend.

    Each signature has its own function pointer: changing objc_msgSend.argtypes
    globally would corrupt calls that use different argument/return types.
    """

    def __init__(self):
        import ctypes as C
        import ctypes.util
        import platform

        if sys.platform != "darwin":
            raise RuntimeError("AppKit is only available on macOS")
        if platform.machine() not in ("arm64", "x86_64"):
            raise RuntimeError("Unsupported Objective-C calling convention")
        self.C = C
        self._intel = platform.machine() == "x86_64"
        self._appkit = C.CDLL(ctypes.util.find_library("AppKit"))
        self.objc = C.CDLL(ctypes.util.find_library("objc"))
        self.objc.objc_getClass.restype = C.c_void_p
        self.objc.objc_getClass.argtypes = [C.c_char_p]
        self.objc.sel_registerName.restype = C.c_void_p
        self.objc.sel_registerName.argtypes = [C.c_char_p]
        self._functions = {}

        class Point(C.Structure):
            _fields_ = [("x", C.c_double), ("y", C.c_double)]

        class Size(C.Structure):
            _fields_ = [("width", C.c_double), ("height", C.c_double)]

        class Rect(C.Structure):
            _fields_ = [("origin", Point), ("size", Size)]

        self.Rect = Rect
        self.effect_class = self.cls(b"NSVisualEffectView")
        if not self.effect_class:
            raise RuntimeError("NSVisualEffectView is unavailable")

    def cls(self, name):
        return self.objc.objc_getClass(name)

    def call(self, receiver, selector, result=None, types=(), *values):
        if not receiver:
            raise RuntimeError("Missing native receiver")
        key = (result, types)
        if key not in self._functions:
            self._functions[key] = self.C.CFUNCTYPE(
                result, self.C.c_void_p, self.C.c_void_p, *types
            )(("objc_msgSend", self.objc))
        return self._functions[key](
            receiver, self.objc.sel_registerName(selector), *values
        )

    def get(self, receiver, selector):
        return self.call(receiver, selector, self.C.c_void_p)

    def frame(self, view):
        # NSRect is a 32-byte structure: Intel uses the separate stret entry
        # point, whereas arm64 uses objc_msgSend with the normal struct ABI.
        if self._intel:
            rect = self.Rect()
            fn = self.C.CFUNCTYPE(
                None, self.C.POINTER(self.Rect), self.C.c_void_p, self.C.c_void_p
            )(("objc_msgSend_stret", self.objc))
            fn(self.C.byref(rect), view, self.objc.sel_registerName(b"frame"))
            return rect
        return self.call(view, b"frame", self.Rect)

    def reduce_transparency(self):
        workspace = self.get(self.cls(b"NSWorkspace"), b"sharedWorkspace")
        return self.call(
            workspace, b"accessibilityDisplayShouldReduceTransparency", self.C.c_bool
        )


_cocoa = None


def _get_cocoa():
    global _cocoa
    if _cocoa is None:
        _cocoa = _Cocoa()
    return _cocoa


def reduce_transparency() -> bool:
    """Read the system accessibility preference; callers handle unavailable APIs."""
    return _get_cocoa().reduce_transparency()


class NativeMenuBackground:
    """An owned visual-effect view behind, rather than inside, Qt's content view.

    The Qt view remains the NSWindow contentView and receives all input. The
    effect is a sibling below it, so it cannot cover Qt's painted controls.
    Only the effect is retained; Qt's view/window handles must never outlive the
    corresponding QWidget's native handle. All methods run on the GUI thread.
    """

    def __init__(self, view_id: int):
        self._api = api = _get_cocoa()
        self._view_id = view_id
        self._effect = None
        C = api.C
        window = api.get(view_id, b"window")
        parent = api.get(view_id, b"superview")
        if not window or not parent:
            raise RuntimeError("The Qt menu has no native window parent")
        try:
            frame = api.frame(view_id)
            allocated = api.get(api.effect_class, b"alloc")
            self._effect = api.call(
                allocated, b"initWithFrame:", C.c_void_p, (api.Rect,), frame
            )
            if not self._effect:
                raise RuntimeError("Could not create the native menu background")
            # Use the lighter HUD material for this floating player and its
            # menus. The standard menu material's heavy tint can make the
            # background appear solid gray, especially in dark mode.
            # NSVisualEffectMaterialHUDWindow=13, BehindWindow=0, StateActive=1.
            for selector, value in (
                (b"setMaterial:", 13), (b"setBlendingMode:", 0), (b"setState:", 1)
            ):
                api.call(self._effect, selector, None, (C.c_long,), value)
            api.call(self._effect, b"setWantsLayer:", None, (C.c_bool,), True)
            layer = api.get(self._effect, b"layer")
            api.call(layer, b"setCornerRadius:", None, (C.c_double,), 12.0)
            api.call(layer, b"setMasksToBounds:", None, (C.c_bool,), True)
            api.call(window, b"setOpaque:", None, (C.c_bool,), False)
            clear = api.get(api.cls(b"NSColor"), b"clearColor")
            api.call(window, b"setBackgroundColor:", None, (C.c_void_p,), clear)
            api.call(window, b"setHasShadow:", None, (C.c_bool,), True)
            self.update()
        except Exception:
            self.close()
            raise

    def update(self) -> None:
        api, C = self._api, self._api.C
        parent = api.get(self._view_id, b"superview")
        if not parent:
            raise RuntimeError("The native menu lost its parent")
        if api.get(self._effect, b"superview") != parent:
            api.call(
                parent, b"addSubview:positioned:relativeTo:", None,
                (C.c_void_p, C.c_long, C.c_void_p), self._effect, -1, self._view_id
            )
        api.call(
            self._effect, b"setFrame:", None, (api.Rect,), api.frame(self._view_id)
        )

    def close(self) -> None:
        # Keep our alloc/init reference until removal: the native parent can
        # already have been destroyed when QWidget emits its destroyed signal.
        effect, self._effect = self._effect, None
        if effect:
            self._api.call(effect, b"removeFromSuperview")
            self._api.call(effect, b"release")


def hide_dock_icon() -> None:
    if sys.platform != "darwin":
        return
    try:
        import ctypes
        import ctypes.util

        objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]

        send = objc.objc_msgSend
        send.restype = ctypes.c_void_p
        send.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

        ns_app_cls = objc.objc_getClass(b"NSApplication")
        shared = send(ns_app_cls, objc.sel_registerName(b"sharedApplication"))

        # setActivationPolicy: takes a long (NSApplicationActivationPolicyAccessory = 1)
        send.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long]
        send(shared, objc.sel_registerName(b"setActivationPolicy:"), 1)
    except Exception:  # noqa: BLE001 - purely cosmetic, never fatal
        pass
