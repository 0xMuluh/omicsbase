#!/usr/bin/env python3
"""Build the engine images from this repository's sources, each on the one before:
omicsbase-base, omicsbase-life and omicsbase-engine (engine/image/*.Dockerfile)."""
import argparse
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
# Layer, image name, the build argument that names the image below it.
LAYERS = [
    ('base', 'omicsbase-base', None),
    ('life', 'omicsbase-life', 'BASE_IMAGE'),
    ('academic', 'omicsbase-engine', 'LIFE_IMAGE'),
]
KNOWLEDGE_DB = ROOT / 'engine' / 'knowledge' / 'knowledge.db'


def build_commands(context, tag, last, secrets=()):
    """The docker build command of each layer up to `last`, and the images they make."""
    commands, below = [], None
    for layer, name, arg in LAYERS:
        image = f'{name}:{tag}'
        command = ['docker', '--context', context, 'build', '--progress=plain',
                   '-f', str(ROOT / 'engine' / 'image' / f'{layer}.Dockerfile'), '-t', image]
        if arg:
            command += ['--build-arg', f'{arg}={below}']
        for secret in secrets:
            command += ['--secret', secret]
        commands.append((command + [str(ROOT / 'engine')], image))
        below = image
        if layer == last:
            break
    return commands


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--context', default='default', help='Docker context (default: default)')
    parser.add_argument('--tag', default='dev', help='tag of every image built (default: dev)')
    parser.add_argument('--last', default='academic', choices=[layer for layer, _, _ in LAYERS],
                        help='stop after this layer (default: academic, which is omicsbase-engine)')
    parser.add_argument('--secret', action='append', default=[],
                        help='a docker build --secret for every layer, e.g. id=github_pat,env=GITHUB_PAT')
    args = parser.parse_args()
    if args.last != 'base' and not KNOWLEDGE_DB.is_file():
        raise SystemExit(f'{KNOWLEDGE_DB.relative_to(ROOT)} is missing: run scripts/setup_knowledge.py '
                         'or scripts/fetch_knowledge_db.py first')
    built = []
    for command, image in build_commands(args.context, args.tag, args.last, args.secret):
        subprocess.run(command, check=True)
        built.append(image)
    print(f'Built {", ".join(built)}. Running containers and deployment configuration were not changed.')


if __name__ == '__main__':
    main()
