import ctypes
from ctypes import wintypes
import sys
from subprocess import list2cmdline
from uuid import UUID


APP_ID = "Barracuda09.PyPSADiag.Fluent"
_RELAUNCH_COMMAND = 2
_RELAUNCH_ICON_RESOURCE = 3
_RELAUNCH_DISPLAY_NAME = 4
_WINDOW_APP_ID = 5
_VT_LPWSTR = 31


class _PropertyKey(ctypes.Structure):
    _fields_ = [("format_id", ctypes.c_ubyte * 16), ("property_id", wintypes.DWORD)]


class _StringPropVariant(ctypes.Structure):
    _fields_ = [
        ("value_type", wintypes.WORD),
        ("reserved", wintypes.WORD * 3),
        ("text", wintypes.LPWSTR),
        ("union_padding", ctypes.c_void_p),
    ]


_PROPERTY_FORMAT = (ctypes.c_ubyte * 16).from_buffer_copy(
    UUID("9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3").bytes_le
)
_PROPERTY_STORE_IID = (ctypes.c_ubyte * 16).from_buffer_copy(
    UUID("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99").bytes_le
)
_get_store = ctypes.windll.shell32.SHGetPropertyStoreForWindow
_get_store.argtypes = (wintypes.HWND, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
_get_store.restype = ctypes.c_long

# IUnknown::Release and IPropertyStore::SetValue vtable slots.
_release = ctypes.WINFUNCTYPE(wintypes.ULONG)(2, "Release")
_set_value = ctypes.WINFUNCTYPE(
    ctypes.c_long, ctypes.POINTER(_PropertyKey), ctypes.POINTER(_StringPropVariant)
)(6, "SetValue")


def set_process_app_id():
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)


def _set_window_properties(hwnd, properties):
    store = ctypes.c_void_p()
    if _get_store(hwnd, ctypes.byref(_PROPERTY_STORE_IID), ctypes.byref(store)) < 0:
        return

    try:
        for property_id, text in properties:
            key = _PropertyKey(_PROPERTY_FORMAT, property_id)
            value = _StringPropVariant()
            if text is not None:
                value.value_type = _VT_LPWSTR
                value.text = text
            _set_value(store, ctypes.byref(key), ctypes.byref(value))
    finally:
        _release(store)


def set_source_window_icon(app, window, script_path):
    hwnd = int(window.winId())
    icon_path = script_path.parent / "extras" / "windows" / "icon.ico"
    relaunch_command = list2cmdline([sys.executable, str(script_path), *sys.argv[1:]])
    # Explorer reads the relaunch properties when it receives the window AppUserModelID.
    properties = (
        (_RELAUNCH_COMMAND, relaunch_command),
        (_RELAUNCH_ICON_RESOURCE, f"{icon_path},0"),
        (_RELAUNCH_DISPLAY_NAME, window.windowTitle()),
        (_WINDOW_APP_ID, APP_ID),
    )
    _set_window_properties(hwnd, properties)

    def clear_window_properties():
        _set_window_properties(hwnd, ((key, None) for key, _ in reversed(properties)))

    app.aboutToQuit.connect(clear_window_properties)
