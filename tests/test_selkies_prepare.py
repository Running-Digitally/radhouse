import hashlib
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import pytest

spec = importlib.util.spec_from_file_location('review_prepare', Path(__file__).parents[1]/'runtime/selkies/prepare.py')
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)


def fixture(root):
    variant = root/'native-page-only-lock.json'
    variant.write_text('{}')
    lock = {'native_variant':'page_only', 'native_binary_sha256':'frozen-native',
            'native_variant_lock_sha256':p.sha(variant)}
    receipt = root/'native-page-only-build.json'
    receipt.write_text(json.dumps({'native_binary_sha256':'frozen-native',
        'variant_source_lock_sha256':lock['native_variant_lock_sha256']}))
    lock['native_variant_build_receipt_sha256'] = p.sha(receipt)
    return lock


def test_build_receipt_and_source_lock_name_the_same_native_artifact():
    with TemporaryDirectory() as d:
        root = Path(d)
        lock = fixture(root)
        with patch.object(p, 'HERE', root):
            p.verify_native_provenance(lock)
            lock['native_binary_sha256'] = 'different-native'
            with pytest.raises(ValueError, match='native_provenance_mismatch'):
                p.verify_native_provenance(lock)


def test_corrupted_provenance_aborts_before_creating_build_context():
    with TemporaryDirectory() as d:
        root = Path(d)
        lock = fixture(root)
        archive, native = root/'source.tar', root/'native'
        archive.write_bytes(b'dummy archive')
        native.write_bytes(b'dummy native')
        lock.update(selkies_archive_sha256=p.sha(archive), native_binary_sha256=p.sha(native))
        (root/'source-lock.json').write_text(json.dumps(lock))
        (root/'native-page-only-build.json').write_text('corrupted')
        with patch.object(p, 'HERE', root), pytest.raises(ValueError, match='native_provenance_mismatch'):
            p.prepare(archive, native, root/'unused-chrome.tar', root/'output')
        assert not (root/'output').exists()


@pytest.mark.parametrize('source', ['', 'if (document.hidden || isSharedMode || window.isFallingBack || retrySettling || codecRefusalUnanswerable ||'])
def test_viewer_recovery_rejects_incomplete_or_changed_upstream(source):
    with pytest.raises(ValueError, match='viewer_recovery_anchor_changed'):
        p.patch_viewer_recovery(source)


def test_selkies_mpl2_license_provenance_and_source_lock_metadata():
    selkies_dir = Path(__file__).parents[1] / 'runtime/selkies'
    lock = json.loads((selkies_dir / 'source-lock.json').read_text())
    license_text = (selkies_dir / 'SELKIES-LICENSE.txt').read_text()
    assert lock['selkies_repository'] == 'https://github.com/selkies-project/selkies'
    assert lock['selkies_license'] == 'MPL-2.0'
    assert lock['selkies_commit'] == '1aefc6ab475603d02a59c4ddec8790cee4c8d992'
    assert set(lock['supported_platforms']) >= {'linux/amd64', 'linux/arm64'}
    runtimes = lock['browser_runtimes']
    assert runtimes['linux/amd64']['distribution'] == 'chrome_for_testing'
    assert runtimes['linux/amd64']['chromium_binary_sha256'] == lock['chromium_binary_sha256']
    assert runtimes['linux/amd64']['managed_policy_path'] == '/etc/opt/chrome_for_testing/policies/managed/radhouse.json'
    assert runtimes['linux/arm64']['distribution'] == 'debian_chromium'
    assert runtimes['linux/arm64']['binary_path'] == '/usr/bin/chromium'
    assert runtimes['linux/arm64']['managed_policy_path'] == '/etc/chromium/policies/managed/radhouse.json'
    assert 'https://github.com/selkies-project/selkies' in license_text
    assert '1aefc6ab475603d02a59c4ddec8790cee4c8d992' in license_text
    assert 'MPL-2.0' in license_text


def test_verify_native_provenance_rejects_drifted_browser_runtime_sha(tmp_path):
    lock = fixture(tmp_path)
    lock['chromium_binary_sha256'] = '1' * 64
    lock['browser_runtimes'] = {
        'linux/amd64': {'distribution': 'chrome_for_testing', 'chromium_binary_sha256': '2' * 64},
    }
    with patch.object(p, 'HERE', tmp_path), pytest.raises(ValueError, match='browser_runtime_provenance_mismatch'):
        p.verify_native_provenance(lock)
