"""Local explicit operator entry; integration must supply live ownership authority."""
import argparse
import json
import sys
from pathlib import Path

from .exports import ExportError, PublishedExports


def main(argv=None, *, authority=None):
    parser = argparse.ArgumentParser(description='Jawna lokalna publikacja pliku Exports')
    for name in ('data-dir', 'profile', 'device', 'session', 'file', 'sha256'):
        parser.add_argument('--'+name, required=True)
    parser.add_argument('--confirm-owner-export', action='store_true', required=True)
    args = parser.parse_args(argv)
    service = None
    try:
        if authority is None:
            from .export_control import publish_local
            ref = publish_local(Path(args.data_dir), args.profile, {
                'op': 'publish', 'basename': args.file, 'device': args.device,
                'session': args.session, 'expected_sha256': args.sha256,
                'explicitconfirmation': args.confirm_owner_export,
            })
            print(json.dumps(ref))
            return 0
        store, authorize = authority(args.profile)
        if store.profile != args.profile:
            raise ExportError('profile_mismatch')
        service = PublishedExports(store, Path(args.data_dir), authorize=authorize)
        ref = service.publish(args.file, args.device, args.session, args.sha256, authorize)
        print(json.dumps(ref))
        return 0
    except Exception:
        print('authority_unavailable', file=sys.stderr)
        return 2
    finally:
        if service is not None:
            service.close()


if __name__ == '__main__':
    raise SystemExit(main())
