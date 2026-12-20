"""One tray icon for the desktop window and classroom notifications."""
import threading

from gui.window_frame import icon_path


class Background:
    def __init__(self, owner):
        self.owner = owner
        self.tray = self.menu = self.icon = None
        self.hidden = False

    def _ensure(self):
        if self.tray is not None:
            return
        from System.Drawing import Icon
        from System.Windows.Forms import NotifyIcon, ContextMenuStrip, ToolStripMenuItem
        self.icon = Icon(str(icon_path()))
        self.menu = ContextMenuStrip()
        for label, callback in [('打开工作台', self.restore), ('停止自动答题', self._stop_auto),
                                ('退出工作台', self._exit)]:
            item = ToolStripMenuItem(label)
            item.Click += callback
            self.menu.Items.Add(item)
        self.tray = NotifyIcon()
        self.tray.Icon = self.icon
        self.tray.Text = '雨课堂 · 学习工作台'
        self.tray.ContextMenuStrip = self.menu
        self.tray.DoubleClick += self.restore
        self.tray.BalloonTipClicked += self.restore
        self.tray.Visible = True

    def hide(self):
        def apply():
            if self.owner.closing or self.owner.closed:
                return
            self._ensure()
            self.owner.window.native.Hide()
            self.hidden = True
        self.owner.window_frame._invoke(apply)
        if not self.hidden:
            raise ValueError('无法转入后台，窗口仍保留在桌面。')

    def restore(self, *_):
        from System.Windows.Forms import FormWindowState
        if self.owner.closing or self.owner.closed:
            return
        form = self.owner.window.native
        form.Show()
        if form.WindowState == FormWindowState.Minimized:
            form.WindowState = FormWindowState.Normal
        form.Activate()
        self.hidden = False

    def notify(self, title, sound=False):
        from System.Windows.Forms import ToolTipIcon
        self._ensure()
        self.tray.ShowBalloonTip(6000, '雨课堂 · 课堂提醒', title[:180], ToolTipIcon.Info)
        if sound:
            import winsound
            winsound.MessageBeep()

    def _stop_auto(self, *_):
        self.owner.store.set('live_auto', {})
        self.notify('已停止自动答题')

    def _exit(self, *_):
        # Avoid blocking native form events on teardown or a concurrent snapshot.
        threading.Thread(target=self.owner.close, daemon=True).start()

    def dispose(self):
        def apply():
            if self.tray is not None:
                self.tray.Visible = False
                self.tray.Dispose()
                self.menu.Dispose()
                self.icon.Dispose()
                self.tray = self.menu = self.icon = None
        if self.tray is not None:
            self.owner.window_frame._invoke(apply)
