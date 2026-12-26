"""Move files and folders to the Recycle Bin, and never erase them silently.

The usual ways of "sending to the Recycle Bin" (send2trash included, with or without pywin32) erase
the item for good, without any error, when it does not fit in the bin. Here:
  1. items that the bin cannot hold are refused before anything is touched;
  2. for a case that check cannot see, Windows itself asks the user (FOF_WANTNUKEWARNING);
  3. after the operation, an item that did not reach the bin is reported as an error.
"""
import ctypes
import os
from typing import Optional
import winreg

from core.health import format_bytes

_BITBUCKET_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"
_POLICY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
_DRIVE_FIXED = 3
_FOFX_RECYCLEONDELETE = 0x00080000
_FOFX_ADDUNDORECORD = 0x20000000


class TrashError(OSError):
    """The item was not moved to the Recycle Bin. The message is meant for the user."""


def path_size(path: str) -> int:
    """Logical size of a file, or of everything inside a folder (links are not followed)."""
    if not os.path.isdir(path):
        return os.lstat(path).st_size
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                continue
    return total


def _volume_guid(path: str) -> Optional[str]:
    root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
    buf = ctypes.create_unicode_buffer(64)
    if not ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(root, buf, 64):
        return None
    start = buf.value.find("{")
    return buf.value[start:].rstrip("\\") if start >= 0 else None


def _read_dword(root, key: str, name: str) -> Optional[int]:
    try:
        with winreg.OpenKey(root, key) as k:
            return int(winreg.QueryValueEx(k, name)[0])
    except (OSError, ValueError, TypeError):
        return None


def why_not_recyclable(path: str, size: int) -> Optional[str]:
    """Reason why the Recycle Bin cannot hold this item, or None when nothing speaks against it."""
    drive = os.path.splitdrive(os.path.abspath(path))[0]
    if ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") != _DRIVE_FIXED:
        return f"a unidade {drive} não tem Lixeira"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        if _read_dword(hive, _POLICY_KEY, "NoRecycleFiles"):
            return "a Lixeira está desativada neste Windows"
    guid = _volume_guid(path)
    if guid:
        if _read_dword(winreg.HKEY_CURRENT_USER, f"{_BITBUCKET_KEY}\\{guid}", "NukeOnDelete"):
            return f"a Lixeira da unidade {drive} está configurada para apagar direto"
        limit_mb = _read_dword(winreg.HKEY_CURRENT_USER, f"{_BITBUCKET_KEY}\\{guid}", "MaxCapacity")
        if limit_mb is not None and size >= limit_mb * 1024 * 1024:
            return (
                f"tem {format_bytes(size)} e a Lixeira da unidade {drive} "
                f"guarda no máximo {format_bytes(limit_mb * 1024 * 1024)}"
            )
    return None


def _shell_recycle(path: str) -> bool:
    """Run the Windows delete-to-bin operation. True only when the item really is in the bin."""
    import pythoncom
    from win32com.server.policy import DesignatedWrapPolicy
    from win32com.shell import shell, shellcon

    class _Sink(DesignatedWrapPolicy):
        _com_interfaces_ = [shell.IID_IFileOperationProgressSink]
        _public_methods_ = [
            "StartOperations", "FinishOperations", "PreRenameItem", "PostRenameItem", "PreMoveItem",
            "PostMoveItem", "PreCopyItem", "PostCopyItem", "PreDeleteItem", "PostDeleteItem",
            "PreNewItem", "PostNewItem", "UpdateProgress", "ResetTimer", "PauseTimer", "ResumeTimer",
        ]

        def __init__(self):
            self._wrap_(self)
            self.recycled = False

        def PreDeleteItem(self, flags, item):
            return 0  # required by the shell; S_OK lets the delete go on

        def PostDeleteItem(self, flags, item, hr_delete, newly_created):
            # newly_created is the item inside the bin; it is empty when the item was erased
            if newly_created:
                self.recycled = True

    pythoncom.CoInitialize()
    try:
        op = pythoncom.CoCreateInstance(
            shell.CLSID_FileOperation, None, pythoncom.CLSCTX_ALL, shell.IID_IFileOperation
        )
        op.SetOperationFlags(
            _FOFX_RECYCLEONDELETE | _FOFX_ADDUNDORECORD | shellcon.FOFX_EARLYFAILURE
            | shellcon.FOF_NOCONFIRMATION | shellcon.FOF_NOERRORUI | shellcon.FOF_SILENT
            | shellcon.FOF_WANTNUKEWARNING
        )
        sink = _Sink()
        item = shell.SHCreateItemFromParsingName(path, None, shell.IID_IShellItem)
        op.DeleteItem(item, pythoncom.WrapObject(sink, shell.IID_IFileOperationProgressSink))
        op.PerformOperations()
        return sink.recycled
    except pythoncom.com_error as e:
        raise TrashError(
            f"não foi apagado: está em uso por outro programa ou falta permissão (código {e.hresult & 0xFFFFFFFF:#x})"
        ) from e
    finally:
        pythoncom.CoUninitialize()


def move_to_trash(path: str) -> int:
    """Move one file or folder to the Recycle Bin and return its size. Raises TrashError otherwise."""
    path = os.path.abspath(path)
    size = path_size(path)
    reason = why_not_recyclable(path, size)
    if reason:
        raise TrashError(f"não foi apagado: {reason}")
    try:
        recycled = _shell_recycle(path)
    except ImportError as e:
        raise TrashError("não foi apagado: falta o componente pywin32 para usar a Lixeira") from e
    if os.path.lexists(path):
        raise TrashError("não foi apagado: está em uso ou a operação foi cancelada")
    if not recycled:
        raise TrashError("foi apagado permanentemente: não coube na Lixeira")
    return size
