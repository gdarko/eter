import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QMenu

from eter import menu_effects, platform_mac, theme
from eter.menu_effects import MenuEffects
from eter.widgets import NowPlayingHeader


@pytest.fixture
def menus(monkeypatch):
    backgrounds = []
    policy = {"reduced": False, "fail": False}

    class Background:
        def __init__(self, view_id):
            if policy["fail"]:
                raise RuntimeError("Native integration unavailable")
            self.view_id = view_id
            self.closed = 0
            self.updates = 0
            backgrounds.append(self)

        def update(self):
            self.updates += 1

        def close(self):
            self.closed += 1

    monkeypatch.setattr(menu_effects, "_native_supported", lambda: True)
    monkeypatch.setattr(platform_mac, "reduce_transparency", lambda: policy["reduced"])
    monkeypatch.setattr(platform_mac, "NativeMenuBackground", Background)
    root = QMenu()
    header = NowPlayingHeader(theme.LIGHT)
    effects = MenuEffects(root, header, theme.LIGHT)
    yield root, header, effects, backgrounds, policy
    effects.close()
    root.deleteLater()
    header.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.mark.parametrize("platform,backend,expected", [
    ("darwin", "cocoa", True), ("darwin", "offscreen", False),
    ("linux", "xcb", False), ("win32", "windows", False),
])
def test_native_guard(monkeypatch, platform, backend, expected):
    monkeypatch.setattr(menu_effects.sys, "platform", platform)
    monkeypatch.setattr(QApplication, "platformName", lambda: backend)
    assert menu_effects._native_supported() is expected


def test_unsupported_backend_never_calls_appkit(menus):
    root, header, effects, backgrounds, _ = menus
    effects.native_supported = False
    effects.refresh(theme.LIGHT)
    root.aboutToShow.emit()
    assert not backgrounds
    assert not root.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    assert root.styleSheet() == theme.menu_qss(theme.LIGHT)
    assert not header._glass


def test_glass_is_enabled_only_after_attachment_and_reused(menus):
    root, header, effects, backgrounds, _ = menus
    effects.refresh(theme.LIGHT)
    assert not header._glass
    assert root.styleSheet() == theme.menu_qss(theme.LIGHT)
    assert root.windowType() == Qt.WindowType.Popup
    root.aboutToShow.emit()
    root.aboutToShow.emit()
    assert len(backgrounds) == 1
    assert root.styleSheet() == theme.menu_qss(theme.LIGHT, glass=True)
    assert header._glass
    assert "rgba(245, 246, 248, 102)" in header.styleSheet()
    assert root.windowOpacity() == 1.0


def test_reduce_transparency_restores_solid_then_recovers(menus):
    root, header, effects, backgrounds, policy = menus
    effects.refresh(theme.LIGHT)
    root.aboutToShow.emit()
    policy["reduced"] = True
    root.aboutToShow.emit()
    assert backgrounds[0].closed == 1
    assert not header._glass
    assert root.styleSheet() == theme.menu_qss(theme.LIGHT)
    policy["reduced"] = False
    root.aboutToShow.emit()
    assert header._glass
    assert len(backgrounds) == 2


def test_native_failure_uses_solid_style_and_can_retry(menus):
    root, header, effects, backgrounds, policy = menus
    policy["fail"] = True
    effects.refresh(theme.DARK)
    root.aboutToShow.emit()
    assert not backgrounds and not header._glass
    assert root.styleSheet() == theme.menu_qss(theme.DARK)
    policy["fail"] = False
    root.aboutToShow.emit()
    assert header._glass


def test_native_update_failure_releases_background(menus, monkeypatch):
    root, header, effects, backgrounds, _ = menus
    effects.refresh(theme.LIGHT)
    root.aboutToShow.emit()

    def fail():
        raise RuntimeError("Native window is no longer usable")

    monkeypatch.setattr(backgrounds[0], "update", fail)
    root.aboutToShow.emit()
    assert backgrounds[0].closed == 1
    assert not header._glass
    assert root.styleSheet() == theme.menu_qss(theme.LIGHT)


def test_submenus_rebuild_and_theme_changes(menus):
    root, header, effects, backgrounds, _ = menus
    pack = root.addMenu("Pack")
    group = pack.addMenu("Group")
    group.addAction("Station")
    sleep = root.addMenu("Sleep")
    effects.refresh(theme.LIGHT)
    for menu in (root, pack, group, sleep):
        menu.aboutToShow.emit()
    assert len(backgrounds) == 4
    # Match the controller's ordering: header palette first, presenter second.
    header.apply_palette(theme.DARK)
    effects.refresh(theme.DARK)
    assert header._glass and "rgba(42, 43, 47, 102)" in header.styleSheet()
    for menu in (root, pack, group, sleep):
        assert menu.styleSheet() == theme.menu_qss(theme.DARK, glass=True)
    root.clear()
    replacement = root.addMenu("New pack")
    replacement.addAction("New station")
    effects.refresh(theme.DARK)
    assert set(effects._surfaces) == {root, replacement}
    assert sum(bg.closed for bg in backgrounds) == 3
    replacement.aboutToShow.emit()
    assert len(backgrounds) == 5


def test_native_handle_change_and_destroy_release_once(menus):
    root, _, effects, backgrounds, _ = menus
    sub = root.addMenu("Pack")
    effects.refresh(theme.LIGHT)
    sub.aboutToShow.emit()
    QCoreApplication.sendEvent(sub, QEvent(QEvent.Type.WinIdChange))
    assert backgrounds[0].closed == 1
    sub.aboutToShow.emit()
    assert len(backgrounds) == 2
    sub.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert sub not in effects._surfaces
    assert backgrounds[1].closed == 1
    effects.close()
    assert all(bg.closed == 1 for bg in backgrounds)


def test_shutdown_is_idempotent(menus):
    root, header, effects, backgrounds, _ = menus
    effects.refresh(theme.LIGHT)
    root.aboutToShow.emit()
    effects.close()
    effects.close()
    assert not header._glass
    assert not effects._surfaces
    assert backgrounds[0].closed == 1
