"""Portable (Qt5 / Qt6) headless test suite for the autoSaver plugin.

Runs against a real QGIS installation with a temporary profile, so the user's
own QGIS settings are never touched.

Usage (Windows, from the repository root):
    "C:\Program Files\QGIS 4.4.0in\python-qgis.bat" tests	est_all.py [locale]

locale defaults to en_US; pass hu_HU to test the Hungarian translation.
Exit code 0 means every check passed.
"""
import os, sys, tempfile, importlib.util
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
LOCALE = sys.argv[1] if len(sys.argv) > 1 else "en_US"

from qgis.PyQt.QtCore import QSettings, QTimer, QEventLoop, QEvent, QPointF, Qt, QT_VERSION_STR
from qgis.PyQt.QtGui import QMouseEvent, QKeyEvent
from qgis.PyQt.QtWidgets import QMainWindow, QApplication
try:
    from qgis.PyQt.QtGui import QAction
except ImportError:
    from qgis.PyQt.QtWidgets import QAction
from qgis.core import (Qgis, QgsApplication, QgsProject, QgsSettings, QgsVectorLayer, QgsFeature,
                       QgsGeometry, QgsPointXY)
from qgis.gui import QgsMessageBar

TMP = tempfile.mkdtemp(prefix="autosaver_all_")
QSettings.setDefaultFormat(QSettings.Format.IniFormat)
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, TMP)
app = QgsApplication([], True, TMP)   # temporary profile, real one untouched
app.initQgis()
gs = QgsSettings()
gs.setValue("locale/overrideFlag", True)
gs.setValue("locale/userLocale", LOCALE)
gs.sync()

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("autosaver_pkg", os.path.join(PLUGIN_DIR, "__init__.py"),
                                              submodule_search_locations=[PLUGIN_DIR])
pkg = importlib.util.module_from_spec(spec)
sys.modules["autosaver_pkg"] = pkg
spec.loader.exec_module(pkg)


class FakeIface:
    def __init__(self):
        self._win = QMainWindow()
        self._bar = QgsMessageBar(self._win)
        self._win.show()
        self.menu, self.toolbar = [], []
        self.qgis_saves = 0
        self._save = QAction(self._win)
        self._save.triggered.connect(self._saveProject)
    def _saveProject(self):
        self.qgis_saves += 1
        QgsProject.instance().write()
    def actionSaveProject(self): return self._save
    def mainWindow(self): return self._win
    def messageBar(self): return self._bar
    def addPluginToMenu(self, m, a): self.menu.append(a)
    def removePluginMenu(self, m, a): self.menu.remove(a)
    def addToolBarIcon(self, a): self.toolbar.append(a)
    def removeToolBarIcon(self, a): self.toolbar.remove(a)
    def addToolBarWidget(self, w):
        a = QAction(self._win); self.toolbar.append(a); return a


def wait(ms):
    loop = QEventLoop(); QTimer.singleShot(ms, loop.quit); loop.exec()


failures = []
def check(cond, name):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        failures.append(name)


print("QGIS %s, Qt %s, locale %s" % (Qgis.QGIS_VERSION, QT_VERSION_STR, LOCALE))
iface = FakeIface()
plugin = pkg.classFactory(iface)
plugin.initGui()
mod = sys.modules["autosaver_pkg.autosave"]
hu = LOCALE.startswith("hu")
check((plugin.translator is not None) == hu, "translator loaded only for Hungarian")
check(plugin.action.text() == ("AutoSaver beállítások…" if hu else "AutoSaver settings…"),
      "menu text in UI language: " + plugin.action.text())

project = QgsProject.instance()
proj_path = os.path.join(TMP, "test.qgz").replace("\\", "/")
bak_path = os.path.join(TMP, "test.bak.qgz").replace("\\", "/")
layer = QgsVectorLayer("Point?crs=EPSG:4326&field=id:integer", "pts", "memory")
project.addMapLayer(layer, False)   # not in the layer tree
project.setFileName(proj_path)
check(project.write() and not project.isDirty(), "initial project write")

plugin.settings.update({"enabled": True, "interval": 15, "alternateBak": True, "leadTimeSec": 1,
                        "postponeMin": 2, "enableInactivity": True, "inactivityInterval": 3,
                        "saveLayerInEditMode": True})
mod.save_settings(plugin.settings)
check(mod.load_settings() == plugin.settings, "settings round-trip")
plugin._applySettings()
check(plugin.cron.isActive() and plugin._filterInstalled and plugin.inactivityTimer.isActive(),
      "timers and activity filter running")

# ---------------- scheduled save in backup mode
check(plugin._autosaveCheck(False, True) is False, "clean project: no prompt")
project.setDirty(True)
check(plugin._autosaveCheck(False, True) is True and plugin._isPromptPending(), "dirty project: prompt shown")
wait(1600)
check(os.path.exists(bak_path), "backup written after countdown")
check(project.fileName() == proj_path and project.isDirty(), "filename restored, project still dirty")
check(plugin._autosaveCheck(False, True) is False, "no repeat backup without changes")
check(plugin.lastAutosaveTime is not None and bak_path in plugin.statusWidget.toolTip(),
      "tooltip shows last autosave")

# ---------------- skip / postpone / cadence
project.setDirty(True)
plugin._autosaveCheck(False, True); plugin._skipThisAutosave()
check(plugin._filterInstalled and plugin.cron.interval() == 15 * 60000, "skip keeps monitoring and cadence")
plugin._autosaveCheck(False, True); plugin._postponeAutosave()
check(plugin.cron.interval() == 2 * 60000, "postpone shortens next interval")
project.setDirty(False); plugin._onCronTimeout()
check(plugin.cron.interval() == 15 * 60000, "postponed timeout restores default cadence")

# coarse timers may report a little more than their interval on Qt 5
for timer in (plugin.cron, plugin.inactivityTimer):
    timer.setTimerType(Qt.TimerType.PreciseTimer)

# ---------------- manual save resets the countdowns (new)
project.setDirty(True)
plugin.cron.start(5000)                      # pretend the fixed save is 5 s away
plugin.inactivityTimer.start()                # full 3 min interval
wait(1500)
inact_before = plugin.inactivityTimer.remainingTime()
plugin._autosaveCheck(False, True)           # and a countdown prompt is showing
check(plugin._isPromptPending(), "prompt pending before manual save")
check(project.write(), "manual save (project.write from outside the plugin)")
check(not plugin._isPromptPending(), "manual save cancels the pending prompt")
check(plugin.cron.remainingTime() > 14 * 60000, "manual save restarts fixed countdown (%d ms)" % plugin.cron.remainingTime())
check(plugin.inactivityTimer.remainingTime() > max(inact_before, 3 * 60000 - 1500), "manual save restarts inactivity countdown (%d -> %d ms)" % (inact_before, plugin.inactivityTimer.remainingTime()))
check(plugin.statusWidget.text().startswith("15:00") or plugin.statusWidget.text().startswith("14:59"),
      "toolbar shows full interval: " + repr(plugin.statusWidget.text()))

# own writes must NOT reset the timers
plugin.cron.start(5000)
project.setDirty(True)
plugin._performAutosaveNow(force_backup=True)
check(plugin.cron.remainingTime() <= 5000, "plugin's own backup write does not reset the timer")
plugin.settings["alternateBak"] = False
project.setDirty(True)
plugin.cron.start(5000)
plugin._performAutosaveNow(force_backup=False)
check(not project.isDirty() and plugin.cron.remainingTime() <= 5000,
      "plugin's own real-file write does not reset the timer")
check(iface.qgis_saves == 1, "real file is written by QGIS's Save action (no false 'changed on disk' warning)")
plugin.settings["alternateBak"] = True
plugin._restartCronDefault()

# ---------------- inactivity end to end (real events, real timer expiry)
os.remove(bak_path)
plugin.inactivityTimer.setInterval(3000)
plugin.inactivityTimer.start()
wait(1500)
before = plugin.inactivityTimer.remainingTime()
move = QMouseEvent(QEvent.Type.MouseMove, QPointF(5, 5), QPointF(5, 5), Qt.MouseButton.NoButton,
                   Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
QApplication.sendEvent(iface.mainWindow(), move)
check(plugin.inactivityTimer.remainingTime() > before + 1000, "mouse move restarts inactivity timer")
wait(1200)
before = plugin.inactivityTimer.remainingTime()
QApplication.sendEvent(iface.mainWindow(),
                       QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier, "a"))
check(plugin.inactivityTimer.remainingTime() > before + 1000, "key press restarts inactivity timer")
project.setDirty(True)
plugin.cron.start(60000)                     # fixed save 60 s away
wait(3600)
check(os.path.exists(bak_path), "inactivity expiry wrote the backup")
cron_left = plugin.cron.remainingTime()
check(cron_left > 14 * 60000, "inactivity save restarts the fixed timer (%d ms left)" % cron_left)
check(plugin._autosaveCheck(False, True) is False,
      "fixed save right after an inactivity backup is skipped when nothing changed")
check(project.isDirty() and project.fileName() == proj_path, "still dirty, filename restored after inactivity save")
lines = plugin.statusWidget.text().split("\n")
check(len(lines) == 2 and lines[1] == "—", "toolbar: two lines, inactivity waiting: " + repr(plugin.statusWidget.text()))
QApplication.sendEvent(iface.mainWindow(), move)
check(plugin.inactivityTimer.isActive(), "activity restarts inactivity timer after save")

# ---------------- layers
layer.startEditing()
f = QgsFeature(layer.fields()); f.setAttribute("id", 1)
f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(1, 2)))
layer.addFeature(f)
check(plugin._modifiedEditableLayers() == [layer], "hidden modified layer detected")
stopped = []
layer.editingStopped.connect(lambda: stopped.append(1))
plugin._performAutosaveNow(force_backup=False)
check(not stopped, "edit mode is not interrupted (the digitizing tool stays active)")
check(layer.isEditable() and not layer.isModified() and layer.featureCount() == 1,
      "layer committed and back in edit mode")
layer.rollBack()

# ---------------- unsaved project
project.setFileName("")
project.setDirty(True)
check(plugin._autosaveCheck(False, True) is False and plugin._warnedNoFileName, "unsaved project: warning, no prompt")
project.setFileName(proj_path)

# ---------------- toolbar widget and dialog
fs = plugin.statusWidget.font().pointSizeF()
check(0 < fs <= 8.0, "small toolbar font: %.2f pt" % fs)
opened = []
real_run = plugin.run
plugin.run = lambda: opened.append(1)
plugin.statusWidget.customContextMenuRequested.emit(plugin.statusWidget.rect().center())
check(opened == [1], "right click opens settings")
plugin.run = real_run
dlg = pkg.autosave_dialog.autoSaverDialog(iface.mainWindow())
dlg.setValues(plugin.settings)
check(dlg.values() == plugin.settings, "dialog values round-trip")
check(dlg.interval.suffix() == (" perc" if hu else " min"), "dialog translated: " + repr(dlg.interval.suffix()))
QTimer.singleShot(200, dlg.reject)
check(not dlg.exec(), "dialog exec()/reject works")

# ---------------- unload
plugin.unload()
check(not plugin._filterInstalled and not plugin.cron.isActive() and iface.menu == [] and iface.toolbar == [],
      "unload cleans up")
project.setDirty(True); project.write()   # must not crash after unload (signal disconnected)
check(True, "manual save after unload is harmless")

print("\nFAILURES:", failures or "none")
app.exitQgis()
sys.exit(1 if failures else 0)
