"""Hermes Mobile — Graficzny kreator instalacji i konfiguracji (Windows GUI).

Czysty Python stdlib (tkinter), gotowy do uruchomienia bezposrednio lub jako pojedynczy plik
HermesMobileSetup.exe zbudowany przez tools/build_setup_exe.py.
Nigdy nie zabija Hermes.exe, nigdy nie nadpisuje desktop-app.json bez zgody i nie modyfikuje state.db/.env/auth.json.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

# Public GitHub Releases APK URL for Step 3 QR installation.
GITHUB_APK_RELEASE_URL = 'https://github.com/Lignari/hermes-mobile/releases/latest/download/Hermes-Mobile-release.apk'
_MAX_DESKTOP_CONFIG_BYTES = 65536
_NO_WINDOW_KW = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' and hasattr(subprocess, 'CREATE_NO_WINDOW') else {}


def _load_i18n_module():
    if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
        base = Path(sys._MEIPASS)
        path = base / 'wizard_i18n.py'
    else:
        base = Path(__file__).resolve().parent
        path = base / 'wizard_i18n.py'
    if _is_reparse_or_symlink(base) or _is_reparse_or_symlink(path) or not path.is_file():
        raise FileNotFoundError(f'Missing valid wizard_i18n.py: {path}')
    existing = sys.modules.get('hermes_wizard_i18n')
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location('hermes_wizard_i18n', path)
    if spec is None or spec.loader is None:
        raise ImportError(f'Could not load wizard_i18n.py: {path}')
    mod = importlib.util.module_from_spec(spec)
    sys.modules['hermes_wizard_i18n'] = mod
    spec.loader.exec_module(mod)
    return mod


def _has_reparse_in_chain(root: Path, target: Path) -> bool:
    cur = target
    root_norm = os.path.normcase(os.path.abspath(str(root)))
    while True:
        if _is_reparse_or_symlink(cur):
            return True
        if os.path.normcase(os.path.abspath(str(cur))) == root_norm:
            return False
        parent = cur.parent
        if parent == cur:
            return False
        cur = parent


def _load_safe_desktop_config(project_root: Path, setup_mod=None) -> tuple[Path, dict | None]:
    """Validate desktop-app.json + ancestor chain + opened handle identity and read once (bounded)."""
    import stat as _stat

    cfg_path = project_root / 'desktop' / 'desktop-app.json'
    if _is_reparse_or_symlink(cfg_path) or _has_reparse_in_chain(project_root, cfg_path):
        raise ValueError(_tr('err.unsafe_desktop_config_link'))
    if setup_mod is not None and hasattr(setup_mod, '_has_reparse_between'):
        if setup_mod._has_reparse_between(project_root, cfg_path):
            raise ValueError(_tr('err.unsafe_desktop_config_link'))
    try:
        pre_st = cfg_path.lstat()
    except FileNotFoundError:
        return cfg_path, None
    if (
        _stat.S_ISLNK(pre_st.st_mode)
        or bool(getattr(pre_st, 'st_file_attributes', 0) & 0x400)
        or not _stat.S_ISREG(pre_st.st_mode)
        or pre_st.st_nlink != 1
    ):
        raise ValueError(_tr('err.unsafe_desktop_config_special'))
    with cfg_path.open('rb') as fh:
        f_st = os.fstat(fh.fileno())
        if (
            not _stat.S_ISREG(f_st.st_mode)
            or f_st.st_nlink != 1
            or (f_st.st_dev, f_st.st_ino) != (pre_st.st_dev, pre_st.st_ino)
            or f_st.st_size > _MAX_DESKTOP_CONFIG_BYTES
        ):
            raise ValueError(_tr('err.unsafe_desktop_config_changed'))
        raw_bytes = fh.read(_MAX_DESKTOP_CONFIG_BYTES + 1)
    if len(raw_bytes) > _MAX_DESKTOP_CONFIG_BYTES:
        raise ValueError(_tr('err.desktop_config_too_large'))
    parsed = json.loads(raw_bytes.decode('utf-8'))
    if not isinstance(parsed, dict):
        raise ValueError(_tr('err.desktop_config_not_object'))
    return cfg_path, parsed


def resolve_github_apk_url(project_root: Path | None) -> str:
    """Return configured public HTTPS GitHub Releases APK URL (or empty string before public release)."""
    candidate = ''
    if project_root is not None:
        try:
            _cfg_path, raw = _load_safe_desktop_config(project_root)
            if isinstance(raw, dict) and isinstance(raw.get('apk_release_url'), str):
                candidate = raw['apk_release_url'].strip()
        except (OSError, ValueError):
            pass
    candidate = candidate or GITHUB_APK_RELEASE_URL.strip()
    if candidate and len(candidate) <= 512:
        import urllib.parse as _urlparse
        try:
            parsed = _urlparse.urlsplit(candidate)
            port_ok = parsed.port in (None, 443)
        except ValueError:
            return ''
        if (
            parsed.scheme == 'https'
            and (parsed.hostname or '').lower() == 'github.com'
            and port_ok
            and parsed.username is None
            and parsed.password is None
            and parsed.path.lower().endswith('.apk')
        ):
            return candidate
    return ''


def _is_reparse_or_symlink(path: Path) -> bool:
    import stat as _stat
    try:
        st = path.lstat()
    except OSError:
        return False
    return _stat.S_ISLNK(st.st_mode) or bool(getattr(st, 'st_file_attributes', 0) & 0x400)


_i18n = _load_i18n_module()
SUPPORTED_LANGUAGES = _i18n.SUPPORTED_LANGUAGES
LANGUAGE_LABELS = _i18n.LANGUAGE_LABELS
LANGUAGE_NAMES = _i18n.LANGUAGE_NAMES
get_language = _i18n.get_language
set_language = _i18n.set_language
_tr = _i18n.tr


_PROJECT_FILES = (
    'tools/hermes_mobile_setup.py', 'tools/desktop_port_server.py', 'tools/Start-HermesBridge.ps1',
    'bridge/pyproject.toml', 'bridge/requirements-runtime.lock',
    'bridge/src/hermes_mobile_bridge/installation_options.py',
)


def validate_project_root(base: Path) -> Path:
    """Validate exactly this directory, without falling back to another installation."""
    missing = [name for name in _PROJECT_FILES
               if _has_reparse_in_chain(base, base / name) or not (base / name).is_file()]
    if missing:
        raise ValueError(_tr('err.missing_project_files', missing=', '.join(missing)))
    return base


def find_project_root(start: Path | None = None) -> Path | None:
    """Locate Hermes Mobile repository root whether running as .py or frozen .exe."""
    candidates: list[Path] = []
    if start is not None:
        candidates.append(Path(start))
    if getattr(sys, 'frozen', False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.extend([exe_dir, *exe_dir.parents])
    else:
        here = Path(__file__).resolve().parent
        candidates.extend([here, *here.parents])
    cwd = Path.cwd()
    candidates.extend([cwd, *cwd.parents])

    seen: set[Path] = set()
    for raw_base in candidates:
        if _is_reparse_or_symlink(raw_base):
            continue
        try:
            base = raw_base.resolve()
        except OSError:
            continue
        if base in seen:
            continue
        seen.add(base)
        try:
            return validate_project_root(base)
        except (ValueError, OSError):
            continue
    return None


def format_doctor_summary(doc: dict) -> list[tuple[str, str, str]]:
    """Return list of (level, label, detail) tuples for GUI status cards."""
    rows: list[tuple[str, str, str]] = []
    prev = doc.get('previous_installation')
    if isinstance(prev, dict) and prev.get('project_root'):
        prev_ver = str(prev.get('version') or _tr('common.unknown'))
        new_ver = str(doc.get('bridge_version') or _tr('common.unknown'))
        lvl = 'warn' if (prev.get('running_pids') or not doc.get('desktop_app_config_valid')) else 'ok'
        rows.append((
            lvl,
            _tr('doc.upgrade_label'),
            _tr('doc.upgrade_detected', prev_ver=prev_ver, new_ver=new_ver, prev_dir=prev['project_root']),
        ))
    rows.append(('ok' if doc.get('python_ok') else 'err', 'Python 3.13', str(doc.get('python_version') or '?')))
    missing_imports = doc.get('bridge_venv_missing_imports') or []
    if doc.get('bridge_venv_ready'):
        venv_detail = _tr('doc.venv_ready')
    elif missing_imports:
        preview = ', '.join(str(m) for m in missing_imports[:4])
        venv_detail = _tr('doc.venv_incomplete', preview=preview)
    elif not doc.get('python_ok'):
        venv_detail = _tr('doc.venv_need_py')
    else:
        venv_detail = _tr('doc.venv_need_create')
    rows.append((
        'ok' if doc.get('bridge_venv_ready') else 'warn',
        _tr('doc.venv_label'),
        venv_detail,
    ))
    rows.append((
        'ok' if doc.get('hermes_dir_exists') else 'warn',
        'Hermes Desktop',
        str(doc.get('hermes_dir') or _tr('doc.hermes_not_found')),
    ))
    ts = doc.get('tailscale_detected') or {}
    if ts.get('hostname') and ts.get('bind'):
        rows.append(('ok', 'Tailscale', f"{ts['hostname']} ({ts['bind']})"))
    elif doc.get('tailscale_cli_found'):
        rows.append(('warn', 'Tailscale', _tr('doc.ts_installed')))
    else:
        rows.append(('err', 'Tailscale', _tr('doc.ts_missing')))
    rows.append((
        'ok' if doc.get('desktop_app_config_valid') else 'warn',
        _tr('doc.cfg_label'),
        _tr('doc.cfg_ready', pin=doc.get('tls_spki_pin') or _tr('common.none'))
        if doc.get('desktop_app_config_valid')
        else _tr('doc.cfg_needed', err=doc.get('desktop_app_config_error') or _tr('common.none')),
    ))
    acl = doc.get('private_dir_acl') or {}
    rows.append((
        'ok' if acl.get('restricted', False) else 'warn',
        _tr('doc.acl_label'),
        _tr('doc.acl_locked') if acl.get('restricted', False) else _tr('doc.acl_needed'),
    ))
    backend_mode = str(doc.get('backend_mode') or 'stock')
    if backend_mode == 'stock':
        probe = doc.get('stock_gateway_probe') or {}
        if probe.get('reachable'):
            if 'profiles' in probe and isinstance(probe.get('profiles'), int):
                detail_stock = _tr('doc.stock_connected_profiles', profiles=probe['profiles'])
            else:
                detail_stock = _tr('doc.stock_pipe_detected')
            rows.append(('ok', _tr('doc.stock_label'), detail_stock))
        else:
            rows.append(('ok' if doc.get('hermes_dir_exists') else 'warn', _tr('doc.stock_label'), _tr('doc.stock_zero_patch')))
    else:
        if doc.get('installed_plugin_present'):
            plug_detail = _tr('doc.legacy_installed')
        elif doc.get('desktop_plugin_source_present'):
            plug_detail = _tr('doc.legacy_to_install')
        else:
            plug_detail = _tr('doc.legacy_missing_src')
        rows.append((
            'ok' if doc.get('installed_plugin_present') else 'warn',
            _tr('doc.legacy_label'),
            plug_detail,
        ))
    rows.append(('ok', _tr('doc.push_label'), _tr('doc.push_detail')))
    return rows


def reset_wizard_repo_form_vars(form_vars: dict) -> None:
    """Reset Step 2 form fields to safe defaults when switching project directory (R15-40)."""
    defaults = {
        'host': '',
        'bind': '',
        'hermes': '',
        'force_cfg': False,
        'create_venv': True,
        'lock_acl': True,
        'gen_tls': False,
        'autostart': True,
        'start_after_install': True,
        'install_plugin': False,
        'migrate_prev': False,
    }
    for key, val in defaults.items():
        var = form_vars.get(key)
        if var is not None and hasattr(var, 'set'):
            var.set(val)


def format_missing_apk_instructions(ota_dir: Path) -> str:
    return _tr('s3.missing_apk', ota_dir=ota_dir)


def format_install_completion_message(*, autostart_failed: bool, bridge_start_failed: bool | None) -> str:
    """None means that the user skipped the start and it has not been verified."""
    if bridge_start_failed is None:
        msg = _tr('s2.done_skipped')
        if autostart_failed:
            msg += _tr('s2.done_skipped_auto_fail')
        return msg
    if autostart_failed and bridge_start_failed:
        return _tr('s2.done_both_fail')
    if bridge_start_failed:
        return _tr('s2.done_bridge_fail')
    if autostart_failed:
        return _tr('s2.done_auto_fail')
    return _tr('s2.done_ok')


def is_bridge_autostart_registered(startup_dir: Path | None = None) -> bool:
    """Check whether HermesMobileBridge.lnk exists as a regular non-reparse file in Startup (R15-47)."""
    target_dir = startup_dir
    if target_dir is None:
        if os.name == 'nt':
            try:
                import ctypes
                buf = ctypes.create_unicode_buffer(260)
                if ctypes.windll.shell32.SHGetFolderPathW(None, 7, None, 0, buf) == 0 and buf.value:
                    target_dir = Path(buf.value)
            except Exception:
                target_dir = None
        if target_dir is None:
            appdata = os.environ.get('APPDATA') or ''
            if appdata:
                target_dir = Path(appdata) / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs' / 'Startup'
    if target_dir is None:
        return False
    lnk = target_dir / 'HermesMobileBridge.lnk'
    try:
        st = lnk.lstat()
        import stat as _stat
        if not _stat.S_ISREG(st.st_mode) or bool(getattr(st, 'st_file_attributes', 0) & 0x400):
            return False
        return True
    except OSError:
        return False


def build_done_summary(
    doc: dict,
    approved_devices: int,
    *,
    autostart_registered: bool,
    autostart_failed: bool = False,
) -> tuple[list[tuple[str, str, str]], bool]:
    """Build Step 5 honest checklist items (label, status_text, level: ok|warn|err) and all_ok flag (R15-47)."""
    acl_ok = bool((doc.get('private_dir_acl') or {}).get('restricted', False))
    if autostart_failed:
        auto_row = (_tr('s5.auto_label'), _tr('s5.auto_failed'), 'err')
    elif autostart_registered:
        auto_row = (_tr('s5.auto_label'), _tr('s5.auto_ok'), 'ok')
    else:
        auto_row = (_tr('s5.auto_label'), _tr('s5.auto_skipped'), 'warn')
    bridge_state = doc.get('bridge_state')
    if bridge_state == 'connected':
        bridge_row = (_tr('s5.bridge_label'), _tr('s5.bridge_ready'), 'ok')
    elif bridge_state == 'waiting_for_hermes':
        bridge_row = (_tr('s5.bridge_label'), _tr('s5.bridge_waiting'), 'warn')
    elif doc.get('configuration_ready'):
        bridge_row = (_tr('s5.bridge_label'), _tr('s5.bridge_offline'), 'err')
    else:
        bridge_row = (_tr('s5.bridge_label'), _tr('s5.bridge_incomplete'), 'err')
    items = [
        (_tr('s5.venv_label'), _tr('s5.status_done') if doc.get('bridge_venv_ready') else _tr('s5.status_action'), 'ok' if doc.get('bridge_venv_ready') else 'err'),
        (_tr('s5.cfg_label'), _tr('s5.status_done') if doc.get('desktop_app_config_valid') else _tr('s5.status_action'), 'ok' if doc.get('desktop_app_config_valid') else 'err'),
        (_tr('s5.acl_label'), _tr('s5.status_done') if acl_ok else _tr('s5.status_action'), 'ok' if acl_ok else 'warn'),
        bridge_row,
        auto_row,
        (_tr('s5.devices_label'), _tr('s5.devices_done', count=approved_devices) if approved_devices > 0 else _tr('s5.devices_skipped'), 'ok' if approved_devices > 0 else 'warn'),
    ]
    all_required_ok = bool(
        doc.get('bridge_venv_ready')
        and doc.get('desktop_app_config_valid')
        and acl_ok
        and approved_devices > 0
        and doc.get('bridge_state') == 'connected'
        and not autostart_failed
    )
    return items, all_required_ok


def _is_matching_bridge_process_alive(pid: int, started_at_utc, expected_py_paths: set[str]) -> bool:
    """Read-only check confirming pid is alive, matches Bridge venv python, and was not recycled (R15-39)."""
    if type(pid) is not int or pid <= 0:
        return False
    if os.name != 'nt':
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        import ctypes
        from ctypes import wintypes
        from datetime import datetime, timezone

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = wintypes.DWORD(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) or exit_code.value != STILL_ACTIVE:
                return False
            c_time = wintypes.FILETIME()
            e_time = wintypes.FILETIME()
            k_time = wintypes.FILETIME()
            u_time = wintypes.FILETIME()
            if not kernel32.GetProcessTimes(
                handle,
                ctypes.byref(c_time),
                ctypes.byref(e_time),
                ctypes.byref(k_time),
                ctypes.byref(u_time),
            ):
                return False
            ft_val = (c_time.dwHighDateTime << 32) | c_time.dwLowDateTime
            # FILETIME epoch is 1601-01-01; Unix epoch offset is 11644473600 seconds.
            proc_created_ts = (ft_val / 10_000_000.0) - 11644473600.0
            proc_created_utc = datetime.fromtimestamp(proc_created_ts, tz=timezone.utc)
            if (proc_created_utc - started_at_utc).total_seconds() > 10.0:
                return False
            size = wintypes.DWORD(4096)
            buf = ctypes.create_unicode_buffer(size.value)
            if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return False
            actual_norm = os.path.normcase(os.path.normpath(buf.value))
            if expected_py_paths and actual_norm not in expected_py_paths:
                return False
            return True
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


def _venv_base_python_paths(root: Path, setup_mod) -> set[str]:
    """Return normalized python/pythonw.exe paths declared in bridge/.venv/pyvenv.cfg.

    On Windows, both `uv` and `python -m venv` launch a trampoline stub in `.venv/Scripts/pythonw.exe`
    that spawns the real base interpreter from `pyvenv.cfg` (`home` / `executable`).
    """
    paths: set[str] = set()
    pyvenv_cfg = root / 'bridge' / '.venv' / 'pyvenv.cfg'
    try:
        if setup_mod._has_reparse_between(root, pyvenv_cfg) or not pyvenv_cfg.is_file():
            return paths
        import stat as _stat
        st = pyvenv_cfg.lstat()
        if not _stat.S_ISREG(st.st_mode) or st.st_size > 8192:
            return paths
        raw_text = pyvenv_cfg.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return paths

    def _add_exe_pair(base_dir: Path, exe_candidate: Path | None = None) -> None:
        cands: list[Path] = [base_dir / 'python.exe', base_dir / 'pythonw.exe']
        if exe_candidate is not None:
            cands.extend([exe_candidate, exe_candidate.with_name('python.exe'), exe_candidate.with_name('pythonw.exe')])
        for c in cands:
            paths.add(os.path.normcase(os.path.normpath(str(c))))
            try:
                paths.add(os.path.normcase(os.path.normpath(str(c.resolve()))))
            except OSError:
                pass

    for line in raw_text.splitlines():
        if '=' not in line:
            continue
        k, v = line.split('=', 1)
        key = k.strip().lower()
        if key not in ('home', 'executable'):
            continue
        val = v.strip().strip('"').strip("'")
        if not val or setup_mod._is_unc_or_device(val):
            continue
        p = Path(val)
        if not p.is_absolute():
            continue
        if any(setup_mod._is_reparse_or_link(cur) for cur in (*reversed(p.parents), p)):
            continue
        if key == 'home':
            _add_exe_pair(p)
        else:
            _add_exe_pair(p.parent, p)
    return paths


def verify_bridge_started(
    root: Path,
    setup_mod,
    *,
    probe_fn=None,
    pid_check_fn=None,
    now_utc=None,
) -> tuple[bool, str]:
    """Verify Bridge actually started (strict HTTPS health or live matching PID in waiting status.json) (R15-38/39)."""
    from datetime import datetime, timezone

    probe_call = probe_fn or setup_mod._probe_bridge_health
    pid_check = pid_check_fn or _is_matching_bridge_process_alive
    cur_utc = now_utc or datetime.now(timezone.utc)

    cfg_info = setup_mod._inspect_desktop_app_config(root, setup_mod._resolve_bridge_python(root))
    cfg_raw = cfg_info.get('config') if cfg_info.get('valid') else None
    if not isinstance(cfg_raw, dict):
        return False, _tr('vb.no_cfg')

    host = str(cfg_raw.get('hostname') or '').strip()
    port = cfg_raw.get('port')
    if not host or type(port) is not int:
        return False, _tr('vb.bad_host_port')

    probe = probe_call(f'https://{host}:{port}/mobile/v1/health')
    running_https = (
        probe.get('reachable') is True
        and not probe.get('error')
        and probe.get('status') == 200
        and probe.get('bridge') == 'running'
    )
    if probe.get('error') == 'HTTPError':
        return False, _tr('vb.http_err', status=probe.get('status') or '?')
    if probe.get('error') == 'UNEXPECTED_RESPONSE':
        return False, _tr('vb.unexpected_resp')

    status_path = root / '.private' / 'bridge' / 'status.json'
    if not status_path.is_file() or setup_mod._has_reparse_between(root, status_path):
        return False, _tr('vb.no_status')
    try:
        if status_path.lstat().st_size > 65536:
            return False, _tr('vb.corrupt_status')
        st = json.loads(status_path.read_text(encoding='utf-8'))
    except Exception:
        return False, _tr('vb.unreadable_status')
    if not isinstance(st, dict):
        return False, _tr('vb.invalid_status')

    state = str(st.get('bridge') or '')
    if state == 'error':
        return False, _tr('vb.start_error', err_type=st.get('error_type') or 'Error')
    if state in ('running', 'listening') and not running_https:
        return False, _tr('vb.https_unreachable')
    if state not in ('running', 'listening', 'waiting_for_hermes', 'waiting_for_tailnet'):
        return False, _tr('vb.no_status')

    # A healthy listener on the same port may still be following the previous Hermes home.
    if (type(st.get('port')) is not int or st['port'] != port
            or st.get('bind') != cfg_raw.get('bind')
            or os.path.normcase(str(st.get('expected_profile_id') or ''))
            != os.path.normcase(str(cfg_raw.get('expected_profile_id') or ''))):
        return False, _tr('vb.other_profile')

    started_raw = st.get('started_at')
    if not isinstance(started_raw, str) or not started_raw.strip():
        return False, _tr('vb.no_timestamp')
    try:
        started_dt = datetime.fromisoformat(started_raw.replace('Z', '+00:00'))
        if started_dt.tzinfo is None:
            return False, _tr('vb.no_tz')
        started_utc = started_dt.astimezone(timezone.utc)
    except ValueError:
        return False, _tr('vb.bad_timestamp')
    if (started_utc - cur_utc).total_seconds() > 60.0:
        return False, _tr('vb.future_timestamp')

    pid = st.get('pid')
    if type(pid) is not int or pid <= 0:
        return False, _tr('vb.bad_pid')

    expected_py_paths: set[str] = set()
    py_cfg = str(cfg_raw.get('python_executable') or '').strip()
    if py_cfg:
        p_cfg = Path(py_cfg)
        expected_py_paths.add(os.path.normcase(os.path.normpath(str(p_cfg))))
        expected_py_paths.add(os.path.normcase(os.path.normpath(str(p_cfg.with_name('pythonw.exe')))))
    venv_scripts = root / 'bridge' / '.venv' / 'Scripts'
    expected_py_paths.add(os.path.normcase(os.path.normpath(str(venv_scripts / 'python.exe'))))
    expected_py_paths.add(os.path.normcase(os.path.normpath(str(venv_scripts / 'pythonw.exe'))))
    expected_py_paths.update(_venv_base_python_paths(root, setup_mod))

    if not pid_check(pid, started_utc, expected_py_paths):
        return False, _tr('vb.pid_dead')

    if state in ('running', 'listening'):
        return True, _tr('vb.ok_running')
    if state == 'waiting_for_hermes':
        return True, _tr('vb.ok_wait_hermes')
    return True, _tr('vb.ok_wait_ts')


def format_bridge_health_status(cfg_raw: dict | None, probe_fn) -> tuple[str, str]:
    """Probe Bridge /mobile/v1/health from parsed config and return (status_text, level: ok|warn|err)."""
    if not isinstance(cfg_raw, dict):
        return (_tr('bh.no_cfg'), 'warn')
    try:
        host = str(cfg_raw.get('hostname') or '').strip()
        port = int(cfg_raw.get('port') or 8443)
        if not host:
            return (_tr('bh.no_host'), 'warn')
        probe = probe_fn(f'https://{host}:{port}/mobile/v1/health')
        if probe.get('reachable') and probe.get('configured') and probe.get('connected'):
            return (_tr('bh.ok'), 'ok')
        if probe.get('error') == 'HTTPError':
            http_code = probe.get('status') or '?'
            return (_tr('bh.http', code=http_code), 'warn')
        if probe.get('reachable'):
            return (_tr('bh.waiting'), 'warn')
        err = str(probe.get('error') or '')
        if err in ('SSLError', 'SSLCertVerificationError', 'gaierror'):
            return (_tr('bh.tls_err', err=err), 'err')
        if err == 'ConnectionRefusedError':
            return (_tr('bh.conn_refused'), 'warn')
        if err in ('TimeoutError', 'ConnectionResetError'):
            return (_tr('bh.timeout', err=err), 'warn')
        return (_tr('bh.generic_err', err=err or _tr('common.unknown_error')), 'err')
    except Exception as exc:
        return (_tr('bh.read_err', err=type(exc).__name__), 'err')


def build_qr_matrix(data: str) -> list[list[bool]] | None:
    """Return QR module matrix (True = dark) or None when the optional 'segno' package is unavailable."""
    try:
        import segno  # type: ignore
    except Exception:
        return None
    try:
        qr = segno.make(data, error='m', micro=False)
        return [[bool(cell) for cell in row] for row in qr.matrix]
    except Exception:
        return None


def _load_setup_module(project_root: Path | None = None):
    _ = project_root
    if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
        path = Path(sys._MEIPASS) / 'hermes_mobile_setup.py'
    else:
        path = Path(__file__).resolve().parent / 'hermes_mobile_setup.py'
    try:
        st = path.lstat()
        import stat as _stat
        if _stat.S_ISLNK(st.st_mode) or bool(getattr(st, 'st_file_attributes', 0) & 0x400):
            raise ValueError(f'Rejected symlink/reparse point for setup module: {path}')
    except OSError as exc:
        raise FileNotFoundError(f'hermes_mobile_setup.py module not found: {path}') from exc
    if path.is_file():
        spec = importlib.util.spec_from_file_location('hermes_mobile_setup_gui', path)
        if spec and spec.loader:
            mod = importlib.util.module_from_spec(spec)
            sys.modules['hermes_mobile_setup_gui'] = mod
            spec.loader.exec_module(mod)
            return mod
    raise FileNotFoundError('tools/hermes_mobile_setup.py module not found')


def apk_output_directory(project_root: Path) -> Path:
    return project_root / 'android' / 'app' / 'build' / 'outputs' / 'apk'


def _wizard_app_class():
    # Keep Tk optional for command-line diagnostics and headless tests.
    import tkinter as tk
    from tkinter import filedialog, messagebox, scrolledtext

    BG = '#121212'
    CARD = '#1B1E24'
    FG = '#F1F5F9'
    MUTED = '#94A3B8'
    ACCENT = '#1F8BFF'
    OK = '#22C55E'
    WARN = '#F59E0B'
    ERR = '#EF4444'

    class WizardApp:
        def __init__(self, root: tk.Tk, *, initial_step: int = 0, auto_generate_pair: bool = False, lang: str | None = None):
            self.root = root
            self.project_root: Path | None = find_project_root()
            chosen_lang = set_language(lang) if lang else set_language(_i18n.load_saved_language(self.project_root))
            self.setup_mod = _load_setup_module(self.project_root)
            if hasattr(self.setup_mod, 'set_language'):
                self.setup_mod.set_language(chosen_lang)

            self.root.title(_tr('win.title'))
            self.root.geometry('880x700')
            self.root.minsize(780, 620)
            self.root.configure(bg=BG)

            self.step = 0
            self.repair_return = 0
            self.repair_audit: dict = {}
            self.last_doctor: dict = {}
            self.last_pair: dict = {}
            self.last_apk_url: str = ''
            self.busy = False
            self._bridge_starting = False
            self._repo_gen = 0
            self._doctor_gen = 0
            self._edited_install_options: set[str] = set()
            self._repair_gen = 0
            self._step_gen = 0
            self._apk_qr_gen = 0
            self._pair_qr_gen = 0
            self._pair_expires_at = 0.0
            self._done_check_gen = 0
            self._approval_dialog_open = False
            self._seen_pending_ids: set[str] = set()
            self._poll_after_id: str | None = None
            self._autostart_failed = False

            # Form vars
            self.var_repo = tk.StringVar(value=str(self.project_root or ''))
            self.var_host = tk.StringVar(value='')
            self.var_bind = tk.StringVar(value='')
            self.var_hermes = tk.StringVar(value='')
            self.var_create_venv = tk.BooleanVar(value=True)
            self.var_lock_acl = tk.BooleanVar(value=True)
            self.var_gen_tls = tk.BooleanVar(value=False)
            self.var_force_cfg = tk.BooleanVar(value=False)
            self.var_autostart = tk.BooleanVar(value=True)
            self.var_start_after_install = tk.BooleanVar(value=True)
            self.var_install_plugin = tk.BooleanVar(value=False)
            self.var_migrate_prev = tk.BooleanVar(value=False)

            self._build_chrome()
            target = initial_step if 0 <= initial_step <= 5 else 0
            self._show_step(target)
            if target == 0:
                self._run_doctor_async()
            elif target == 3 and auto_generate_pair:
                self.root.after(150, lambda: self._generate_pair_async() if self.step == 3 else None)

        def _build_chrome(self):
            top = tk.Frame(self.root, bg=CARD, padx=18, pady=12)
            top.pack(fill='x')

            row1 = tk.Frame(top, bg=CARD)
            row1.pack(fill='x')
            self.lbl_header = tk.Label(
                row1, text=_tr('chrome.header'), fg=FG, bg=CARD,
                font=('Segoe UI', 15, 'bold'),
            )
            self.lbl_header.pack(side='left', anchor='w')

            lang_bar = tk.Frame(row1, bg=CARD)
            lang_bar.pack(side='right')
            self.lbl_lang = tk.Label(lang_bar, text=_tr('chrome.lang_label'), fg=MUTED, bg=CARD, font=('Segoe UI', 8))
            self.lbl_lang.pack(side='left', padx=(0, 6))
            self.lang_buttons: dict[str, tk.Button] = {}
            active_lang = get_language()
            for code in SUPPORTED_LANGUAGES:
                is_active = code == active_lang
                btn = tk.Button(
                    lang_bar,
                    text=LANGUAGE_LABELS[code],
                    command=lambda c=code: self._set_language(c),
                    bg=ACCENT if is_active else '#2A2F3A',
                    fg='#FFFFFF' if is_active else FG,
                    relief='flat',
                    padx=7,
                    pady=2,
                    font=('Segoe UI', 8, 'bold'),
                )
                btn.pack(side='left', padx=2)
                self.lang_buttons[code] = btn

            row2 = tk.Frame(top, bg=CARD)
            row2.pack(fill='x', pady=(6, 0))
            self.lbl_subtitle = tk.Label(row2, text='', fg=MUTED, bg=CARD, font=('Segoe UI', 10))
            self.lbl_subtitle.pack(side='left', anchor='w')
            self.btn_repair = tk.Button(
                row2, text='🔧 ' + _tr('chrome.btn_repair'), command=self._open_repair,
                bg='#2A2F3A', fg=FG, relief='flat', padx=12, pady=5, font=('Segoe UI', 9, 'bold'),
            )
            self.btn_repair.pack(side='right')
            self.btn_pair = tk.Button(
                row2, text='📱 ' + _tr('chrome.btn_pair'), command=self._open_pair_step,
                bg=ACCENT, fg='#FFFFFF', relief='flat', padx=12, pady=5, font=('Segoe UI', 9, 'bold'),
            )
            self.btn_pair.pack(side='right', padx=(0, 8))

            self.content = tk.Frame(self.root, bg=BG, padx=18, pady=12)
            self.content.pack(fill='both', expand=True)

            log_frame = tk.Frame(self.root, bg=BG, padx=18)
            log_frame.pack(fill='x')
            self.lbl_log = tk.Label(log_frame, text=_tr('chrome.log_label'), fg=MUTED, bg=BG, font=('Segoe UI', 9))
            self.lbl_log.pack(anchor='w')
            self.log_box = scrolledtext.ScrolledText(
                log_frame, height=6, bg='#0B0D10', fg='#CBD5E1', insertbackground=FG,
                font=('Consolas', 9), relief='flat', state='disabled',
            )
            self.log_box.pack(fill='x', pady=(2, 8))

            nav = tk.Frame(self.root, bg=CARD, padx=18, pady=10)
            nav.pack(fill='x', side='bottom')
            self.btn_back = tk.Button(
                nav, text=_tr('chrome.btn_back'), command=self._prev_step,
                bg='#2A2F3A', fg=FG, relief='flat', padx=14, pady=6, font=('Segoe UI', 10),
            )
            self.btn_back.pack(side='left')
            self.btn_next = tk.Button(
                nav, text=_tr('chrome.btn_next'), command=self._next_step,
                bg=ACCENT, fg='#FFFFFF', relief='flat', padx=16, pady=6, font=('Segoe UI', 10, 'bold'),
            )
            self.btn_next.pack(side='right')

        def _set_language(self, lang: str):
            if self.busy:
                return
            code = set_language(lang)
            if hasattr(self.setup_mod, 'set_language'):
                self.setup_mod.set_language(code)
            _i18n.save_language(self.project_root, code)
            try:
                self.root.title(_tr('win.title'))
                if hasattr(self, 'lbl_header') and self.lbl_header.winfo_exists():
                    self.lbl_header.configure(text=_tr('chrome.header'))
                if hasattr(self, 'lbl_lang') and self.lbl_lang.winfo_exists():
                    self.lbl_lang.configure(text=_tr('chrome.lang_label'))
                if hasattr(self, 'btn_repair') and self.btn_repair.winfo_exists():
                    self.btn_repair.configure(text='🔧 ' + _tr('chrome.btn_repair'))
                if hasattr(self, 'btn_pair') and self.btn_pair.winfo_exists():
                    self.btn_pair.configure(text='📱 ' + _tr('chrome.btn_pair'))
                if hasattr(self, 'lbl_log') and self.lbl_log.winfo_exists():
                    self.lbl_log.configure(text=_tr('chrome.log_label'))
                if hasattr(self, 'btn_back') and self.btn_back.winfo_exists():
                    self.btn_back.configure(text=_tr('chrome.btn_back'))
                for c, btn in getattr(self, 'lang_buttons', {}).items():
                    if btn.winfo_exists():
                        active = c == code
                        btn.configure(bg=ACCENT if active else '#2A2F3A', fg='#FFFFFF' if active else FG)
            except Exception:
                pass
            if self.step == 5:
                self.repair_audit = {}
            self._show_step(self.step)

        def _ui_call(self, fn):
            try:
                if self.root.winfo_exists():
                    self.root.after(0, fn)
            except Exception:
                pass

        def log(self, msg: str):
            def _append():
                try:
                    if not self.log_box.winfo_exists():
                        return
                    self.log_box.configure(state='normal')
                    self.log_box.insert('end', msg.rstrip() + '\n')
                    self.log_box.see('end')
                    self.log_box.configure(state='disabled')
                except Exception:
                    pass
            self._ui_call(_append)

        def _clear_content(self):
            for w in self.content.winfo_children():
                w.destroy()

        def _prev_step(self):
            if self.busy:
                return
            if self.step == 5:
                self._show_step(self.repair_return)
            elif self.step > 0:
                self._show_step(self.step - 1)

        def _next_step(self):
            if self.busy:
                return
            if self.step == 5:
                self._show_step(self.repair_return)
            elif self.step < 4:
                self._show_step(self.step + 1)
            elif self.step == 4:
                self.root.destroy()

        def _open_pair_step(self):
            if self.busy:
                return
            self._show_step(3)

        def _open_repair(self):
            if self.busy:
                return
            if self.step != 5:
                self.repair_return = self.step
            self._show_step(5)

        def _stop_pending_poll(self):
            if self._poll_after_id is not None:
                try:
                    self.root.after_cancel(self._poll_after_id)
                except Exception:
                    pass
                self._poll_after_id = None

        def _show_step(self, idx: int):
            self._stop_pending_poll()
            self.last_pair = {}
            self._pair_expires_at = 0.0
            self._step_gen += 1
            self.step = idx
            self._clear_content()
            titles = [_tr(f'step.{i}') for i in range(6)]
            self.lbl_subtitle.configure(text=titles[idx])
            self.btn_back.configure(state='normal' if idx > 0 else 'disabled')
            self.btn_next.configure(text=_tr('chrome.btn_finish') if idx == 4 else (_tr('chrome.btn_return') if idx == 5 else _tr('chrome.btn_next')))

            if idx == 0:
                self._render_step_doctor()
            elif idx == 1:
                self._render_step_install()
            elif idx == 2:
                self._render_step_android()
            elif idx == 3:
                self._render_step_pair()
            elif idx == 4:
                self._render_step_done()
            else:
                self._render_repair()

        def _pick_repo(self):
            if self.busy:
                return
            chosen = filedialog.askdirectory(title=_tr('s1.pick_repo_title'))
            if chosen:
                try:
                    selected = self.setup_mod.validate_safe_directory(chosen, must_exist=True)
                    self.project_root = validate_project_root(selected)
                except (ValueError, OSError) as exc:
                    messagebox.showerror(_tr('err.invalid_project_title'), str(exc))
                    return
                self._repo_gen += 1
                self.last_doctor = {}
                self.repair_audit = {}
                self.last_pair = {}
                self.last_apk_url = ''
                self._seen_pending_ids.clear()
                self._autostart_failed = False
                self._edited_install_options.clear()
                reset_wizard_repo_form_vars({
                    'host': self.var_host,
                    'bind': self.var_bind,
                    'hermes': self.var_hermes,
                    'force_cfg': self.var_force_cfg,
                    'create_venv': self.var_create_venv,
                    'lock_acl': self.var_lock_acl,
                    'gen_tls': self.var_gen_tls,
                    'autostart': self.var_autostart,
                    'start_after_install': self.var_start_after_install,
                    'install_plugin': self.var_install_plugin,
                    'migrate_prev': self.var_migrate_prev,
                })
                self.var_repo.set(str(self.project_root))
                self._paint_doctor_cards()
                self._run_doctor_async()

        def _render_step_doctor(self):
            repo_row = tk.Frame(self.content, bg=BG)
            repo_row.pack(fill='x', pady=(0, 8))
            tk.Label(repo_row, text=_tr('s1.project_folder'), fg=MUTED, bg=BG, font=('Segoe UI', 9)).pack(side='left')
            tk.Entry(
                repo_row, textvariable=self.var_repo, bg=CARD, fg=FG,
                state='readonly', readonlybackground=CARD, relief='flat',
            ).pack(
                side='left', fill='x', expand=True, padx=8, ipady=4,
            )
            tk.Button(
                repo_row, text=_tr('s1.btn_change'), command=self._pick_repo,
                bg='#2A2F3A', fg=FG, relief='flat', padx=10, pady=3,
            ).pack(side='left')
            tk.Button(
                repo_row, text=_tr('s1.btn_refresh'), command=self._run_doctor_async,
                bg=ACCENT, fg='#FFFFFF', relief='flat', padx=10, pady=3,
            ).pack(side='left', padx=(6, 0))

            self.doctor_cards = tk.Frame(self.content, bg=BG)
            self.doctor_cards.pack(fill='both', expand=True)
            self._paint_doctor_cards()

        def _paint_doctor_cards(self):
            if self.step != 0 or not hasattr(self, 'doctor_cards'):
                return
            try:
                if not self.doctor_cards.winfo_exists():
                    return
            except Exception:
                return
            for w in self.doctor_cards.winfo_children():
                w.destroy()
            if not self.last_doctor:
                tk.Label(self.doctor_cards, text=_tr('s1.checking'), fg=MUTED, bg=BG).pack(anchor='w', pady=8)
                return
            color_map = {'ok': OK, 'warn': WARN, 'err': ERR}
            icon_map = {'ok': '●', 'warn': '▲', 'err': '✖'}
            for level, label, detail in format_doctor_summary(self.last_doctor):
                row = tk.Frame(self.doctor_cards, bg=CARD, padx=12, pady=6)
                row.pack(fill='x', pady=3)
                tk.Label(row, text=icon_map[level], fg=color_map[level], bg=CARD, font=('Segoe UI', 11, 'bold')).pack(side='left')
                tk.Label(row, text=label, fg=FG, bg=CARD, font=('Segoe UI', 10, 'bold'), width=28, anchor='w').pack(side='left', padx=(8, 4))
                tk.Label(row, text=detail, fg=MUTED, bg=CARD, font=('Segoe UI', 9), anchor='w').pack(side='left', fill='x', expand=True)

        def _run_doctor_async(self):
            if not self.project_root:
                msg = _tr('err.missing_project_msg')
                self.log(msg)
                messagebox.showwarning(_tr('err.missing_project_title'), msg)
                return
            root_snap = self.project_root
            repo_gen = self._repo_gen
            self._doctor_gen += 1
            doc_gen = self._doctor_gen
            self.log(_tr('s1.log_start'))

            def _work():
                try:
                    doc = self.setup_mod.run_doctor(project_root=root_snap)

                    def _apply():
                        if repo_gen != self._repo_gen or doc_gen != self._doctor_gen:
                            return
                        self.last_doctor = doc
                        ts = doc.get('tailscale_detected') or {}
                        prev = doc.get('previous_installation') if isinstance(doc.get('previous_installation'), dict) else None
                        if ts.get('hostname') and not self.var_host.get():
                            self.var_host.set(ts['hostname'])
                        elif prev and prev.get('hostname') and not self.var_host.get():
                            self.var_host.set(str(prev['hostname']))
                        if ts.get('bind') and not self.var_bind.get():
                            self.var_bind.set(ts['bind'])
                        elif prev and prev.get('bind') and not self.var_bind.get():
                            self.var_bind.set(str(prev['bind']))
                        if prev and prev.get('hermes_home') and not self.var_hermes.get():
                            self.var_hermes.set(str(prev['hermes_home']))
                        elif doc.get('hermes_dir') and not self.var_hermes.get():
                            self.var_hermes.set(doc['hermes_dir'])
                        migrate_var = getattr(self, 'var_migrate_prev', None)
                        if migrate_var is not None and 'migrate_prev' not in self._edited_install_options:
                            target_db_missing = not (root_snap / '.private' / 'bridge' / 'metadata.sqlite3').is_file()
                            should_migrate = bool(
                                prev and (
                                    not doc.get('desktop_app_config_valid')
                                    or (prev.get('has_db') and target_db_missing)
                                )
                            )
                            migrate_var.set(should_migrate)
                        if 'create_venv' not in self._edited_install_options:
                            self.var_create_venv.set(not doc.get('bridge_venv_ready') or bool(doc.get('bridge_venv_outdated')))
                        if 'gen_tls' not in self._edited_install_options:
                            host_var = getattr(self, 'var_host', None)
                            cur_host = str(host_var.get() or '').strip().lower().rstrip('.') if (host_var is not None and hasattr(host_var, 'get')) else ''
                            migrate_checked = bool(migrate_var.get()) if (migrate_var is not None and hasattr(migrate_var, 'get')) else False
                            if migrate_checked and prev and prev.get('has_tls'):
                                prev_host = str(prev.get('hostname') or '').strip().lower().rstrip('.')
                                self.var_gen_tls.set(bool(prev_host and cur_host and prev_host != cur_host))
                            else:
                                old_host = str(doc.get('configured_hostname') or '').strip().lower().rstrip('.')
                                host_changed = old_host and old_host != cur_host
                                self.var_gen_tls.set(not doc.get('desktop_app_config_valid') or bool(host_changed))
                        self._paint_doctor_cards()

                    self._ui_call(_apply)
                    self.log(_tr('s1.log_done'))
                except Exception as exc:
                    self.log(_tr('s1.log_err', exc=exc))

            threading.Thread(target=_work, daemon=True).start()

        def _render_step_install(self):
            card = tk.Frame(self.content, bg=CARD, padx=14, pady=12)
            card.pack(fill='both', expand=True)

            def add_field(label: str, var: tk.StringVar, btn_text: str | None = None, btn_cmd=None):
                r = tk.Frame(card, bg=CARD)
                r.pack(fill='x', pady=4)
                tk.Label(r, text=label, fg=FG, bg=CARD, font=('Segoe UI', 9), width=32, anchor='w').pack(side='left')
                tk.Entry(r, textvariable=var, bg=BG, fg=FG, insertbackground=FG, relief='flat').pack(
                    side='left', fill='x', expand=True, ipady=4,
                )
                if btn_text and btn_cmd:
                    tk.Button(r, text=btn_text, command=btn_cmd, bg='#2A2F3A', fg=FG, relief='flat', padx=8).pack(
                        side='left', padx=(6, 0),
                    )

            def _pick_hermes_dir():
                chosen = filedialog.askdirectory(title=_tr('s2.pick_hermes_title'))
                if chosen:
                    try:
                        safe_dir = self.setup_mod.validate_safe_directory(chosen, must_exist=True)
                    except Exception as exc:
                        messagebox.showerror(_tr('err.unsafe_folder_title'), _tr('err.unsafe_folder_msg', exc=exc))
                        return
                    self.var_hermes.set(str(safe_dir))

            add_field(_tr('s2.host_label'), self.var_host)
            add_field(_tr('s2.bind_label'), self.var_bind)
            add_field(_tr('s2.hermes_label'), self.var_hermes, btn_text=_tr('s1.btn_change'), btn_cmd=_pick_hermes_dir)

            opts = tk.Frame(card, bg=CARD)
            opts.pack(fill='x', pady=(10, 6))
            prev = (self.last_doctor or {}).get('previous_installation')
            prev_root_str = str(prev.get('project_root') or '') if isinstance(prev, dict) else ''
            opt_rows: list[tuple[str, tk.BooleanVar, str | None]] = []
            if prev_root_str:
                opt_rows.append((_tr('s2.opt_migrate_prev', prev_dir=prev_root_str), self.var_migrate_prev, 'migrate_prev'))
            opt_rows.extend([
                (_tr('s2.opt_venv'), self.var_create_venv, 'create_venv'),
                (_tr('s2.opt_acl'), self.var_lock_acl, None),
                (_tr('s2.opt_tls'), self.var_gen_tls, 'gen_tls'),
                (_tr('s2.opt_autostart'), self.var_autostart, None),
                (_tr('s2.opt_start_after'), self.var_start_after_install, None),
                (_tr('s2.opt_force'), self.var_force_cfg, None),
            ])
            for text, var, key in opt_rows:
                tk.Checkbutton(
                    opts, text=text, variable=var, bg=CARD, fg=FG, selectcolor=BG,
                    command=(lambda name=key: self._edited_install_options.add(name)) if key else None,
                    activebackground=CARD, activeforeground=FG, font=('Segoe UI', 9),
                ).pack(anchor='w', pady=2)

            action_label = _tr('s2.btn_upgrade') if prev_root_str else _tr('s2.btn_install')
            tk.Button(
                card, text=action_label, command=self._execute_install_async,
                bg=OK, fg='#052E16', relief='flat', padx=18, pady=8, font=('Segoe UI', 10, 'bold'),
            ).pack(anchor='w', pady=(10, 0))

        def _execute_install_async(self):
            if self.busy:
                return
            if not self.project_root:
                msg = _tr('err.missing_project_msg')
                self.log(_tr('s2.log_err', exc=msg))
                messagebox.showwarning(_tr('err.missing_project_title'), msg)
                return
            try:
                validate_project_root(self.project_root)
            except (ValueError, OSError) as exc:
                messagebox.showerror(_tr('err.invalid_project_title'), str(exc))
                return
            host = self.var_host.get().strip()
            bind = self.var_bind.get().strip()
            missing_fields: list[str] = []
            if not host:
                missing_fields.append(_tr('s2.field_host'))
            if not bind:
                missing_fields.append(_tr('s2.field_bind'))
            if missing_fields:
                msg = _tr('s2.missing_ts_msg', fields=', '.join(missing_fields))
                self.log(_tr('s2.log_err', exc=msg))
                messagebox.showwarning(_tr('s2.missing_ts_title'), msg)
                return
            # R14-62: snapshot project_root and all Tk options on UI thread before spawning worker.
            root_snap = self.project_root
            opt_create_venv = bool(self.var_create_venv.get())
            opt_hermes_raw = self.var_hermes.get().strip()
            opt_force_cfg = bool(self.var_force_cfg.get())
            opt_lock_acl = bool(self.var_lock_acl.get())
            opt_gen_tls = bool(self.var_gen_tls.get())
            opt_autostart = bool(self.var_autostart.get())
            opt_start_after = bool(self.var_start_after_install.get())
            migrate_var = getattr(self, 'var_migrate_prev', None)
            opt_migrate_prev = bool(migrate_var.get()) if (migrate_var is not None and hasattr(migrate_var, 'get')) else False
            prev_install = dict((self.last_doctor or {}).get('previous_installation') or {})
            self.busy = True
            self.log(_tr('s2.log_start'))

            def _work():
                try:
                    root = root_snap
                    assert root is not None
                    if hasattr(self.setup_mod, 'stop_running_bridges'):
                        stop_res = self.setup_mod.stop_running_bridges()
                        stopped_pids = stop_res.get('stopped_pids') or []
                        if stopped_pids:
                            self.log(_tr('s2.log_stopped_prev', pids=', '.join(str(p) for p in stopped_pids)))

                    migrated = False
                    prev_dir_str = str(prev_install.get('project_root') or '').strip()
                    if opt_migrate_prev and prev_dir_str and hasattr(self.setup_mod, 'migrate_previous_bridge_state'):
                        mig_res = self.setup_mod.migrate_previous_bridge_state(
                            Path(prev_dir_str),
                            root,
                            apply=True,
                            stop_first=False,
                            lock_acl=opt_lock_acl,
                        )
                        migrated = bool(mig_res.get('applied'))
                        if migrated:
                            self.log(_tr('s2.log_migrated', prev_dir=prev_dir_str))

                    if opt_create_venv:
                        self.log(_tr('s2.log_venv'))
                        self.setup_mod.install_bridge_venv(root)

                    hermes_home = Path(opt_hermes_raw) if opt_hermes_raw else None
                    res = self.setup_mod.run_init(
                        project_root=root,
                        hostname=host,
                        bind=bind,
                        hermes_home=hermes_home,
                        backend_mode='stock',
                        apply=True,
                        force=opt_force_cfg or migrated,
                        lock_acl=opt_lock_acl,
                        generate_tls=opt_gen_tls,
                        install_plugin=False,
                    )
                    self.log(_tr('s2.log_saved', pin=res.get('tls_spki_pin') or _tr('s2.generate_cert')))
                    bridge_start_failed = None
                    autostart_failed = False
                    if opt_autostart:
                        launcher = root / 'tools' / 'Start-HermesBridge.ps1'
                        if launcher.is_file() and not self.setup_mod._has_reparse_between(root, launcher):
                            ps_exe = str(Path(os.environ.get('SYSTEMROOT') or r'C:\Windows') / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe')
                            try:
                                ps_proc = subprocess.run(
                                    [ps_exe, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(launcher), '-RegisterAutostart'],
                                    cwd=str(root),
                                    capture_output=True,
                                    text=True,
                                    timeout=15,
                                    check=False,
                                    **_NO_WINDOW_KW,
                                )
                                if ps_proc.returncode == 0:
                                    self.log(_tr('s2.log_auto_ok'))
                                else:
                                    autostart_failed = True
                                    self.log(_tr('s2.log_auto_fail_rc', rc=ps_proc.returncode))
                            except (subprocess.SubprocessError, OSError) as exc:
                                autostart_failed = True
                                self.log(_tr('s2.log_auto_fail_exc', exc=type(exc).__name__))
                        else:
                            autostart_failed = True
                            self.log(_tr('s2.log_auto_missing'))
                    self._ui_call(lambda af=autostart_failed: setattr(self, '_autostart_failed', af))
                    if opt_start_after:
                        bridge_start_failed = False
                        launcher = root / 'tools' / 'Start-HermesBridge.ps1'
                        if launcher.is_file() and not self.setup_mod._has_reparse_between(root, launcher):
                            ps_exe = str(Path(os.environ.get('SYSTEMROOT') or r'C:\Windows') / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe')
                            bg_proc = subprocess.run(
                                [ps_exe, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(launcher), '-Background', '-ReplaceRunning'],
                                cwd=str(root),
                                capture_output=True,
                                text=True,
                                timeout=25,
                                check=False,
                                **_NO_WINDOW_KW,
                            )
                            if bg_proc.returncode == 0:
                                ok_st, st_msg = self._verify_bridge_started(root)
                                if ok_st:
                                    self.log(st_msg)
                                else:
                                    bridge_start_failed = True
                                    self.log(_tr('s2.log_start_warn', msg=st_msg))
                            else:
                                bridge_start_failed = True
                                detail = (bg_proc.stderr or bg_proc.stdout or '').strip()
                                if detail:
                                    self.log(_tr('s2.log_start_fail_detail', detail=detail))
                                else:
                                    self.log(_tr('s2.log_start_fail_rc', rc=bg_proc.returncode))
                        else:
                            bridge_start_failed = True
                            self.log(_tr('s2.log_start_missing'))
                    self.log(
                        format_install_completion_message(
                            autostart_failed=autostart_failed,
                            bridge_start_failed=bridge_start_failed,
                        )
                    )
                except Exception as exc:
                    self.log(_tr('s2.log_err', exc=exc))
                    self._ui_call(lambda msg=str(exc): messagebox.showerror(_tr('s2.err_title'), msg))
                finally:
                    self._ui_call(lambda: setattr(self, 'busy', False))

            threading.Thread(target=_work, daemon=True).start()

        def _render_step_android(self):
            card = tk.Frame(self.content, bg=CARD, padx=16, pady=14)
            card.pack(fill='both', expand=True)
            tk.Label(card, text=_tr('s3.instructions'), fg=FG, bg=CARD, justify='left', wraplength=760, font=('Segoe UI', 9)).pack(anchor='w', pady=(0, 8))

            btn_row = tk.Frame(card, bg=CARD)
            btn_row.pack(fill='x', pady=(0, 8))
            tk.Button(
                btn_row,
                text=_tr('s3.btn_start_bridge'),
                command=self._start_bridge_bg,
                bg='#2A2F3A', fg=FG, relief='flat', padx=10, pady=7, font=('Segoe UI', 9, 'bold'),
            ).pack(side='left', padx=(0, 8))
            tk.Button(
                btn_row,
                text=_tr('s3.btn_gen_apk_qr'),
                command=self._generate_apk_qr_async,
                bg=ACCENT, fg='#FFFFFF', relief='flat', padx=12, pady=7, font=('Segoe UI', 9, 'bold'),
            ).pack(side='left')
            gh_url = resolve_github_apk_url(self.project_root)
            if gh_url:
                tk.Button(
                    btn_row,
                    text=_tr('s3.btn_github_qr'),
                    command=lambda u=gh_url: self._show_apk_url(u, _tr('s3.github_subtitle')),
                    bg=OK, fg='#052E16', relief='flat', padx=12, pady=7, font=('Segoe UI', 9, 'bold'),
                ).pack(side='left', padx=(8, 0))
            if self.project_root:
                apk_dir = apk_output_directory(self.project_root)
                tk.Button(
                    btn_row,
                    text=_tr('s3.btn_apk_folder'),
                    command=lambda: os.startfile(str(apk_dir)) if apk_dir.is_dir() else messagebox.showinfo(_tr('s3.no_apk_title'), _tr('s3.no_apk_msg', apk_dir=apk_dir)),
                    bg='#2A2F3A', fg=FG, relief='flat', padx=10, pady=7, font=('Segoe UI', 9),
                ).pack(side='right')

            body = tk.Frame(card, bg=CARD)
            body.pack(fill='both', expand=True)
            self.apk_qr_canvas = tk.Canvas(body, width=220, height=220, bg='#FFFFFF', highlightthickness=0)
            self.apk_qr_canvas.pack(side='left', padx=(0, 12))
            self._draw_qr_on(self.apk_qr_canvas, '', placeholder=_tr('s3.qr_placeholder'))

            self.apk_text = scrolledtext.ScrolledText(
                body, height=8, bg=BG, fg=FG, font=('Consolas', 9), relief='flat', state='disabled',
            )
            self.apk_text.pack(side='left', fill='both', expand=True)
            self.last_apk_url = ''

            copy_row = tk.Frame(card, bg=CARD)
            copy_row.pack(fill='x', pady=(8, 0))
            tk.Button(
                copy_row,
                text=_tr('s3.btn_copy_apk'),
                command=self._copy_apk_url,
                bg='#2A2F3A', fg=FG, relief='flat', padx=12, pady=5,
            ).pack(side='left')
            if gh_url:
                self._show_apk_url(gh_url, _tr('s3.github_subtitle'))
            else:
                if not self.project_root:
                    self._set_apk_info(_tr('s3.select_repo_first'))
                    return
                try:
                    ota_dir = self.setup_mod.validate_safe_directory(
                        self.setup_mod.resolve_ota_directory(self.project_root),
                    )
                    local_ota_ready = (ota_dir / 'manifest.json').is_file()
                except (OSError, ValueError):
                    self._set_apk_info(_tr('s3.check_ota_dir'))
                    return
                if local_ota_ready:
                    self._set_apk_info(_tr('s3.local_ota_ready', ota_dir=ota_dir))
                else:
                    self._set_apk_info(format_missing_apk_instructions(ota_dir))

        def _set_apk_info(self, text: str):
            self.apk_text.configure(state='normal')
            self.apk_text.delete('1.0', 'end')
            self.apk_text.insert('1.0', text)
            self.apk_text.configure(state='disabled')

        def _draw_qr_on(self, canvas, data: str, *, placeholder: str = ''):
            canvas.delete('all')
            if not data:
                canvas.create_text(110, 110, text=placeholder, fill='#475569', font=('Segoe UI', 9), justify='center')
                return
            matrix = build_qr_matrix(data)
            if not matrix:
                canvas.create_text(110, 110, text=_tr('qr.unavailable'), fill='#475569', font=('Segoe UI', 9), justify='center')
                return
            size = len(matrix)
            border = 2
            cell = max(2, int(220 // (size + 2 * border)))
            offset = (220 - cell * (size + 2 * border)) // 2
            for y, row in enumerate(matrix):
                for x, dark in enumerate(row):
                    if dark:
                        x0 = offset + (x + border) * cell
                        y0 = offset + (y + border) * cell
                        canvas.create_rectangle(x0, y0, x0 + cell, y0 + cell, fill='#000000', outline='#000000')

        def _show_apk_url(self, url: str, subtitle: str):
            self._apk_qr_gen += 1
            self.last_apk_url = url
            self._set_apk_info(_tr('s3.apk_link_box', subtitle=subtitle, url=url))
            self._draw_qr_on(self.apk_qr_canvas, url)

        def _copy_apk_url(self):
            if not self.last_apk_url:
                messagebox.showinfo(_tr('s3.no_link_title'), _tr('s3.no_link_msg'))
                return
            self.root.clipboard_clear()
            self.root.clipboard_append(self.last_apk_url)
            self.log(_tr('s3.log_copied_apk'))

        def _generate_apk_qr_async(self):
            if not self.project_root:
                return
            root_snap = self.project_root
            repo_gen = self._repo_gen
            step_gen = self._step_gen
            self._apk_qr_gen += 1
            qr_gen = self._apk_qr_gen
            self.log(_tr('s3.log_gen_apk'))

            def _is_current():
                return (self.step == 2 and repo_gen == self._repo_gen
                        and step_gen == self._step_gen and qr_gen == self._apk_qr_gen)

            def _work():
                try:
                    info = self.setup_mod.run_apk_qr(project_root=root_snap)
                    url = info['apk_url']
                    ver = f"v{info.get('version_name') or '?'} (build {info.get('version_code') or '?'})"
                    sha = str(info.get('apk_sha256') or '')[:16]
                    max_uses = int(info.get('max_uses', 1) or 1)
                    uses_label = _tr('s3.uses_single') if max_uses == 1 else _tr('s3.uses_multi', max_uses=max_uses)
                    text = _tr('s3.local_apk_box', ver=ver, expires_in=info.get('expires_in', 120), uses_label=uses_label, sha=sha, url=url)

                    def _show():
                        if not _is_current():
                            return
                        try:
                            if not (hasattr(self, 'apk_text') and self.apk_text.winfo_exists()):
                                return
                            if not (hasattr(self, 'apk_qr_canvas') and self.apk_qr_canvas.winfo_exists()):
                                return
                            self.last_apk_url = url
                            self._set_apk_info(text)
                            self._draw_qr_on(self.apk_qr_canvas, url)
                            self.log(_tr('s3.log_apk_ready'))
                        except Exception:
                            pass

                    self._ui_call(_show)
                except Exception as exc:
                    def _show_error(err=str(exc)):
                        if _is_current():
                            self.log(_tr('s3.log_apk_err', err=err))
                            messagebox.showerror(_tr('s3.err_apk_title'), err)
                    self._ui_call(_show_error)

            threading.Thread(target=_work, daemon=True).start()

        def _render_step_pair(self):
            card = tk.Frame(self.content, bg=CARD, padx=16, pady=14)
            card.pack(fill='both', expand=True)

            btn_row = tk.Frame(card, bg=CARD)
            btn_row.pack(fill='x', pady=(0, 6))
            tk.Button(
                btn_row, text=_tr('s4.btn_start_bridge'), command=self._start_bridge_bg,
                bg='#2A2F3A', fg=FG, relief='flat', padx=12, pady=8, font=('Segoe UI', 10, 'bold'),
            ).pack(side='left')
            tk.Button(
                btn_row, text=_tr('s4.btn_gen_invite'), command=self._generate_pair_async,
                bg=ACCENT, fg='#FFFFFF', relief='flat', padx=14, pady=8, font=('Segoe UI', 10, 'bold'),
            ).pack(side='left', padx=(8, 0))
            tk.Button(
                btn_row, text=_tr('s4.btn_approve'), command=self._approve_pending_async,
                bg=OK, fg='#052E16', relief='flat', padx=14, pady=8, font=('Segoe UI', 10, 'bold'),
            ).pack(side='left', padx=(8, 0))

            tk.Label(
                card,
                text=_tr('s4.instructions'),
                fg=MUTED, bg=CARD, justify='left', wraplength=760, font=('Segoe UI', 9),
            ).pack(anchor='w', pady=(0, 6))

            self.pair_live_lbl = tk.Label(
                card,
                text=_tr('s4.status_checking'),
                fg=MUTED, bg=CARD, justify='left', anchor='w', font=('Segoe UI', 9, 'bold'),
            )
            self.pair_live_lbl.pack(fill='x', pady=(0, 6))

            body = tk.Frame(card, bg=CARD)
            body.pack(fill='both', expand=True)
            self.qr_canvas = tk.Canvas(body, width=236, height=236, bg='#FFFFFF', highlightthickness=0)
            self.qr_canvas.pack(side='left', padx=(0, 12))
            self._draw_qr_placeholder(_tr('s4.qr_placeholder'))

            self.pair_text = scrolledtext.ScrolledText(
                body, height=9, bg=BG, fg=FG, font=('Consolas', 10), relief='flat', state='disabled',
            )
            self.pair_text.pack(side='left', fill='both', expand=True)

            copy_row = tk.Frame(card, bg=CARD)
            copy_row.pack(fill='x', pady=(8, 0))
            self.pair_copy_buttons = []
            for label, key in [(_tr('s4.btn_copy_uri'), 'pair_uri'), (_tr('s4.btn_copy_pin'), 'tls_pin')]:
                button = tk.Button(
                    copy_row, text=label, command=lambda k=key: self._copy_value(k),
                    bg='#2A2F3A', fg=FG, relief='flat', padx=12, pady=5, state='disabled',
                )
                button.pack(side='left', padx=(0, 8))
                self.pair_copy_buttons.append(button)
            tk.Button(
                copy_row, text=_tr('s4.btn_manage_devices'), command=self._manage_devices_async,
                bg='#2A2F3A', fg=FG, relief='flat', padx=12, pady=5,
            ).pack(side='right')
            self._schedule_pending_poll(delay_ms=250)

        def _bridge_cli_ctx(self):
            root = self.project_root
            assert root is not None
            py_exe = self.setup_mod._resolve_bridge_python(root)
            if py_exe is None:
                raise FileNotFoundError(_tr('err.missing_venv'))
            cfg_path, cfg_raw = _load_safe_desktop_config(root, setup_mod=self.setup_mod)
            expected_data_dir = self.setup_mod.validate_safe_directory(root / '.private' / 'bridge', must_exist=False)
            if isinstance(cfg_raw, dict) and isinstance(cfg_raw.get('data_dir'), str) and cfg_raw['data_dir'].strip():
                configured_dir = self.setup_mod.validate_safe_directory(cfg_raw['data_dir'].strip(), must_exist=False)
                if os.path.normcase(str(configured_dir)) != os.path.normcase(str(expected_data_dir)):
                    raise ValueError(_tr('err.foreign_data_dir', configured_dir=configured_dir))
            env = {k: v for k, v in os.environ.items() if k.upper() not in {'PYTHONPATH', 'PYTHONSTARTUP'}}
            env['PYTHONDONTWRITEBYTECODE'] = '1'
            return root, py_exe, str(expected_data_dir), cfg_path, env, cfg_raw

        def _schedule_pending_poll(self, delay_ms: int = 2500):
            self._stop_pending_poll()
            if self.step != 3 or not self.project_root:
                return
            self._poll_after_id = self.root.after(delay_ms, self._poll_pending_once)

        def _update_pair_live_status(self, status_text: str, color: str):
            if self.step != 3 or not hasattr(self, 'pair_live_lbl'):
                return
            try:
                if not self.pair_live_lbl.winfo_exists():
                    return
                self.pair_live_lbl.configure(text=status_text, fg=color)
            except Exception:
                pass

        def _poll_pending_once(self):
            self._poll_after_id = None
            if self.step != 3 or not self.project_root:
                return
            if self._approval_dialog_open:
                self._schedule_pending_poll()
                return

            generation = (self._repo_gen, self._step_gen)

            def _current():
                return self.step == 3 and generation == (self._repo_gen, self._step_gen)

            def _check():
                try:
                    if not _current():
                        return
                    root, py_exe, data_dir, _cfg_path, env, cfg_raw = self._bridge_cli_ctx()
                    level_colors = {'ok': OK, 'warn': WARN, 'err': ERR}
                    status_text, status_level = format_bridge_health_status(cfg_raw, self.setup_mod._probe_bridge_health)
                    status_color = level_colors.get(status_level, WARN)
                    self.root.after(0, lambda: _current() and self._update_pair_live_status(status_text, status_color))

                    st = subprocess.run(
                        self._build_status_cmd(py_exe, data_dir, cfg_raw),
                        cwd=str(root / 'bridge'), env=env, capture_output=True, text=True, timeout=6, check=True,
                        **_NO_WINDOW_KW,
                    )
                    payload = json.loads(st.stdout)
                    pending = payload.get('pending_device_keys') or payload.get('pending') or []
                    new_ids = [str(p.get('pairing_id') or p.get('id') or '') for p in pending]

                    def _offer_pending():
                        if _current() and any(pid and pid not in self._seen_pending_ids for pid in new_ids):
                            self._approve_pending_async(silent_if_empty=True)

                    self.root.after(0, _offer_pending)
                except FileNotFoundError:
                    self.root.after(
                        0,
                        lambda: _current() and self._update_pair_live_status(_tr('s4.status_no_venv'), WARN),
                    )
                except Exception as exc:
                    self.root.after(
                        0,
                        lambda e=type(exc).__name__: _current() and self._update_pair_live_status(
                            _tr('s4.status_check_err', err=e), WARN,
                        ),
                    )
                finally:
                    self.root.after(0, lambda: _current() and self._schedule_pending_poll())

            threading.Thread(target=_check, daemon=True).start()

        def _build_status_cmd(self, py_exe, data_dir: str, cfg_raw) -> list[str]:
            cmd = [str(py_exe), '-I', '-B', '-m', 'hermes_mobile_bridge.cli', '--data-dir', data_dir, 'status']
            expected_home = str(cfg_raw.get('expected_profile_id') or '').strip() if isinstance(cfg_raw, dict) else ''
            if expected_home:
                cmd.extend(['--hermes-home', expected_home])
            else:
                cmd.append('--no-auto-app-config')
            return cmd

        def _manage_devices_async(self):
            if not self.project_root:
                return

            def _work():
                try:
                    root, py_exe, data_dir, _cfg_path, env, cfg_raw = self._bridge_cli_ctx()
                    expected_home = str(cfg_raw.get('expected_profile_id') or '').strip() if isinstance(cfg_raw, dict) else ''
                    cmd = self._build_status_cmd(py_exe, data_dir, cfg_raw)
                    st = subprocess.run(cmd, cwd=str(root / 'bridge'), env=env, capture_output=True, text=True, timeout=10, check=True, **_NO_WINDOW_KW)
                    payload = json.loads(st.stdout)
                    approved = [d for d in (payload.get('devices') or []) if d.get('status') == 'approved']

                    def _show_mgr():
                        dlg = tk.Toplevel(self.root)
                        dlg.title(_tr('s4.mgr_title'))
                        dlg.configure(bg=BG)
                        dlg.transient(self.root)
                        dlg.grab_set()
                        tk.Label(
                            dlg, text=_tr('s4.mgr_header'),
                            bg=BG, fg=FG, font=('Segoe UI', 10, 'bold'), padx=16, pady=12,
                        ).pack(anchor='w')
                        if not approved:
                            tk.Label(dlg, text=_tr('s4.mgr_empty'), bg=BG, fg=MUTED, padx=16, pady=8).pack(anchor='w')
                        for dev in approved:
                            did = str(dev.get('id') or '')
                            dname = re.sub(r'[\x00-\x1f\x7f]+', ' ', str(dev.get('name') or _tr('common.phone')))[:60]
                            granted_state = [bool(dev.get('local_profiles_granted'))]
                            row = tk.Frame(dlg, bg=CARD, padx=10, pady=6)
                            row.pack(fill='x', padx=16, pady=4)
                            lbl_text = lambda g: f"{dname} ({did[:8]}…) · {_tr('s4.scope_all') if g else _tr('s4.scope_default')}"
                            info_lbl = tk.Label(row, text=lbl_text(granted_state[0]), bg=CARD, fg=FG, font=('Segoe UI', 9))
                            info_lbl.pack(side='left')

                            def _revoke(target_id=did, target_name=dname, row_widget=row):
                                if not messagebox.askyesno(_tr('s4.revoke_confirm_title'), _tr('s4.revoke_confirm_msg', name=target_name, short_id=target_id[:8])):
                                    return

                                def _revoke_bg():
                                    try:
                                        subprocess.run(
                                            [str(py_exe), '-I', '-B', '-m', 'hermes_mobile_bridge.cli', '--data-dir', data_dir, 'revoke', target_id],
                                            cwd=str(root / 'bridge'), env=env, capture_output=True, text=True, timeout=10, check=True,
                                            **_NO_WINDOW_KW,
                                        )
                                        self.log(_tr('s4.log_revoked', name=target_name, short_id=target_id[:8]))
                                        self.root.after(0, lambda w=row_widget: w.destroy() if w.winfo_exists() else None)
                                    except Exception as exc:
                                        self.root.after(0, lambda err=str(exc): messagebox.showerror(_tr('common.error'), err))

                                threading.Thread(target=_revoke_bg, daemon=True).start()

                            tk.Button(row, text=_tr('s4.btn_revoke'), command=_revoke, bg='#7F1D1D', fg=FG, relief='flat', padx=10, pady=3).pack(side='right')

                            grant_btn = tk.Button(
                                row,
                                text=_tr('s4.btn_only_default') if granted_state[0] else _tr('s4.btn_grant_all'),
                                bg='#2A2F3A', fg=FG, relief='flat', padx=10, pady=3,
                            )

                            def _toggle_profiles(target_id=did, target_name=dname, state_box=granted_state, lbl=info_lbl, btn=grant_btn):
                                enable_all = not state_box[0]
                                q = (
                                    _tr('s4.toggle_grant_msg', name=target_name)
                                    if enable_all
                                    else _tr('s4.toggle_revoke_msg', name=target_name)
                                )
                                if not messagebox.askyesno(_tr('s4.toggle_title'), q):
                                    return
                                btn.configure(state='disabled')

                                def _toggle_bg():
                                    try:
                                        subcmd = 'grant-local-profiles' if enable_all else 'revoke-local-profiles'
                                        cmd_p = [str(py_exe), '-I', '-B', '-m', 'hermes_mobile_bridge.cli', '--data-dir', data_dir, subcmd, target_id]
                                        if enable_all:
                                            if expected_home:
                                                cmd_p.extend(['--hermes-home', expected_home])
                                            else:
                                                cmd_p.append('--no-auto-app-config')
                                        subprocess.run(cmd_p, cwd=str(root / 'bridge'), env=env, capture_output=True, text=True, timeout=10, check=True, **_NO_WINDOW_KW)
                                        state_box[0] = enable_all
                                        scope_label = _tr('s4.scope_all') if enable_all else _tr('s4.scope_default')
                                        self.log(_tr('s4.log_scope_changed', name=target_name, scope=scope_label))

                                        def _apply_ui():
                                            if lbl.winfo_exists():
                                                lbl.configure(text=f"{target_name} ({target_id[:8]}…) · {scope_label}")
                                            if btn.winfo_exists():
                                                btn.configure(text=_tr('s4.btn_only_default') if enable_all else _tr('s4.btn_grant_all'), state='normal')

                                        self.root.after(0, _apply_ui)
                                    except Exception as exc:
                                        def _err_ui(err=str(exc)):
                                            if btn.winfo_exists():
                                                btn.configure(state='normal')
                                            messagebox.showerror(_tr('common.error'), err)

                                        self.root.after(0, _err_ui)

                                threading.Thread(target=_toggle_bg, daemon=True).start()

                            grant_btn.configure(command=_toggle_profiles)
                            grant_btn.pack(side='right', padx=(0, 6))
                        tk.Button(dlg, text=_tr('common.close'), command=dlg.destroy, bg=CARD, fg=FG, relief='flat', padx=14, pady=6).pack(anchor='e', padx=16, pady=12)

                    self.root.after(0, _show_mgr)
                except Exception as exc:
                    self.root.after(0, lambda err=str(exc): messagebox.showerror(_tr('common.error'), err))

            threading.Thread(target=_work, daemon=True).start()

        def _draw_qr_placeholder(self, text: str):
            c = self.qr_canvas
            c.delete('all')
            c.create_text(118, 118, text=text, fill='#475569', font=('Segoe UI', 10), justify='center')

        def _draw_qr(self, data: str):
            c = self.qr_canvas
            matrix = build_qr_matrix(data)
            if matrix is None:
                self._draw_qr_placeholder(_tr('qr.unavailable'))
                return
            c.delete('all')
            border = 4
            n = len(matrix) + 2 * border
            cell = max(2, 232 // n)
            offset = (236 - cell * n) // 2
            for y, row in enumerate(matrix):
                for x, dark in enumerate(row):
                    if dark:
                        x0 = offset + (x + border) * cell
                        y0 = offset + (y + border) * cell
                        c.create_rectangle(x0, y0, x0 + cell, y0 + cell, fill='#000000', outline='#000000')

        def _clear_invite(self, message):
            self.last_pair = {}
            self._pair_expires_at = 0.0
            for button in getattr(self, 'pair_copy_buttons', ()):
                button.configure(state='disabled')
            if hasattr(self, 'pair_text') and self.pair_text.winfo_exists():
                self.pair_text.configure(state='normal')
                self.pair_text.delete('1.0', 'end')
                self.pair_text.configure(state='disabled')
                self._draw_qr_placeholder(message)

        def _copy_value(self, key: str):
            if self.last_pair and time.monotonic() >= self._pair_expires_at:
                self._clear_invite(_tr('s4.invite_expired'))
            val = str(self.last_pair.get(key) or '')
            if not val:
                messagebox.showinfo(_tr('s4.no_data_title'), _tr('s4.no_data_msg'))
                return
            self.root.clipboard_clear()
            self.root.clipboard_append(val)
            self.log(_tr('s4.log_copied_key', key=key))

        def _generate_pair_async(self):
            if not self.project_root:
                return
            root_snap = self.project_root
            repo_gen = self._repo_gen
            step_gen = self._step_gen
            self._pair_qr_gen += 1
            qr_gen = self._pair_qr_gen
            self._clear_invite(_tr('s4.invite_generating'))
            issued_at = time.monotonic()
            self.log(_tr('s4.log_gen_invite'))

            def _expire():
                if self.step == 3 and step_gen == self._step_gen and qr_gen == self._pair_qr_gen:
                    self._clear_invite(_tr('s4.invite_expired'))

            def _work():
                try:
                    info = self.setup_mod.run_pair(project_root=root_snap)
                    text = _tr(
                        's4.invite_box',
                        endpoint=info['endpoint'],
                        tls_pin=info['tls_pin'],
                        pair_token=info['pair_token'],
                        expires_in=info['expires_in'],
                        pair_uri=info['pair_uri'],
                    )

                    def _show():
                        if (
                            self.step != 3
                            or repo_gen != self._repo_gen
                            or step_gen != self._step_gen
                            or qr_gen != self._pair_qr_gen
                        ):
                            return
                        try:
                            if not (hasattr(self, 'pair_text') and self.pair_text.winfo_exists()):
                                return
                            if not (hasattr(self, 'qr_canvas') and self.qr_canvas.winfo_exists()):
                                return
                            self._pair_expires_at = issued_at + min(120, info['expires_in'])
                            remaining = self._pair_expires_at - time.monotonic()
                            if remaining <= 0:
                                _expire()
                                return
                            self.last_pair = info
                            self.root.after(int(remaining * 1000) + 1, _expire)
                            for button in self.pair_copy_buttons:
                                button.configure(state='normal')
                            self.pair_text.configure(state='normal')
                            self.pair_text.delete('1.0', 'end')
                            self.pair_text.insert('1.0', text)
                            self.pair_text.configure(state='disabled')
                            self._draw_qr(info['pair_uri'])
                        except Exception:
                            pass

                    self._ui_call(_show)
                    self.log(_tr('s4.log_invite_ok'))
                except Exception as exc:
                    self.log(_tr('s4.log_invite_err', exc=exc))
                    def _failed(msg=str(exc)):
                        if (self.step == 3 and repo_gen == self._repo_gen and step_gen == self._step_gen
                                and qr_gen == self._pair_qr_gen):
                            self._clear_invite(_tr('s4.invite_retry'))
                            messagebox.showerror(_tr('common.error'), msg)

                    self._ui_call(_failed)

            threading.Thread(target=_work, daemon=True).start()

        def _approve_pending_async(self, *, silent_if_empty: bool = False):
            if self.step != 3 or not self.project_root or self._approval_dialog_open:
                return
            generation = (self._repo_gen, self._step_gen)

            def _current():
                return self.step == 3 and generation == (self._repo_gen, self._step_gen)

            def _work():
                try:
                    if not _current():
                        return
                    root, py_exe, data_dir, _cfg_path, env, cfg_raw = self._bridge_cli_ctx()
                    expected_home = str(cfg_raw.get('expected_profile_id') or '').strip() if isinstance(cfg_raw, dict) else ''
                    st = subprocess.run(
                        self._build_status_cmd(py_exe, data_dir, cfg_raw),
                        cwd=str(root / 'bridge'), env=env, capture_output=True, text=True, timeout=10, check=True,
                        **_NO_WINDOW_KW,
                    )
                    payload = json.loads(st.stdout)
                    pending = payload.get('pending_device_keys') or payload.get('pending') or []
                    if not pending:
                        if not silent_if_empty:
                            self.root.after(0, lambda: _current() and messagebox.showinfo(
                                _tr('s4.no_pending_title'),
                                _tr('s4.no_pending_msg'),
                            ))
                        return

                    def _sanitize_label(raw_name: str) -> str:
                        import re as _re
                        cleaned = _re.sub(r'[\x00-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069]+', ' ', str(raw_name or ''))
                        return (' '.join(cleaned.split()).strip() or _tr('common.phone'))[:100]

                    def _confirm_and_approve():
                        if not _current() or self._approval_dialog_open:
                            return
                        shown_ids = {str(p.get('pairing_id') or p.get('id') or '') for p in pending} - {''}
                        if silent_if_empty and not shown_ids.difference(self._seen_pending_ids):
                            return
                        dlg = tk.Toplevel(self.root)
                        dlg.title(_tr('s4.approve_title'))
                        dlg.configure(bg=BG)
                        dlg.transient(self.root)
                        dlg.grab_set()
                        dlg.resizable(False, False)

                        def _close_dlg():
                            self._approval_dialog_open = False
                            if dlg.winfo_exists():
                                dlg.destroy()

                        dlg.protocol('WM_DELETE_WINDOW', _close_dlg)

                        tk.Label(
                            dlg,
                            text=_tr('s4.approve_header'),
                            bg=BG, fg=FG, font=('Segoe UI', 10, 'bold'), wraplength=480, justify='left',
                        ).pack(anchor='w', padx=16, pady=(14, 8))

                        selected_idx = tk.IntVar(value=0)
                        for idx, entry in enumerate(pending):
                            ename = _sanitize_label(entry.get('name') or _tr('common.phone'))
                            epid = str(entry.get('pairing_id') or entry.get('id') or '')
                            efp = str(entry.get('fingerprint') or _tr('s4.no_fingerprint'))
                            label = _tr('s4.device_radio', name=ename, pid=epid, fp=efp)
                            tk.Radiobutton(
                                dlg, text=label, variable=selected_idx, value=idx,
                                bg=CARD, fg=FG, selectcolor=BG, activebackground=CARD, activeforeground=FG,
                                justify='left', anchor='w', wraplength=460, padx=10, pady=6,
                            ).pack(fill='x', padx=16, pady=4)

                        grant_var = tk.BooleanVar(value=False)
                        tk.Checkbutton(
                            dlg,
                            text=_tr('s4.approve_grant_chk'),
                            variable=grant_var,
                            bg=BG, fg=FG, selectcolor=CARD, activebackground=BG, activeforeground=FG,
                            wraplength=460, justify='left', anchor='w',
                        ).pack(fill='x', padx=16, pady=(10, 2))
                        tk.Label(
                            dlg,
                            text=_tr('s4.approve_grant_note'),
                            bg=BG, fg=MUTED, font=('Segoe UI', 8), wraplength=460, justify='left', anchor='w',
                        ).pack(fill='x', padx=16, pady=(0, 10))

                        def _do_approve():
                            item = pending[selected_idx.get()]
                            pid = item.get('pairing_id') or item.get('id')
                            dev_id = item.get('device_id') or pid
                            fp = str(item.get('fingerprint') or '').strip()
                            name = _sanitize_label(item.get('name') or _tr('common.phone'))
                            if not re.fullmatch(r'[0-9a-fA-F]{64}', fp):
                                messagebox.showerror(_tr('s4.no_fp_title'), _tr('s4.no_fp_msg'))
                                return
                            want_grant = bool(grant_var.get())
                            _close_dlg()

                            def _approve_bg():
                                approved = False
                                try:
                                    cmd = [
                                        str(py_exe), '-I', '-B', '-m', 'hermes_mobile_bridge.cli',
                                        '--data-dir', data_dir, 'approve-pairing', str(pid),
                                        '--fingerprint', fp,
                                    ]
                                    subprocess.run(cmd, cwd=str(root / 'bridge'), env=env, check=True, capture_output=True, text=True, timeout=10, **_NO_WINDOW_KW)
                                    approved = True
                                    if want_grant:
                                        grant_cmd = [str(py_exe), '-I', '-B', '-m', 'hermes_mobile_bridge.cli', '--data-dir', data_dir, 'grant-local-profiles', str(dev_id)]
                                        if expected_home:
                                            grant_cmd.extend(['--hermes-home', expected_home])
                                        else:
                                            grant_cmd.append('--no-auto-app-config')
                                        subprocess.run(
                                            grant_cmd,
                                            cwd=str(root / 'bridge'), env=env, check=True, capture_output=True, text=True, timeout=10,
                                            **_NO_WINDOW_KW,
                                        )
                                        self.log(_tr('s4.log_approved_all', name=name))
                                        self.root.after(0, lambda: messagebox.showinfo(_tr('common.success'), _tr('s4.msg_approved_all', name=name)))
                                    else:
                                        self.log(_tr('s4.log_approved_default', name=name))
                                        self.root.after(0, lambda: messagebox.showinfo(_tr('common.success'), _tr('s4.msg_approved_default', name=name)))
                                except Exception as exc:
                                    if approved and want_grant:
                                        warning = _tr('s4.warn_grant_msg', name=name)
                                        self.log(warning)
                                        self.root.after(0, lambda: messagebox.showwarning(_tr('s4.warn_grant_title'), warning))
                                        return
                                    self.log(_tr('s4.log_approve_err', exc=exc))
                                    self.root.after(0, lambda err=str(exc): messagebox.showerror(_tr('common.error'), err))

                            threading.Thread(target=_approve_bg, daemon=True).start()

                        btn_row = tk.Frame(dlg, bg=BG)
                        btn_row.pack(fill='x', padx=16, pady=(0, 14))
                        tk.Button(btn_row, text=_tr('common.cancel'), command=_close_dlg, bg=CARD, fg=FG, relief='flat', padx=14, pady=6).pack(side='right', padx=(8, 0))
                        tk.Button(btn_row, text=_tr('s4.btn_approve_selected'), command=_do_approve, bg=ACCENT, fg='#ffffff', relief='flat', padx=14, pady=6).pack(side='right')

                        self._approval_dialog_open = True
                        self._seen_pending_ids.update(shown_ids)

                    self.root.after(0, _confirm_and_approve)
                except Exception as exc:
                    self.log(_tr('s4.log_read_pending_err', exc=exc))
                    if not silent_if_empty:
                        self.root.after(0, lambda msg=str(exc): _current() and messagebox.showerror(_tr('common.error'), msg))

            threading.Thread(target=_work, daemon=True).start()

        def _render_repair(self):
            bar = tk.Frame(self.content, bg=BG)
            bar.pack(fill='x', pady=(0, 8))
            self.repair_scan_btn = tk.Button(
                bar, text=_tr('rep.btn_rescan'), command=self._run_repair_async,
                bg=ACCENT, fg='#FFFFFF', relief='flat', padx=12, pady=6, font=('Segoe UI', 10, 'bold'),
            )
            self.repair_scan_btn.pack(side='left')
            tk.Button(
                bar, text=_tr('rep.btn_autofix'), command=self._apply_repair_async,
                bg=OK, fg='#052E16', relief='flat', padx=12, pady=6, font=('Segoe UI', 10, 'bold'),
            ).pack(side='left', padx=8)
            tk.Button(
                bar, text=_tr('rep.btn_copy'), command=self._copy_repair_report,
                bg='#2A2F3A', fg=FG, relief='flat', padx=12, pady=6, font=('Segoe UI', 10),
            ).pack(side='left')
            self.repair_summary = tk.Label(bar, text='', fg=MUTED, bg=BG, font=('Segoe UI', 9))
            self.repair_summary.pack(side='right')

            holder = tk.Frame(self.content, bg=BG)
            holder.pack(fill='both', expand=True)
            canvas = tk.Canvas(holder, bg=BG, highlightthickness=0)
            scroll = tk.Scrollbar(holder, orient='vertical', command=canvas.yview)
            self.repair_list = tk.Frame(canvas, bg=BG)
            self.repair_list.bind('<Configure>', lambda _e: canvas.configure(scrollregion=canvas.bbox('all')))
            canvas.create_window((0, 0), window=self.repair_list, anchor='nw', width=820)
            canvas.configure(yscrollcommand=scroll.set)
            canvas.pack(side='left', fill='both', expand=True)
            scroll.pack(side='right', fill='y')
            self._paint_repair()
            if not self.repair_audit:
                self._run_repair_async()

        def _paint_repair(self):
            if self.step != 5 or not hasattr(self, 'repair_list'):
                return
            try:
                if not self.repair_list.winfo_exists():
                    return
            except Exception:
                return
            for w in self.repair_list.winfo_children():
                w.destroy()
            if not self.repair_audit:
                tk.Label(self.repair_list, text=_tr('rep.scanning'), fg=MUTED, bg=BG).pack(anchor='w', pady=8)
                return
            s = self.repair_audit['summary']
            if hasattr(self, 'repair_summary') and self.repair_summary.winfo_exists():
                self.repair_summary.configure(
                    text=_tr('rep.summary_bar', ok=s['ok'], warn=s['warn'], error=s['error'], auto_fixable=s['auto_fixable']))
            color_map = {'ok': OK, 'warn': WARN, 'error': ERR}
            icon_map = {'ok': '●', 'warn': '▲', 'error': '✖'}
            for c in self.repair_audit['checks']:
                row = tk.Frame(self.repair_list, bg=CARD, padx=12, pady=6)
                row.pack(fill='x', pady=3)
                head = tk.Frame(row, bg=CARD)
                head.pack(fill='x')
                tk.Label(head, text=icon_map[c['status']], fg=color_map[c['status']], bg=CARD, font=('Segoe UI', 11, 'bold')).pack(side='left')
                tk.Label(head, text=c['title'], fg=FG, bg=CARD, font=('Segoe UI', 10, 'bold')).pack(side='left', padx=8)
                if c['status'] != 'ok' and c.get('auto_fixable'):
                    tk.Label(head, text=_tr('rep.autofix_badge'), fg=OK, bg=CARD, font=('Segoe UI', 8)).pack(side='right')
                tk.Label(row, text=c['detail'], fg=MUTED, bg=CARD, font=('Segoe UI', 9), justify='left', wraplength=780, anchor='w').pack(fill='x')
                if c['status'] != 'ok' and c.get('fix_hint'):
                    tk.Label(row, text='→ ' + c['fix_hint'], fg=WARN if c['status'] == 'warn' else '#FCA5A5', bg=CARD,
                             font=('Segoe UI', 9), justify='left', wraplength=780, anchor='w').pack(fill='x', pady=(2, 0))

        def _run_repair_async(self):
            if self.busy:
                return
            if not self.project_root:
                self.log(_tr('rep.log_need_repo'))
                return
            root_snap = self.project_root
            repo_gen = self._repo_gen
            self._repair_gen += 1
            rep_gen = self._repair_gen
            self.repair_audit = {}
            self._paint_repair()
            self.log(_tr('rep.log_scan_start'))

            def _work():
                try:
                    audit = self.setup_mod.run_repair_audit(project_root=root_snap)

                    def _apply():
                        if repo_gen != self._repo_gen or rep_gen != self._repair_gen:
                            return
                        self.repair_audit = audit
                        self._paint_repair()

                    self._ui_call(_apply)
                    s = audit['summary']
                    self.log(_tr('rep.log_scan_done', ok=s['ok'], warn=s['warn'], error=s['error']))
                except Exception as exc:
                    self.log(_tr('rep.log_scan_err', exc=exc))

            threading.Thread(target=_work, daemon=True).start()

        def _apply_repair_async(self):
            if self.busy or not self.project_root:
                return
            if not messagebox.askyesno(_tr('rep.confirm_title'), _tr('rep.confirm_msg')):
                return
            root_snap = self.project_root
            repo_gen = self._repo_gen
            self._repair_gen += 1
            rep_gen = self._repair_gen
            self.busy = True
            self.repair_scan_btn.configure(state='disabled')
            self.log(_tr('rep.log_fix_start'))

            def _finished():
                self.busy = False
                try:
                    btn = getattr(self, 'repair_scan_btn', None)
                    if btn is not None and getattr(btn, 'winfo_exists', lambda: True)():
                        btn.configure(state='normal')
                except Exception:
                    pass

            def _work():
                try:
                    res = self.setup_mod.run_repair_fix(project_root=root_snap, apply=True)
                    for a in res.get('actions', []):
                        self.log('✔ ' + a)
                    for e in res.get('errors', []):
                        self.log('✖ ' + e)
                    if not res.get('actions') and not res.get('errors'):
                        self.log(_tr('rep.log_fix_none'))

                    def _apply():
                        if repo_gen == self._repo_gen and rep_gen == self._repair_gen:
                            self.repair_audit = res['audit_after']
                            self._paint_repair()

                    self._ui_call(_apply)
                except Exception as exc:
                    self.log(_tr('rep.log_fix_err', exc=exc))
                    self._ui_call(lambda msg=str(exc): messagebox.showerror(_tr('rep.err_title'), msg))
                finally:
                    self._ui_call(_finished)

            threading.Thread(target=_work, daemon=True).start()

        def _copy_repair_report(self):
            if not self.repair_audit:
                messagebox.showinfo(_tr('rep.no_report_title'), _tr('rep.no_report_msg'))
                return
            self.root.clipboard_clear()
            self.root.clipboard_append(self.setup_mod.format_repair_report(self.repair_audit))
            self.log(_tr('rep.log_copied'))

        def _verify_bridge_started(self, root: Path) -> tuple[bool, str]:
            """Verify Bridge actually started with a short retry window for cold startup (R14-60 / R15-38 / R15-39)."""
            transient_msgs = {
                _tr('vb.no_status'),
                _tr('vb.pid_dead'),
                _tr('vb.https_unreachable'),
                _tr('vb.unreadable_status'),
            }
            ok, msg = verify_bridge_started(root, self.setup_mod)
            for _ in range(11):
                if ok or msg not in transient_msgs:
                    break
                time.sleep(0.5)
                ok, msg = verify_bridge_started(root, self.setup_mod)
            return ok, msg

        def _render_step_done(self):
            card = tk.Frame(self.content, bg=CARD, padx=16, pady=14)
            card.pack(fill='both', expand=True)
            self.done_headline_lbl = tk.Label(
                card,
                text=_tr('s5.checking_state'),
                fg=FG, bg=CARD, justify='left', wraplength=760, font=('Segoe UI', 10, 'bold'),
            )
            self.done_headline_lbl.pack(anchor='w', pady=(0, 8))
            self.done_checklist_frame = tk.Frame(card, bg=CARD)
            self.done_checklist_frame.pack(fill='x', pady=(0, 10))

            btn_bar = tk.Frame(card, bg=CARD)
            btn_bar.pack(fill='x', pady=(0, 6))
            tk.Button(
                btn_bar, text=_tr('s5.btn_start_now'), command=self._start_bridge_bg,
                bg=OK, fg='#052E16', relief='flat', padx=14, pady=7, font=('Segoe UI', 10, 'bold'),
            ).pack(side='left', padx=(0, 8))
            tk.Button(
                btn_bar, text=_tr('s5.btn_check_conn'), command=self._check_done_connection_async,
                bg=ACCENT, fg='#FFFFFF', relief='flat', padx=14, pady=7, font=('Segoe UI', 10),
            ).pack(side='left')
            self.done_conn_lbl = tk.Label(
                card, text=_tr('s5.checking_https'),
                fg=MUTED, bg=CARD, justify='left', wraplength=760, font=('Segoe UI', 9),
            )
            self.done_conn_lbl.pack(anchor='w', pady=(4, 8))
            self.done_rollback_frame = tk.Frame(card, bg=CARD)
            self.done_rollback_frame.pack(fill='x', pady=(2, 0))
            self._check_done_connection_async()

        def _paint_done_summary(self, doc: dict, approved_devices: int, has_legacy_backups: bool, autostart_registered: bool = False):
            if self.step != 4 or not hasattr(self, 'done_checklist_frame'):
                return
            try:
                if not self.done_checklist_frame.winfo_exists():
                    return
            except Exception:
                return
            for w in self.done_checklist_frame.winfo_children():
                w.destroy()
            level_colors = {'ok': OK, 'warn': WARN, 'err': ERR}
            summary_items, all_required_ok = build_done_summary(
                doc,
                approved_devices,
                autostart_registered=autostart_registered,
                autostart_failed=bool(getattr(self, '_autostart_failed', False)),
            )
            items = [(lbl, txt, level_colors.get(lvl, WARN)) for lbl, txt, lvl in summary_items]
            if hasattr(self, 'done_headline_lbl') and self.done_headline_lbl.winfo_exists():
                if all_required_ok:
                    self.done_headline_lbl.configure(text=_tr('s5.headline_all_ok'), fg=OK)
                elif doc.get('configuration_ready') and doc.get('bridge_state') == 'connected':
                    self.done_headline_lbl.configure(text=_tr('s5.headline_ready_pair'), fg=OK)
                elif doc.get('configuration_ready') and doc.get('bridge_state') == 'waiting_for_hermes':
                    self.done_headline_lbl.configure(text=_tr('s5.headline_waiting_hermes'), fg=WARN)
                elif doc.get('configuration_ready'):
                    self.done_headline_lbl.configure(text=_tr('s5.headline_bridge_offline'), fg=ERR)
                else:
                    self.done_headline_lbl.configure(text=_tr('s5.headline_incomplete'), fg=WARN)
            for label, status_txt, color in items:
                r = tk.Frame(self.done_checklist_frame, bg=BG, padx=10, pady=4)
                r.pack(fill='x', pady=2)
                tk.Label(r, text='●', fg=color, bg=BG, font=('Segoe UI', 10, 'bold')).pack(side='left')
                tk.Label(r, text=label, fg=FG, bg=BG, font=('Segoe UI', 9, 'bold'), width=36, anchor='w').pack(side='left', padx=(6, 4))
                tk.Label(r, text=status_txt, fg=color, bg=BG, font=('Segoe UI', 9), anchor='w').pack(side='left')
            if hasattr(self, 'done_rollback_frame') and self.done_rollback_frame.winfo_exists():
                for w in self.done_rollback_frame.winfo_children():
                    w.destroy()
                if has_legacy_backups:
                    tk.Button(
                        self.done_rollback_frame,
                        text=_tr('s5.btn_rollback'),
                        command=self._rollback_last,
                        bg='#7F1D1D', fg=FG, relief='flat', padx=14, pady=6, font=('Segoe UI', 9),
                    ).pack(anchor='w', pady=2)
                else:
                    tk.Label(
                        self.done_rollback_frame,
                        text=_tr('s5.stock_footer'),
                        fg=MUTED, bg=CARD, justify='left', wraplength=760, font=('Segoe UI', 8),
                    ).pack(anchor='w', pady=2)

        def _update_done_conn_status(self, text: str, color: str):
            if self.step != 4 or not hasattr(self, 'done_conn_lbl'):
                return
            try:
                if self.done_conn_lbl.winfo_exists():
                    self.done_conn_lbl.configure(text=text, fg=color)
            except Exception:
                pass

        def _check_done_connection_async(self):
            if not self.project_root:
                self.log(_tr('err.missing_project_msg'))
                return
            root_snap = self.project_root
            repo_gen = self._repo_gen
            step_gen = self._step_gen
            self._done_check_gen += 1
            check_gen = self._done_check_gen

            def _current():
                return (repo_gen, step_gen, check_gen) == (self._repo_gen, self._step_gen, self._done_check_gen)

            self._update_done_conn_status(_tr('s5.checking_https_dot'), MUTED)
            self.log(_tr('s5.log_check_https'))

            def _work():
                try:
                    cfg_info = self.setup_mod._inspect_desktop_app_config(root_snap, self.setup_mod._resolve_bridge_python(root_snap))
                    cfg_raw = cfg_info.get('config') if cfg_info.get('valid') else None
                    level_colors = {'ok': OK, 'warn': WARN, 'err': ERR}
                    bridge_url = None
                    if isinstance(cfg_raw, dict) and str(cfg_raw.get('hostname') or '').strip():
                        host = str(cfg_raw['hostname']).strip()
                        port = int(cfg_raw.get('port') or 8443)
                        bridge_url = f'https://{host}:{port}/mobile/v1/health'
                    doc = self.setup_mod.run_doctor(project_root=root_snap, bridge_url=bridge_url)
                    status_text, status_level = format_bridge_health_status(cfg_raw, lambda _: doc.get('bridge_health') or {})
                    status_color = level_colors.get(status_level, WARN)
                    approved = 0
                    db_path = root_snap / '.private' / 'bridge' / 'metadata.sqlite3'
                    if db_path.is_file() and not self.setup_mod._is_reparse_or_link(db_path):
                        try:
                            import sqlite3
                            con = sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=3)
                            try:
                                approved = int(con.execute("SELECT COUNT(*) FROM devices WHERE status='approved'").fetchone()[0] or 0)
                            finally:
                                con.close()
                        except Exception:
                            approved = 0
                    st_info = self.setup_mod.run_status(project_root=root_snap)
                    has_legacy = bool(st_info.get('backups'))
                    auto_reg = is_bridge_autostart_registered()

                    def _apply():
                        if not _current():
                            return
                        self.last_doctor = doc
                        self._update_done_conn_status(status_text, status_color)
                        self._paint_done_summary(doc, approved, has_legacy, autostart_registered=auto_reg)
                        self.log(status_text)

                    self._ui_call(_apply)
                except Exception as exc:
                    err_text = _tr('s5.log_check_err', exc=exc)

                    def _error():
                        if _current():
                            self._update_done_conn_status(err_text, ERR)
                            self.log(err_text)

                    self._ui_call(_error)

            threading.Thread(target=_work, daemon=True).start()

        def _start_bridge_bg(self):
            if not self.project_root or self._bridge_starting:
                return
            root_snap = self.project_root
            launcher = root_snap / 'tools' / 'Start-HermesBridge.ps1'
            if not launcher.is_file() or self.setup_mod._has_reparse_between(root_snap, launcher):
                messagebox.showerror(_tr('err.missing_script_title'), _tr('err.missing_script_msg', launcher=launcher))
                return
            self._bridge_starting = True
            self.log(_tr('sb.log_start'))

            def _work():
                try:
                    sys_root = os.environ.get('SYSTEMROOT') or r'C:\Windows'
                    ps_exe = str(Path(sys_root) / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe')
                    proc = subprocess.run(
                        [ps_exe, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(launcher), '-Background', '-ReplaceRunning'],
                        cwd=str(root_snap),
                        capture_output=True,
                        text=True,
                        timeout=25,
                        check=False,
                        **_NO_WINDOW_KW,
                    )
                    if proc.returncode != 0:
                        detail = (proc.stderr or proc.stdout).strip() or _tr('sb.exit_code', rc=proc.returncode)
                        self.log(_tr('sb.log_err', detail=detail))
                        self._ui_call(lambda d=detail: messagebox.showerror(_tr('sb.err_title'), d))
                        return
                    ok_st, msg = self._verify_bridge_started(root_snap)
                    self.log(msg)
                    if ok_st:
                        self._ui_call(lambda m=msg: messagebox.showinfo(_tr('sb.ok_title'), m))
                    else:
                        self._ui_call(lambda m=msg: messagebox.showwarning(_tr('sb.warn_title'), m))
                except Exception as exc:
                    self.log(_tr('sb.log_err', detail=exc))
                    self._ui_call(lambda m=str(exc): messagebox.showerror(_tr('common.error'), m))
                finally:
                    self._ui_call(lambda: setattr(self, '_bridge_starting', False))

            threading.Thread(target=_work, daemon=True).start()

        def _rollback_last(self):
            if not self.project_root:
                return
            st = self.setup_mod.run_status(project_root=self.project_root)
            backups = st.get('backups') or []
            if not backups:
                messagebox.showinfo(_tr('s5.no_backup_title'), _tr('s5.no_backup_msg'))
                return
            latest = Path(backups[0]['backup_dir'])
            if not messagebox.askyesno(_tr('s5.rollback_confirm_title'), _tr('s5.rollback_confirm_msg', name=latest.name)):
                return
            try:
                self.setup_mod.run_rollback(backup_dir=latest, apply=True)
                self.log(_tr('s5.log_rollback_ok', name=latest.name))
                messagebox.showinfo(_tr('s5.rollback_done_title'), _tr('s5.rollback_done_msg'))
            except Exception as exc:
                self.log(_tr('s5.log_rollback_err', exc=exc))
                messagebox.showerror(_tr('common.error'), str(exc))

    return WizardApp


def launch_gui(start_step: int = 0, auto_pair: bool = False, lang: str | None = None) -> int:
    import tkinter as tk

    root = tk.Tk()
    _wizard_app_class()(root, initial_step=start_step, auto_generate_pair=auto_pair, lang=lang)
    root.mainloop()
    return 0


if __name__ == '__main__':
    import argparse as _argparse
    _p = _argparse.ArgumentParser(description='Hermes Mobile PC Wizard & Pairing UI')
    _p.add_argument('--pair', action='store_true', help='Open directly on the phone pairing screen and generate a QR invite')
    _p.add_argument('--lang', choices=SUPPORTED_LANGUAGES, default=None, help='UI language (default: saved preference or en)')
    _a = _p.parse_args()
    raise SystemExit(launch_gui(start_step=3 if _a.pair else 0, auto_pair=bool(_a.pair), lang=_a.lang))
