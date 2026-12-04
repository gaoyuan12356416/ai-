"""Deploy the X Tag template owner, matching portrait dictionary and editor together."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from scripts import deploy_mobo_social_window as base
from scripts import deploy_mobo_upcoming as owner
from scripts import deploy_hit_drama as release

BASELINE = SOURCE / 'ops/x-tag-batch-material-cap-20261204/baseline.json'
DICTIONARY = 'features/x_tag_revenue/tag_dictionary.json'
PRODUCER = Path('/root/drama_material_service') / DICTIONARY
UNIT, PORT, _ = owner.LANES['x']
LINK, _, DB = release.settings('x')


def stage(folder):
    commit = base.verify_source(SOURCE, 'HEAD')
    assert release.run('findmnt', '-rn', '-o', 'UUID', '--mountpoint', base.DATA) == '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    assert shutil.disk_usage(base.DATA).free > DB.stat().st_size + 1024**3
    previous = LINK.resolve(strict=True)
    assert Path('/proc', base.fb.show(UNIT, 'MainPID'), 'cwd').resolve() == previous
    hashes = json.loads(BASELINE.read_text())
    for name, expected in hashes.items():
        assert release.sha(previous / name) == expected, 'changed_live_file:' + name
    assert release.sha(PRODUCER) == release.sha(SOURCE / DICTIONARY), 'income_and_selector_dictionaries_differ'
    folder.mkdir(parents=True, exist_ok=False)
    folder.chmod(0o755)
    candidate = folder / 'candidate'
    candidate.mkdir()
    release.run('cp', '-a', '--reflink=auto', str(previous) + '/.', candidate, timeout=180)
    info = dict(platform='x', commit=commit, source=str(SOURCE), previous=str(previous), candidate=str(candidate),
                previous_image=owner.runtime_image(previous), files={}, static={}, status='prepared',
                config_before=base.config_digest(DB, 'x'))
    for name, expected in hashes.items():
        raw = (SOURCE / name).read_bytes()
        target = base.private_path(candidate, name)
        base.atomic(target, raw)
        if target.suffix == '.py':
            compile(raw, name, 'exec')
        elif target.suffix == '.js':
            release.run('node', '--check', target)
        if name == DICTIONARY:
            info['tag_mapping_version'] = json.loads(raw)['version']
        info['files'][name] = dict(before=expected, after=release.sha(target))
        if name.startswith('static/'):
            for root in (release.WEB, release.MAIN):
                path = (root / target.name).resolve(strict=True)
                if str(path) in info['static']:
                    continue
                assert release.sha(path) == expected, 'changed_editor_asset:' + str(path)
                backup = folder / ('static-before-' + str(len(info['static'])))
                backup.write_bytes(path.read_bytes())
                info['static'][str(path)] = dict(before=expected, after=release.sha(target),
                                                 backup=str(backup), next=str(target))
    base.CASES['x'] = list(base.CASES['x']) + [
        'tests.test_x_batch_material_limit', 'scripts.test_x_auto_post_selector',
        'scripts.test_x_auto_post_validation', 'tests.test_x_mobo_paid_metrics', 'tests.test_arabic_tag_mapping',
    ]
    with patch.dict(os.environ, MOBOREELS_INSTITUTION_USER_ID='fixture'):
        base.tests(candidate, folder, 'x')
    final_db = folder / 'ledger-before.sqlite3'
    final_db.touch(mode=0o600)
    with closing(sqlite3.connect(DB.as_uri() + '?mode=ro', uri=True, timeout=10)) as src:
        with closing(sqlite3.connect(final_db)) as dest:
            src.backup(dest, pages=512, sleep=.05)
            assert dest.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
    info['candidate_image'] = owner.runtime_image(candidate)
    owner.verify_images(info)
    owner.manifest_write(folder, info)
    return info


def unfinished_capped_batches(db):
    # Previously allocated and handed-off jobs retain all normal receipt handling.
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=10)) as conn:
        pending = conn.execute("""SELECT 1 FROM x_auto_run r JOIN x_auto_task t ON t.run_id=r.id
            WHERE json_extract(r.blacklist_snapshot_json,'$.batch_material_account_limit') IS NOT NULL
            AND t.status IN ('pending','selecting','retry_wait') AND coalesce(t.execution_queue_id,0)=0
            AND coalesce(t.material_id,'')='' LIMIT 1""").fetchone()
    if pending:
        raise RuntimeError('finish_existing_batch_material_selection_before_rollback')


def activate(folder, reverse):
    info = json.loads((folder / 'manifest.json').read_text())
    destination = Path(info['previous' if reverse else 'candidate'])
    if LINK.resolve() != destination:
        release.verify_current(info, reverse)
        owner.verify_images(info)
        if not reverse:
            assert release.sha(PRODUCER) == release.sha(destination / DICTIONARY), 'income_dictionary_changed'
        for path, hashes in info['static'].items():
            assert release.sha(path) == hashes['after' if reverse else 'before'], 'changed_editor_asset:' + path
        owner.switch_x(folder, info, reverse, rollback_check=unfinished_capped_batches)
    assert Path('/proc', base.fb.show(UNIT, 'MainPID'), 'cwd').resolve() == destination
    for name, hashes in info['files'].items():
        assert release.sha(destination / name) == hashes['before' if reverse else 'after'], 'runtime_drift:' + name
    # Idempotent across a partially completed editor update. Never replace a third version.
    for name, hashes in info['static'].items():
        actual = release.sha(name)
        desired = hashes['before' if reverse else 'after']
        if actual != desired:
            assert actual == hashes['after' if reverse else 'before'], 'changed_editor_asset:' + name
            base.atomic(name, Path(hashes['backup' if reverse else 'next']).read_bytes())
            assert release.sha(name) == desired
    release.health(PORT)
    info['config_unchanged'] = base.config_digest(DB, 'x') == info['config_before']
    info['verified_at'] = owner.now()
    owner.manifest_write(folder, info)
    return info


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('stage','apply','rollback'))
    parser.add_argument('--folder', type=Path, required=True)
    args = parser.parse_args()
    folder = args.folder.resolve()
    assert folder.is_relative_to(base.DATA)
    result = stage(folder) if args.action == 'stage' else activate(folder, args.action == 'rollback')
    print(json.dumps({k: result.get(k) for k in ('status','commit','tag_mapping_version','config_unchanged','verified_at')}))
