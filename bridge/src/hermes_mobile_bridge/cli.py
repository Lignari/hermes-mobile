"""Local PC administration. No HTTP admin plane, no Hermes credentials discovery."""
import argparse
import ipaddress
import json
import os
import re
import ssl
from datetime import UTC
from pathlib import Path

from .installation_options import resolve_ota_directory
from .store import Store


def configuration():
    return {
        'backend_url': os.environ.get('HERMES_MOBILE_BACKEND_URL', ''),
        'backend_token_file': os.environ.get('HERMES_MOBILE_BACKEND_TOKEN_FILE', ''),
        'cert': os.environ.get('HERMES_MOBILE_TLS_CERT', ''),
        'key': os.environ.get('HERMES_MOBILE_TLS_KEY', ''),
        'hostname': os.environ.get('HERMES_MOBILE_TLS_HOSTNAME', ''),
    }


def validate_server(host, config):
    if not config['cert'] or not config['key']:
        raise ValueError('TLS certificate and key required via bridge environment')
    address = ipaddress.ip_address(host)
    if address not in ipaddress.ip_network('100.64.0.0/10'):
        raise ValueError('production bind must be an explicit tailnet IPv4 address')
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(config['cert'], config['key'])
    # Validate current validity and identity; no self-signed exception on the mobile client.
    from datetime import datetime

    from cryptography import x509
    cert = x509.load_pem_x509_certificate(Path(config['cert']).read_bytes())
    now = datetime.now(UTC)
    if not cert.not_valid_before_utc <= now <= cert.not_valid_after_utc:
        raise ValueError('TLS certificate expired or not yet valid')
    names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    hostname = config.get('hostname', '')
    if hostname:
        if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*\.ts\.net', hostname):
            raise ValueError('an explicit tailnet .ts.net hostname is required')
        if hostname not in names.get_values_for_type(x509.DNSName):
            raise ValueError('TLS certificate SAN must match the configured hostname')
    elif address not in names.get_values_for_type(x509.IPAddress):
        raise ValueError('TLS certificate needs bind IP SAN or explicit tailnet TLS hostname')


def stock_application(store, files_root, expected_profile_id, *,
                      allow_mutations=True, allow_images=True,
                      notification_hub=None, voice_inbox=None,
                      control_transport=None, pc_id=None,
                      tls_cert_path=None, started_at_mono=None):
    """Zero-patch Stock Hermes backend application factory (backend_mode='stock')."""
    from .api import create_app
    from .stock_backend import StockHermesBackend

    if store.profile != 'default' or not isinstance(expected_profile_id, str) or not expected_profile_id:
        raise ValueError('default profile and literal canonical home required')
    if allow_images and not allow_mutations:
        raise ValueError('images require explicit mutation consent')
    backend = StockHermesBackend(
        expected_profile_id,
        profile=store.profile,
        allow_mutations=allow_mutations,
        allow_images=allow_images,
        control_transport=control_transport,
        pc_id=pc_id,
    )
    options = {
        'notification_hub': notification_hub,
        'ota_dir': resolve_ota_directory(Path(__file__).resolve().parents[3]),
        'tls_cert_path': tls_cert_path,
        'started_at_mono': started_at_mono,
    }
    if voice_inbox is not None:
        options['voice_inbox'] = voice_inbox
    return create_app(store, backend, files_root, **options)


def _read_safe_app_config_json(cfg_path: Path) -> dict | None:
    """Safely read desktop-app.json rejecting symlinks/reparse points, hardlinks, and >64 KiB files."""
    import stat as _stat
    from .stock_control import StockControlError, _guard_no_reparse_or_link

    try:
        _guard_no_reparse_or_link(cfg_path)
        l_st = cfg_path.lstat()
        if (
            _stat.S_ISLNK(l_st.st_mode)
            or bool(getattr(l_st, 'st_file_attributes', 0) & 0x400)
            or not _stat.S_ISREG(l_st.st_mode)
            or l_st.st_nlink != 1
            or l_st.st_size > 65536
        ):
            return None
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(str(cfg_path), flags)
        try:
            f_st = os.fstat(fd)
            if (
                not _stat.S_ISREG(f_st.st_mode)
                or f_st.st_nlink != 1
                or f_st.st_size > 65536
                or (f_st.st_dev, f_st.st_ino) != (l_st.st_dev, l_st.st_ino)
            ):
                return None
            raw_bytes = os.read(fd, 65537)
            if len(raw_bytes) > 65536:
                return None
        finally:
            os.close(fd)
        raw = json.loads(raw_bytes.decode('utf-8'))
        return raw if isinstance(raw, dict) else None
    except (OSError, ValueError, UnicodeDecodeError, StockControlError):
        return None


def _resolve_local_profiles_pc(data_dir: Path, profile: str, *,
                               app_config: Path | None = None,
                               hermes_home: str | None = None,
                               allow_auto_app_config: bool = True) -> str:
    """Resolve random per-install PC identity (with one-time legacy migration) for local_profile_grants."""
    from .stock_control import load_or_create_pc_identity

    legacy_home: str | None = hermes_home
    if not legacy_home:
        cfg_path = app_config
        if cfg_path is None and allow_auto_app_config:
            default_data = Path(__file__).resolve().parents[3] / '.private' / 'bridge'
            if data_dir.resolve(strict=False) == default_data.resolve(strict=False):
                candidate = Path(__file__).resolve().parents[3] / 'desktop' / 'desktop-app.json'
                if candidate.is_file():
                    cfg_path = candidate
        if cfg_path is not None:
            raw = _read_safe_app_config_json(cfg_path)
            if isinstance(raw, dict) and raw.get('expected_profile_id'):
                legacy_home = str(raw['expected_profile_id'])

    pc_id, legacy_pc = load_or_create_pc_identity(data_dir, legacy_home=legacy_home)
    db_path = data_dir / 'metadata.sqlite3'
    if legacy_pc and legacy_pc != pc_id and db_path.is_file():
        st = Store(db_path, profile)
        try:
            st.migrate_pc_identity(legacy_pc, pc_id)
        finally:
            st.close()
    return pc_id


def main(argv=None):
    parser = argparse.ArgumentParser(description='Hermes Mobile PC bridge administration')
    parser.add_argument('--data-dir', type=Path,
                        default=Path(os.environ.get('HERMES_MOBILE_DATA_DIR') or
                            (Path(__file__).resolve().parents[3] / '.private' / 'bridge')))
    parser.add_argument('--profile', default='default')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('doctor')
    st_cmd = sub.add_parser('status')
    st_cmd.add_argument('--app-config', type=Path, default=None)
    st_cmd.add_argument('--hermes-home', type=str, default=None)
    st_cmd.add_argument('--no-auto-app-config', action='store_true', default=False)
    pair = sub.add_parser('pair', help='Create an invitation on this PC')
    pair.add_argument('--trusted', action='store_true', default=True, help='Trust an installation key until revoked (default)')
    pair.add_argument('--legacy', action='store_true', help='Use legacy refresh-token pairing without installation key (deprecated)')
    pair.add_argument('--migrate-device', help='Preserve the selected approved legacy device ID')
    approve = sub.add_parser('approve-pairing')
    approve.add_argument('pairing_id')
    approve.add_argument('--fingerprint', help='Compare the installation key displayed by Android')
    sub.add_parser('revoke').add_argument('pairing_id')
    grant_lp = sub.add_parser(
        'grant-local-profiles',
        help='Allow this paired installation full access (read, send, approvals, attachments) to all current and future local profiles on this PC',
    )
    grant_lp.add_argument('device_id')
    grant_lp.add_argument('--app-config', type=Path, default=None)
    grant_lp.add_argument('--hermes-home', type=str, default=None)
    grant_lp.add_argument('--no-auto-app-config', action='store_true', default=False)
    sub.add_parser('revoke-local-profiles', help='Remove only the extra local profiles access').add_argument('device_id')
    apk_qr_sub = sub.add_parser('issue-apk-qr', help='Mint a 2-minute one-time Tailscale APK download token')
    apk_qr_sub.add_argument('--expected-sha256', default=None, help='Bind token to exact APK SHA-256')
    apk_qr_sub.add_argument('--ota-dir', type=Path, default=None, help='Validate local OTA directory and bind its APK SHA-256')
    apk_qr_sub.add_argument('--max-uses', type=int, default=1, help='Maximum download uses (default 1)')
    sub.add_parser('backup').add_argument('destination', type=Path)
    prune_sub = sub.add_parser(
        'prune-submitted-artifacts',
        help='Prune encrypted submitted attachment blobs older than the specified age to reclaim staging quota',
    )
    prune_sub.add_argument('--older-than-hours', type=float, default=168.0)
    serve = sub.add_parser('serve')
    serve.add_argument('--host', default=os.environ.get('HERMES_MOBILE_BIND', ''))
    serve.add_argument('--port', type=int, default=8443)
    args = parser.parse_args(argv)
    config = configuration()
    if args.command == 'doctor':
        print(json.dumps({'python_supported': True,
                          'backend_configured': bool(config['backend_url'] and
                                                     config['backend_token_file']),
                          'tls_configured': bool(config['cert'] and config['key']),
                          'push_configured': True, 'push_transport': 'direct_ws',
                          'audio_on_pc': False}))
        return 0
    if args.command == 'serve':
        try:
            validate_server(args.host, config)
            if not 1 <= args.port <= 65535:
                raise ValueError('invalid port')
        except (ValueError, OSError, ssl.SSLError):
            parser.error('TLS/bind configuration invalid')
    args.data_dir.mkdir(parents=True, exist_ok=True)
    if args.command == 'backup':
        if args.destination.exists():
            parser.error('backup destination already exists')
        try:
            Store.backup_file(args.data_dir / 'metadata.sqlite3', args.destination)
        except FileNotFoundError as exc:
            parser.error(str(exc))
        print(json.dumps({'backup_created': True}))
        return 0
    store = Store(args.data_dir / 'metadata.sqlite3', args.profile)
    try:
        if args.command == 'pair':
            # Invitation is intentionally displayed once on the trusted PC for QR/manual transfer.
            use_trusted = bool(args.trusted and not args.legacy)
            print(json.dumps({'pair_token': store.invite(trusted=use_trusted, target_device=args.migrate_device), 'expires_in': 120,
                              'requires_pc_confirmation': True, 'trusted': use_trusted}))
        elif args.command == 'approve-pairing':
            store.approve_pairing(args.pairing_id, args.fingerprint)
            print(json.dumps({'approved': args.pairing_id}))
        elif args.command == 'revoke':
            try:
                revoked_id = store.revoke(args.pairing_id)
            except KeyError:
                parser.error('device or pairing not found')
            print(json.dumps({'revoked': revoked_id, 'requested': args.pairing_id}))
        elif args.command in ('grant-local-profiles', 'revoke-local-profiles'):
            granted = args.command == 'grant-local-profiles'
            pc = (
                _resolve_local_profiles_pc(
                    args.data_dir,
                    args.profile,
                    app_config=getattr(args, 'app_config', None),
                    hermes_home=getattr(args, 'hermes_home', None),
                    allow_auto_app_config=not getattr(args, 'no_auto_app_config', False),
                )
                if granted
                else None
            )
            store.set_local_profiles(args.device_id, pc=pc)
            print(json.dumps({'device_id': args.device_id, 'local_profiles_granted': granted}))
        elif args.command == 'issue-apk-qr':
            expected_sha = args.expected_sha256
            extra_meta: dict[str, object] = {}
            if args.ota_dir is not None:
                from .app_updates import AppUpdateStore

                manifest = AppUpdateStore(args.ota_dir)._local_latest()
                if not manifest.get('available') or not manifest.get('apk_sha256'):
                    parser.error('No verified local OTA APK found in --ota-dir')
                expected_sha = str(manifest['apk_sha256'])
                extra_meta = {
                    'version_name': manifest.get('version_name', ''),
                    'version_code': manifest.get('version_code', 0),
                    'apk_sha256': expected_sha,
                }
            issued = store.issue_apk_bootstrap_token(
                max_uses=args.max_uses,
                expected_sha256=expected_sha,
            )
            print(json.dumps({**issued, **extra_meta}))
        elif args.command == 'prune-submitted-artifacts':
            import math
            from .staging import Staging

            hours = args.older_than_hours
            if not math.isfinite(hours) or hours < 0:
                parser.error('--older-than-hours must be a finite number >= 0')
            art_dir = args.data_dir / 'artifacts'
            removed = 0
            if art_dir.is_dir():
                protected: set[str] = set()
                with store.lock:
                    mat_exists = store.db.execute(
                        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='materialized_attachments_v1'"
                    ).fetchone()
                    int_exists = store.db.execute(
                        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='addressed_text_intents_v1'"
                    ).fetchone()
                    if mat_exists and int_exists:
                        mat_cols = {r['name'] for r in store.db.execute('PRAGMA table_info(materialized_attachments_v1)')}
                        if 'submission_id' in mat_cols:
                            for r in store.db.execute(
                                'SELECT m.artifact_id, i.result_json '
                                'FROM materialized_attachments_v1 m '
                                'LEFT JOIN addressed_text_intents_v1 i '
                                'ON i.device = m.device AND i.submission_id = m.submission_id'
                            ).fetchall():
                                aid = str(r['artifact_id'] or '')
                                if not aid:
                                    continue
                                st = None
                                if r['result_json']:
                                    try:
                                        st = json.loads(r['result_json']).get('status')
                                    except Exception:
                                        st = None
                                if st != 'terminal':
                                    protected.add(aid)
                staging = Staging(
                    store,
                    art_dir,
                    quota_bytes=100 * 1024 * 1024,
                    quota_files=100,
                    ttl_seconds=86400,
                )
                removed = staging.prune_submitted(
                    older_than_seconds=hours * 3600.0,
                    protected_ids=protected,
                )
            with store.transaction() as db:
                for tbl in ('addressed_uploads_v1', 'materialized_attachments_v1'):
                    exists = db.execute(
                        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?",
                        (tbl,),
                    ).fetchone()
                    if exists:
                        db.execute(f'DELETE FROM {tbl} WHERE artifact_id NOT IN (SELECT id FROM artifacts)')
            print(json.dumps({'pruned_submitted_artifacts': removed, 'older_than_hours': hours}))
        elif args.command == 'status':
            rows = store.db.execute('SELECT id,name,status FROM devices WHERE profile=?',
                                    (store.profile,)).fetchall()
            status = {'profile': store.profile, 'devices': [dict(r) for r in rows]}
            if store.profile == 'default':
                try:
                    pc = _resolve_local_profiles_pc(
                        args.data_dir,
                        store.profile,
                        app_config=getattr(args, 'app_config', None),
                        hermes_home=getattr(args, 'hermes_home', None),
                        allow_auto_app_config=not getattr(args, 'no_auto_app_config', False),
                    )
                except (OSError, ValueError):
                    pc = None
                for device in status['devices']:
                    device['local_profiles_granted'] = store.local_profiles_revision(device['id'], pc) is not None
            pending = store.device_keys.management_status()
            if pending:
                status['pending_device_keys'] = pending
            print(json.dumps(status))
        elif args.command == 'serve':
            import stat as _stat
            import uvicorn

            from .api import create_app
            from .desktop_app import install_host_guard
            from .hermes_adapter import HermesBackend
            from .notifications import DirectNotificationHub
            from .secrets import protect
            hub = DirectNotificationHub()
            token = ''
            if config['backend_token_file']:
                tok_path = Path(config['backend_token_file'])
                info = tok_path.lstat()
                if _stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400):
                    raise PermissionError('refused symlinked backend token file')
                raw_bytes = tok_path.read_bytes()
                if os.name == 'nt':
                    token = protect(raw_bytes, decrypt=True).decode('utf-8').strip()
                else:
                    token = raw_bytes.decode('utf-8').strip()
            backend = HermesBackend(url=config['backend_url'], token=token, profile=args.profile)
            app = create_app(store, backend, args.data_dir / 'artifacts', notification_hub=hub)
            allowed = {args.host.lower(), f'{args.host.lower()}:{args.port}'}
            if config.get('hostname'):
                hn = config['hostname'].lower()
                allowed.update({hn, f'{hn}:{args.port}'})
            install_host_guard(app, allowed)
            uv_cfg = uvicorn.Config(app, host=args.host, port=args.port, ssl_certfile=config['cert'],
                        ssl_keyfile=config['key'], ssl_version=ssl.PROTOCOL_TLS_SERVER,
                        proxy_headers=False, access_log=False, log_level='warning',
                        # OkHttp keeps idle connections for 300 s. Keep the server
                        # above that boundary without retrying non-idempotent calls.
                        workers=1, ws_max_size=8*1024*1024, ws_max_queue=16,
                        timeout_keep_alive=305)
            uv_cfg.load()
            if uv_cfg.ssl is not None and hasattr(ssl, 'TLSVersion'):
                uv_cfg.ssl.minimum_version = ssl.TLSVersion.TLSv1_3
            uvicorn.Server(uv_cfg).run()
    except (PermissionError, ValueError, OSError):
        parser.error('operation refused; inspect bridge-owned configuration on PC')
    finally:
        store.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
