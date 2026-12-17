"""Optional, off-by-default local storage for the DeepSeek API key.

Uses Windows DPAPI (CryptProtectData), so the blob can only be decrypted by
the same Windows user on the same machine. The key never goes into
settings.json, project files or diagnostic packages.
"""
from pathlib import Path
import base64
import ctypes
import json
import os

from core import atomic_write
from paths import data_root

SECRET_FILE = "api_key.dpapi"
DATA_ROOT = data_root()


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.c_void_p)]


_kernel32 = ctypes.windll.kernel32
_kernel32.LocalFree.argtypes = [ctypes.c_void_p]
_kernel32.LocalFree.restype = ctypes.c_void_p


def _blob(data):
    buf = ctypes.create_string_buffer(data)
    return _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.c_void_p))


def _unblob(blob):
    return ctypes.string_at(blob.pbData, blob.cbData)


def _free(blob):
    _kernel32.LocalFree(blob.pbData)


def protect(text_bytes):
    if os.name != "nt":
        raise OSError("仅 Windows 支持记住密钥。")
    data_in = _blob(text_bytes)
    data_out = _DATA_BLOB()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(data_in), None, None, None, None, 1, ctypes.byref(data_out)):
        raise OSError(f"系统加密保存失败（错误码 {ctypes.GetLastError()}）。")
    try:
        return _unblob(data_out)
    finally:
        _free(data_out)


def unprotect(blob):
    data_in = _blob(blob)
    data_out = _DATA_BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(data_in), None, None, None, None, 1, ctypes.byref(data_out)):
        raise OSError(f"系统解密失败（错误码 {ctypes.GetLastError()}）。")
    try:
        return _unblob(data_out).decode("utf-8")
    finally:
        _free(data_out)


_MULTI_PREFIX = '{"__ss_keys__":'


def pack_keys(keys):
    """把多服务商密钥打包成单字符串，仍经由 save_key(value) 落盘。"""
    cleaned = {str(k): str(v).strip() for k, v in (keys or {}).items() if str(v or "").strip()}
    if not cleaned:
        return ""
    if set(cleaned) == {"deepseek"}:
        return cleaned["deepseek"]
    return json.dumps({"__ss_keys__": 2, "keys": cleaned}, ensure_ascii=False)


def _decode_payload(raw_text):
    data = json.loads(raw_text)
    if not isinstance(data, dict):
        return {}
    if isinstance(data.get("keys"), dict):
        out = {str(k): str(v).strip() for k, v in data["keys"].items() if str(v or "").strip()}
        if not out.get("deepseek") and str(data.get("key") or "").strip():
            out["deepseek"] = str(data["key"]).strip()
        return out
    single = str(data.get("key") or "").strip()
    return {"deepseek": single} if single else {}


def save_key(api_key):
    raw = str(api_key or "")
    if raw.startswith(_MULTI_PREFIX):
        keys = _decode_payload(raw)
        payload_obj = {"v": 2, "key": keys.get("deepseek", ""), "keys": keys}
    else:
        single = raw.strip()
        payload_obj = {"v": 1, "key": single}
    payload = json.dumps(payload_obj, ensure_ascii=False).encode("utf-8")
    blob = protect(payload)
    atomic_write(DATA_ROOT / SECRET_FILE, base64.b64encode(blob).decode("ascii"))


def load_keys():
    path = DATA_ROOT / SECRET_FILE
    if not path.is_file():
        return {}
    try:
        payload = unprotect(base64.b64decode(path.read_text("ascii")))
        return _decode_payload(payload)
    except Exception:
        # A stale or unreadable blob simply means "not remembered".
        return {}


def load_key(provider=None):
    keys = load_keys()
    target = (provider or "deepseek").strip().lower() or "deepseek"
    return keys.get(target) or None


def forget_key():
    try:
        (DATA_ROOT / SECRET_FILE).unlink(missing_ok=True)
    except OSError:
        pass
