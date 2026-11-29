import os
import sys
import unittest
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import Qt

from settings.manager import SettingsManager, DiscordDestinationConfig
from app.tray import create_app_icon
from ui.settings_dialog import SettingsDialog
from ui.setup_dialog import SetupWizardDialog
from capture.sniper import ScreenSniperOverlay


class TestGUIComponents(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Initialize QApplication once for all GUI tests
        cls.app = QApplication.instance()
        if cls.app is None:
            cls.app = QApplication(sys.argv)

    def test_app_icon_generation(self):
        icon_connected = create_app_icon(connected=True)
        self.assertFalse(icon_connected.isNull())

        icon_disconnected = create_app_icon(connected=False)
        self.assertFalse(icon_disconnected.isNull())

    def test_settings_dialog_instantiation(self):
        mgr = SettingsManager()
        dialog = SettingsDialog(mgr)
        self.assertIsNotNone(dialog)
        # Ensure WindowStaysOnTopHint is NOT set so it does not block Discord / browser
        self.assertFalse(bool(dialog.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
        dialog.close()

    def test_settings_dialog_disconnect_and_save(self):
        mgr = SettingsManager()
        mgr.set_destination(DiscordDestinationConfig(
            type="discord",
            guild_name="Test Guild",
            channel_name="test-channel",
            webhook_url="https://discord.com/api/webhooks/123/abc"
        ))
        self.assertTrue(mgr.is_configured())

        dialog = SettingsDialog(mgr)
        self.assertEqual(dialog.wh_input.text(), "https://discord.com/api/webhooks/123/abc")

        # Simulate disconnect
        mgr.clear_destination()
        dialog.wh_input.clear()
        dialog._update_destination_ui()
        self.assertEqual(dialog.wh_input.text(), "")

        # Simulate save and close
        dialog._save_and_close()
        self.assertFalse(mgr.is_configured())
        self.assertIsNone(mgr.config.destination)
        dialog.close()

    def test_setup_wizard_instantiation(self):
        mgr = SettingsManager()
        dialog = SetupWizardDialog(mgr)
        self.assertIsNotNone(dialog)
        dialog.close()

    def test_screen_sniper_overlay_geometry(self):
        overlay = ScreenSniperOverlay()
        self.assertIsNotNone(overlay)
        # Verify initial flags
        self.assertTrue(bool(overlay.windowFlags() & Qt.WindowType.FramelessWindowHint))
        overlay.close()

    def test_local_capture_lifecycle(self):
        from app.lifecycle import AppLifecycle
        from PyQt6.QtGui import QImage, QColor
        from PyQt6.QtCore import QBuffer, QIODevice

        lifecycle = AppLifecycle(self.app)
        lifecycle.settings_manager.clear_destination()
        self.assertFalse(lifecycle.settings_manager.is_configured())

        img = QImage(10, 10, QImage.Format.Format_ARGB32)
        img.fill(QColor(255, 0, 0))
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buffer, "PNG")
        png_sample = bytes(buffer.data())
        buffer.close()

        lifecycle._on_image_captured(png_sample)

    def test_settings_dialog_language_toggle(self):
        import i18n
        mgr = SettingsManager()
        dialog = SettingsDialog(mgr)
        orig = i18n.get_current_language()
        
        try:
            # Force to RU first
            i18n.set_language("ru")
            dialog._update_lang_button()
            dialog.retranslate_ui()
            self.assertIn("RU", dialog.lang_btn.text())
            self.assertEqual(dialog.discord_title.text(), "Discord")

            # Toggle to EN
            dialog._toggle_language()
            self.assertEqual(i18n.get_current_language(), "en")
            self.assertIn("EN", dialog.lang_btn.text())
            self.assertEqual(dialog.card2_title.text(), "Local Copy")

            # Toggle back to RU
            dialog._toggle_language()
            self.assertEqual(i18n.get_current_language(), "ru")
            self.assertIn("RU", dialog.lang_btn.text())
            self.assertEqual(dialog.card2_title.text(), "Локальная копия")
        finally:
            i18n.set_language(orig)
            dialog.close()

    def test_screen_sniper_edge_clamping_and_lost_release(self):
        from PyQt6.QtCore import QEvent, QPointF, QRect
        from PyQt6.QtGui import QMouseEvent
        from capture.sniper import OverlayState

        overlay = ScreenSniperOverlay()
        overlay.resize(800, 600)

        def make_mouse_event(ev_type, pos: QPointF, button, buttons):
            return QMouseEvent(
                ev_type,
                pos,
                pos,
                button,
                buttons,
                Qt.KeyboardModifier.NoModifier,
            )

        try:
            # Drag from (0, 0) past the bottom-right edge (850, 650)
            overlay.mousePressEvent(
                make_mouse_event(
                    QEvent.Type.MouseButtonPress,
                    QPointF(0, 0),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                )
            )
            self.assertEqual(overlay._state, OverlayState.SELECTING)

            overlay.mouseMoveEvent(
                make_mouse_event(
                    QEvent.Type.MouseMove,
                    QPointF(850, 650),
                    Qt.MouseButton.NoButton,
                    Qt.MouseButton.LeftButton,
                )
            )
            self.assertEqual(overlay._current_pos.x(), 799)
            self.assertEqual(overlay._current_pos.y(), 599)

            # Simulate lost mouseReleaseEvent: move without LeftButton held
            overlay.mouseMoveEvent(
                make_mouse_event(
                    QEvent.Type.MouseMove,
                    QPointF(850, 650),
                    Qt.MouseButton.NoButton,
                    Qt.MouseButton.NoButton,
                )
            )
            self.assertEqual(overlay._state, OverlayState.EDITING)
            self.assertEqual(overlay._selected_rect, QRect(0, 0, 800, 600))

            # Clicking right on the bottom-right edge pixel must annotate, not reset selection
            overlay.mousePressEvent(
                make_mouse_event(
                    QEvent.Type.MouseButtonPress,
                    QPointF(799, 599),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                )
            )
            self.assertEqual(overlay._state, OverlayState.EDITING)
            self.assertIsNotNone(overlay._active_annotation)

            overlay.mouseReleaseEvent(
                make_mouse_event(
                    QEvent.Type.MouseButtonRelease,
                    QPointF(750, 550),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                )
            )
            self.assertEqual(overlay._state, OverlayState.EDITING)
            self.assertIsNone(overlay._active_annotation)

            # Dragging from inside into top-left corner (-50, -50) -> clamped to (0, 0)
            overlay._state = OverlayState.READY
            overlay.mousePressEvent(
                make_mouse_event(
                    QEvent.Type.MouseButtonPress,
                    QPointF(500, 400),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                )
            )
            overlay.mouseReleaseEvent(
                make_mouse_event(
                    QEvent.Type.MouseButtonRelease,
                    QPointF(-50, -50),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                )
            )
            self.assertEqual(overlay._state, OverlayState.EDITING)
            self.assertEqual(overlay._selected_rect, QRect(0, 0, 501, 401))
        finally:
            overlay.close()


if __name__ == "__main__":
    unittest.main()
