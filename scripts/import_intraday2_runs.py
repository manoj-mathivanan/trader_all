"""Import completed local Intraday2 reports into an existing Trader account."""
import argparse
import json
from pathlib import Path
import re

from core.research import identity, store
from dashboard.api.intraday2 import INDEX, PRESETS, RUNS, Settings


def migrate(source, username):
    if not store.database_enabled():
        raise ValueError('Run this import against the Trader PostgreSQL database.')
    store.ensure_ready()
    user = store.read(f'auth/users/{username}')
    if not user or not user.get('enabled'):
        raise ValueError('Select an enabled Trader account.')
    imported = 0
    with identity.scope(user):
        for path in sorted(source.glob('*/status.json')):
            run_id = path.parent.name
            if not re.fullmatch(r'[a-f0-9]{12}', run_id):
                continue
            status = json.loads(path.read_text(encoding='utf-8'))
            if status.get('status') != 'complete':
                continue
            preset = status['config']['preset']
            if preset not in PRESETS or status['config']['strategy'] != Settings(**PRESETS[preset]['settings']).strategy:
                continue
            report = json.loads(path.with_name('result.json').read_text(encoding='utf-8'))
            if status['id'] != run_id or status['config'] != report['config'] or status['summary'] != report['summary']:
                raise ValueError(f'Inconsistent local run {run_id}.')
            name = f'{RUNS}/{run_id}'
            index = f'{INDEX}-{preset}'
            with store.LOCK:
                if store.exists(name):
                    if store.read(name) != status or store.read(name + '/result') != report:
                        raise ValueError(f'Run ID {run_id} already belongs to a different report.')
                    continue
                store.write(name, status)
                store.write(name + '/result', report)
                entries = [run_id, *store.read(index, [])]
                entries.sort(key=lambda entry: (store.read(f'{RUNS}/{entry}')['createdAt'], entry), reverse=True)
                store.write(index, entries)
                imported += 1
    return imported


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--account', required=True)
    args = parser.parse_args()
    if not args.source.is_dir():
        parser.error('source must be an extracted Intraday2 runs directory')
    if not re.fullmatch(r'[a-z0-9_-]{1,64}', args.account):
        parser.error('invalid Trader account name')
    print(f'Imported {migrate(args.source, args.account)} completed Intraday2 backtests.')


if __name__ == '__main__':
    main()
