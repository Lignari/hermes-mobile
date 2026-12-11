"""Regression & parity tests for 5-language PC installer i18n and multilingual public docs."""
from __future__ import annotations

import importlib.util
import re
import string
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]


def _load_tool(name: str):
    path = ROOT / 'tools' / f'{name}.py'
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_wizard_i18n_5_language_key_and_placeholder_parity():
    i18n = _load_tool('wizard_i18n')
    assert i18n.SUPPORTED_LANGUAGES == ('en', 'pl', 'de', 'es', 'fr')
    assert i18n.DEFAULT_LANGUAGE == 'en'
    assert list(i18n.TRANSLATIONS.keys()) == ['en', 'pl', 'de', 'es', 'fr']

    formatter = string.Formatter()
    base = i18n.TRANSLATIONS['en']
    assert len(base) >= 350

    polish_only_re = re.compile(r'[ąćęłńśźżĄĆĘŁŃŚŹŻ]')
    for lang, table in i18n.TRANSLATIONS.items():
        assert set(table.keys()) == set(base.keys()), f'Key mismatch for {lang}'
        for key, value in table.items():
            assert isinstance(value, str) and value.strip(), f'Empty value for {lang}.{key}'
            base_fields = {f for _, f, _, _ in formatter.parse(base[key]) if f is not None}
            lang_fields = {f for _, f, _, _ in formatter.parse(value) if f is not None}
            assert lang_fields == base_fields, f'Placeholder mismatch for {lang}.{key}: {lang_fields} != {base_fields}'
            if lang != 'pl':
                assert not polish_only_re.search(value), f'Stray Polish diacritic in {lang}.{key}: {value}'


def test_wizard_i18n_normalize_and_persistence(tmp_path: Path, monkeypatch):
    i18n = _load_tool('wizard_i18n')
    monkeypatch.delenv('HERMES_WIZARD_LANG', raising=False)
    assert i18n.normalize_lang(None) == 'en'
    assert i18n.normalize_lang('') == 'en'
    assert i18n.normalize_lang('en-GB') == 'en'
    assert i18n.normalize_lang('uk') == 'en'
    assert i18n.normalize_lang('PL') == 'pl'
    assert i18n.normalize_lang('de-DE') == 'de'
    assert i18n.normalize_lang('es_ES') == 'es'
    assert i18n.normalize_lang('fr-FR') == 'fr'
    assert i18n.normalize_lang('ja') == 'en'

    (tmp_path / '.private').mkdir()
    assert i18n.load_saved_language(tmp_path) == 'en'
    i18n.save_language(tmp_path, 'de')
    assert i18n.load_saved_language(tmp_path) == 'de'

    # Oversized prefs file falls back safely to default 'en'
    (tmp_path / '.private' / 'wizard-ui.json').write_text('{"language":"fr"}' + ' ' * 5000, encoding='utf-8')
    assert i18n.load_saved_language(tmp_path) == 'en'


def test_wizard_live_language_switch_syncs_chrome_and_setup(tmp_path: Path, monkeypatch):
    wizard = _load_tool('hermes_mobile_wizard')
    setup = _load_tool('hermes_mobile_setup')
    try:
        (tmp_path / '.private').mkdir()
        titles: list[str] = []
        shown_steps: list[int] = []
        widget_texts: dict[str, str] = {}

        class FakeWidget:
            def __init__(self, name: str):
                self.name = name
                self.cfg: dict = {}

            def winfo_exists(self):
                return True

            def configure(self, **kw):
                self.cfg.update(kw)
                if 'text' in kw:
                    widget_texts[self.name] = kw['text']

        fake_tk = SimpleNamespace(messagebox=None, filedialog=None, scrolledtext=None)
        monkeypatch.setitem(sys.modules, 'tkinter', fake_tk)
        cls = wizard._wizard_app_class()
        ui = cls.__new__(cls)
        ui.busy = False
        ui.step = 0
        ui.project_root = tmp_path
        ui.setup_mod = setup
        ui.root = SimpleNamespace(title=titles.append)
        ui.lbl_header = FakeWidget('header')
        ui.lbl_lang = FakeWidget('lang')
        ui.btn_repair = FakeWidget('repair')
        ui.btn_pair = FakeWidget('pair')
        ui.lbl_log = FakeWidget('log')
        ui.btn_back = FakeWidget('back')
        ui.lang_buttons = {c: FakeWidget(f'lang_{c}') for c in wizard.SUPPORTED_LANGUAGES}
        ui._show_step = shown_steps.append

        for code, expected_header in [
            ('pl', 'Hermes Mobile — Kreator instalacji'),
            ('de', 'Hermes Mobile — Einrichtungsassistent'),
            ('es', 'Hermes Mobile — Asistente de instalación'),
            ('fr', 'Hermes Mobile — Assistant d’installation'),
            ('en', 'Hermes Mobile — Setup Wizard'),
        ]:
            ui._set_language(code)
            assert wizard.get_language() == code
            assert setup.get_language() == code
            assert widget_texts['header'] == expected_header
            assert ui.lang_buttons[code].cfg['bg'] == '#1F8BFF'
            assert titles[-1] == wizard._tr('win.title', lang=code)
        assert len(shown_steps) == 5
    finally:
        wizard.set_language('en')
        setup.set_language('en')


def test_installer_packaging_and_audit_include_wizard_i18n():
    bundle = _load_tool('build_setup_exe')
    gate = _load_tool('pre_opensource_audit')
    bundled_names = {p.name for p in bundle._bundled_setup_modules()}
    assert 'wizard_i18n.py' in bundled_names
    assert 'tools/wizard_i18n.py' in gate.INSTALLER_FILES


def test_multilingual_public_docs_present_and_complete():
    # Technical docs in English (UK)
    for rel in ('README.md', 'SECURITY.md', 'docs/README.md', 'docs/INSTALL.md', 'bridge/README.md'):
        p = ROOT / rel
        assert p.is_file(), f'Missing canonical English doc: {rel}'
        assert p.read_text(encoding='utf-8').strip()

    # User-facing README.md and INSTALL.md in all 4 additional locales (5 total with EN UK)
    for lang in ('pl', 'de', 'es', 'fr'):
        readme = ROOT / 'docs' / 'i18n' / lang / 'README.md'
        install = ROOT / 'docs' / 'i18n' / lang / 'INSTALL.md'
        assert readme.is_file(), f'Missing localized README: {readme}'
        assert install.is_file(), f'Missing localized INSTALL: {install}'
        r_txt = readme.read_text(encoding='utf-8')
        i_txt = install.read_text(encoding='utf-8')
        assert 'README.md' in r_txt and 'INSTALL.md' in r_txt
        assert 'assembleDebug' in i_txt and 'assembleRelease' in i_txt
        assert 'PRAGMA integrity_check' in i_txt
        assert 'wk1_*' in i_txt
