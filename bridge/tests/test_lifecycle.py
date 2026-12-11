"""Windows-only, isolated cooperative lifecycle tests; no live bridge access."""
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

PIN = {'instance_id': 'fixture', 'profile_id': 'fixture-default', 'authority_epoch': 31}


def test_real_event_sets_only_own_server_exit_and_cleans_descriptor(tmp_path):
    from hermes_mobile_bridge import lifecycle
    server = SimpleNamespace(should_exit=False)
    path = tmp_path / 'lifecycle.json'
    with lifecycle.Lifecycle(server, path, tmp_path, PIN, 'default', False) as owner:
        value = lifecycle.read_descriptor(path, tmp_path)
        assert value['pid'] == os.getpid()
        assert type(value['creation_filetime']) is int
        assert value['creation_filetime'] > 0
        assert value['approved_runtime'] == PIN
        assert value['event_name'].startswith('Local\\HermesMobileBridge-')
        kernel = lifecycle.kernel32()
        assert kernel.SetEvent(owner.event)
        assert owner.observed.wait(2)
        assert server.should_exit is True
    assert not path.exists()
    assert not owner.thread.is_alive()


@pytest.mark.parametrize('kind', ['outside', 'relative', 'parent', 'ads', 'directory', 'hardlink'])
def test_descriptor_unsafe_paths_refused(tmp_path, kind):
    from hermes_mobile_bridge import lifecycle
    path = tmp_path / 'lifecycle.json'
    if kind == 'outside':
        path = tmp_path.parent / 'foreign.json'
    elif kind == 'relative':
        path = Path('lifecycle.json')
    elif kind == 'parent':
        path = tmp_path / '..' / tmp_path.name / 'lifecycle.json'
    elif kind == 'ads':
        path = tmp_path / 'other:stream.json'
    elif kind == 'directory':
        path.mkdir()
    else:
        target = tmp_path / 'target.json'
        target.write_text('{}')
        os.link(target, path)
    with pytest.raises((ValueError, OSError)):
        lifecycle.read_descriptor(path, tmp_path)


def test_directory_junction_refused(tmp_path):
    import subprocess
    from hermes_mobile_bridge import lifecycle
    target = tmp_path / 'target'
    target.mkdir()
    link = tmp_path / 'redirect'
    result = subprocess.run(['cmd.exe', '/c', 'mklink', '/J', str(link), str(target)],
                            capture_output=True, text=True)
    assert result.returncode == 0
    try:
        with pytest.raises(ValueError):
            lifecycle.control_path(link / 'lifecycle.json', link)
    finally:
        link.rmdir()


def test_stale_descriptor_never_overwritten_and_exception_cleanup(tmp_path):
    from hermes_mobile_bridge import lifecycle
    path = tmp_path / 'lifecycle.json'
    path.write_text('stale')
    owner = lifecycle.Lifecycle(SimpleNamespace(should_exit=False), path, tmp_path, PIN, 'default', False)
    with pytest.raises(FileExistsError):
        with owner:
            pass
    assert path.read_text() == 'stale'
    assert owner.event is None
    path.unlink()
    with pytest.raises(RuntimeError):
        with lifecycle.Lifecycle(SimpleNamespace(should_exit=False), path, tmp_path, PIN, 'default', False) as owner:
            raise RuntimeError('fixture')
    assert not path.exists()
    assert owner.event is None
    assert not owner.thread.is_alive()


def test_symlink_metadata_refused_even_when_target_is_regular(tmp_path, monkeypatch):
    import stat
    from hermes_mobile_bridge import exports
    path = tmp_path / 'lifecycle.json'
    path.write_text('{}')
    original = Path.lstat
    def lstat(item, *args, **kwargs):
        if item == path:
            return SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0)
        return original(item, *args, **kwargs)
    monkeypatch.setattr(Path, 'lstat', lstat)
    with pytest.raises(ValueError):
        exports._guard(path)


def test_bounded_timeout_has_no_force_fallback(tmp_path):
    from hermes_mobile_bridge import lifecycle
    server = SimpleNamespace(should_exit=False)
    path = tmp_path / 'lifecycle.json'
    with lifecycle.Lifecycle(server, path, tmp_path, PIN, 'default', False) as owner:
        with pytest.raises(ValueError, match='no force fallback'):
            lifecycle.request_stop(path, tmp_path, PIN, {'pid': os.getpid()}, lambda *_: None, timeout=.05)
        assert owner.observed.wait(2)
        assert server.should_exit


def test_serve_modes_mutually_exclusive_before_store_access(tmp_path):
    from hermes_mobile_bridge.cli import main
    with pytest.raises(SystemExit) as exc:
        main(['--data-dir', str(tmp_path / 'absent'), 'serve',
              '--lifecycle-control-file', str(tmp_path / 'a.json'),
              '--pc-acceptance-file', str(tmp_path / 'b.json')])
    assert exc.value.code == 2
    assert not (tmp_path / 'absent').exists()
