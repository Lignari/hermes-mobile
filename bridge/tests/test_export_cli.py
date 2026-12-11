import pytest

from hermes_mobile_bridge import export_cli


def test_confirmation_required():
    with pytest.raises(SystemExit):
        export_cli.main(['--data-dir', 'not-used', '--profile', 'default', '--device', 'x', '--session', 's', '--file', 'x.txt', '--sha256', '0'*64])


def test_unconfigured_authority_fails_closed(capsys):
    result = export_cli.main(['--data-dir', 'not-used', '--profile', 'default', '--device', 'x', '--session', 's', '--file', 'x.txt', '--sha256', '0'*64, '--confirm-owner-export'])
    assert result == 2
    assert 'authority_unavailable' in capsys.readouterr().err


def test_cli_fixture_publication_only(tmp_path, monkeypatch, capsys):
    import hashlib
    import json
    import uuid

    from hermes_mobile_bridge import exports
    monkeypatch.setattr(exports, 'PROJECT_ROOT', tmp_path)
    monkeypatch.setattr(exports, 'SOURCE_ROOT', tmp_path / 'Exports')
    exports.SOURCE_ROOT.mkdir()
    (exports.SOURCE_ROOT / 'operator.txt').write_bytes(b'local operator fixture')
    device = str(uuid.uuid4())
    class FixtureStore:
        profile = 'default'
        def approved_device(self, d, p):
            return d == device and p == self.profile
    def authority(profile):
        return FixtureStore(), lambda d, s, p: d == device and s == 'session-123' and p == profile
    args = ['--data-dir', str(tmp_path / 'copies'), '--profile', 'default', '--device', device, '--session', 'session-123', '--file', 'operator.txt', '--sha256', hashlib.sha256(b'local operator fixture').hexdigest(), '--confirm-owner-export']
    assert export_cli.main(args, authority=authority) == 0
    ref = json.loads(capsys.readouterr().out)
    assert ref['status'] == 'published_local'
    assert ref['hermes_accepted'] is False
