#!/usr/bin/env python3
"""Download the skills every note has, at the commits in shared_skills.json, into a folder."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

SOURCES = Path(__file__).with_name('shared_skills.json')


def fetch(target, sources=SOURCES, host='https://github.com/'):
    """Copy each source's skills, with its license, into target; return their names."""
    names = []
    for source in json.loads(Path(sources).read_text()):
        with tempfile.TemporaryDirectory() as folder:
            git = ['git', '-C', folder]
            subprocess.run(['git', 'init', '-q', folder], check=True)
            subprocess.run([*git, 'fetch', '-q', '--depth', '1', host + source['repository'], source['commit']], check=True)
            subprocess.run([*git, 'checkout', '-q', source['commit']], check=True)
            skills = Path(folder, 'skills')
            wanted = source['skills']
            if wanted == 'all':
                wanted = sorted(path.parent.name for path in skills.glob('*/SKILL.md'))
            for name in wanted:
                if not (skills / name / 'SKILL.md').is_file():
                    raise SystemExit(f'{source["repository"]} has no skill {name} at {source["commit"]}')
                shutil.copytree(skills / name, Path(target, name), dirs_exist_ok=True)
                shutil.copy(Path(folder, 'LICENSE'), Path(target, name, 'LICENSE'))
                names.append(name)
    return names


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('target', type=Path, help='Folder to put the skills in')
    print('\n'.join(fetch(parser.parse_args().target)))
