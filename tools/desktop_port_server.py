"""Standalone entrypoint for Hermes Mobile Bridge (--app-config desktop/desktop-app.json).

No Core/Windows lifecycle mutations, no hardcoded hostnames or legacy SDK fallbacks.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


if __name__ == '__main__':
    try:
        parser = argparse.ArgumentParser(description='Hermes Mobile Bridge listener; no Core lifecycle actions')
        parser.add_argument('--app-config', type=Path, required=True, help='Path to desktop/desktop-app.json')
        parser.add_argument('--desktop-stdio', action='store_true')
        parser.add_argument('--follow-hermes', action='store_true', help='Start Bridge only while stock Hermes Desktop is running and close port on exit (default standalone)')
        parser.add_argument('--keep-alive', action='store_true', help='Keep Bridge listener open even when stock Hermes Desktop is closed')
        args = parser.parse_args()
        if not args.desktop_stdio:
            if sys.stdout is None:
                sys.stdout = open(os.devnull, 'w', encoding='utf-8')
            if sys.stderr is None:
                sys.stderr = open(os.devnull, 'w', encoding='utf-8')
        bridge_src = ROOT / 'bridge' / 'src'
        import stat as _stat
        for cur in (*reversed(bridge_src.parents), bridge_src):
            info = cur.lstat()
            if _stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400):
                raise ValueError(f'Refused symlink/reparse path: {cur}')
        sys.path.insert(0, str(bridge_src))
        from hermes_mobile_bridge.desktop_app import serve, serve_following_hermes
        if not args.desktop_stdio and not args.keep_alive:
            asyncio.run(serve_following_hermes(args.app_config))
        else:
            asyncio.run(serve(args.app_config, desktop_stdio=args.desktop_stdio))
    except Exception as exc:
        # A failed launch may be a duplicate. Only the process holding the
        # instance lock may replace the shared status. Report this failure to its caller.
        if sys.stdout is not None:
            print(json.dumps({
                'result': 'refused',
                'error_type': type(exc).__name__,
                'Core_or_Windows_action': False,
                'automatic_retry': False,
            }), flush=True)
        raise SystemExit(3)
