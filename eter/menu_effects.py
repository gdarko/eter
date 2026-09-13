"""Lifecycle and fallback styling for the macOS tray menu's frosted background."""
from __future__ import annotations

import logging
import sys

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Slot
from PySide6.QtWidgets import QApplication, QMenu

from . import platform_mac, theme

_log = logging.getLogger(__name__)


def _native_supported() -> bool:
    return sys.platform == "darwin" and QApplication.platformName() == "cocoa"


class MenuEffects(QObject):
    """Own a background for every current menu, including rebuilt submenus."""

    def __init__(self, root, header, palette):
        super().__init__(root)
        self.root = root
        self.header = header
        self.palette = palette
        self.native_supported = _native_supported()
        self._surfaces = {}

    def refresh(self, palette) -> None:
        self.palette = palette
        menus = set()

        def visit(menu):
            if menu in menus:
                return
            menus.add(menu)
            for action in menu.actions():
                # Use the widget API: QAction.menu() can transfer ownership of
                # the returned submenu in PySide, deleting it with the wrapper.
                submenu = QMenu.menuInAction(action)
                if submenu is not None:
                    visit(submenu)

        visit(self.root)
        for menu in list(self._surfaces):
            if menu not in menus:
                self._surfaces.pop(menu).dispose()
        for menu in menus:
            if menu not in self._surfaces:
                self._surfaces[menu] = _MenuSurface(self, menu)
            surface = self._surfaces[menu]
            surface.apply_style()
            if menu.isVisible():
                surface.prepare()

    def close(self) -> None:
        for surface in list(self._surfaces.values()):
            surface.dispose()
        self._surfaces.clear()
        self.header.set_glass_enabled(False)


class _MenuSurface(QObject):
    def __init__(self, owner, menu):
        super().__init__(owner)
        self.owner = owner
        self.menu = menu
        self._native = None
        self._view_id = None
        self._busy = False
        self._disposed = False
        if owner.native_supported:
            # Qt requires a frameless window for translucency on macOS. Set
            # these before winId()/first show and keep the QMenu popup flags.
            menu.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
            menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        menu.installEventFilter(self)
        menu.aboutToShow.connect(self.prepare)
        menu.destroyed.connect(self._on_destroyed)

    def apply_style(self) -> None:
        glass = self._native is not None
        qss = theme.menu_qss(self.owner.palette, glass=glass)
        if self.menu.styleSheet() != qss:
            self.menu.setStyleSheet(qss)
        if self.menu is self.owner.root:
            self.owner.header.set_glass_enabled(glass)

    def _detach(self) -> None:
        native, self._native = self._native, None
        self._view_id = None
        if native is not None:
            native.close()

    @Slot()
    def prepare(self) -> None:
        if self._busy or self._disposed:
            return
        self._busy = True
        try:
            if not self.owner.native_supported or platform_mac.reduce_transparency():
                self._detach()
            else:
                view_id = int(self.menu.winId())
                if view_id != self._view_id:
                    self._detach()
                    self._native = platform_mac.NativeMenuBackground(view_id)
                    self._view_id = view_id
                self._native.update()
        except Exception:
            _log.debug("Native menu background unavailable; using solid colors", exc_info=True)
            self._detach()
        finally:
            self.apply_style()
            self._busy = False

    def _prepare_if_visible(self) -> None:
        if not self._disposed and self.menu.isVisible():
            self.prepare()

    def eventFilter(self, watched, event):  # noqa: N802 - Qt override
        # Qt may still deliver teardown events after Python has cleared the
        # wrapper's instance attributes during interpreter shutdown.
        if not getattr(self, "_disposed", True) and not self._busy:
            kind = event.type()
            if kind == QEvent.Type.WinIdChange:
                self._detach()
                self.apply_style()
                QTimer.singleShot(0, self._prepare_if_visible)
            elif kind == QEvent.Type.Show:
                self.prepare()
            elif kind == QEvent.Type.Resize:
                self._prepare_if_visible()
        return False

    @Slot()
    def _on_destroyed(self) -> None:
        if getattr(self, "_disposed", True):
            return
        self.owner._surfaces.pop(self.menu, None)
        self.dispose(menu_destroyed=True)

    def dispose(self, *, menu_destroyed=False) -> None:
        if self._disposed:
            return
        self._disposed = True
        self._detach()
        if not menu_destroyed:
            self.menu.removeEventFilter(self)
            self.menu.aboutToShow.disconnect(self.prepare)
            self.menu.destroyed.disconnect(self._on_destroyed)
            self.apply_style()
        self.deleteLater()
